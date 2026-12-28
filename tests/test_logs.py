"""Local reader, permission boundaries, incremental cursors and snapshot search."""

import os

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fastlog import logs


@pytest.fixture
def site(tmp_path):
    host = {"id": "here", "transport": "local"}
    source = {
        "id": "app",
        "path": str(tmp_path),
        "host": "here",
        "pattern": "*.log,*.log.*",
    }
    cfg = {"sources": [source], "hosts": [host]}
    rights = {"read": True, "download": True}

    def user():
        if not rights["read"]:
            raise HTTPException(401)

    def download():
        if not rights["download"]:
            raise HTTPException(403)

    app = FastAPI()
    app.include_router(logs.router(lambda: cfg, user, download))
    with TestClient(app) as client:

        def get(url, file="app.log", status=200, **params):
            result = client.get(
                f"/api/{url}", params={"source_id": "app", "file": file, **params}
            )
            assert result.status_code == status, result.text[:200]
            return result

        yield get, host, source, rights


def test_login_and_download_are_independent(site, tmp_path):
    get, _, _, rights = site
    (tmp_path / "app.log").write_bytes(b"line\n")
    rights["read"] = False
    for name in ["files", "tail", "increment", "download", "export", "search"]:
        get(name, status=401)
    rights["read"] = True
    rights["download"] = False
    assert get("tail").json()["content"] == "line\n"
    get("download", status=403)
    get("export", keyword="line", status=403)
    rights["download"] = True
    get("export", status=400)
    raw = get("download")
    assert raw.content == b"line\n" and raw.headers["content-length"] == "5"
    assert get("export", keyword="line").content == b"line\n"


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_preview_empty_miss_budget_and_two_lines(site, tmp_path, eol):
    _, host, source, _ = site
    assert "目录为空" in logs.preview(source, host)["checks"][0]
    (tmp_path / "file.txt").touch()
    assert "没有匹配" in logs.preview(source, host)["checks"][0]
    expected = f"第 1 行{eol}第 2 行{eol}"
    (tmp_path / "app.log").write_bytes(("hidden" + eol + expected).encode("utf-8"))
    assert logs.preview(source, host)["content"] == expected
    for i in range(110):
        (tmp_path / f"{i}.txt").touch()
    page = logs.preview({**source, "pattern": "*.nothing"}, host)
    assert page["truncated"] and page["scanned"] == 100
    assert "未完整扫描" in page["checks"][0]


def test_one_level_and_rotation_pagination(site, tmp_path):
    get, *_ = site
    names = ["app.log", "app.log.1", "app-2026-02-03.log", "nested/app.log"]
    (tmp_path / "nested" / "deeper").mkdir(parents=True)
    for name in [*names, "nested/deeper/app.log", "app.conf"]:
        (tmp_path / name).write_text("12:32:57 在线\n", encoding="utf-8")
    page = get("files").json()
    rows = {r["file"]: r for r in page["files"]}
    assert rows.keys() == set(names)
    assert rows["app.log"]["head"] and rows["app.log"]["log_time"] == "12:32:57"
    assert not rows["app.log.1"]["head"]
    assert rows["nested/app.log"]["head"]
    seen, offset = [], 0
    while offset is not None:
        page = get("files", offset=offset, limit=1).json()
        seen.extend(row["file"] for row in page["files"])
        offset = page["next_offset"]
    assert sorted(seen) == sorted(names)
    for name in [
        "nested/deeper/app.log",
        "/app.log",
        "..\\app.log",
        "../app.log",
        "a:stream.log",
        "a//b.log",
    ]:
        get("tail", file=name, status=400)
    get("tail", file="app.conf", status=403)
    get("tail", file="missing.log", status=404)


def test_no_symlinks_or_special_files(site, tmp_path):
    get, *_ = site
    (tmp_path / "app.conf").write_bytes(b"conf")
    try:
        (tmp_path / "app.log").symlink_to(tmp_path / "app.conf")
    except OSError:
        pytest.skip("Windows symlink privilege unavailable")
    assert get("files").json()["files"] == []
    get("download", status=403)
    get("tail", status=403)
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "pipe.log")
        get("tail", file="pipe.log", status=403)


@pytest.mark.parametrize("codec", ["utf-8", "utf-8-sig", "gbk", "gb2312"])
def test_byte_cursor_and_reset(site, tmp_path, codec):
    get, _, source, _ = site
    source["encoding"] = codec.upper()
    file = tmp_path / "app.log"
    data = "第一行\n今天".encode(codec)
    file.write_bytes(data[:-1])
    tail = get("tail", lines=1).json()
    assert tail["content"] == "今"
    with file.open("ab") as out:
        out.write(data[-1:])
    result = get("increment", offset=tail["next_offset"], cursor=tail["cursor"]).json()
    assert not result["reset"] and result["content"] == "天"
    file.write_bytes(b"new file of even greater size")
    assert get(
        "increment", offset=result["next_offset"], cursor=result["cursor"]
    ).json()["reset"]


def test_search_context_time_export_and_snapshot(site, tmp_path):
    get, *_ = site
    file = tmp_path / "app.log"
    head = "2026-02-01 18:45:11 INFO start\n"
    error = "2026-02-01 18:45:12,036 ERROR request\n"
    rest = "    at code.java\n2026-02-01 18:45:13 INFO done\n"
    file.write_text(head + error + rest, encoding="utf-8", newline="")
    search = get("search", keyword="error", ignore_case=True).json()
    hit = search["hits"][0]
    assert hit["offset"] == len(head)
    token = search["token"]
    at = get("search", at="18:45:12").json()["hits"][0]
    assert at["offset"] == hit["offset"]
    with file.open("ab") as out:
        out.write(b"more\n")
    context = get("search", radius=20, offset=hit["offset"], token=token).json()
    assert context == {"before": head, "match": error, "after": rest}
    start, end = "2026-02-01T18:45:12", "2026-02-01T18:45:12.9"
    assert (
        get("export", start=start, end=end).content.decode()
        == error + "    at code.java\n"
    )
    get("search", start=end, end=start, status=400)
    get("search", at="30:30", status=400)
    file.write_bytes(b"replacement" * 200)
    get("search", keyword="error", token=token, status=409)


def test_large_file_is_bounded_and_search_resume(site, tmp_path):
    get, *_ = site
    file = tmp_path / "app.log"
    file.write_bytes(b"2026-02-01 18:45:01 start\n" + b"line\n" * 220000)
    assert get("tail", lines=5000).json()["truncated"]
    assert get("increment", offset=0).json()["next_offset"] == logs.READ_LIMIT
    start = "2026-02-01T18:45"
    first = get("search", keyword="line", start=start).json()
    assert len(first["hits"]) == 100 and first["carry"]
    second = get(
        "search",
        keyword="line",
        offset=first["next_offset"],
        token=first["token"],
        start=start,
        carry=first["carry"],
    ).json()
    assert second["hits"][0]["offset"] == first["next_offset"]
    file.write_bytes(b"x" * (logs.READ_LIMIT + 1))
    get("search", keyword="x", status=422)
