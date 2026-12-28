"""Console entry point for every supported host."""

import argparse
import getpass
import os
import sys

import uvicorn

from . import __version__
from .app import create_app
from .auth import ADMIN, Sessions, set_password
from .config import Config
from .storage import Storage


def main():
    # Redirected Windows service streams may default to a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="fastlog")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="初始化独立的实例与口令").add_argument(
        "--sample", action="store_true", help="首次运行时创建示例日志"
    )
    commands.add_parser("passwd", help="重设本机管理员口令")
    commands.add_parser("serve", help="以前台进程启动 Web 控制台")
    args = parser.parse_args()
    if args.command != "serve":
        store = Storage()
        with store.exclusive():
            config = Config(store, getattr(args, "sample", False))
            sessions = Sessions(store, config.current)
            if args.command == "passwd" and os.getenv(ADMIN):
                raise ValueError("已由环境变量管理口令，请先移除该变量")
            if args.command == "passwd" or not sessions.configured:
                if not sys.stdin.isatty():
                    raise ValueError("非交互环境请先设置 FASTLOG_OSS_ADMIN_TOKEN")
                token = getpass.getpass("设置管理员口令（至少 12 个字符） ")
                if token != getpass.getpass("再次输入 "):
                    raise ValueError("两次输入的口令不同")
                if token == sessions.viewer:
                    raise ValueError("管理员和只读口令不能相同")
                set_password(store, token)
            print("FastLog OSS 实例已就绪", store.home)
            print("当前配置", store.config)
        return
    app = create_app()
    host, port = app.state.cfg.bound
    host = os.getenv("FASTLOG_OSS_LISTEN", host)
    port = int(os.getenv("FASTLOG_OSS_PORT", port))
    if not 0 < port < 65536:
        raise ValueError("端口范围为 1 到 65535")
    if not app.state.sessions.configured:
        print(
            "尚未设置管理员口令，业务接口已锁定，请使用 python -m fastlog init 初始化"
        )
    print(f"FastLog OSS {__version__} · http://{host}:{port}/", flush=True)
    uvicorn.run(
        app, host=host, port=port, workers=1, access_log=False, proxy_headers=False
    )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, EOFError) as exc:
        sys.exit(str(exc))
