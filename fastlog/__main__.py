"""Console entry point for every supported host."""

import argparse
import getpass
import json
import os
import sys

import uvicorn

from . import __version__, maintenance
from .app import create_app
from .auth import ADMIN, Sessions, set_password
from .config import Config
from .storage import Storage

MAINTENANCE = {
    "doctor": "离线检查当前实例和平台",
    "snapshot": "新建并核对完整实例备份",
    "verify": "检查备份文件是否完整",
    "restore": "从完整备份恢复到新目录",
    "upgrade": "备份旧实例，在新目录准备升级副本",
}


def maintenance_commands(commands):
    for name, help_text in MAINTENANCE.items():
        sub = commands.add_parser(name, help=help_text, description=help_text)
        sub.add_argument("--json", action="store_true", help="以 JSON 输出检查结果")
        if name in ("doctor", "snapshot", "upgrade"):
            sub.add_argument(
                "--home", help="旧实例的绝对路径，默认使用 FASTLOG_OSS_HOME"
            )
        if name in ("snapshot", "verify", "restore"):
            sub.add_argument("backup", help="完整备份目录的绝对路径")
        if name == "upgrade":
            sub.add_argument("--backup", required=True, help="要创建的独立备份目录")
        if name in ("restore", "upgrade"):
            sub.add_argument("--to", required=True, help="要创建的新实例目录")


def maintain(args, parser):
    name = args.command
    try:
        if name == "upgrade":
            result = maintenance.upgrade(args.home, args.backup, args.to)
        elif name == "restore":
            result = maintenance.restore(args.backup, args.to)
        elif name == "snapshot":
            result = maintenance.snapshot(args.home, args.backup)
        elif name == "verify":
            result = maintenance.verify(args.backup)
        else:
            result = maintenance.doctor(args.home)
    except (
        ValueError,
        RuntimeError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
    ) as exc:
        message = (
            str(exc)
            if type(exc) in (ValueError, RuntimeError)
            else "实例文件无法访问或记录不完整，请核对路径、权限与可用空间"
        )
        if args.json:
            print(json.dumps(dict(ok=False, error=message), ensure_ascii=False))
            parser.exit(1)
        parser.exit(1, "未完成 · " + message + "\n")
    if args.json:
        print(json.dumps(dict(ok=True, **result), ensure_ascii=False))
        return
    print("已完成 ·", MAINTENANCE[name])
    print(f"FastLog OSS {__version__} · {result['system']} · Python {result['python']}")
    print(
        f"配置格式 v{result['schema']} · {result['apps']} 个应用 · {result['monitors']} 项独立监控 · {result['tasks']} 条任务"
    )
    print(f"已核对 {result['files']} 个文件，共 {result['bytes']} 字节")
    if result.get("insideProgram"):
        print("实例位于程序目录内。更换程序前，请先迁移到外部独立目录。")
    if not result["testedPython"]:
        print("当前 Python 版本不在本版验证范围内，建议使用 3.11 或 3.12。")
    if "backup" in result:
        print("完整备份目录", result["backup"])
    if "home" in result:
        print("实例目录", result["home"])
    if name in ("restore", "upgrade"):
        setting = (
            "FASTLOG_OSS_CONTAINER_HOME（配套 Compose 文件）"
            if result["platform"] == "docker"
            else "FASTLOG_OSS_HOME"
        )
        print(f"尚未启动副本。请保持原控制台停止，核对外部凭据后将 {setting} 指向新目录。")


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
    maintenance_commands(commands)
    args = parser.parse_args()
    if args.command in MAINTENANCE:
        return maintain(args, parser)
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
