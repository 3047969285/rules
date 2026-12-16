#!/bin/bash
set -eu
cd "$(dirname "$0")"
./验收Codex规则.command
./启用Codex分层规则.command
./检查Codex规则.command
