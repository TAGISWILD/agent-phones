import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from agentic_os import actions as a
from agentic_os import phones as p
from agentic_os.host import Host
from agentic_os.server import build


@pytest.fixture()
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "ROOT", tmp_path)
    monkeypatch.setattr(p, "AVDS", tmp_path / "avd")
    p.initialize()
    base = p.folder("demo")
    base.mkdir(parents=True)
    p.save(
        base / "phone.json",
        {"name": "demo", "avd": "aos_demo", "agent": "Bot", "port": None, "pid": None},
    )
    return "demo"


@pytest.mark.parametrize("windows", [True, False])
def test_readers_retry_while_windows_replaces_a_file(phone, monkeypatch, windows):
    monkeypatch.setattr(p, "HOST", Host("Windows" if windows else "Linux", "AMD64"))
    monkeypatch.setattr(p.time, "sleep", lambda _: None)
    p.event(phone, "agent", "Opened Clock")
    p.report(phone, "Build", "Compiling", 40)
    original = Path.read_text
    denied = []

    def replacing(self, *args, **kwargs):
        if len(denied) < 2:
            denied.append(self.name)
            raise PermissionError(13, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", replacing)
    for reader in (p.read, p.events, p.progress):
        denied.clear()
        if windows:
            assert reader(phone)
            assert len(denied) == 2
        else:
            with pytest.raises(PermissionError):
                reader(phone)


@pytest.mark.parametrize(
    "bad", ["..", "/etc", "abc/x", "", "a.", "MixedCase", "a b", "-id"]
)
def test_reject_invalid_phone_ids(bad):
    with pytest.raises(p.Error):
        p.folder(bad)


def test_never_send_to_reused_port(phone, monkeypatch):
    meta = p.read(phone)
    meta["port"] = 5554
    p.save(p.folder(phone) / "phone.json", meta)

    def different_avd(_, *args, **kwargs):
        assert args == ("emu", "avd", "name")
        return "unmanaged\nOK"

    monkeypatch.setattr(p, "adb", different_avd)
    with pytest.raises(p.Error, match="offline"):
        p.ready(phone)


@pytest.mark.parametrize(
    "batch",
    [
        [],
        [{"op": "tap", "x": -1, "y": 0}],
        [{"op": "shell", "cmd": "echo hello"}],
        [{"op": "text", "text": "hello\nworld"}],
        [{"op": "open", "package": "example.app; ls"}],
        [{"op": "key", "key": "home", "extra": 1}],
    ],
)
def test_invalid_batch(batch):
    with pytest.raises(ValidationError):
        a.validate(batch)


def test_inspect_and_resolve():
    xml = '<hierarchy><node package="android" text="hello" bounds="[20,10][40,50]" resource-id="app:id/welcome"/><node password="true" clickable="true" text="secret" bounds="[0,1][2,3]"/></hierarchy>UI hierarchy dumped to /dev/tty'
    screen = a.parse_ui(xml)
    assert "secret" not in str(screen)
    assert a.locate(screen["nodes"], "HELLO") == [30, 30]
    assert a.locate(screen["nodes"], "app:id/welcome") == [30, 30]
    with pytest.raises(p.Error, match="Multiple"):
        a.locate(screen["nodes"] * 2, "hello")


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize("low_space", [True, False])
def test_emulator_exit_diagnostics(phone, monkeypatch, wait, low_space):
    from types import SimpleNamespace

    def launch(*args, stdout, **kwargs):
        stdout.write(b"private unrelated message\n")
        if low_space:
            stdout.write(
                b"ERROR | Not enough space to create userdata partition. "
                b"Available: 1024.50 MB at /Users/private/demo.avd, need 6144.00 MB.\n"
            )
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(p, "run", lambda *_: None)
    monkeypatch.setattr(p, "freeport", lambda: 5554)
    monkeypatch.setattr(p.subprocess, "Popen", launch)
    states = iter(
        ["offline", "starting", "offline"] if not wait else ["offline", "offline"]
    )
    monkeypatch.setattr(p, "state", lambda _: next(states))
    if wait:
        with pytest.raises(p.Error) as error:
            p.start(phone)
        message = str(error.value)
    else:
        assert p.start(phone, wait=False, actor="owner")["state"] == "starting"
        message = p.status(phone)["start_error"]
    assert "private" not in message and str(p.ROOT) not in message
    if low_space:
        assert "1024.50 MB available" in message and "6144.00 MB required" in message
        assert "AVD" in message
    else:
        assert "emulator.log" in message and "space" not in message


def test_stop_on_failure_and_redact(phone, monkeypatch):
    monkeypatch.setattr(p, "ready", p.read)

    def input_stub(_, op, *args):
        if op == "keyevent":
            raise p.Error("bad key")

    monkeypatch.setattr(a, "send_input", input_stub)
    steps = a.validate(
        [
            {"op": "text", "text": "secret"},
            {"op": "key", "key": "home"},
            {"op": "text", "text": "should never run"},
        ]
    )
    with pytest.raises(p.Error, match="Step 2"):
        a.execute(phone, steps)
    history = p.events(phone)
    assert [e["ok"] for e in history] == [False, True]
    assert "secret" not in json.dumps(history)


def test_owner_interrupts_running_batch(phone, monkeypatch):
    monkeypatch.setattr(p, "ready", p.read)
    entered = Event()

    def signal(*args):
        entered.set()

    monkeypatch.setattr(a, "send_input", signal)
    steps = a.validate(
        [
            {"op": "key", "key": "home"},
            {"op": "wait", "ms": 3000},
            {"op": "key", "key": "back"},
        ]
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(a.execute, phone, steps)
        assert entered.wait(timeout=2)
        assert p.control(phone, True)["owner"]
        with pytest.raises(p.Error, match="Owner has control"):
            future.result(timeout=1)
    assert not any("Back" in e["action"] for e in p.events(phone))
    with pytest.raises(p.Error):
        a.screenshot(phone)
    with pytest.raises(p.Error):
        p.stop(phone)
    assert not p.control(phone, False)["owner"]


@pytest.mark.anyio
async def test_rest_access_and_roles(phone, monkeypatch):
    monkeypatch.setattr(p, "ready", p.read)
    monkeypatch.setattr(a, "send_input", lambda *_: None)
    async with AsyncClient(
        transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
    ) as client:
        path = "/api/phones/demo"
        assert (await client.get(path)).status_code == 401
        assert (
            await client.get("/", headers={"Host": "unexpected.test"})
        ).status_code == 403
        assert (
            await client.get("/", headers={"Origin": "https://unexpected.test"})
        ).status_code == 403
        dashboard = re.search(
            r'name="session" content="([^"]+)"', (await client.get("/")).text
        ).group(1)
        owner = {"Authorization": "Bearer " + dashboard}
        agent = {"Authorization": "Bearer " + p.api_token()}
        assert (
            await client.post(path + "/control/take", headers=agent)
        ).status_code == 403
        assert (await client.post(path + "/control/take", headers=owner)).json()[
            "owner"
        ]
        batch = [{"op": "key", "key": "home"}]
        assert (
            await client.post(path + "/batch", json=batch, headers=agent)
        ).status_code == 409
        assert (
            await client.post(path + "/batch", json=batch, headers=owner)
        ).status_code == 200
        assert (
            await client.post(path + "/control/release", headers=owner)
        ).status_code == 200
        assert (
            await client.post(path + "/batch", json=batch, headers=agent)
        ).status_code == 200
        assert (
            await client.post(path + "/batch", json=[], headers=agent)
        ).status_code == 422


@pytest.mark.parametrize("reset", [False, True])
def test_app_navigation_reset_is_opt_in(phone, monkeypatch, reset):
    calls = []

    def stub(_, *args, **kwargs):
        calls.append(args)
        return (
            "com.android.settings/.Settings"
            if "resolve-activity" in args
            else "Starting"
        )

    monkeypatch.setattr(a, "adb", stub)
    args = {"op": "open", "package": "com.android.settings"}
    if reset:
        args["reset_task"] = True
    a.perform(p.read(phone), a.validate([args])[0], "agent")
    launch = next(call for call in calls if "start" in call)
    assert ("0x10008000" in launch) is reset
    assert launch[-1] == "com.android.settings/.Settings"


def test_progress_lifetime_and_separate_sources(phone, monkeypatch):
    now = 1000
    monkeypatch.setattr(p.time, "time", lambda: now)
    p.report(phone, "Download", "Processing on Mac", 40)
    with p.working(phone, "agent", "Inspect", "Step 1 of 3", 0):
        seen = {j["source"]: j for j in p.progress(phone)}
        assert seen["mac" if p.HOST.system == "Darwin" else "host"]["percent"] == 40
        assert seen["android"]["state"] == "running"
    assert {j["state"] for j in p.progress(phone)} == {"done", "running"}
    now += 16
    assert len(p.progress(phone)) == 1
    now += 300
    assert p.progress(phone) == []


def test_progress_privacy_and_failures(phone, monkeypatch):
    monkeypatch.setattr(p, "ready", p.read)

    def error(*args):
        raise p.Error("input failed")

    monkeypatch.setattr(a, "send_input", error)
    with pytest.raises(p.Error):
        a.execute(phone, a.validate([{"op": "text", "text": "password sample"}]))
    assert p.progress(phone)[0]["state"] == "failed"
    assert "password sample" not in str(p.progress(phone))
    with pytest.raises(p.Error):
        p.report(phone, "bad", percent=120)


@pytest.mark.parametrize("new_crash", [True, False])
@pytest.mark.parametrize(
    "reason,expected",
    [(4, "REASON_CRASH"), (5, "REASON_CRASH_NATIVE"), (1, "crash description")],
)
def test_android_launch_status_can_hide_an_immediate_crash(
    phone, monkeypatch, new_crash, reason, expected
):
    record = f"""ApplicationExitInfo #0:
        timestamp=2026-12-20 18:48:12.513 pid=2535 realUid=10214
        process=org.example.game reason={reason} (private text) subreason=0
        description=crash state=empty trace=null"""
    history = iter(["" if new_crash else record, record])

    def stub(_, *args, **kwargs):
        if "exit-info" in args:
            return next(history)
        if "resolve-activity" in args:
            return "org.example.game/.Game"
        return "Status: ok"

    monkeypatch.setattr(a, "adb", stub)
    monkeypatch.setattr(p, "ready", p.read)
    steps = a.validate([{"op": "open", "package": "org.example.game"}])
    if new_crash:
        with pytest.raises(p.Error, match="crashed during startup") as error:
            a.execute(phone, steps)
        assert str(error.value).endswith(f"({expected})")
        assert "private" not in str(error.value)
        assert "2535" not in str(error.value)
        assert not p.events(phone)[0]["ok"]
    else:
        a.execute(phone, steps)
        assert p.events(phone)[0]["ok"]


def test_resource_ids_and_exact_matching():
    nodes = a.parse_ui(
        '<hierarchy><node resource-id="a:id/timer_setup_digit_1" bounds="[0,0][40,40]"/><node resource-id="b:id/timer_setup_digit_1" bounds="[45,0][85,40]"/></hierarchy>'
    )["nodes"]
    assert a.locate(nodes[:1], "TIMER_SETUP_DIGIT_1") == [20, 20]
    assert a.locate(nodes, "b:id/timer_setup_digit_1") == [65, 20]
    assert a.locate(nodes, "digit_1") is None
    with pytest.raises(p.Error, match="Multiple"):
        a.locate(nodes, "timer_setup_digit_1")
    nodes[1]["text"] = "timer_setup_digit_1"
    assert a.locate(nodes, "timer_setup_digit_1") == [65, 20]


def test_duplicate_labels_need_one_click_target():
    tab = '<node clickable="true" content-desc="Timer" bounds="[0,0][60,60]"><node text="Timer" bounds="[10,35][50,55]"/></node>'
    assert a.locate(a.parse_ui(f"<hierarchy>{tab}</hierarchy>")["nodes"], "Timer") == [
        30,
        30,
    ]
    with pytest.raises(p.Error, match="Multiple"):
        a.locate(a.parse_ui(f"<hierarchy>{tab}{tab}</hierarchy>")["nodes"], "Timer")


def test_zero_size_wrapper_preserves_scroll_bounds():
    screen = a.parse_ui(
        """<hierarchy>
        <node scrollable="true" bounds="[0,0][100,100]">
            <node bounds="[0,0][0,0]">
                <node text="Visible" bounds="[0,80][100,120]"/>
                <node text="Later" bounds="[0,120][100,160]"/>
            </node>
        </node>
        </hierarchy>"""
    )
    assert a.locate(screen["nodes"], "Later") is None
    assert [node["text"] for node in screen["outside"]] == ["Later"]
    assert a.locate(screen["nodes"], "Visible") == [50, 90]


def list_screen(row, *, y=200):
    return a.parse_ui(
        f'<hierarchy><node package="org.test" scrollable="true" bounds="[0,100][500,1100]"><node text="{row}" bounds="[20,{y}][300,{y + 50}]"/></node></hierarchy>'
    )


@pytest.mark.parametrize(
    "y,reason", [(1200, "is off-screen"), (200, "may omit off-screen")]
)
def test_visibility_error_without_input(phone, monkeypatch, y, reason):
    screen = list_screen("About" if y == 1200 else "First", y=y)
    monkeypatch.setattr(a, "snapshot", lambda *_: screen)
    monkeypatch.setattr(a, "send_input", lambda *_: pytest.fail("Unexpected input"))
    with pytest.raises(p.Error, match=reason + ".*--scroll down"):
        a.perform(p.read(phone), a.Click(op="click", label="About", timeout=0), "agent")


@pytest.mark.parametrize("direction,coords", [("down", (900, 300)), ("up", (300, 900))])
def test_scroll_then_click(phone, monkeypatch, direction, coords):
    screens = iter([list_screen("First"), list_screen("About")])
    commands = []
    monkeypatch.setattr(a, "snapshot", lambda *_: next(screens))
    monkeypatch.setattr(a, "send_input", lambda p, *args: commands.append(args))
    step = a.validate([{"op": "click", "label": "About", "scroll": direction}])[0]
    assert a.perform(p.read(phone), step, "agent") == {
        "center": [160, 225],
        "swipes": 1,
    }
    assert commands == [
        ("swipe", 250, coords[0], 250, coords[1], 450),
        ("tap", 160, 225),
    ]


@pytest.mark.parametrize("limit,reason", [(1, "scroll limit"), (5, "same screen")])
def test_scroll_search_stops(phone, monkeypatch, limit, reason):
    commands = []
    monkeypatch.setattr(a, "snapshot", lambda *_: list_screen("Here"))
    monkeypatch.setattr(a, "send_input", lambda p, *args: commands.append(args))
    with pytest.raises(p.Error, match=reason):
        a.perform(
            p.read(phone),
            a.Click(op="click", label="Missing", scroll="down", max_swipes=limit),
            "agent",
        )
    assert len(commands) == 1


def test_idle_state_failure():
    with pytest.raises(p.Error, match="idle state"):
        a.parse_ui("ERROR: could not get idle state.")


def test_cli_readable_and_flags():
    from agentic_os.cli import parser, readable

    args = parser().parse_args(["click", "demo", "About", "--scroll", "down"])
    assert args.scroll == "down"
    assert readable(list_screen("About")).splitlines() == [
        "org.test",
        " 160, 225  About",
    ]


def test_play_store_opt_in(phone, monkeypatch):
    assert not p.status(phone)["play_store"]
    monkeypatch.setattr(p, "image_installed", lambda image: False)
    with pytest.raises(p.Error, match="google_apis_playstore"):
        p.create("play", play_store=True)
    assert p.names() == [phone]
    monkeypatch.setattr(p, "image_installed", lambda image: image == p.PLAY_IMAGE)

    def create_stub(*args, **kwargs):
        assert p.PLAY_IMAGE in args and "pixel_7" in args
        folder = p.AVDS / (args[args.index("-n") + 1] + ".avd")
        folder.mkdir()
        (folder / "config.ini").write_text("PlayStore.enabled=no\n")

    monkeypatch.setattr(p, "run", create_stub)
    assert p.create("play", play_store=True)["play_store"]
    assert "PlayStore.enabled=yes" in next(p.AVDS.glob("*.avd/config.ini")).read_text()


@pytest.mark.anyio
async def test_host_preview_and_apk_upload(phone, monkeypatch):
    monkeypatch.setattr(
        p, "doctor", lambda: pytest.fail("dashboard should skip SDK checks")
    )
    monkeypatch.setattr(
        a, "screenshot", lambda name, actor, preview: b"jpeg" if preview else b"png"
    )
    uploads = []

    def install(name, path, actor):
        assert name == phone and actor == "agent"
        assert path.read_bytes() == b"app"
        uploads.append(path)
        return {"installed": True}

    monkeypatch.setattr(a, "install", install)
    async with AsyncClient(
        transport=ASGITransport(app=build()),
        base_url="http://127.0.0.1:8765",
        headers={"Authorization": "Bearer " + p.api_token()},
    ) as client:
        assert (await client.get("/api/phones")).json()["platform"] == p.HOST.label
        base = f"/api/phones/{phone}"
        url = base + "/screenshot?preview=true"
        response = await client.get(url)
        assert response.content == b"jpeg"
        headers = {"If-None-Match": response.headers["etag"]}
        same = await client.get(url, headers=headers)
        assert same.status_code == 304 and same.content == b""
        assert (
            await client.get(base + "/screenshot", headers=headers)
        ).content == b"png"
        upload = await client.post(
            base + "/install", files={"file": ("test.apk", b"app")}
        )
        assert upload.json() == {"installed": True}
        assert not uploads[0].exists()


def test_headless_lifecycle(phone, monkeypatch):
    from types import SimpleNamespace

    active = False
    calls = []

    def launch(args, **options):
        nonlocal active
        assert args[:3] == [p.EMU, "-avd", "aos_demo"]
        assert {"-no-window", "-no-snapshot", "-no-audio"} <= set(args)
        assert options["env"]["ANDROID_AVD_HOME"] == str(p.AVDS)
        assert p.background_options().items() <= options.items()
        active = True
        return SimpleNamespace(pid=42)

    def run(*args, **options):
        nonlocal active
        assert args[0] == p.ADB
        if args[1:] == ("start-server",):
            return ""
        assert args[1:3] == ("-s", "emulator-5580")
        command = args[3:]
        calls.append(command)
        if not active:
            raise p.Error("offline")
        if command == ("emu", "avd", "name"):
            return "aos_demo\r\nOK"
        if command == ("shell", "getprop", "sys.boot_completed"):
            return "1"
        if command == ("emu", "kill"):
            active = False
        return ""

    monkeypatch.setattr(p, "freeport", lambda: 5580)
    monkeypatch.setattr(p, "run", run)
    monkeypatch.setattr(p.subprocess, "Popen", launch)
    monkeypatch.setattr(p, "emulator_process", lambda *args: active)
    assert p.start(phone)["state"] == "online"
    assert p.read(phone)["pid"] == 42
    assert p.stop(phone)["state"] == "offline"
    assert calls.index(("shell", "sync")) < calls.index(("emu", "kill"))
    assert p.read(phone)["port"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("mode, value", [("dark", "yes"), ("light", "no")])
async def test_theme_requires_owner_and_verifies_android(
    phone, monkeypatch, mode, value
):
    calls = []

    def adb(device, *args):
        assert device["name"] == phone
        calls.append(args)
        return f"Night mode: {value}"

    monkeypatch.setattr(p, "adb", adb)
    monkeypatch.setattr(p, "ready", p.read)
    async with AsyncClient(
        transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
    ) as client:
        token = re.search(
            r'name="session" content="([^"]+)"', (await client.get("/")).text
        ).group(1)
        owner = {"Authorization": "Bearer " + token}
        agent = {"Authorization": "Bearer " + p.api_token()}
        path = f"/api/phones/{phone}/theme/"
        assert (await client.post(path + mode, headers=agent)).status_code == 403
        assert (await client.post(path + mode, headers=owner)).status_code == 409
        p.control(phone, True)
        assert (await client.post(path + mode, headers=agent)).status_code == 403
        assert (await client.post(path + "bad", headers=owner)).status_code == 409
        assert not calls
        assert (await client.post(path + mode, headers=owner)).json() == {"theme": mode}
        command = ("shell", "cmd", "uimode", "night")
        assert calls == [(*command, value), command]
        monkeypatch.setattr(p, "adb", lambda *args: "Unknown command")
        assert (await client.post(path + mode, headers=owner)).status_code == 409
        assert p.owner(phone)


@pytest.mark.parametrize("op", ["click", "wait_for"])
def test_batch_rejects_blank_labels_before_execution(op):
    with pytest.raises(ValidationError) as exc:
        a.validate([{"op": "key", "key": "home"}, {"op": op, "label": " \t "}])
    assert exc.value.errors()[0]["loc"] == (1, op, "label")
    assert a.validate([{"op": op, "label": " OK "}])[0].label == " OK "


@pytest.mark.parametrize("timeout", [False, True])
def test_idle_fallback_stops_after_two_dumps(phone, monkeypatch, timeout):
    import subprocess

    calls = []

    def dump(_, *args, **kwargs):
        calls.append((args, kwargs["timeout"]))
        if timeout:
            raise p.Error("timed out") from subprocess.TimeoutExpired("adb", 18)
        return "ERROR: could not get idle state."

    monkeypatch.setattr(p, "ready", p.read)
    monkeypatch.setattr(a, "adb", dump)
    monkeypatch.setattr(a.time, "sleep", lambda _: None)
    with pytest.raises(p.Error) as error:
        a.execute(phone, [a.Click(op="click", label="About")])
    assert error.value.details["reason"] == (
        "ui_dump_timeout" if timeout else "ui_not_idle"
    )
    assert error.value.details["fallback"] == "screenshot"
    assert calls == [(("exec-out", "uiautomator", "dump", "/dev/tty"), 18)] * 2


def test_owner_takes_control_during_dump_retry(phone, monkeypatch):
    calls = []

    def dump(*args, **kwargs):
        calls.append(args)
        return "ERROR: could not get idle state."

    monkeypatch.setattr(a, "adb", dump)
    monkeypatch.setattr(a.time, "sleep", lambda _: (p.folder(phone) / "owner").touch())
    with pytest.raises(p.Error, match="Owner has control"):
        a.snapshot(p.read(phone), "agent")
    assert len(calls) == 1


@pytest.mark.anyio
async def test_idle_fallback_clients(phone, monkeypatch, capsys):
    import sys

    from agentic_os import bridge, cli

    monkeypatch.setattr(p, "ready", p.read)
    monkeypatch.setattr(
        a, "adb", lambda *args, **kwargs: "ERROR: could not get idle state."
    )
    monkeypatch.setattr(sys, "argv", ["aos", "inspect", phone, "--readable"])
    with pytest.raises(SystemExit):
        cli.main()
    payload = json.loads(capsys.readouterr().err)
    assert payload["reason"] == "ui_not_idle"
    assert payload["fallback"] == "screenshot"
    async with AsyncClient(
        transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
    ) as client:
        response = await client.post(
            f"/api/phones/{phone}/batch",
            json=[{"op": "inspect"}],
            headers={"Authorization": "Bearer " + p.api_token()},
        )
        assert response.status_code == 409
        assert response.json() == payload
    result = await bridge.server.call_tool("inspect_screen", {"phone": phone})
    assert result.isError and result.structuredContent == payload


def test_readable_marks_shared_targets_but_keeps_distinct_buttons():
    from agentic_os.cli import readable

    screen = a.parse_ui("""<hierarchy>
    <node text="Delete 1 item?" bounds="[0,0][100,20]"/>
    <node text="Delete" clickable="true" selected="true" bounds="[0,20][100,60]">
      <node bounds="[0,0][0,0]"><node text="Delete" bounds="[20,30][80,40]"/></node>
    </node>
    <node text="Delete" clickable="true" bounds="[0,60][100,80]"/>
    </hierarchy>""")
    assert readable(screen).splitlines()[1:] == [
        "  50,  10  Delete 1 item?",
        "  50,  40  Delete  (tap, selected)",
        "  50,  70  Delete  (tap)",
    ]


@pytest.mark.parametrize(
    "step",
    [
        {"op": "animations", "mode": "maybe"},
        {"op": "theme", "mode": "night"},
        {"op": "close", "package": "com.bad;echo"},
        {"op": "open", "url": "not a link"},
        {"op": "open", "url": "file:///sdcard/secret"},
        {"op": "open", "url": "myapp://settings", "reset_task": True},
        {"op": "open", "url": "myapp://settings", "package": "org.demo"},
        {"op": "open"},
        {"op": "push", "source": __file__, "destination": "/sdcard/../data/x"},
        {"op": "push", "source": __file__, "destination": "/data/x"},
        {"op": "push", "source": __file__, "destination": "/sdcard/Download/.."},
    ],
)
def test_invalid_app_actions(step):
    with pytest.raises(ValidationError):
        a.validate_local([{"op": "key", "key": "home"}, step])


def test_app_actions_and_log(phone, monkeypatch):
    import shlex

    from agentic_os import cli

    calls = []
    monkeypatch.setattr(p, "ready", p.read)
    monkeypatch.setattr(a, "adb", lambda _, *args, **kw: calls.append(args) or "")
    url = "myapp://settings?x=1&y=2"
    for args in [
        ["open", phone, "--url", url],
        ["close", phone, "org.example"],
        ["push", phone, __file__, "/sdcard/Download/"],
    ]:
        cli.dispatch(cli.parser().parse_args(args))
    assert calls[0][-1] == shlex.quote(url)
    assert calls[1] == ("shell", "am", "force-stop", "org.example")
    assert calls[2] == ("push", str(Path(__file__).resolve()), "/sdcard/Download/")
    assert len(p.events(phone)) == 3
    assert url not in str(p.events(phone)) and __file__ not in str(p.events(phone))
    with pytest.raises(ValidationError):
        a.validate(
            [{"op": "push", "source": __file__, "destination": "/sdcard/Download/"}]
        )
    p.control(phone, True)
    for step in [
        {"op": "close", "package": "org.example"},
        {"op": "animations", "mode": "off"},
        {"op": "theme", "mode": "dark"},
        {"op": "open", "url": url},
        {"op": "push", "source": __file__, "destination": "/sdcard/Download/"},
    ]:
        with pytest.raises(p.Error, match="Owner has control"):
            a.execute(phone, a.validate_local([step]))
    assert len(calls) == 3


@pytest.mark.anyio
async def test_animation_clients(phone, monkeypatch):
    from agentic_os import bridge, cli

    values = {}

    def settings(_, shell, command, verb, namespace, key, *args):
        assert (shell, command, namespace) == ("shell", "settings", "global")
        if verb == "put":
            values[key] = args[0]
        return values.get(key, "null")

    monkeypatch.setattr(p, "ready", p.read)
    monkeypatch.setattr(a, "adb", settings)
    assert (
        cli.dispatch(cli.parser().parse_args(["animations", phone]))["results"][0][
            "animations"
        ]
        == "on"
    )
    assert not values
    async with AsyncClient(
        transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
    ) as client:
        res = await client.post(
            f"/api/phones/{phone}/batch",
            headers={"Authorization": "Bearer " + p.api_token()},
            json=[{"op": "animations", "mode": "off"}],
        )
        assert res.json()["results"][0]["animations"] == "off"
        assert values == dict.fromkeys(a.SCALES, "0")
    result = await bridge.server.call_tool(
        "run_batch",
        {
            "phone": phone,
            "steps": [{"op": "animations"}, {"op": "animations", "mode": "on"}],
        },
    )
    assert values == dict.fromkeys(a.SCALES, "1")
    assert "off" in str(result)
    assert "Turned animations off" in str(p.events(phone))


@pytest.fixture()
def disposable(phone):
    meta = p.read(phone)
    avd = meta["avd"] + "_12345678"
    p.save(p.folder(phone) / "phone.json", dict(meta, avd=avd))
    directory = p.AVDS / (avd + ".avd")
    directory.mkdir()
    (directory / "userdata").write_bytes(b"test")
    ini = p.AVDS / (avd + ".ini")
    ini.touch()
    return avd, directory, ini


@pytest.mark.parametrize("missing", ["directory", "ini", None])
def test_delete_partial(phone, disposable, missing):
    import shutil

    from agentic_os import cli

    _, directory, ini = disposable
    other = p.AVDS / "aos_other_12345678.avd"
    other.mkdir()
    if missing == "directory":
        shutil.rmtree(directory)
    if missing == "ini":
        ini.unlink()
    assert p.deletion_info(phone)["bytes"] >= 0
    assert cli.dispatch(cli.parser().parse_args(["delete", phone, "--yes"])) == {
        "deleted": phone
    }
    assert other.exists() and not directory.exists() and not ini.exists()
    assert not p.folder(phone).exists() and phone not in p.names()


def test_delete_refusals(phone, disposable, monkeypatch):
    import io

    from agentic_os import cli

    avd, directory, ini = disposable
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(p.Error, match="Confirmation"):
        cli.dispatch(cli.parser().parse_args(["delete", phone]))
    with pytest.raises(p.Error, match="changed"):
        p.delete(phone, "different")
    p.control(phone, True)
    with pytest.raises(p.Error, match="Release owner"):
        p.delete(phone, avd)
    p.control(phone, False)
    for state in ("starting", "online"):
        monkeypatch.setattr(p, "state", lambda _, state=state: state)
        with pytest.raises(p.Error, match="Stop"):
            p.delete(phone, avd)
    assert directory.exists() and ini.exists()


@pytest.mark.anyio
async def test_dashboard_delete(phone, disposable):
    async with AsyncClient(
        transport=ASGITransport(app=build()), base_url="http://127.0.0.1:8765"
    ) as client:
        token = re.search(
            r'name="session" content="([^"]+)"', (await client.get("/")).text
        ).group(1)
        path = f"/api/phones/{phone}/delete"
        agent = {"Authorization": "Bearer " + p.api_token()}
        owner = {"Authorization": "Bearer " + token}
        data = {"avd": disposable[0], "confirm": phone}
        assert (await client.post(path, json=data, headers=agent)).status_code == 403
        assert (
            await client.post(path, json=dict(data, confirm="wrong"), headers=owner)
        ).status_code == 409
        assert (await client.get(path, headers=owner)).json()["name"] == phone
        assert (await client.post(path, json=data, headers=owner)).json() == {
            "deleted": phone
        }
