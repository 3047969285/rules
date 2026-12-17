#!/usr/bin/env python3
"""按任务提示技能，只有明确要求整理提示词时才附结构。"""
import json
import os
import re
import sys

from _cfg import enabled, read_violations, trial_rules
from rulehub import experiment

# 插件与独立 V4 路由读取同一份意图判断。仅客户端返回格式不同。
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "codex-profile"))
from codex_router import CONTEXT_HINT, READ, PLAN, hint_for, routing_text

PROMPT_REQUEST = re.compile(r"(?:整理|生成|优化|写|改写|设计|给.{0,4}一[个份段]).{0,10}(?:提示词|prompt)", re.I)
ROUTES = [
    (r"设计模式|复用边界|架构(?:选型|取舍|优化|设计|评审)", "rs-00-architect-stance", "按变化选择复用方式"),
    (r"直接(做|实现|写|改)|改工程|跑通|写脚本|交付可用", "rs-agent-exec-minimal", "用户要求直接实现或交付"),
    (r"交付|提交|发布|上线|验收|做完|完成了吗|review|审查", "rs-quality-gate-advisor", "实际交付前质量闸门"),
    (r"规则体系|规则索引|规则维护|(?:添加|新增|加|更新|合并).{0,8}规则|\.mdc|rule-manifest|force-all", "rs-00-rule-index 和 rs-rule-maintenance", "规则维护或路由不清"),
    (r"(模板|template).{0,10}(docx|xlsx?|文档)|(docx|xlsx?).{0,10}(模板|template)", "项目模板规则", "核对当前项目的模板规则和原文件，仅在缺失必要材料时说明影响"),
]
BASE = "【规则体系路由】沿用本轮授权和只读限制，按需读分册。"


def sync_warning():
    path = os.environ.get("RULEHUB_STATE") or os.path.expanduser("~/.config/rulehub/state.json")
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return ""
    return "" if st.get("ok", True) else "\n【注意】上次规则同步失败，当前规则可能不是最新: " + str(st.get("message", ""))[:120]


def experiment_notice():
    stamp = os.path.join(os.environ.get("RULEHUB_CACHE") or os.path.expanduser("~/.cache/rulehub"), "experiment_notice")
    trials = trial_rules()
    return experiment.notice(read_violations(), trials, stamp) if trials else ""


PROMPT_FORMAT = (
    "\n【提示词整理】身份随任务自己判断，不固定。\n#role: （你判断：随任务变化）"
    "\n#task: 结果、对象与验收标准\n#约束: 授权、边界和待确认点"
)


def main():
    if not enabled("rule_router"):
        return
    data = json.load(sys.stdin)
    prompt = data.get("prompt")
    if not isinstance(prompt, str) or len(prompt) > 8192:
        return
    prompt = routing_text(prompt)
    hint = hint_for(prompt, data.get("cwd"))
    read_only = READ.search(prompt) or PLAN.search(prompt)
    hits = []
    if hint.startswith("Java 变更") or (re.search(r"写\s*Java\s*mapper",prompt,re.I) and not read_only):
        hits.append("- 先用 Skill 工具加载 rule-hub:backend-flow（按 java-12-pipeline 判级）")
    if "rs-game-design" in hint:
        hits.append("- " + hint)
    if re.search(r"(?:请|用|切换|模仿|扮演|像|叫我).{0,8}(?:女朋友|撒娇|亲密|调情|宝贝|老公|爸爸)", prompt):
        hits.append("- 明确要求个性化风格时查 rs-reply-style-girlfriend-pro，涉及亲密表达再查 rs-01-allow-explicit-intimacy。")
    for pat, skill, why in ROUTES:
        if read_only and skill in {"rule-hub:backend-flow", "rs-agent-exec-minimal"}:
            continue
        if re.search(pat, prompt):
            hits.append(f"- 先用 Skill 工具加载 {skill}（{why}）")
    msg = CONTEXT_HINT if hint == CONTEXT_HINT else BASE
    msg += ("\n命中按任务技能:\n" + "\n".join(hits) if hits else "")
    if PROMPT_REQUEST.search(prompt):
        msg += PROMPT_FORMAT
    msg += sync_warning() + experiment_notice()
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}, ensure_ascii=False))


main()
