"""Loopback dashboard. Browser-only owner operations use a per-launch secret."""

import hashlib
import secrets
import tempfile
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import actions as act
from . import phones as ph

STATIC = Path(__file__).parent / "static"


class ConfirmDelete(BaseModel):
    confirm: str
    avd: str


class NewPhone(BaseModel):
    name: str
    agent: str | None = None
    play_store: bool = False


def build(port=8765):
    ph.initialize()
    api = FastAPI(title="Agentic OS", docs_url=None, redoc_url=None, openapi_url=None)
    dashboard = secrets.token_urlsafe(32)
    token = ph.api_token()
    hosts = {f"{host}:{port}" for host in ("localhost", "127.0.0.1")}

    @api.middleware("http")
    async def local(request: Request, call_next):
        headers = request.headers
        host = headers.get("host")
        origin = headers.get("origin")
        if (
            host not in hosts
            or (origin and origin != "http://" + host)
            or (
                headers.get("sec-fetch-site") == "cross-site"
                and not (
                    request.url.path == "/"
                    and headers.get("sec-fetch-mode") == "navigate"
                )
            )
        ):
            return Response(status_code=403)
        path = request.url.path
        if path != "/" and not path.startswith("/static/"):
            auth = headers.get("authorization", "").encode()
            request.state.owner = secrets.compare_digest(
                auth, ("Bearer " + dashboard).encode()
            )
            if not request.state.owner and not secrets.compare_digest(
                auth, ("Bearer " + token).encode()
            ):
                return Response(status_code=401)
        response = await call_next(request)
        response.headers.update(
            {
                "X-Frame-Options": "DENY",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
            }
        )
        return response

    @api.exception_handler(ph.Error)
    async def on_error(_, exc):
        return JSONResponse(exc.payload(), status_code=409)

    def actor(request):
        return "owner" if request.state.owner else "agent"

    @api.get("/")
    def index():
        return HTMLResponse(
            (STATIC / "index.html")
            .read_text(encoding="utf-8")
            .replace("DASHBOARD_TOKEN", dashboard)
        )

    @api.get("/api/phones")
    def phones():
        return {
            "phones": [ph.status(n) for n in ph.names()],
            "free_gib": ph.free_gib(),
            "platform": ph.HOST.label,
        }

    @api.post("/api/phones")
    def create(data: NewPhone):
        return ph.create(data.name, data.agent, play_store=data.play_store)

    @api.get("/api/phones/{name}")
    def status(name: str):
        return ph.status(name)

    @api.post("/api/phones/{name}/control/{mode}")
    def control(name: str, mode: str, request: Request):
        if not request.state.owner or mode not in ("take", "release"):
            return Response(status_code=403)
        return ph.control(name, mode == "take")

    @api.post("/api/phones/{name}/theme/{mode}")
    def theme(name: str, mode: str, request: Request):
        if not request.state.owner:
            return Response(status_code=403)
        if mode not in ("dark", "light"):
            raise ph.Error("Choose dark or light.")
        ph.read(name)
        with ph.lock(ph.folder(name) / "input.lock"):
            ph.allowed(name, "owner")
            phone = ph.ready(name)
            result = ph.set_theme(phone, mode, "owner")
            ph.event(name, "owner", f"Set Android to {mode} mode")
        return result

    @api.get("/api/phones/{name}/delete")
    def deletion_info(name: str, request: Request):
        if not request.state.owner:
            return Response(status_code=403)
        return ph.deletion_info(name)

    @api.post("/api/phones/{name}/delete")
    def delete(name: str, data: ConfirmDelete, request: Request):
        if not request.state.owner:
            return Response(status_code=403)
        if data.confirm != name:
            raise ph.Error("Type the phone ID to confirm deletion.")
        return ph.delete(name, data.avd)

    @api.post("/api/phones/{name}/start")
    def start(name: str, request: Request):
        return ph.start(name, wait=False, actor=actor(request))

    @api.post("/api/phones/{name}/stop")
    def stop(name: str, request: Request):
        return ph.stop(name, actor=actor(request))

    @api.get("/api/phones/{name}/progress")
    def progress(name: str):
        return ph.progress(name)

    @api.get("/api/phones/{name}/activity")
    def activity(name: str):
        ph.read(name)
        return ph.events(name)

    @api.get("/api/phones/{name}/screenshot")
    def screenshot(name: str, request: Request, preview: bool = False):
        data = act.screenshot(
            name, "dashboard" if request.state.owner else "agent", preview
        )
        if not preview:
            return Response(data, media_type="image/png")
        tag = '"' + hashlib.blake2s(data, digest_size=12).hexdigest() + '"'
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={"ETag": tag})
        return Response(data, media_type="image/jpeg", headers={"ETag": tag})

    @api.post("/api/phones/{name}/batch")
    def batch(name: str, steps: act.Batch, request: Request):
        return act.execute(name, steps, actor(request))

    @api.get("/api/phones/{name}/apps")
    def apps(name: str, request: Request):
        return act.packages(name, actor(request))

    @api.get("/api/phones/{name}/logs")
    def logs(name: str, lines: int = 100):
        return {"logs": act.logs(name, lines)}

    @api.post("/api/phones/{name}/install")
    def install(name: str, file: UploadFile, request: Request):
        if not (file.filename or "").lower().endswith(".apk"):
            raise ph.Error("Select an APK file.")
        # Close the write handle before handing the file to adb on Windows.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "upload.apk"
            with path.open("wb") as apk:
                while chunk := file.file.read(1024 * 1024):
                    apk.write(chunk)
            return act.install(name, path, actor(request))

    api.mount("/static", StaticFiles(directory=STATIC))
    return api
