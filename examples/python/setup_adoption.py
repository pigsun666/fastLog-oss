"""Create new legacy and managed demo trees. Never reuse an existing project."""

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from examples.python import setup_demo  # noqa: E402
from fastlog.schema import LOCAL  # noqa: E402


def setup(base: Path, port: int = 0, launch: bool = False) -> dict:
    if os.name != "posix":
        raise ValueError("此独立示例需要 Linux 或 macOS")
    if not 0 <= port <= 65535:
        raise ValueError("请选择有效的回环端口")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        port = sock.getsockname()[1]
    base = Path(base)
    base.mkdir(mode=0o700, parents=True, exist_ok=False)
    base = base.resolve()
    old = base / "legacy"
    new = base / "managed"
    app = setup_demo.setup(old, port, launch=False)
    new.mkdir(mode=0o700)
    (new / "releases").mkdir()
    (new / "shared").mkdir()
    (new / "shared/port").write_text(str(port))
    (new / "bin").mkdir()
    supervisor = new / "bin/supervise.py"
    shutil.copyfile(old / "bin/supervise.py", supervisor)
    for action in ("start", "stop", "status", "run"):
        launcher = new / "bin" / action
        launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.join(
                [app["delivery"]["python"], "-I", "-B", str(supervisor), action]
            )
            + "\n"
        )
        launcher.chmod(0o755)
    spec = dict(
        id="adopt-orders",
        name="订单 API · 已有项目",
        kind="python",
        host="local",
        account=LOCAL,
        env="测试",
        port=port,
        health="/ready",
        version="/version",
        release="1.4.2",
        timeout=60,
        directory=str((old / "current/app").resolve(strict=True)),
        entry="server.py",
        python=app["delivery"]["python"],
        root=str(new),
        scripts=str(old / "bin"),
        managedScripts=str(new / "bin"),
        scope="system",
        unit="",
        managedUnit="",
        strategy="stdlib",
        wheel_dir="",
        runner=f"python:{sys.version_info.major}.{sys.version_info.minor}-slim",
        logs=[],
        passPort=True,
        stateless=True,
        allowStatus=True,
    )
    with (base / "spec.json").open("x", encoding="utf-8") as out:
        json.dump(spec, out, ensure_ascii=False, indent=2)
    if launch:
        try:
            subprocess.run([old / "bin/start"], check=True, timeout=30)
        except BaseException:
            subprocess.run([old / "bin/stop"], check=False, timeout=10)
            raise
    return spec


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="New directory for this demo"
    )
    parser.add_argument(
        "--port", type=int, default=0, help="0 picks a free loopback port"
    )
    parser.add_argument(
        "--start", action="store_true", help="Start only the newly created example"
    )
    args = parser.parse_args()
    result = setup(args.root, args.port, args.start)
    print("接入配置", args.root.resolve() / "spec.json")
    print("回环端口", result["port"])
    print("旧服务脚本", result["scripts"])
    print("新服务脚本", result["managedScripts"])
    print("当前状态", "旧示例运行中" if args.start else "仅生成示例，服务未启动")
