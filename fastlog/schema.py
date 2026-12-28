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

from . import engine, logs, monitor, public_url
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
    python_index: str = ""
    docker: StrictBool = False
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
    docker: StrictBool = False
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


class Dependencies(Model):
    strategy: Literal["pip_locked", "uv_export", "stdlib"] = "pip_locked"
    lock: str = "requirements.lock"
    source: Literal["pypi", "offline", "wheelhouse"] = "offline"
    wheel_dir: str = ""


class PythonSource(Model):
    kind: Literal["python_source"]
    root: str
    project_dir: str = "."
    python: str
    keep: int = Field(default=2, ge=2, le=100)
    dependencies: Dependencies = Dependencies()


class Image(Model):
    kind: Literal["image"]
    repository: str = ""
    platform: str = "linux/amd64"


class PythonRuntime(Model):
    scope: Literal["user", "system"] | None = None
    uid: int | None = Field(default=None, ge=1, strict=True)
    kind: Literal["systemd", "shell"]
    unit: str = ""
    scripts: str = ""


class ComposeRuntime(Model):
    kind: Literal["compose"]
    project: str
    directory: str
    files: list[str] = Field(default=["compose.yaml"], min_length=1, max_length=12)
    managed_override: str = "compose.fastlog.yaml"
    env_file: str = ""
    profiles: list[str] = Field(default=[], max_length=24)
    service: str


class DockerRuntime(Model):
    kind: Literal["docker"]
    container: str


class Application(Model):
    adoption: ID | None = None
    delivery: PythonSource | Image | None = Field(default=None, discriminator="kind")
    runtime: PythonRuntime | ComposeRuntime | DockerRuntime | None = Field(
        default=None, discriminator="kind"
    )

    id: ID
    name: Name
    host: ID
    account: Name = LOCAL
    env: Literal["测试", "预发", "生产"] = "测试"
    mode: Literal[
        "none", "site", "shell", "win", "systemd", "python", "compose", "docker"
    ] = "none"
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
    probe: Literal["http", "tcp", "none", "url"] = "none"
    url: str | None = None
    port: Port = 8080
    health: str = "/health"
    timeout: int = Field(default=60, ge=1, le=600)
    version: str = ""


class MonitorTarget(Model):
    id: ID
    name: Name
    appId: ID | Literal[""] = ""
    enabled: StrictBool = True


class WebsiteMonitor(MonitorTarget):
    probe: Literal["url"]
    url: str


class PortMonitor(MonitorTarget):
    probe: Literal["tcp"]
    host: ID
    port: Port


class HttpMonitor(PortMonitor):
    probe: Literal["http"]
    health: str = "/"
    version: str = ""


class Document(Model):
    schema_version: Literal[1, 2, 3] = 1
    feature: StrictBool = False
    manual: StrictBool = False
    monitor: StrictBool = True
    viewer_download: StrictBool = False
    settings: Settings = Settings()
    hosts: list[Host] = []
    sources: list[Source] = []
    apps: list[Application] = []
    monitors: list[
        Annotated[
            WebsiteMonitor | PortMonitor | HttpMonitor, Field(discriminator="probe")
        ]
    ] = []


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


V2 = {"python", "compose", "docker"}


def requires_v2(doc):
    return (
        doc.get("settings", {}).get("docker")
        or doc.get("settings", {}).get("python_index")
        or any(h.get("docker") for h in doc.get("hosts", []))
        or any(a.get("mode") in V2 for a in doc.get("apps", []))
    )


def modern(a, h, store):
    m = a["mode"]
    if h["os"] not in ("Linux", "macOS"):
        raise ValueError("请选择 Linux 目标，或使用 macOS 本机脚本与 Docker Desktop")
    d = a.get("delivery") or {}
    r = a.get("runtime") or {}
    if a["publish"] and (a["probe"] != "http" or a["timeout"] < 5):
        raise ValueError("请设置 HTTP 就绪检查及至少 5 秒的超时")
    if a["probe"] == "http":
        monitor._path(a["health"])
    if a["version"]:
        monitor._path(a["version"])
    a["unit"] = ""
    if m == "python":
        if d.get("kind") != "python_source" or r.get("kind") not in {
            "systemd",
            "shell",
        }:
            raise ValueError("请指定 Python 源码包和服务管理方式")
        a["path"] = d["root"]
        path_check(d["python"], h, store)
        relative(d["project_dir"], root=True)
        dep = d["dependencies"]
        if relative(dep["lock"]) != dep["lock"]:
            raise ValueError("请输入规范的依赖清单相对路径")
        if dep["source"] == "wheelhouse":
            path_check(dep["wheel_dir"], h, store)
        else:
            dep["wheel_dir"] = ""
        if r["kind"] == "systemd":
            if h["transport"] == "local" and not systemd():
                raise ValueError("本机没有运行 systemd，请选择已有脚本")
            a["unit"] = r["unit"]
            if unit(a).casefold() in {
                "fastlog.service",
                "fastlogoss.service",
                "fastlog-oss.service",
            }:
                raise ValueError("不能更新 FastLog 自身")
            r["scripts"] = ""
        else:
            path_check(r["scripts"], h, store)
            r["unit"] = ""
            a["sudo"] = False
    elif m == "compose":
        if r.get("kind") != "compose" or d.get("kind") != "image":
            raise ValueError("请指定 Compose 项目和镜像仓库")
        a["path"] = r["directory"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", r["project"]) or any(
            not re.fullmatch(r"[A-Za-z0-9_][a-zA-Z0-9_.-]*", s)
            for s in [r["service"], *r["profiles"]]
        ):
            raise ValueError("请核对项目、服务名称与 profiles")
        files = [*r["files"], r["managed_override"]]
        if r["env_file"]:
            files.append(r["env_file"])
        if len({relative(f) for f in files}) != len(files) or any(
            relative(f) != f or f.startswith("-") for f in files
        ):
            raise ValueError("配置文件、环境文件和覆盖文件需为不同的项目内相对路径")
        if (
            (a["publish"] or d["repository"])
            and not re.fullmatch(
                r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)*",
                d["repository"],
            )
            or not re.fullmatch(r"linux/[a-z0-9_]+(?:/v[0-9]+)?", d["platform"])
        ):
            raise ValueError("请填写固定仓库和 Linux 镜像平台，不含标签或凭据")
    else:
        if (
            r.get("kind") != "docker"
            or d
            or a["publish"]
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", r["container"])
        ):
            raise ValueError("独立容器仅支持日志与启停，请指定完整容器名并关闭发布")
        a["path"] = ""
        return None
    return path_check(a["path"], h, store)


def validate_app(a, h, store):
    m = a["mode"]
    if a["probe"] == "url":
        if (
            m != "none"
            or h["transport"] != "local"
            or a["version"]
            or a["publish"]
            or a["control"]
            or a.get("delivery")
            or a.get("runtime")
        ):
            raise ValueError(
                "公开网址只能查看访问状态，不能绑定服务器、版本检查或发布管理"
            )
        public_url.parse(a.get("url", ""))
        return
    if "url" in a:
        raise ValueError("只有公开网址检查可以填写网址")
    if m in V2:
        return modern(a, h, store)
    if a.get("delivery") or a.get("runtime"):
        raise ValueError("当前应用类型不允许新的交付或运行设置")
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
        d = Document.model_validate(document).model_dump(exclude_none=True)
    except ValidationError as exc:
        err = exc.errors(include_input=False)[0]
        raise ValueError(
            "请检查配置字段 "
            + ".".join(map(str, err["loc"]))
            + " · "
            + err["msg"][:140]
        ) from None
    if d["schema_version"] == 1:
        if requires_v2(d):
            raise ValueError("新交付方式需要 schema_version: 2")
        d["settings"].pop("docker")
        d["settings"].pop("python_index")
        for h in d["hosts"]:
            h.pop("docker")
    index = d["settings"].get("python_index")
    if index and not re.fullmatch(
        r"https://[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*/?",
        index,
    ):
        raise ValueError("包源需为 HTTPS 地址，不含账号、口令、查询参数或片段")
    try:
        ipaddress.ip_address(d["settings"]["listen"])
    except ValueError:
        raise ValueError("监听地址须为有效 IP") from None
    if any(not Path(p).is_absolute() for p in d["settings"]["disks"]):
        raise ValueError("磁盘挂载点须为本机绝对路径")
    for k in ("hosts", "apps", "sources", "monitors"):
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
    apps = {a["id"] for a in d["apps"]}
    for target in d["monitors"]:
        if target["appId"] and target["appId"] not in apps:
            raise ValueError(f"监控「{target['name']}」仍关联此应用，请先解除关联")
        if target["probe"] == "url":
            public_url.parse(target["url"])
            continue
        h = all_hosts.get(target["host"])
        if not h:
            raise ValueError(
                f"监控「{target['name']}」仍使用此主机，请先更换主机或删除监控"
            )
        if h["os"] == "Docker":
            raise ValueError("容器内无法直接检查宿主机端口，请选择已添加的远程主机")
        if target["probe"] == "http":
            monitor._path(target["health"])
            if target["version"]:
                monitor._path(target["version"])
    sources = {x["id"] for x in d["sources"]}
    targets = []
    units = set()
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
        r = item.get("runtime") or {}
        if not item.get("adoption"):
            item.pop("adoption", None)
        elif d["schema_version"] < 3 or item["mode"] not in {"python", "compose"}:
            raise ValueError("受管接入关系必须与 v3 应用匹配")
        if item["mode"] == "python":
            if r.get("scope") == "user":
                if (
                    not item.get("adoption")
                    or r.get("kind") != "systemd"
                    or not r.get("uid")
                    or item.get("sudo")
                ):
                    raise ValueError("用户服务仅支持已核实 UID 的接入，不允许 sudo")
            else:
                if r.get("uid") is not None or (
                    r.get("scope") and d["schema_version"] < 3
                ):
                    raise ValueError("运行作用域与用户 UID 不匹配")
                r.pop("uid", None)
                r.pop("scope", None)
        path = validate_app(item, h, store)
        key = (h["ip"].lower(), h["port"])
        mode = item["mode"]
        identity = ""
        if mode == "docker":
            identity = "docker/" + item["runtime"]["container"]
        elif mode == "compose":
            identity = (
                "compose/"
                + item["runtime"]["project"]
                + "/"
                + item["runtime"]["service"]
            )
        elif mode in {"systemd", "python"}:
            identity = (
                "unit/" + item["unit"]
                if item["unit"]
                else "shell/" + item["runtime"]["scripts"]
            )
        if identity:
            if r.get("scope") == "user":
                identity = f"user/{r['uid']}/{identity}"
            if (key, identity) in units:
                raise ValueError("同一主机的运行目标不能重复登记")
            units.add((key, identity))
        if path:
            for prev, addr, other in targets:
                if mode == "compose" and other["mode"] == "compose" and key == addr:
                    r, old = item["runtime"], other["runtime"]
                    if r["project"] == old["project"] or path == prev:
                        if (
                            d["schema_version"] >= 2
                            and item["account"] == other["account"]
                            and all(r[k] == old[k] for k in r if k != "service")
                        ):
                            continue
                        raise ValueError(
                            "同一 Compose 项目必须使用相同的账号和配置文件"
                        )

                if key == addr and (
                    path.is_relative_to(prev) or prev.is_relative_to(path)
                ):
                    raise ValueError("部署目标与已有应用重叠 · " + other["name"])
            targets.append((path, key, item))
    return d
