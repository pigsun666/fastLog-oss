"""P03. Exercise the real interpreter and local wheels without a server or index."""

import hashlib
import io
import json
import os
import zipfile
from copy import deepcopy

import pytest

from examples.python.setup_demo import setup
from fastlog import native, pydeps

LOCAL = {"transport": "local"}
WHEEL = "orders_demo-1.2-py3-none-any.whl"


def wheel():
    buffer = io.BytesIO()
    metadata = "orders_demo-1.2.dist-info/"
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("orders_demo.py", 'version="1.2"\n')
        z.writestr(
            metadata + "METADATA",
            "Metadata-Version: 2.1\nName: orders-demo\nVersion: 1.2\n\n",
        )
        z.writestr(
            metadata + "WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        z.writestr(
            metadata + "RECORD",
            "\n".join(k + ",," for k in [*z.namelist(), metadata + "RECORD"]),
        )
    return buffer.getvalue()


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    if os.name != "posix":
        pytest.skip("Python deployment targets are POSIX")
    root = tmp_path_factory.mktemp("reports").resolve() / "demo root"
    return root, setup(root, 18080, False), wheel()


@pytest.fixture
def project(baseline):
    root, app, data = baseline
    copy = deepcopy(app)
    copy["delivery"]["dependencies"]["strategy"] = "pip_locked"
    current = (root / "current").resolve()
    yield root, copy, data
    assert (root / "current").resolve() == current


def archive(tmp_path, data, *, name=WHEEL, sha=None):
    path = tmp_path / "package.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("app.py", "print('demo')\n")
        z.writestr(
            "requirements.lock",
            "orders-demo==1.2 --hash=sha256:"
            + (sha or hashlib.sha256(data).hexdigest())
            + "\n",
        )
        if name is not None:
            z.writestr("wheels/" + name, data)
    return path


def preview(a, path):
    pkg = dict(version="2.0", sha=hashlib.sha256(path.read_bytes()).hexdigest())
    return native.preview(a, LOCAL, pkg, path)


@pytest.mark.parametrize(
    ("name", "sha", "issue", "state"),
    [
        (None, None, "missing", "missing"),
        ("orders_demo-1.3-py3-none-any.whl", None, "missing", "missing"),
        ("orders_demo-1.2-cp27-cp27m-win32.whl", None, "platform", "incompatible"),
        (WHEEL, "a" * 64, "hash", "compatible"),
    ],
)
def test_blocks_bad_artifact_before_candidate_write(
    project, tmp_path, name, sha, issue, state
):
    root, a, data = project
    before = set((root / "releases").iterdir())
    with pytest.raises(pydeps.DependencyError) as error:
        preview(a, archive(tmp_path, data, name=name, sha=sha))
    report = error.value.dependency_report
    assert report["problem"]["code"] == issue
    assert report["problem"]["package"] == "orders-demo"
    assert report["problem"]["hint"] in str(error.value)
    assert report["packages"][0]["compatibility"] == state
    assert set((root / "releases").iterdir()) == before


def test_disks_and_interpreter_capabilities_rechecked(project, tmp_path, monkeypatch):
    root, a, data = project
    path = archive(tmp_path, data)
    plan = preview(a, path)
    assert plan["dependencyReport"]["packages"][0]["verified"]
    assert plan["dependencyReport"]["lockSha"] == plan["lock_sha"]
    for changed, issue in [
        ({"free": 1}, "disk"),
        ({"pip": False}, "pip"),
        ({"venv": False}, "venv"),
    ]:
        target = dict(free=10**10, venv=True, pip=True, tags=[])
        target.update(changed)
        monkeypatch.setattr(pydeps, "_target", lambda *args: target)
        with pytest.raises(pydeps.DependencyError) as error:
            native.prepare(a, LOCAL, plan, path, None, "blocked", lambda _: None)
        assert error.value.dependency_report["problem"]["code"] == issue
        assert not (root / "releases/r-blocked").exists()


def test_stdlib_without_ensurepip(project, monkeypatch):
    root, a, _ = project
    a["delivery"]["dependencies"]["strategy"] = "stdlib"
    monkeypatch.setattr(
        pydeps,
        "_target",
        lambda *args: dict(free=10**10, venv=True, pip=False, tags=[]),
    )
    report = preview(a, root / "packages/orders-1.5.0.zip")["dependencyReport"]
    assert report["source"] == "stdlib"
    assert report["downloadBytes"] == 0 and report["packages"] == []
    assert 0 < report["requiredBytes"] < report["freeBytes"]


def test_cold_index_download_and_cache_are_distinct(project, tmp_path, monkeypatch):
    root, a, data = project
    a["delivery"]["dependencies"]["source"] = "pypi"
    a["_index"] = "https://private.invalid/simple"
    path = archive(tmp_path, data, name=None)
    calls = []
    original = pydeps._pip

    def fake_index(fs, python, args, report, default):
        if args[0] == "download":
            calls.append("download")
            (args[args.index("--dest") + 1] / WHEEL).write_bytes(data)
            return
        if args[0] == "install":
            assert (
                "--no-index" in args
                and "--require-hashes" in args
                and "--no-deps" in args
            )
        return original(fs, python, args, report, default)

    monkeypatch.setattr(pydeps, "_pip", fake_index)
    plan = preview(a, path)
    cold = plan["dependencyReport"]
    assert cold["downloadBytes"] is None
    assert cold["packages"][0]["bytes"] is None and not calls
    assert not (root / "cache").exists()
    candidate = native.prepare(a, LOCAL, plan, path, None, "downloaded", lambda _: None)
    native.validate(a, LOCAL, candidate)
    report = candidate["dependencyReport"]
    row = report["packages"][0]
    assert report["phase"] == "prepare" and report["downloadBytes"] == len(data)
    assert row["bytes"] == len(data) and row["elapsedMs"] >= 0
    assert not row["cacheHit"] and row["installed"] and row["verified"]
    assert report["installElapsedMs"] > 0
    assert "private.invalid" not in json.dumps(report)
    cached_plan = preview(a, path)
    cached = cached_plan["dependencyReport"]
    assert cached["packages"][0]["cacheHit"] and cached["downloadBytes"] == 0
    reused = native.prepare(a, LOCAL, cached_plan, path, None, "cached", lambda _: None)
    hit = reused["dependencyReport"]["packages"][0]
    assert hit["cacheHit"] and hit["installed"] and hit["verified"]
    assert calls == ["download"]
    next((root / "cache/wheels").glob("*/" + WHEEL)).write_bytes(b"bad")
    with pytest.raises(pydeps.DependencyError, match="哈希"):
        preview(a, path)


def test_unknown_target_tags_prefer_universal_and_do_not_claim_native_match():
    report = {"packages": [{"name": "orders-demo", "version": "1.2"}]}
    clean = ("orders-demo==1.2 --hash=sha256:" + "a" * 64 + "\n").encode()
    native_only = "orders_demo-1.2-cp311-cp311-linux_x86_64.whl"

    def read(filename):
        return 42, "a" * 64

    chosen = pydeps._verify_wheels(report, clean, [], [native_only, WHEEL], read)
    assert chosen["orders-demo"][0] == WHEEL
    assert report["packages"][0]["compatibility"] == "compatible"
    pydeps._verify_wheels(report, clean, [], [native_only], read)
    assert report["packages"][0]["compatibility"] == "unknown"
    with pytest.raises(pydeps.DependencyError):
        pydeps._verify_wheels(report, clean, ["py3-none-any"], [native_only], read)
    row = report["packages"][0]
    assert row["compatibility"] == "incompatible" and row["verified"] is None


def test_bad_capability_output_is_not_a_success(monkeypatch):
    monkeypatch.setattr(
        pydeps, "host_python", lambda *args, **kwargs: (0, '{"free":7,"tags":[]}')
    )
    with pytest.raises(ValueError, match="核对目标空间"):
        pydeps._target({}, None, "/tmp", {})


@pytest.mark.parametrize(
    ("output", "code"),
    [
        (
            "Warning: Retrying after NewConnectionError\nERROR: No matching distribution found",
            "source",
        ),
        ("OSError: [Errno 28] No space left on device", "disk"),
        ("Packages do not match the hashes: orders-demo==1.2", "hash"),
        ("No matching distribution found for orders-demo==1.2", "missing"),
        ("orders-demo requires a different Python", "platform"),
    ],
)
def test_pip_failure_does_not_expose_the_index_or_raw_output(output, code):
    class Failed:
        def command(self, cmd, **kwargs):
            assert "--isolated" in cmd and "--no-input" in cmd
            return 1, "https://user:SECRET@example.invalid/index\n" + output

    report = {"packages": [{"name": "orders-demo"}]}
    with pytest.raises(pydeps.DependencyError) as error:
        pydeps._pip(Failed(), "python", ["download"], report, "source")
    assert report["problem"]["code"] == code
    assert report["problem"]["hint"] in str(error.value)
    assert "SECRET" not in json.dumps(report) + str(error.value)
