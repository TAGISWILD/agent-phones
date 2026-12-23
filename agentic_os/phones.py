"""Local, persistent phone registry. Each AVD is independent of Android Studio."""

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .host import HOST, background_options, emulator_process, lock, sdk_command

ROOT = Path(os.environ.get("AOS_HOME", "~/.agentic-os")).expanduser().resolve()
AVDS = ROOT / "avd"
IMAGE = HOST.image()
PLAY_IMAGE = HOST.image(play_store=True)
SDK = HOST.sdk(Path.home(), os.environ)
ADB = str(SDK / "platform-tools" / HOST.executable("adb"))
EMU = str(SDK / "emulator" / HOST.executable("emulator"))
MANAGER = str(HOST.command_tool(SDK, "avdmanager"))
SDKMANAGER = str(HOST.command_tool(SDK, "sdkmanager"))


class Error(Exception):
    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details

    def payload(self):
        return {"error": str(self), **self.details}


def initialize():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    AVDS.mkdir(mode=0o700, exist_ok=True)


def image_installed(image):
    return bool(image) and SDK.joinpath(*image.split(";"), "system.img").is_file()


def free_gib():
    return round(shutil.disk_usage(ROOT).free / 2**30, 1)


def doctor():
    result = {
        "platform": HOST.label,
        "machine": HOST.machine,
        "abi": HOST.abi,
        "accelerator": HOST.acceleration,
        "sdk": str(SDK),
        "storage": str(ROOT),
        "free_gib": free_gib(),
        "tools": {p: os.access(p, os.X_OK) for p in (ADB, EMU, MANAGER, SDKMANAGER)},
        "image": IMAGE,
        "installed": image_installed(IMAGE),
        "play_store_image": PLAY_IMAGE,
        "play_store_installed": image_installed(PLAY_IMAGE),
    }

    if HOST.warning:
        result["warning"] = HOST.warning
    if Path(EMU).is_file():
        try:
            check = run(EMU, "-accel-check", timeout=8)
            result["acceleration_check"] = check
        except Error as exc:
            result["acceleration_check"] = str(exc)
    return result


def setup(play_store=False):
    if HOST.warning:
        raise Error(HOST.warning)
    image = PLAY_IMAGE if play_store else IMAGE
    if not Path(SDKMANAGER).is_file():
        raise Error(
            f"Install Android SDK command-line tools and set ANDROID_HOME. Expected {SDKMANAGER}"
        )
    # Only request missing packages. Updating an SDK in use can interrupt other AVDs.
    packages = [
        package
        for package, tool in (("platform-tools", ADB), ("emulator", EMU))
        if not Path(tool).is_file()
    ]
    if not image_installed(image):
        packages.append(image)
    if packages:
        # Keep SDK license prompts interactive. Reserve stdout for the JSON result.
        proc = subprocess.run(
            sdk_command([SDKMANAGER, f"--sdk_root={SDK}", *packages]),
            env=env(),
            stdout=sys.stderr,
            check=False,
        )
        if proc.returncode:
            raise Error(
                f"sdkmanager exited with {proc.returncode}. Check the installer output."
            )
    if not image_installed(image) or not all(
        Path(path).is_file() for path in (ADB, EMU, MANAGER)
    ):
        raise Error(
            "Android SDK setup incomplete. Check sdkmanager output and run aos doctor."
        )
    return doctor()


def run(*args, timeout=15, raw=False, stdin=None):
    try:
        proc = subprocess.run(
            sdk_command(args),
            check=False,
            input=stdin,
            capture_output=True,
            timeout=timeout,
            env=env(),
            **(
                {"creationflags": subprocess.CREATE_NO_WINDOW}
                if os.name == "nt"
                else {}
            ),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error(f"{Path(args[0]).name} unavailable or timed out") from exc
    if proc.returncode:
        message = (proc.stderr or proc.stdout).decode(errors="replace").strip()[-500:]
        raise Error(message or f"{Path(args[0]).name} exited with {proc.returncode}")
    return proc.stdout if raw else proc.stdout.decode(errors="replace").strip()


def env():
    return dict(
        os.environ,
        ANDROID_AVD_HOME=str(AVDS),
        ANDROID_HOME=str(SDK),
        ANDROID_SDK_ROOT=str(SDK),
    )


def folder(name):
    if HOST.windows and re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", name):
        raise Error("This phone ID is reserved by Windows.")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", name):
        raise Error(
            "Use a lowercase phone ID starting with a letter, up to 31 letters, digits, _ or -."
        )
    return ROOT / "phones" / name


def retry(action):
    """Windows briefly denies access to a file while another process replaces it."""
    for attempt in range(8):
        try:
            return action()
        except PermissionError:
            if not HOST.windows or attempt == 7:
                raise
            time.sleep(0.02 * (attempt + 1))


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    # A reader can block replacement, even under a writer lock.
    retry(lambda: temp.replace(path))


def load(path):
    # Readers take no lock, so a concurrent save can deny the open.
    return retry(lambda: json.loads(path.read_text(encoding="utf-8")))


def read(name):
    try:
        return load(folder(name) / "phone.json")
    except FileNotFoundError:
        raise Error(f"Unknown phone: {name}") from None


def names():
    return sorted(p.parent.name for p in (ROOT / "phones").glob("*/phone.json"))


def owner(name):
    return (folder(name) / "owner").exists()


def allowed(name, actor):
    controlled = owner(name)
    if controlled and actor != "owner":
        raise Error("Owner has control. Wait for the owner to release the phone.")
    if actor == "owner" and not controlled:
        raise Error("Take control first.")


def event(name, actor, action, ok=True):
    path = folder(name) / "activity.json"
    with lock(path.with_suffix(".lock")):
        history = events(name)
        history.insert(
            0, {"time": time.time(), "actor": actor, "action": action, "ok": ok}
        )
        save(path, history[:100])


def events(name):
    try:
        return load(folder(name) / "activity.json")
    except FileNotFoundError:
        return []


def control(name, take):
    read(name)
    path = folder(name) / "owner"
    if take:
        with lock(ROOT / "registry.lock"):
            read(name)
            path.touch()
        # A running batch yields at its next action boundary.
        with lock(path.parent / "input.lock"):
            pass
    else:
        path.unlink(missing_ok=True)
    event(name, "owner", "Took control" if take else "Released control")
    return status(name)


def create(name, agent=None, *, play_store=False):
    base = folder(name)
    agent = agent or name
    if not agent.strip() or len(agent) > 40:
        raise Error("Agent label must be 1 to 40 characters.")
    with lock(ROOT / "registry.lock"):
        if name in names():
            raise Error("Phone already exists.")
        image = PLAY_IMAGE if play_store else IMAGE
        if not image:
            raise Error(f"No Android image known for {HOST.machine}.")
        if not image_installed(image):
            option = " --play-store" if play_store else ""
            raise Error(f"Missing Android image {image}. Run aos setup{option}.")
        avd = "aos_" + name + "_" + secrets.token_hex(4)
        run(
            MANAGER,
            "create",
            "avd",
            "-n",
            avd,
            "-k",
            image,
            "-d",
            "pixel_7" if play_store else "medium_phone",
            stdin=b"no\n",
            timeout=90,
        )
        path = AVDS / (avd + ".avd") / "config.ini"
        config = dict(
            line.split("=", 1)
            for line in path.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        config = {k.strip(): v.strip() for k, v in config.items()}
        config.update(
            {
                "hw.lcd.width": "720",
                "hw.lcd.height": "1600",
                "hw.lcd.density": "320",
                "hw.ramSize": "2048",
                "hw.cpu.ncore": "2",
                "disk.dataPartition.size": "6G",
                "hw.keyboard": "yes",
                "hw.gpu.enabled": "yes",
                "hw.gpu.mode": "auto",
                "hw.sdCard": "no",
                "showDeviceFrame": "no",
                "skin.name": "720x1600",
                "skin.path": "_no_skin",
            }
        )
        if play_store:
            config["PlayStore.enabled"] = "yes"
        path.write_text(
            "".join(f"{k.strip()}={v.strip()}\n" for k, v in config.items()),
            encoding="utf-8",
        )
        base.mkdir(parents=True, exist_ok=True)
        save(
            base / "phone.json",
            {
                "name": name,
                "avd": avd,
                "agent": agent,
                "port": None,
                "pid": None,
                "play_store": play_store,
            },
        )
        event(name, "system", "Phone created")
    return status(name)


def adb(phone, *args, **kwargs):
    return run(ADB, "-s", f"emulator-{phone['port']}", *args, **kwargs)


def matched(phone):
    if not phone["port"]:
        return False
    try:
        return (
            adb(phone, "emu", "avd", "name", timeout=3).splitlines()[0].strip()
            == phone["avd"]
        )
    except (Error, IndexError):
        return False


def state(phone):
    if matched(phone):
        try:
            if adb(phone, "shell", "getprop", "sys.boot_completed", timeout=3) == "1":
                return "online"
        except Error:
            pass
        return "starting"
    if phone["pid"]:
        try:
            if emulator_process(phone["pid"], phone["avd"], run):
                return "starting"
        except Error:
            pass
    return "offline"


def emulator_exit(base):
    generic = "Emulator exited. Check the phone's emulator.log for details."
    try:
        with (base / "emulator.log").open("rb") as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - 65536))
            tail = log.read(65536).decode(errors="replace")
    except OSError:
        return generic

    marker = "not enough space to create userdata partition"
    if marker not in tail.lower():
        return generic
    # Only return numeric capacities, never log lines or personal paths.
    failure = tail.lower().rsplit(marker, 1)[1][:2048]
    size = r"(\d+(?:\.\d+)?)\s*([kmgt]i?b)\b"
    available = re.search(r"\bavailable\s*:?\s*" + size, failure)
    required = re.search(r"\b(?:need(?:ed|s)?|required)\s*:?\s*" + size, failure)
    message = "Not enough space to create the userdata partition."
    if available and required:
        message += (
            f" {available[1]} {available[2].upper()} available,"
            f" {required[1]} {required[2].upper()} required."
        )
    return message + " Free space on the AVD volume and start again."


def status(name):
    p = read(name)
    current = state(p)
    return {
        "name": name,
        "agent": p["agent"],
        "owner": owner(name),
        "state": current,
        **(
            {"start_error": emulator_exit(folder(name))}
            if current == "offline" and p["pid"]
            else {}
        ),
        "serial": f"emulator-{p['port']}" if p["port"] else None,
        "android": "16",
        "play_store": p.get("play_store", False),
        "width": 720,
        "height": 1600,
    }


def ready(name):
    phone = read(name)
    if not matched(phone):
        raise Error("Phone is offline or still starting.")
    return phone


def freeport():
    reserved = {read(n)["port"] for n in names()}
    for port in range(5554, 5682, 2):
        if port in reserved:
            continue
        try:
            with socket.socket() as a, socket.socket() as b:
                a.bind(("127.0.0.1", port))
                b.bind(("127.0.0.1", port + 1))
                return port
        except OSError:
            continue
    raise Error("No free Android emulator ports.")


def start(name, wait=True, actor="agent"):
    base = folder(name)
    with lock(ROOT / "registry.lock"):
        p = read(name)
        if actor != "owner":
            allowed(name, actor)
        if state(p) == "offline":
            p["port"] = freeport()
            run(ADB, "start-server")
            with (base / "emulator.log").open("wb") as logfile:
                proc = subprocess.Popen(
                    [
                        EMU,
                        "-avd",
                        p["avd"],
                        "-port",
                        str(p["port"]),
                        "-no-window",
                        "-no-snapshot",
                        "-no-boot-anim",
                        "-no-audio",
                        "-camera-front",
                        "none",
                        "-camera-back",
                        "none",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=logfile,
                    stderr=subprocess.STDOUT,
                    env=env(),
                    **background_options(),
                )
            p["pid"] = proc.pid
            save(base / "phone.json", p)
            event(name, actor, "Started phone")
    if wait:
        for _ in range(120):
            s = state(p)
            if s == "online":
                break
            if s == "offline":
                raise Error(emulator_exit(base))
            time.sleep(1)
        else:
            raise Error("Still booting. Check aos list.")
    return status(name)


def stop(name, actor="agent"):
    read(name)
    with lock(folder(name) / "input.lock"), lock(ROOT / "registry.lock"):
        if actor != "owner":
            allowed(name, actor)
        p = read(name)
        if state(p) != "offline":
            phone = ready(name)
            if state(p) == "online":
                adb(phone, "shell", "sync", timeout=30)
            adb(ready(name), "emu", "kill")
            for _ in range(60):
                if state(p) == "offline":
                    break
                time.sleep(0.25)
            else:
                raise Error("Shutdown still pending.")
        p.update(port=None, pid=None)
        save(folder(name) / "phone.json", p)
        event(name, actor, "Stopped phone")
    return status(name)


def api_token():
    with lock(ROOT / "token.lock"):
        path = ROOT / "api-token"
        if not path.is_file():
            path.write_text(secrets.token_urlsafe(32))
            if not HOST.windows:
                path.chmod(0o600)
        return path.read_text(encoding="utf-8").strip()


def report(name, title, detail="", percent=None, state="running", source=None):
    """Publish safe display text without exposing shell arguments or app data."""
    if source is None:
        source = "mac" if HOST.system == "Darwin" else "host"
    read(name)
    if not title.strip() or len(title) > 100 or len(detail) > 140:
        raise Error("Provide a brief task title and detail.")
    if state not in ("running", "done", "failed") or (
        percent is not None and not 0 <= percent <= 100
    ):
        raise Error(
            "Expected running, done, or failed, and a percentage from 0 to 100."
        )
    path = folder(name) / (source + ".json")
    item = {
        "title": title,
        "detail": detail,
        "percent": percent,
        "state": state,
        "time": time.time(),
        "source": source,
    }
    with lock(path.with_suffix(".lock")):
        save(path, item)
    return item


def progress(name):
    read(name)
    items = []
    for source in ("mac" if HOST.system == "Darwin" else "host", "android"):
        try:
            item = load(folder(name) / (source + ".json"))
        except FileNotFoundError:
            continue
        age = time.time() - item["time"]
        if item["state"] == "running":
            if age > 300:
                continue
        elif age > 15:
            continue
        items.append(item)
    return sorted(items, key=lambda x: x["time"], reverse=True)


@contextmanager
def working(name, actor, title, detail="", percent=None):
    if actor != "agent":
        yield
        return
    report(name, title, detail, percent, source="android")
    try:
        yield
    except Exception:
        report(name, title, "Action stopped", None, "failed", "android")
        raise
    else:
        report(name, title, detail, 100, "done", "android")


def set_theme(phone, mode, actor):
    value = "yes" if mode == "dark" else "no"
    adb(phone, "shell", "cmd", "uimode", "night", value)
    allowed(phone["name"], actor)
    result = adb(ready(phone["name"]), "shell", "cmd", "uimode", "night")
    if f"night mode: {value}" not in result.lower():
        raise Error("Android did not confirm the theme. Try Display settings.")
    return {"theme": mode}


def deletion_paths(name):
    base = folder(name)
    p = read(name)
    avd = p["avd"]
    if p["name"] != name or not re.fullmatch(
        r"aos_" + re.escape(name) + r"_[0-9a-f]{8}", avd
    ):
        raise Error("Unexpected AVD identity. Refusing to delete.")
    directory = AVDS / (avd + ".avd")
    ini = AVDS / (avd + ".ini")
    for path in (base.parent, base, AVDS, directory, ini):
        if path.is_symlink() or path.resolve() != path:
            raise Error("Refusing to delete a linked storage path.")
    if owner(name):
        raise Error("Release owner control before deleting this phone.")
    if state(p) != "offline" or (directory / "hardware-qemu.ini.lock").exists():
        raise Error("Stop the phone before deleting it.")
    return avd, directory, ini, base


def deletion_info(name):
    with lock(ROOT / "registry.lock"):
        avd, directory, ini, base = deletion_paths(name)
        size = ini.stat().st_size if ini.exists() else 0
        for root in (directory, base):
            for path in root.rglob("*"):
                if not path.is_symlink() and path.is_file():
                    stat = path.stat()
                    size += (
                        stat.st_blocks * 512
                        if hasattr(stat, "st_blocks")
                        else stat.st_size
                    )
        return {"name": name, "avd": avd, "bytes": size}


def delete(name, expected_avd):
    # Keep metadata until the AVD is gone so interrupted removal can be retried.
    with lock(ROOT / "registry.lock"):
        avd, directory, ini, base = deletion_paths(name)
        if avd != expected_avd:
            raise Error("Phone changed. Confirm deletion again.")
        if directory.exists():
            shutil.rmtree(directory)
        ini.unlink(missing_ok=True)
        shutil.rmtree(base)
    return {"deleted": name}
