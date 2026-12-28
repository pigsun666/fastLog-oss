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
            os.environ["FASTLOG_OSS_ADMIN_TOKEN"] = token
            app = create_app(work / "console")
            app.state.demo = data
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            print(
                f"""
FastLog OSS · v0.3.0 本机接入演练
控制台  http://127.0.0.1:{port}/
临时管理员口令  {token}
原服务  {data["spec"]["name"]} · http://127.0.0.1:{data["spec"]["port"]}/version

1. 配置中心 → 系统与访问，勾选 Docker 管理，保存。试运行使用本机已有镜像。
2. 应用 → 接入已有项目 → 填入本机示例。核对接入权限中的目录，分别开启试运行和接管。
3. 自动识别 → 设计试运行 → 验收 → 准备正式基线 → 接管。
4. 配置应用权限，单独开启发布。系统与访问也要开启业务发布。
5. 在发布控制台准备候选，正式切换后退回上一版，再到接入记录撤销接管。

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
