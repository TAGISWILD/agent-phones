"""One action vocabulary shared by the CLI, dashboard, REST and MCP."""

import math
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from . import phones as ph
from .phones import Error, adb

Coord = Annotated[int, Field(ge=0, le=10000)]


def non_blank_label(value: str) -> str:
    if not value.strip():
        raise ValueError("Provide a non-empty label or resource ID.")
    return value


Label = Annotated[
    str, Field(min_length=1, max_length=256), AfterValidator(non_blank_label)
]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Tap(Step):
    op: Literal["tap"]
    x: Coord
    y: Coord


class Swipe(Step):
    op: Literal["swipe"]
    x: Coord
    y: Coord
    x2: Coord
    y2: Coord
    ms: int = Field(default=300, ge=1, le=5000)


class Key(Step):
    op: Literal["key"]
    key: Literal[
        "back",
        "home",
        "recents",
        "enter",
        "delete",
        "power",
        "wake",
        "volume_up",
        "volume_down",
        "tab",
        "up",
        "down",
        "left",
        "right",
        "space",
        "escape",
    ]


class Text(Step):
    op: Literal["text"]
    text: str = Field(min_length=1, max_length=1000, pattern=r"^[ -~]+$")


Package = Annotated[
    str,
    Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$", max_length=200),
]


class Open(Step):
    op: Literal["open"]
    reset_task: bool = False
    package: Package | None = None
    url: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def check_target(self):
        if (self.package is None) == (self.url is None):
            raise ValueError("Choose one package or URL.")
        if self.url is not None:
            link = urlsplit(self.url)
            if (
                self.reset_task
                or not link.scheme
                or not link.hostname
                or link.scheme in {"file", "intent", "content", "javascript", "data"}
                or any(ch.isspace() or not ch.isprintable() for ch in self.url)
            ):
                raise ValueError(
                    "Use a web or app link with a host, without --reset-task."
                )
            _ = link.port
        return self


class Close(Step):
    op: Literal["close"]
    package: Package


class Animations(Step):
    op: Literal["animations"]
    mode: Literal["on", "off", "status"] = "status"


class Theme(Step):
    op: Literal["theme"]
    mode: Literal["dark", "light"]


class Push(Step):
    op: Literal["push"]
    source: str = Field(min_length=1)
    destination: str = Field(pattern=r"^/sdcard/[a-zA-Z0-9_. /-]+$", max_length=1024)

    @field_validator("destination")
    @classmethod
    def shared_path(cls, value):
        if any(
            part in ("", ".", "..") for part in value.removesuffix("/").split("/")[2:]
        ):
            raise ValueError("Use a path inside /sdcard without traversal.")
        return value

    @field_validator("source")
    @classmethod
    def local_file(cls, value):
        path = Path(value).expanduser().resolve()
        if not path.is_file():
            raise ValueError("Choose a regular file.")
        return str(path)


class Find(Step):
    op: Literal["wait_for"]
    label: Label
    timeout: int = Field(default=8, ge=0, le=30)


class Click(Step):
    op: Literal["click"]
    label: Label
    timeout: int | None = Field(default=None, ge=0, le=30)
    scroll: Literal["down", "up"] | None = None
    max_swipes: int = Field(default=5, ge=1, le=10)


class Inspect(Step):
    op: Literal["inspect"]


class Wait(Step):
    op: Literal["wait"]
    ms: int = Field(ge=1, le=10000)


Action = Annotated[
    Tap
    | Swipe
    | Key
    | Text
    | Open
    | Close
    | Animations
    | Theme
    | Find
    | Click
    | Inspect
    | Wait,
    Field(discriminator="op"),
]
Batch = Annotated[list[Action], Field(min_length=1, max_length=100)]
validate = TypeAdapter(Batch).validate_python
# Only the local CLI may select files from the host filesystem.
LocalAction = Annotated[Action | Push, Field(discriminator="op")]
validate_local = TypeAdapter(
    Annotated[list[LocalAction], Field(min_length=1, max_length=100)]
).validate_python
KEYS = {
    "recents": "APP_SWITCH",
    "delete": "DEL",
    "wake": "WAKEUP",
    **{i: "DPAD_" + i.upper() for i in ("up", "down", "left", "right")},
}


def parse_ui(xml):
    if "could not get idle state" in xml and "<hierarchy" not in xml:
        raise Error(
            "Android did not reach an idle state. Try aos animations <phone> off or request a screenshot.",
            reason="ui_not_idle",
            fallback="screenshot",
        )
    try:
        root = ET.fromstring(xml[: xml.index("</hierarchy>") + 12])
    except (ValueError, ET.ParseError):
        raise Error(
            "Android returned no readable UI. Try again or capture a screenshot."
        ) from None
    nodes = []
    # Keep the nearest clickable ancestor for duplicate accessibility labels.
    # Indices refer only to this snapshot, never to a later screen.
    targets = {}
    clips = {}
    outside = []
    for n in root.iter("node"):
        a = n.attrib
        bounds = [int(b) for b in re.findall(r"-?\d+", a.get("bounds", ""))]
        if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            # A skipped wrapper must not discard the ancestor's visible area.
            for child in n:
                targets[child] = targets.get(n)
                clips[child] = clips.get(n)
            continue
        # Android often omits off-screen rows altogether. Some providers
        # expose unclipped children beyond a scrolling parent's rectangle.
        clip = clips.get(n)
        if clip:
            l, t, r, b = bounds
            bounds = [
                max(l, clip[0]),
                max(t, clip[1]),
                min(r, clip[2]),
                min(b, clip[3]),
            ]
        offscreen = bounds[0] >= bounds[2] or bounds[1] >= bounds[3]
        target = len(nodes) if a.get("clickable") == "true" else targets.get(n)
        for child in n:
            targets[child] = target
            clips[child] = (
                bounds
                if n in root or a.get("scrollable") == "true" or offscreen
                else clip
            )
        text = a.get("text", "") if a.get("password") != "true" else ""
        desc = a.get("content-desc", "") if a.get("password") != "true" else ""
        flags = [
            f
            for f in ("clickable", "scrollable", "focused", "checked", "selected")
            if a.get(f) == "true"
        ]
        if not (text or desc or flags or a.get("resource-id")):
            continue
        (outside if offscreen else nodes).append(
            {
                "text": text,
                "description": desc,
                "id": a.get("resource-id", ""),
                "role": a.get("class", "").split(".")[-1],
                "bounds": bounds,
                "flags": flags,
                **({"click_target": target} if target is not None else {}),
            }
        )
    return {
        "package": next((n.get("package") for n in root.iter("node")), None),
        "nodes": nodes,
        **({"outside": outside} if outside else {}),
    }


def snapshot(p, actor):
    # Android can report a transient null hierarchy during an app transition.
    for attempt in range(2):
        ph.allowed(p["name"], actor)
        try:
            screen = parse_ui(
                adb(p, "exec-out", "uiautomator", "dump", "/dev/tty", timeout=18)
            )
        except Error as exc:
            ph.allowed(p["name"], actor)
            if attempt:
                if isinstance(exc.__cause__, subprocess.TimeoutExpired):
                    raise Error(
                        "Android UI dump timed out. Request a screenshot to inspect the display.",
                        reason="ui_dump_timeout",
                        fallback="screenshot",
                    ) from exc
                if "could not get idle state" in str(exc):
                    raise Error(
                        "Android did not reach an idle state. Try aos animations <phone> off or request a screenshot.",
                        reason="ui_not_idle",
                        fallback="screenshot",
                    ) from exc
                raise
            time.sleep(0.4)
        else:
            ph.allowed(p["name"], actor)
            return screen


def match_indices(nodes, label):
    needle = label.casefold()
    if not needle.strip():
        raise Error("Provide a non-empty label or resource ID.")
    exact, short = [], []
    for i, node in enumerate(nodes):
        rid = node["id"].casefold()
        if needle in (node["text"].casefold(), node["description"].casefold(), rid):
            exact.append(i)
        elif rid.partition(":id/")[2] == needle:
            short.append(i)
    # Preserve exact text and full-ID behavior before considering shorthand.
    return exact or short


def locate(nodes, label):
    matches = match_indices(nodes, label)
    if not matches:
        return None
    if len(matches) > 1:
        targets = {nodes[i].get("click_target", i) for i in matches}
        if len(targets) != 1:
            raise Error(
                "Multiple matches on screen. Use a unique full resource ID or inspect and tap by coordinates."
            )
        index = targets.pop()
    else:
        index = matches[0]
    l, t, r, b = nodes[index]["bounds"]
    return [(l + r) // 2, (t + b) // 2]


def scroll_region(nodes):
    # Nested Android lists may expose the same scroll area more than once.
    regions = {tuple(n["bounds"]) for n in nodes if "scrollable" in n["flags"]}
    if len(regions) > 1:
        raise Error(
            "No visible match. Multiple scroll areas are available. Swipe the intended list manually and retry."
        )
    if not regions:
        raise Error(
            "No visible match. Android reports no scrollable area on this screen."
        )
    l, t, r, b = regions.pop()
    if b - t < 100 or r - l < 30 or min(l, t) < 0:
        raise Error("No visible match. Swipe the intended list manually and retry.")
    return ((l + r) // 2, t + (b - t) // 5, b - (b - t) // 5)


def find_on_screen(p, step, actor):
    name = p["name"]
    direction = step.scroll if isinstance(step, Click) else None
    # Scrolling is separately bounded, since one Android dump can take seconds.
    timeout = step.timeout if step.timeout is not None else (30 if direction else 8)
    deadline = time.monotonic() + timeout
    seen = set()
    swipes = 0
    package = None
    while True:
        ph.allowed(name, actor)
        screen = snapshot(p, actor)
        nodes = screen["nodes"]
        if swipes and screen["package"] != package:
            raise Error(
                "App changed while scrolling. Inspect the current screen before retrying."
            )
        package = screen["package"]
        point = locate(nodes, step.label)
        if point:
            if isinstance(step, Click):
                ph.allowed(name, actor)
                send_input(p, "tap", *point)
            return {"center": point, **({"swipes": swipes} if direction else {})}
        if direction:
            if time.monotonic() >= deadline:
                raise Error(
                    f"No visible match. Scroll search timed out after {swipes} swipe(s) {direction}."
                )
            if swipes >= step.max_swipes:
                raise Error(
                    f"No visible match after {swipes} swipe(s) {direction}. Reached the scroll limit."
                )
            x, top, bottom = scroll_region(nodes)
            signature = tuple(
                (n["id"], n["text"], n["description"], tuple(n["bounds"]))
                for n in nodes
            )
            if signature in seen:
                raise Error(
                    f"No visible match after scrolling {direction}. The same screen appeared again. Try the opposite direction or check the label."
                )
            seen.add(signature)
            start, end = (bottom, top) if direction == "down" else (top, bottom)
            ph.allowed(name, actor)
            send_input(p, "swipe", x, start, x, end, 450)
            swipes += 1
            time.sleep(0.35)
            continue
        if time.monotonic() >= deadline:
            if match_indices(screen.get("outside", []), step.label):
                message = "A matching element is off-screen, outside the visible area."
            else:
                message = (
                    "No match in the visible UI. Android may omit off-screen items."
                )
            if any("scrollable" in n["flags"] for n in nodes):
                message += ' This screen scrolls. Swipe first or use click --scroll down or --scroll up (batch field "scroll").'
            else:
                message += " Check the text, description, or full or short resource ID with inspect."
            raise Error(message)
        time.sleep(0.25)


def send_input(p, *args):
    result = adb(p, "shell", shlex.join(["input", *map(str, args)]))
    if result:
        raise Error("Android could not deliver the input.")


class LaunchCrash(Error):
    """Android accepted the intent but recorded a crash during startup."""


def crash_records(phone, package):
    output = adb(phone, "shell", "dumpsys", "activity", "exit-info", package)
    crashes = {}
    for entry in output.split("ApplicationExitInfo #")[1:]:
        process = re.search(r"process=(\S+) reason=(\d+) ", entry)
        stamp = re.search(r"timestamp=(.+?) pid=(\d+)", entry)
        if not stamp or not process or process[1] != package:
            continue
        # ApplicationExitInfo may record EXIT_SELF with a crash description.
        if process[2] in {"4", "5"} or "description=crash " in entry:
            crashes[stamp.groups()] = {
                "4": "REASON_CRASH",
                "5": "REASON_CRASH_NATIVE",
            }.get(process[2], "crash description")
    return crashes


SCALES = (
    "window_animation_scale",
    "transition_animation_scale",
    "animator_duration_scale",
)


def animation_settings(p, mode, actor):
    scales = {}
    for key in SCALES:
        if mode != "status":
            ph.allowed(p["name"], actor)
            adb(
                p,
                "shell",
                "settings",
                "put",
                "global",
                key,
                "1" if mode == "on" else "0",
            )
        ph.allowed(p["name"], actor)
        raw = adb(p, "shell", "settings", "get", "global", key).strip()
        try:
            value = 1.0 if raw == "null" else float(raw)
        except ValueError as exc:
            raise Error("Invalid Android animation scale.") from exc
        if not math.isfinite(value) or value < 0:
            raise Error("Invalid Android animation scale.")
        scales[key] = value
    values = set(scales.values())
    actual = "off" if values == {0} else "on" if all(values) else "mixed"
    if mode != "status" and values != {int(mode == "on")}:
        raise Error("Android did not confirm all animation scales.")
    return {"animations": actual, "scales": scales}


def perform(p, s, actor):
    name = p["name"]
    if isinstance(s, Tap):
        send_input(p, "tap", s.x, s.y)
    elif isinstance(s, Swipe):
        send_input(p, "swipe", s.x, s.y, s.x2, s.y2, s.ms)
    elif isinstance(s, Key):
        send_input(p, "keyevent", "KEYCODE_" + KEYS.get(s.key, s.key.upper()))
    elif isinstance(s, Text):
        # Android interprets %s as a space even inside quoted arguments.
        for i, part in enumerate(s.text.split("%")):
            ph.allowed(name, actor)
            if i:
                send_input(p, "text", "%")
            if part:
                send_input(p, "text", part.replace(" ", "%s"))
    elif isinstance(s, Animations):
        return animation_settings(p, s.mode, actor)
    elif isinstance(s, Theme):
        return ph.set_theme(p, s.mode, actor)
    elif isinstance(s, Close):
        adb(p, "shell", "am", "force-stop", s.package)
    elif isinstance(s, Push):
        adb(p, "push", s.source, s.destination, timeout=120)
    elif isinstance(s, Open) and s.url is not None:
        result = adb(
            p,
            "shell",
            "am",
            "start",
            "-W",
            "-a",
            "android.intent.action.VIEW",
            "-d",
            shlex.quote(s.url),
            timeout=25,
        )
        if "Error:" in result or "Status: timeout" in result:
            raise Error("Android could not open this link.")
    elif isinstance(s, Open):
        activity = adb(
            p,
            "shell",
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            s.package,
        ).splitlines()
        if not activity or not activity[-1].startswith(s.package + "/"):
            raise Error("No launcher activity found for " + s.package)
        # Explicit test setup only. NEW_TASK | CLEAR_TASK resets navigation,
        # while preserving installed app data.
        flags = ["-f", "0x10008000"] if s.reset_task else []
        before = crash_records(p, s.package)
        ph.allowed(name, actor)
        result = adb(
            p,
            "shell",
            "am",
            "start",
            "-W",
            *flags,
            "-n",
            shlex.quote(activity[-1]),
            timeout=25,
        )
        # am can return "Status: ok" even when initialization failed.
        time.sleep(0.35)
        after = crash_records(p, s.package)
        new = after.keys() - before.keys()
        if new:
            reasons = ", ".join(sorted({after[key] for key in new}))
            raise LaunchCrash(f"{s.package} crashed during startup ({reasons})")
        if "Error" in result or "Status: timeout" in result:
            raise Error(result)
    elif isinstance(s, Inspect):
        screen = snapshot(p, actor)
        screen.pop("outside", None)
        return screen
    elif isinstance(s, (Find, Click)):
        return find_on_screen(p, s, actor)
    elif isinstance(s, Wait):
        until = time.monotonic() + s.ms / 1000
        while (remaining := until - time.monotonic()) > 0:
            ph.allowed(name, actor)
            time.sleep(min(0.1, remaining))
    return {}


def describe(s):
    if isinstance(s, Key):
        return "Pressed " + s.key.replace("_", " ").title()
    if isinstance(s, Open):
        return "Opened " + s.package if s.package else "Opened link"
    if isinstance(s, Animations):
        return (
            "Read animation scales"
            if s.mode == "status"
            else "Turned animations " + s.mode
        )
    if isinstance(s, Theme):
        return "Set Android to " + s.mode + " mode"
    if isinstance(s, Close):
        return "Force-stopped " + s.package
    if isinstance(s, Push):
        return "Copied file to shared storage"
    if isinstance(s, Tap):
        return f"Tapped ({s.x}, {s.y})"
    return {
        "click": "Tapped element",
        "swipe": "Swiped",
        "inspect": "Inspected screen",
        "wait_for": "Located element",
        "text": "Typed text",
        "wait": "Waited",
    }[s.op]


def execute(name, steps, actor="agent"):
    ph.read(name)
    results = []
    with ph.lock(ph.folder(name) / "input.lock"):
        for i, s in enumerate(steps, 1):
            try:
                ph.allowed(name, actor)
                title = {
                    "open": "Open app or link",
                    "push": "Copy file",
                    "theme": "Phone theme",
                    "animations": "Android animations",
                    "close": "Force-stop app",
                    "key": "Press key",
                    "tap": "Tap screen",
                    "click": "Tap element",
                    "inspect": "Read screen",
                    "wait_for": "Find element",
                    "swipe": "Swipe screen",
                    "text": "Enter text",
                    "wait": "Wait",
                }[s.op]
                detail = f"Step {i} of {len(steps)}"
                if isinstance(s, Open) and s.package:
                    detail += " · " + s.package[:80]
                if isinstance(s, Key):
                    detail += " · " + s.key
                with ph.working(
                    name,
                    actor,
                    title,
                    detail,
                    int((i - 1) * 100 / len(steps)) if len(steps) > 1 else None,
                ):
                    data = perform(ph.ready(name), s, actor)
            except Error as exc:
                message = (
                    str(exc)
                    if isinstance(exc, LaunchCrash)
                    else s.op.replace("_", " ").title() + " failed"
                )
                ph.event(name, actor, message, False)
                raise Error(
                    f"Step {i} ({s.op}): {exc}",
                    completed_steps=len(results),
                    failed_step=i,
                    failed_op=s.op,
                    recovery=(
                        "Wait for control if needed, then inspect the current screen. "
                        "The failed step may have changed it. Do not replay the batch."
                    ),
                    **exc.details,
                ) from exc
            ph.event(name, actor, describe(s))
            results.append({"op": s.op, **data})
    return {"phone": name, "results": results}


def screenshot(name, actor="agent", preview=False):
    if actor != "dashboard":
        ph.allowed(name, actor)
    p = ph.ready(name)
    if not preview:
        data = adb(p, "exec-out", "screencap", "-p", raw=True)
        if not data.startswith(b"\x89PNG"):
            raise Error("Cannot capture display")
        return data
    data = adb(p, "exec-out", "screencap", "-j", raw=True, timeout=6)
    if not data.startswith(b"\xff\xd8"):
        raise Error("Waiting for display")
    return data


def install(name, path, actor="agent"):
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != ".apk":
        raise Error("Expected an APK file.")
    ph.read(name)
    with ph.lock(ph.folder(name) / "input.lock"):
        ph.allowed(name, actor)
        with ph.working(
            name, actor, "Install APK", f"{path.stat().st_size / 1e6:.1f} MB on Android"
        ):
            result = adb(ph.ready(name), "install", "-r", str(path), timeout=240)
            if "Success" not in result:
                raise Error(result)
        ph.event(name, actor, "Installed APK")
    return {"installed": True}


def packages(name, actor="agent"):
    ph.allowed(name, actor)
    return sorted(
        {
            line.split("/")[0]
            for line in adb(
                ph.ready(name),
                "shell",
                "cmd",
                "package",
                "query-activities",
                "--components",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
            ).splitlines()
            if "/" in line
        }
    )


def logs(name, lines=100):
    ph.allowed(name, "agent")
    if not 1 <= lines <= 1000:
        raise Error("Choose 1 to 1000 log lines.")
    return adb(ph.ready(name), "logcat", "-d", "-t", str(lines))
