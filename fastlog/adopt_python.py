"""Adopt one explicitly selected Python service without changing the old tree."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import time
import zipfile

import psutil

from . import monitor, native, pydeps
from .engine import DeployError
from .engine_archive import relative
from .engine_io import Endpoint, digest
from .engine_services import systemctl, unit
from .hosts import SSH_ERRORS

# Only the PID returned by the approved service manager is examined. Neither
# arguments, environment variables nor arbitrary script output are returned.
_LINUX_PROCESS = r"""
import hashlib,json,os,pathlib,sys
pid,folder,entry,port,argument=sys.argv[1:]
p=pathlib.Path('/proc')/pid
if p.stat().st_uid!=os.geteuid():sys.exit(1)
cwd=pathlib.Path(folder)
if (p/'cwd').resolve()!=cwd:sys.exit(1)
args=[os.fsdecode(x) for x in (p/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')]
while len(args)>1 and args[1] in ('-B','-I','-s','-u','-S','-E'):del args[1]
if len(args)<2 or (cwd/args[1]).resolve()!=cwd/entry:sys.exit(1)
if args[2:]!=([port] if argument=='1' else []):sys.exit(1)
def fingerprint(path):
    sha=hashlib.sha256()
    with open(path,'rb') as f:
        for block in iter(lambda:f.read(262144),b''):sha.update(block)
    return sha.digest()
if fingerprint(p/'exe')!=fingerprint(sys.executable):sys.exit(1)
owned=set()
for fd in (p/'fd').iterdir():
    try:owned.add(os.readlink(fd))
    except FileNotFoundError:pass
found=False
for family in ['tcp','tcp6']:
    sockets=p/'net'/family
    if not sockets.exists():continue
    for line in sockets.read_text().splitlines()[1:]:
        row=line.split()
        if row[3]=='0A' and int(row[1].split(':')[1],16)==int(port):
            if 'socket:['+row[9]+']' not in owned:sys.exit(1)
            found=True
if not found:sys.exit(1)
ticks=int((p/'stat').read_text().rsplit(')',1)[1].split()[19])
boot=int(next(x.split()[1] for x in pathlib.Path('/proc/stat').read_text().splitlines() if x.startswith('btime ')))
print(json.dumps(dict(started=boot+ticks/os.sysconf('SC_CLK_TCK'))))
"""

_START = """
import os,pathlib,subprocess,sys,venv
entry,port,mode=sys.argv[1:]
venv.EnvBuilder(with_pip=mode=='pip_locked',symlinks=False).create('/trial/.venv')
python='/trial/.venv/bin/python'
if mode=='pip_locked':
    base=[python,'-I','-B','-m','pip','--isolated','--no-cache-dir','--disable-pip-version-check','--no-input']
    subprocess.run(base+['install','--no-index','--only-binary=:all:','--require-hashes',
                         '--no-deps','--find-links','wheels','-r','requirements.lock'],check=True)
    subprocess.run(base+['check'],check=True)
os.execv(python,[python,'-I','-B',entry]+([port] if port else []))
"""

_DATA = {
    "uploads",
    "data",
    "media",
    "migration",
    "migrations",
    "alembic",
    "celerybeat-schedule",
}
_SKIP = {
    "venv",
    "__pycache__",
    "node_modules",
    "wheels",
    "logs",
    "dist",
    "build",
    "cache",
}
_SECRET = re.compile(
    r"(^|[/_.-])(config|secrets?|credentials?|settings|private|passwords?)([/_.-]|$)",
    re.I,
)
MAX_SOURCE = 64 * 1024**2
MAX_TOTAL = 95 * 1024**2


class _MissingInputs(ValueError):
    """The project may still be saved for observation."""


def _scope(s, fs):
    if s.get("scope") != "user":
        return {}
    code, out = fs.command(["id", "-u"], timeout=5)
    if code or not out.strip().isdigit() or int(out) == 0:
        raise ValueError("用户单元需要非 root 服务账号")
    return dict(scope="user", uid=int(out))


def unit_directory(spec, h):
    """Return one unit's declared path. The caller must authorize it before reading."""
    name = unit({"unit": spec["unit"], "mode": "systemd"})
    with Endpoint(spec, h) as fs:
        owner = {"runtime": dict(kind="systemd", unit=name, **_scope(spec, fs))}
        code, out = fs.command(
            systemctl(owner, fs)
            + ["show", "--property=WorkingDirectory", "--value", "--", name],
            timeout=10,
        )
        value = out.strip()
        p = fs.Path(value)
        if (
            code
            or not p.is_absolute()
            or len(p.parts) < 3
            or ".." in p.parts
            or any(ord(c) < 32 for c in value)
        ):
            raise ValueError("无法从单元确认独立工作目录，请手动指定")
        return value


def discover(spec, h):
    s = dict(spec)
    candidates = []
    with Endpoint(s, h) as fs:
        directory = fs.Path(s["directory"])
        fs.canonical(directory)
        key = s.get("entry")
        if key and (relative(key) != key or key.startswith("-")):
            raise ValueError("请指定规范的入口相对路径")
        if not key or not fs.info(directory / key):
            choices = [
                n for n in ("server.py", "app.py", "main.py") if fs.info(directory / n)
            ]
            if len(choices) == 1:
                s["entry"] = choices[0]
            else:
                candidates.extend(
                    dict(name="Python 入口", value=x, source="来自文件")
                    for x in choices
                )
                if not choices:
                    candidates.append(
                        dict(
                            name="项目入口",
                            value="请指定可复现的 Python 脚本",
                            source="待确认",
                        )
                    )
        if not s.get("python"):
            candidates.append(
                dict(
                    name="Python 解释器",
                    value="请提供受信任的绝对解释器路径",
                    source="待确认",
                )
            )
        if not s.get("release") and fs.info(directory / "VERSION"):
            raw, _ = _read(fs, directory / "VERSION", 256)
            if re.fullmatch(rb"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,127}", raw.strip()):
                s["release"] = raw.strip().decode()
    if candidates:
        s["_candidates"] = candidates
    return s


def _interpreter(s, fs):
    """Do not infer an executable from code found in the source tree."""
    p = fs.Path(s["python"])
    if (
        not p.is_absolute()
        or ".." in p.parts
        or not re.fullmatch(r"python(?:3(?:\.\d+)?)?[td]?", p.name)
    ):
        raise ValueError("请指定受信任的 Python 解释器绝对路径")
    resolved = (
        fs.Path(fs.ftp.normalize(str(p))) if fs.remote else p.resolve(strict=True)
    )
    attr = fs.canonical(resolved)
    if (
        not stat.S_ISREG(attr.st_mode)
        or not attr.st_mode & 0o111
        or attr.st_mode & 0o002
        or resolved.is_relative_to(fs.Path(s["directory"]))
    ):
        raise ValueError("解释器必须是源码目录之外的受信任程序")
    with fs.read(resolved) as stream:
        magic = stream.read(4)
    if magic not in {
        b"\x7fELF",
        b"\xcf\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xca\xfe\xba\xbe",
        b"\xca\xfe\xba\xbf",
    }:
        raise ValueError("解释器不得是脚本或未识别的启动包装器")
    return str(resolved)


def _app(s, fs):
    rt = dict(kind="shell", scripts=s.get("managedScripts", ""))
    if s.get("managedUnit"):
        rt = dict(
            kind="systemd", unit=unit(dict(mode="systemd", unit=s["managedUnit"]))
        )
        rt.update(_scope(s, fs))
    return dict(
        id=s["id"],
        name=s["name"],
        env=s["env"],
        host=s["host"],
        account=s["account"],
        mode="python",
        path=s["root"],
        runtime=rt,
        unit=rt.get("unit", ""),
        sudo=False,
        publish=False,
        control=False,
        monitor=True,
        logs=s.get("logs", []),
        ext="zip",
        probe="http",
        port=s["port"],
        health=monitor._path(s["health"]),
        timeout=s.get("timeout", 60),
        version=monitor._path(s["version"]) if s.get("version") else "",
        delivery=dict(
            kind="python_source",
            root=s["root"],
            python=_interpreter(s, fs),
            project_dir=".",
            dependencies=dict(
                strategy=s["strategy"],
                lock="requirements.lock",
                source="wheelhouse" if s.get("wheel_dir") else "offline",
                wheel_dir=s.get("wheel_dir", ""),
            ),
        ),
    )


def _read(fs, path, room):
    attr = fs.canonical(path)
    if not attr or not stat.S_ISREG(attr.st_mode) or attr.st_size > room:
        raise ValueError("接入文件超出限制或不是常规文件")
    with fs.read(path) as stream:
        data = stream.read(attr.st_size + 1)
    if len(data) != attr.st_size:
        raise ValueError("识别期间项目文件发生变化")
    return data, attr.st_mtime


def _collect(s, fs, app, env):
    """Allowlist code, VERSION, a rebuilt lock and only the approved wheels."""
    old = fs.Path(s["directory"])
    root = fs.Path(s["root"])
    if not stat.S_ISDIR(fs.canonical(old).st_mode) or len(old.parts) < 3:
        raise ValueError("请指定独立的项目目录")
    if s["root"] and (
        not root.is_absolute()
        or ".." in root.parts
        or len(root.parts) < 3
        or root.is_relative_to(old)
        or old.is_relative_to(root)
    ):
        raise ValueError("受管目录必须是独立的绝对路径，并与原项目分离")
    entry = relative(s["entry"])
    if not entry.endswith(".py") or entry != s["entry"] or entry.startswith("-"):
        raise ValueError("请指定项目内的 Python 脚本入口")
    if s["strategy"] not in ("stdlib", "pip_locked"):
        raise ValueError("请提供标准库项目或完整的哈希锁清单")
    stack = [old]
    selected = {}
    blocked = []
    count = total = skipped = latest = 0
    declares_deps = False
    while stack:
        folder = stack.pop()
        names = (
            (item.filename for item in fs.ftp.listdir_iter(str(folder)))
            if fs.remote
            else (p.name for p in folder.iterdir())
        )
        for name in names:
            count += 1
            if (
                count > 5000
                or not name
                or "/" in name
                or "\\" in name
                or name in (".", "..")
            ):
                raise ValueError("来源目录条目过多或包含异常路径，请选择精简的源码目录")
            lower = name.lower()
            if lower in _DATA or lower.endswith((".sqlite", ".sqlite3", ".db")):
                if not blocked:
                    blocked.append(
                        "检测到数据库、持久数据或迁移目录，需要先独立核实停写和恢复方案"
                    )
                skipped += 1
                continue
            if lower.startswith(".") or lower in _SKIP or _SECRET.search(lower):
                skipped += 1
                continue
            path = folder / name
            key = relative(path.relative_to(old).as_posix())
            if lower in (
                "pyproject.toml",
                "requirements.txt",
                "uv.lock",
                "pipfile",
                "poetry.lock",
            ):
                declares_deps = True
            attr = fs.info(path)
            if stat.S_ISDIR(attr.st_mode):
                fs.canonical(path)
                stack.append(path)
            elif key.endswith(".py") or key in ("VERSION", "requirements.lock"):
                data, mtime = _read(fs, path, MAX_SOURCE - total)
                total += len(data)
                latest = max(latest, mtime)
                selected[key] = data
            else:
                skipped += 1
    if entry not in selected:
        raise ValueError("入口未在允许的源码文件中找到，不能加载配置或凭据文件")
    if declares_deps and "requirements.lock" not in selected:
        raise _MissingInputs("发现依赖声明，请先提供经审核的 requirements.lock")
    raw = selected.get("requirements.lock", b"")
    try:
        packages, clean = pydeps.locked(raw, s["strategy"], env)
    except ValueError as exc:
        raise _MissingInputs(str(exc)) from None
    selected["requirements.lock"] = clean if packages else b""
    if packages:
        target = pydeps._target(app, fs, old, packages)
        if not target["pip"]:
            raise _MissingInputs("目标缺少 ensurepip，不能核验独立环境")
        wheel_dir = fs.Path(s["wheel_dir"]) if s.get("wheel_dir") else old / "wheels"
        report = dict(packages=[dict(name=k, version=v) for k, v in packages.items()])
        files = pydeps._verify_directory(
            fs, wheel_dir, report, clean, target["tags"], False
        )
        for name, sha in files.values():
            data, _ = _read(fs, wheel_dir / name, MAX_TOTAL - total)
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError("wheel 在核对后发生变化")
            selected["wheels/" + name] = data
            total += len(data)
    metadata = dict(
        files=len(selected),
        bytes=total,
        excluded=skipped,
        modified=latest,
        sourceSha=native._fingerprint(
            {k: hashlib.sha256(v).hexdigest() for k, v in selected.items()}
        ),
        lockSha=hashlib.sha256(raw).hexdigest(),
        packageCount=len(packages),
        declared=selected.get("VERSION", b"").strip() == s["release"].encode(),
        blockers=blocked,
    )
    return selected, metadata


def _archive(s, fs, app, report, ctx):
    env = pydeps.probe(app, fs)
    selected, meta = _collect(s, fs, app, env)
    if (
        meta["sourceSha"] != report["sourceSha"]
        or meta["lockSha"] != report["lockSha"]
        or native._fingerprint(env) != report["interpreter"]
    ):
        raise ValueError("源码、锁清单或解释器发生变化，请重新识别和试运行")
    archive = ctx.work / "source.zip"
    with zipfile.ZipFile(archive, "x") as z:
        for name, data in sorted(selected.items()):
            if ctx.cancelled():
                raise ValueError("接入任务已取消")
            z.writestr(zipfile.ZipInfo(name), data)
    return archive, env


# On macOS the chosen Python may be a launcher. Ask that same approved
# interpreter to identify its own framework image, never the target project.
_MAC_FRAMEWORK_IMAGE = """
import os, pathlib, subprocess, sys
image = pathlib.Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
if not image.is_file():
    sys.exit(1)
running = subprocess.check_output(
    ["/bin/ps", "-ww", "-p", str(os.getpid()), "-o", "comm="], text=True
).strip()
if not os.path.isabs(running) or not image.samefile(running):
    sys.exit(1)
print(image.resolve())
"""


def _same_interpreter(app, fs, executable):
    selected = app["delivery"]["python"]
    with open(executable, "rb") as left, open(selected, "rb") as right:
        if digest(left) == digest(right):
            return True
    if sys.platform != "darwin" or fs.remote:
        return False
    code, path = pydeps.host_python(app, fs, _MAC_FRAMEWORK_IMAGE)
    image = path.strip()
    return not code and os.path.isabs(image) and os.path.samefile(image, executable)


def _process(s, app, fs, pid, folder):
    if pid <= 1:
        raise ValueError("旧服务未运行")
    if fs.remote or os.path.exists("/proc/self/cmdline"):
        code, out = pydeps.host_python(
            app,
            fs,
            _LINUX_PROCESS,
            str(pid),
            str(folder),
            s["entry"],
            str(s["port"]),
            "1" if s.get("passPort") else "0",
        )
        if code:
            raise ValueError("进程、解释器、工作目录或监听端口归属不符")
        return json.loads(out)["started"]
    try:
        p = psutil.Process(pid)
        args = p.cmdline()[1:]
        while args and args[0] in {"-B", "-I", "-s", "-u", "-S", "-E"}:
            args.pop(0)
        if (
            p.uids().effective != os.geteuid()
            or p.cwd() != str(folder)
            or not args
            or (folder / args[0]).resolve() != folder / s["entry"]
            or args[1:] != ([str(s["port"])] if s.get("passPort") else [])
            or not any(
                c.status == psutil.CONN_LISTEN and c.laddr.port == s["port"]
                for c in p.net_connections(kind="tcp")
            )
        ):
            raise ValueError("进程、工作目录或监听端口归属不符")
        if not _same_interpreter(app, fs, p.exe()) or not p.is_running():
            raise ValueError("运行解释器与选定 Python 不一致")
        return p.create_time()
    except (psutil.Error, OSError):
        raise ValueError("无法读取指定主进程的监听身份") from None


def _owner(s, app, managed):
    stem = "managed" if managed else ""
    name = s.get(stem + "Unit" if managed else "unit")
    directory = s.get(stem + "Scripts" if managed else "scripts")
    if bool(name) == bool(directory):
        raise ValueError("请为原服务和受管服务分别指定唯一、独立的启动入口")
    if name:
        name = unit(dict(mode="systemd", unit=name))
        if (s.get("scope") == "user") != (app["runtime"].get("scope") == "user"):
            raise ValueError("服务作用域和授权记录不一致，不能切换服务管理器")
        if name.casefold() in {
            "fastlog.service",
            "fastlog-oss.service",
            "fastlogoss.service",
        }:
            raise ValueError("不可使用 FastLog 自身单元")
        return {
            **app,
            "unit": name,
            "runtime": {**app["runtime"], "kind": "systemd", "unit": name},
        }
    return {**app, "runtime": dict(kind="shell", scripts=directory)}


def _service(s, fs, app, managed, expected=None):
    """Inspect fixed launch files before invoking an explicitly approved status."""
    owner = _owner(s, app, managed)
    rt = owner["runtime"]
    if rt["kind"] == "shell":
        scripts = native._scripts(owner, fs)
        source = fs.Path(s["directory"])
        if any(p.is_relative_to(source) for p in scripts.values()):
            raise ValueError("启停脚本应放在源码目录之外")
        helper = fs.Path(rt["scripts"]) / "supervise.py"
        if fs.info(helper):
            scripts["supervise"] = helper
        sig = native._fingerprint({k: fs.sha(v) for k, v in scripts.items()})
        if expected and sig != expected:
            raise ValueError("已登记脚本内容发生变化")
        if not s.get("allowStatus"):
            raise ValueError("未授权状态脚本，仅可静态检查与隔离试跑")
        code, out = fs.command([scripts["status"]], timeout=10)
        if code == 3:
            return dict(pid=0, enabled=False, signature=sig)
        match = re.fullmatch(
            r"PID ([1-9]\d{0,9})(?: [A-Za-z0-9_.+-]{1,128})?", out.strip()
        )
        if code or not match or int(match[1]) <= 1:
            raise ValueError("状态脚本须返回 PID 及可选的版本标识，停止时退出 3")
        return dict(pid=int(match[1]), enabled=False, signature=sig)
    code, out = fs.command(
        systemctl(owner, fs)
        + [
            "show",
            "--property=Id,LoadState,ActiveState,MainPID,FragmentPath,DropInPaths,UnitFileState,NeedDaemonReload",
            "--",
            rt["unit"],
        ],
        timeout=10,
    )
    props = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
    if (
        code
        or props.get("LoadState") != "loaded"
        or props.get("Id") != rt["unit"]
        or props.get("DropInPaths")
        or props.get("NeedDaemonReload") == "yes"
    ):
        raise ValueError("请使用无别名、无额外覆盖的独立 systemd 单元")
    if props.get("UnitFileState") not in {"enabled", "disabled"}:
        raise ValueError("无法核实或恢复单元开机状态")
    if not re.fullmatch(r"[0-9]{1,10}", props.get("MainPID", "")):
        raise ValueError("无法确认单元主进程状态")
    pid = int(props["MainPID"])
    state = props.get("ActiveState")
    if not (
        state == "active" and pid > 1 or state in {"inactive", "failed"} and pid == 0
    ):
        raise ValueError("无法确认单元主进程状态")
    # A manually started user service also dies on logout without linger.
    # Never change the host's login policy or reinterpret a disabled unit as enabled.
    if rt.get("scope") == "user" and (pid or props["UnitFileState"] == "enabled"):
        code, linger = fs.command(
            ["loginctl", "show-user", str(rt["uid"]), "--property=Linger", "--value"],
            timeout=10,
        )
        if code or linger.strip() != "yes":
            raise ValueError(
                "退出登录后服务可能停止，请让维护者检查用户常驻设置（linger）"
            )
    path = fs.Path(props.get("FragmentPath", ""))
    try:
        attr = fs.canonical(path)
        if not attr or not stat.S_ISREG(attr.st_mode):
            raise ValueError("单元文件无效")
        signature = fs.sha(path)
    except PermissionError:
        raise ValueError("无法读取系统服务文件，请核对运行账号的读取权限") from None
    sig = native._fingerprint([rt["unit"], rt.get("uid"), str(path), signature])
    if expected and expected != sig:
        raise ValueError("单元文件已发生变化")
    return dict(pid=pid, enabled=props["UnitFileState"] == "enabled", signature=sig)


def _pair(s, fs, app, expected=None):
    old = _owner(s, app, False)["runtime"]
    new = _owner(s, app, True)["runtime"]
    if old["kind"] != new["kind"] or old == new:
        raise ValueError("请选择同类的两个独立入口，不能共用脚本或单元")
    return tuple(
        _service(s, fs, app, bool(i), expected[i] if expected else None) for i in (0, 1)
    )


def _live(app, host, version):
    _, status, _ = monitor._probe(app, host, monitor.PROBE_TIMEOUT)
    if (
        not status
        or not 200 <= status < 300
        or not app["version"]
        or monitor.version(app, host) != version
    ):
        raise ValueError("原服务就绪检查或版本接口未能证实指定版本")


def inspect(spec, host):
    s = spec
    with Endpoint(s, host) as fs:
        app = _app(s, fs)
        env = pydeps.probe(app, fs)
        code, machine = pydeps.host_python(
            app, fs, native._IDENTITY, s["root"] or s["directory"]
        )
        if code or not re.fullmatch("[a-f0-9]{64}", machine.strip()):
            raise ValueError("未能核实目标主机身份")
        identity = "python:" + machine.strip()
        # The same source can otherwise be claimed through two SSH aliases
        # if each wizard proposes a different managed release directory.
        code, origin = pydeps.host_python(app, fs, native._IDENTITY, s["directory"])
        if code or not re.fullmatch("[a-f0-9]{64}", origin.strip()):
            raise ValueError("未能核实原项目身份")
        source_identity = "python:" + origin.strip()
        try:
            _, meta = _collect(s, fs, app, env)
        except (_MissingInputs, pydeps.DependencyError) as exc:
            return dict(
                identity=identity,
                sourceIdentity=source_identity,
                fingerprint=native._fingerprint([identity, s, str(exc)]),
                version=s["release"],
                canAdopt=False,
                canTrial=False,
                app=app,
                blockers=[str(exc)],
                evidence=[dict(name="依赖", value=str(exc), source="待确认")],
            )
        blockers = meta.pop("blockers")
        if not s["root"]:
            blockers.append("请指定单独的受管根目录")
        evidence = []

        def line(name, value, source="运行中核实"):
            evidence.append(dict(name=name, value=str(value), source=source))

        line("源码入口", s["entry"], "来自文件")
        line("解释器与平台", env["python_full_version"] + " · " + env["platform"])
        line(
            "依赖",
            f"{meta['packageCount']} 个锁定包 · {meta['lockSha'][:12]}",
            "来自文件",
        )
        line(
            "制包范围",
            f"{meta['files']} 项 · 已排除 {meta['excluded']} 项 · {meta['sourceSha'][:12]}",
            "来自文件",
        )
        line(
            "数据与副作用",
            "已确认无持久写入" if s.get("stateless") else "待核实",
            "人工填写",
        )
        if not meta["declared"]:
            blockers.append("源码目录中的 VERSION 未与旧版本对齐，请审核制品")
        old = new = None
        started = 0
        try:
            old, new = _pair(s, fs, app)
            if new["pid"] or new["enabled"]:
                blockers.append("新启动入口必须未运行且未启用自启")
            started = _process(s, app, fs, old["pid"], fs.Path(s["directory"]))
            if meta["modified"] > started + 1:
                blockers.append("源码在进程启动后变化，需要核实旧版制品")
            line(
                "原进程", f"PID {old['pid']} · 端口 {s['port']} · 工作目录与解释器一致"
            )
            line(
                "启动与恢复",
                (
                    "用户服务 · 已允许退出后常驻"
                    if s.get("scope") == "user"
                    else "系统服务"
                )
                + (
                    " · 已设开机自启"
                    if old["enabled"]
                    else " · 未设开机自启，接管后保持原样"
                )
                if s.get("unit")
                else "固定脚本组 · 需人工确认无额外自启源",
            )
        except (FileNotFoundError, ValueError) as exc:
            message = (
                str(exc)
                if isinstance(exc, ValueError)
                else "缺少固定启停脚本或预置单元"
            )
            blockers.append(message)
            line("启动与恢复", message, "待确认")
        try:
            if not s["port"] or not s["release"]:
                raise ValueError("请核对业务版本和端口")
            _live(app, host, s["release"])
            line("运行版本", s["release"] + " · HTTP 就绪通过")
        except ValueError as exc:
            blockers.append(str(exc))
            line("业务版本", s["release"], "待确认")
        signature = [old["signature"], new["signature"]] if old and new else []
        interpreter = native._fingerprint(env)
        fingerprint = native._fingerprint(
            [s, identity, meta, old, new, started, interpreter, blockers]
        )
        return dict(
            identity=identity,
            sourceIdentity=source_identity,
            fingerprint=fingerprint,
            version=s["release"],
            canTrial=bool(s["port"] and s["release"] and s["runner"]),
            canAdopt=bool(s.get("stateless") and not blockers),
            blockers=blockers,
            evidence=evidence,
            app=app,
            services=signature,
            oldEnabled=bool(old and old["enabled"]),
            interpreter=interpreter,
            sourceSha=meta["sourceSha"],
            lockSha=meta["lockSha"],
            pid=old["pid"] if old else 0,
        )


def _fresh(s, host, report, adoption=True):
    current = inspect(s, host)
    if (
        current["fingerprint"] != report["fingerprint"]
        or current["app"] != report["app"]
    ):
        raise ValueError("运行入口、源码或解释器已变化，请重新识别")
    if adoption and not current["canAdopt"]:
        raise ValueError("原服务存在接管阻断项，请先复核")
    return current


def _arch(machine):
    name = machine.casefold()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(name, name)


def trial(spec, host, report, ctx):
    s = spec
    _fresh(s, host, report, False)
    with Endpoint(s, host) as fs:
        archive, env = _archive(s, fs, report["app"], report, ctx)
        argv = [
            "python",
            "-I",
            "-B",
            "-c",
            _START,
            s["entry"],
            str(s["port"]) if s.get("passPort") else "",
            s["strategy"],
        ]
        ctx.note("已排除真实配置与数据，仅在独立试验容器中创建虚拟环境")
        proof = ctx.sandbox(
            fs, s["runner"], s["port"], argv, archive=archive, python=True
        )
    _fresh(s, host, report, False)
    if (
        proof.get("version") != s["release"]
        or proof.get("checks", 0) < ctx.policy["checks"]
    ):
        raise ValueError("隔离试运行未通过指定旧版本与连续健康检查")
    if (
        ".".join(proof["pythonVersion"].split(".")[:2]) != env["python_version"]
        or _arch(proof["platformMachine"]) != _arch(env["platform_machine"])
        or s["strategy"] != "stdlib"
        and (
            env["sys_platform"] != "linux"
            or proof["pythonVersion"] != env["python_full_version"]
        )
    ):
        raise ValueError("隔离环境的 Python 或平台与目标不一致，不能据此接管")
    ctx.note("空数据试运行通过，原进程与服务入口未变。未验证真实数据迁移")
    return {
        **proof,
        "sourceSha": report["sourceSha"],
        "lockSha": report["lockSha"],
        "originalUnchanged": True,
    }


def prepare(spec, host, report, ctx):
    s = spec
    _fresh(s, host, report)
    app = report["app"]
    with Endpoint(s, host) as fs:
        archive, env = _archive(s, fs, app, report, ctx)
        root = fs.Path(s["root"])
        for folder in (root, root / "releases"):
            if not fs.info(folder):
                fs.writable_parent(folder)
                fs.mkdir(folder, 0o700)
            if not stat.S_ISDIR(fs.canonical(folder).st_mode):
                raise ValueError("需要独立的受管版本目录")
        if fs.info(root / "current"):
            raise ValueError("受管入口已存在，不覆盖已有服务")
        with archive.open("rb") as stream:
            sha = digest(stream)
        _, lock_sha, _ = pydeps.source(app, archive, env)
        plan = dict(
            sha=sha,
            lock_sha=lock_sha,
            interpreter=report["interpreter"],
            changes=[],
            version=s["release"],
        )
    ctx.checkpoint(release="r-" + ctx.key, sourceSha=report["sourceSha"])
    target = native.prepare(app, host, plan, archive, ctx.work, ctx.key, ctx.note)
    _fresh(s, host, report)
    return dict(
        target=target,
        sourceSha=report["sourceSha"],
        services=report["services"],
        oldEnabled=report["oldEnabled"],
    )


def _change(s, fs, app, managed, action):
    owner = _owner(s, app, managed)
    rt = owner["runtime"]
    if rt["kind"] == "shell":
        if action not in ("start", "stop"):
            raise ValueError("固定脚本不修改自启设置")
        args = [native._scripts(owner, fs)[action]]
    else:
        args = systemctl(owner, fs, write=True) + [action, "--", rt["unit"]]
    if fs.command(args, timeout=60)[0]:
        raise RuntimeError(("受管" if managed else "原") + "服务 " + action + " 未成功")


def _boot(s, fs, app, report, managed):
    if not s.get("unit"):
        return
    # Never enable both units at once. Disabled old services stay disabled.
    for side in (not managed, managed):
        expected = bool(side == managed and report["oldEnabled"])
        state = _service(s, fs, app, side, report["services"][int(side)])
        if state["enabled"] != expected:
            _change(s, fs, app, side, "enable" if expected else "disable")
            confirmed = _service(s, fs, app, side, report["services"][int(side)])
            if confirmed["enabled"] != expected:
                raise RuntimeError("未能确认单元自启状态，停止变更其他入口")


def _check_material(s, fs, app, report, baseline):
    if (
        baseline["sourceSha"] != report["sourceSha"]
        or baseline["services"] != report["services"]
        or baseline["target"]["version"] != s["release"]
        or baseline["oldEnabled"] != report["oldEnabled"]
    ):
        raise ValueError("基线与识别记录不一致")
    env = pydeps.probe(app, fs)
    _, meta = _collect(s, fs, app, env)
    if (
        meta["sourceSha"] != report["sourceSha"]
        or meta["lockSha"] != report["lockSha"]
        or meta["blockers"]
        or report["interpreter"] != native._fingerprint(env)
    ):
        raise ValueError("原源码、恢复资料或解释器已发生变化")
    root = native._root(app, fs)
    return native._validate(app, fs, root, baseline["target"])


def _current_target(fs, root):
    """Read the raw link. A dangling or foreign link is not an absent link."""
    path = root / "current"
    try:
        return fs.ftp.readlink(str(path)) if fs.remote else os.readlink(path)
    except FileNotFoundError:
        return None


def _linked(fs, root, folder, create=False):
    if create:
        target = str(folder.relative_to(root))
        if fs.remote:
            fs.ftp.symlink(target, str(root / "current"))
        else:
            (root / "current").symlink_to(target)
    if native._link(fs, root) != folder:
        raise ValueError("当前受管入口不是接管基线")


def _link_proof(report, baseline):
    return native._fingerprint(
        [report["identity"], baseline["sourceSha"], baseline["target"]]
    )


def _release_link(fs, root, folder):
    # Only the exact baseline link created during adoption can be released.
    # All old and managed source directories stay intact.
    _linked(fs, root, folder)
    if _current_target(fs, root) != str(folder.relative_to(root)):
        raise ValueError("受管链接形式发生变化，保留现场")
    if fs.remote:
        fs.ftp.remove(str(root / "current"))
    else:
        (root / "current").unlink()
    if _current_target(fs, root) is not None:
        raise ValueError("无法确认本次受管链接已清理")


def _owner_state(s, fs, app, report, folder, *, boot=True):
    old, new = _pair(s, fs, app, report["services"])
    if old["pid"] and new["pid"]:
        raise ValueError("存在两个运行入口，需人工确认")
    if not old["pid"] and not new["pid"]:
        return None
    managed = bool(new["pid"])
    if boot and (
        (new if managed else old)["enabled"] != report["oldEnabled"]
        or (old if managed else new)["enabled"]
    ):
        raise ValueError("开机启动归属与预期不一致")
    if managed:
        _linked(fs, fs.Path(s["root"]), folder)
        if native._state(app, fs, folder) != ("running", new["pid"]):
            raise ValueError("受管进程与基线目录不一致")
    _process(
        s,
        app,
        fs,
        (new if managed else old)["pid"],
        folder / "app" if managed else fs.Path(s["directory"]),
    )
    return managed


def _free(s, fs, app):
    # A port is never used as a process identifier or to choose what to stop.
    code, _ = pydeps.host_python(
        app,
        fs,
        "import socket,sys;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',int(sys.argv[1])))",
        str(s["port"]),
    )
    if code:
        raise RuntimeError("原监听端口未能确认释放")


def _switch_to(s, fs, app, report, folder, ctx, managed, restore=False):
    state = _owner_state(s, fs, app, report, folder, boot=not restore)
    if state is not None and state != managed:
        ctx.note("停稳受管服务" if state else "停稳已核实的旧服务")
        _change(s, fs, app, state, "stop")
        deadline = time.monotonic() + 8
        while any(item["pid"] for item in _pair(s, fs, app, report["services"])):
            if time.monotonic() >= deadline:
                raise RuntimeError("未能确认服务停止")
            time.sleep(0.25)
    _boot(s, fs, app, report, managed)
    if state != managed:
        _free(s, fs, app)
        ctx.note(
            "端口已释放，启动受管基线" if managed else "端口已释放，按原启动方式恢复"
        )
        _change(s, fs, app, managed, "start")
    proof = ctx.verify(s["release"])
    if _owner_state(s, fs, app, report, folder) != managed:
        raise RuntimeError("启动后运行身份不一致")
    ctx.note("已核实进程、监听端口、启动归属与原业务版本")
    return proof


def _transition(s, host, report, baseline, ctx, managed):
    if not report["canAdopt"] or not s.get("stateless"):
        raise DeployError("未满足接管和恢复条件")
    app = report["app"]
    touched = False
    try:
        if managed:
            _fresh(s, host, report)
        with Endpoint(s, host) as fs:
            folder = _check_material(s, fs, app, report, baseline)
            if _owner_state(s, fs, app, report, folder) != (not managed):
                raise ValueError("原运行状态无法核实，请先读取现场")
            _live(app, host, s["release"])
            if ctx.cancelled():
                raise ValueError("接管任务已取消")
            ctx.checkpoint(
                baselineRelease=folder.name,
                originalEnabled=report["oldEnabled"],
                intent="adopt" if managed else "undo",
            )
            root = fs.Path(s["root"])
            if managed and _current_target(fs, root) is not None:
                raise ValueError("受管入口已存在，不能重复接管")
            touched = True
            _linked(fs, root, folder, create=managed)
            if managed:
                ctx.checkpoint(linkProof=_link_proof(report, baseline))
            try:
                proof = _switch_to(s, fs, app, report, folder, ctx, managed)
            except SSH_ERRORS:
                raise
            except Exception as exc:
                ctx.note("切换检查未通过，复核原始材料后仅尝试一次恢复")
                _check_material(s, fs, app, report, baseline)
                _switch_to(s, fs, app, report, folder, ctx, not managed, restore=True)
                if managed:
                    _release_link(fs, fs.Path(s["root"]), folder)
                raise DeployError(
                    "切换未通过，已恢复并核实操作前的运行入口", "restored"
                ) from exc
            if not managed:
                _release_link(fs, fs.Path(s["root"]), folder)
            return proof
    except DeployError:
        raise
    except Exception as exc:
        if touched:
            raise DeployError(
                "切换中断或恢复未确认，请核实两个入口和实际版本", "manual"
            ) from exc
        message = (
            str(exc)
            if isinstance(exc, ValueError)
            else "操作前复核失败，请检查恢复材料"
        )
        raise DeployError(message, "unchanged") from exc


def adopt(spec, host, report, baseline, ctx):
    return _transition(spec, host, report, baseline, ctx, True)


def undo(spec, host, report, baseline, ctx):
    return _transition(spec, host, report, baseline, ctx, False)


def reconcile(spec, host, report, baseline, ctx):
    """Never replay service operations. Only finish a proven link cleanup."""
    try:
        with Endpoint(spec, host) as fs:
            app = report["app"]
            folder = _check_material(spec, fs, app, report, baseline)
            managed = _owner_state(spec, fs, app, report, folder)
            if managed is None:
                return "unknown"
            ctx.verify(spec["release"])
            if _owner_state(spec, fs, app, report, folder) != managed:
                return "unknown"
            if not managed:
                root = fs.Path(spec["root"])
                target = _current_target(fs, root)
                if target is not None:
                    resources = getattr(ctx, "record", {}).get(
                        "resources", getattr(ctx, "resources", {})
                    )
                    if (
                        target != str(folder.relative_to(root))
                        or resources.get("linkProof") != _link_proof(report, baseline)
                        or ctx.cancelled()
                    ):
                        ctx.note(
                            "旧服务已运行，受管链接归属尚未确认。保留现场，请核对 current"
                        )
                        return "unknown"
                    # Re-read the immutable manifest and both process identities
                    # immediately before completing the interrupted cleanup.
                    _check_material(spec, fs, app, report, baseline)
                    if _owner_state(spec, fs, app, report, folder) is not False:
                        return "unknown"
                    _release_link(fs, root, folder)
                    ctx.note("已核实旧入口与基线，仅清理本次接管遗留的 current 链接")
            return "managed" if managed else "original"
    except (*SSH_ERRORS, ValueError, RuntimeError, KeyError):
        return "unknown"
