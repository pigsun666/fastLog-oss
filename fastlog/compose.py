"""Bounded, single-service Docker Compose releases over local or SSH Endpoint.

Never persist raw model/inspect output. Operations use a fixed argument vector.
The approved final override contains only service names and pinned images.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import stat
import time
from copy import deepcopy

import yaml

from .engine import DeployError
from .engine_io import Endpoint
from .hosts import SSH_ERRORS

MAX_JSON = 2 * 1024**2
MAX_OVERRIDE = 64 * 1024
NAME = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}"
DIGEST = r"sha256:[0-9a-f]{64}"
REPOSITORY = r"(?:(?:[a-z0-9][a-z0-9.-]*)(?::[1-9][0-9]{0,4})?/)?[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)*"
LABEL = "com.docker.compose."


def _hash(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _json(raw):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError(
            "Docker 输出不是完整 JSON，请核对 Compose 版本、环境变量和项目大小"
        ) from None


def _require(test, message):
    if not test:
        raise ValueError(message)


def _override(body, service):
    # Duplicate keys, aliases and merges can conceal unapproved fields.
    try:
        for item in yaml.parse(body, Loader=yaml.SafeLoader):
            if getattr(item, "anchor", None):
                raise ValueError("不支持 YAML 锚点")
        tree = yaml.compose(body, Loader=yaml.SafeLoader)

        def unpack(n, depth=0):
            if (
                isinstance(n, yaml.ScalarNode)
                and depth == 3
                and n.tag == "tag:yaml.org,2002:str"
            ):
                return n.value
            _require(
                depth < 3
                and isinstance(n, yaml.MappingNode)
                and n.tag == "tag:yaml.org,2002:map",
                "覆盖文件格式无效",
            )
            result = {}
            for key, val in n.value:
                _require(
                    isinstance(key, yaml.ScalarNode)
                    and key.tag == "tag:yaml.org,2002:str"
                    and key.value not in result,
                    "覆盖文件有重复或非法字段",
                )
                result[key.value] = unpack(val, depth + 1)
            return result

        data = unpack(tree)
    except (UnicodeError, yaml.YAMLError, RecursionError):
        raise ValueError("覆盖文件不是受支持的 YAML") from None
    _require(
        set(data) == {"services"} and service in data["services"],
        "请在末位覆盖文件中为目标服务登记当前不可变镜像",
    )
    for name, fields in data["services"].items():
        _require(
            re.fullmatch(NAME, name)
            and set(fields) == {"image"}
            and re.fullmatch(REPOSITORY + "@" + DIGEST, fields["image"]),
            "覆盖文件仅允许登记服务和仓库镜像摘要",
        )
    return data


def _scope(model, target, platform):
    services = model["services"]
    chosen = services[target]
    spec = chosen.get("deploy") or {}
    _require(
        chosen.get("scale", 1) == 1
        and spec.get("replicas", 1) == 1
        and spec.get("mode", "replicated") == "replicated",
        "仅支持单副本服务",
    )
    _require(
        chosen.get("platform", platform) == platform, "目标服务声明与指定镜像平台不一致"
    )
    blocked = (
        "build",
        "volumes",
        "volumes_from",
        "devices",
        "privileged",
        "cap_add",
        "post_start",
        "pre_stop",
        "links",
        "external_links",
        "use_api_socket",
    )
    _require(
        not any(chosen.get(k) for k in blocked),
        "目标含现场构建、挂载、提权或联动操作，不允许单服务替换",
    )
    for name, spec in services.items():
        for key in ("network_mode", "pid", "ipc"):
            value = spec.get(key) or ""
            if value.startswith(("service:", "container:")) and (
                name == target
                or value == "service:" + target
                or value.startswith("container:")
            ):
                raise ValueError("目标或关联服务共享容器命名空间")
        linked = [
            entry.split(":")[0]
            for entry in spec.get("links", []) + spec.get("volumes_from", [])
        ]
        dep = spec.get("depends_on", {}).get(target) or {}
        _require(
            not dep.get("restart") and target not in linked,
            "其他服务依赖目标重启或与目标共享资源",
        )


def _check_resources(svc, container):
    """Protect live mounts and host resources even when the YAML omits them."""
    host = container.get("HostConfig") or {}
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


def _effective(service, original, new):
    changed = []
    for key, field in (
        ("User", "user"),
        ("Entrypoint", "entrypoint"),
        ("Cmd", "command"),
        ("Healthcheck", "healthcheck"),
    ):
        if service.get(field) is None and original.get(key) != new.get(key):
            _require(key != "User", "镜像有效用户改变，禁止自动切换")
            changed.append(key)
    _require(
        not new.get("Volumes") and not original.get("Volumes"),
        "镜像声明了持久卷或匿名卷，禁止自动切换",
    )
    return changed


def docker(fs):
    """Only the registered host's Unix socket; never inherit a remote context."""
    import sys
    from pathlib import Path

    socket = "/var/run/docker.sock"
    if not fs.remote and sys.platform == "darwin":
        user_socket = Path.home() / ".docker/run/docker.sock"
        if user_socket.is_socket():
            socket = str(user_socket)
    return [
        "env",
        "-u",
        "DOCKER_CONTEXT",
        "-u",
        "DOCKER_HOST",
        "-u",
        "DOCKER_TLS_VERIFY",
        "-u",
        "DOCKER_CERT_PATH",
        "COMPOSE_REMOVE_ORPHANS=0",
        "COMPOSE_PROFILES=",
        "COMPOSE_DISABLE_ENV_FILE=1",
        "docker",
        "--host",
        "unix://" + socket,
    ]


def _run(fs, args, description, *, timeout=25, limit=MAX_JSON, stdin=None):
    result, text = fs.command(
        docker(fs) + args, timeout=timeout, limit=limit, stdin=stdin
    )
    _require(result == 0, description + "失败，请核对目标权限、Docker 及 Compose 插件")
    return text.strip()


class Project:
    def __init__(self, a, fs, *, release=False):
        self.fs = fs
        self.a = a
        self.r = r = a["runtime"]
        self.root = root = fs.Path(r["directory"])
        self.service = r["service"]
        self.project = r["project"]
        self.repo = a["delivery"]["repository"]
        self.platform = a["delivery"]["platform"]
        _require(
            root.is_absolute()
            and len(root.parts) > 2
            and ".." not in root.parts
            and "," not in str(root),
            "请指定独立的 Compose 项目目录",
        )
        _require(re.fullmatch("[a-z0-9][a-z0-9_-]*", self.project), "项目名无效")
        _require(not self.service or re.fullmatch(NAME, self.service), "服务名无效")
        _require(re.fullmatch(REPOSITORY, self.repo) or not release, "镜像仓库名称无效")
        mode = fs.canonical(root)
        _require(mode and stat.S_ISDIR(mode.st_mode), "项目目录不存在")
        self.files = [self.file(name) for name in r["files"]]
        self.override = (
            self.file(r["managed_override"]) if r.get("managed_override") else None
        )
        self.env = self.file(r["env_file"]) if r.get("env_file") else None
        _require(
            self.files
            and len(set(self.files)) == len(self.files)
            and self.override not in self.files
            and (not self.env or self.env not in [*self.files, self.override]),
            "配置文件、覆盖文件和环境文件不可重复",
        )
        if release:
            _require(self.override and self.service, "尚未登记服务或末位覆盖文件")

    def file(self, name):
        path = self.fs.Path(name)
        _require(
            name
            and not path.is_absolute()
            and ".." not in path.parts
            and "," not in name
            and not any(ord(c) < 32 for c in name),
            "Compose 文件只能引用项目目录下的相对路径",
        )
        return self.root / path

    def command(self, *, optional=False):
        args = ["compose", "--project-directory", str(self.root), "-p", self.project]
        for profile in self.r.get("profiles", []):
            _require(re.fullmatch(NAME, profile), "无效的 Compose profile")
            args.extend(["--profile", profile])
        inputs = list(self.files)
        if self.override and (not optional or self.fs.info(self.override)):
            inputs.append(self.override)
        if self.env:
            inputs.append(self.env)
        for path in inputs:
            attr = self.fs.canonical(path)
            _require(
                attr and stat.S_ISREG(attr.st_mode), "Compose 配置或环境文件不存在"
            )
            args.extend(["--env-file" if path == self.env else "-f", str(path)])
        return args

    def input_digest(self):
        # Include even currently unused environment values. Persist only a
        # digest, never the rendered model, environment or inspect results.
        inputs = [*self.files, *([self.env] if self.env else [])]
        values = []
        for path in inputs:
            attr = self.fs.canonical(path)
            _require(
                attr and stat.S_ISREG(attr.st_mode) and attr.st_size <= MAX_JSON,
                "配置或环境文件无效或超过 2 MiB",
            )
            with self.fs.read(path) as stream:
                data = stream.read(MAX_JSON + 1)
            _require(len(data) == attr.st_size, "读取期间项目配置已变化")
            values.append(hashlib.sha256(data).hexdigest())
        return _hash(values)

    def body(self):
        attr = self.fs.canonical(self.override)
        _require(
            attr and stat.S_ISREG(attr.st_mode) and attr.st_size <= MAX_OVERRIDE,
            "覆盖文件不存在或超过 64 KiB",
        )
        with self.fs.read(self.override) as stream:
            raw = stream.read(MAX_OVERRIDE + 1)
        _require(len(raw) == attr.st_size, "覆盖文件读取期间已变化")
        return raw

    def model(self, ref=None):
        args = self.command()
        stdin = None
        if ref:
            args.extend(["-f", "-"])
            stdin = json.dumps({"services": {self.service: {"image": ref}}}).encode()
        data = _json(
            _run(
                self.fs,
                args + ["config", "--format", "json"],
                "渲染 Compose 项目",
                stdin=stdin,
            )
        )
        _require(
            data.get("name") == self.project
            and self.service in data.get("services", {}),
            "项目身份或目标服务不匹配",
        )
        return data

    def config_hash(self):
        rows = _run(
            self.fs,
            self.command() + ["config", "--hash", self.service],
            "读取服务配置指纹",
        )
        fields = rows.split()
        _require(
            len(fields) == 2
            and fields[0] == self.service
            and re.fullmatch("[a-f0-9]{64}", fields[1]),
            "请使用支持 config --hash 的 Compose 插件",
        )
        return fields[1]

    def containers(self, *, strict=False):
        args = [
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--format",
            "{{.ID}}",
            "--filter",
            "label=" + LABEL + "project=" + self.project,
        ]
        if not strict:
            args += ["--filter", "label=" + LABEL + "service=" + self.service]
        ids = _run(self.fs, args, "查询项目容器").splitlines()
        _require(
            0 < len(ids) <= 100 and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids),
            "项目容器不存在或超过 100 个",
        )
        items = _json(_run(self.fs, ["container", "inspect", *ids], "核对容器状态"))
        _require(sorted(ids) == sorted(c["Id"] for c in items), "查询过程中容器已变化")
        matches = []
        others = {}
        for item in items:
            labels = item["Config"]["Labels"]
            name = labels.get(LABEL + "service")
            _require(
                labels.get(LABEL + "project") == self.project
                and labels.get(LABEL + "project.working_dir") == str(self.root)
                and name
                and re.fullmatch(NAME, name),
                "容器与登记项目不一致",
            )
            _require(
                labels.get(LABEL + "oneoff", "").lower() == "false",
                "项目包含临时容器，请核实后再操作",
            )
            if name == self.service:
                matches.append(item)
            else:
                others[item["Id"]] = [name, item["State"]["StartedAt"], _state(item)]
        _require(len(matches) == 1, "仅允许操作已存在的单个服务容器")
        c = matches[0]
        if strict:
            chain = [*self.files, *([self.override] if self.override else [])]
            paths = ",".join(map(str, chain))
            _require(
                c["Config"]["Labels"].get(LABEL + "project.config_files") == paths,
                "当前容器未按已确认的配置文件顺序启动",
            )
        return c, others

    def engine(self):
        engine = _run(self.fs, ["info", "--format", "{{.ID}}"], "确认 Docker 引擎")
        _require(re.fullmatch("[a-zA-Z0-9:-]{8,128}", engine), "引擎身份不明")
        return "docker:" + engine + "/" + self.project

    def ref(self, selection):
        _require(
            isinstance(selection, str) and len(selection) < 512,
            "请输入受信仓库的镜像标签或摘要",
        )
        for prefix in [self.repo + "@", self.repo + ":"]:
            if selection.startswith(prefix):
                selection = selection[len(prefix) :]
                break
        if re.fullmatch(DIGEST, selection):
            return self.repo + "@" + selection
        _require(
            re.fullmatch(r"[\w][\w.-]{0,127}", selection, re.ASCII),
            "请指定已登记仓库的标签或 sha256 摘要",
        )
        text = _run(
            self.fs,
            ["buildx", "imagetools", "inspect", self.repo + ":" + selection],
            "解析标签失败，可直接输入不可变摘要",
        )
        match = re.search(r"^Digest:\s*(" + DIGEST + r")\s*$", text, re.M)
        _require(match, "无法可靠解析标签，请提供 sha256 摘要")
        return self.repo + "@" + match[1]

    def image(self, ref, *, pull=False):
        _require(
            ref.startswith(self.repo + "@")
            and re.fullmatch(DIGEST, ref.split("@", 1)[1]),
            "只允许指定仓库中带不可变摘要的镜像",
        )
        args = ["image", "inspect", ref]
        rc, out = self.fs.command(docker(self.fs) + args, limit=MAX_JSON)
        if rc and pull:
            _run(
                self.fs,
                ["image", "pull", "--platform", self.platform, ref],
                "拉取镜像",
                timeout=600,
                limit=4096,
            )
            out = _run(self.fs, args, "核实镜像")
        elif rc:
            raise ValueError("目标平台本地镜像缺失，无法保证离线恢复")
        items = _json(out)
        _require(isinstance(items, list) and len(items) == 1, "镜像标识不唯一")
        image = items[0]
        platform = image.get("Os", "") + "/" + image.get("Architecture", "")
        if self.platform.count("/") == 2:
            platform += "/" + image.get("Variant", "")
        _require(
            platform == self.platform and re.fullmatch(DIGEST, image.get("Id", "")),
            "镜像平台或本地镜像 ID 不匹配",
        )
        _require(
            any(
                i.endswith("@" + ref.split("@", 1)[1])
                for i in (image.get("RepoDigests") or [])
            ),
            "仓库摘要与本地镜像记录不符",
        )
        return image

    def write(self, expected, body):
        _require(len(body) <= MAX_OVERRIDE, "覆盖文件超出大小限制")
        path = self.override
        tmp = path.with_name(".fastlog-" + secrets.token_hex(12) + ".tmp")
        attr = self.fs.canonical(path)
        with self.fs.create(tmp) as f:
            f.write(body)
        try:
            self.fs.permissions(tmp, attr)
            _require(
                self.fs.sha(tmp) == hashlib.sha256(body).hexdigest()
                and self.body() == expected,
                "写入前覆盖文件已变化",
            )
            self.fs.move(tmp, path, replace=True)
        finally:
            if self.fs.info(tmp):
                self.fs.ftp.remove(str(tmp)) if self.fs.remote else tmp.unlink()


def _state(c):
    state = c["State"]
    if state["Status"] == "running" and not any(
        state.get(k) for k in ("Paused", "Restarting", "Dead")
    ):
        if (state.get("Health") or {}).get("Status", "healthy") == "healthy":
            return "running"
    if state["Status"] in ("exited", "created"):
        return "stopped"
    return "unknown"


def _active(p):
    """Fresh baseline for preview, candidate preparation and every switch."""
    engine = p.engine()
    inputs = p.input_digest()
    raw = p.body()
    document = _override(raw, p.service)
    ref = document["services"][p.service]["image"]
    model = p.model()
    svc = model["services"][p.service]
    _require(svc.get("image") == ref, "生效镜像与覆盖文件不一致")
    _scope(model, p.service, p.platform)
    c, others = p.containers(strict=True)
    _check_resources(svc, c)
    _require(_state(c) == "running", "目标服务未正常运行，需先建立健康的旧版本")
    for dep, opts in (svc.get("depends_on") or {}).items():
        if opts.get("required", True):
            states = [v[2] for v in others.values() if v[0] == dep]
            _require(
                states and all(s == "running" for s in states), "目标服务的依赖尚未就绪"
            )
    image = p.image(ref)
    _effective(svc, image["Config"], image["Config"])
    _require(
        c["Image"] == image["Id"]
        and c["Config"]["Image"] == ref
        and c["Config"]["Labels"].get(LABEL + "config-hash") == p.config_hash(),
        "容器的实际镜像或生效配置有变化，请先核实当前部署",
    )
    snapshot = _hash(
        [
            engine,
            inputs,
            _hash(model),
            hashlib.sha256(raw).hexdigest(),
            c["Id"],
            c["Image"],
            c["State"]["StartedAt"],
            others,
        ]
    )
    return dict(
        engine=engine,
        inputs=inputs,
        raw=raw,
        document=document,
        ref=ref,
        model=model,
        others=others,
        image=image,
        container=c,
        signature=snapshot,
    )


def _target(p, live, ref, image, version="", changes=None):
    service = dict(live["model"]["services"][p.service])
    service.pop("image")
    sha = ref.split("@sha256:")[1]
    return dict(
        identity=live["engine"],
        service=p.service,
        model=_hash(service),
        image=ref,
        imageId=image["Id"],
        version=version or sha[:12],
        sha=sha,
        changes=changes or [],
    )


def _changes(p, live, ref, version="", *, pull=False):
    _require(ref != live["ref"], "该镜像已经在运行")
    expected = deepcopy(live["model"])
    svc = expected["services"][p.service]
    svc["image"] = ref
    _require(p.model(ref) == expected, "Compose 展开后的变更超出目标服务镜像")
    image = p.image(ref, pull=pull)
    diff = _effective(svc, live["image"]["Config"], image["Config"])
    changes = [dict(name=p.service + ".image", before=live["ref"], after=ref)]
    changes.extend(
        dict(name="镜像默认 " + key, before="当前值", after="已改变，需确认")
        for key in diff
    )
    return _target(p, live, ref, image, version, changes)


def discover(a, h):
    with Endpoint(a, h) as fs:
        p = Project(a, fs)
        names = _run(
            fs, p.command(optional=True) + ["config", "--services"], "识别 Compose 服务"
        ).splitlines()
        _require(
            names and len(names) <= 100 and all(re.fullmatch(NAME, i) for i in names),
            "项目没有可见服务或输出无效",
        )
        return names


def status(a, h):
    with Endpoint(a, h) as fs:
        p = Project(a, fs)
        return _state(p.containers()[0])


def inspect(a, h):
    release = a.get("publish", False)
    with Endpoint(a, h) as fs:
        p = Project(a, fs, release=release)
        if not release:
            c, _ = p.containers()
            return dict(
                state=_state(c),
                identity=p.engine(),
                fingerprint=_hash([c["Id"], c["State"]["StartedAt"]]),
                current=dict(version="", sha=c["Image"].removeprefix("sha256:")),
                checks=["已识别已登记项目的指定服务容器"],
                warnings=["仅观察或控制，不检查镜像切换和退回条件"],
            )
        live = _active(p)
        return dict(
            state="running",
            identity=live["engine"],
            fingerprint=live["signature"],
            current=_target(p, live, live["ref"], live["image"]),
            checks=[
                "运行容器、项目配置、平台和旧镜像一致",
                "已确认单副本和独立更新范围，其他容器 "
                + str(len(live["others"]))
                + " 个",
            ],
            warnings=[
                "仅更新 " + p.service + "，将短暂中断；数据库、持久数据不随镜像恢复"
            ],
        )


def preview(a, h, artifact, path):
    with Endpoint(a, h) as fs:
        p = Project(a, fs, release=True)
        live = _active(p)
        selection = artifact.get("image")
        ref = p.ref(selection)
        version = artifact.get("version") or ""
        _require(
            isinstance(version, str) and (not version or re.fullmatch(NAME, version)),
            "请填写有效的期望版本",
        )
        if a.get("version") and not version:
            tag = selection.removeprefix(p.repo + ":")
            _require(
                re.fullmatch(NAME, tag), "按摘要切换时需填写业务版本，供版本接口校验"
            )
            version = tag
        _require(ref != live["ref"], "该镜像已经在运行")
        expected = deepcopy(live["model"])
        expected["services"][p.service]["image"] = ref
        _require(p.model(ref) == expected, "候选声明超出单个服务的镜像变更范围")
        others = sorted(set(x[0] for x in live["others"].values()))
        changes = [dict(name=p.service + ".image", before=live["ref"], after=ref)]
        changes.extend(
            dict(name=s, before="保持原容器", after="不重启") for s in others
        )
        sha = ref.split("@sha256:")[1]
        return dict(
            version=version or sha[:12],
            sha=sha,
            image=ref,
            signature=live["signature"],
            checks=["已锁定 " + ref, "仅重建 " + p.service + "，其余服务不变"],
            warnings=["请核对镜像入口行为，确认不包含数据迁移"],
            changes=changes,
        )


def prepare(a, h, plan, path, work, key, note):
    with Endpoint(a, h) as fs:
        p = Project(a, fs, release=True)
        live = _active(p)
        _require(live["signature"] == plan["signature"], "准备前项目已变化")
        note("核对本地镜像，缺失时只拉取指定平台与摘要")
        candidate = _changes(p, live, plan["image"], plan["version"], pull=True)
        _require(
            _active(p)["signature"] == live["signature"], "准备中项目发生变化，未切换"
        )
        note("候选平台、实际镜像 ID 与单服务配置差异已核实")
        return candidate


def _validate(p, live, target):
    candidate = _changes(p, live, target["image"], target["version"])
    for k in ("identity", "model", "service", "imageId", "sha"):
        _require(
            target[k] == candidate[k], "镜像、项目身份或目标服务声明已变化，请重新准备"
        )
    return candidate


def validate(a, h, target):
    with Endpoint(a, h) as fs:
        p = Project(a, fs, release=True)
        _validate(p, _active(p), target)


def _guard(p, live, body, ref):
    """Block all further writes if another actor changed the project or the daemon."""
    expected = deepcopy(live["model"])
    expected["services"][p.service]["image"] = ref
    _require(
        p.engine() == live["engine"]
        and p.input_digest() == live["inputs"]
        and p.body() == body
        and p.model() == expected,
        "引擎或配置发生外部变化，停止改写",
    )
    c, others = p.containers(strict=True)
    _require(others == live["others"], "其他容器状态或启动时间已变化")
    return c


def _origin(container):
    return (container["Id"], container["Image"], container["State"]["StartedAt"])


def _up(p, live, raw, target, note, verify):
    prior = _guard(p, live, raw, target["image"])
    _require(_origin(prior) == live["origin"], "服务容器发生外部变化")
    note("仅重建 " + p.service + "，禁用依赖启动、构建和额外拉取")
    _run(
        p.fs,
        p.command()
        + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", p.service],
        "重建单服务",
        timeout=180,
        limit=4096,
    )
    deadline = time.monotonic() + p.a["timeout"]
    while True:
        c, _ = p.containers(strict=True)
        _require(
            c["Image"] == target["imageId"] and c["Config"]["Image"] == target["image"],
            "实际运行镜像与计划不符",
        )
        if "observed" not in live:
            live["observed"] = _origin(c)
        _require(c.get("RestartCount", 0) == 0, "新容器发生异常重启")
        if _state(c) == "running":
            break
        if time.monotonic() >= deadline or c["State"]["Status"] not in (
            "created",
            "running",
        ):
            raise ValueError("容器未能就绪")
        time.sleep(0.5)
    verify(target["version"])
    after = _active(p)
    _require(
        after["container"]["Id"] == c["Id"]
        and after["container"]["State"]["StartedAt"] == c["State"]["StartedAt"]
        and after["ref"] == target["image"]
        and after["image"]["Id"] == target["imageId"],
        "就绪检查期间目标已变化",
    )
    _guard(p, live, raw, target["image"])
    note("已验证目标镜像 " + target["sha"][:12] + "；其他容器 ID、状态和启动时间未变")


def switch(a, h, old, new, key, note, verify):
    try:
        with Endpoint(a, h) as fs:
            p = Project(a, fs, release=True)
            live = _active(p)
            _require(
                live["ref"] == old["image"]
                and live["image"]["Id"] == old["imageId"]
                and live["engine"] == old["identity"],
                "原服务与回退基线不符",
            )
            _validate(p, live, new)
            document = deepcopy(live["document"])
            document["services"][p.service]["image"] = new["image"]
            body = yaml.safe_dump(document, sort_keys=False).encode()
            note("已复核单服务变更范围，准备原子更新末位覆盖文件")
            _require(
                _active(p)["signature"] == live["signature"], "切换前项目发生外部变化"
            )
            try:
                live["origin"] = _origin(live["container"])
                p.write(live["raw"], body)
            except Exception as exc:
                raise DeployError(
                    "未能确认覆盖文件写入结果，请核实现场", "manual"
                ) from exc
            try:
                _up(p, live, body, new, note, verify)
            except SSH_ERRORS as exc:
                raise DeployError(
                    "切换时连接或文件操作异常，需核实现场", "manual"
                ) from exc
            except Exception as failure:
                # A failed up may leave either the original or the candidate container.
                # Refuse to repair unknown state, including a missing target.
                try:
                    c = _guard(p, live, body, new["image"])
                    _require(
                        _origin(c) == live.get("observed", live["origin"]),
                        "无法确认是否为本次切换产生的容器",
                    )
                    live["origin"] = _origin(c)
                    _require(
                        (
                            c["Id"] == live["container"]["Id"]
                            and c["Image"] == old["imageId"]
                        )
                        or (
                            c["Image"] == new["imageId"]
                            and c["Config"]["Image"] == new["image"]
                        ),
                        "无法确认现场容器",
                    )
                    _require(
                        p.image(old["image"])["Id"] == old["imageId"], "旧镜像已变更"
                    )
                    note("新版本未通过验证，按原摘要恢复指定服务")
                    p.write(body, live["raw"])
                    _up(p, live, live["raw"], old, note, verify)
                except Exception as exc:
                    note(
                        "恢复未通过 · "
                        + (
                            str(exc)
                            if isinstance(exc, (ValueError, RuntimeError))
                            else type(exc).__name__
                        )
                    )
                    raise DeployError(
                        "无法确认变更范围或恢复失败，请核实项目、容器和镜像", "manual"
                    ) from exc
                raise DeployError(
                    "发布失败，已恢复并复核旧镜像", "restored"
                ) from failure
    except DeployError:
        raise
    except (ValueError, *SSH_ERRORS) as exc:
        raise DeployError("切换前检查失败，未改写项目", "unchanged") from exc


def control(a, h, action):
    _require(
        a.get("control") and action in ("start", "stop", "restart"), "不允许该服务操作"
    )
    with Endpoint(a, h) as fs:
        p = Project(a, fs)
        c, _ = p.containers()
        _require(
            _state(c) == ("stopped" if action == "start" else "running"),
            "服务原状态不适用",
        )
        _run(
            fs, ["container", action, c["Id"]], "控制已登记容器", timeout=90, limit=4096
        )
        expected = "stopped" if action == "stop" else "running"
        until = time.monotonic() + a["timeout"]
        while True:
            current, _ = p.containers()
            _require(current["Id"] == c["Id"], "操作期间目标容器已被替换")
            if _state(current) == expected:
                return expected
            _require(time.monotonic() < until, "容器状态尚未达到预期")
            time.sleep(0.5)


def _clean_log(line):
    # Full URLs can contain credentials, signed paths and arbitrary query names.
    line = re.sub(
        r"(?i)\b[a-z][a-z0-9+.-]{0,31}://\S+|(?<!:)//\S+", "[地址已隐藏]", line
    )
    line = re.sub(r"\?[^\s]+", "?***", line)
    line = re.sub(r"(?i)\bbearer\s+\S+", "Bearer ***", line)
    line = re.sub(
        r"""(?i)(password|passwd|token|secret|authorization|api[_-]?key|cookie|pwd)["']?\s*[:=].*""",
        r"\1=***",
        line,
    )
    return line


def _read_logs(fs, container_id, tail, since):
    # Both the single-service console and project view use a verified full ID.
    _require(re.fullmatch("[a-f0-9]{64}", container_id), "请重新识别服务容器")
    args = ["container", "logs", "--timestamps", "--tail", str(tail)]
    if since:
        args += ["--since", str(since) + "s"]
    args.append(container_id)
    text = _run(fs, args, "读取容器日志（请确认日志驱动支持）", limit=256 * 1024)
    return "\n".join(_clean_log(line) for line in text.splitlines()[-tail:])


def logs(a, h, tail, since):
    _require(
        type(tail) is int
        and type(since) is int
        and 0 < tail <= 2000
        and 0 <= since <= 604800,
        "请限制行数和查询时间范围",
    )
    with Endpoint(a, h) as fs:
        p = Project(a, fs)
        c, _ = p.containers()
        return f"[{p.service} · {c['Id'][:12]}]\n" + _read_logs(
            fs, c["Id"], tail, since
        )
