"""Package a committed source snapshot from this repository only."""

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
    digest = hashlib.sha256(body).hexdigest()
    dest.with_suffix(".zip.sha256").write_text(
        digest + "  " + dest.name + "\n", encoding="ascii"
    )
    print(dest.name, len(names), "files", digest)


if __name__ == "__main__":
    build()
