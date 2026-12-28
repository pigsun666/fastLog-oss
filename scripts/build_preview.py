"""Package a committed source snapshot from this repository only."""

import base64
import hashlib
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


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    text = git("show", "HEAD:fastlog/__init__.py").decode()
    version = re.search(r'__version__ = "([0-9.]+)"', text)[1]
    prefix = f"FastLog-OSS-{version}"
    dest = ROOT / "dist" / (prefix + ".zip")
    dest.parent.mkdir(exist_ok=True)
    names = git("ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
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
    dest.write_bytes(body)
    with zipfile.ZipFile(dest) as z:
        assert z.testzip() is None
        assert all(prefix + "/" + n in z.namelist() for n in names)
        guide = dest.with_name(prefix + "-接入指引.html")
        guide.write_text(standalone_guide(z, prefix), encoding="utf-8")
    digest = hashlib.sha256(body).hexdigest()
    dest.with_suffix(".zip.sha256").write_text(
        digest + "  " + dest.name + "\n", encoding="ascii"
    )
    print(dest.name, len(names), "files", digest)


if __name__ == "__main__":
    build()
