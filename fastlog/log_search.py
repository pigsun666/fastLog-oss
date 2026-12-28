"""Bounded, stateless searches over an append-only file snapshot."""

import hashlib
import os
import re
from collections import deque
from datetime import datetime, time

from fastapi import HTTPException

from .hosts import handle_stat

STAMP = re.compile(
    r"^\s*\[?(?:(\d{4}[-/]\d\d[-/]\d\d)[ T])?"
    r"((?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:[.,](\d{1,9}))?(?!\d)"
)
BLOCK = 1024 * 1024


def snapshot(handle, token):
    stat = handle_stat(handle)
    identity = f"{stat.st_dev}-{stat.st_ino}"
    if not token:
        size = stat.st_size
        key, mtime = identity, str(stat.st_mtime_ns)
    else:
        key, size, mtime, digest = token.split(":")
        size = int(size)
    if (
        key != identity
        or size < 0
        or size > stat.st_size
        or (size == stat.st_size and int(mtime) != stat.st_mtime_ns)
    ):
        raise HTTPException(409, "文件已变化，请重新搜索")
    start = max(0, size - 256)
    handle.seek(start)
    actual = hashlib.sha256(handle.read(size - start)).hexdigest()[:24]
    if token and actual != digest:
        raise HTTPException(409, "文件已变化，请重新搜索")
    return size, f"{identity}:{size}:{mtime}:{actual}"


def file_day(handle):
    name = os.path.basename(str(handle.name))
    for y, m, d in re.findall(r"(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})", name):
        try:
            return datetime(int(y), int(m), int(d)).date().isoformat()
        except ValueError:
            continue
    return datetime.fromtimestamp(handle_stat(handle).st_mtime).date().isoformat()


def scan(
    handle,
    encoding,
    size,
    offset,
    keyword,
    ignore_case,
    at,
    start="",
    end="",
    carry="",
    export=False,
):
    if offset < 0 or offset > size or not (keyword or at or start or end):
        raise HTTPException(400, "请输入关键词或定位时间")
    first = last = None
    ranged = bool(start or end)
    if ranged:
        start = (
            datetime.fromisoformat(start).isoformat(timespec="microseconds")
            if start
            else ""
        )
        end = (
            datetime.fromisoformat(end).isoformat(timespec="microseconds")
            if end
            else ""
        )
        if end and start > end:
            raise HTTPException(400, "结束时间不能早于开始时间")
        day_hint = file_day(handle)
        if carry:
            carry = datetime.fromisoformat(carry).isoformat(timespec="microseconds")
    output = []
    if at:
        target = at.strip().replace("/", "-").replace(",", ".")
        day = ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T].+", target):
            day = datetime.strptime(target[:10], "%Y-%m-%d").date().isoformat()
            target = target[11:]
        if not re.fullmatch(r"\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?", target):
            raise ValueError("时间格式错误")
        clock = time.fromisoformat(target).isoformat(timespec="microseconds")
    needle = keyword.casefold() if ignore_case else keyword
    hits = []
    handle.seek(offset)
    stop = min(size, offset + BLOCK)
    while handle.tell() < stop and len(hits) < 100:
        pos = handle.tell()
        raw = handle.readline(min(size - pos, BLOCK + 1))
        if not raw:
            raise HTTPException(409, "文件已变化，请重新搜索")
        if len(raw) > BLOCK:
            raise HTTPException(422, "单行超过 1 MB，搜索已停止，请下载原文件查看")
        line = raw.decode(encoding, "replace").rstrip("\r\n")
        if ranged:
            stamp = STAMP.match(line)
            if stamp:
                day_part, time_part, frac = stamp.groups()
                carry = (
                    (day_part or day_hint).replace("/", "-")
                    + "T"
                    + time_part
                    + "."
                    + (frac or "")[:6].ljust(6, "0")
                )
            if not carry or carry < start or (end and carry > end):
                continue
        if at:
            match = STAMP.match(line)
            if not match:
                continue
            date, hms, fraction = match.groups()
            date = (date or "").replace("/", "-")
            timestamp = hms + "." + (fraction or "")[:6].ljust(6, "0")
            last = match.group(0).strip().lstrip("[")
            first = first or last
            if day and date:
                if (date, timestamp) < (day, clock):
                    continue
            elif timestamp < clock:
                continue
            index = 0
        else:
            index = (line.casefold() if ignore_case else line).find(needle)
            if index < 0:
                continue
        if export:
            output.append(line + "\n")
            continue
        hits.append({"offset": pos, "preview": line[max(0, index - 60) : index + 180]})
        if at:
            hits[-1].update(timestamp=last, time_only=not date)
            break
    return {
        "hits": hits,
        "next_offset": handle.tell(),
        "size": size,
        "first_stamp": first,
        "last_stamp": last,
        "carry": carry,
        "output": "".join(output),
    }


def context(handle, encoding, size, offset, radius, budget):
    if offset < 0 or offset >= size:
        raise HTTPException(409, "定位已失效，请重新搜索")
    budget = min(budget, BLOCK)
    start = max(0, offset - budget)
    handle.seek(start)
    before = handle.read(offset - start).splitlines(keepends=True)
    if start and before:
        before.pop(0)
    before = deque(before[-radius:])
    middle = handle.readline(min(BLOCK, size - offset))
    rest = min(max(budget - len(middle), 0), size - handle.tell())
    after = handle.read(rest).splitlines(keepends=True)
    if handle.tell() < size and after and not after[-1].endswith(b"\n"):
        after.pop()
    after = deque(after[:radius])
    total = sum(map(len, before)) + sum(map(len, after))
    while total > budget - len(middle) and (before or after):
        total -= len(before.popleft() if len(before) > len(after) else after.pop())
    return {
        key: raw.decode(encoding, "replace")
        for key, raw in (
            ("before", b"".join(before)),
            ("match", middle),
            ("after", b"".join(after)),
        )
    }


# Match a date or a rotation index next to a known log suffix. Keep the
# directory and stream suffix (out/err/wrapper) in the key.
_ROTATION = re.compile(
    r"^(?P<stem>.*?)(?:[._-](?P<day>20\d\d[-_.]?\d\d[-_.]?\d\d))?"
    r"(?:\.(?P<index>\d{1,4}))?(?P<suffix>(?:\.(?:out|err|wrapper))?\.(?:log|txt))"
    r"(?:\.(?P<after>\d{1,4}))?$",
    re.IGNORECASE,
)
PROBE_COUNT = 32
PROBE_BYTES = 32768


def rotation_info(relative):
    folder, _, name = relative.rpartition("/")
    match = _ROTATION.fullmatch(name)
    if not match:
        return relative, "", False
    day = re.sub(r"\D", "", match["day"] or "")
    if day:
        try:
            datetime.strptime(day, "%Y%m%d")
        except ValueError:
            return relative, "", False
    base = match["stem"] + match["suffix"]
    return (
        (folder + "/" if folder else "") + base,
        day,
        bool(match["index"] or match["after"]),
    )


def latest_stamp(content):
    """Keep the clock exactly as logged. Never manufacture a display date."""
    for line in reversed(content.splitlines()):
        match = STAMP.match(line.lstrip("\ufeff"))
        if match:
            day, clock, fraction = match.groups()
            if day:
                try:
                    datetime.strptime(day.replace("/", "-"), "%Y-%m-%d")
                except ValueError:
                    continue
            return (
                (day + " " if day else "")
                + clock
                + ("." + fraction if fraction else "")
            )
    return None


def probe(handle, encoding, size):
    start = max(0, size - PROBE_BYTES)
    handle.seek(start)
    raw = handle.read(size - start)
    if start:
        raw = raw.partition(b"\n")[2]
    return latest_stamp(raw.decode(encoding, "replace"))


def _rank(row):
    stamp = row["log_time"]
    modified = row["last_modified"][:19]
    if stamp:
        if " " in stamp:
            sort_time = stamp.replace("/", "-").replace(" ", "T")
        else:
            day = row["rotation_day"]
            date = f"{day[:4]}-{day[4:6]}-{day[6:]}" if day else modified[:10]
            sort_time = date + "T" + stamp
    else:
        sort_time = modified
    return (
        row["size"] > 0,
        sort_time,
        not row["numbered"],
        not row["rotation_day"],
        row["file"],
    )


def rank_files(files, opener, encoding, probe_limit=PROBE_COUNT):
    """Only sample likely heads. Avoid opening hundreds of archives per poll."""
    groups = {}
    for row in files:
        key, day, numbered = rotation_info(row["file"])
        row.update(
            rotation_key=key,
            rotation_day=day,
            numbered=numbered,
            log_time=None,
            head=False,
        )
        groups.setdefault(key, []).append(row)
    candidates = []
    for group in groups.values():
        # The live path keeps its name across numeric and date rollovers.
        group.sort(
            key=lambda r: (
                r["size"] > 0,
                not r["numbered"],
                not r["rotation_day"],
                r["rotation_day"],
                r["last_modified"],
            ),
            reverse=True,
        )
        candidates.append(group[0])
    candidates.sort(key=_rank, reverse=True)
    for row in candidates[:probe_limit]:
        try:
            with opener(row["file"]) as handle:
                row["log_time"] = probe(handle, encoding, row["size"])
        except (OSError, ValueError, HTTPException):
            continue
    for row in candidates:
        row["head"] = True
    return sorted(
        files,
        key=lambda row: (row["head"] and row["size"] > 0, *_rank(row)),
        reverse=True,
    )
