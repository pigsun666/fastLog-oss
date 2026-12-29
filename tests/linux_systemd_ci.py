"""Exercise the Python service on a disposable GitHub-hosted Ubuntu VM only."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

from linux_systemd_probe import LOCAL, compare, snapshot, target
from service_smoke import require_hosted_ci, run
from test_native import free_port

from examples.python.setup_demo import setup
from fastlog import delivery, native
from fastlog.engine_io import Endpoint
from fastlog.engine_services import systemctl


def observe(app):
    return snapshot(
        app,
        LOCAL,
        Path("/etc/machine-id").read_text().strip(),
        Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    )


def exercise(root, scope):
    name = f"fastlog-orders-ci-{uuid.uuid4().hex}.service"
    app = target(name, scope, os.getuid())
    with Endpoint(app, LOCAL) as fs:
        try:
            ctrl = systemctl(app, fs)
        except ValueError:
            if scope != "user":
                raise
            print(
                "::warning::No existing user bus. User manager check skipped. No login policies modified."
            )
            return
    port = free_port()
    app = {
        **setup(root, port, launch=False),
        **app,
        "probe": "http",
        "port": port,
        "health": "/ready",
        "version": "/version",
        "timeout": 15,
        "_policy": {"interval": 1, "checks": 2},
    }
    # Transient services are removed by systemd on exit, even on cancelled jobs.
    if scope == "user":
        start = [*ctrl[:-2], "systemd-run", "--user"]
        stop = ctrl
    else:
        start = ["sudo", "-n", "systemd-run", f"--uid={os.getuid()}"]
        stop = ["sudo", "-n", *ctrl]
    run(
        *start,
        "--collect",
        "--service-type=exec",
        f"--unit={name}",
        "--property=RuntimeMaxSec=120",
        "--property=NoNewPrivileges=yes",
        "--property=StandardOutput=journal",
        "--",
        str(root / "bin/run"),
    )
    try:
        delivery.verify(app, LOCAL, "1.4.2", print)
        first = observe(app)
        report = native.inspect(app, LOCAL)
        if report["state"] != "running" or report["current"]["version"] != "1.4.2":
            raise RuntimeError("Running version mismatch")
        compare(first, observe(app), reboot=False)
        # The runner's log permissions vary. Do not elevate to read logs.
        end = time.monotonic() + 5
        while True:
            try:
                text = delivery.output(app, LOCAL, tail=100, since=300)
            except ValueError:
                print(
                    f"::warning::{scope} journal unavailable to runner. Log check skipped."
                )
                break
            if "orders 1.4.2 ready on" in text:
                print(scope, "Python version, process identity and journal verified.")
                break
            if time.monotonic() >= end:
                raise RuntimeError(
                    "The loopback fixture's startup message was not found"
                )
            time.sleep(0.25)
    finally:
        run(*stop, "stop", "--", name)


def main():
    require_hosted_ci()
    if sys.platform != "linux" or os.getenv("RUNNER_OS") != "Linux" or os.getuid() == 0:
        raise SystemExit("Requires a non-root Ubuntu runner")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as folder:
        for scope in ("system", "user"):
            exercise(Path(folder).resolve() / scope, scope)


if __name__ == "__main__":
    main()
