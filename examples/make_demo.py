"""Build two tiny standalone site releases beside a new disposable target."""

import argparse
import tempfile
import zipfile
from pathlib import Path


def make(parent=None):
    if parent:
        parent = Path(parent).expanduser().resolve()
        if not parent.is_dir():
            raise ValueError("请选择已有的临时目录")
    root = Path(tempfile.mkdtemp(prefix="FastLogDemo-", dir=parent)).resolve()
    target = root / "sites"
    target.mkdir()
    for version, color, label in [
        ("1.0.0", "#157260", "首次发布"),
        ("1.1.0", "#325ac6", "升级成功"),
    ]:
        page = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>FastLog · {version}</title>
<style>body{{background:#f7f9fc;color:#152034;font:18px/1.55 system-ui;margin:13vw}}header{{color:{color};font-weight:700}}h1{{font-size:clamp(34px,6vw,76px);letter-spacing:-.05em;margin:.3em 0}}</style>
<header>FastLog OSS / portal</header><h1>{label} · {version}</h1>
<p>当前页面来自独立的本机演练目录。</p></html>"""
        with zipfile.ZipFile(
            root / f"portal-{version}.zip", "x", zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr("dist/index.html", page)
            archive.writestr(f"dist/assets/{version}.txt", version)
    print("演练目录", root)
    print("新建静态站点，应用 ID 填 portal。选择首次建站，检查方式选择不探测应用。")
    print("已有父目录", target)
    print("新建子目录名 portal")
    print("按版本先后上传并发布两个 ZIP，完成后打开", target / "portal" / "index.html")
    return root


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成独立的 FastLog OSS 站点演练目录")
    parser.add_argument("--parent", help="演练目录的上级路径，默认使用系统临时目录")
    make(parser.parse_args().parent)
