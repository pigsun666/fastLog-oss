"""Linux Python source releases with immutable version roots and one managed link."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import time

from . import pydeps
from .engine import DeployError
from .engine_io import Endpoint, digest
from .engine_services import systemctl, unit
from .hosts import SSH_ERRORS

KIND = "fastlog-python-v1"
RELEASE = re.compile(r"r-[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}")
# Fingerprint the source and installed files in-place with a trusted interpreter.
# Never follow links. Linux venv creates lib64 -> lib even with --copies.
_CONTENT = """
import sys,os,stat,hashlib,pathlib
base=pathlib.Path(sys.argv[1])
sha=hashlib.sha256()
count=total=0
def failed(e):raise e
for section in ('app','.venv'):
    parent=base/section
    if parent.resolve()!=parent or not parent.is_dir():sys.exit(3)
    for root,dirs,files in os.walk(parent,onerror=failed):
        dirs.sort()
        for name in sorted(dirs+files):
            p=pathlib.Path(root)/name
            rel=p.relative_to(base)
            if '__pycache__' in rel.parts:continue
            mode=p.lstat().st_mode
            if stat.S_ISLNK(mode):
                if str(rel)=='.venv/lib64' and os.readlink(p)=='lib':continue
                sys.exit(3)
            if not stat.S_ISREG(mode) and not stat.S_ISDIR(mode):sys.exit(3)
            count+=1
            if count>150000:sys.exit(3)
            if stat.S_ISDIR(mode):continue
            total+=p.stat().st_size
            if total>10*1024**3:sys.exit(3)
            item=hashlib.sha256()
            with p.open('rb') as stream:
                for block in iter(lambda:stream.read(1024*256),b''):item.update(block)
            sha.update(str(rel).encode()+b'\\0'+item.digest())
print(sha.hexdigest())
"""
_IDENTITY = """
import hashlib,pathlib,platform,sys
machine=pathlib.Path('/etc/machine-id')
name=machine.read_text().strip() if machine.is_file() else ''
if not name or name=='uninitialized':name=platform.node()
if not name:sys.exit(1)
print(hashlib.sha256((name+chr(0)+sys.argv[1]).encode()).hexdigest())
"""
_PROCESS = """
import os,sys,pathlib
p=pathlib.Path('/proc')/sys.argv[1]
d=pathlib.Path(sys.argv[2])
if not p.exists():sys.exit(1)
if (p/'cwd').resolve()!=d/'app':sys.exit(1)
argv=(p/'cmdline').read_bytes().split(b'\\0')
if os.fsdecode(argv[0])!=str(d/'.venv/bin/python'):sys.exit(1)
"""


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _root(a, fs):
    root = fs.Path(a["delivery"]["root"])
    if len(root.parts) < 3 or not root.is_absolute():
        raise ValueError("请指定独立的绝对部署根目录")
    for path in (root, root / "releases"):
        attr = fs.canonical(path)
        if not attr or not stat.S_ISDIR(attr.st_mode):
            raise ValueError("缺少受管目录，请先建立可恢复的初始版本")
    return root


def _dir(root, key):
    if not isinstance(key, str) or not RELEASE.fullmatch(key):
        raise ValueError("版本目录名无效")
    return root / "releases" / key


def _link(fs, root):
    path = root / "current"
    if fs.remote:
        link = fs.ftp.readlink(str(path))
    else:
        link = os.readlink(path)
    if not isinstance(link, str) or not link:
        raise ValueError("current 必须链接到已登记版本")
    d = _dir(root, fs.Path(link).name)
    if link not in (str(d.relative_to(root)), str(d)):
        raise ValueError("current 必须直接链接到根目录下的版本")
    fs.canonical(d)
    return d


def _content(a, fs, path):
    code, out = pydeps.host_python(a, fs, _CONTENT, str(path), timeout=300)
    if code or not re.fullmatch("[a-f0-9]{64}", out.strip()):
        raise ValueError("无法核对源码和环境。请检查链接、文件数量、大小或权限")
    return out.strip()


def _manifest(a, fs, d, *, full):
    fs.canonical(d)
    file = d / "manifest.json"
    if not fs.canonical(file) or fs.info(file).st_size > 2 * 1024**2:
        raise ValueError("缺少有效的版本清单")
    with fs.read(file) as src:
        data = json.loads(src.read(2 * 1024**2 + 1))
    if not (
        isinstance(data, dict)
        and data.get("kind") == KIND
        and d.name == data.get("release")
        and isinstance(data.get("packages"), dict)
        and isinstance(data.get("version"), str)
        and data["version"]
        and re.fullmatch("[a-f0-9]{64}", str(data.get("sha", "")))
    ):
        raise ValueError("版本清单无效，请重新建立可信基线")
    for path in (
        d / "app",
        d / ".venv",
        d / ".venv/bin/python",
        d / ".venv/pyvenv.cfg",
    ):
        if not fs.canonical(path):
            raise ValueError("版本缺少源码或安装环境")
    if full:
        if data.get("interpreter") != _fingerprint(pydeps.probe(a, fs)):
            raise ValueError("主机解释器或平台已发生变化")
        if _content(a, fs, d) != data.get("content"):
            raise ValueError("候选或旧版本内容发生变化，禁止切换")
    return data


def _scripts(a, fs):
    folder = fs.Path(a["runtime"]["scripts"])
    root = fs.Path(a["delivery"]["root"])
    if any(folder.is_relative_to(root / k) for k in ("releases", "current")):
        raise ValueError("服务脚本须固定在版本目录之外")
    scripts = {}
    for action in ("start", "stop", "status"):
        path = folder / action
        attr = fs.canonical(path)
        if not (attr and stat.S_ISREG(attr.st_mode) and attr.st_mode & 0o111):
            raise ValueError("需要可执行的 start、stop 和 status 固定脚本")
        scripts[action] = path
    return scripts


class _ProcessMismatch(ValueError):
    """The manager may have started a wrapper which has not exec'd Python yet."""


def _state(a, fs, directory):
    """Unknown identity is never treated as stopped."""
    runtime = a["runtime"]
    if runtime["kind"] == "shell":
        code, out = fs.command([_scripts(a, fs)["status"]], timeout=10)
        if code == 3:
            return "stopped", 0
        m = re.fullmatch(r"PID ([1-9]\d*) (r-[A-Za-z0-9_.-]+)", out.strip())
        if code or not m or m[2] != directory.name:
            raise ValueError(
                "status 须返回 PID <进程号> <当前版本目录名>，已停止时退出码为 3"
            )
        pid = int(m[1])
    else:
        name = unit({"mode": "systemd", "unit": runtime["unit"]})
        code, out = fs.command(
            [
                *systemctl(a, fs),
                "show",
                "--property=LoadState,ActiveState,MainPID",
                "--",
                name,
            ],
            timeout=10,
        )
        props = dict(s.split("=", 1) for s in out.splitlines() if "=" in s)
        if code or props.get("LoadState") != "loaded":
            raise ValueError("无法读取指定的 systemd 服务")
        if not re.fullmatch(r"[0-9]{1,10}", props.get("MainPID", "")):
            raise ValueError("无法核实 systemd 主进程状态")
        pid = int(props["MainPID"])
        if props.get("ActiveState") in ("inactive", "failed") and pid == 0:
            return "stopped", 0
        if props.get("ActiveState") != "active" or pid <= 1:
            raise ValueError("无法核实 systemd 主进程状态")
    if fs.remote or os.path.exists("/proc/self/cmdline"):
        if pydeps.host_python(a, fs, _PROCESS, str(pid), str(directory))[0]:
            raise _ProcessMismatch(
                "主进程工作目录或解释器与当前版本不一致，请检查启动入口和 /proc 权限"
            )
    else:
        os.kill(pid, 0)
    return "running", pid


def _act(a, fs, directory, action):
    if action not in ("start", "stop"):
        raise ValueError("不支持的服务操作")
    runtime = a["runtime"]
    if runtime["kind"] == "shell":
        argv = [_scripts(a, fs)[action]]
    else:
        argv = systemctl(a, fs, write=True) + [
            action,
            "--",
            unit({"mode": "systemd", "unit": runtime["unit"]}),
        ]
    code, _ = fs.command(argv, timeout=60)
    if code:
        raise RuntimeError(f"服务 {action} 返回 {code}")
    expected = "running" if action == "start" else "stopped"
    until = time.monotonic() + 8
    while True:
        try:
            state, _ = _state(a, fs, directory)
        except _ProcessMismatch:
            # Type=simple and Type=exec can return before bin/run has replaced
            # itself. Recheck identity only, never replay start or stop a stranger.
            if (
                action != "start"
                or runtime["kind"] != "systemd"
                or time.monotonic() >= until
            ):
                raise
        else:
            if state == expected:
                return state
        if time.monotonic() > until:
            raise RuntimeError("服务状态未达到预期，请核实启动结果")
        time.sleep(0.3)


def inspect(a, h):
    with Endpoint(a, h) as fs:
        root = _root(a, fs)
        directory = _link(fs, root)
        current = _manifest(a, fs, directory, full=True)
        state, pid = _state(a, fs, directory)
        code, identity = pydeps.host_python(a, fs, _IDENTITY, str(root))
        if code or not re.fullmatch("[a-f0-9]{64}", identity.strip()):
            raise ValueError("无法核实部署主机与受管目录的身份")
        identity = "python:" + identity.strip()
        signature = [identity, current, state, pid]
        if a["runtime"]["kind"] == "shell":
            signature.extend(fs.sha(p) for p in _scripts(a, fs).values())
        return dict(
            fingerprint=_fingerprint(signature),
            identity=identity,
            state=state,
            current=current,
            checks=[
                "当前版本 " + current["version"] + " · " + directory.name,
                "已核实独立源码目录、环境清单和解释器",
                "主进程 PID " + str(pid) if pid else "服务已停止",
            ],
            warnings=[],
        )


def state(a, h):
    with Endpoint(a, h) as fs:
        return _state(a, fs, _link(fs, _root(a, fs)))[0]


def preview(a, h, artifact, path):
    with Endpoint(a, h) as fs:
        root = _root(a, fs)
        old = _manifest(a, fs, _link(fs, root), full=False)
        env = pydeps.probe(a, fs)
        packages, lock_sha, clean = pydeps.source(a, path, env, check_names=False)
        report, _ = pydeps.preflight(
            a, fs, root, path, env, packages, clean, lock_sha, "preview"
        )
        checks = [
            f"Python {env['python_full_version']} · {env['platform']}",
            f"目标清单包含 {len(packages)} 个锁定依赖",
        ]
        if not packages:
            checks.append("仅标准库模式，无需安装第三方依赖")
        elif report["downloadBytes"] is None:
            checks.append("包源尚未访问，下载量及适配情况将在准备时核对")
        else:
            checks.append("已逐包核对 wheel 与锁清单的 SHA-256 哈希")
        return dict(
            version=artifact["version"],
            sha=artifact["sha"],
            checks=checks,
            lock_sha=lock_sha,
            dependencyReport=report,
            interpreter=_fingerprint(env),
            changes=pydeps.diff(old["packages"], packages),
            warnings=["仅准备候选，不修改在线版本；切换期间服务会短暂中断"],
        )


def prepare(a, h, plan, path, work, key, note):
    """Also used by the operator's explicit, out-of-band baseline installer."""
    with Endpoint(a, h) as fs:
        root = _root(a, fs)
        directory = _dir(root, "r-" + key)
        env = pydeps.probe(a, fs)
        packages, lock_sha, clean = pydeps.source(a, path, env, check_names=False)
        with path.open("rb") as src:
            sha = digest(src)
        if (
            plan["sha"] != sha
            or lock_sha != plan["lock_sha"]
            or _fingerprint(env) != plan["interpreter"]
        ):
            raise ValueError("制品、依赖清单或解释器已变化，请重新预检")
        report, tags = pydeps.preflight(
            a, fs, root, path, env, packages, clean, lock_sha, "prepare"
        )
        note("创建候选版本 " + directory.name + "，不覆盖已存在的版本")
        try:
            fs.mkdir(directory)
            pydeps.upload(a, fs, directory / "app", path)
            tools = pydeps.install(
                a, fs, directory, env, packages, clean, note, report, tags
            )
        except (OSError, ValueError) as exc:
            if (
                getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT)
                or str(exc) == "目标文件系统空间不足"
            ):
                raise pydeps.DependencyError(report, "disk") from exc
            raise
        manifest = dict(
            kind=KIND,
            release=directory.name,
            version=plan["version"],
            sha=sha,
            lock_sha=lock_sha,
            interpreter=_fingerprint(env),
            platform=env["platform"],
            packages=packages,
            dependencyReport=report,
            tools=tools,
            changes=plan["changes"],
            content=_content(a, fs, directory),
        )
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
        if len(encoded) > 2 * 1024**2:
            raise ValueError("版本清单过大")
        with fs.create(directory / "manifest.json") as out:
            out.write(encoded)
        note("候选版本已核验，原环境未改动")
        return manifest


def _validate(a, fs, root, target):
    directory = _dir(root, target["release"])
    if _manifest(a, fs, directory, full=True) != target:
        raise ValueError("版本清单已变化，请重新预检")
    return directory


def validate(a, h, target):
    with Endpoint(a, h) as fs:
        _validate(a, fs, _root(a, fs), target)


def _point(fs, root, old, new, key):
    tmp = root / (".next-" + key)
    if tmp.parent != root or "/" in key or not re.fullmatch(r"[a-zA-Z0-9_.-]+", key):
        raise ValueError("无效任务编号")
    value = str(new.relative_to(root))
    if fs.remote:
        fs.ftp.symlink(value, str(tmp))
    else:
        tmp.symlink_to(value)
    if _link(fs, root) != old:
        raise RuntimeError("切换前入口已变化")
    fs.move(tmp, root / "current", replace=True)
    if _link(fs, root) != new:
        raise RuntimeError("无法确认入口切换结果")


def _healthy(a, fs, root, dir_, version, verify):
    if _link(fs, root) != dir_ or _state(a, fs, dir_)[0] != "running":
        raise RuntimeError("启动版本身份未通过核对")
    try:
        verify(version)
    except Exception as exc:
        raise RuntimeError("就绪或版本检查未通过") from exc
    if _link(fs, root) != dir_ or _state(a, fs, dir_)[0] != "running":
        raise RuntimeError("健康检查后运行版本发生变化")


def _restore(a, fs, root, before, after, old, pid, key, note, verify):
    actual = _link(fs, root)
    if actual not in (before, after):
        raise RuntimeError("目录已被外部修改")
    state, now = _state(a, fs, actual)
    if actual == after:
        if state == "running":
            note("停止未通过检查的新进程")
            _act(a, fs, after, "stop")
        _validate(a, fs, root, old)
        note("恢复原入口和已核验的旧虚拟环境")
        _point(fs, root, after, before, key + "-back")
        state = "stopped"
    elif state == "running" and now != pid:
        raise RuntimeError("旧版进程被外部更新")
    if state == "stopped":
        note("启动原版本")
        _act(a, fs, before, "start")
    _healthy(a, fs, root, before, old["version"], verify)


def switch(a, h, old, new, key, note, verify):
    touched = False
    try:
        with Endpoint(a, h) as fs:
            root = _root(a, fs)
            before = _validate(a, fs, root, old)
            after = _validate(a, fs, root, new)
            if before == after or _link(fs, root) != before:
                raise ValueError("入口与旧版不一致或版本未变化")
            state, pid = _state(a, fs, before)
            if state != "running":
                raise ValueError("原服务已停止")
            try:
                note(f"停止旧服务 PID {pid}")
                touched = True
                _act(a, fs, before, "stop")
                note("原子切换 current 到 " + after.name)
                _point(fs, root, before, after, key)
                note("启动候选服务并验证运行身份")
                _act(a, fs, after, "start")
                _healthy(a, fs, root, after, new["version"], verify)
                note("已确认运行版本 " + new["version"])
            except SSH_ERRORS:
                raise
            except Exception as exc:
                if not touched:
                    raise
                try:
                    note("切换未通过，检查现场并尝试恢复一次")
                    _restore(a, fs, root, before, after, old, pid, key, note, verify)
                except Exception as failed:
                    raise DeployError(
                        "原版本恢复未确认，请核实入口、进程与就绪状态", "manual"
                    ) from failed
                raise DeployError(
                    f"{exc}；原版本和环境已恢复并验证", "restored"
                ) from exc
    except DeployError:
        raise
    except Exception as exc:
        if touched:
            raise DeployError("切换中断，未自动重放，请核实目标", "manual") from exc
        raise DeployError("切换前复核失败，请重新预检", "unchanged") from exc


def control(a, h, action):
    if not a.get("control") or action not in ("start", "stop", "restart"):
        raise ValueError("未授权此服务操作")
    with Endpoint(a, h) as fs:
        root = _root(a, fs)
        directory = _link(fs, root)
        _manifest(a, fs, directory, full=True)
        state, _ = _state(a, fs, directory)
        if state != ("stopped" if action == "start" else "running"):
            raise ValueError("当前服务状态不允许此操作")
        if action == "restart":
            _act(a, fs, directory, "stop")
            action = "start"
        return _act(a, fs, directory, action)
