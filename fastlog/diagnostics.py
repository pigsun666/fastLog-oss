"""On-demand, read-only evidence for a single registered deployment target."""

import json
import re
import sys
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from . import compose, delivery, engine_services, native, pydeps, retention, versions
from .engine_io import Endpoint
from .hosts import SSH_ERRORS
from .schema import lookup
from .storage import now

_FAILURES = (*SSH_ERRORS, ValueError, RuntimeError)
_PYTHON = """
import importlib.util,json,pathlib,platform,sys,sysconfig,zipfile
info=dict(version=list(sys.version_info[:3]),cpython=sys.implementation.name=='cpython',
          arch=platform.machine(),venv=importlib.util.find_spec('venv') is not None,
          ensurepip=False,install=False)
try:
    import ensurepip
    version=ensurepip.version()
    info['ensurepip']=bool(version)
    roots=[pathlib.Path(ensurepip.__file__).parent/'_bundled']
    wheel_dir=sysconfig.get_config_var('WHEEL_PKG_DIR')
    if wheel_dir: roots.append(pathlib.Path(wheel_dir))
    wheel=next(f for root in roots for f in root.glob('pip-*.whl')
               if f.name.startswith('pip-'+version+'-'))
    with zipfile.ZipFile(wheel) as z:
        info['install']='pip/__main__.py' in z.namelist() and info['venv']
except (ImportError,AttributeError,OSError,ValueError,StopIteration,zipfile.BadZipFile):
    pass
print(json.dumps(info))
"""


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=256)
    host: str
    account: str
    app: str | None = None


def _run(fs, args):
    """Never return raw command output to the caller's browser."""
    try:
        code, text = fs.command(args, timeout=8)
        if code == 0:
            return text.strip()
    except _FAILURES:
        pass
    return None


_CHECKS = {
    "connection": ("主机连接", "核对主机指纹、账号和网络后复检"),
    "files": ("文件访问", "检查 SFTP 子系统和日志目录的读取权限"),
    "python": ("Python 解释器", "使用 CPython 3.10 或更新版本并核对登记路径"),
    "arch": ("Python 架构", "选择与目标架构匹配的 wheel"),
    "venv": ("venv", "由维护者补齐目标解释器对应的 venv 组件"),
    "ensurepip": (
        "ensurepip",
        "标准库模式可继续。有依赖时请换用包含 ensurepip 的解释器",
    ),
    "install": ("依赖安装条件", "核对 venv 和配套的 pip wheel，再执行依赖预检"),
    "systemd": ("系统级 systemd", "核对系统服务管理器与账号读取权限"),
    "user": ("用户级 systemd", "核对非 root 账号的用户总线和登录会话"),
    "linger": ("退出后常驻", "请管理员核对该账号的 Linger 设置，检测不会修改它"),
    "docker": ("Docker 引擎", "核对引擎运行状态与该账号的套接字权限"),
    "compose": ("Compose V2", "请管理员核对 Docker Compose V2 插件"),
    "project": ("项目读取", "选择已登记的 Compose 应用并核对项目、服务及文件权限"),
    "config": ("配置展开", "检查项目文件顺序、环境文件及变量来源"),
    "hash": ("服务配置摘要", "使用支持 config --hash 的 Compose 插件"),
}


def _python(fs, a, put):
    path = (a.get("delivery") or {}).get("python")
    if not path:
        path = "python3" if fs.remote else sys.executable
    body = _run(fs, [path, "-I", "-S", "-B", "-c", _PYTHON])
    try:
        info = json.loads(body or "")
        ver = info["version"]
        if not (
            isinstance(ver, list)
            and len(ver) == 3
            and all(type(n) is int and 0 <= n <= 999 for n in ver)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        put("python", "missing", "解释器不可用，无法确认版本")
        return
    ok = info.get("cpython") is True and ver >= [3, 10, 0]
    put(
        "python",
        "ok" if ok else "missing",
        ("CPython " if info.get("cpython") else "非 CPython ")
        + ".".join(map(str, ver)),
    )
    arch = info.get("arch")
    if isinstance(arch, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,24}", arch):
        put("arch", "ok", arch)
    for key in ("venv", "ensurepip"):
        if type(info.get(key)) is bool:
            put(
                key,
                "ok" if info[key] else "missing",
                "可用" if info[key] else "未检出可用组件",
            )
    ready = ok and all(info.get(k) is True for k in ("venv", "ensurepip", "install"))
    put(
        "install",
        "ok" if ready else "missing",
        "检查到安装组件，未安装依赖或测试写入" if ready else "暂不能准备带依赖的版本",
    )


def _linux(fs, a, put):
    query = ["show", "--property=Version", "--value"]
    system = _run(fs, ["systemctl", *query])
    put(
        "systemd",
        "ok" if system else "missing",
        "可读取系统管理器" if system else "系统管理器不可用",
    )
    uid = _run(fs, ["id", "-u"])
    if not uid or not re.fullmatch("[1-9][0-9]{0,9}", uid):
        put("user", "missing", "需要非 root 的用户会话")
        return
    linger = _run(fs, ["loginctl", "show-user", uid, "--property=Linger", "--value"])
    if linger in {"yes", "no"}:
        put(
            "linger",
            "ok" if linger == "yes" else "missing",
            "已启用 Linger" if linger == "yes" else "退出登录后用户服务可能停止",
        )
    who = (
        a
        if engine_services.user_scope(a)
        else {"runtime": {"kind": "systemd", "scope": "user", "uid": int(uid)}}
    )
    try:
        prefix = engine_services.systemctl(who, fs)
        bus = _run(fs, [*prefix, *query])
    except _FAILURES:
        bus = None
    put(
        "user",
        "ok" if bus else "missing",
        "用户总线可读，UID " + uid if bus else "用户总线不可用或绑定 UID 不符",
    )
    runtime = a.get("runtime") or {}
    if runtime.get("kind") != "systemd" and a.get("mode") != "systemd":
        return
    if engine_services.user_scope(a) and not bus:
        return
    unit = engine_services.unit(
        {"mode": "systemd", "unit": runtime.get("unit") or a.get("unit")}
    )
    cmd = prefix if engine_services.user_scope(a) else ["systemctl"]
    data = _run(fs, [*cmd, "show", "--property=Id,LoadState,UnitFileState", "--", unit])
    fields = dict(row.split("=", 1) for row in (data or "").splitlines() if "=" in row)
    found = fields.get("Id") == unit and fields.get("LoadState") == "loaded"
    put(
        "unit",
        "ok" if found else "missing",
        "登记作用域内已加载" if found else "未匹配登记单元",
    )
    if found:
        enabled = fields.get("UnitFileState") == "enabled"
        put(
            "enabled",
            "ok" if enabled else "missing",
            "已启用" if enabled else "未确认永久启用",
        )


def _docker(fs, a, put):
    prefix = compose.docker(fs)
    engine = _run(fs, [*prefix, "version", "--format", "{{.Server.Version}}"])
    plugin = _run(fs, [*prefix, "compose", "version", "--short"])
    for key, value, pattern in (
        ("docker", engine, r"\d+\.\d+(?:\.\d+)?"),
        ("compose", plugin, r"v?(?:[2-9]|[1-9]\d+)\.\d+(?:\.\d+)?"),
    ):
        known = re.fullmatch("(" + pattern + r")(?:[-+][a-zA-Z0-9.-]+)?", value or "")
        put(
            key,
            "ok" if known else "missing",
            known[1] if known else "无法确认版本或访问权限",
        )
    if a.get("mode") != "compose":
        return
    try:
        project = compose.Project(a, fs)
        args = [*prefix, *project.command(optional=True), "config"]
    except _FAILURES:
        put("project", "missing", "无法读取登记项目文件")
        return
    services = _run(fs, [*args, "--services"])
    found = project.service in (services or "").splitlines()
    put(
        "project",
        "ok" if found else "missing",
        "已匹配登记服务" if found else "未匹配登记服务",
    )
    valid = _run(fs, [*args, "--quiet"]) is not None
    put(
        "config",
        "ok" if valid else "missing",
        "展开校验通过，未保存环境值" if valid else "无法展开配置",
    )
    if found and valid:
        digest = _run(fs, [*args, "--hash", project.service])
        hashed = re.fullmatch(
            re.escape(project.service) + r"\s+[a-f0-9]{64}", digest or ""
        )
        put(
            "hash",
            "ok" if hashed else "missing",
            "可读取服务摘要" if hashed else "无法核对服务摘要",
        )


def diagnose(doc, selection):
    h = lookup(doc["hosts"], selection.host)
    a = (
        lookup(doc["apps"], selection.app)
        if selection.app
        else {"host": h["id"], "account": selection.account}
    )
    if selection.account not in h["accounts"] or (a["host"], a["account"]) != (
        h["id"],
        selection.account,
    ):
        raise ValueError("请选择该主机、账号上已登记的应用")
    checks = dict(_CHECKS)
    if (a.get("runtime") or {}).get("kind") == "systemd" or a.get("mode") == "systemd":
        checks.update(
            unit=("登记单元", "核对服务名称、UID 与登记作用域"),
            enabled=("单元启用状态", "由维护者确认单元的开机启动策略"),
        )
    results = {}

    def put(key, status, detail, advice=None):
        name, hint = checks[key]
        results[key] = dict(
            key=key,
            name=name,
            status=status,
            detail=detail,
            advice=advice if advice is not None else ("" if status == "ok" else hint),
        )

    for key in checks:
        put(key, "unknown", "尚未取得可验证的结果")
    try:
        delivery.require_docker(doc, h)
        authorized = True
    except ValueError:
        authorized = False
        for key in ("docker", "compose", "project", "config", "hash"):
            put(
                key,
                "denied",
                "未调用 Docker",
                "需管理员分别确认全局和主机的 Docker 授权",
            )
    try:
        with Endpoint(a, h) as fs:
            put("connection", "ok", "SSH 已连接" if fs.remote else "本机运行账号")
            if fs.remote:
                try:
                    fs.ftp.normalize(".")
                    put("files", "ok", "SFTP 可访问，具体日志按目录单独验证")
                except _FAILURES:
                    put("files", "missing", "SFTP 暂不可用")
            else:
                put("files", "unknown", "文件权限按应用日志目录单独验证")
            _python(fs, a, put)
            if h["os"] == "Linux":
                try:
                    _linux(fs, a, put)
                except _FAILURES:
                    # A bad unit cannot invalidate independent engine checks.
                    pass
            if authorized and h["os"] in {"Linux", "macOS"}:
                _docker(fs, a, put)
    except _FAILURES:
        if results["connection"]["status"] != "ok":
            put("connection", "missing", "无法建立已登记连接")
    stamp = datetime.now(timezone.utc).replace(microsecond=0)
    return dict(
        host=h["id"],
        account=selection.account,
        app=selection.app,
        os=h["os"],
        checkedAt=stamp.isoformat(),
        expiresAt=(stamp + timedelta(minutes=15)).isoformat(),
        items=list(results.values()),
    )


# Read only the selected deployment's releases and wheel cache. Never run the
# app, its status script or its virtualenv. Do not descend through a redirect.
_USAGE = r"""
import json,os,pathlib,re,stat,sys
root=pathlib.Path(sys.argv[1])
seen=set()
budget=100000
def total(path,depth=0):
    global budget
    budget-=1
    if budget<0 or depth>60: raise ValueError
    st=path.lstat()
    if stat.S_ISLNK(st.st_mode): return 0
    if stat.S_ISREG(st.st_mode):
        key=st.st_dev,st.st_ino
        if key in seen: return 0
        seen.add(key)
        return st.st_size
    if not stat.S_ISDIR(st.st_mode) or os.path.ismount(path): raise ValueError
    return sum(total(child,depth+1) for child in path.iterdir())
rows=[]
for kind,subdir,pattern in [('release','releases',r'r-[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}'),
                            ('wheel','cache/wheels',r'[a-f0-9]{64}|\.pending-r-[a-zA-Z0-9_.-]{1,100}')]:
    base=root/subdir
    try:
        if base.resolve()!=base or os.path.ismount(base): raise ValueError
        if kind=='wheel' and not base.exists(): continue
        for p in base.iterdir():
            if len(rows)>=500 or budget<=0: raise ValueError
            if not re.fullmatch(pattern,p.name) or p.is_symlink() or not p.is_dir():
                rows.append([kind,'',None])
                continue
            try: size=total(p)
            except (OSError,ValueError): size=None
            rows.append([kind,p.name,size])
    except (OSError,ValueError,RuntimeError):
        rows.append([kind,'',None])
print(json.dumps(rows))
"""


def _python_storage(queue, a, h, fs, add):
    root = native._root(a, fs)
    try:
        current = native._link(fs, root).name
    except _FAILURES:
        current = ""
        add(
            "release",
            "当前版本",
            None,
            "unknown",
            "无法确认 current 指向，所有版本暂不可清理",
        )
    with queue.lock:
        owned, protected = versions.eligible(queue, a, h)
        pending, last = queue.stages.records(a, h)
        manual = queue.summary(a, h)[1]
        failed = {
            "r-" + t["id"]
            for t in queue.tasks.values()
            if t.get("app") == a["id"] and t["status"] in {"failed", "interrupted"}
        }
    candidate = pending["_destination"]["release"] if pending else None
    previous = last["_baseline"]["release"] if last else None
    code, out = pydeps.host_python(
        a, fs, _USAGE, str(root), timeout=20, limit=128 * 1024
    )
    rows = json.loads(out)
    if code or not isinstance(rows, list) or len(rows) > 502:
        raise ValueError
    for kind, name, size in rows:
        if not isinstance(name, str) or not (
            size is None or type(size) is int and 0 <= size < 2**63
        ):
            raise ValueError
        if kind == "wheel" and re.fullmatch(
            r"[a-f0-9]{64}|\.pending-r-[a-zA-Z0-9_.-]{1,100}", name
        ):
            label = "下载残留" if name.startswith(".pending-") else "共享 wheel 缓存"
            add(
                "wheel",
                label + " " + name[:12],
                size,
                "listed",
                "可能被多个版本共用，仅列出，不自动删除",
            )
        elif kind == "release" and native.RELEASE.fullmatch(name):
            ref = owned.get(name)
            label = name + (" · " + ref["version"] if ref else "")
            if name == current:
                add(kind, label, size, "protected", "当前运行入口")
            elif name == previous:
                add(kind, label, size, "protected", "上一版，保留用于回退")
            elif name == candidate:
                add(kind, label, size, "protected", "有效候选，等待切换或放弃")
            elif manual or not current or name in protected:
                add(
                    kind,
                    label,
                    size,
                    "protected",
                    "待核实、仍在保留范围或被发布预览引用",
                )
            elif not ref:
                add(
                    kind,
                    label,
                    size,
                    "listed",
                    "失败残留，仅列出" if name in failed else "缺少可验证归属，仅列出",
                )
            else:
                add(
                    kind,
                    label,
                    size,
                    "listed",
                    "旧版本，需在版本清理中核对运行身份及清单后单独预览",
                )
        else:
            add(
                "unknown",
                "未核实的目录",
                None,
                "unknown",
                "链接、非受管目录或已超出统计上限，不遍历、不清理",
            )


def _image_storage(queue, a, h, fs, add):
    prefix = compose.docker(fs)
    refs = {}
    if a["mode"] == "compose":
        item, _ = compose.Project(a, fs).containers()
        current = item["Image"]
        with queue.lock:
            pending, last = queue.stages.records(a, h)
            if last:
                refs[last["_baseline"]["imageId"]] = "上一版"
            if pending:
                refs[pending["_destination"]["imageId"]] = "有效候选"
            for plan in queue.plans.values():
                if plan["app"] == a["id"] and not plan["task"]:
                    for k in ("old", "new"):
                        image = (plan.get(k) or {}).get("imageId")
                        if image:
                            refs.setdefault(image, "发布预览")
    else:
        cid, _ = delivery.container(a, fs)
        current = _run(
            fs, [*prefix, "container", "inspect", "--format", "{{.Image}}", cid]
        )
    if not isinstance(current, str) or not re.fullmatch(compose.DIGEST, current):
        raise ValueError
    layers = set()
    refs.pop(current, None)
    for image, reason in {current: "当前容器", **refs}.items():
        if not isinstance(image, str) or not re.fullmatch(compose.DIGEST, image):
            raise ValueError
        fmt = "{{.Id}} {{.Size}} {{json .RootFS.Layers}}"
        body = _run(fs, [*prefix, "image", "inspect", "--format", fmt, image])
        size = None
        try:
            ident, amount, raw = (body or "").split(maxsplit=2)
            keys = json.loads(raw)
            if (
                ident != image
                or not re.fullmatch(r"\d{1,18}", amount)
                or not isinstance(keys, list)
                or not keys
                or not all(
                    isinstance(k, str) and re.fullmatch(compose.DIGEST, k) for k in keys
                )
            ):
                raise ValueError
            if layers.isdisjoint(keys):
                size = int(amount)
            layers.update(keys)
        except (TypeError, ValueError, RecursionError):
            pass
        add(
            "image",
            "镜像 " + image[:19],
            size,
            "protected",
            reason
            + "，仅列出。"
            + (
                "含镜像层的逻辑大小"
                if size is not None
                else "含共享层或无法确认独占大小，不重复计入"
            ),
        )
    add(
        "layer",
        "共享镜像层",
        None,
        "listed",
        "共享层已包含在镜像逻辑大小中，不单独累加或清理",
    )


def storage(queue, app):
    items = []
    with queue.lock:
        doc = queue.cfg.current()
        a = lookup(doc["apps"], app) if app else None
        h = lookup(doc["hosts"], a["host"]) if a else None
        estimate = retention.cleanup(queue, False, doc["settings"], inventory=items)

    def add(kind, name, size, status, reason):
        items.append(
            dict(
                kind=kind, name=name, app=app, bytes=size, status=status, reason=reason
            )
        )

    if a and a["mode"] in {"python", "docker", "compose"}:
        python = a["mode"] == "python"
        try:
            if not python:
                delivery.require_docker(doc, h)
            with Endpoint(a, h) as fs:
                fn = _python_storage if python else _image_storage
                fn(queue, a, h, fs, add)
        except (*_FAILURES, KeyError, TypeError):
            add(
                "release" if python else "image",
                "版本与缓存" if python else "容器镜像",
                None,
                "unknown",
                "无法核实登记目标、读取权限或引擎授权，未计入大小",
            )
    if queue.cfg.current() is not doc:
        raise HTTPException(409, "配置已变更，请重新统计")
    return dict(
        checkedAt=now(),
        bytes=sum(i["bytes"] for i in items if i["bytes"] is not None),
        reclaimable=estimate["bytes"],
        unknown=sum(i["bytes"] is None for i in items),
        items=items,
    )


def router(cfg, queue, admin_only):
    r = APIRouter(prefix="/api", dependencies=[Depends(admin_only)])

    @r.post("/diagnostics")
    def check(selection: Selection):
        doc = cfg.current()
        report = diagnose(doc, selection)
        if cfg.current() is not doc:
            raise HTTPException(409, "配置已变更，请重新检测")
        return report

    @r.get("/storage")
    def inventory(app: str = ""):
        return storage(queue, app)

    return r
