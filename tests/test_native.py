"""Real isolated virtual environments. No package index or external host required."""

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.request import urlopen

import pytest

from examples.python.server import Orders, OrdersServer
from examples.python.setup_demo import setup
from fastlog import native, pydeps
from fastlog.engine import DeployError

HASH = "a" * 64
LOCAL = {"transport": "local"}
unix = pytest.mark.skipif(
    os.name != "posix", reason="Linux / macOS isolated script fixture"
)


@pytest.mark.parametrize(
    "bad",
    [
        "foo",
        "a>=1",
        "--index-url https://example.invalid",
        "a @ file:///tmp/lib.whl",
        "-r alt",
        "a==1.*",
        "a[extra]==1",
        "a==1 --config-settings=foo",
        "pip==25",
        "a==1 --hash=md5:abcdef",
        "a==1 --extra-index-url=https://example.invalid",
    ],
)
def test_locks_reject_unbounded_install_options(bad):
    with pytest.raises(ValueError):
        pydeps.locked((bad + " --hash=sha256:" + HASH).encode(), "pip_locked", {})


def test_lock_hashes_target_markers_and_pin_names():
    lock = (
        f"# generated\nSome_Lib==1.3 ; python_version >= '3.12' \\\n   --hash=sha256:{HASH} \\\n  --hash=sha256:{HASH}\n"
        f"win_only==4.2 ; sys_platform == 'win32' --hash=sha256:{HASH}"
    )
    result, clean = pydeps.locked(
        lock.encode(), "uv_export", {"python_version": "3.12", "sys_platform": "linux"}
    )
    assert result == {"some-lib": "1.3"} and b"win_only" not in clean
    with pytest.raises(ValueError):
        pydeps.locked(b"some-lib==1.3", "pip_locked", {})
    with pytest.raises(ValueError):
        pydeps.locked(lock.encode(), "stdlib", {})


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def candidate(app, host, path, version, key):
    artifact = {
        "sha": hashlib.sha256(path.read_bytes()).hexdigest(),
        "version": version,
    }
    plan = native.preview(app, host, artifact, path)
    return native.prepare(app, host, plan, path, None, key, print)


def wheel_package(path, *, missing=False, bad=False):
    file = "sample_lib-2.0-py3-none-any.whl"
    metadata = "sample_lib-2.0.dist-info/"
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w") as z:
        z.writestr("sample_lib.py", "VERSION = 2\n")
        z.writestr(
            metadata + "METADATA",
            "Metadata-Version: 2.1\nName: sample-lib\nVersion: 2.0\n\n",
        )
        z.writestr(
            metadata + "WHEEL",
            "Wheel-Version: 1.0\nGenerator: local-example\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        z.writestr(
            metadata + "RECORD",
            "\n".join(x + ",," for x in z.namelist() + [metadata + "RECORD"]),
        )
    data = memory.getvalue()
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("app.py", "import sample_lib\n")
        sha = HASH if bad else hashlib.sha256(data).hexdigest()
        z.writestr("requirements.lock", f"sample-lib==2.0 --hash=sha256:{sha}\n")
        if not missing:
            z.writestr("wheels/" + file, data)


@unix
def test_offline_wheels_drift_and_candidate_integrity(tmp_path):
    root = tmp_path.resolve() / "orders"
    app = setup(root, 18080, False)
    app["delivery"]["dependencies"]["strategy"] = "pip_locked"
    path = tmp_path / "version.zip"
    wheel_package(path, missing=True)
    with pytest.raises(ValueError, match="缺少依赖 sample-lib"):
        candidate(app, LOCAL, path, "2.0.0", "no-wheel")
    assert not (root / "releases/r-no-wheel").exists()
    wheel_package(path, bad=True)
    with pytest.raises(ValueError, match="哈希"):
        candidate(app, LOCAL, path, "2.0.0", "mismatch")
    assert (root / "current").readlink() == Path("releases/r-0142")
    wheel_package(path)
    target = candidate(app, LOCAL, path, "2.0.0", "test")
    assert target["changes"] == [{"name": "sample-lib", "before": "", "after": "2.0"}]
    assert target["packages"] == {"sample-lib": "2.0"}
    native.validate(app, LOCAL, target)
    release = root / "releases/r-test"
    out = subprocess.check_output(
        [
            release / ".venv/bin/python",
            "-I",
            "-B",
            "-c",
            "import sample_lib; print(sample_lib.VERSION)",
        ]
    )
    assert out.strip() == b"2"
    (release / "app/app.py").write_text("edited")
    with pytest.raises(ValueError, match="内容发生变化"):
        native.validate(app, LOCAL, target)


def test_orders_example_starts_without_hostname_lookup(monkeypatch):
    def unexpected(*args):
        pytest.fail("the demo must not need reverse DNS to listen on loopback")

    monkeypatch.setattr(socket, "getfqdn", unexpected)
    with OrdersServer(("127.0.0.1", 0), Orders) as service:
        assert service.server_name == "127.0.0.1"
        assert service.server_port == service.server_address[1] > 0
        with socket.create_connection(service.server_address, timeout=2):
            pass


@unix
def test_demo_start_failure_reaps_only_its_own_child(tmp_path, monkeypatch):
    import runpy
    import shutil

    root = tmp_path.resolve()
    (root / "shared").mkdir()
    (root / "shared/port").write_text("12536")
    (root / "bin").mkdir()
    (root / "releases/r-test/app").mkdir(parents=True)
    (root / "current").symlink_to("releases/r-test")
    script = root / "bin/supervise.py"
    shutil.copyfile(Path(__file__).parents[1] / "examples/python/supervise.py", script)
    start = runpy.run_path(str(script))["start"]
    children = []

    def abort(child, port):
        children.append(child)
        raise RuntimeError("test startup failure")

    monkeypatch.setitem(
        start.__globals__,
        "command",
        lambda directory: [sys.executable, "-I", "-c", "import time; time.sleep(20)"],
    )
    monkeypatch.setitem(start.__globals__, "wait_for_start", abort)
    with pytest.raises(RuntimeError, match="test startup failure"):
        start()
    assert len(children) == 1 and children[0].returncode is not None
    assert not (root / "shared/process.json").exists()


def exercise_release(root, host, account=""):
    port = free_port()
    app = setup(root, port)
    app["account"] = account

    def verify(v):
        with urlopen(f"http://127.0.0.1:{port}/ready", timeout=3) as resp:
            assert json.loads(resp.read())["version"] == v

    try:
        old = native.inspect(app, host)
        assert old["state"] == "running"
        verify("1.4.2")
        new = candidate(app, host, root / "packages/orders-1.5.0.zip", "1.5.0", "test")
        assert old["fingerprint"] == native.inspect(app, host)["fingerprint"]
        native.switch(app, host, old["current"], new, "switch1", print, verify)
        assert native.inspect(app, host)["current"] == new
        verify("1.5.0")
        bad = candidate(
            app, host, root / "packages/orders-1.5.1.zip", "1.5.1", "broken"
        )
        with pytest.raises(DeployError) as result:
            native.switch(app, host, new, bad, "switch2", print, verify)
        assert result.value.recovery == "restored", str(result.value)
        assert native.inspect(app, host)["current"] == new
        verify("1.5.0")
        native.switch(app, host, new, old["current"], "rollback", print, verify)
        assert native.inspect(app, host)["current"] == old["current"]
        verify("1.4.2")
        assert native.control(app, host, "stop") == "stopped"
        assert native.control(app, host, "start") == "running"
        verify("1.4.2")
    finally:
        subprocess.run([root / "bin/stop"], check=True)


@unix
def test_native_release_with_real_process_and_503(tmp_path):
    exercise_release(tmp_path.resolve() / "orders", LOCAL)


@unix
def test_reject_external_current_and_changed_old_venv(tmp_path):
    root = tmp_path.resolve() / "orders"
    app = setup(root, 18080, False)
    live = native.inspect(app, LOCAL)
    old = live["current"]
    assert live["identity"].startswith("python:") and "identity" not in old
    assert native.inspect(app, {**LOCAL, "id": "alias"})["identity"] == live["identity"]
    other = setup(tmp_path.resolve() / "independent", 18081, False)
    assert native.inspect(other, LOCAL)["identity"] != live["identity"]
    (root / "current").unlink()
    (root / "current").symlink_to("../../bad/r-0142")
    with pytest.raises(ValueError):
        native.inspect(app, LOCAL)
    (root / "releases/r-0142/.venv/pyvenv.cfg").write_bytes(b"changed")
    with pytest.raises(ValueError, match="内容发生变化"):
        native.validate(app, LOCAL, old)


def test_ambiguous_write_never_replayed(monkeypatch, tmp_path):
    app = {"runtime": {}}
    root = tmp_path.resolve()
    before = root / "before"
    after = root / "after"
    monkeypatch.setattr(native, "_root", lambda a, fs: root)
    monkeypatch.setattr(native, "_link", lambda fs, r: before)
    monkeypatch.setattr(native, "_validate", lambda a, fs, r, t: t["folder"])
    monkeypatch.setattr(native, "_state", lambda *args: ("running", 1234))
    calls = []

    def change(*args):
        calls.append(args[-1])
        raise ConnectionError("unknown")

    monkeypatch.setattr(native, "_act", change)
    with pytest.raises(DeployError) as result:
        native.switch(
            app,
            LOCAL,
            {"folder": before},
            {"folder": after},
            "k",
            print,
            lambda v: None,
        )
    assert result.value.recovery == "manual"
    assert calls == ["stop"]


def test_systemd_requires_main_process_and_fixed_unit(monkeypatch):
    # pytest can itself be PID 1 in a container, which is never a valid unit target.
    main_pid = 7331
    monkeypatch.setattr(os, "kill", lambda pid, signal: (pid, signal) == (main_pid, 0))

    class Fixed:
        remote = False

        def command(self, args, timeout):
            assert args[0:2] == ["systemctl", "show"] and args[-1] == "orders.service"
            return 0, f"LoadState=loaded\nActiveState=active\nMainPID={main_pid}\n"

    app = {"runtime": {"kind": "systemd", "unit": "orders.service"}}
    monkeypatch.setattr(pydeps, "host_python", lambda *args: (0, ""))
    if sys.platform == "win32":
        pytest.skip("Linux systemd adapter")
    assert native._state(app, Fixed(), Path("/srv/orders")) == ("running", main_pid)
    main_pid = 1
    with pytest.raises(ValueError, match="主进程"):
        native._state(app, Fixed(), Path("/srv/orders"))
    app["runtime"]["unit"] = "--invalid.service"
    with pytest.raises(ValueError):
        native._state(app, Fixed(), Path("/srv/orders"))


@unix
def test_registered_wheelhouse_no_package_download(tmp_path):
    root = tmp_path.resolve() / "orders"
    app = setup(root, 18080, False)
    folder = tmp_path.resolve() / "wheelhouse"
    folder.mkdir()
    archive = tmp_path / "working.zip"
    wheel_package(archive)
    with zipfile.ZipFile(archive) as z:
        name = next(k for k in z.namelist() if k.endswith(".whl"))
        (folder / Path(name).name).write_bytes(z.read(name))
    wheel_package(archive, missing=True)
    app["delivery"]["dependencies"].update(
        strategy="pip_locked", source="wheelhouse", wheel_dir=str(folder)
    )
    release = candidate(app, LOCAL, archive, "2.0.0", "offline")
    assert release["packages"] == {"sample-lib": "2.0"}
    assert (root / "current").resolve().name == "r-0142"
