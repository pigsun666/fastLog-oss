"""Three disposable websites, one real FastLog console. Bind both to loopback only."""

from __future__ import annotations

import io
import os
import secrets
import socket
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn
from fastapi import UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog.app import create_app
from fastlog.storage import platform

HOST = "127.0.0.1"
SITES = {"portal": "主站", "east": "东区", "west": "西区"}
PAGES = {f"<h1>Orders {v}</h1>".encode(): v for v in ("1.0.0", "1.1.0")}
HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="4">
<title>订单中心 · 三站点演练</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f6f7;color:#162e29;font:15px/1.65 system-ui,sans-serif}
main{width:min(92%,920px);margin:10vh auto}h1{font-size:clamp(26px,4vw,38px);margin:14px 0 6px}
p{margin:0 0 24px;color:#526a63}small{font-weight:650;color:#007357;letter-spacing:.07em}
section{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(min(235px,100%),1fr));margin:28px 0}
article{color:#4561ab;background:white;border:1px solid #dbe4e1;border-top:4px solid;border-radius:14px;padding:25px}
.new{color:#007357}h2{color:#162e29;margin:0;font-size:18px}strong{display:block;font:650 40px/1.8 ui-monospace,monospace}
</style><main><small>FastLog OSS　/　本地演练</small><h1>订单中心 · 三个站点</h1>
<p>每 4 秒读取一次演练网站的首页。蓝色为原版，绿色为新版。</p>
<section>%s</section>
<p>试着先更新主站，确认只有主站变绿。再回控制台点「预览下一批」，确认后查看东区和西区。</p>
<small>三个站点都在本机临时目录，未连接业务服务器。</small></main></html>"""


def website(sites):
    def version(key):
        try:
            home = sites / key
            if home.is_symlink() or (home / "index.html").is_symlink():
                return ""
            with (home / "index.html").open("rb") as f:
                return PAGES.get(f.read(128), "")
        except OSError:
            return ""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Only render known demo labels. Never serve uploaded content or paths.
            key = self.path.removeprefix("/version/")
            if self.path == "/":
                cards = []
                for name, label in SITES.items():
                    v = version(name)
                    new = v == "1.1.0"
                    cards.append(
                        f'<article class="{"new" if new else "old"}"><h2>{label}</h2>'
                        f"<strong>{v or '—'}</strong>"
                        f"{'新版' if new else '原版' if v else '暂时无法识别'}</article>"
                    )
                body = HTML.replace("%s", "".join(cards)).encode()
                mime = "text/html"
            elif self.path.startswith("/version/") and key in SITES:
                body = version(key).encode()
                mime = "text/plain"
            else:
                return self.send_error(404)
            self.send_response(200 if body else 503)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def prepare(app, sites, port):
    q = app.state.releases
    actor = {"role": "admin", "session": "demo", "client": HOST}

    def apply(kind, **item):
        q.cfg.handle(
            dict(
                action="apply",
                kind=kind,
                creating=kind == "apps",
                rev=q.cfg.rev(),
                item=item,
            ),
            actor,
        )

    def upload(key, version):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("index.html", f"<h1>Orders {version}</h1>")
        data.seek(0)
        file = UploadFile(data, filename=f"orders-{version}.zip")
        return q.upload(key, file, actor)["id"]

    sites.mkdir()
    apply("settings", feature=True, monitor=False)
    for key, label in SITES.items():
        check = "/version/" + key
        apply(
            "apps",
            id=key,
            name="订单中心 · " + label,
            env="测试",
            mode="site",
            host=q.cfg.current()["hosts"][0]["id"],
            first=True,
            parent=str(sites),
            leaf=key,
            publish=True,
            pattern="orders-*.zip",
            filename="orders.zip",
            probe="http",
            port=port,
            health=check,
            version=check,
            timeout=5,
        )
        plan = q.preview(dict(app=key, package=upload(key, "1.0.0")), actor)
        task = q.execute(dict(plan=plan["id"]), actor)
        q.thread.join(15)
        if q.history(task["id"])["status"] != "success":
            raise RuntimeError("演练网站初始化失败，请检查本机临时目录与端口")
    upload("portal", "1.1.0")


def main():
    if platform() == "docker":
        raise SystemExit("请在原生系统上运行网页演练")
    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_"):
            del os.environ[key]
    token = os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = secrets.token_urlsafe(12)
    with (
        tempfile.TemporaryDirectory(prefix="fl-batch-") as folder,
        socket.socket() as ui,
    ):
        work = Path(folder).resolve()
        sites = work / "sites"
        ui.bind((HOST, 0))
        port = ui.getsockname()[1]
        with ThreadingHTTPServer((HOST, 0), website(sites)) as web:
            threading.Thread(target=web.serve_forever, daemon=True).start()
            try:
                app = create_app(work / "instance")
                prepare(app, sites, web.server_port)
                print(
                    f"""
FastLog OSS · 本机三站点演练
控制台 http://{HOST}:{port}/
临时口令 {token}
查看站点版本 http://{HOST}:{web.server_port}/

打开「发布控制台」，选「订单中心 · 主站」的 1.1.0，点「分批更新」。
勾选东区、西区，预览后只更新主站。看过实际版本再决定是否继续。
发布只对本次演练开启。请勿登记真实目标。任务结束后按 Ctrl+C 清理临时实例。
""",
                    flush=True,
                )
                server = uvicorn.Server(
                    uvicorn.Config(
                        app, host=HOST, port=port, access_log=False, proxy_headers=False
                    )
                )
                server.run(sockets=[ui])
            finally:
                web.shutdown()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
