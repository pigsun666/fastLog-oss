"""Opt-in, disposable service-manager rehearsal on GitHub-hosted runners only.

From the checkout root, after installing requirements.txt:
    python tests/service_smoke.py --ci

The two smoke jobs need no credentials, external hosts or downloaded wrappers.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CSHARP = """
using System;
using System.IO;
using System.ServiceProcess;

sealed class SmokeService : ServiceBase
{
    SmokeService()
    {
        ServiceName = Path.GetFileNameWithoutExtension(typeof(SmokeService).Assembly.Location);
        AutoLog = false;
        CanStop = true;
    }

    protected override void OnStart(string[] args)
    {
        string jar = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "app.jar");
        if (!File.Exists(jar)) throw new FileNotFoundException("Missing fixture JAR");
    }

    protected override void OnStop() { }
    public static void Main() { ServiceBase.Run(new SmokeService()); }
}
"""


def require_hosted_ci():
    if (
        sys.argv[1:] != ["--ci"]
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise SystemExit("Refusing service changes outside opt-in GitHub-hosted CI.")
    if sys.platform not in ("win32", "linux"):
        raise SystemExit("This rehearsal requires a Windows or Ubuntu runner.")


def run(*args, check=True, **kwargs):
    require_hosted_ci()
    return subprocess.run(args, check=check, timeout=45, **kwargs)


@contextmanager
def linux_service(root, name):
    unit = root / f"{name}.service"
    unit.write_text(
        "[Unit]\nDescription=Disposable FastLog OSS CI fixture\n"
        "[Service]\nType=exec\n"
        f"User={os.getuid()}\n"
        "NoNewPrivileges=yes\n"
        "ExecStart=/usr/bin/sleep 600\n"
        "RuntimeMaxSec=600\n",
        encoding="ascii",
    )
    manager = ("sudo", "-n", "systemctl")
    link = Path("/run/systemd/system") / unit.name
    if link.exists() or link.is_symlink():
        raise RuntimeError("Unexpected unit name collision")
    try:
        run(*manager, "--runtime", "link", "--", unit)
        if not link.is_symlink() or link.resolve() != unit:
            raise RuntimeError("Unexpected systemd registration")
        yield unit.name
    finally:
        # The link exists only in /run. Never enable a service at boot.
        if link.is_symlink() and link.resolve() == unit:
            try:
                run(*manager, "stop", "--", unit.name)
            finally:
                run(*manager, "--runtime", "disable", "--", unit.name)
                if link.is_symlink():
                    raise RuntimeError("Could not remove the disposable systemd link")


@contextmanager
def windows_service(root, name):
    # Windows PowerShell includes the Framework compiler and ServiceBase.
    binary = root / f"{name}.exe"
    compile_service = (
        "$ErrorActionPreference = 'Stop'\n"
        f"$src = @'\n{CSHARP}\n'@\n"
        "Add-Type -TypeDefinition $src -Language CSharp "
        "-ReferencedAssemblies System.dll,System.ServiceProcess.dll "
        "-OutputType ConsoleApplication -OutputAssembly $env:SMOKE_EXE"
    )
    run(
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        compile_service,
        env={**os.environ, "SMOKE_EXE": str(binary)},
    )
    # Grant LocalService read/execute permission only on this fixture directory.
    run("icacls.exe", root, "/grant", "*S-1-5-19:(OI)(CI)RX")
    run(
        "sc.exe",
        "create",
        name,
        "binPath=",
        f'"{binary}"',
        "start=",
        "demand",
        "obj=",
        r"NT AUTHORITY\LocalService",
    )
    try:
        yield name
    finally:
        try:
            run("sc.exe", "stop", name, check=False, stdout=subprocess.DEVNULL)
        finally:
            run("sc.exe", "delete", name)
            # SCM deletion is asynchronous while the service is stopping.
            deadline = time.monotonic() + 30
            while (
                run(
                    "sc.exe", "query", name, check=False, stdout=subprocess.DEVNULL
                ).returncode
                != 1060
            ):
                if time.monotonic() >= deadline:
                    raise RuntimeError("Disposable Windows service still registered")
                time.sleep(0.25)


def expect(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise(engine, root, unit):
    windows = sys.platform == "win32"
    host = {
        "id": "fixture",
        "transport": "local",
        "os": "Windows" if windows else "Linux",
    }
    live = root / "app.jar"
    app = {
        "mode": "win" if windows else "systemd",
        "path": str(live),
        "unit": unit,
        "control": True,
        "sudo": not windows,
    }
    expect(engine.check(app, host)["state"] == "stopped", "New service must be stopped")
    for action, expected in (
        ("start", "running"),
        ("stop", "stopped"),
        ("start", "running"),
    ):
        expect(
            engine.control(app, host, action) == expected, f"Control failed: {action}"
        )
        expect(
            engine.service_state(app, host) == expected,
            f"Incorrect status after {action}",
        )

    def verify(version):
        expect(engine.service_state(app, host) == "running", "Service did not restart")
        expect(live.read_bytes() == version, "Unexpected live artifact")

    def publish(rid, content, probe):
        package = root / f"{rid}.jar"
        package.write_bytes(content)
        work = root / rid
        work.mkdir()
        return engine.deploy(app, host, package, work, rid, "", {}, print, probe)

    backup = Path(publish("good", b"release-2", lambda: verify(b"release-2")))
    expect(backup.read_bytes() == b"release-1", "Missing original backup")
    verify(b"release-2")

    observations = []

    def fail_first_probe():
        observations.append(live.read_bytes())
        if len(observations) == 1:
            verify(b"release-3")
            raise RuntimeError("Intentional CI probe failure")
        verify(b"release-2")

    try:
        publish("bad", b"release-3", fail_first_probe)
    except engine.DeployError as exc:
        expect(
            exc.recovery == "restored" and "Intentional CI probe failure" in str(exc),
            str(exc),
        )
        expect(Path(exc.backup).read_bytes() == b"release-2", "Wrong rollback backup")
    else:
        raise RuntimeError("Failed probe unexpectedly reported success")
    expect(
        observations == [b"release-3", b"release-2"], "Missing rollback verification"
    )
    verify(b"release-2")
    if windows:
        work = root / "history"
        work.mkdir()
        current = engine.restore(
            app, host, backup, work, "history", print, lambda: verify(b"release-1")
        )
        expect(
            Path(current).read_bytes() == b"release-2", "History restore skipped backup"
        )
        verify(b"release-1")
    expect(
        engine.control(app, host, "stop") == "stopped", "Final stop was not confirmed"
    )


def main():
    require_hosted_ci()
    # Windows runner output is piped; engine progress messages are in Chinese.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    engine = importlib.import_module("fastlog.engine")
    name = "FastLogOSSCi" + uuid.uuid4().hex
    register = windows_service if sys.platform == "win32" else linux_service
    with tempfile.TemporaryDirectory(
        prefix="fastlog-ci-", dir=os.environ["RUNNER_TEMP"]
    ) as temp:
        root = Path(temp).resolve()
        (root / "app.jar").write_bytes(b"release-1")
        with register(root, name) as unit:
            exercise(engine, root, unit)
    print("OK: service control, deployment, recovery, and cleanup")


if __name__ == "__main__":
    main()
