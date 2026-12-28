"""Initialize an isolated managed baseline and generate three deployable ZIPs."""

import argparse
import hashlib
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastlog import native, pydeps  # noqa: E402
from fastlog.engine_io import Endpoint  # noqa: E402


def setup(root, port, launch=True):
    root = root.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("packages", "bin", "releases", "shared"):
        (root / name).mkdir()
    (root / "shared/port").write_text(str(port))
    python = Path(sys._base_executable).resolve()
    supervisor = root / "bin/supervise.py"
    shutil.copyfile(Path(__file__).with_name("supervise.py"), supervisor)
    for action in ("start", "stop", "status", "run"):
        script = root / "bin" / action
        script.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([str(python), "-I", "-B", str(supervisor), action])
            + "\n"
        )
        script.chmod(0o755)
    for version in ("1.4.2", "1.5.0", "1.5.1"):
        with zipfile.ZipFile(
            root / "packages" / ("orders-" + version + ".zip"), "w"
        ) as out:
            out.write(Path(__file__).with_name("server.py"), "server.py")
            out.writestr("VERSION", version)
            out.writestr("requirements.lock", b"")
    a = dict(
        mode="python",
        control=True,
        publish=True,
        path=str(root),
        delivery=dict(
            kind="python_source",
            root=str(root),
            project_dir=".",
            python=str(python),
            dependencies=dict(
                strategy="stdlib", source="offline", lock="requirements.lock"
            ),
        ),
        runtime=dict(kind="shell", scripts=str(root / "bin")),
    )
    host = {"transport": "local"}
    package = root / "packages/orders-1.4.2.zip"
    with Endpoint(a, host) as fs:
        env = pydeps.probe(a, fs)
    plan = dict(
        version="1.4.2",
        sha=hashlib.sha256(package.read_bytes()).hexdigest(),
        lock_sha=pydeps.source(a, package, env)[1],
        changes=[],
        interpreter=native._fingerprint(env),
    )
    native.prepare(a, host, plan, package, None, "0142", print)
    (root / "current").symlink_to("releases/r-0142")
    if launch:
        subprocess.run([root / "bin/start"], check=True)
    return a


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, required=True, help="New, non-existing directory"
    )
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument(
        "--no-start", action="store_true", help="Leave stopped for systemd"
    )
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Choose a valid port.")
    app = setup(args.root, args.port, not args.no_start)
    print("部署目录", app["delivery"]["root"])
    print("解释器", app["delivery"]["python"])
    print("脚本目录", app["runtime"]["scripts"])
    print(
        "未启动"
        if args.no_start
        else "就绪端点 http://127.0.0.1:" + str(args.port) + "/ready"
    )
