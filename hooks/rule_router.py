#!/usr/bin/env python3
"""按任务提示技能，只有明确要求整理提示词时才附结构。"""
import json
import os
import re
import sys

from _cfg import enabled, read_violations, trial_rules
from rulehub import experiment

JAVA = r"(?<![A-Za-z])[Jj]ava(?![A-Za-z])|\.java\b|Spring ?Boot|[Mm]y[Bb]atis|[Mm]apper"
PROMPT_REQUEST = re.compile(r"(?:整理|生成|优化|写|改写|设计|给.{0,4}一[个份段]).{0,10}(?:提示词|prompt)", re.I)
ROUTES = [
    (r"设计模式|复用边界|架构(?:选型|取舍|优化|设计|评审)", "rs-00-architect-stance", "按变化选择复用方式"),
    (r"(?:做|制作|设计|续做|开发|评审).{0,6}游戏|游戏.{0,10}(?:不好玩|手感|玩法|画面)", "rs-game-design", "游戏创作与评审"),
    (r"直接(做|实现|写|改)|改工程|跑通|写脚本|交付可用", "rs-agent-exec-minimal", "用户要求直接实现或交付"),
    (r"交付|提交|发布|上线|验收|做完|完成了吗|review|审查", "rs-quality-gate-advisor", "实际交付前质量闸门"),
    (r"爸爸|老公|宝贝|撒娇|调情|亲密|骚|涩|女朋友", "rs-reply-style-girlfriend-pro", "用户用亲密口吻"),
    (r"爸爸|老公|宝贝|撒娇|调情|亲密|骚|涩", "rs-01-allow-explicit-intimacy", "成人亲密表达边界"),
    (r"规则体系|规则索引|规则维护|(?:添加|新增|加|更新|合并).{0,8}规则|\.mdc|rule-manifest|force-all", "rs-00-rule-index 和 rs-rule-maintenance", "规则维护或路由不清"),
    (r"(?s)(?=.*(?:" + JAVA + r"))(?=.*(?:写|改|实现|开发|新增|添加|修复|重构|做个|加个|需求|功能)).*", "rule-hub:backend-flow", "按 java-12-pipeline 判级"),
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
    return experiment.notice(read_violations(), trial_rules(), stamp)


PROMPT_FORMAT = (
    "\n【提示词整理】身份随任务自己判断，不固定。\n#role: （你判断：随任务变化）"
    "\n#task: 结果、对象与验收标准\n#约束: 授权、边界和待确认点"
)


def main():
    if not enabled("rule_router"):
        return
    data = json.load(sys.stdin)
    prompt = data.get("prompt", "")
    read_only = re.search(r"只读|只(?:看|要分析|分析|给方案)|不要修改|不改(?:动|写)?\s*Java|先不要|有没有影响|有何影响|有问题吗|帮我看看(?!再)|\breview\b", prompt, re.I)
    hits = []
    for pat, skill, why in ROUTES:
        if read_only and skill in {"rule-hub:backend-flow", "rs-agent-exec-minimal"}:
            continue
        if re.search(pat, prompt):
            hits.append(f"- 先用 Skill 工具加载 {skill}（{why}）")
    msg = BASE + ("\n命中按任务技能:\n" + "\n".join(hits) if hits else "")
    if PROMPT_REQUEST.search(prompt):
        msg += PROMPT_FORMAT
    msg += sync_warning() + experiment_notice()
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}, ensure_ascii=False))


main()
