"""Adopt exactly one live Compose service without changing its image identity.

All Docker responses, environment values and rendered models stay in memory.
Only the projected, non-sensitive evidence below is returned for persistence.
"""

import hashlib
import os
import re
import secrets
import stat
import time
from copy import deepcopy

import yaml

from . import compose as c
from .engine import DeployError
from .engine_io import Endpoint
from .hosts import SSH_ERRORS

_require = c._require
# The sole non-default command template approved for this release. It is the
# literal API in tests/compose_smoke.py, not a user-supplied script or pattern.
_DEMO_API = "966a31675c50d3144fc9153fbd6aa85e41735f150043278f16c70f13fdc0989f"
_DEFAULT_FILE = "compose.fastlog.yaml"
_ERRORS = (
    *SSH_ERRORS,
    RuntimeError,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
)


def _evidence(name, value, source):
    return dict(name=name, value=str(value), source=source)


def _image(fs, ref):
    rows = c._json(c._run(fs, ["image", "inspect", ref], "核对本地镜像"))
    _require(
        isinstance(rows, list)
        and len(rows) == 1
        and re.fullmatch(c.DIGEST, rows[0]["Id"]),
        "本地镜像不唯一或无法确认",
    )
    return rows[0]


def _repository(name):
    base = name.split("@", 1)[0]
    if ":" in base.rsplit("/", 1)[-1]:
        base = base.rsplit(":", 1)[0]
    _require(re.fullmatch(c.REPOSITORY, base), "镜像仓库不明确，请指定受信仓库")
    return base


def _ports(container):
    pairs = set()
    for k, entries in (container["NetworkSettings"].get("Ports") or {}).items():
        if re.fullmatch(r"[1-9]\d{0,4}/tcp", k):
            for b in entries or []:
                if re.fullmatch(r"[1-9]\d{0,4}", b["HostPort"]):
                    pairs.add((int(b["HostPort"]), int(k[:-4])))
    return sorted(pairs)


def _root(spec, fs):
    root = fs.Path(spec["directory"])
    _require(
        root.is_absolute()
        and len(root.parts) > 2
        and ".." not in root.parts
        and "," not in str(root),
        "请确认独立的 Compose 项目绝对目录",
    )
    info = fs.canonical(root)
    _require(info and stat.S_ISDIR(info.st_mode), "项目目录不可用")
    return root


def discover(spec, h, *, list_services=False):
    """Constrain discovery to running containers labelled with this exact root."""
    result = deepcopy(spec)
    with Endpoint(spec, h) as fs:
        root = _root(spec, fs)
        ids = c._run(
            fs,
            [
                "container",
                "ls",
                "--no-trunc",
                "--format",
                "{{.ID}}",
                "--filter",
                "label=" + c.LABEL + "project.working_dir=" + str(root),
            ],
            "读取已选目录的 Compose 标签",
        ).splitlines()
        _require(
            0 < len(ids) <= 100 and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids),
            "该目录没有可确认的 Compose 成员，或成员超过 100 个",
        )
        items = c._json(c._run(fs, ["container", "inspect", *ids], "核对项目成员"))
        _require(
            sorted(ids) == sorted(item["Id"] for item in items),
            "项目成员已变化，请复检",
        )
        matches = []
        candidates = []
        services = []
        for item in items:
            labels = item["Config"]["Labels"]
            project = labels.get(c.LABEL + "project", "")
            service = labels.get(c.LABEL + "service", "")
            if (
                labels.get(c.LABEL + "project.working_dir") != str(root)
                or labels.get(c.LABEL + "oneoff", "").lower() != "false"
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project)
                or not re.fullmatch(c.NAME, service)
                or (spec.get("project") and spec["project"] != project)
                or (spec.get("service") and spec["service"] != service)
            ):
                continue
            ports = _ports(item)
            if list_services:
                services.append(dict(project=project, service=service, ports=ports))
                continue
            title = project + " / " + service
            candidates.append(
                _evidence(
                    title,
                    ", ".join(f"{p} → {q}/tcp" for p, q in ports)
                    or "没有对外 HTTP 端口",
                    "运行容器",
                )
            )
            for outer, inner in ports:
                if (
                    spec.get("port")
                    and spec["port"] != outer
                    or spec.get("internalPort")
                    and spec["internalPort"] != inner
                ):
                    continue
                matches.append((item, project, service, outer, inner))
        if list_services:
            return sorted(services, key=lambda row: (row["project"], row["service"]))
        if len(matches) != 1:
            result["_candidates"] = candidates or [
                _evidence("指定项目", "没有匹配的运行服务", "容器标签")
            ]
            return result
        item, project, service, outer, inner = matches[0]
        labels = item["Config"]["Labels"]
        result.update(project=project, service=service, port=outer, internalPort=inner)
        if not result.get("repository"):
            result["repository"] = _repository(item["Config"]["Image"])
        if not result.get("platform"):
            _require(re.fullmatch(c.DIGEST, item["Image"]), "无法确认容器镜像 ID")
            meta = _image(fs, item["Image"])
            platform = meta["Os"] + "/" + meta["Architecture"]
            _require(re.fullmatch(r"linux/[a-z0-9_]+", platform), "无法确认运行平台")
            result["platform"] = platform
        if not result.get("files"):
            files = []
            for path in labels.get(c.LABEL + "project.config_files", "").split(","):
                item_path = fs.Path(path)
                _require(
                    item_path.is_relative_to(root) and ".." not in item_path.parts,
                    "配置文件不在已确认目录内",
                )
                files.append(str(item_path.relative_to(root)))
            if files and files[-1] == (spec.get("managed_override") or _DEFAULT_FILE):
                files.pop()
            _require(0 < len(files) <= 12, "请确认项目文件链")
            result["files"] = files
        return result


def _app(s):
    return dict(
        id=s["id"],
        name=s["name"],
        host=s["host"],
        account=s["account"],
        env=s["env"],
        logs=s.get("logs", []),
        mode="compose",
        publish=False,
        control=False,
        probe="http",
        port=s["port"],
        health=s["health"],
        version=s.get("version", ""),
        timeout=s.get("timeout", 60),
        delivery=dict(kind="image", repository=s["repository"], platform=s["platform"]),
        runtime=dict(
            kind="compose",
            directory=s["directory"],
            project=s["project"],
            service=s["service"],
            files=s["files"],
            profiles=s.get("profiles", []),
            env_file=s.get("env_file", ""),
            managed_override=s.get("managed_override") or _DEFAULT_FILE,
        ),
    )


def _projects(a, fs):
    managed = c.Project(a, fs, release=True)
    base = deepcopy(a)
    base["runtime"]["managed_override"] = ""
    return c.Project(base, fs), managed


def _inputs(p):
    """Refuse unreviewed file expansion before asking Compose to interpolate."""
    digest = p.input_digest()
    for path in p.files:
        with p.fs.read(path) as f:
            raw = f.read(c.MAX_JSON + 1)
        try:
            _require(len(raw) <= c.MAX_JSON, "项目输入过大")
            doc = yaml.safe_load(raw)
        except (yaml.YAMLError, UnicodeError, RecursionError):
            raise ValueError("配置文件无法安全解析，请检查 YAML") from None
        _require(
            isinstance(doc, dict) and not doc.get("include"), "不支持额外 include 文件"
        )
        for service in (doc.get("services") or {}).values():
            _require(
                isinstance(service, dict)
                and not any(
                    k in service
                    for k in ("extends", "env_file", "label_file", "provider")
                ),
                "请先确认外部配置、服务环境文件和启动方式",
            )
    return digest


def _pin(p, declaration, image_id):
    _require(_repository(declaration) == p.repo, "生效镜像不属于登记仓库")
    if "@" in declaration:
        ref = declaration
    else:
        _require(
            declaration == p.repo
            or re.fullmatch(re.escape(p.repo) + ":" + c.NAME, declaration),
            "原镜像标签格式不受支持",
        )
        original = _image(p.fs, declaration)
        _require(original["Id"] == image_id, "原标签已经漂移，无法离线重建原服务")
        choices = {
            r
            for r in original.get("RepoDigests") or []
            if re.fullmatch(re.escape(p.repo) + "@" + c.DIGEST, r)
        }
        _require(len(choices) == 1, "未找到唯一可信的本地仓库摘要，无法保证离线恢复")
        ref = choices.pop()
    image = p.image(ref)
    _require(image["Id"] == image_id, "本地摘要对应的镜像与运行镜像不一致")
    return ref, image


def _command(svc):
    command = svc.get("command")
    _require(
        svc.get("entrypoint") is None
        and not svc.get("user")
        and not svc.get("working_dir"),
        "试验无法继承自定义入口、用户或工作目录，请先提供经审核的试验模板",
    )
    if command is None:
        return []
    _require(
        isinstance(command, list)
        and len(command) == 3
        and command[:2] == ["python", "-c"]
        and isinstance(command[2], str)
        and hashlib.sha256(command[2].encode()).hexdigest() == _DEMO_API,
        "仅支持镜像默认启动命令或已审核的 HTTP 示例模板",
    )
    return command


def _check_service(spec, svc, container, image, others):
    actual = container["Config"]
    host = container["HostConfig"]
    defaults = image["Config"]
    c._effective(svc, defaults, defaults)
    _require(
        not container.get("Mounts")
        and not any(
            host.get(k)
            for k in (
                "Binds",
                "Mounts",
                "Tmpfs",
                "Devices",
                "Privileged",
                "CapAdd",
                "VolumesFrom",
            )
        )
        and not any(
            svc.get(k)
            for k in ("configs", "secrets", "tmpfs", "provider", "use_api_socket")
        ),
        "目标有实际挂载、特权或外部资源，仅允许观察",
    )
    _require(
        not any(svc.get(k) for k in ("network_mode", "pid", "ipc"))
        and host.get("NetworkMode") != "host"
        and not host.get("PidMode")
        and host.get("IpcMode", "") in ("", "private"),
        "不支持共享或宿主命名空间",
    )
    for key, field in (
        ("User", "user"),
        ("Entrypoint", "entrypoint"),
        ("Cmd", "command"),
        ("WorkingDir", "working_dir"),
    ):
        expected = svc.get(field) if svc.get(field) is not None else defaults.get(key)
        _require(
            actual.get(key) == expected
            or key in ("User", "WorkingDir")
            and not expected
            and not actual.get(key),
            "运行入口、用户或工作目录与原配置不一致",
        )
    if svc.get("environment"):
        env = dict(v.split("=", 1) for v in actual.get("Env", []) if "=" in v)
        _require(
            all(env.get(k) == v for k, v in svc["environment"].items()),
            "目标实际环境与已展开的项目配置不一致",
        )
    if not svc.get("healthcheck"):
        _require(
            actual.get("Healthcheck") == defaults.get("Healthcheck"),
            "容器健康检查与镜像不符",
        )
    else:
        check = svc["healthcheck"]
        _require(
            (actual.get("Healthcheck") or {}).get("Test")
            == check.get("test", ["NONE"] if check.get("disable") else None),
            "容器健康检查与展开声明不一致",
        )
    expected = {
        (int(port["published"]), int(port["target"]))
        for port in svc.get("ports", [])
        if port.get("protocol", "tcp") == "tcp"
        and str(port.get("published", "")).isdigit()
    }
    _require(
        set(_ports(container)) == expected
        and (spec["port"], spec["internalPort"]) in expected,
        "HTTP 宿主端口、容器端口与实际端口映射不一致",
    )
    for dep, opts in (svc.get("depends_on") or {}).items():
        if opts.get("required", True):
            states = [v[2] for v in others.values() if v[0] == dep]
            _require(
                states and all(state == "running" for state in states),
                "目标依赖未全部就绪",
            )
    return _command(svc)


def _snapshot(spec, fs):
    a = _app(spec)
    base, managed = _projects(a, fs)
    present = fs.info(managed.override) is not None
    p = managed if present else base
    engine = p.engine()
    files = _inputs(p)
    raw = p.body() if present else b""
    if present:
        document = c._override(raw, p.service)
    model = p.model()
    svc = model["services"][p.service]
    c._scope(model, p.service, p.platform)
    live, others = p.containers(strict=True)
    _require(c._state(live) == "running", "目标未处于健康运行状态")
    labels = live["Config"]["Labels"]
    _require(
        labels.get(c.LABEL + "config-hash") == p.config_hash(),
        "运行配置摘要与磁盘声明不一致",
    )
    declared = svc.get("image", "")
    _require(live["Config"]["Image"] == declared, "运行容器的镜像引用与项目文件不一致")
    if present:
        _require(
            document["services"][p.service]["image"] == declared,
            "末位文件未固定实际镜像",
        )
    ref, image = _pin(p, declared, live["Image"])
    argv = _check_service(spec, svc, live, image, others)
    pinned = deepcopy(model)
    pinned["services"][p.service]["image"] = ref
    if not present:
        _require(p.model(ref) == pinned, "应用摘要后出现了目标镜像之外的配置差异")
    stable = c._hash([engine, files, pinned, others, image["Id"], p.platform])
    origin = c._origin(live)
    signature = c._hash(
        [stable, origin, declared, hashlib.sha256(raw).hexdigest(), spec]
    )
    return dict(
        engine=engine,
        files=files,
        raw=raw,
        managed=present,
        ref=ref,
        imageId=image["Id"],
        container=live,
        origin=origin,
        argv=argv,
        others=others,
        model=model,
        pinned=pinned,
        source=declared,
        stable=stable,
        signature=signature,
    )


def inspect(spec, h):
    app = _app(spec)
    version = spec.get("release", "")
    report = dict(
        identity="",
        fingerprint="",
        version=version,
        canTrial=False,
        canAdopt=False,
        app=app,
        blockers=[],
        evidence=[],
        bindingOnly=False,
    )
    try:
        with Endpoint(spec, h) as fs:
            s = _snapshot(spec, fs)
        _require(
            isinstance(version, str) and re.fullmatch(c.NAME, version),
            "请核对业务版本或登记一个可读取版本的接口",
        )
    except ValueError as exc:
        report["blockers"].append(str(exc))
        return report
    except (*SSH_ERRORS, KeyError, TypeError, IndexError, RuntimeError, AttributeError):
        report["blockers"].append("项目、权限或镜像元数据不完整，请核实后重新识别")
        return report
    target = s["container"]
    evidence = [
        ("运行服务", spec["project"] + " / " + spec["service"], "Compose 标签"),
        ("容器 ID", target["Id"], "运行容器"),
        ("启动时间", target["State"]["StartedAt"], "运行容器"),
        ("声明镜像", s["source"], "Compose 配置"),
        ("镜像 ID", s["imageId"], "运行容器"),
        ("固定摘要", s["ref"], "本地仓库摘要"),
        ("平台", spec["platform"], "镜像元数据"),
        (
            "端口映射",
            f"{spec['port']} → {spec['internalPort']}/tcp",
            "运行容器与生效配置",
        ),
        (
            "配置文件顺序",
            " → ".join(
                [
                    *spec["files"],
                    *([app["runtime"]["managed_override"]] if s["managed"] else []),
                ]
            ),
            "项目与容器标签",
        ),
        (
            "独立重建",
            "仅目标服务，无挂载、构建、共享命名空间及重启联动",
            "项目与实际容器",
        ),
        ("旁路成员", f"{len(s['others'])} 个，核对 ID、状态和启动时间", "同项目容器"),
        (
            "接管方式",
            "已有固定摘要，只登记，不重建"
            if s["managed"]
            else "生成末位覆盖文件，同版重建目标，可能短暂中断",
            "配置差异",
        ),
    ]
    report.update(
        identity=s["engine"],
        fingerprint=s["signature"],
        bindingOnly=s["managed"],
        canTrial=True,
        canAdopt=True,
        evidence=[_evidence(*row) for row in evidence],
    )
    return report


def _same(spec, fs, report):
    s = _snapshot(spec, fs)
    _require(
        s["signature"] == report["fingerprint"] and report["identity"] == s["engine"],
        "项目输入、引擎、镜像或容器已经变化，请重新识别",
    )
    return s


def trial(spec, h, report, ctx):
    _require(report.get("canTrial"), "当前项目不满足试运行要求")
    with Endpoint(spec, h) as fs:
        s = _same(spec, fs, report)
        ctx.note("只在隔离环境运行已核实的镜像，不复制项目环境、网络或挂载")
        try:
            result = ctx.sandbox(fs, s["imageId"], spec["internalPort"], s["argv"])
            _require(
                result.get("imageId") == s["imageId"], "试验镜像身份与线上镜像不符"
            )
            _require(
                result.get("checks", 0) >= ctx.policy["checks"], "试验健康检查次数不足"
            )
            if spec.get("version"):
                _require(
                    result.get("version") == report["version"],
                    "试验接口返回的业务版本不符",
                )
        finally:
            _same(spec, fs, report)
        ctx.note("试验结束，已核对原目标及其他成员的 ID、启动时间和状态")
        return {**result, "originalUnchanged": True}


def _body(spec, ref):
    return yaml.safe_dump(
        {"services": {spec["service"]: {"image": ref}}}, sort_keys=False
    ).encode()


def prepare(spec, h, report, ctx):
    _require(report.get("canAdopt"), "当前项目不满足接管要求")
    with Endpoint(spec, h) as fs:
        s = _same(spec, fs, report)
        if not s["managed"]:
            _, managed = _projects(_app(spec), fs)
            fs.canonical(managed.override.parent)
            fs.writable_parent(managed.override)
        ctx.verify(report["version"])
        ctx.note("基线已核对，原镜像可在本地离线重建，未改写项目或启动容器")
        return dict(
            identity=s["engine"],
            version=report["version"],
            image=s["ref"],
            imageId=s["imageId"],
            stable=s["stable"],
            bindingOnly=s["managed"],
            source=s["source"],
            originalHash=hashlib.sha256(s["raw"]).hexdigest(),
            originalModel=c._hash(s["model"]),
            pinnedModel=c._hash(s["pinned"]),
        )


def _confirm(s, baseline):
    _require(
        s["engine"] == baseline["identity"]
        and s["stable"] == baseline["stable"]
        and s["imageId"] == baseline["imageId"]
        and s["ref"] == baseline["image"],
        "当前服务、旁路成员或项目输入偏离接管基线，请先核实或回退版本",
    )


def _guard(p, prior, s, expected):
    _require(
        p.engine() == s["engine"]
        and p.input_digest() == s["files"]
        and c._hash(p.model()) == expected,
        "引擎或项目输入发生变化，停止重建",
    )
    target, others = prior.containers(strict=True)
    _require(
        c._origin(target) == s["origin"] and others == s["others"],
        "目标服务在重建前已变化",
    )


def _write(p, body):
    """Publish the new file without ever replacing a user's existing path."""
    path = p.override
    p.fs.canonical(path.parent)
    tmp = path.with_name(".fastlog-" + secrets.token_hex(12) + ".tmp")
    with p.fs.create(tmp) as stream:
        stream.write(body)
    try:
        _require(p.fs.sha(tmp) == hashlib.sha256(body).hexdigest(), "暂存文件校验失败")
        if p.fs.remote:
            # SFTP RENAME (not posix_rename) rejects an existing destination.
            p.fs.move(tmp, path, replace=False)
        else:
            os.link(tmp, path)
    finally:
        if p.fs.info(tmp):
            p.fs.ftp.remove(str(tmp)) if p.fs.remote else tmp.unlink()


def _erase(p, body):
    _require(p.body() == body, "末位覆盖文件已被外部修改，拒绝移除")
    p.fs.ftp.remove(str(p.override)) if p.fs.remote else p.override.unlink()


def _up(p, ctx):
    ctx.note("仅同版重建目标服务，不拉取、不构建、不启动依赖")
    c._run(
        p.fs,
        p.command()
        + [
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--no-deps",
            "--force-recreate",
            p.service,
        ],
        "重建目标服务",
        timeout=180,
        limit=4096,
    )


class _NotReady(ValueError):
    """A known replacement failed health checks and can still be identified."""

    def __init__(self, origin):
        super().__init__("容器未正常就绪")
        self.origin = origin


def _ready(p, s, baseline, managed):
    deadline = time.monotonic() + p.a["timeout"]
    first = None
    while True:
        live, other = p.containers(strict=True)
        observed = c._origin(live)
        _require(
            live["Image"] == baseline["imageId"]
            and other == s["others"]
            and live["Config"]["Image"]
            == (baseline["image"] if managed else baseline["source"])
            and (not first or observed == first)
            and not live.get("RestartCount"),
            "目标镜像、旁路成员或启动状态异常",
        )
        if first is None:
            _require(
                live["Config"]["Labels"].get(c.LABEL + "config-hash")
                == p.config_hash(),
                "重建目标的配置摘要不匹配",
            )
            first = observed
        if c._state(live) == "running":
            return first
        if time.monotonic() >= deadline or live["State"]["Status"] not in (
            "running",
            "created",
        ):
            raise _NotReady(first)
        time.sleep(0.4)


def _accept(spec, fs, baseline, managed, origin, ctx):
    ctx.verify(baseline["version"])
    after = _snapshot(spec, fs)
    _confirm(after, baseline)
    _require(
        after["managed"] == managed and after["origin"] == origin,
        "核验期间目标容器或入口发生变化",
    )
    ctx.note("已核验相同镜像、业务版本及健康状态，其他成员没有变化")


def _switch(spec, h, report, baseline, ctx, forward):
    with Endpoint(spec, h) as fs:
        s = _same(spec, fs, report) if forward else _snapshot(spec, fs)
        _confirm(s, baseline)
        if baseline["bindingOnly"]:
            _require(s["managed"], "原持有人的末位声明缺失")
            _accept(spec, fs, baseline, True, s["origin"], ctx)
            ctx.note("仅变更登记关系，未写入声明、未重建服务")
            return
        _require(s["managed"] != forward, "现场与本次切换方向不符，请重新核实")
        body = _body(spec, s["ref"])
        base, managed = _projects(_app(spec), fs)
        old, new = (base, managed) if forward else (managed, base)
        before, after = baseline["originalModel"], baseline["pinnedModel"]
        if not forward:
            before, after = after, before
            _require(s["raw"] == body, "无法证明当前文件仍归本次接管所有")
        _require(
            c._hash(base.model()) == baseline["originalModel"],
            "原配置已无法重现，请核实",
        )
        _pin(base, baseline["source"], s["imageId"])
        _require(not ctx.cancelled(), "操作已取消")
        ctx.checkpoint(
            composeTarget=s["origin"][0],
            composeImage=s["imageId"],
            composeIntent="adopt" if forward else "undo",
        )
        _guard(old, old, s, before)
        try:
            if forward:
                _write(managed, body)
            else:
                _erase(managed, body)
        except Exception as exc:
            raise DeployError("末位声明变更结果待核实，未继续重建", "manual") from exc
        observed = None
        try:
            _guard(new, old, s, after)
            _up(new, ctx)
            observed = _ready(new, s, baseline, forward)
            _accept(spec, fs, baseline, forward, observed, ctx)
            return
        except SSH_ERRORS as exc:
            raise DeployError("项目连接中断，需核实声明和运行服务", "manual") from exc
        except Exception as failure:
            if isinstance(failure, _NotReady):
                observed = failure.origin
            try:
                # Restore once, only if all affected objects still have the
                # identity verified before mutation or observed by this task.
                ctx.note("验收未通过，正在核对能否恢复原启动方式")
                current = observed or s["origin"]
                _guard(new, new if observed else old, {**s, "origin": current}, after)
                _pin(base, baseline["source"], s["imageId"])
                if forward:
                    _erase(managed, body)
                else:
                    _write(managed, body)
                _guard(old, new if observed else old, {**s, "origin": current}, before)
                if observed:
                    _up(old, ctx)
                    current = _ready(old, s, baseline, not forward)
                _accept(spec, fs, baseline, not forward, current, ctx)
            except Exception as exc:
                raise DeployError(
                    "无法确认自动恢复，暂停操作并核实原入口", "manual"
                ) from exc
            raise DeployError(
                "验收失败，已恢复原启动方式并确认健康", "restored"
            ) from failure


def _transition(spec, h, report, baseline, ctx, forward):
    try:
        _switch(spec, h, report, baseline, ctx, forward)
    except DeployError:
        raise
    except SSH_ERRORS as exc:
        raise DeployError("未能确认连接及现场状态，请核实运行入口", "manual") from exc
    except _ERRORS as exc:
        raise DeployError("接管基线或现场已变化，未执行切换", "unchanged") from exc


def adopt(spec, h, report, baseline, ctx):
    _transition(spec, h, report, baseline, ctx, True)


def undo(spec, h, report, baseline, ctx):
    _transition(spec, h, report, baseline, ctx, False)


def reconcile(spec, h, report, baseline, ctx):
    try:
        with Endpoint(spec, h) as fs:
            state = _snapshot(spec, fs)
            _confirm(state, baseline)
            if baseline["bindingOnly"]:
                if not state["managed"]:
                    return "unknown"
            elif state["managed"] and state["raw"] != _body(spec, baseline["image"]):
                return "unknown"
            elif (
                not state["managed"]
                and c._hash(state["model"]) != baseline["originalModel"]
            ):
                return "unknown"
            ctx.verify(baseline["version"])
            if (
                baseline["bindingOnly"]
                and getattr(ctx, "record", {}).get("lastOp") == "undo"
            ):
                # For registration-only adoption both entry points are identical.
                return "original"
            return "managed" if state["managed"] else "original"
    except _ERRORS:
        return "unknown"
