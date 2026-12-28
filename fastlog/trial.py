"""One disposable, networkless Docker sandbox per trial. No business mounts."""

from __future__ import annotations

import json
import re
import time

from .compose import docker
from .engine_io import digest

LABEL = "io.fastlog.trial"
# The target daemon enforces the lifetime even after a controller disconnect.
_SLEEP = "import time;time.sleep(900)"
_UNPACK = """
import zipfile,pathlib,stat,hashlib,sys
z=pathlib.Path('/trial/input.zip')
if hashlib.sha256(z.read_bytes()).hexdigest()!=sys.argv[1]:sys.exit(2)
root=z.parent/'app'
root.mkdir()
with zipfile.ZipFile(z) as f:
 members=f.infolist()
 if len(members)>10000 or sum(x.file_size for x in members)>128*1024**2:sys.exit(3)
 for x in members:
  p=pathlib.PurePosixPath(x.filename)
  if p.is_absolute() or '..' in p.parts or stat.S_ISLNK(x.external_attr>>16):sys.exit(4)
 f.extractall(root)
"""
_PROBE = """
import http.client,sys,json,platform
def get(path):
 c=http.client.HTTPConnection("127.0.0.1",int(sys.argv[1]),timeout=1.5)
 try:
  c.request('GET',path)
  with c.getresponse() as r:
   if not 200<=r.status<300:sys.exit(2)
   return r.read(4096)
 finally:c.close()
get(sys.argv[2])
if sys.argv[3]:
 v=get(sys.argv[3]).decode('utf-8-sig').strip()
 if v.startswith('{'):
  obj=json.loads(v);v=obj.get('version') or obj.get('build',{}).get('version')
 if v!=sys.argv[4]:sys.exit(3)
print(json.dumps(dict(pythonVersion=platform.python_version(),platformMachine=platform.machine())))
"""


class CleanupError(RuntimeError):
    pass


def remove(fs, cid, key):
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise CleanupError("试验容器身份无效，需人工核实")
    base = docker(fs)
    code, body = fs.command(
        base
        + [
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--filter",
            "id=" + cid,
            "--format",
            "{{.ID}}",
        ]
    )
    if code:
        raise CleanupError("引擎不可用，需再次核实试验资源")
    if not body.strip():
        return
    if body.strip() != cid:
        raise CleanupError("试验容器 ID 不明确")
    code, body = fs.command(
        base
        + [
            "container",
            "inspect",
            "--format",
            '{{index .Config.Labels "io.fastlog.trial"}}',
            cid,
        ]
    )
    if (
        code
        or body.strip() != key
        or fs.command(base + ["container", "rm", "-f", cid], timeout=45)[0]
    ):
        raise CleanupError("试验归属或回收结果待核实，不再操作此容器")


def transfer(ctx, fs, base, archive, cid):
    if archive.stat().st_size > 96 * 1024**2:
        raise ValueError("隔离试验包超过 96 MiB")
    with archive.open("rb") as f:
        sha = digest(f)
    # No host path is mounted. Send bounded chunks directly to the exact
    # trial container on both SSH and local endpoints.
    with archive.open("rb") as src:
        while chunk := src.read(1024**2):
            if ctx.cancelled():
                raise ValueError("已取消试验包传输")
            code, _ = fs.command(
                base
                + [
                    "exec",
                    "-i",
                    cid,
                    "python",
                    "-I",
                    "-c",
                    "import sys;open('/trial/input.zip','ab').write(sys.stdin.buffer.read())",
                ],
                stdin=chunk,
            )
            if code:
                raise ValueError("试验包传输失败")
    if fs.command(base + ["exec", cid, "python", "-I", "-c", _UNPACK, sha], timeout=90)[
        0
    ]:
        raise ValueError("试验包校验或展开失败")


def sandbox(ctx, fs, image, port, argv, archive=None, python=False):
    if (
        not re.fullmatch(r"[A-Za-z0-9][a-zA-Z0-9._/@:-]{0,510}", image)
        or not 1 <= int(port) <= 65535
    ):
        raise ValueError("请核对试验镜像与端口")
    base = docker(fs)

    def invoke(args, why):
        code, out = fs.command(base + args, timeout=40, limit=65536)
        if code:
            raise ValueError(why)
        return out.strip()

    info = json.loads(
        invoke(
            [
                "image",
                "inspect",
                "--format",
                '[{{json .Id}},{{json (index .Config "Volumes")}},{{json (index .Config "Entrypoint")}},{{json (index .Config "Cmd")}}]',
                image,
            ],
            "缺少本机试验镜像，请先准备匹配平台的可信镜像",
        )
    )
    image_id, volumes, entry, cmd = info
    if volumes or not re.fullmatch("sha256:[0-9a-f]{64}", image_id):
        raise ValueError("试验禁止镜像卷，须能核实镜像 ID")
    if python and not archive:
        raise ValueError("Python 试验必须提供已核实的原版本包")
    command = argv if python else [*(entry or []), *(argv or cmd or [])]
    if not command or not all(isinstance(x, str) for x in command):
        raise ValueError("未确认试验入口")
    key = ctx.key
    name = "fltrial-" + key
    ctx.checkpoint(trialName=name, trialOwner=key, trialExpiry=int(time.time()) + 900)
    ctx.note("启动受限试验 · 独立回环网络、非特权用户、无业务挂载、15 分钟到期")
    args = [
        "run",
        "-d",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--label",
        LABEL + "=" + key,
        "--network",
        "none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "80",
        "--cpus",
        "1",
        "--memory",
        "512m",
        "--memory-swap",
        "512m",
        "--user",
        "65534:65534",
        "--no-healthcheck",
        "--log-driver",
        "none",
        "--tmpfs",
        "/trial:rw,exec,nosuid,nodev,size=320m,mode=1777",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--env",
        "HOME=/trial",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--entrypoint",
        "python",
        image_id,
        "-I",
        "-c",
        _SLEEP,
    ]
    raw = invoke(args, "无法创建隔离容器，请核对引擎资源与镜像中的 Python 工具")
    cid = raw.splitlines()[-1] if raw else ""
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise CleanupError("未取得唯一试验容器身份，请检查任务标签")
    try:
        ctx.checkpoint(trialId=cid)
        if archive:
            transfer(ctx, fs, base, archive, cid)
        if ctx.cancelled():
            raise ValueError("已停止试运行")
        invoke(
            ["exec", "-d", *(["-w", "/trial/app"] if python else []), cid, *command],
            "无法启动试验入口",
        )
        ctx.note("仅检查试验容器自身回环端点，原服务不参与此检查")
        spec = ctx.spec
        deadline = time.monotonic() + min(spec["timeout"], 600)
        count = 0
        while time.monotonic() < deadline:
            if ctx.cancelled():
                raise ValueError("已停止试运行")
            code, out = fs.command(
                base
                + [
                    "exec",
                    cid,
                    "python",
                    "-I",
                    "-c",
                    _PROBE,
                    str(port),
                    spec["health"],
                    spec["version"],
                    spec["release"],
                ],
                timeout=7,
            )
            count = count + 1 if not code else 0
            if count >= ctx.policy["checks"] and time.monotonic() <= deadline:
                env = json.loads(out)
                ctx.note(
                    f"试验 HTTP 连续 {count} 次通过 · "
                    + ("版本一致" if spec["version"] else "未配置版本断言")
                )
                return dict(
                    **env,
                    imageId=image_id,
                    version=spec["release"],
                    port=port,
                    checks=count,
                )
            time.sleep(min(ctx.policy["interval"], max(0, deadline - time.monotonic())))
        raise ValueError("试验就绪或版本检查未通过，核对入口、端口、依赖和隔离环境")
    finally:
        try:
            remove(fs, cid, key)
        except Exception as exc:
            raise CleanupError("无法确认试验容器已回收，禁止重复试跑") from exc
        ctx.checkpoint(trialId="", trialName="")
        ctx.note("试验容器已按任务标签与完整 ID 回收")
