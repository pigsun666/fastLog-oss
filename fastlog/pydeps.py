"""Strict source locks and isolated, target-side Python environments."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .engine_archive import python_archive
from .engine_io import BLOCK

MAX_LOCK = 1024 * 1024

# These fixed programs run the explicitly configured host Python, not app code.
# -I -S -B also keeps probes from importing user site, .pth or pycache files.
_PROBE = """
import json,platform,sys,sysconfig,os
print(json.dumps(dict(
    implementation_name=sys.implementation.name,
    implementation_version=platform.python_version(),
    os_name=os.name,sys_platform=sys.platform,
    platform_machine=platform.machine(),platform_release=platform.release(),
    platform_system=platform.system(),platform_version=platform.version(),
    platform_python_implementation=platform.python_implementation(),
    python_full_version=platform.python_version(),
    python_version='.'.join(map(str,sys.version_info[:2])),
    abi=sysconfig.get_config_var('SOABI'),platform=sysconfig.get_platform(),
    interpreter=os.path.realpath(sys.executable)
)))
"""
_INVENTORY = """
import sys,json,importlib.metadata,pathlib
venv=pathlib.Path(sys.argv[1])
roots=list((venv/'lib').glob('python*/site-packages'))
if len(roots)!=1 or roots[0].resolve()!=roots[0]: sys.exit(1)
print(json.dumps([(d.name,d.version) for d in
    importlib.metadata.distributions(path=[str(roots[0])])]))
"""


def host_python(a, fs, program, *args, timeout=25, limit=4096):
    cmd = [a["delivery"]["python"], "-I", "-S", "-B", "-c", program, *args]
    return fs.command(cmd, timeout=timeout, limit=limit)


def probe(a, fs):
    code, info = host_python(a, fs, _PROBE)
    if code:
        raise ValueError("无法运行目标解释器，请检查绝对路径和执行权限")
    try:
        data = json.loads(info)
        if data["implementation_name"] != "cpython" or Version(
            data["python_version"]
        ) < Version("3.10"):
            raise ValueError
        return data
    except (ValueError, TypeError, KeyError):
        raise ValueError("目标需要 CPython 3.10 或更新版本") from None


def _physical_lines(data):
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise ValueError("锁清单必须使用 UTF-8") from None
    pending = ""
    for num, raw in enumerate(lines, 1):
        line = raw.strip()
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        line = (pending + line).strip()
        pending = ""
        if line and not line.startswith("#"):
            yield num, line
    if pending:
        raise ValueError("依赖清单末尾有未结束的续行")


def locked(data, strategy, env):
    """Build a new requirements file with only applicable names, pins and hashes."""
    lines = []
    packages = {}
    if len(data) > MAX_LOCK:
        raise ValueError("锁清单不能超过 1 MiB")
    for num, line in _physical_lines(data):
        invalid = ValueError(
            f"依赖清单第 {num} 行须是完整名称==精确版本和 SHA-256 哈希，"
            "不接受外部引用、可编辑安装或自定义下载选项"
        )
        if strategy == "stdlib":
            raise ValueError("仅标准库模式要求空依赖清单")
        if len(line) > 65536:
            raise invalid
        spec, *hashes = re.split(r"\s+--hash(?:=|\s+)sha256:", line)
        if not hashes or not all(re.fullmatch(r"[a-fA-F0-9]{64}", h) for h in hashes):
            raise invalid
        try:
            req = Requirement(spec)
            pins = list(req.specifier)
            if len(pins) != 1 or pins[0].operator != "==" or req.url or req.extras:
                raise invalid
            version = str(Version(pins[0].version))
            name = canonicalize_name(req.name)
            if req.marker and not req.marker.evaluate(environment=env):
                continue
        except (InvalidRequirement, InvalidVersion, KeyError, TypeError):
            raise invalid from None
        if name in packages:
            raise ValueError(f"依赖清单第 {num} 行存在重复的目标包 {name}")
        if name == "pip":
            raise ValueError("锁清单中不能更新 pip 本身")
        lines.append(
            f"{name}=={version}" + "".join(f" --hash=sha256:{h}" for h in hashes)
        )
        packages[name] = version
    if not packages and strategy != "stdlib":
        raise ValueError("没有匹配目标平台的依赖。如只用标准库，请显式选择仅标准库")
    return packages, ("\n".join(lines) + "\n").encode()


def source(a, path, env):
    dep = a["delivery"]["dependencies"]
    with python_archive(a, path) as (files, reader):
        if (
            dep["strategy"] == "uv_export"
            and not {"uv.lock", "pyproject.toml"} <= files.keys()
        ):
            raise ValueError("uv 导出模式需要随附 uv.lock、pyproject.toml 和哈希锁清单")
        if not any(name.endswith(".py") for name in files):
            raise ValueError("源码包没有 Python 文件")
        if dep["lock"] not in files:
            raise ValueError("缺少选定的依赖清单 " + dep["lock"])
        with reader(files[dep["lock"]]) as f:
            raw = f.read(MAX_LOCK + 1)
        packages, clean = locked(raw, dep["strategy"], env)
        if packages and dep["source"] == "offline":
            wheel_names = {
                canonicalize_name(k.split("/")[-1].split("-")[0])
                for k in files
                if re.fullmatch(r"wheels/[^/]+\.whl", k)
            }
            missing = sorted(set(packages) - wheel_names)
            if missing:
                raise ValueError("离线 wheels/ 缺少依赖 " + ", ".join(missing[:10]))
        return packages, hashlib.sha256(raw).hexdigest(), clean


def diff(old, new):
    return [
        {"name": k, "before": old.get(k, ""), "after": new.get(k, "")}
        for k in sorted(old.keys() | new.keys())
        if old.get(k) != new.get(k)
    ]


def upload(a, fs, folder, package):
    fs.mkdir(folder)
    made = set()
    with python_archive(a, package) as (files, reader):
        fs.capacity(
            folder,
            sum(
                i.file_size if hasattr(i, "file_size") else i.size
                for i in files.values()
            )
            + 64 * 1024**2,
        )
        for name, member in files.items():
            parent = folder
            for part in PurePosixPath(name).parts[:-1]:
                parent /= part
                if parent not in made:
                    fs.mkdir(parent)
                    made.add(parent)
            size = 0
            digest = hashlib.sha256()
            with reader(member) as src, fs.create(folder / name) as dst:
                while block := src.read(BLOCK):
                    digest.update(block)
                    dst.write(block)
                    size += len(block)
            expected = member.file_size if hasattr(member, "file_size") else member.size
            if size != expected or fs.sha(folder / name) != digest.hexdigest():
                raise ValueError("源码上传不完整，请检查网络和磁盘")


def inventory(a, fs, venv):
    code, out = host_python(a, fs, _INVENTORY, str(venv), limit=MAX_LOCK)
    if code:
        raise ValueError("无法读取虚拟环境清单")
    try:
        rows = json.loads(out)
        installed = {canonicalize_name(k): str(Version(v)) for k, v in rows}
        if len(installed) != len(rows):
            raise ValueError
        return installed
    except (TypeError, ValueError, AttributeError):
        raise ValueError("虚拟环境安装清单无效、重复或超过上限") from None


def _pip(fs, python, args, message):
    # No global/user configuration, version lookup, proxy or inherited index.
    cmd = [
        "env",
        "-i",
        "PATH=/usr/bin:/bin",
        "PIP_CONFIG_FILE=/dev/null",
        python,
        "-I",
        "-B",
        "-m",
        "pip",
        "--isolated",
        "--no-cache-dir",
        "--disable-pip-version-check",
        "--no-input",
        *args,
    ]
    code, _ = fs.command(cmd, timeout=600)
    if code:
        raise ValueError(message + f"（pip 返回 {code}）")


def _directory(fs, path):
    if not fs.info(path):
        fs.mkdir(path, 0o700)
    if not stat.S_ISDIR(fs.canonical(path).st_mode):
        raise ValueError("依赖缓存位置必须是独立目录")


def install(a, fs, directory, env, packages, clean, note):
    dep = a["delivery"]["dependencies"]
    venv = directory / ".venv"
    note("创建独立的候选环境 " + directory.name + "/.venv")
    flags = [] if packages else ["--without-pip"]
    code, _ = fs.command(
        [a["delivery"]["python"], "-I", "-B", "-m", "venv", "--copies", *flags, venv],
        timeout=180,
    )
    if code:
        raise ValueError("创建虚拟环境失败，请确认解释器、venv 模块和磁盘空间")
    if not packages:
        note("标准库模式，未下载第三方依赖")
        return {}
    python = venv / "bin" / "python"
    lock = directory / "requirements.install.txt"
    with fs.create(lock) as out:
        out.write(clean)
    # Resolve only the submitted complete set. A wheel may declare direct URL
    # dependencies, so even offline installs must never recursively fetch them.
    # pip check below verifies that the resulting environment is self-consistent.
    args = ["--no-deps", "--require-hashes", "--only-binary=:all:", "-r", lock]
    wheels = directory / "app" / "wheels"
    if dep["source"] == "pypi":
        root = directory.parent.parent
        _directory(fs, root / "cache")
        cache = root / "cache" / "wheels"
        _directory(fs, cache)
        index = a.get("_index") or "https://pypi.org/simple"
        identity = json.dumps([dep["source"], index, env], sort_keys=True).encode()
        wheels = cache / hashlib.sha256(identity + clean).hexdigest()
        if fs.info(wheels):
            if not stat.S_ISDIR(fs.canonical(wheels).st_mode):
                raise ValueError("依赖缓存目录无效")
            note("命中同平台、解释器与锁清单的 wheel 缓存，安装时再次校验哈希")
        else:
            temp = cache / (".pending-" + directory.name)
            fs.mkdir(temp, 0o700)
            note("仅从系统登记的包源下载锁定的二进制 wheel 包")
            _pip(
                fs,
                python,
                [
                    "download",
                    "--dest",
                    temp,
                    "--index-url",
                    index,
                    *args,
                ],
                "无法获取已锁定的 wheel，请检查版本、哈希、网络和平台",
            )
            fs.move(temp, wheels)
    elif dep["source"] == "wheelhouse":
        wheels = fs.Path(dep["wheel_dir"])
        if not stat.S_ISDIR(fs.canonical(wheels).st_mode):
            raise ValueError("目标 wheel 目录无效")
        note("从目标上已登记的只读 wheel 目录核验并安装")
    else:
        note("仅使用源码包内的 wheels/ 离线安装，不访问网络")
    _pip(
        fs,
        python,
        ["install", "--no-index", "--no-compile", "--find-links", wheels, *args],
        "离线安装失败，请核对 wheel、哈希和全部传递依赖",
    )
    _pip(fs, python, ["check"], "pip check 未通过")
    actual = inventory(a, fs, venv)
    expected = {
        k: v
        for k, v in actual.items()
        if k in packages or k not in ("pip", "setuptools", "wheel")
    }
    if expected != packages:
        raise ValueError("实际安装包与锁清单不一致")
    note(f"pip check 通过，已确认 {len(packages)} 个锁定依赖")
    return {k: v for k, v in actual.items() if k not in packages}
