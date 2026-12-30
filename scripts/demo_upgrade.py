"""Run the real offline maintenance functions against a disposable sibling instance."""

from __future__ import annotations

import os
import secrets
import socket
import sys
import tempfile
import threading
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import Depends

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog import auth, maintenance
from fastlog.alerts import Ledger, Rules
from fastlog.app import create_app
from fastlog.config import Config
from fastlog.schema import Model
from fastlog.storage import Storage, read_json, uid, write_json

HOST = "127.0.0.1"
STEPS = ("check", "upgrade", "change", "restore", "again")


class Action(Model):
    action: Literal["check", "upgrade", "change", "restore", "again"]
    rev: str


def rule(home):
    return home / "data" / "alerts.json"


class Drill:
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        # Never delete a directory on a web request. The script owns the sandbox
        # and cleans it on exit. Keep one drill per fresh attempt.
        base = self.root / uid()
        self.old = base / "原控制台"
        self.backup = base / "完整备份"
        self.new = base / "升级后"
        self.restored = base / "恢复后"
        store = Storage(self.old)
        with store.exclusive():
            Config(store, sample=True)
            ledger = Ledger(settings=Rules(enabled=True, failures=3))
            write_json(rule(self.old), ledger.model_dump())
        self.stage = 0
        self.rev = uid()
        self.count = 0

    def view(self):
        def threshold(folder):
            return read_json(rule(folder))["settings"]["failures"]

        return dict(
            rev=self.rev,
            stage=self.stage,
            next=STEPS[self.stage],
            old=threshold(self.old),
            files=self.count,
            upgraded=threshold(self.new) if self.stage >= 2 else None,
            restored=threshold(self.restored) if self.stage >= 4 else None,
        )

    def perform(self, p):
        if p.rev != self.rev or p.action != STEPS[self.stage]:
            raise ValueError("演练进度已经更新，请刷新后继续")
        if p.action == "again":
            self.reset()
            return self.view()
        if p.action == "check":
            self.count = maintenance.doctor(self.old)["files"]
        elif p.action == "upgrade":
            maintenance.upgrade(self.old, self.backup, self.new)
            self.count = maintenance.verify(self.backup)["files"]
        elif p.action == "change":
            ledger = Ledger.model_validate(read_json(rule(self.new)))
            ledger.settings.failures = 8
            write_json(rule(self.new), ledger.model_dump())
        else:
            maintenance.restore(self.backup, self.restored)
            maintenance.doctor(self.restored)
            if read_json(rule(self.restored)) != read_json(rule(self.old)):
                raise ValueError("恢复后的告警规则与原实例不一致")
        self.stage += 1
        self.rev = uid()
        return self.view()


def build(root):
    app = create_app(root / "console")
    app.state.demo = dict(maintenance=True)
    drill = Drill(root)
    admin = Depends(app.state.sessions.admin_only)

    @app.get("/api/demo/upgrade")
    def status(role=admin):
        with drill.lock:
            return drill.view()

    @app.post("/api/demo/upgrade")
    def advance(action: Action, role=admin):
        with drill.lock:
            return drill.perform(action)

    return app


def main():
    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_"):
            del os.environ[key]
    token = os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = "demo" + secrets.token_hex(4)
    with (
        tempfile.TemporaryDirectory(prefix="fl-upgrade-") as folder,
        socket.socket() as sock,
    ):
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        auth.COOKIE = f"fastlog_upgrade_demo_{port}"
        app = build(Path(folder).resolve())
        print(
            f"""
FastLog OSS · 本机升级与恢复演练
控制台 http://{HOST}:{port}/
临时口令 {token}

从「检查旧实例」开始，跟着按钮完成升级、模拟误改和恢复。
只使用独立的示例目录。不要登记真实服务。按 Ctrl+C 结束并清理本次演练。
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
