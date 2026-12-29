"""Bounded, read-only project hints for one administrator-approved workspace."""

from __future__ import annotations

import os
import re
import stat
import time
from contextlib import contextmanager
from copy import deepcopy
from pathlib import PurePosixPath

from fastapi import APIRouter, Depends, Request
from pydantic import StrictBool

from . import adoption_schema, schema
from .engine_io import Endpoint
from .engine_services import systemctl, unit
from .hosts import SSH_ERRORS

MAX_FOLDERS = 48
MAX_ENTRIES = 2048
MAX_SAMPLES = 64
SAMPLE_BYTES = 16384
UNIT_BYTES = 256 * 1024
SKIP = {
    "__pycache__",
    "node_modules",
    "venv",
    "wheels",
    "cache",
    "logs",
    "data",
    "media",
    "uploads",
    "vendor",
    "secrets",
    "private",
    "credentials",
    "backups",
}
COMPOSE = {"compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"}
PYTHON = {"main.py", "app.py", "server.py", "manage.py", "wsgi.py", "asgi.py"}
MANIFESTS = {"requirements.txt", "requirements.lock", "pyproject.toml", "Pipfile"}
LAUNCHERS = {
    "start.sh",
    "run.sh",
    "serve.sh",
    "launch.sh",
    "boot.sh",
    "entrypoint.sh",
    "docker-entrypoint.sh",
    "Procfile",
}
FRAMEWORKS = ("FastAPI", "Flask", "Django", "Uvicorn", "Gunicorn")
SKIPPED = "有文件或子目录不可用，已跳过。请核对读取权限和路径。"
LIMIT = "已达到查找上限，请指定更小的项目文件夹再查找。"


class Selection(schema.Model):
    rev: str
    host: schema.ID
    account: schema.Name
    directory: str
    services: StrictBool = False


def _target(cfg, access, s):
    root = access["sourceRoot"]
    if not root or s.host != access["host"] or s.account != access["account"]:
        raise ValueError("请先允许查看这台服务器、账号和项目文件夹")
    h = adoption_schema.host_for(cfg, access)
    p = PurePosixPath(s.directory)
    if (
        len(PurePosixPath(root).parts) < 3
        or not p.is_absolute()
        or not p.is_relative_to(PurePosixPath(root))
        or str(p) != s.directory
        or ".." in p.parts
        or s.directory.startswith("//")
        or "\\" in s.directory
        or not s.directory.isprintable()
    ):
        raise ValueError("只能查找允许查看的项目文件夹及其子目录")
    try:
        schema.path_check(s.directory, h, cfg.store)
    except RuntimeError as exc:
        raise ValueError("项目文件夹路径含有循环链接") from exc
    return deepcopy(h)


@contextmanager
def _open_folder(fs, path):
    if fs.remote:
        attr = fs.canonical(path)
        if not attr or not stat.S_ISDIR(attr.st_mode):
            raise ValueError("请指定可读取的项目文件夹")
        yield None
        return
    # Anchor lookups to the directory descriptor even if a name is replaced.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            new = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = new
        yield fd
    finally:
        os.close(fd)


def _entries(fs, folder, fd):
    if fs.remote:
        for attr in fs.ftp.listdir_iter(str(folder), read_aheads=2):
            yield attr.filename, attr.st_mode
    else:
        with os.scandir(fd) as listing:
            for item in listing:
                yield item.name, item.stat(follow_symlinks=False).st_mode


def _sample(fs, folder, fd, name, *, limit=SAMPLE_BYTES):
    # Never import project modules or evaluate a launch script.
    if fs.remote:
        path = folder / name
        attr = fs.canonical(path)
        if not attr or not stat.S_ISREG(attr.st_mode):
            raise ValueError("文件已变更")
        with fs.ftp.open(str(path), "rb", bufsize=0) as stream:
            if not stat.S_ISREG(stream.stat().st_mode):
                raise ValueError("文件已变更")
            return stream.read(limit)
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    file = os.open(name, flags, dir_fd=fd)
    try:
        if not stat.S_ISREG(os.fstat(file).st_mode):
            raise ValueError("文件已变更")
        with os.fdopen(file, "rb", closefd=False) as stream:
            return stream.read(limit)
    finally:
        os.close(file)


def _features(name, sample):
    text = sample.decode("utf-8", "ignore")
    text = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
    labels = {label for label in FRAMEWORKS if re.search(rf"\b{label}\b", text, re.I)}
    if (name in LAUNCHERS or name.endswith(".service")) and re.search(
        r"(?:^|[=\s/])python(?:3(?:\.\d+)?)?\s+", text, re.M
    ):
        labels.add("Python 启动命令")
    return labels


def _projects(folder, files, features):
    result = []

    def add(kind, entries, hints, note):
        entry = next(iter(entries)) if len(entries) == 1 else ""
        if len(entries) > 1:
            note = "发现多个可能的入口，需手动选择。" + note
        result.append(
            dict(
                kind=kind,
                name=folder.name,
                directory=str(folder),
                entry=entry,
                hints=hints,
                units=[],
                note=note,
            )
        )

    py = {f for f in files if f.endswith(".py")}
    if py or files & MANIFESTS or features:
        hints = [f for f in (*FRAMEWORKS, "Python 启动命令") if f in features]
        if "manage.py" in py and "Django" not in hints:
            hints.append("manage.py")
        if files & LAUNCHERS:
            hints.append("启动文件")
        if any(f.endswith(".service") for f in files):
            hints.append("systemd 服务文件")
        if files & MANIFESTS:
            hints.append("依赖清单")
        add(
            "python",
            py & PYTHON or py,
            hints or ["Python 文件"],
            "需要核对实际启动方式和版本。框架或启动器名称仅来自文件，不能确认接管条件。",
        )
    if dc := files & COMPOSE:
        add(
            "compose",
            dc,
            ["Compose 配置"],
            "还没有读取容器状态，继续时需单独核对服务和数据。",
        )
    if jars := {f for f in files if f.lower().endswith(".jar")}:
        add("java", jars, ["JAR 文件"], "请核对 JAR 文件和已有的启动方式。")
    if "index.html" in files:
        add(
            "site",
            {"index.html"},
            ["网站首页"],
            "请确认这是要发布的网站目录，核对要保留的文件。",
        )
    if not result and (scripts := {f for f in files if f.endswith(".sh")}):
        add(
            "script",
            scripts,
            ["Shell 脚本"],
            "仅供查看，未执行脚本。请先核对项目类型。",
        )
    if len(result) > 1:
        for row in result:
            row["note"] = "同一目录有多类项目，请先选对类型。" + row["note"]
    return result


def _units(fs, scope, directories):
    operator = {}
    if scope == "user":
        code, value = fs.command(["id", "-u"], timeout=5)
        if code or not value.strip().isdecimal() or len(value.strip()) > 10:
            raise ValueError("无法确认用户")
        operator = dict(runtime=dict(kind="systemd", scope=scope, uid=int(value)))
    # Return only exact working directory matches. No arguments, environment,
    # PID, or unit definition are requested, even for a matched service.
    code, text = fs.command(
        systemctl(operator, fs)
        + [
            "show",
            "--no-pager",
            "--property=Id,WorkingDirectory,ActiveState",
            "--",
            "*.service",
        ],
        timeout=8,
        limit=UNIT_BYTES,
    )
    if code or len(text.encode()) >= UNIT_BYTES:
        raise ValueError("无法读取服务列表")
    for block in text.strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        directory = fields.get("WorkingDirectory")
        name = fields.get("Id", "")
        active = fields.get("ActiveState")
        if directory not in directories or not active or len(name) > 180:
            continue
        try:
            unit({"mode": "systemd", "unit": name})
        except ValueError:
            continue
        yield directory, dict(unit=name, scope=scope, active=active == "active")


def _attach_units(fs, projects, warnings):
    if fs.host["os"] != "Linux":
        warnings.add("只有 Linux 支持核对系统和用户服务。本次仅查看项目文件。")
        return
    directories = {row["directory"]: [] for row in projects}
    for scope, label in (("system", "系统服务"), ("user", "当前账号的用户服务")):
        try:
            for path, service in _units(fs, scope, directories):
                matches = directories[path]
                if len(matches) < 8:
                    matches.append(service)
                else:
                    warnings.add("同一目录匹配的服务过多，仅列出前 8 个。")
        except (*SSH_ERRORS, ValueError):
            warnings.add(f"无法核对{label}，请检查 systemd 和当前账号权限。")
    for row in projects:
        row["units"] = directories[row["directory"]]
        if row["units"]:
            row["note"] += "服务使用相同的工作目录，仍需核对是否属于此项目。"


def discover(s, h):
    projects, warnings = [], set()
    entries = scanned = samples = 0
    deadline = time.monotonic() + 25
    with Endpoint({"account": s.account}, h) as fs:
        root = fs.Path(s.directory)
        folders = [root]
        for folder in folders:
            if entries >= MAX_ENTRIES or time.monotonic() >= deadline:
                warnings.add(LIMIT)
                break
            files, features = set(), set()
            children = []
            try:
                with _open_folder(fs, folder) as fd:
                    for name, mode in _entries(fs, folder, fd):
                        entries += 1
                        if entries > MAX_ENTRIES or time.monotonic() >= deadline:
                            warnings.add(LIMIT)
                            break
                        if (
                            not name
                            or name.startswith((".", "-"))
                            or not name.isprintable()
                            or "/" in name
                            or "\\" in name
                            or len(name) > 180
                            or len(str(folder / name)) > 2048
                            or mode is None
                        ):
                            continue
                        if stat.S_ISREG(mode):
                            files.add(name)
                        elif folder == root and stat.S_ISDIR(mode) and name not in SKIP:
                            children.append(folder / name)
                    targets = files & (PYTHON | MANIFESTS | LAUNCHERS)
                    targets.update(f for f in files if f.endswith(".service"))
                    for name in sorted(targets):
                        if samples >= MAX_SAMPLES or time.monotonic() >= deadline:
                            warnings.add(LIMIT)
                            break
                        samples += 1
                        try:
                            features.update(
                                _features(name, _sample(fs, folder, fd, name))
                            )
                        except (OSError, ValueError):
                            warnings.add(SKIPPED)
            except (OSError, ValueError) as exc:
                if folder == root:
                    raise ValueError(
                        "无法读取指定文件夹，请确认目录存在、有权限且路径不含链接"
                    ) from exc
                warnings.add(SKIPPED)
                continue
            scanned += 1
            projects.extend(_projects(folder, files, features))
            if children:
                if len(children) >= MAX_FOLDERS:
                    warnings.add(LIMIT)
                folders.extend(sorted(children)[: MAX_FOLDERS - 1])
        if s.services and projects:
            _attach_units(fs, projects, warnings)
    return dict(
        projects=projects,
        warnings=sorted(warnings),
        truncated=LIMIT in warnings,
        scanned=scanned,
    )


def router(cfg, admin_only):
    api = APIRouter(prefix="/api", dependencies=[Depends(admin_only)])

    @api.post("/discovery")
    def inventory(request: Request, selection: Selection):
        with cfg.lock:
            cfg.ensure(selection.rev)
            h = _target(cfg, request.app.state.adoption.access, selection)
        try:
            result = discover(selection, h)
        except SSH_ERRORS as exc:
            raise ValueError("无法完成查找，请核对连接和账号读取权限") from exc
        with cfg.lock:
            cfg.ensure(selection.rev)
            return result

    return api
