"""Public GitHub snapshots. Import never runs a build, Git or a release."""

from __future__ import annotations

import http.client
import json
import re
import shutil
import tarfile
import tempfile
import threading
import time
import zipfile
import zlib
from contextlib import contextmanager
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile

from .engine_archive import _archive, relative
from .engine_io import BLOCK
from .packages import check_name
from .storage import uid

API = "api.github.com"
ARCHIVES = "codeload.github.com"
MAX_DOWNLOAD = 128 * 1024**2
MAX_SOURCE = 512 * 1024**2
SHA = re.compile("[0-9a-f]{40}")
TYPES = {"branch": "heads", "tag": "tags", "commit": ""}


def repository(value):
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError("请填写公开仓库地址")
    repo = (
        value.strip()
        .removeprefix("https://github.com/")
        .removesuffix("/")
        .removesuffix(".git")
    )
    if not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}", repo
    ) or repo.split("/")[1] in (".", ".."):
        raise ValueError(
            "请填写公开仓库首页，如 https://github.com/作者/仓库，不要附带分支或口令"
        )
    return repo


def reference(kind, value):
    if not isinstance(kind, str) or kind not in TYPES or not isinstance(value, str):
        raise ValueError("请选择分支、标签或提交")
    if kind == "commit":
        if not SHA.fullmatch(value.lower()):
            raise ValueError("请填写完整的 40 位提交编号")
        return value.lower()
    if (
        not 1 <= len(value) <= 255
        or ".." in value
        or "@{" in value
        or value.startswith("-")
        or value.endswith(".")
        or any(
            not s or s.startswith(".") or s.endswith(".lock") for s in value.split("/")
        )
        or any(not c.isprintable() or c in " ~^:?*[\\\\" for c in value)
    ):
        raise ValueError("请核对分支或标签名称，也可改用完整的提交编号")
    return value


@contextmanager
def _get(host, path, *, sha=False):
    # Both hosts are constants. Never send browser cookies, Git credentials
    # or tokens, and never follow a redirect supplied by a remote server.
    connection = http.client.HTTPSConnection(host, timeout=15)
    try:
        connection.request(
            "GET",
            path,
            headers={
                "User-Agent": "FastLog-OSS",
                "Accept": "application/vnd.github.sha"
                if sha
                else "application/json"
                if host == API
                else "application/zip",
            },
        )
        with connection.getresponse() as response:
            if response.status in (403, 429):
                raise ValueError("GitHub 暂时限制访问，请稍后重试或上传本地文件")
            if response.status in (404, 422):
                raise ValueError("找不到公开仓库或所选版本，请核对地址和名称")
            if response.status != 200:
                raise ValueError(
                    "GitHub 未返回所需内容，请检查仓库是否已改名或稍后重试"
                )
            yield response
    except (http.client.HTTPException, OSError):
        raise ValueError(
            "无法连接 GitHub 或下载中断，请稍后重试或使用本地文件"
        ) from None
    finally:
        connection.close()


def list_refs(repo, kind):
    if kind not in ("branch", "tag"):
        raise ValueError("请选择分支或标签")
    route = "branches" if kind == "branch" else "tags"
    with _get(API, f"/repos/{repo}/{route}?per_page=100") as response:
        data = response.read(1024**2 + 1)
    try:
        items = json.loads(data)
        if not isinstance(items, list) or len(data) > 1024**2 or len(items) > 100:
            raise ValueError
        names = [item["name"] for item in items]
        if not all(isinstance(n, str) and 0 < len(n) <= 255 for n in names):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("无法读取 GitHub 列表，请直接输入名称") from None
    return names


def resolve(repo, kind, ref):
    # Qualify the namespace so an identically named branch and tag cannot alias.
    name = ref if kind == "commit" else TYPES[kind] + "/" + ref
    with _get(
        API, f"/repos/{repo}/commits/{quote(name, safe='/')}", sha=True
    ) as response:
        commit = response.read(64).strip().decode("ascii", errors="replace")
    if not SHA.fullmatch(commit) or (kind == "commit" and ref != commit):
        raise ValueError("无法核对提交编号，请重新选择版本")
    return commit


def download(source, dest, limit):
    path = f"/{source['repo']}/zip/{source['sha']}"
    deadline = time.monotonic() + 120
    with _get(ARCHIVES, path) as response:
        length = response.getheader("Content-Length")
        if length and (not length.isdigit() or int(length) > limit):
            raise ValueError("GitHub 压缩包超过下载上限，请精简仓库或上传本地文件")
        while chunk := response.read(BLOCK):
            if time.monotonic() > deadline:
                raise ValueError("GitHub 下载超时，请重试或使用本地文件")
            if dest.tell() + len(chunk) > limit:
                raise ValueError("GitHub 压缩包超过下载上限，请精简仓库或上传本地文件")
            dest.write(chunk)
        if not dest.tell() or (length and dest.tell() != int(length)):
            raise ValueError("GitHub 下载不完整，请重试")
    dest.seek(0)


def package_name(a, commit):
    if a["mode"] == "python":
        return f"{a['id']}-{commit[:12]}.zip"
    if a["matched"] == "exact":
        return a["filename"]
    pattern = a["pattern"]
    stars = pattern.count("*")
    width = min(12, (180 - len(pattern) + stars) // max(1, stars))
    return pattern.replace("*", commit[:width]).replace("?", commit[0])


def repack(raw, out, source, ext, limit):
    """Strip GitHub's wrapper and keep only files below the requested directory."""
    directory = source["directory"]
    prefix = "" if directory == "." else directory + "/"
    try:
        with _archive(raw, "zip", site=False) as (_, files, reader):
            roots = {name.partition("/")[0] for name in files}
            if len(roots) != 1 or any("/" not in name for name in files):
                raise ValueError("无法识别 GitHub 源码的外层文件夹")
            selected = {}
            for path, item in files.items():
                name = path.split("/", 1)[1]
                if name.startswith(prefix):
                    selected[name[len(prefix) :]] = item
            if not selected:
                raise ValueError("所选文件夹没有文件，请核对仓库内的相对路径")
            if sum(item.file_size for item in selected.values()) > MAX_SOURCE:
                raise ValueError("所选文件夹解压后超过 512 MiB，请改用更小的目录")
            make_zip = ext == "zip"
            with (
                zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED)
                if make_zip
                else tarfile.open(fileobj=out, mode="w:gz")
            ) as package:
                for name, item in selected.items():
                    with reader(item) as stream:
                        if make_zip:
                            with package.open(name, "w") as target:
                                shutil.copyfileobj(stream, target, BLOCK)
                        else:
                            info = tarfile.TarInfo(name)
                            info.size = item.file_size
                            package.addfile(info, stream)
                    if out.tell() > limit:
                        raise ValueError("生成的发布包超过上限，请缩小文件夹范围")
    except (RuntimeError, zlib.error):
        raise ValueError("GitHub 源码包损坏，请重新获取") from None
    size = out.tell()
    if size > limit:
        raise ValueError("生成的发布包超过上限，请缩小文件夹范围")
    out.seek(0)
    return size


def router(queue, sessions):
    routes = APIRouter(
        prefix="/api/github", dependencies=[Depends(sessions.admin_only)]
    )
    tickets = {}
    imports = threading.BoundedSemaphore(2)

    def target(data):
        queue.cfg.ensure(data.get("rev"))
        a, h = queue.load(data.get("app"))
        if a["mode"] not in ("site", "python"):
            raise ValueError("从 GitHub 导入仅适用于静态网页和 Python 应用")
        if a["mode"] == "python" and queue.stages.records(a, h)[0]:
            raise ValueError("请先处理已准备好的版本")
        return a, min(queue.limit(), MAX_DOWNLOAD)

    @routes.post("/refs")
    def refs(data: dict):
        with queue.lock:
            target(data)
        return {"names": list_refs(repository(data.get("repo")), data.get("kind"))}

    @routes.post("/resolve")
    def check(data: dict, request: Request):
        actor = sessions.actor(request)
        with queue.lock:
            target(data)
        repo = repository(data.get("repo"))
        kind = data.get("kind")
        ref = reference(kind, data.get("ref"))
        directory = relative(data.get("directory", "."), root=True)
        commit = resolve(repo, kind, ref)
        source = dict(repo=repo, kind=kind, ref=ref, sha=commit, directory=directory)
        with queue.lock:
            a, limit = target(data)
            sessions.admin_only(request)
            name = package_name(a, commit)
            check_name(a, name)
            now = int(time.time())
            for key in list(tickets):
                if tickets[key]["expires"] <= now:
                    tickets.pop(key)
            if len(tickets) >= 64:
                raise HTTPException(429, "待确认的版本太多，请稍后再试")
            key = uid()
            expires = now + 600
            tickets[key] = dict(
                app=a["id"],
                rev=data["rev"],
                session=actor["session"],
                source=source,
                name=name,
                expires=expires,
            )
            return dict(
                ticket=key, github=source, name=name, limit=limit, expires=expires
            )

    @routes.post("/import")
    def fetch(data: dict, request: Request):
        actor = sessions.actor(request)
        with queue.lock:
            key = data.get("ticket")
            ticket = tickets.get(key) if isinstance(key, str) else None
            if (
                not ticket
                or ticket["expires"] <= time.time()
                or ticket["session"] != actor["session"]
                or ticket["app"] != data.get("app")
            ):
                raise HTTPException(409, "版本确认已失效，请重新核对")
            a, limit = target(ticket)
            if not imports.acquire(blocking=False):
                raise HTTPException(429, "已有其他导入正在进行，请稍后重试")
            tickets.pop(key)
        try:
            source = ticket["source"]
            ext = a["ext"] if a["mode"] == "site" else "zip"
            with tempfile.TemporaryFile() as raw, tempfile.TemporaryFile() as out:
                download(source, raw, limit)
                size = repack(raw, out, source, ext, limit)
                upload = UploadFile(file=out, filename=ticket["name"], size=size)
                with queue.lock:
                    sessions.admin_only(request)
                    a, limit = target(ticket)
                    return queue.packages.upload(a, upload, limit, actor, github=source)
        finally:
            imports.release()

    return routes
