#!/bin/bash
set -eu
cd "$(dirname "$0")"
./验收Codex规则.command --candidate
./启用Codex分层规则.command
/usr/bin/python3 -B profile.py check
./检查Codex规则.command
