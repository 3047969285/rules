#!/bin/bash
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
/usr/bin/python3 -B -m unittest discover
/usr/bin/python3 -B verify.py
/usr/bin/python3 -B check_codex.py
printf '%s\n' '隔离验收通过，下面显示实际安装状态。'
exec /usr/bin/python3 -B profile.py status
