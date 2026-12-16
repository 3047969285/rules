"""只读审计，不调用客户端、不更改信任。"""
import hashlib
import json
from pathlib import Path
import re
import os
import subprocess
import sys

from . import config, enforcers, targets


def sha(data):
    return hashlib.sha256(data).hexdigest()


def override_issues(home):
    root = Path(home).expanduser()/".codex"
    override = root/"AGENTS.override.md"
    if override.is_symlink():
        return ["Codex 覆盖入口为链接，需人工核对"]
    if not override.exists():
        return []
    data = override.read_bytes()
    if not data.startswith(b"<!-- codex-profile-"):
        return ["存在自定义 Codex 覆盖入口，无法确认受管规则实际加载"]
    header, _, body = data.partition(b"\n")
    match = re.fullmatch(rb"<!-- codex-profile-v4 ([0-9a-f]{64}) ([0-9a-f]{64}) -->", header)
    base = root/"AGENTS.md"
    if not match or not base.is_file() or (sha(body).encode(), sha(base.read_bytes()).encode()) != match.groups():
        return ["Codex V4 入口过期或被改动，请复核基线并重新部署"]
    issues = []
    directory = Path(__file__).resolve().parents[1]/"codex-profile"
    if (directory/"rules-baseline.json").is_file():
        expected = json.loads((directory/"rules-baseline.json").read_bytes())
        actual = {p.parent.name: sha(p.read_bytes()) for p in (root/"skills").glob("rs-*/SKILL.md")}
        if expected != actual:
            issues.append("Codex 分册与发行基线不一致，请检查 profile.py review")
        block = base.read_text()
        a, b = block.find(targets.BEGIN), block.find(targets.END)
        if a < 0 or b < a or sha(block[a:b+len(targets.END)].encode()) != (directory/"reviewed.sha256").read_text().strip():
            issues.append("Codex 常驻区与发行基线不一致")
    return issues


def report(args, rules, src):
    auto, manual, missing, gaps, stale = enforcers.report(rules, enforcers.load(src))
    external, prompt, local = [], [], []
    for key, entry in auto.items():
        handlers = entry["hooks"]
        bucket = (external if all(s.startswith("rule_review") for s in handlers) else
                  prompt if all(s.startswith("rule_router") for s in handlers) else local)
        bucket.append(key)
    print(f"执行方式登记（非运行证明） 本地检查或命令 {len(local)}，仅授权外审 {len(external)}，"
          f"仅提示 {len(prompt)}，人工 {len(manual)}")
    for key in gaps:
        print(f"部分覆盖 {key}  {gaps[key]}")
    print(f"未登记 {len(missing)}，过期 {len(stale)}，试运行 {len(config.trial_rules())}")
    root = Path(args.home).expanduser()/".codex"
    issues = list(missing) + list(stale)
    if (root/"AGENTS.override.md").is_file():
        drivers = list(root.glob("local-codex-router-*.py"))
        hooks = root/"hooks.json"
        if len(drivers) != 1 or not hooks.is_file():
            issues.append("V4 本地路由未安装或重复")
        else:
            path = drivers[0]
            expected = Path(__file__).resolve().parents[1]/"codex-profile/codex_router.py"
            if (path.is_symlink() or path.name != "local-codex-router-"+sha(path.read_bytes())[:16]+".py"
                    or (expected.is_file() and expected.read_bytes() != path.read_bytes())
                    or str(path) not in hooks.read_text()):
                issues.append("路由文件与配置或发行版不一致")
        compiler = Path(__file__).resolve().parents[1]/"codex-profile/profile.py"
        if sys.platform == "darwin" and compiler.is_file() and not issues:
            # 编译器检查模式只读取本地入口和文件。不会启动客户端或修改信任。
            try:
                result = subprocess.run([sys.executable, "-B", str(compiler), "check"],
                    env=dict(os.environ, CODEX_HOME=str(root.absolute())), capture_output=True, timeout=10)
                if result.returncode:
                    issues.append("V4 入口、模板或路由不一致，请核对 profile.py status")
            except subprocess.TimeoutExpired:
                issues.append("V4 本地复验超时")
        print("实际信任与运行状态需另查客户端 Hooks 和事件记录")
    return issues
