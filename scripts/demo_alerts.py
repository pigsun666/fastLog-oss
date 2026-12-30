"""Local-only HTTP fault drill. All outgoing messages terminate in this process."""

from __future__ import annotations

import os
import secrets
import socket
import sys
import tempfile
from collections import deque
from pathlib import Path

import uvicorn
from fastapi import Depends, Response
from pydantic import StrictBool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog import auth, monitor
from fastlog.alerts import Rules, Save
from fastlog.app import create_app
from fastlog.schema import Model
from fastlog.storage import platform

HOST = "127.0.0.1"


class Inbox:
    def __init__(self):
        self.messages = deque(maxlen=200)

    def channels(self):
        return {
            name: dict(configured=True, hint="演练收件箱，消息只留在本机")
            for name in ("email", "webhook")
        }

    def send(self, channel, payload):
        self.messages.append((channel, payload))


class Fault(Model):
    fault: StrictBool


def build(root, port):
    if platform() == "docker":
        raise RuntimeError("请在原生系统上运行本机告警演练")
    monitor.INTERVAL = 2
    app = create_app(root / "instance", alert_transport=Inbox())
    demo = app.state.demo = {"alerts": True, "fault": False}
    cfg = app.state.cfg
    cfg.handle(
        dict(
            action="apply",
            kind="monitors",
            creating=True,
            rev=cfg.rev(),
            item=dict(
                id="orders",
                name="订单 API",
                host=cfg.current()["hosts"][0]["id"],
                probe="http",
                port=port,
                health="/demo/orders",
                enabled=True,
            ),
        ),
        {"role": "admin", "session": "demo", "client": HOST},
    )
    center = app.state.alerts
    center.handle(
        Save(
            action="save",
            rev=center.state.rev,
            settings=Rules(
                enabled=True,
                failures=2,
                recoveries=2,
                webhook=True,
                email=False,
                cpu=0,
                memory=0,
                disk=0,
                excluded=[],
            ),
        )
    )

    @app.get("/demo/orders")
    def orders():
        return Response(status_code=503 if demo["fault"] else 200)

    @app.post("/api/demo/alerts", dependencies=[Depends(app.state.sessions.admin_only)])
    def toggle(data: Fault):
        demo["fault"] = data.fault
        return demo

    return app


def main():
    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_"):
            del os.environ[key]
    token = os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = "demo" + secrets.token_hex(4)
    with (
        tempfile.TemporaryDirectory(prefix="fl-alerts-") as folder,
        socket.socket() as sock,
    ):
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        # Cookies are shared across ports. Leave other local consoles logged in.
        auth.COOKIE = f"fastlog_alert_demo_{port}"
        app = build(Path(folder).resolve(), port)
        print(
            f"""
FastLog OSS · 订单 API 告警演练
控制台 http://{HOST}:{port}/
临时口令 {token}

打开「配置中心 → 告警与通知」，点「模拟故障」。等告警出现后点「我知道了」，
再点「恢复正常」，查看告警历史和通知记录。消息只送到本机模拟收件箱。
请勿登记真实目标。按 Ctrl+C 结束并清理演练实例。
""",
            flush=True,
        )
        uvicorn.Server(
            uvicorn.Config(
                app, host=HOST, port=port, access_log=False, proxy_headers=False
            )
        ).run(sockets=[sock])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
