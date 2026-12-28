"""Typed, administrator-scoped input and evidence for onboarding."""

import hashlib
import json
import re
import stat
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, StrictBool, ValidationError

from . import delivery, monitor, schema
from .engine_archive import relative
from .engine_io import Endpoint
from .schema import ID, LOCAL, Model, Name, lookup


class Access(Model):
    host: ID = "local"
    account: Name = LOCAL
    sourceRoot: str = ""
    managedRoot: str = ""
    trial: StrictBool = False
    adopt: StrictBool = False


class Spec(Model):
    id: ID
    name: Name
    host: ID = "local"
    account: Name = LOCAL
    env: Literal["测试", "预发", "生产"] = "测试"
    kind: Literal["auto", "python", "compose"] = "auto"
    directory: str = ""
    port: int = Field(0, ge=0, le=65535, strict=True)
    health: str = "/ready"
    version: str = "/version"
    release: str = ""
    timeout: int = Field(60, ge=5, le=600, strict=True)
    logs: list[ID] = Field(default=[], max_length=50)
    entry: str = "server.py"
    python: str = ""
    root: str = ""
    scripts: str = ""
    managedScripts: str = ""
    unit: str = ""
    managedUnit: str = ""
    scope: Literal["user", "system"] = "system"
    strategy: Literal["stdlib", "pip_locked"] = "stdlib"
    wheel_dir: str = ""
    runner: str = "python:3.12-slim"
    passPort: StrictBool = False
    stateless: StrictBool = False
    allowStatus: StrictBool = False
    project: str = ""
    service: str = ""
    files: list[str] = Field(default=[], max_length=12)
    managed_override: str = "compose.fastlog.yaml"
    profiles: list[str] = Field(default=[], max_length=24)
    env_file: str = ""
    repository: str = ""
    platform: str = ""
    internalPort: int = Field(0, ge=0, le=65535, strict=True)


def parse(model, value):
    try:
        result = model.model_validate(value).model_dump()
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
        raise ValueError("请检查接入字段 " + field[:100]) from None
    for s in result.values():
        if isinstance(s, str) and any(ord(c) < 32 for c in s):
            raise ValueError("接入字段不能包含控制字符")
    return result


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def host_for(cfg, spec):
    h = lookup(cfg.current()["hosts"], spec["host"])
    if spec["account"] not in h["accounts"] or h["os"] not in {"Linux", "macOS"}:
        raise ValueError("请选择当前已登记的 Linux 或本机 macOS 账号")
    return h


def access_check(cfg, access):
    h = host_for(cfg, access)
    roots = []
    for k in ("sourceRoot", "managedRoot"):
        if path := access[k]:
            p = PurePosixPath(path)
            if len(p.parts) < 3 or p.as_posix() != path or path.startswith("//"):
                raise ValueError("授权目录须是独立的绝对项目路径")
            schema.path_check(path, h, cfg.store)
            if any(p.is_relative_to(prev) or prev.is_relative_to(p) for prev in roots):
                raise ValueError("原项目与受管根不能重叠")
            roots.append(p)
    if not access["sourceRoot"] and (access["trial"] or access["adopt"]):
        raise ValueError("请先明确授权原项目根目录")


def validate_spec(spec):
    monitor._path(spec["health"])
    if spec["version"]:
        monitor._path(spec["version"])
    if spec["release"] and not re.fullmatch(
        "[A-Za-z0-9][A-Za-z0-9.+_-]{0,127}", spec["release"]
    ):
        raise ValueError("业务版本格式无效")
    for k in ("unit", "managedUnit"):
        if spec[k]:
            schema.unit({"mode": "systemd", "unit": spec[k]})
            if spec[k].lower() in {
                "fastlog.service",
                "fastlogoss.service",
                "fastlog-oss.service",
            }:
                raise ValueError("不能接管 FastLog 自身")
    for name in [
        spec["entry"],
        *spec["files"],
        spec["managed_override"],
        spec["env_file"],
    ]:
        if name and (name.startswith("-") or relative(name) != name):
            raise ValueError("入口和项目文件须是规范相对路径")
    if spec["runner"] and not re.fullmatch(
        r"[a-zA-Z0-9][\w./:-]*(?:@sha256:[0-9a-f]{64})?", spec["runner"]
    ):
        raise ValueError("请输入无凭据的本机试验镜像")
    for k in ("project", "service", "repository", "platform", "release"):
        if spec[k] and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/+:~-]*", spec[k]):
            raise ValueError("请检查项目、服务或镜像名称")
    if any(not re.fullmatch(r"[\w][\w.-]*", name) for name in spec["profiles"]):
        raise ValueError("Compose profiles 名称不正确")


def scope(cfg, access, spec):
    h = host_for(cfg, spec)
    if (
        any(access[k] != spec[k] for k in ("host", "account"))
        or not access["sourceRoot"]
    ):
        raise ValueError("请先在接入权限中限定所选主机、账号和项目根目录")
    if not spec["directory"] and spec["unit"] and spec["kind"] in {"python", "auto"}:
        from .adopt_python import unit_directory

        spec["directory"] = unit_directory(spec, h)
    if not spec["directory"]:
        raise ValueError("请指定已有项目目录")
    if spec["kind"] == "compose":
        delivery.require_docker(cfg.doc, h)
    with Endpoint(spec, h) as fs:
        for key in ("directory", "scripts", "root", "managedScripts", "wheel_dir"):
            path = spec[key]
            if not path:
                continue
            root = access[
                "managedRoot" if key in ("root", "managedScripts") else "sourceRoot"
            ]
            p = fs.Path(path)
            if (
                not root
                or not p.is_relative_to(fs.Path(root))
                or ".." in p.parts
                or str(p) != path
            ):
                raise ValueError(key + " 超出对应的授权根目录")
            if key == "root" and not fs.info(p):
                fs.canonical(p.parent)
                continue
            attr = fs.canonical(p)
            if not attr or not stat.S_ISDIR(attr.st_mode):
                raise ValueError("目录不可用，请核对 " + key)
    return h


def blocked(message, evidence=None):
    return dict(
        identity="",
        fingerprint="",
        version="",
        canTrial=False,
        canAdopt=False,
        blockers=[message],
        evidence=evidence or [],
    )


def adapter(spec):
    if spec["kind"] == "python":
        from . import adopt_python

        return adopt_python
    if spec["kind"] == "compose":
        from . import adopt_compose

        return adopt_compose
    raise ValueError("请先选择实际运行方式")


class Location(Model):
    host: ID
    account: Name
    directory: str
    kind: Literal["auto", "python", "compose"] = "auto"


def _markers(spec, h):
    with Endpoint(spec, h) as fs:
        folder = fs.Path(spec["directory"])
        dockerfile = bool(fs.info(folder / "Dockerfile"))
        py = bool(
            spec["unit"]
            or spec["scripts"]
            or any(
                fs.info(folder / name)
                for name in (
                    "pyproject.toml",
                    "requirements.lock",
                    "server.py",
                    "app.py",
                    "main.py",
                )
            )
        )
        dc = bool(
            spec["project"]
            or spec["service"]
            or any(
                fs.info(folder / name)
                for name in (
                    "compose.yaml",
                    "compose.yml",
                    "docker-compose.yml",
                    "docker-compose.yaml",
                )
            )
        )
    return py, dc, dockerfile


def locate(cfg, access, value):
    # No record, runtime interpreter, application script or HTTP request at this stage.
    from . import adopt_compose, adopt_python

    location = parse(Location, value)
    s = parse(Spec, dict(id="lookup", name="lookup", entry="", **location))
    h = scope(cfg, access, s)
    py, dc, _ = _markers(s, h)
    if s["kind"] == "auto":
        if py == dc:
            return dict(kind="mixed" if py else "unknown")
        s["kind"] = "python" if py else "compose"
    if s["kind"] == "compose":
        delivery.require_docker(cfg.doc, h)
        return dict(
            kind="compose", services=adopt_compose.discover(s, h, list_services=True)
        )
    found = adopt_python.discover(s, h)
    entries = [
        row["value"]
        for row in found.get("_candidates", [])
        if row["name"] == "Python 入口"
    ]
    return dict(
        kind="python",
        entries=[found["entry"]] if found["entry"] else entries,
        fileVersion=found["release"],
    )


def scan(cfg, access, spec):
    h = scope(cfg, access, spec)
    dockerfile = False
    if spec["kind"] == "auto":
        py, dc, dockerfile = _markers(spec, h)
        if py == dc:
            return blocked(
                "发现两类部署痕迹，请根据端口归属明确选择 Python 或 Compose"
                if py
                else "未找到唯一运行方式，请指定服务类型和入口",
                [
                    {
                        "name": "Python",
                        "value": "存在" if py else "未确认",
                        "source": "来自目录",
                    },
                    {
                        "name": "Compose",
                        "value": "存在" if dc else "未确认",
                        "source": "来自目录",
                    },
                ],
            )
        spec["kind"] = "python" if py else "compose"
    module = adapter(spec)
    if spec["kind"] == "compose":
        delivery.require_docker(cfg.doc, h)
    if spec["kind"] in {"python", "compose"}:
        identified = module.discover(spec.copy(), h)
        candidates = identified.pop("_candidates", [])
        spec.update(parse(Spec, identified))
        if candidates:
            return blocked("请核对候选入口、运行服务或端口，再重新识别", candidates)
        validate_spec(spec)
        scope(cfg, access, spec)
    if spec["port"] and spec["version"] and not spec["release"]:
        spec["release"] = monitor.version(spec, h)
    report = module.inspect(spec, h)
    if dockerfile and spec["kind"] == "python":
        report["evidence"].append(
            dict(
                name="部署方式",
                value="发现 Dockerfile，未发现 Compose 文件。构建文件无法证明正在使用容器，按 Python 入口核实。",
                source="来自目录",
            )
        )
    if not spec["release"]:
        spec["release"] = report.get("version", "")
    if not spec["port"] or not spec["release"]:
        report["canAdopt"] = False
        report["blockers"].append("接管前需要确认在线业务版本与端口")
    if not spec["stateless"]:
        report["canAdopt"] = False
        report["blockers"].append("未确认无持久写入和迁移风险，仅可观察或隔离试跑")
    validate_spec(spec)
    return report
