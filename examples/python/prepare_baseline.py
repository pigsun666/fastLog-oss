"""Build the first immutable environment outside the release console."""

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastlog import native, pydeps  # noqa: E402
from fastlog.engine_io import Endpoint, digest  # noqa: E402


def initialize(root, package, version, delivery, release_key="baseline"):
    if not root.is_absolute() or root.resolve() != root or len(root.parts) < 3:
        raise ValueError("请使用未创建、无链接的绝对路径")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,127}", version):
        raise ValueError("请指定有效的当前业务版本号")
    if not Path(delivery["python"]).is_absolute():
        raise ValueError("请指定目标 Python 解释器绝对路径")
    app = {"mode": "python", "delivery": {**delivery, "root": str(root)}}
    host = {"transport": "local"}
    with Endpoint(app, host) as fs:
        env = pydeps.probe(app, fs)
    with package.open("rb") as stream:
        sha = digest(stream)
    _, lock_sha, _ = pydeps.source(app, package, env)
    plan = dict(
        version=version,
        sha=sha,
        lock_sha=lock_sha,
        changes=[],
        interpreter=native._fingerprint(env),
    )
    root.mkdir(mode=0o700, exist_ok=False)
    (root / "releases").mkdir()
    (root / "shared").mkdir()
    target = native.prepare(app, host, plan, package, None, release_key, print)
    native.validate(app, host, target)
    (root / "current").symlink_to("releases/" + target["release"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--package", type=Path, required=True)
    cli.add_argument("--version", required=True)
    cli.add_argument("--python", default=sys._base_executable)
    cli.add_argument("--lock", default="requirements.lock")
    cli.add_argument("--project-dir", default=".")
    cli.add_argument(
        "--strategy",
        choices=["stdlib", "pip_locked", "uv_export"],
        default="pip_locked",
    )
    cli.add_argument("--source", choices=["offline", "pypi"], default="offline")
    args = cli.parse_args()
    initialize(
        args.root,
        args.package,
        args.version,
        dict(
            kind="python_source",
            python=args.python,
            project_dir=args.project_dir,
            dependencies=dict(
                strategy=args.strategy, source=args.source, lock=args.lock
            ),
        ),
    )
    print("已创建基线，未修改任何服务。请核实共享目录、启动入口及就绪接口后再登记。")
