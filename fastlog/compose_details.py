"""Read-only Compose project view. Never return the rendered model or inspect data."""

from __future__ import annotations

import re
from copy import copy, deepcopy

from fastapi import APIRouter, Depends, HTTPException, Query

from . import adopt_compose, adoption_schema, delivery
from . import compose as c
from .engine_io import Endpoint
from .hosts import SSH_ERRORS
from .releases import safe
from .schema import lookup

_ROLES = {
    "数据库": {
        "db",
        "database",
        "postgres",
        "postgresql",
        "mysql",
        "mariadb",
        "mongo",
        "mongodb",
        "cockroachdb",
        "cassandra",
        "clickhouse",
        "sqlite",
    },
    "缓存": {"cache", "redis", "memcached", "valkey", "keydb"},
    "消息队列": {"queue", "rabbitmq", "kafka", "nats", "activemq", "pulsar"},
}
_IMAGE = re.compile(
    c.REPOSITORY + r"(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127})?(?:@" + c.DIGEST + ")?"
)


def _role(name, image):
    repository = image.split("@")[0].split("/")[-1].split(":")[0]
    for role, terms in _ROLES.items():
        if repository in terms or name.lower() in terms:
            return role
    return "普通服务"


def _image(value):
    return value if value and len(value) <= 512 and _IMAGE.fullmatch(value) else ""


def _path(value):
    # Paths are shown for operators to identify business data, never opened.
    if not value or len(value) > 512 or not re.fullmatch(r"/[\w./ +@-]*", value):
        return ""
    return safe(value)


def _mount(item, live):
    kind = item.get("Type" if live else "type")
    if kind not in ("bind", "volume", "tmpfs"):
        kind = "other"
    source = item.get("Source" if live else "source") or ""
    if kind == "volume":
        # Docker's Source is the engine's private storage directory, not the volume name.
        if live:
            source = item.get("Name") or ""
        source = source if re.fullmatch(c.NAME, source) else ""
    else:
        source = _path(source) if kind == "bind" else ""
    return dict(
        type=kind,
        source=source,
        target=_path(item.get("Destination" if live else "target")),
        readOnly=item.get("RW") is False if live else item.get("read_only") is True,
        origin="实际" if live else "声明",
    )


def _members(p, services):
    """Check all three project identifiers before allowing even a sibling's logs."""
    ids = c._run(
        p.fs,
        [
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--format",
            "{{.ID}}",
            "--filter",
            "label=" + c.LABEL + "project=" + p.project,
            "--filter",
            "label=" + c.LABEL + "project.working_dir=" + str(p.root),
        ],
        "读取项目容器",
    ).splitlines()
    c._require(
        len(ids) <= 100
        and len(set(ids)) == len(ids)
        and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids),
        "项目容器数量超过 100 个或无法确认容器身份",
    )
    grouped = {name: [] for name in services}
    if not ids:
        return grouped
    items = c._json(c._run(p.fs, ["container", "inspect", *ids], "核对运行容器"))
    c._require(sorted(i["Id"] for i in items) == sorted(ids), "容器已变化，请刷新")
    # After adopting a service, its untouched peers may still use the original chain.
    files = ",".join(str(f) for f in p.files)
    chains = {files}
    if p.override:
        chains.add(files + "," + str(p.override))
    for item in items:
        labels = item["Config"]["Labels"]
        name = labels.get(c.LABEL + "service")
        c._require(
            labels.get(c.LABEL + "project") == p.project
            and labels.get(c.LABEL + "project.working_dir") == str(p.root)
            and labels.get(c.LABEL + "project.config_files") in chains,
            "发现目录或配置文件不同的同名项目，请先核对项目归属",
        )
        if name in grouped and labels.get(c.LABEL + "oneoff", "").lower() == "false":
            grouped[name].append(item)
    return grouped


def _container(item):
    image_id = item.get("Image") or ""
    return dict(
        id=item["Id"][:12],
        state=c._state(item),
        image=_image(item["Config"].get("Image")),
        imageId=image_id if re.fullmatch(c.DIGEST, image_id) else "",
    )


def _service(name, spec, members):
    containers = sorted((_container(i) for i in members), key=lambda i: i["id"])
    states = {i["state"] for i in containers}
    images = {i["image"] for i in containers}
    image_ids = {i["imageId"] for i in containers}
    image = next(iter(images)) if len(images) == 1 else ""
    declared = _image(spec.get("image"))
    declared_mounts = [_mount(m, False) for m in spec.get("volumes", [])]
    mounts = {}
    for item in members:
        for raw in item.get("Mounts") or []:
            mount = _mount(raw, True)
            mounts[tuple(mount.values())] = mount

    # A named volume can be project-prefixed by Compose. Compare literal
    # sources only for bind mounts, and always compare access mode.
    def signature(m):
        return (m["type"], m["readOnly"], m["source"] if m["type"] == "bind" else "")

    live_paths = {}
    for m in mounts.values():
        live_paths.setdefault(m["target"], set()).add(signature(m))
    warnings = []
    mismatch = False
    for m in declared_mounts:
        actual = live_paths.get(m["target"])
        if actual != {signature(m)}:
            mounts[tuple(m.values())] = m
            mismatch |= bool(actual)
    if mismatch:
        warnings.append("同一位置的实际挂载与项目文件不同，请核对来源和读写权限。")
    kind = _role(name, image or declared)
    if kind != "普通服务":
        warnings.append(f"按名称或镜像推测为{kind}，请核对数据存放位置和备份。")
    if mounts:
        warnings.append(
            "有可写挂载，回退镜像不会恢复数据。"
            if any(not m["readOnly"] for m in mounts.values())
            else "有只读挂载，需另行确认文件来源。"
        )
    if len(members) > 1:
        warnings.append("有多个容器，可以分别查看日志，不能直接发布。")
    if len(images) > 1 or image and declared and image != declared:
        warnings.append("实际镜像不一致或与项目文件不同，请先核对。")
    return dict(
        name=name,
        kind=kind,
        replicas=len(members),
        state=next(iter(states))
        if len(states) == 1
        else ("unknown" if states else "missing"),
        image=image,
        declared=declared,
        imageId=next(iter(image_ids)) if len(image_ids) == 1 else "",
        containers=containers,
        dependsOn=sorted(spec.get("depends_on") or {}),
        usedBy=[],
        mounts=list(mounts.values()),
        warnings=warnings,
        logs=len(members) == 1,
    )


def _summary(p, model, members):
    services = model["services"]
    by_name = {k: _service(k, s, members[k]) for k, s in services.items()}
    for name, item in by_name.items():
        for dep in item["dependsOn"]:
            if dep in by_name:
                by_name[dep]["usedBy"].append(name)
    target = by_name[p.service]
    warnings = [
        "正式切换只重建所选服务，可能短暂中断。回退镜像不会恢复数据库和文件。",
        "这里只核对当前项目。发布前还会检查旧镜像、新镜像和运行配置。",
    ]
    if target["usedBy"]:
        warnings.append("依赖此服务的程序暂时可能无法访问它，请安排好切换时间。")
    blockers = []
    if target["replicas"] != 1 or target["state"] != "running":
        blockers.append("请选择一个已经正常运行的单容器服务。")
    if p.a.get("publish") and not p.override:
        blockers.append("未找到登记的镜像版本文件，无法核对回退版本。")
    if target["replicas"] == 1 and (
        not target["image"]
        or not target["declared"]
        or target["image"] != target["declared"]
    ):
        blockers.append("当前容器与项目文件中的镜像无法核对，请先确认运行版本。")
    if target["kind"] != "普通服务":
        warnings.append(
            "所选服务可能保存业务数据，请勿将数据库、缓存或消息队列当作普通接口发布。"
        )
    try:
        c._scope(model, p.service, p.platform)
        for item in members[p.service]:
            c._check_resources(services[p.service], item)
    except ValueError as exc:
        blockers.append(str(exc))
    for dep, opts in (services[p.service].get("depends_on") or {}).items():
        if (
            opts.get("required", True)
            and by_name.get(dep, {}).get("state") != "running"
        ):
            blockers.append(f"依赖服务 {dep} 尚未就绪。")
    other = sorted(set(services) - {p.service})
    return dict(
        project=p.project,
        target=p.service,
        services=[target, *(by_name[k] for k in other)],
        impact=dict(
            target=p.service, unchanged=other, warnings=warnings, blockers=blockers
        ),
    )


def _logs(p, members, service, container, tail, since):
    matches = members.get(service, [])
    if container is not None:
        matches = [item for item in matches if item["Id"][:12] == container]
    c._require(
        len(matches) == 1, "请选择该服务的一个容器。如果容器已替换，请刷新后重试"
    )
    text = c._read_logs(p.fs, matches[0]["Id"], tail, since)
    return {"text": "\n".join(safe(line) for line in text.splitlines())}


def _inspect(app, host, log_request):
    with Endpoint(app, host) as fs:
        p = c.Project(app, fs)
        if p.override and not fs.info(p.override):
            p.override = None
        # Reject indirect inputs outside the approved file chain before rendering.
        adopt_compose._inputs(p)
        if p.override:
            c._override(p.body(), p.service)
        model = p.model()
        services = model["services"]
        c._require(
            len(services) <= 100
            and all(
                re.fullmatch(c.NAME, k)
                and all(
                    re.fullmatch(c.NAME, dep) for dep in (s.get("depends_on") or {})
                )
                for k, s in services.items()
            ),
            "服务名或依赖信息无效，最多支持 100 个服务",
        )
        members = _members(p, services)
        if log_request:
            return _logs(p, members, *log_request)
        return _summary(p, model, members)


def router(cfg, admin_only, adoption):
    routes = APIRouter(prefix="/api/compose", dependencies=[Depends(admin_only)])

    def read(app, record, log_request=None):
        c._require((app is None) != (record is None), "请选择一个已登记应用或接入记录")
        with cfg.lock:
            rev = cfg.rev()
            if cfg.pending():
                raise HTTPException(409, "请先核对外部配置变更")
            if app is not None:
                application = lookup(cfg.current()["apps"], app)
                c._require(application["mode"] == "compose", "请选择 Compose 应用")
                host = lookup(cfg.current()["hosts"], application["host"])
                delivery.require_docker(cfg.doc, host)
            else:
                rec = adoption.records.get(record)
                c._require(
                    rec
                    and rec["report"]
                    and rec["spec"]["kind"] == "compose"
                    and rec["spec"]["files"]
                    and rec["spec"]["service"],
                    "请先识别 Compose 项目并确认目标服务",
                )
                snap = copy(cfg)
                snap.doc = deepcopy(cfg.doc)
                snap.runtime = deepcopy(cfg.current())
                access = adoption.access.copy()
                spec = deepcopy(rec["spec"])
                fingerprint = rec["hostFingerprint"]
        try:
            if record is not None:
                host = adoption_schema.scope(snap, access, spec)
                c._require(
                    adoption_schema.signature(host) == fingerprint,
                    "服务器已变化，请重新识别",
                )
                application = adopt_compose._app(spec)
            result = _inspect(application, host, log_request)
        except (
            *SSH_ERRORS,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            RuntimeError,
        ):
            raise ValueError(
                "无法核实项目成员，请检查目录、主机连接和 Docker 状态"
            ) from None
        with cfg.lock:
            if cfg.rev() != rev:
                raise HTTPException(409, "配置或授权已变化，请刷新后重新检查")
        return result

    @routes.get("/details")
    def details(app: str | None = None, record: str | None = None):
        return read(app, record)

    @routes.get("/logs")
    def logs(
        service: str,
        container: str | None = None,
        app: str | None = None,
        record: str | None = None,
        tail: int = Query(200, ge=1, le=2000),
        since: int = Query(3600, ge=0, le=604800),
    ):
        c._require(re.fullmatch(c.NAME, service), "请使用有效的服务名")
        c._require(
            container is None or re.fullmatch("[a-f0-9]{12}", container),
            "请选择列表中的容器",
        )
        return read(app, record, (service, container, tail, since))

    return routes
