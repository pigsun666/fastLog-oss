"""Static Caddy HTTP routes. No evaluation, network, file access or imports."""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field, replace

MAX_ROUTES = 256
MAX_DEPTH = 16
MAX_CONFIG = 256 * 1024
TOO_COMPLEX = "配置过于复杂，请单独提供一个站点的配置"
DYNAMIC = "包含变量、动态地址或无法识别的规则，请对照原配置核对。"
IMPORT = "发现 import 引用。只查看当前文件，未加载其他文件或展开配置片段。"
CONDITION = "还有限制条件，请查看原配置。"
ADDRESS = re.compile(
    r"(?:(https?|h2c)://)?(\[[0-9A-Fa-f:]+\]|(?:\*\.)?[\w.-]+|\*|)(?::([0-9]{1,5}))?"
)
PATH = re.compile(r"/[\w./*+~%-]{0,180}")


def address(text, *, site=False):
    """Only return literal addresses. Never forward other configuration tokens."""
    if not isinstance(text, str) or len(text) > 300:
        return None
    match = ADDRESS.fullmatch(text)
    if not match:
        return None
    scheme, host, port = match.groups()
    if not (host or port or scheme) or (site and scheme == "h2c"):
        return None
    if not site and ("*" in host or not host and (not port or scheme)):
        return None
    if port and not 1 <= int(port) <= 65535:
        return None
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return None
    elif host and (len(host) > 253 or ".." in host or host.startswith(".")):
        return None
    return host.strip("[]").lower(), int(port) if port else (
        443 if scheme == "https" else 80
    )


@dataclass(frozen=True)
class Scope:
    sites: tuple[str, ...]
    paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    root: str = ""

    def note(self, message):
        return (
            self
            if message in self.notes
            else replace(self, notes=(*self.notes, message))
        )

    def narrow(self, hosts=(), paths=()):
        result = self
        if hosts:
            # Never turn a nested match into an alternative to an outer host.
            if len(hosts) > MAX_ROUTES or len(hosts) * len(self.sites) > 1024:
                raise ValueError(TOO_COMPLEX)
            selected = []
            for site in self.sites:
                scheme, outer, port = ADDRESS.fullmatch(site).groups()
                for entry in hosts:
                    parsed = address(entry, site=True)
                    if (
                        not parsed
                        or not parsed[0]
                        or ADDRESS.fullmatch(entry)[2] != entry
                    ):
                        result = result.note(CONDITION)
                        continue
                    inner = entry.lower()
                    if not outer or outer == "*" or _covers(outer, inner):
                        prefix = scheme + "://" if scheme else ""
                        suffix = ":" + port if port else ""
                        selected.append(prefix + inner + suffix)
                    elif _covers(inner, outer):
                        selected.append(site)
                    else:
                        result = result.note(CONDITION)
                    if len(selected) > MAX_ROUTES:
                        raise ValueError(TOO_COMPLEX)
            if not selected:
                return None
            result = replace(result, sites=tuple(dict.fromkeys(selected)))
        if paths:
            if len(paths) > 16 or not all(
                isinstance(v, str) and PATH.fullmatch(v) for v in paths
            ):
                return result.note(CONDITION)
            result = replace(result, paths=(*result.paths, " 或 ".join(paths)))
        return result


def _covers(pattern, host):
    return pattern == host or (
        pattern.startswith("*.")
        and host.endswith(pattern[1:])
        and host.count(".") == pattern.count(".")
    )


class Report:
    def __init__(self):
        self.rows = []
        self.warnings = []
        self.visits = 0
        self.route_number = 0

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def visit(self):
        self.visits += 1
        if self.visits > 4096:
            raise ValueError(TOO_COMPLEX)

    def emit(self, scope, source, kind, backend=""):
        if kind == "proxy" and not address(backend):
            self.warn(DYNAMIC)
            scope, backend, kind = scope.note("后端地址需要人工核对。"), "", "unknown"
        if kind == "static" and (
            not isinstance(backend, str)
            or not re.fullmatch(r"/[\w./ +~-]{1,240}", backend)
            or ".." in backend.split("/")
        ):
            backend = ""
            scope = scope.note("网页目录未明确指定。")
        for site in scope.sites:
            if len(self.rows) >= MAX_ROUTES:
                raise ValueError(TOO_COMPLEX)
            self.rows.append(
                dict(
                    site=site,
                    path=" → ".join(scope.paths),
                    kind=kind,
                    backend=backend,
                    source=source,
                    notes=list(scope.notes),
                )
            )


@dataclass
class Node:
    line: int
    words: list
    block: bool = False
    children: list = field(default_factory=list)


TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|' + "\x60[^\x60]*\x60" + r'|[^\s"]+')


def _tree(text):
    """Keep braces inside placeholders, quoted words and comments opaque."""
    root = []
    stack = [root]
    total = 0
    for number, line in enumerate(text.splitlines(), 1):
        words = []
        pos = 0
        while pos < len(line):
            if line[pos].isspace():
                pos += 1
                continue
            if line[pos] == "#":
                break
            match = TOKEN.match(line, pos)
            if not match or match.group().startswith("<<"):
                raise ValueError(
                    "无法读取引号或多行文本，请提供独立站点片段或 Caddy JSON"
                )
            token = match.group()
            pos = match.end()
            total += 1
            if total > 24000 or len(stack) > MAX_DEPTH:
                raise ValueError(TOO_COMPLEX)
            if token == "{":
                node = Node(number, words, True)
                stack[-1].append(node)
                stack.append(node.children)
                words = []
            elif token == "}":
                if len(stack) == 1:
                    raise ValueError("配置中的大括号不成对，请检查文件是否完整")
                if words:
                    stack[-1].append(Node(number, words))
                    words = []
                stack.pop()
            else:
                if token.startswith(('"', chr(96))):
                    if token[-1] != token[0] or len(token) < 2:
                        raise ValueError("不支持跨行引号，请提供独立站点配置")
                    token = token[1:-1]
                words.append(token)
        if words:
            stack[-1].append(Node(number, words))
    if len(stack) != 1:
        raise ValueError("配置中的大括号不成对，请检查文件是否完整")
    return root


def _match(scope, token, named):
    if not token or token == "*":
        return scope
    if token.startswith("/"):
        return scope.narrow(paths=[token])
    spec = named.get(token)
    if not spec:
        return scope.note(CONDITION)
    parts = [spec.words[1:]] if not spec.block else [n.words for n in spec.children]
    hosts, paths = [], []
    for part in parts:
        if part and part[0] == "host":
            hosts += part[1:]
        elif part and part[0] == "path":
            paths += part[1:]
        else:
            scope = scope.note(CONDITION)
    return scope.narrow(hosts, paths)


def _walk(nodes, scope, report, named, root=""):
    roots = [n.words[1:] for n in nodes if n.words and n.words[0] == "root"]
    if roots:
        args = roots[0]
        root = (
            args[-1]
            if len(roots) == 1 and (len(args) == 1 or len(args) == 2 and args[0] == "*")
            else ""
        )
    if any(n.words and n.words[0] in {"rewrite", "uri", "try_files"} for n in nodes):
        scope = scope.note("配置会改写请求路径，请核对实际转发路径。")
    for node in nodes:
        report.visit()
        if not node.words:
            continue
        op, *args = node.words
        if op == "import":
            report.warn(IMPORT)
        if op not in (
            "handle",
            "route",
            "handle_path",
            "reverse_proxy",
            "file_server",
            "redir",
        ):
            continue
        matcher = (
            args.pop(0)
            if args and (args[0] == "*" or args[0].startswith(("@", "/")))
            else ""
        )
        child = _match(scope, matcher, named)
        if child is None:
            report.warn(CONDITION)
            continue
        source = f"第 {node.line} 行"
        if op in ("handle", "route", "handle_path"):
            if op == "handle_path":
                child = child.note("转发时会去掉匹配的路径前缀。")
            if op == "handle" and not matcher:
                child = child.note("处理其他分支未匹配的请求。")
            _walk(node.children, child, report, named, root)
        elif op == "file_server":
            directory = next(
                (
                    n.words[1]
                    for n in node.children
                    if len(n.words) == 2 and n.words[0] == "root"
                ),
                root,
            )
            report.emit(child, source, "static", directory)
        elif op == "redir":
            report.emit(child, source, "redirect")
        else:
            dynamic = False
            for option in node.children:
                if option.words[:1] == ["to"]:
                    args.extend(option.words[1:])
                elif option.words[:1] == ["dynamic"]:
                    dynamic = True
                elif option.words[:1] == ["import"]:
                    report.warn(IMPORT)
            if dynamic:
                report.warn(DYNAMIC)
                child = child.note("使用动态后端，固定地址可能仅作备用。")
            for backend in args or [""]:
                report.emit(child, source, "proxy", backend)


def _caddyfile(text, report):
    nodes = _tree(text)
    pending = []
    for i, node in enumerate(nodes):
        if not node.words or node.words[0].startswith("("):
            continue
        if node.words[0] == "import":
            report.warn(IMPORT)
            continue
        if node.words[0].startswith("&"):
            report.warn(DYNAMIC)
            continue
        pending.extend(token.removesuffix(",") for token in node.words)
        if node.words[-1].endswith(",") and not node.block:
            continue
        single = not node.block
        children = nodes[i + 1 :] if single else node.children
        if single and (
            not children
            or report.rows
            or not any(
                child.words
                and child.words[0]
                in {
                    "reverse_proxy",
                    "redir",
                    "handle",
                    "handle_path",
                    "route",
                    "file_server",
                    "respond",
                    "import",
                    "php_fastcgi",
                }
                for child in children
            )
        ):
            raise ValueError("无法识别站点配置，请检查文件内容和大括号")
        sites = tuple(
            dict.fromkeys(s.lower() for s in pending if address(s, site=True))
        )
        if len(sites) != len(pending):
            report.warn(DYNAMIC)
        pending = []
        if not sites:
            if single:
                break
            continue
        if len(sites) > MAX_ROUTES:
            raise ValueError(TOO_COMPLEX)
        named = {
            n.words[0]: n for n in children if n.words and n.words[0].startswith("@")
        }
        before = len(report.rows)
        _walk(children, Scope(sites), report, named)
        if len(report.rows) == before:
            report.emit(Scope(sites), f"第 {node.line} 行", "unknown")
        if single:
            break
    if pending:
        raise ValueError("站点地址不完整，请检查配置")


def _list(value):
    if not isinstance(value, list) or len(value) > MAX_ROUTES:
        raise ValueError("请检查 Caddy JSON 的列表和路由数量")
    return value


def _json_routes(routes, scope, report, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError(TOO_COMPLEX)
    for route in _list(routes):
        report.visit()
        report.route_number += 1
        source = f"JSON 路由 {report.route_number}"
        for match in _list(route.get("match", [])) or [{}]:
            report.visit()
            hosts = _list(match.get("host", []))
            paths = _list(match.get("path", []))
            child = scope.narrow(hosts, paths)
            if not child:
                report.warn(CONDITION)
                continue
            if set(match) - {"host", "path"}:
                child = child.note(CONDITION)
            if route.get("group") and not match:
                child = child.note("同组中其他分支未匹配时才会使用。")
            for handler in _list(route.get("handle", [])):
                report.visit()
                op = handler.get("handler")
                if op == "subroute":
                    _json_routes(handler.get("routes", []), child, report, depth + 1)
                elif op == "reverse_proxy":
                    upstreams = _list(handler.get("upstreams", []))
                    if "dynamic_upstreams" in handler:
                        report.warn(DYNAMIC)
                        child = child.note("使用动态后端，固定地址可能仅作备用。")
                    for upstream in upstreams or [{}]:
                        report.emit(child, source, "proxy", upstream.get("dial", ""))
                elif op == "file_server":
                    report.emit(
                        child, source, "static", handler.get("root", child.root)
                    )
                elif op == "vars" and "root" in handler:
                    child = replace(child, root=handler["root"])
                elif op == "rewrite":
                    child = child.note("配置会改写请求路径，请核对实际转发路径。")
            # Caddy can split a single handle_path into unconditional sibling
            # routes. Never carry a conditional or nested change into a peer.
            if (
                not route.get("match")
                and not route.get("group")
                and not route.get("terminal")
            ):
                scope = child


def parse(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("请选择非空的 Caddy 配置")
    if len(text.encode("utf-8")) > MAX_CONFIG or "\x00" in text:
        raise ValueError("仅支持 256 KiB 以内的 UTF-8 文本配置")
    text = text.removeprefix("\ufeff")
    report = Report()
    native = bool(re.match(r'^\s*\{\s*"', text))
    if native:
        try:
            document = json.loads(text)
            servers = document["apps"]["http"]["servers"]
            for server in servers.values():
                _json_routes(server.get("routes", []), Scope(("",)), report)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ValueError(
                "无法读取 Caddy JSON，请核对 HTTP 站点和路由结构"
            ) from None
    else:
        _caddyfile(text, report)
    if not report.rows and not report.warnings:
        raise ValueError("没有找到可识别的 Caddy 站点，请核对所选文件")
    return dict(
        format="Caddy JSON" if native else "Caddyfile",
        routes=report.rows,
        warnings=report.warnings,
    )
