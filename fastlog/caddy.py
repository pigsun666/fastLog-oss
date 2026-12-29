"""Read a single named Caddy file or a caller-supplied copy for this request."""

from __future__ import annotations

import ipaddress
import re
from copy import deepcopy
from pathlib import PurePosixPath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from . import adoption_schema, discovery, engine, schema
from .caddy_routes import MAX_CONFIG, address, parse
from .engine_io import Endpoint
from .hosts import SSH_ERRORS

EXAMPLE = """orders.example.com {
    reverse_proxy 127.0.0.1:8000
}
shop.example.com, www.example.com {
    handle_path /api/* {
        reverse_proxy api:8080
    }
    handle {
        root * /srv/shop/dist
        file_server
    }
}
reports.example.com {
    reverse_proxy {$REPORTS_BACKEND}
}
"""


class ServerFile(schema.Model):
    source: Literal["server"]
    rev: str
    host: schema.ID
    account: schema.Name
    path: str


class Copy(schema.Model):
    source: Literal["copy"]
    rev: str
    host: schema.ID | None = None
    text: Annotated[str, Field(max_length=MAX_CONFIG)]


class Example(schema.Model):
    source: Literal["example"]
    rev: str


Selection = Annotated[ServerFile | Copy | Example, Field(discriminator="source")]


def _check_path(value, host, store):
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or len(path.parts) < 3
        or path.as_posix() != value
        or ".." in path.parts
        or value.startswith("//")
        or "\\" in value
        or not value.isprintable()
        or not re.fullmatch(
            r"(?:Caddyfile|caddy\.json|[\w.-]+\.caddy(?:file|\.json)?)", path.name, re.I
        )
    ):
        raise ValueError(
            "请指定配置文件的完整路径，如 /etc/caddy/Caddyfile。其他文件名可以选择文件副本"
        )
    try:
        schema.path_check(value, host, store)
    except (RuntimeError, OSError, ValueError):
        raise ValueError(
            "请使用独立于 FastLog 程序和数据目录的文件，路径不能含链接"
        ) from None


def _read(host, selection):
    try:
        with Endpoint({"account": selection.account}, host) as fs:
            path = fs.Path(selection.path)
            with discovery._open_folder(fs, path.parent) as fd:
                data = discovery._sample(
                    fs, path.parent, fd, path.name, limit=MAX_CONFIG + 1
                )
    except (*SSH_ERRORS, ValueError, RuntimeError):
        raise ValueError(
            "无法读取指定文件，请核对路径、账号权限和连接。文件和上级目录不能是链接"
        ) from None
    if len(data) > MAX_CONFIG:
        raise ValueError("配置超过 256 KiB，请只提供需要核对的站点片段")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("请提供 UTF-8 编码的 Caddy 配置") from None


def _local_upstream(name, host):
    if not name or name == "localhost" or name == host["ip"].lower():
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _candidates(row, host, apps):
    if not host or not row["backend"]:
        return []
    candidates = []
    backend = row["backend"]
    if row["kind"] == "proxy":
        name, port = address(backend)
        local = _local_upstream(name, host)
    for a in apps:
        if a["host"] != host["id"] or a["mode"] == "none":
            continue
        reason = ""
        if row["kind"] == "static":
            if a["mode"] == "site" and engine.target(a).rstrip("/") == backend.rstrip(
                "/"
            ):
                reason = "网页目录相同"
        elif local:
            # A default port without a configured check does not establish a service.
            if (
                a["mode"] != "site"
                and a.get("probe") in ("http", "tcp")
                and a["port"] == port
            ):
                reason = "同一台服务器的检查端口相同"
        elif a["mode"] == "compose" and name == a["runtime"]["service"].lower():
            reason = "仅 Compose 服务名相同，请核对项目和容器网络"
        if reason:
            candidates.append(
                dict(id=a["id"], name=a["name"], env=a["env"], reason=reason)
            )
            if len(candidates) > 6:
                row["notes"].append("候选较多，最多显示 6 个，请逐一核对。")
                return candidates[:6]
    return candidates


def router(cfg, sessions):
    api = APIRouter(prefix="/api", dependencies=[Depends(sessions.admin_only)])

    @api.post("/caddy")
    def inspect(selection: Selection, request: Request):
        host = None
        with cfg.lock:
            cfg.ensure(selection.rev)
            if isinstance(selection, ServerFile):
                host = deepcopy(adoption_schema.host_for(cfg, selection.model_dump()))
                _check_path(selection.path, host, cfg.store)
            elif isinstance(selection, Copy) and selection.host:
                host = deepcopy(schema.lookup(cfg.current()["hosts"], selection.host))
        if isinstance(selection, ServerFile):
            text = _read(host, selection)
        elif isinstance(selection, Copy):
            text = selection.text
        else:
            text = EXAMPLE
        result = parse(text)
        with cfg.lock:
            sessions.admin_only(request)
            cfg.ensure(selection.rev)
            for row in result["routes"]:
                row["matches"] = _candidates(row, host, cfg.current()["apps"])
        return result

    return api
