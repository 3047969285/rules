#!/usr/bin/env python3
"""UserPromptSubmit 每句话注入规则体系路由与提示词整理骨架 整理由模型按任务自己完成"""
import json
import os
import re
import sys

from _cfg import enabled, read_violations, trial_rules
from rulehub import experiment

JAVA = r"(?<![A-Za-z])[Jj]ava(?![A-Za-z])|\.java\b|Spring ?Boot|[Mm]y[Bb]atis|[Mm]apper"
ROUTES = [
    (r"直接(做|实现|写|改)|改工程|跑通|写脚本|交付可用", "rs-agent-exec-minimal", "用户要求直接实现或交付"),
    (r"交付|提交|发布|上线|验收|做完|完成了吗|review|审查", "rs-quality-gate-advisor", "实际交付前质量闸门"),
    (r"爸爸|老公|宝贝|撒娇|调情|亲密|骚|涩|女朋友", "rs-reply-style-girlfriend-pro", "用户用亲密口吻"),
    (r"爸爸|老公|宝贝|撒娇|调情|亲密|骚|涩", "rs-01-allow-explicit-intimacy", "成人亲密表达边界"),
    (r"规则体系|规则索引|规则维护|(?:添加|新增|加|更新|合并).{0,8}规则|\.mdc|rule-manifest|force-all", "rs-00-rule-index 和 rs-rule-maintenance", "规则维护或路由不清"),
    (r"(?s)(?=.*(?:" + JAVA + r"))(?=.*(?:写|改|实现|开发|新增|添加|修复|重构|做个|加个|需求|功能)).*", "rule-hub:backend-flow", "Java 后端开发：先判难度，再按需求、接口、测试、实现、终审推进，文档存固态 DevDocs"),
    (r"(模板|template).{0,10}(docx|xlsx?|文档)|(docx|xlsx?).{0,10}(模板|template)", "项目模板规则", "核对当前项目的模板规则和原文件，仅在缺失必要材料时说明影响"),
]
BASE = (
    "【规则体系路由】本轮先分类：简单问答直接答；只读查看不触发执行技能；实际变更或交付走完整流程；复杂任务自己多角度审查并裁决再动手。"
    "Java 按 java-12-pipeline 分级。其他开发按 craft-excellence 选择定向或全套测试，核对实际范围和结果。证据不足不得声称完成。"
    "身份随任务自己判断，不固定。路由不授予权限。先看上下文，保留只读限制，遇到会改变结果且无法核实的歧义再确认。"
)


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


def scaffold():
    return (
        "\n【提示词整理】按下面结构在内部整理本句再执行，默认不贴回聊天；简单问题只留 #task。\n"
        "#role: （你判断：随任务变化，只选本任务最贴切的一个专家身份）\n#task: （你补全：结果、对象、完成标准，补不上的列待确认）\n"
        "#约束: （你补全：安全、保密、本轮明确禁止、命中规则里的硬性要求、会改变结果的未知项）"
    )


def main():
    if not enabled("rule_router"):
        return
    data = json.load(sys.stdin)
    prompt = data.get("prompt", "")
    read_only = re.search(r"只读|只(?:看|要分析|分析|给方案)|不要修改|不改(?:动|写)?\s*Java|先不要|有没有影响|有何影响|有问题吗|帮我看看(?!再)|\breview\b", prompt, re.I)
    hits, seen = [], set()
    for pat, skill, why in ROUTES:
        if read_only and skill in {"rule-hub:backend-flow", "rs-agent-exec-minimal"}:
            continue
        if re.search(pat, prompt) and skill not in seen:
            seen.add(skill)
            hits.append((skill, f"- 先用 Skill 工具加载 {skill}（{why}），再动手"))
    msg = BASE + ("\n命中按任务技能:\n" + "\n".join(h[1] for h in hits) if hits else "")
    msg += scaffold() + sync_warning() + experiment_notice()
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}, ensure_ascii=False))


main()
