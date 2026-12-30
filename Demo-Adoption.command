#!/bin/sh
set -eu
cd -P "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    for py in python3.12 python3.11 python3; do
        if command -v "$py" >/dev/null && "$py" -B scripts/check_python.py >/dev/null 2>&1; then
            "$py" -m venv .venv
            break
        fi
    done
fi
if [ ! -x .venv/bin/python ]; then
    echo '请先安装 Python 3.11 或 3.12。'
    exit 1
fi
.venv/bin/python -B scripts/check_python.py
if ! .venv/bin/python -B -c 'from fastlog.app import create_app' >/dev/null 2>&1; then
    .venv/bin/python -m pip install --prefer-binary -r requirements.txt
fi
printf '选择本机演练项目  [1] Python 订单 API   [2] Docker Compose 商城 API\n'
printf '直接回车使用 Python，退出按 Ctrl+C。请输入 1 或 2  '
if [ "$(uname -s)" = Darwin ]; then
    printf '\n也可输入 1c 或 2c 同时复制本次临时口令。\n'
fi
read -r choice
case "$choice" in
    2|2c) kind=compose ;;
    1|1c|"") kind=python ;;
    *) echo "未选择项目，已退出。"; exit 1 ;;
esac
set -- "$kind"
case "$choice" in
    1c|2c) set -- "$@" --copy-token ;;
esac
exec .venv/bin/python -B scripts/demo_adoption.py "$@"
