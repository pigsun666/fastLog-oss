"""Opt-in Python adoption and release smoke test on entirely new loopback services."""

import argparse
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from examples.python.setup_adoption import setup  # noqa: E402
from fastlog import adopt_python, delivery, native, trial  # noqa: E402
from fastlog.engine_io import digest  # noqa: E402
from fastlog.schema import local  # noqa: E402
from fastlog.storage import uid  # noqa: E402


class Context:
    policy = {"checks": 2, "interval": 1}

    def __init__(self, spec, base):
        self.spec = spec
        self.key = uid()
        self.work = base / self.key
        self.work.mkdir()
        self.resources = {}

    def note(self, text):
        print(text, flush=True)

    def checkpoint(self, **data):
        self.resources.update(data)

    def verify(self, version):
        app = {**self.spec, "probe": "http", "_policy": self.policy, "timeout": 10}
        return delivery.verify(app, local(), version, self.note)

    def cancelled(self):
        return False

    def sandbox(self, *args, **kwargs):
        return trial.sandbox(self, *args, **kwargs)


@contextmanager
def demo():
    with tempfile.TemporaryDirectory(prefix="fl-python-onboard-") as temp:
        base = Path(temp).resolve()
        spec = setup(base / "adopt", port=0, launch=True)
        try:
            yield base, spec
        finally:
            for key in ("managedScripts", "scripts"):
                subprocess.run([Path(spec[key]) / "stop"], check=True, timeout=15)


def smoke(use_docker=True):
    host = local()
    with demo() as (base, s):
        report = adopt_python.inspect(s, host)
        assert report["canAdopt"], report["blockers"]
        if use_docker:
            proof = adopt_python.trial(s, host, report, Context(s, base))
            assert proof["originalUnchanged"] and proof["version"] == s["release"]
        else:
            print("Adapter-only test. Docker trial skipped.")
        baseline = adopt_python.prepare(s, host, report, Context(s, base))
        assert adopt_python.inspect(s, host)["fingerprint"] == report["fingerprint"]
        ctx = Context(s, base)
        adopt_python.adopt(s, host, report, baseline, ctx)
        assert adopt_python.reconcile(s, host, report, baseline, ctx) == "managed"
        app = report["app"]
        assert not app["control"] and not app["publish"]
        old = native.inspect(app, host)["current"]
        assert old["version"] == s["release"]
        path = base / "adopt/legacy/packages/orders-1.5.0.zip"
        with path.open("rb") as stream:
            plan = native.preview(
                app, host, dict(version="1.5.0", sha=digest(stream)), path
            )
        new = native.prepare(app, host, plan, path, ctx.work, uid(), ctx.note)
        native.switch(app, host, old, new, uid(), ctx.note, ctx.verify)
        assert native.inspect(app, host)["current"]["version"] == "1.5.0"
        native.switch(app, host, new, old, uid(), ctx.note, ctx.verify)
        adopt_python.undo(s, host, report, baseline, ctx)
        assert not (Path(s["root"]) / "current").is_symlink()
        assert adopt_python.reconcile(s, host, report, baseline, ctx) == "original"
    print("Python adoption, prepared release, rollback and undo passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--without-docker",
        action="store_true",
        help="Exercise service transitions only",
    )
    smoke(not parser.parse_args().without_docker)
