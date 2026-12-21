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
        elif name in ("open", "key", "text"):
            if name == "open":
                p.add_argument(
                    "--reset-task",
                    action="store_true",
                    help="Clear the navigation stack before launching",
                )
            p.add_argument({"open": "package", "key": "key", "text": "text"}[name])
    return root


def readable(screen):
    lines = [screen["package"] or "Android"]
    for node in screen["nodes"]:
        labels = list(
            dict.fromkeys(t for t in (node["text"], node["description"]) if t)
        )
        if not labels and not ("clickable" in node["flags"] and node["id"]):
            continue
        l, t, r, b = node["bounds"]
        rid = node["id"].split(":id/")[-1]
        title = " / ".join(" ".join(value.split()) for value in labels)
        lines.append(
            f"{(l + r) // 2:4},{(t + b) // 2:4}  {title}"
            + (f"  [{rid}]" if rid else "")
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
        steps = act.validate(batch)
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
