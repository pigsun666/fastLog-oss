"""Local, opt-in onboarding laboratory. No existing console or business paths."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from examples.python.setup_adoption import setup  # noqa: E402
from fastlog import __version__  # noqa: E402
from fastlog.app import create_app  # noqa: E402


@contextmanager
def example(folder, kind):
    if kind == "compose":
        # Share the exact two-service fixture, including its project-scoped cleanup.
        sys.path.insert(0, str(ROOT / "tests"))
        from adopt_compose_smoke import fixture

        with fixture() as f:
            yield (
                dict(spec=f.spec, sourceRoot=str(f.root), managedRoot=""),
                "目标镜像  " + f.new + "\n业务版本  3.13",
            )
        return
    spec = setup(folder / "orders", 0, True)
    old = folder / "orders" / "legacy"
    new = folder / "orders" / "managed"
    try:
        yield (
            dict(spec=spec, sourceRoot=str(old), managedRoot=str(new)),
            (
                "上传文件  "
                + str(old / "packages" / "orders-1.5.0.zip")
                + "\n业务版本  1.5.0\n故障包    "
                + str(old / "packages" / "orders-1.5.1.zip")
            ),
        )
    finally:
        for key in ("managedScripts", "scripts"):
            subprocess.run([Path(spec[key]) / "stop"], timeout=30, check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "kind", nargs="?", choices=("python", "compose"), default="python"
    )
    parser.add_argument(
        "--copy-token", action="store_true", help="Copy this demo password on macOS"
    )
    args = parser.parse_args()
    if os.name != "posix":
        raise SystemExit("本机接入示例需要 macOS 或 Linux")
    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_") or key in {
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "DOCKER_CERT_PATH",
            "DOCKER_TLS_VERIFY",
        }:
            del os.environ[key]
    with tempfile.TemporaryDirectory(prefix="fastlog-adopt-demo-") as tmp:
        work = Path(tmp).resolve()
        with example(work, args.kind) as (data, target), socket.socket() as sock:
            token = secrets.token_urlsafe(20)
            if args.copy_token and sys.platform == "darwin":
                try:
                    subprocess.run(
                        ["/usr/bin/pbcopy"],
                        input=token,
                        text=True,
                        check=True,
                        timeout=3,
                    )
                    print("已复制临时口令，登录后请及时清空剪贴板或复制其他内容。")
                except (OSError, subprocess.SubprocessError):
                    print("未能自动复制，请在终端中手动复制本次口令。")
            os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = token
            app = create_app(work / "console")
            app.state.demo = data
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            print(
                f"""
FastLog OSS · v{__version__} 本机接入演练
控制台  http://127.0.0.1:{port}/
临时管理员口令  {token}
原服务  {data["spec"]["name"]} · http://127.0.0.1:{data["spec"]["port"]}/version

1. 打开控制台并登录，示例已经填好。点「配置接入权限」，核对并保存目录。
2. Python 只看状态无需 Docker。Compose 请先在「系统与访问」中开启 Docker 管理。
3. 点「自动识别」，核对后选择「保存为仅观察」。想先熟悉配置中心，也可以直接点顶部的「配置中心」。
4. 准备试跑、接管和发布时，再按「接入指引」逐项开启需要的权限。

{target}
原项目根  {data["sourceRoot"]}
受管根    {data["managedRoot"] or "无需填写"}
只使用以上临时示例。结束任务后在此窗口按 Ctrl+C，清理本次示例、演练记录与临时口令。
""",
                flush=True,
            )
            uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False)
            ).run(sockets=[sock])


if __name__ == "__main__":
    main()
