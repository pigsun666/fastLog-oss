"""Opt-in smoke test. Uses only existing python:3.12-slim and 3.13-slim images."""

from __future__ import annotations

import json
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import urlopen

import yaml
from compose_smoke import API

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog import compose
from fastlog.engine_io import Endpoint
from fastlog.schema import local


@contextmanager
def fixture(binding=False, *, sqlite=False):
    """A fresh Compose project with an HTTP API and unrelated running worker."""
    project = "fladopt" + secrets.token_hex(8)
    host = local()
    with (
        tempfile.TemporaryDirectory(prefix=project) as folder,
        Endpoint({}, host) as fs,
    ):
        root = Path(folder).resolve() / "project"
        root.mkdir()
        docker = compose.docker(fs)

        def call(*args):
            return subprocess.check_output(
                [*docker, *args], text=True, timeout=90
            ).strip()

        def image(version):
            data = json.loads(call("image", "inspect", f"python:{version}-slim"))[0]
            ref = next(r for r in data["RepoDigests"] if r.startswith("python@sha256:"))
            return ref, data["Os"] + "/" + data["Architecture"]

        old, platform = image("3.12")
        new, second = image("3.13")
        assert platform == second
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]

        def verify(expected="3.12"):
            for _ in range(50):
                try:
                    with urlopen(
                        f"http://127.0.0.1:{port}/ready", timeout=1
                    ) as response:
                        actual = response.read().decode()
                        if actual != expected:
                            raise ValueError("unexpected demo version")
                        return "HTTP 200 · " + actual
                except OSError:
                    time.sleep(0.2)
            raise ValueError("local fixture did not become ready")

        model = {
            "services": {
                "api": {
                    "image": "python:3.12-slim",
                    "platform": platform,
                    "command": ["python", "-c", API],
                    "ports": [f"127.0.0.1:{port}:8080"],
                },
                "worker": {
                    "image": old,
                    "command": ["python", "-c", "import time; time.sleep(1800)"],
                },
            }
        }
        if sqlite:
            # Private writable layer only. No volume, database port or host mount.
            model["services"]["db"] = {
                "image": old,
                "network_mode": "none",
                "command": ["python", "-c", "import time; time.sleep(1800)"],
            }
        config = root / "compose.yaml"
        config.write_text(yaml.safe_dump(model), encoding="utf-8")
        override = root / "compose.fastlog.yaml"
        cli = [
            "compose",
            "--project-directory",
            str(root),
            "-p",
            project,
            "-f",
            str(config),
        ]
        if binding:
            override.write_text(
                yaml.safe_dump({"services": {"api": {"image": old}}}), encoding="utf-8"
            )
            cli += ["-f", str(override)]
        spec = dict(
            id="shop-api",
            name="商城 API",
            host=host["id"],
            account=host["accounts"][0],
            env="测试",
            kind="compose",
            directory=str(root),
            port=port,
            health="/ready",
            version="/version",
            release="3.12",
            project=project,
            service="api",
            files=[config.name],
            managed_override=override.name,
            profiles=[],
            env_file="",
            repository="python",
            platform=platform,
            internalPort=8080,
            stateless=True,
            timeout=25,
        )

        def identity(service):
            cid = call(*cli, "ps", "-q", service)
            assert cid
            return cid, call(
                "container", "inspect", "--format", "{{.State.StartedAt}}", cid
            )

        def sibling():
            return identity("worker")

        def target():
            return identity("api")

        assert not call(
            "container",
            "ls",
            "-aq",
            "--filter",
            "label=com.docker.compose.project=" + project,
        )
        try:
            call(*cli, "up", "-d", "--pull", "never", "--no-build")
            verify()
            initial = sibling()
            extra = {}
            if sqlite:
                db = identity("db")
                rows = [
                    [1, secrets.token_hex(12), 349],
                    [2, secrets.token_hex(12), 781],
                ]
                call("exec", db[0], "python", "-I", "-c", _SEED, json.dumps(rows))

                def unchanged():
                    assert sibling() == initial and identity("db") == db
                    actual = json.loads(
                        call("exec", db[0], "python", "-I", "-c", _READ)
                    )
                    assert actual == rows, "SQLite sidecar data changed"

                unchanged()
                extra["unchanged"] = unchanged
            yield SimpleNamespace(
                spec=spec,
                host=host,
                root=root,
                old=old,
                new=new,
                verify=verify,
                sibling=sibling,
                initial=initial,
                call=call,
                target=target,
                override=override,
                **extra,
            )
        finally:
            call(*cli, "down", "--timeout", "2")
            if sqlite:
                label = "label=com.docker.compose.project=" + project
                assert not call("container", "ls", "-aq", "--filter", label)
                assert not call("network", "ls", "-q", "--filter", label)


_SEED = """
import sqlite3, json, sys
with sqlite3.connect('/tmp/sidecar.sqlite') as db:
    db.execute('CREATE TABLE orders(id INTEGER PRIMARY KEY, code TEXT, cents INTEGER)')
    db.executemany('INSERT INTO orders VALUES (?, ?, ?)', json.loads(sys.argv[1]))
"""
_READ = """
import sqlite3, json
with sqlite3.connect('file:/tmp/sidecar.sqlite?mode=ro',uri=True) as db:
    print(json.dumps(db.execute('SELECT * FROM orders ORDER BY id').fetchall()))
"""


def release_cycle(f, report):
    """Test the same immutable inputs after a separate operator-style rebuild."""
    app = {**report["app"], "publish": True}
    before = compose.inspect(app, f.host)["current"]
    assert before["image"] == f.old
    before["version"] = "3.12"
    original = f.target()
    plan = compose.preview(app, f.host, {"image": f.new, "version": "3.13"}, None)
    local_image = compose.Project.image

    def offline(project, ref, *, pull=False):
        # Keep this fixture offline even if an image disappears during the test.
        return local_image(project, ref, pull=False)

    with patch.object(compose.Project, "image", offline):
        candidate = compose.prepare(app, f.host, plan, None, None, "candidate", print)
    assert original == f.target()
    f.unchanged()
    compose.validate(app, f.host, candidate)
    compose.switch(app, f.host, before, candidate, "publish", print, f.verify)
    published = f.target()
    assert published[0] != original[0]
    f.verify("3.13")
    f.unchanged()
    with Endpoint(app, f.host) as fs:
        args = compose.Project(app, fs, release=True).command()
    f.call(
        *args,
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--force-recreate",
        "api",
    )
    rebuilt = f.target()
    assert rebuilt[0] != published[0]
    f.verify("3.13")
    live = compose.inspect(app, f.host)["current"]
    assert live["image"] == f.new and live["imageId"] == candidate["imageId"]
    f.unchanged()
    compose.validate(app, f.host, before)
    compose.switch(app, f.host, candidate, before, "rollback", print, f.verify)
    assert f.target()[0] != rebuilt[0]
    f.verify("3.12")
    restored = compose.inspect(app, f.host)["current"]
    assert restored["image"] == f.old and restored["imageId"] == before["imageId"]
    f.unchanged()


def exercise(binding=False, fail=False, *, sqlite=False):
    from fastlog import adopt_compose as adapter
    from fastlog import trial
    from fastlog.engine import DeployError

    with fixture(binding, sqlite=sqlite) as f:
        spec = f.spec
        selected = {
            **spec,
            "project": "",
            "service": "",
            "files": [],
            "platform": "",
            "repository": "",
            "port": 0,
            "internalPort": 0,
        }
        resolved = adapter.discover(selected, f.host)
        assert resolved == spec, (resolved, spec)
        before = f.target()
        original = f.override.read_bytes() if binding else None
        report = adapter.inspect(spec, f.host)
        assert report["canTrial"] and report["canAdopt"], report["blockers"]
        assert report["bindingOnly"] == binding
        assert API not in json.dumps(report)
        records = {}
        ctx = SimpleNamespace(
            note=lambda msg: print(msg, flush=True),
            key=secrets.token_hex(12),
            policy=dict(checks=2, interval=1),
            spec=spec,
            checkpoint=lambda **kw: records.update(kw),
            verify=f.verify,
            cancelled=lambda: False,
        )
        ctx.sandbox = lambda *args, **kw: trial.sandbox(ctx, *args, **kw)
        if not fail:
            proof = adapter.trial(spec, f.host, report, ctx)
            assert proof["checks"] == 2 and not records["trialId"]
        baseline = adapter.prepare(spec, f.host, report, ctx)
        assert before == f.target() and f.initial == f.sibling()
        assert (f.override.read_bytes() if f.override.exists() else None) == original
        if sqlite:
            f.unchanged()
        if fail:
            attempts = []

            def once(version):
                attempts.append(version)
                if len(attempts) == 1:
                    raise ValueError("simulated HTTP failure")
                return f.verify(version)

            ctx.verify = once
            try:
                adapter.adopt(spec, f.host, report, baseline, ctx)
                raise AssertionError("expected health rejection")
            except DeployError as e:
                assert e.recovery == "restored", e.recovery
            assert (
                len(attempts) == 2
                and not f.override.exists()
                and f.initial == f.sibling()
            )
            f.verify()
            if sqlite:
                f.unchanged()
            return
        adapter.adopt(spec, f.host, report, baseline, ctx)
        assert (before == f.target()) == binding
        assert f.override.is_file() and f.sibling() == f.initial
        assert adapter.reconcile(spec, f.host, report, baseline, ctx) == "managed"
        f.verify()
        if sqlite:
            f.unchanged()
            release_cycle(f, report)
        managed = f.target()
        adapter.undo(spec, f.host, report, baseline, ctx)
        assert f.sibling() == f.initial
        if sqlite:
            f.unchanged()
        if binding:
            assert managed == f.target() and f.override.read_bytes() == original
        else:
            assert not f.override.exists()
            assert adapter.reconcile(spec, f.host, report, baseline, ctx) == "original"
        f.verify()


if __name__ == "__main__":
    exercise(sqlite=True)
    exercise(binding=True, sqlite=True)
    exercise(fail=True, sqlite=True)
    print(
        "PASS: discovery, isolated trial, same-image adoption, binding only, publish, managed rebuild, rollback, undo, HTTP recovery and unchanged worker/SQLite sidecars"
    )
