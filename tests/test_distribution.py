"""Offline checks for installation paths and the release archive contract."""

import io
import os
import shutil
import subprocess
import sys
import venv
import zipfile
from pathlib import Path

import pytest

from fastlog import __version__
from scripts.build_preview import tree_names, verify_archive
from scripts.check_python import check

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "version, code, hint",
    [
        ((3, 10), 1, "版本过低"),
        ((3, 11), 0, ""),
        ((3, 12), 0, ""),
        ((3, 13), 0, "尚未验证"),
    ],
)
def test_interpreter_range(version, code, hint, capsys):
    assert check(version) == code
    output = capsys.readouterr()
    assert not output.out
    if hint:
        assert hint in output.err
    else:
        assert not output.err


def test_foreground_launcher_version_never_creates_instance(tmp_path):
    root = tmp_path / "测试 FastLog"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    launcher = "start.bat" if os.name == "nt" else "start.sh"
    for name in ("check_python.py", launcher):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    # No pip installation. Use the same application and dependencies as pytest.
    venv.EnvBuilder(with_pip=False).create(root / ".venv")
    home = tmp_path / "未初始化的实例"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")}
    env.update(
        FASTLOG_OSS_HOME=str(home),
        PYTHONPATH=os.pathsep.join([str(ROOT), *filter(None, sys.path)]),
        PYTHONIOENCODING="cp1252:strict",
    )
    args = (
        ["cmd.exe", "/d", "/c", r"scripts\start.bat"]
        if os.name == "nt"
        else ["sh", str(scripts / launcher)]
    )
    run = subprocess.run(
        [*args, "--version"],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=True,
    )
    assert run.stdout.decode("utf-8").strip() == __version__
    assert not home.exists()


def make_archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, (mode, content) in files.items():
            entry = zipfile.ZipInfo("console/" + name)
            entry.external_attr = mode << 16
            z.writestr(entry, content)
    return zipfile.ZipFile(data)


def test_non_ascii_names_and_platform_metadata():
    files = {
        "docs/升级 指引.md": (0o644, b"upgrade"),
        "scripts/start.sh": (0o755, b"#!/bin/sh\n"),
        "Start.command": (0o755, b"#!/bin/sh\n"),
        "scripts/start.bat": (0o644, b"@echo off\r\n"),
    }
    names = tree_names(b"".join(n.encode("utf-8") + b"\0" for n in files))
    assert names == list(files)
    with make_archive(files) as archive:
        verify_archive(archive, "console", names)
        with pytest.raises(ValueError, match="不完整"):
            verify_archive(archive, "console", [*names, "missing"])


@pytest.mark.parametrize(
    "name, mode, content, reason",
    [
        ("scripts/start.bat", 0o644, b"@echo off\n", "CRLF"),
        ("scripts/service.bat", 0o644, b"echo\r\nexit\n", "CRLF"),
        ("scripts/FastLogOSS.service", 0o644, b"[Unit]\r\n", "LF"),
        ("scripts/start.sh", 0o755, b"#!/bin/sh\r\n", "LF"),
        ("Start.command", 0o644, b"#!/bin/sh\n", "执行权限"),
        ("scripts/start.sh", 0o755, b"echo hello\n", "解释器"),
    ],
)
def test_reject_broken_launchers(name, mode, content, reason):
    with make_archive({name: (mode, content)}) as archive:
        with pytest.raises(ValueError, match=reason):
            verify_archive(archive, "console", [name])
