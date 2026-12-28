"""Strict source locks and isolated, target-side Python environments."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import time
from pathlib import PurePosixPath
from urllib.parse import quote

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import (
    InvalidWheelFilename,
    canonicalize_name,
    parse_wheel_filename,
)
from packaging.version import InvalidVersion, Version

from .engine_archive import MAX_ENTRIES, python_archive
from .engine_io import BLOCK, digest

MAX_LOCK = 1024 * 1024
ENV_RESERVE = 64 * 1024**2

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
# Keep this out of probe(): disk space changes constantly and must not change the
# interpreter fingerprint of an already deployed version. Only use the target
# interpreter's own bundled installer to derive tags, never the app or its venv.
_TARGET = """
import importlib.util,json,pathlib,shutil,sys,sysconfig
info=dict(free=shutil.disk_usage(sys.argv[1]).free,
          venv=importlib.util.find_spec('venv') is not None,pip=False,tags=[])
if sys.argv[2]=='1':
    try:
        import ensurepip
        info['pip']=bool(ensurepip.version())
        roots=[pathlib.Path(ensurepip.__file__).parent/'_bundled']
        wheel_dir=sysconfig.get_config_var('WHEEL_PKG_DIR')
        if wheel_dir and pathlib.Path(wheel_dir).is_absolute():roots.append(pathlib.Path(wheel_dir))
        wheel=next(f for root in roots for f in root.glob('pip-*.whl')
                   if f.name.startswith('pip-'+ensurepip.version()+'-'))
        sys.path.insert(0,str(wheel))
        from pip._vendor.packaging.tags import sys_tags
        info['tags']=[str(tag) for tag in sys_tags()]
    except (ImportError,AttributeError,OSError,StopIteration,ValueError):
        pass
print(json.dumps(info))
"""

_ISSUES = {
    "missing": ("缺少依赖", "请补齐锁定版本的 wheel 及全部传递依赖，再重新预检"),
    "platform": (
        "wheel 平台或解释器不匹配",
        "请提供适配目标 Python、ABI 和系统架构的 wheel",
    ),
    "hash": (
        "wheel 哈希与锁清单不符",
        "请核对制品来源及锁清单，重新获取可信 wheel 后重试",
    ),
    "source": ("无法访问登记包源", "请检查目标主机到登记包源的连接、证书及访问权限"),
    "disk": (
        "目标文件系统空间不足",
        "请清理无引用的残留或扩容，保留当前和可回退版本后重试",
    ),
    "venv": ("无法创建虚拟环境", "请检查目标解释器的 venv 模块、目录权限及空间"),
    "pip": (
        "缺少可用的 ensurepip",
        "请改用包含 ensurepip 的解释器，或由维护者补齐对应组件",
    ),
    "check": ("pip check 未通过", "请核对并重新锁定全部传递依赖"),
    "install": ("离线安装失败", "请核对 wheel 格式、锁定版本及安装权限"),
}


class DependencyError(ValueError):
    """Only expose controlled diagnostics. Raw pip output can contain credentials."""

    def __init__(self, report, code, package=""):
        message, hint = _ISSUES[code]
        report["problem"] = dict(code=code, package=package, message=message, hint=hint)
        self.dependency_report = report
        super().__init__(message + (" " + package if package else "") + "。" + hint)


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


def source(a, path, env, *, check_names=True):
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
        if check_names and packages and dep["source"] == "offline":
            wheel_names = {
                canonicalize_name(k.split("/")[-1].split("-")[0])
                for k in files
                if re.fullmatch(r"wheels/[^/]+\.whl", k)
            }
            missing = sorted(set(packages) - wheel_names)
            if missing:
                raise ValueError("离线 wheels/ 缺少依赖 " + ", ".join(missing[:10]))
        return packages, hashlib.sha256(raw).hexdigest(), clean


def _size(member):
    return member.file_size if hasattr(member, "file_size") else member.size


def _cache(a, root, env, clean):
    index = a.get("_index") or "https://pypi.org/simple"
    identity = json.dumps(["pypi", index, env], sort_keys=True).encode()
    return root / "cache" / "wheels" / hashlib.sha256(identity + clean).hexdigest()


def _target(a, fs, folder, packages):
    code, out = host_python(
        a, fs, _TARGET, str(folder), "1" if packages else "0", limit=MAX_LOCK
    )
    try:
        data = json.loads(out)
        if (
            code
            or type(data["free"]) is not int
            or not isinstance(data["tags"], list)
            or not all(isinstance(tag, str) for tag in data["tags"])
            or type(data["pip"]) is not bool
            or type(data["venv"]) is not bool
        ):
            raise ValueError
        return data
    except (KeyError, ValueError, TypeError):
        raise ValueError(
            "无法核对目标空间和依赖安装能力，请检查解释器和部署目录"
        ) from None


def _wheel_names(fs, folder):
    """Only the immediate children of an approved directory are wheel candidates."""
    if not stat.S_ISDIR(fs.canonical(folder).st_mode):
        raise ValueError("目标 wheel 目录无效")
    entries = (
        (e.filename for e in fs.ftp.listdir_iter(str(folder)))
        if fs.remote
        else (e.name for e in folder.iterdir())
    )
    for count, name in enumerate(entries, 1):
        if count > MAX_ENTRIES:
            raise ValueError("wheel 目录文件过多，请按应用拆分目录")
        if re.fullmatch(r"[a-zA-Z0-9_.+!-]+\.whl", name):
            yield name


def _hashes(clean):
    pins = {}
    for line in clean.decode().splitlines():
        pin, *hashes = line.split(" --hash=sha256:")
        pins[pin.split("==")[0]] = {h.lower() for h in hashes}
    return pins


def _verify_wheels(report, clean, tags, names, read_wheel, *, cached=False):
    """Rank against the target's tags, never the console host's tags."""
    approved = _hashes(clean)
    ranks = {tag: i for i, tag in enumerate(tags)}
    by_pin = {}
    for filename in names:
        try:
            name, version, build, offered = parse_wheel_filename(filename)
        except InvalidWheelFilename:
            continue
        if name not in approved:
            continue
        rank = min(
            (ranks.get(str(tag), len(ranks)) for tag in offered), default=len(ranks)
        )
        # Some distributions split pip's vendored tag library from ensurepip.
        # Prefer a universal Python 3 build in that case. Leave native tags
        # unconfirmed for the target installer to decide.
        if not ranks and any(str(tag) == "py3-none-any" for tag in offered):
            rank = -1
        by_pin.setdefault((name, version), []).append((rank, build, filename))
    chosen = {}
    failures = []
    for row in report["packages"]:
        row.update(verified=None, bytes=None, elapsedMs=None, cacheHit=False)
        name = row["name"]
        options = by_pin.get((name, Version(row["version"])), [])
        if not options:
            row["compatibility"] = "missing"
            failures.append(("missing", name))
            continue
        choices = [item for item in options if not ranks or item[0] < len(ranks)]
        if not choices:
            row["compatibility"] = "incompatible"
            failures.append(("platform", name))
            continue
        row["cacheHit"] = cached
        started = time.monotonic()
        for rank, _, filename in sorted(choices):
            size, sha = read_wheel(filename)
            row.update(
                bytes=size,
                verified=sha in approved[name],
                compatibility="compatible" if ranks or rank == -1 else "unknown",
            )
            if row["verified"]:
                chosen[name] = (filename, sha)
                break
        row["elapsedMs"] = round((time.monotonic() - started) * 1000, 2)
        if not row["verified"]:
            failures.append(("hash", name))
    if failures:
        code, package = failures[0]
        raise DependencyError(report, code, package)
    return chosen


def _verify_directory(fs, folder, report, clean, tags, cached):
    def read(name):
        path = folder / name
        attr = fs.canonical(path)
        if not attr or not stat.S_ISREG(attr.st_mode):
            raise ValueError("wheel 文件已变化，请重新预检")
        return attr.st_size, fs.sha(path)

    try:
        return _verify_wheels(
            report, clean, tags, _wheel_names(fs, folder), read, cached=cached
        )
    except FileNotFoundError:
        raise DependencyError(
            report, "missing", report["packages"][0]["name"]
        ) from None


def preflight(a, fs, root, path, env, packages, clean, lock_sha, phase):
    """Read-only capacity and artifact checks. A cold index is never queried here."""
    dep = a["delivery"]["dependencies"]
    source_name = dep["source"] if packages else "stdlib"
    target = _target(a, fs, root / "releases", packages)
    report = dict(
        phase=phase,
        lockSha=lock_sha,
        python=env["python_full_version"],
        platform=env["platform"],
        source=source_name,
        downloadBytes=None if source_name == "pypi" else 0,
        freeBytes=target["free"],
        packages=[
            dict(
                name=k,
                version=v,
                source=source_name,
                cacheHit=False,
                compatibility="unknown",
                bytes=None,
                verified=None,
                installed=None,
                elapsedMs=None,
            )
            for k, v in sorted(packages.items())
        ],
    )
    tags = target["tags"]
    with python_archive(a, path) as (files, reader):
        report["requiredBytes"] = sum(_size(i) for i in files.values()) + ENV_RESERVE
        if report["freeBytes"] < report["requiredBytes"]:
            raise DependencyError(report, "disk")
        if not target["venv"]:
            raise DependencyError(report, "venv")
        if packages and not target["pip"]:
            raise DependencyError(report, "pip")
        if source_name == "offline":

            def read(name):
                member = files["wheels/" + name]
                with reader(member) as stream:
                    return _size(member), digest(stream)

            names = (k[7:] for k in files if re.fullmatch(r"wheels/[^/]+\.whl", k))
            _verify_wheels(report, clean, tags, names, read)
    if source_name == "wheelhouse":
        _verify_directory(fs, fs.Path(dep["wheel_dir"]), report, clean, tags, False)
    elif source_name == "pypi":
        folder = _cache(a, root, env, clean)
        if fs.info(folder):
            report["downloadBytes"] = 0
            _verify_directory(fs, folder, report, clean, tags, True)
    return report, tags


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
            sum(_size(i) for i in files.values()) + ENV_RESERVE,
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
            expected = _size(member)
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


def _diagnose(report, output, default):
    """Use output only to select a fixed issue and a name already in the lock."""
    text = output.lower()
    markers = (
        ("disk", ("no space left", "errno 28", "disk quota exceeded")),
        ("hash", ("do not match the hashes", "hash mismatch", "expected sha256")),
        (
            "source",
            (
                "newconnectionerror",
                "connection error",
                "connection broken",
                "retrying",
                "sslerror",
                "certificate verify failed",
                "could not fetch url",
                "read timed out",
                "network is unreachable",
                "connection refused",
                "401 client error",
                "403 client error",
            ),
        ),
        (
            "platform",
            (
                "is not a supported wheel",
                "platform mismatch",
                "requires a different python",
                "unsupported wheel",
                "requires-python",
            ),
        ),
        ("missing", ("could not find a version", "no matching distribution")),
    )
    code = next(
        (code for code, patterns in markers if any(word in text for word in patterns)),
        default,
    )
    package = ""
    if code in {"missing", "hash", "platform", "install", "check"}:
        names = {row["name"] for row in report["packages"]}
        for token in re.findall(r"[a-z0-9][a-z0-9_.-]*", text):
            name = canonicalize_name(token.strip("."))
            if name in names:
                package = name
                break
        if not package and len(names) == 1:
            package = next(iter(names))
        for row in report["packages"]:
            if row["name"] == package:
                if code == "hash":
                    row["verified"] = False
                elif code in {"missing", "platform"}:
                    row["compatibility"] = (
                        "missing" if code == "missing" else "incompatible"
                    )
                if default == "install":
                    row["installed"] = False
    return DependencyError(report, code, package)


def _pip(fs, python, args, report, default):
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
        "--quiet",
        *args,
    ]
    try:
        code, output = fs.command(cmd, timeout=600, limit=65536)
    except TimeoutError:
        raise DependencyError(report, default) from None
    if code:
        raise _diagnose(report, output, default)


def _directory(fs, path):
    if not fs.info(path):
        fs.mkdir(path, 0o700)
    if not stat.S_ISDIR(fs.canonical(path).st_mode):
        raise ValueError("依赖缓存位置必须是独立目录")


def install(a, fs, directory, env, packages, clean, note, report, tags):
    dep = a["delivery"]["dependencies"]
    venv = directory / ".venv"
    note("创建独立的候选环境 " + directory.name + "/.venv")
    flags = [] if packages else ["--without-pip"]
    code, output = fs.command(
        [a["delivery"]["python"], "-I", "-B", "-m", "venv", "--copies", *flags, venv],
        timeout=180,
    )
    if code:
        raise _diagnose(report, output, "pip" if "ensurepip" in output else "venv")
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
    args = ["--no-deps", "--require-hashes", "--only-binary=:all:", "-r"]
    wheels = directory / "app" / "wheels"
    cached = False
    chosen = None
    if dep["source"] == "pypi":
        root = directory.parent.parent
        _directory(fs, root / "cache")
        cache = root / "cache" / "wheels"
        _directory(fs, cache)
        index = a.get("_index") or "https://pypi.org/simple"
        wheels = _cache(a, root, env, clean)
        if fs.info(wheels):
            cached = True
            report["downloadBytes"] = 0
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
                    lock,
                ],
                report,
                "source",
            )
            chosen = _verify_directory(fs, temp, report, clean, tags, False)
            report["downloadBytes"] = sum(row["bytes"] for row in report["packages"])
            fs.move(temp, wheels)
    elif dep["source"] == "wheelhouse":
        wheels = fs.Path(dep["wheel_dir"])
        if not stat.S_ISDIR(fs.canonical(wheels).st_mode):
            raise ValueError("目标 wheel 目录无效")
        note("从目标上已登记的只读 wheel 目录核验并安装")
    else:
        note("仅使用源码包内的 wheels/ 离线安装，不访问网络")
    if chosen is None:
        chosen = _verify_directory(fs, wheels, report, clean, tags, cached)
    # Pin the exact verified files, so pip can't choose another build from
    # the same directory. Only local absolute paths generated here are used.
    selected = directory / "wheels.install.txt"
    with fs.create(selected) as stream:
        for name, (filename, sha) in chosen.items():
            uri = "file://" + quote(str(wheels / filename))
            stream.write(f"{name} @ {uri} --hash=sha256:{sha}\n".encode())
    note(f"已逐包核验 {len(chosen)} 个 wheel，开始离线安装")
    started = time.monotonic()
    try:
        _pip(
            fs,
            python,
            ["install", "--no-index", "--no-compile", *args, selected],
            report,
            "install",
        )
    finally:
        report["installElapsedMs"] = round((time.monotonic() - started) * 1000, 2)
    actual = inventory(a, fs, venv)
    for row in report["packages"]:
        row["installed"] = actual.get(row["name"]) == row["version"]
    _pip(fs, python, ["check"], report, "check")
    expected = {
        k: v
        for k, v in actual.items()
        if k in packages or k not in ("pip", "setuptools", "wheel")
    }
    if expected != packages:
        bad = next(
            (row["name"] for row in report["packages"] if not row["installed"]), ""
        )
        raise DependencyError(report, "install", bad)
    note(f"pip check 通过，已确认 {len(packages)} 个锁定依赖")
    return {k: v for k, v in actual.items() if k not in packages}
