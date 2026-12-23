import argparse
import json
import sys
from pathlib import Path

from . import phones as ph


def parser():
    root = argparse.ArgumentParser(
        prog="aos",
        description="Local Android phones for agents and their owner. Output is JSON.",
    )
    sub = root.add_subparsers(dest="cmd", required=True)
    for name in ("doctor", "list", "mcp", "token"):
        sub.add_parser(name)
    setup = sub.add_parser(
        "setup", help="Install missing SDK packages for this computer"
    )
    setup.add_argument(
        "--play-store",
        action="store_true",
        help="Use the Play Store image instead of Google APIs",
    )
    report = sub.add_parser("report", help="Show a background task on the dashboard")
    report.add_argument("phone")
    report.add_argument("title")
    report.add_argument("--detail", default="")
    report.add_argument("--percent", type=int)
    report.add_argument(
        "--state", choices=["running", "done", "failed"], default="running"
    )
    serve = sub.add_parser("serve", help="Launch dashboard and REST on 127.0.0.1")
    serve.add_argument("--port", default=8765, type=int)
    for name in (
        "create",
        "start",
        "stop",
        "take",
        "release",
        "apps",
        "install",
        "logs",
        "screenshot",
        "inspect",
        "open",
        "animations",
        "theme",
        "close",
        "push",
        "delete",
        "tap",
        "click",
        "swipe",
        "key",
        "text",
        "batch",
        "activity",
    ):
        p = sub.add_parser(name)
        p.add_argument("phone")
        if name == "create":
            p.add_argument("--agent")
            p.add_argument(
                "--play-store",
                action="store_true",
                help="Create a separate phone with the official Google Play image",
            )
        elif name == "start":
            p.add_argument("--no-wait", action="store_true")
        elif name == "batch":
            p.add_argument("file", help="JSON array file, or - for stdin")
        elif name == "install":
            p.add_argument("apk")
        elif name == "screenshot":
            p.add_argument("output", type=Path)
        elif name == "logs":
            p.add_argument("--lines", type=int, default=100)
        elif name == "inspect":
            p.add_argument(
                "--readable",
                action="store_true",
                help="Print labels, IDs and center coordinates, one control per line",
            )
        elif name == "click":
            p.add_argument(
                "label",
                help="Exact text, description, full resource ID or short ID such as timer_setup_digit_1",
            )
            p.add_argument(
                "--scroll",
                choices=["up", "down"],
                help="Search toward earlier or later rows by scrolling the list",
            )
            p.add_argument(
                "--max-swipes",
                type=int,
                default=5,
                help="Stop after this many swipes (1–10, default 5)",
            )
            p.add_argument(
                "--timeout",
                type=int,
                help="Retry budget in seconds (0–30). Defaults to 8 for visible search, 30 with --scroll",
            )
        elif name in ("tap", "swipe"):
            for arg in ["x", "y"] if name == "tap" else ["x", "y", "x2", "y2"]:
                p.add_argument(arg, type=int)
            if name == "swipe":
                p.add_argument("--ms", type=int, default=300)
        elif name == "open":
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument("package", nargs="?")
            group.add_argument("--url")
            p.add_argument(
                "--reset-task",
                action="store_true",
                help="Clear the navigation stack before launching a package",
            )
        elif name == "animations":
            p.add_argument(
                "mode", nargs="?", default="status", choices=["on", "off", "status"]
            )
        elif name == "theme":
            p.add_argument("mode", choices=["dark", "light"])
        elif name == "push":
            p.add_argument("source")
            p.add_argument("destination")
        elif name == "delete":
            p.add_argument(
                "--yes",
                action="store_true",
                help="Permanently delete without prompting",
            )
        elif name in ("close", "key", "text"):
            p.add_argument("package" if name == "close" else name)
    return root


def readable(screen):
    lines = [screen["package"] or "Android"]
    seen = set()
    for index, node in enumerate(screen["nodes"]):
        target = node.get("click_target")
        if target is None and "clickable" in node["flags"]:
            target = index
        control = screen["nodes"][target] if target is not None else node
        labels = []
        for value in (node["text"], node["description"]):
            if not value or value in labels:
                continue
            if target is not None:
                key = (target, value.casefold())
                if key in seen:
                    continue
                seen.add(key)
            labels.append(value)
        if not labels and (
            node["text"] or node["description"] or not (node["id"] and target == index)
        ):
            continue
        l, t, r, b = control["bounds"]
        rid = node["id"].split(":id/")[-1]
        title = " / ".join(" ".join(value.split()) for value in labels)
        flags = ["tap"] if target is not None else []
        flags.extend(
            f
            for f in ("checked", "selected", "scrollable")
            if f in node["flags"] or f in control["flags"]
        )
        lines.append(
            f"{(l + r) // 2:4},{(t + b) // 2:4}  {title}"
            + (f"  [{rid}]" if rid else "")
            + ("  (" + ", ".join(flags) + ")" if flags else "")
        )
    return "\n".join(lines)


def dispatch(ns):
    cmd = ns.cmd
    if cmd == "doctor":
        return ph.doctor()
    if cmd == "setup":
        return ph.setup(ns.play_store)
    if cmd == "list":
        return [ph.status(n) for n in ph.names()]
    if cmd == "token":
        return {"token": ph.api_token()}
    if cmd == "serve":
        import uvicorn

        from .server import build

        uvicorn.run(build(ns.port), host="127.0.0.1", port=ns.port, access_log=False)
        return
    if cmd == "mcp":
        from .bridge import server

        server.run(transport="stdio")
        return
    name = ns.phone
    if cmd == "report":
        item = ph.report(name, ns.title, ns.detail, ns.percent, ns.state)
        if ns.state != "running":
            ph.event(
                name,
                "agent",
                ns.title + " · " + (ns.detail or ns.state),
                ns.state == "done",
            )
        return item
    if cmd == "create":
        return ph.create(name, ns.agent, play_store=ns.play_store)
    if cmd == "delete":
        info = ph.deletion_info(name)
        print(
            f"Delete {name} ({info['bytes']:,} bytes), including all apps, files and sign-ins?",
            file=sys.stderr,
        )
        if not ns.yes:
            if not sys.stdin.isatty():
                raise ph.Error(
                    "Confirmation required. Use --yes for non-interactive deletion."
                )
            print(f"Type {name} to confirm: ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip() != name:
                raise ph.Error("Deletion cancelled.")
        return ph.delete(name, info["avd"])
    if cmd == "start":
        return ph.start(name, not ns.no_wait)
    if cmd == "stop":
        return ph.stop(name)
    if cmd in ("take", "release"):
        return ph.control(name, cmd == "take")
    if cmd == "activity":
        ph.read(name)
        return ph.events(name)
    from . import actions as act

    if cmd == "apps":
        return act.packages(name)
    if cmd == "logs":
        return {"logs": act.logs(name, ns.lines)}
    if cmd == "install":
        return act.install(name, ns.apk)
    if cmd == "screenshot":
        data = act.screenshot(name)
        ns.output.write_bytes(data)
        return {"file": str(ns.output.resolve())}
    if cmd == "batch":
        batch = json.loads(
            sys.stdin.read()
            if ns.file == "-"
            else Path(ns.file).read_text(encoding="utf-8-sig")
        )
    else:
        batch = [
            {
                "op": cmd,
                **{
                    k: v
                    for k, v in vars(ns).items()
                    if k not in ("cmd", "phone", "readable") and v is not None
                },
            }
        ]
    from pydantic import ValidationError

    try:
        steps = act.validate_local(batch)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False)
        print(json.dumps({"error": errors}, default=str), file=sys.stderr)
        raise SystemExit(1) from exc
    return act.execute(name, steps)


def main():
    # Windows pipes can default to an ANSI code page, including for JSON and MCP.
    if sys.platform == "win32":
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    try:
        ph.initialize()
        args = parser().parse_args()
        result = dispatch(args)
        if args.cmd == "inspect" and args.readable:
            print(readable(result["results"][0]))
            return
        if result is not None:
            print(json.dumps(result, ensure_ascii=False))
    except (ph.Error, OSError, ValueError) as exc:
        payload = exc.payload() if isinstance(exc, ph.Error) else {"error": str(exc)}
        print(json.dumps(payload), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
