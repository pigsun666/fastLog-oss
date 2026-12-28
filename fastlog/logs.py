"""Read-only, bounded file logs on local disks or SSH/SFTP hosts."""

from __future__ import annotations

import codecs
import fnmatch
import hashlib
import os
import stat
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import BoundedSemaphore
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import hosts, log_search

READ_LIMIT = 1024 * 1024
PAGE_BUDGET = 1000
REMOTE_SLOTS = BoundedSemaphore(8)
ENCODINGS = {"utf-8", "utf-8-sig", "gbk", "gb2312"}


def _iso(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def _codec(source, requested=None):
    encoding = (requested or source.get("encoding") or "utf-8").lower()
    if encoding not in ENCODINGS:
        raise ValueError("不支持的日志编码")
    return encoding


def _component(name):
    return (
        name not in ("", ".", "..")
        and not any(c in name for c in "/\\:")
        and all(ord(c) >= 32 for c in name)
    )


def _patterns(source):
    value = source.get("pattern") or "*.log"
    if isinstance(value, str):
        value = [p.strip() for p in value.split(",")]
    if not value or not all(_component(p) for p in value):
        raise ValueError("请输入有效的文件名匹配规则")
    return value


def _decode(data, encoding):
    # Hold incomplete characters for the next poll, never advance past them.
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    text = decoder.decode(data, final=False)
    return text, len(data) - len(decoder.getstate()[0])


def _cursor(handle, attrs, end):
    start = max(0, end - 256)
    handle.seek(start)
    buf = handle.read(end - start)
    return f"{attrs.st_dev}-{attrs.st_ino}-" + hashlib.sha256(buf).hexdigest()


def _tail(handle, lines, codec, budget=READ_LIMIT):
    attrs = hosts.handle_stat(handle)
    size = attrs.st_size
    position, newlines = size, 0
    blocks = []
    while position and budget and newlines <= lines:
        amount = min(65536, budget, position)
        position -= amount
        handle.seek(position)
        block = handle.read(amount)
        if len(block) != amount:
            raise HTTPException(409, "读取期间日志发生了截断，请刷新")
        blocks.append(block)
        budget -= amount
        newlines += block.count(b"\n")
    data = b"".join(reversed(blocks))
    selected = b"".join(data.splitlines(keepends=True)[-lines:])
    text, count = _decode(selected, codec)
    end = size - len(selected) + count
    return {
        "content": text,
        "encoding": codec,
        "next_offset": end,
        "file_size": size,
        "cursor": _cursor(handle, attrs, end),
        "truncated": position > 0 or len(selected) < len(data),
        "last_modified": _iso(attrs.st_mtime),
        "log_time": log_search.latest_stamp(text),
    }


def _increment(handle, codec, offset, cursor):
    attrs = hosts.handle_stat(handle)
    # Paramiko SFTPFile.seek() returns None, unlike io.BytesIO and local files.
    size = attrs.st_size
    if offset > size or (cursor and cursor != _cursor(handle, attrs, offset)):
        return dict(_tail(handle, 1000, codec), reset=True)
    handle.seek(offset)
    data = handle.read(min(size - offset, READ_LIMIT))
    if not data and offset < size:
        raise HTTPException(409, "日志正在轮转，请重新读取")
    text, count = _decode(data, codec)
    end = offset + count
    return {
        "content": text,
        "encoding": codec,
        "next_offset": end,
        "file_size": size,
        "reset": False,
        "cursor": _cursor(handle, attrs, end),
        "truncated": offset + len(data) < size,
        "last_modified": _iso(attrs.st_mtime),
        "log_time": log_search.probe(handle, codec, end) if count else None,
    }


class Reader:
    """Only the configured root, regular matching files and one subdirectory."""

    def __init__(self, source, ftp=None):
        self.ftp = ftp
        self.patterns = _patterns(source)
        self.encoding = _codec(source)
        raw = source["path"]
        if ftp is None:
            root = Path(raw)
            if (
                not root.is_absolute()
                or root.is_symlink()
                or getattr(root, "is_junction", lambda: False)()
            ):
                raise ValueError("请使用本机绝对目录，禁止链接")
            self.root = root.resolve(strict=True)
            if not self.root.is_dir():
                raise ValueError("日志目录不存在")
        else:
            self.root = PurePosixPath(raw)
            if (
                not raw.startswith("/")
                or raw.startswith("//")
                or ".." in self.root.parts
                or "\\" in raw
            ):
                raise ValueError("请使用远程绝对目录")
            if ftp.normalize(raw) != str(self.root) or not stat.S_ISDIR(
                ftp.lstat(raw).st_mode
            ):
                raise ValueError("远程目录不存在或包含链接")
        if self.root == self.root.parent:
            raise ValueError("请指定独立的日志目录")

    def _matches(self, name):
        return any(fnmatch.fnmatchcase(name, p) for p in self.patterns)

    def _resolve(self, relative, directory=False):
        parts = relative.split("/")
        if not 1 <= len(parts) <= (1 if directory else 2) or not all(
            map(_component, parts)
        ):
            raise HTTPException(400, "日志文件路径无效")
        if not directory and not self._matches(parts[-1]):
            raise HTTPException(403, "不允许访问该文件类型")
        path = self.root.joinpath(*parts)
        if self.ftp is None:
            if os.name == "nt" and any(
                p.endswith((".", " ")) or PureWindowsPath(p).is_reserved()
                for p in parts
            ):
                raise HTTPException(400, "日志文件路径无效")
            if path.resolve(strict=True) != path or path.is_symlink():
                raise HTTPException(403, "日志目录不允许链接")
            mode = path.lstat().st_mode
        else:
            if len(parts) > 1 and not stat.S_ISDIR(
                self.ftp.lstat(str(path.parent)).st_mode
            ):
                raise HTTPException(403, "远程日志目录不允许链接")
            if self.ftp.normalize(str(path)) != str(path):
                raise HTTPException(403, "远程日志目录不允许链接")
            mode = self.ftp.lstat(str(path)).st_mode
        if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
            raise HTTPException(403, "仅可访问普通文件或目录")
        return path

    @contextmanager
    def open(self, relative):
        path = self._resolve(relative)

        def opener(name, flags):
            return os.open(
                name,
                flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            )

        with ExitStack() as stack:
            if self.ftp is None:
                handle = stack.enter_context(open(path, "rb", opener=opener))
            else:
                handle = stack.enter_context(
                    self.ftp.open(str(path), "rb", bufsize=65536)
                )
                handle.name = str(path)
            if not stat.S_ISREG(hosts.handle_stat(handle).st_mode):
                raise HTTPException(403, "只允许读取普通文件")
            yield handle

    def _entries(self, path):
        if self.ftp is None:
            with os.scandir(path) as folder:
                for entry in folder:
                    try:
                        yield entry.name, entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
        else:
            # One response at a time lets us stop early and probe another path
            # without discarding pipelined READDIR responses.
            for row in self.ftp.listdir_iter(str(path), read_aheads=1):
                yield row.filename, row

    def _walk(self):
        for name, attrs in self._entries(self.root):
            if not _component(name):
                continue
            yield name, attrs
            if stat.S_ISDIR(attrs.st_mode):
                try:
                    child = self._resolve(name, directory=True)
                    for item, meta in self._entries(child):
                        if _component(item):
                            yield name + "/" + item, meta
                except (PermissionError, FileNotFoundError):
                    continue

    def page(self, offset=0, limit=100, preview=False):
        budget = 100 if preview else max(limit, PAGE_BUDGET)
        rows, index, more = [], 0, False
        deadline = time.monotonic() + (5 if preview else 15)
        for relative, attrs in self._walk():
            if time.monotonic() >= deadline:
                if index <= offset:
                    raise TimeoutError
                more = True
                break
            if index < offset:
                index += 1
                continue
            if len(rows) >= limit or index - offset >= budget:
                more = True
                break
            index += 1
            name = relative.split("/")[-1]
            if not self._matches(name) or not stat.S_ISREG(attrs.st_mode):
                continue
            rows.append(
                {
                    "file": relative,
                    "name": name,
                    "size": attrs.st_size,
                    "last_modified": _iso(attrs.st_mtime),
                }
            )
        if not preview:
            probes = 3 if self.ftp is not None else log_search.PROBE_COUNT
            rows = log_search.rank_files(rows, self.open, self.encoding, probes)
        return {
            "files": rows,
            "next_offset": index if more else None,
            "truncated": more,
            "scanned": index,
        }


@contextmanager
def _reader(source, host):
    if host["transport"] == "local":
        yield Reader(source)
        return
    if not REMOTE_SLOTS.acquire(timeout=1):
        raise HTTPException(503, "远程日志读取繁忙，请稍后重试")
    try:
        with hosts.sftp(host, source["account"]) as ftp:
            yield Reader(source, ftp)
    finally:
        REMOTE_SLOTS.release()


def preview(source, h):
    """Explicit read-only sample; saving a draft never calls this."""
    try:
        with _reader(source, h) as reader:
            page = reader.page(limit=3, preview=True)
            files = page["files"]
            text = ""
            if files:
                with reader.open(files[0]["file"]) as handle:
                    text = _tail(handle, 2, reader.encoding, 8192)["content"]
                names = "、".join(row["file"] for row in files)
                message = f"目录可读，已取样 {len(files)} 个文件 · {names}"
            elif page["truncated"]:
                message = "目录可读，抽样范围内没有匹配的文件，未完整扫描"
            elif page["scanned"]:
                message = "目录可读，没有匹配的文件"
            else:
                message = "目录可读，目录为空"
            return dict(page, checks=[message], content=text)
    except PermissionError as exc:
        raise ValueError("没有读取此日志目录或样例文件的权限") from exc
    except (HTTPException, *hosts.SSH_ERRORS) as exc:
        raise ValueError("日志目录或文件不可读取，请确认路径、连接和权限") from exc


@contextmanager
def _api_errors():
    try:
        yield
    except PermissionError as exc:
        raise HTTPException(403, "无读取权限") from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "目录或日志文件不存在") from exc
    except (ValueError, OverflowError, RuntimeError) as exc:
        raise HTTPException(400, "路径、编码、时间或游标无效") from exc
    except hosts.SSH_ERRORS as exc:
        raise HTTPException(503, "读取失败，请检查日志来源并重试") from exc


@contextmanager
def _source(cfg, source_id):
    with _api_errors():
        src = next((s for s in cfg["sources"] if s["id"] == source_id), None)
        if not src:
            raise HTTPException(404, "未配置的日志来源")
        host = next((h for h in cfg["hosts"] if h["id"] == src["host"]), None)
        if not host:
            raise HTTPException(400, "日志主机未配置")
        with _reader(src, host) as reader:
            yield src, reader


class _FileStream(StreamingResponse):
    """Release both the file and SSH session if the browser stops the stream."""

    def __init__(self, stack, chunks, filename, size):
        self.stack = stack
        super().__init__(
            chunks,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(filename),
                "Cache-Control": "no-store",
            },
        )

        if size is not None:
            self.headers["Content-Length"] = str(size)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self.stack.close)


def _stream(cfg, source_id, file, encoding=None, filters=None):
    with ExitStack() as stack:
        src, reader = stack.enter_context(_source(cfg, source_id))
        handle = stack.enter_context(reader.open(file))
        codec = _codec(src, encoding)
        size = hosts.handle_stat(handle).st_size

        def chunks():
            offset, carry = 0, ""
            while offset < size:
                if filters is None:
                    part = handle.read(min(256 * 1024, size - offset))
                    if not part:
                        raise EOFError("下载期间日志发生截断")
                    offset += len(part)
                    yield part
                else:
                    data = log_search.scan(
                        handle, codec, size, offset, carry=carry, export=True, **filters
                    )
                    offset, carry = data["next_offset"], data["carry"]
                    yield data["output"].encode("utf-8")

        iterator = chunks()
        # Fail bad filters or unreadable files before sending response headers.
        first = next(iterator, b"")

        def output():
            yield first
            yield from iterator

        filename = file.split("/")[-1] + (".matches.txt" if filters is not None else "")
        return _FileStream(
            stack.pop_all(), output(), filename, size if filters is None else None
        )


def router(get_cfg, user, download):
    api = APIRouter(prefix="/api", dependencies=[Depends(user)])

    @api.get("/files")
    def files(
        source_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=500),
    ):
        with _source(get_cfg(), source_id) as (_, reader):
            return reader.page(offset, limit)

    @api.get("/tail")
    def tail(
        source_id: str,
        file: str,
        lines: int = Query(1000, ge=1, le=5000),
        encoding: str = "",
    ):
        with (
            _source(get_cfg(), source_id) as (src, reader),
            reader.open(file) as handle,
        ):
            return dict(_tail(handle, lines, _codec(src, encoding)), file=file)

    @api.get("/increment")
    def increment(
        source_id: str,
        file: str,
        offset: int = Query(ge=0),
        cursor: str = "",
        encoding: str = "",
    ):
        with (
            _source(get_cfg(), source_id) as (src, reader),
            reader.open(file) as handle,
        ):
            return dict(
                _increment(handle, _codec(src, encoding), offset, cursor), file=file
            )

    @api.get("/search")
    def search(
        source_id: str,
        file: str,
        keyword: str = Query("", max_length=256),
        at: str = "",
        start: str = "",
        end: str = "",
        ignore_case: bool = False,
        encoding: str = "",
        offset: int = Query(0, ge=0),
        token: str = "",
        carry: str = "",
        radius: int = Query(0, ge=0, le=100),
    ):
        with (
            _source(get_cfg(), source_id) as (src, reader),
            reader.open(file) as handle,
        ):
            codec = _codec(src, encoding)
            size, token = log_search.snapshot(handle, token)
            if radius:
                return log_search.context(
                    handle, codec, size, offset, radius, READ_LIMIT
                )
            return dict(
                log_search.scan(
                    handle,
                    codec,
                    size,
                    offset,
                    keyword,
                    ignore_case,
                    at,
                    start,
                    end,
                    carry,
                ),
                token=token,
            )

    @api.get("/download", dependencies=[Depends(download)])
    def raw(source_id: str, file: str):
        return _stream(get_cfg(), source_id, file)

    @api.get("/export", dependencies=[Depends(download)])
    def export(
        source_id: str,
        file: str,
        keyword: str = Query("", max_length=256),
        start: str = "",
        end: str = "",
        ignore_case: bool = False,
        encoding: str = "",
    ):
        if not (keyword or start or end):
            raise HTTPException(400, "请输入关键词或时间范围")
        return _stream(
            get_cfg(),
            source_id,
            file,
            encoding,
            {
                "keyword": keyword,
                "start": start,
                "end": end,
                "ignore_case": ignore_case,
                "at": "",
            },
        )

    return api
