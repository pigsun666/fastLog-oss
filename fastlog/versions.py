"""Preview then remove only obsolete, ledger-owned Python releases."""

import re
import time

from . import native, pydeps
from .engine_io import Endpoint
from .stages import binding
from .storage import now, uid

# This is a fixed operator action, never a user-supplied program. Do not traverse
# symlinks in venv or follow an unexpected pointer, including during cleanup.
_DISK = """
import hashlib,os,pathlib,shutil,sys
root=pathlib.Path(sys.argv[1])
release=sys.argv[2]
mode=sys.argv[3]
base=root/'releases'
item=base/release
if (root.resolve()!=root or item.resolve()!=item or item.parent!=base or
        not (root/'current').is_symlink() or
        (root/'current').resolve(strict=True).parent!=base or
        (root/'current').resolve(strict=True)==item):
    sys.exit(2)
manifest=item/'manifest.json'
if manifest.is_symlink() or hashlib.sha256(manifest.read_bytes()).hexdigest()!=sys.argv[4]:
    sys.exit(3)
size=0
def fail(e):raise e
for parent,dirs,files in os.walk(item,onerror=fail):
    path=pathlib.Path(parent)
    if os.path.ismount(path):sys.exit(4)
    size+=sum((path/f).lstat().st_size for f in files)
if mode=='remove':
    if not shutil.rmtree.avoids_symlink_attacks or (root/'current').resolve(strict=True)==item:
        sys.exit(5)
    shutil.rmtree(item)
print(size)
"""


def eligible(queue, a, h):
    sig = binding(a, h)
    keep = a["delivery"]["keep"]
    protected = set()
    if a.get("adoption"):
        for step in queue.stages.lineage(a, h):
            protected.add(step["_baseline"]["release"])
            protected.add(step["_destination"]["release"])
    owned = {}
    for t in reversed(queue.tasks.values()):
        if t.get("binding") != sig:
            continue
        if (
            t.get("status") == "success"
            and t["action"] in {"switch", "rollback"}
            and len(protected) < keep
        ):
            for k in ("_destination", "_baseline"):
                if len(protected) < keep:
                    protected.add(t[k]["release"])
        if (
            t["action"] == "prepare"
            and t["status"] == "success"
            and not t.get("removedAt")
        ):
            item = t["_destination"]
            if item.get("release") == "r-" + t["id"] and re.fullmatch(
                r"r-[0-9]+-[a-f0-9]{10}", item["release"]
            ):
                owned[item["release"]] = t
    pending, _ = queue.stages.records(a, h)
    if pending:
        protected.add(pending["_destination"]["release"])
    for p in queue.plans.values():
        if p["app"] == a["id"] and not p.get("task"):
            for k in ("old", "new"):
                if p.get(k, {}).get("release"):
                    protected.add(p[k]["release"])
    return owned, protected


def clean(queue, p, actor):
    """The browser supplies only a plan ID. Bind it to the same reviewed directories."""
    with queue.lock:
        rev = queue.cfg.rev()
        queue.cfg.ensure(rev)
        a, h = queue.load(p.get("app"))
        if a["mode"] != "python":
            raise ValueError("仅支持受管 Python 版本目录")
        queue.prune()
        key = p.get("plan")
        plan = None
        if key:
            plan = queue.version_plans.pop(key, None)
            if not plan or (plan["session"], plan["rev"], plan["app"]) != (
                actor["session"],
                rev,
                a["id"],
            ):
                raise ValueError("清理计划已失效，请重新预览")
            if a["env"] == "生产" and p.get("confirm") != a["id"]:
                raise ValueError("请输入生产应用 ID 确认")
        owned, protected = eligible(queue, a, h)
        with Endpoint(a, h) as fs:
            root = native._root(a, fs)
            active = native._link(fs, root)
            if native._state(a, fs, active)[0] != "running":
                raise ValueError("当前版本身份不明确，禁止清理")
            protected.add(active.name)
            items = []
            for name, t in owned.items():
                if name in protected:
                    continue
                path = native._dir(root, name)
                if not fs.info(path):
                    continue
                native._validate(a, fs, root, t["_destination"])
                sha = fs.sha(path / "manifest.json")
                code, out = pydeps.host_python(
                    a, fs, _DISK, str(root), name, "preview", sha, timeout=120
                )
                if code or not out.strip().isdigit():
                    raise ValueError("无法核对旧版本目录")
                items.append(
                    dict(release=name, bytes=int(out), version=t["version"], sha=sha)
                )
            if plan is None:
                key = uid()
                if len(queue.version_plans) >= 32:
                    raise ValueError("清理预览过多，请等待过期")
                queue.version_plans[key] = dict(
                    session=actor["session"],
                    rev=rev,
                    app=a["id"],
                    items=items,
                    active=active.name,
                    expires=time.time() + 600,
                )
                return dict(items=items, protected=sorted(protected), plan=key)
            if plan["items"] != items or plan["active"] != active.name:
                raise ValueError("待清理目录已变化，请重新预览")
            for item in items:
                queue.cfg.ensure(rev)
                name = item["release"]
                if native._link(fs, root) != active:
                    raise ValueError("在线目录已变化，停止清理")
                code, _ = pydeps.host_python(
                    a, fs, _DISK, str(root), name, "remove", item["sha"], timeout=300
                )
                if code:
                    raise ValueError("清理未完成，请重新核对实际目录")
                queue.persist({**owned[name], "removedAt": now(), "removedBy": actor})
            return {"count": len(items)}
