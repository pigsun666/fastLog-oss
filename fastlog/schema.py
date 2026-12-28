"""Versioned on-disk schema and cross-resource validation."""

import ipaddress
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
)

from . import engine, logs, monitor
from .engine_archive import keep_rules, relative
from .engine_services import unit
from .storage import ROOT, platform

ID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,48}$")]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=96)
]
Port = Annotated[int, Field(ge=1, le=65535)]
Days = Annotated[int, Field(ge=1, le=3650)]
LOCAL = "本机运行账户"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=2048)


class Settings(Model):
    listen: str = "127.0.0.1"
    port: Port = 18088
    session_minutes: int = Field(default=480, ge=5, le=43200)
    max_mb: int = Field(default=256, ge=1, le=2048)
    staged_days: Days = 3
    published_days: Days = 2
    keep: int = Field(default=2, ge=1, le=500)
    backup_days: Days = 7
    work_hours: int = Field(default=24, ge=1, le=8760)
    output_days: Days = 90
    disks: list[str] = []


class Credential(Model):
    username: Name
    key_file: str = ""
    password_env: str = ""


class Host(Model):
    id: ID
    name: Name
    os: Literal["Linux"] = "Linux"
    transport: Literal["ssh"] = "ssh"
    ip: Name
    port: Port = 22
    accounts: list[ID]
    known_hosts: str
    credentials: dict[ID, Credential]


class Source(Model):
    id: ID
    name: Name
    host: ID
    account: Name = LOCAL
    path: str
    pattern: str = "*.log"
    encoding: str = "UTF-8"


class Keep(Model):
    path: str
    kind: Literal["目录", "文件"] = "文件"
    must: StrictBool = False


class Application(Model):
    id: ID
    name: Name
    host: ID
    account: Name = LOCAL
    env: Literal["测试", "预发", "生产"] = "测试"
    mode: Literal["none", "site", "shell", "win", "systemd"] = "none"
    publish: StrictBool = False
    control: StrictBool = False
    monitor: StrictBool = False
    sudo: StrictBool = False
    scripts: StrictBool = False
    path: str = ""
    unit: str = ""
    handoff: str = ""
    script: str = ""
    startScript: str = ""
    stopScript: str = ""
    restartScript: str = ""
    statusScript: str = ""
    matched: Literal["wild", "exact"] = "wild"
    ext: Literal["zip", "tar.gz"] = "zip"
    filename: str = ""
    pattern: str = ""
    rootMode: Literal["auto", "fixed"] = "auto"
    entry: str = "."
    first: StrictBool = False
    parent: str = ""
    leaf: str = ""
    keep: list[Keep] = []
    logs: list[ID] = []
    defaultSource: str = ""
    probe: Literal["http", "tcp", "none"] = "none"
    port: Port = 8080
    health: str = "/health"
    timeout: int = Field(default=60, ge=1, le=600)
    version: str = ""


class Document(Model):
    schema_version: Literal[1] = 1
    feature: StrictBool = False
    manual: StrictBool = False
    monitor: StrictBool = True
    viewer_download: StrictBool = False
    settings: Settings = Settings()
    hosts: list[Host] = []
    sources: list[Source] = []
    apps: list[Application] = []


def local():
    rt = platform()
    label = {"mac": "macOS", "win": "Windows", "docker": "Docker", "linux": "Linux"}[rt]
    return dict(
        id="win" if rt == "win" else "local",
        name="本机 · " + label,
        os=label,
        transport="local",
        ip="127.0.0.1",
        port=0,
        accounts=[LOCAL],
        known_hosts="",
        credentials={},
    )


def systemd():
    return (
        platform() == "linux"
        and bool(shutil.which("systemctl"))
        and Path("/run/systemd/system").is_dir()
    )


def lookup(items, key):
    for item in items:
        if item["id"] == key:
            return item
    raise ValueError("未找到引用的资源，请检查关联或刷新配置")


def path_check(value, h, store, source=False):
    remote = h["transport"] == "ssh"
    path = (PurePosixPath if remote else Path)(value)
    if (
        not path.is_absolute()
        or ".." in path.parts
        or len(path.parts) < 2
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("请指定独立的绝对路径，不能使用根目录或上级跳转")
    if not remote:
        path = path.resolve()
        if source and path == store.home / "sample-logs":
            return path
        if any(
            path.is_relative_to(base) or base.is_relative_to(path)
            for base in (store.home, ROOT)
        ):
            raise ValueError("路径不能与 FastLog 程序或实例目录重叠")
    return path


def filename(name, ext, pattern=False):
    if (
        not name
        or len(name) > 180
        or any(c in '/\\:<>|"[]' or ord(c) < 32 for c in name)
    ):
        raise ValueError("制品名只能是单个文件名")
    if not pattern and ("*" in name or "?" in name or relative(name) != name):
        raise ValueError("请填写固定保存名")
    if not name.lower().endswith("." + ext):
        raise ValueError("制品后缀必须为 ." + ext)


def validate_app(a, h, store):
    m = a["mode"]
    allowed = {
        "Linux": {"site", "shell", "systemd"},
        "macOS": {"site", "shell"},
        "Windows": {"site", "win"},
        "Docker": set(),
    }
    if m != "none" and m not in allowed[h["os"]]:
        raise ValueError("当前平台不支持此发布方式")
    if m == "systemd" and h["transport"] == "local" and not systemd():
        raise ValueError("本机没有运行 systemd")
    if m == "none" and (a["publish"] or a["control"]):
        raise ValueError("仅日志应用不能发布或启停")
    if m == "site" and a["control"]:
        raise ValueError("站点没有独立启停操作")
    if m in ("systemd", "win"):
        if unit(a).casefold() in (
            "fastlogoss",
            "fastlog",
            "fastlog.service",
            "fastlog-oss.service",
            "fastlogoss.service",
        ):
            raise ValueError("不能将管理服务本身作为业务目标")
    if m == "shell":
        for key in (
            "script",
            "handoff",
            "startScript",
            "stopScript",
            "restartScript",
            "statusScript",
        ):
            if key in ("script", "handoff") or a[key]:
                path_check(a[key], h, store)
        if a["control"] and not (
            a["scripts"] and any(a[k + "Script"] for k in ("start", "stop", "restart"))
        ):
            raise ValueError("请先配置可用的启停脚本")
    if m == "site":
        keep_rules(a)
        if a["rootMode"] == "fixed":
            relative(a["entry"], root=True)
    if a["publish"]:
        ext = a["ext"] if m == "site" else "jar"
        filename(a["filename"], ext)
        if a["matched"] == "wild":
            filename(a["pattern"], ext, True)
    if a["probe"] == "http":
        monitor._path(a["health"])
    if a["version"]:
        monitor._path(a["version"])
    if h["os"] == "Docker" and (a["monitor"] or a["version"] or a["probe"] != "none"):
        raise ValueError("容器本机只支持读取挂载日志")
    if m != "none":
        return path_check(engine.target(a), h, store)


def normalize(document, store):
    try:
        d = Document.model_validate(document).model_dump()
    except ValidationError as exc:
        err = exc.errors(include_input=False)[0]
        raise ValueError(
            "请检查配置字段 "
            + ".".join(map(str, err["loc"]))
            + " · "
            + err["msg"][:140]
        ) from None
    try:
        ipaddress.ip_address(d["settings"]["listen"])
    except ValueError:
        raise ValueError("监听地址须为有效 IP") from None
    if any(not Path(p).is_absolute() for p in d["settings"]["disks"]):
        raise ValueError("磁盘挂载点须为本机绝对路径")
    for k in ("hosts", "apps", "sources"):
        if len({x["id"].lower() for x in d[k]}) != len(d[k]):
            raise ValueError("资源 ID 不能重复")
    for h in d["hosts"]:
        if h["id"].lower() in ("local", "win") or not re.fullmatch(
            r"[A-Za-z0-9_.:-]+", h["ip"]
        ):
            raise ValueError("主机 ID 保留或地址无效")
        if not h["accounts"] or sorted(h["accounts"]) != sorted(h["credentials"]):
            raise ValueError("请核对账号 ID 与认证方式")
        if not Path(h["known_hosts"]).is_absolute():
            raise ValueError("请指定主机指纹文件绝对路径")
        for c in h["credentials"].values():
            key, env = c["key_file"], c["password_env"]
            if (
                bool(key) == bool(env)
                or key
                and not Path(key).is_absolute()
                or env
                and not re.fullmatch(r"FASTLOG_OSS_SSH_[A-Z0-9_]+", env)
            ):
                raise ValueError(
                    "请填写私钥文件绝对路径或 FASTLOG_OSS_SSH_ 开头的密码引用"
                )
            if key:
                del c["password_env"]
            else:
                del c["key_file"]
    all_hosts = {h["id"]: h for h in [local(), *d["hosts"]]}
    sources = {x["id"] for x in d["sources"]}
    targets = []
    for item in d["sources"] + d["apps"]:
        h = all_hosts.get(item["host"])
        if not h or item["account"] not in h["accounts"]:
            raise ValueError(item["name"] + " 仍引用该主机或账号，请先改绑")
        if "logs" not in item:
            logs._codec(item)
            logs._patterns(item)
            path_check(item["path"], h, store, True)
            continue
        if (
            set(item["logs"]) - sources
            or item["defaultSource"]
            and item["defaultSource"] not in item["logs"]
        ):
            raise ValueError(item["name"] + " 仍引用无效日志来源，请先改绑")
        if item["logs"] and not item["defaultSource"]:
            item["defaultSource"] = item["logs"][0]
        path = validate_app(item, h, store)
        if path:
            key = (h["ip"].lower(), h["port"])
            for prev, addr, name in targets:
                if key == addr and (
                    path.is_relative_to(prev) or prev.is_relative_to(path)
                ):
                    raise ValueError("部署目标与已有应用重叠 · " + name)
            targets.append((path, key, item["name"]))
    return d
