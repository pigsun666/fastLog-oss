"""Local administrator setup and role-scoped sessions. No fallback password."""

import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, Response

from .storage import read_json, write_json

COOKIE = "fastlog_oss_sid"
ADMIN = "FASTLOG_OSS_ADMIN_TOKEN"
VIEWER = "FASTLOG_OSS_VIEWER_TOKEN"


def derive(token, salt):
    return hashlib.pbkdf2_hmac(
        "sha256", token.encode(), bytes.fromhex(salt), 600000
    ).hex()


def set_password(store, token):
    if len(token) < 12:
        raise ValueError("管理员口令至少 12 个字符")
    salt = secrets.token_hex(24)
    write_json(store.auth, dict(salt=salt, digest=derive(token, salt)))


class Sessions:
    def __init__(self, store, config):
        self.store = store
        self.config = config
        self.items = {}
        self.failures = {}
        self.lock = threading.RLock()
        self.admin = os.environ.get(ADMIN, "")
        self.viewer = os.environ.get(VIEWER, "")
        if self.admin and self.admin == self.viewer:
            raise ValueError("管理员与只读口令不能相同")
        self.saved = (
            read_json(store.auth) if store.auth.exists() and not self.admin else None
        )
        if self.saved and self.viewer and self.matches_admin(self.viewer):
            raise ValueError("管理员与只读口令不能相同")

    @property
    def configured(self):
        return bool(self.admin or self.saved)

    def matches_admin(self, token):
        if self.admin:
            return hmac.compare_digest(self.admin.encode(), token.encode())
        return self.saved and hmac.compare_digest(
            self.saved["digest"], derive(token, self.saved["salt"])
        )

    def identify(self, request):
        sid = request.cookies.get(COOKIE)
        with self.lock:
            role, expiry = self.items.get(sid, ("", 0))
            if expiry <= time.monotonic():
                self.items.pop(sid, None)
                return ""
        return role

    def login(self, request: Request, response: Response, token):
        if not self.configured:
            raise HTTPException(503, "请由服务器管理员先初始化口令")
        if not isinstance(token, str) or not 1 <= len(token) <= 2048:
            raise HTTPException(400, "请输入有效口令")
        address = request.client.host if request.client else "local"
        t = time.monotonic()
        with self.lock:
            q = self.failures.setdefault(address, deque())
            while q and q[0] <= t - 60:
                q.popleft()
            if len(q) >= 10:
                raise HTTPException(429, "尝试次数过多，请稍后再试")
            q.append(t)
        if self.viewer and hmac.compare_digest(self.viewer.encode(), token.encode()):
            role = "viewer"
        elif self.matches_admin(token):
            role = "admin"
        else:
            raise HTTPException(401, "访问口令不正确")
        ttl = self.config()["settings"]["session_minutes"] * 60
        sid = secrets.token_urlsafe(32)
        with self.lock:
            self.failures.pop(address, None)
            self.items = {s: row for s, row in self.items.items() if row[1] > t}
            self.items.pop(request.cookies.get(COOKIE), None)
            self.items[sid] = (role, t + ttl)
        response.set_cookie(
            COOKIE,
            sid,
            max_age=ttl,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return role

    def logout(self, request, response):
        with self.lock:
            self.items.pop(request.cookies.get(COOKIE), None)
        response.delete_cookie(COOKIE)

    def user(self, request: Request):
        role = self.identify(request)
        if not role:
            raise HTTPException(401, "请先登录")
        return role

    def admin_only(self, request: Request):
        if self.user(request) != "admin":
            raise HTTPException(403, "需要管理员权限")
        return "admin"

    def download(self, request: Request):
        role = self.user(request)
        if role != "admin" and not self.config()["viewer_download"]:
            raise HTTPException(403, "未允许只读访问者下载")
        return role

    def actor(self, request):
        return dict(
            role=self.user(request),
            session=hashlib.sha256(request.cookies[COOKIE].encode()).hexdigest()[:12],
            client=request.client.host if request.client else "local",
        )
