"""Start a one-use, loopback-only console and an isolated Python target."""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from examples.python.setup_demo import setup
from fastlog.app import create_app


def main():
    if os.name != "posix":
        raise SystemExit("请在 macOS 或 Linux 上运行 Python 脚本演练")
    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_"):
            del os.environ[key]
    with tempfile.TemporaryDirectory(prefix="fastlog-oss-demo-") as folder:
        work = Path(folder).resolve()
        root = work / "orders"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        data = setup(root, port)
        try:
            token = secrets.token_urlsafe(16)
            os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = token
            app = create_app(work / "instance", sample=True)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                ui = sock.getsockname()[1]
                print(
                    f"""
FastLog OSS · 本地临时演练
访问 http://127.0.0.1:{ui}/
本次管理员口令  {token}

先在「系统与访问」开启业务发布，再选「配置中心 → 部署应用 → 部署新项目 → Python」。
名称  订单 API     ID  orders     目标  本机     运行方式  Shell 脚本
脚本目录  {root / "bin"}
部署根目录  {root}
Python 解释器  {data["delivery"]["python"]}
依赖策略  仅标准库     清单  requirements.lock     项目子目录  .
HTTP 端口  {port}     就绪路径  /ready     版本路径  /version     超时  15 秒
可选日志目录  {root / "shared"}     文件  orders.log
上传目录  {root / "packages"}
正常升级  orders-1.5.0.zip   期望 1.5.0
故障演练  orders-1.5.1.zip   期望 1.5.1

使用「准备候选版本」后再确认切换。可从发布控制台退回上一版。
请等当前任务结束再按 Ctrl+C。此次创建的演示应用和临时数据会一并清理。
""",
                    flush=True,
                )
                server = uvicorn.Server(
                    uvicorn.Config(app, host="127.0.0.1", port=ui, access_log=False)
                )
                server.run(sockets=[sock])
        finally:
            subprocess.run([root / "bin/stop"], timeout=30, check=False)


if __name__ == "__main__":
    main()
