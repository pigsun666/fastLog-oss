"""Package a committed source snapshot from this repository only."""

import base64
import hashlib
import io
import re
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"fastlog", "static", "tests", "scripts", "docs", "examples", ".github"}
TOP = {
    "README.md",
    "Dockerfile",
    "compose.yaml",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    ".dockerignore",
    ".gitattributes",
    ".gitignore",
    "Demo-Python.command",
    "Start-FastLog-OSS.command",
    "Demo-Adoption.command",
}


def standalone_guide(archive, prefix):
    """Use the exact archived guide sources. No runtime or web server required."""

    def source(name):
        return archive.read(f"{prefix}/static/{name}").decode("utf-8")

    html = source("guide.html")
    icon = base64.b64encode(source("mark.svg").encode()).decode("ascii")
    for old, replacement in [
        ('href="mark.svg"', f'href="data:image/svg+xml;base64,{icon}"'),
        ('src="mark.svg"', f'src="data:image/svg+xml;base64,{icon}"'),
        (
            '<link rel="stylesheet" href="guide.css">',
            f"<style>{source('guide.css')}</style>",
        ),
        ('<script src="guide.js" defer></script>', ""),
        ("</body>", f"<script>{source('guide.js')}</script></body>"),
    ]:
        if html.count(old) != 1:
            raise ValueError(f"Guide template changed: {old}")
        html = html.replace(old, replacement)
    return html


def tree_names(raw):
    """Parse git ls-tree -z, without shell quoting or platform newline handling."""
    return [item.decode("utf-8") for item in raw.split(b"\0") if item]


def verify_archive(archive, prefix, names):
    expected = {f"{prefix}/{name}" for name in names}
    actual = [item.filename for item in archive.infolist() if not item.is_dir()]
    if set(actual) != expected or len(actual) != len(expected) or archive.testzip():
        raise ValueError("打包内容不完整，请检查 Git 快照和压缩包")
    for name in names:
        if not name.endswith((".command", ".sh", ".bat", ".ps1", ".service")):
            continue
        path = f"{prefix}/{name}"
        raw = archive.read(path)
        if name.endswith((".bat", ".ps1")):
            stripped = raw.replace(b"\r\n", b"")
            if b"\n" in stripped or b"\r" in stripped or b"\r\n" not in raw:
                raise ValueError(f"Windows 脚本需要 CRLF 换行 · {name}")
        elif b"\r" in raw or b"\n" not in raw:
            raise ValueError(f"此文件需要 LF 换行 · {name}")
        if name.endswith((".command", ".sh")):
            mode = archive.getinfo(path).external_attr >> 16
            if not mode & 0o100 or not raw.startswith(b"#!"):
                raise ValueError(f"启动脚本缺少执行权限或首行解释器 · {name}")


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    text = git("show", "HEAD:fastlog/__init__.py").decode()
    version = re.search(r'__version__ = "([0-9.]+)"', text)[1]
    prefix = f"FastLog-OSS-{version}"
    dest = ROOT / "dist" / (prefix + ".zip")
    dest.parent.mkdir(exist_ok=True)
    names = tree_names(git("ls-tree", "-r", "--name-only", "-z", "HEAD"))
    for name in names:
        p = PurePosixPath(name)
        if (
            (name not in TOP and p.parts[0] not in ALLOWED)
            or p.name in {"config.yaml", ".active.yaml", ".admin.json"}
            or p.name.startswith(".env")
            or p.suffix in {".log", ".pem", ".key", ".pfx", ".pyc", ".zip"}
        ):
            raise ValueError(f"Unexpected package member: {name}")
    body = git("archive", "--format=zip", "--prefix=" + prefix + "/", "HEAD")
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        verify_archive(z, prefix, names)
        html = standalone_guide(z, prefix)
    dest.write_bytes(body)
    guide = dest.with_name(prefix + "-接入指引.html")
    guide.write_text(html, encoding="utf-8", newline="\n")
    digest = hashlib.sha256(body).hexdigest()
    dest.with_suffix(".zip.sha256").write_text(
        digest + "  " + dest.name + "\n", encoding="ascii"
    )
    print(dest.name, len(names), "files", digest)


if __name__ == "__main__":
    build()
