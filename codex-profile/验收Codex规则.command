#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
/usr/bin/python3 -B -m unittest discover
/usr/bin/python3 -B verify.py
/usr/bin/python3 -B check_codex.py
# 升级前只验候选。已安装的入口允许属于上一版，部署时仍核验其来源。
if [[ "${1:-}" == "--candidate" ]]; then
    printf '%s\n' '候选版本隔离验收通过。'
    exit 0
fi
printf '%s\n' '隔离验收通过，下面显示实际安装状态。'
exec /usr/bin/python3 -B profile.py status
