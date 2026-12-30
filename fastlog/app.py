"""The single-process FastLog HTTP application."""

from __future__ import annotations

from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import (
    __version__,
    backup_retention,
    caddy,
    compose_details,
    config_backups,
    delivery,
    diagnostics,
    discovery,
    github,
    logs,
    maintenance_view,
    monitor,
    policy,
)
from .adoptions import Adoptions
from .alerts import AlertCenter
from .auth import Sessions
from .config import Config
from .releases import Releases, safe
from .schema import lookup
from .storage import ROOT, Storage, platform


def error(msg, status=400):
    return JSONResponse({"detail": msg}, status_code=status)


def create_app(home=None, *, sample=False, alert_transport=None):
    store = Storage(home)
    with store.exclusive():
        cfg = Config(store, sample=sample)
    sessions = Sessions(store, cfg.current)
    queue = Releases(cfg)
    adoption = Adoptions(queue)
    queue.adoption = adoption
    alerts = AlertCenter(cfg, alert_transport)
    sampler = monitor.Monitor(cfg.current, alerts)
    cfg.refresh = sampler.refresh

    @asynccontextmanager
    async def lifespan(app):
        with store.exclusive():
            if store.active.read_bytes() != cfg.accepted:
                raise RuntimeError("启动时配置已改变，请重新启动")
            queue.recover()
            adoption.recover()
            alerts.start()
            sampler.start()
            try:
                yield
            finally:
                sampler.stop()
                alerts.stop()
                if adoption.thread:
                    adoption.thread.join()
                if queue.thread:
                    queue.thread.join()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.releases = queue
    app.state.sessions = sessions
    app.state.adoption = adoption
    app.state.alerts = alerts
    app.state.sampler = sampler
    app.include_router(alerts.router(sessions))
    app.include_router(adoption.router(sessions))
    app.include_router(queue.batches.router(sessions))
    app.include_router(github.router(queue, sessions))
    app.include_router(caddy.router(cfg, sessions))
    app.include_router(config_backups.router(cfg, sessions))
    app.include_router(backup_retention.router(queue, sessions))
    admin = Depends(sessions.admin_only)
    user = Depends(sessions.user)

    @app.middleware("http")
    async def access(req: Request, call_next):
        if req.method == "POST":
            origin = req.headers.get("origin")
            if (
                req.headers.get("x-fastlog") != "1"
                or origin
                and urlsplit(origin).netloc.lower()
                != req.headers.get("host", "").lower()
            ):
                return error("请从 FastLog 页面提交请求", 403)
            length = req.headers.get("content-length", "")
            upload = req.url.path == "/api/packages"
            if upload and sessions.identify(req) != "admin":
                return error("需要管理员权限", 403 if sessions.identify(req) else 401)
            if upload and not cfg.doc["feature"]:
                return error("系统未开启发布", 403)
            if not length.isdigit():
                return error("请求需要给出长度", 411)
            if int(length) > (queue.limit() + 1024**2 if upload else 4 * 1024**2):
                return error("请求超出大小限制", 413)
        response = await call_next(req)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; form-action 'self'",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def malformed(req, exc):
        return error("请检查请求参数与文件")

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        return error(safe(exc))

    @app.exception_handler(OSError)
    async def io_error(req, exc):
        return error("无法访问文件或目标主机，请检查路径、权限和连接", 400)

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    def identity(role):
        return dict(
            role=role,
            configured=sessions.configured,
            version=__version__,
            runtime=platform(),
        )

    @app.get("/api/session")
    def session(request: Request):
        return identity(sessions.identify(request))

    @app.post("/api/login")
    def login(request: Request, response: Response, data: dict):
        return identity(sessions.login(request, response, data.get("token")))

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        sessions.logout(request, response)
        return identity("")

    @app.get("/api/state")
    def state(role=user):
        with cfg.lock:
            data = cfg.state(role)
            for a in data.get("apps", []):
                a["current"], a["needs"] = queue.summary(
                    a, lookup(data["hosts"], a["host"])
                )
                if a["mode"] in ("python", "compose"):
                    queue.stages.summary(a, lookup(data["hosts"], a["host"]))
            if role == "admin":
                data["githubImport"] = True
                data["caddyView"] = True
                data["backupCenter"] = True
                data["instanceMaintenance"] = True
                data["batchRelease"] = True
                data["alertCenter"] = True
                data["alertUnread"] = alerts.summary()["unread"]
                adoption.state(data)
                if demo := getattr(app.state, "demo", None):
                    data["demo"] = demo
            return {**data, **identity(role)}

    @app.post("/api/config")
    def config(request: Request, data: dict, role=admin):
        return cfg.handle(data, sessions.actor(request))

    @app.post("/api/policy")
    def save_policy(request: Request, data: dict, role=admin):
        return policy.save(cfg, data, sessions.actor(request))

    @app.get("/api/maintenance")
    def maintenance_status(role=admin):
        return maintenance_view.overview(cfg, queue, adoption, alerts)

    @app.get("/api/monitor")
    def status(role=user):
        result = sampler.snapshot()
        if role == "admin":
            result["alerts"] = alerts.summary()
        return result

    @app.get("/api/probe")
    def probe(
        app: str | None = None,
        watch: str | None = Query(None, alias="monitor"),
        role=admin,
    ):
        if (app is None) == (watch is None):
            raise ValueError("请选择一个应用或监控")
        data = cfg.current()
        if watch is not None:
            a, h = monitor.standalone(
                lookup(data["monitors"], watch), {h["id"]: h for h in data["hosts"]}
            )
        else:
            a = lookup(data["apps"], app)
            h = lookup(data["hosts"], a["host"])
            if a["mode"] in {"compose", "docker"}:
                delivery.require_docker(data, h)
        r = monitor._service(a, h)
        return {**r, "healthText": r["health"]}

    @app.get("/api/output")
    def output(app: str, tail: int = 200, since: int = 3600, role=admin):
        data = cfg.current()
        a = lookup(data["apps"], app)
        h = lookup(data["hosts"], a["host"])
        if a["mode"] in {"docker", "compose"}:
            delivery.require_docker(data, h)
        text = delivery.output(a, h, tail, since)
        return {"text": "\n".join(safe(line) for line in text.splitlines()[-tail:])}

    @app.post("/api/versions")
    def versions(request: Request, data: dict, role=admin):
        from .versions import clean

        return clean(queue, data, sessions.actor(request))

    @app.post("/api/discard")
    def discard(request: Request, data: dict, role=admin):
        return queue.stages.discard(data, sessions.actor(request))

    @app.get("/api/packages")
    def packages(app: str, role=admin):
        with cfg.lock:
            lookup(cfg.doc["apps"], app)
            return {"packages": list(queue.packages.all(app))}

    @app.post("/api/packages")
    def upload(
        request: Request, app: str = Form(...), file: UploadFile = ..., role=admin
    ):
        return queue.upload(app, file, sessions.actor(request))

    @app.post("/api/preview")
    def preview(request: Request, data: dict, role=admin):
        return queue.preview(data, sessions.actor(request))

    @app.post("/api/execute")
    def execute(request: Request, data: dict, role=admin):
        return queue.execute(data, sessions.actor(request))

    @app.post("/api/control")
    def control(request: Request, data: dict, role=admin):
        return queue.control(data, sessions.actor(request))

    @app.post("/api/resolve")
    def resolve(request: Request, data: dict, role=admin):
        return queue.resolve(data, sessions.actor(request))

    @app.get("/api/tasks")
    def tasks(role=admin):
        return queue.history()

    @app.get("/api/tasks/{key}")
    def task(key: str, role=admin):
        return queue.history(key)

    app.include_router(compose_details.router(cfg, sessions.admin_only, adoption))
    app.include_router(discovery.router(cfg, sessions.admin_only))
    app.include_router(diagnostics.router(cfg, queue, sessions.admin_only))
    app.include_router(logs.router(cfg.current, sessions.user, sessions.download))
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app
