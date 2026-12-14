"""Optional rendering policy. Original rules, guard configuration and hooks are never edited."""
from dataclasses import replace
import os
import re
from .config import config

# Only replace reviewed text. Any changed rule falls back to its complete original.
REVIEWED = {'00-core-digest': ['a8061fd3b46935a7f9790fa39a15ae275562a44fcdc2d8b4c46b3dbf14f6f79e'],
 'code-first-facts': ['db9c6fde0cd8e83f125ac37a6cbe4ed070e8214936381e75705b88e9f9240371'],
 'competitive-collab': ['47005213958b878cba3d132433441d00e93ec223f75fb1588389daedab4d6312'],
 'craft-excellence': ['6c9f652393f6a60982ded1b62d5a45242e4c90455f49fa301ac6b8e3d89cfb9c'],
 'java-08-workflow': ['7ad4fe024cd31934236be3373f51b47e90c1f494a15989058318ab31c532fef3'],
 'java-12-pipeline': ['e59b7b129557cdc3bae86f8c79997765a426804f91d67f5963ad6fdb0e3ff072'],
 'prompt-optimize': ['f26908473737335cad2942ffca93b76616d79b351fc567f27b2aa6656704b5f4'],
 'reply-style-core': ['98e1e29e649a9c92e3dc9b05a9d2c6e3f18efb43b027cffa943243f614078114']}
SHORT = {
    "00-core-digest": """# 任务分流
系统、安全和授权边界优先，遵循本轮要求及项目约束。问答直接答，只读不执行变更。
只读任务所需分册，实际写入前核实范围。仅当缺失信息影响结果且不能自行查证时询问。
开发按规模覆盖需求、接口和测试。按职责读 Java 分册，先按 java-12 判难度，改方法查 07，交付查 09。
极简 Java 按 11 默认 mvn compile，小型及标准按 12 测试先行，标准按 08 确认。不得跳过机器检查。
规则维护查 00-rule-index，完整原文保留在规则源。用户已选模型时不改选。""",
    "competitive-collab": "复杂任务由当前代理审查方案、风险和关键未知项，独立裁决。按授权和实际收益分工，不重复审批。",
    "prompt-optimize": "仅复杂或有实质歧义时内部整理目标、约束和验收条件，不强制套模板。",
    "reply-style-core": "简体中文，保留技术标识符。自然直接，明确问题与可行做法。仅用户明确要求时切换人设。",
    "craft-excellence": """遵循项目规范，复用已有实现，最小改动。覆盖非法输入、异常、安全和资源释放，禁止占位交付。
默认运行已有全套测试，Java 按专项流程。避免无关产物。说明实际验证、失败命令、退出码及未验证影响。""",
    "code-first-facts": "先查证相关实现、调用链、配置和本次命令输出。区分事实与未知，不以记忆代替证据，不编造结果。",
}


def enabled():
    return os.getenv("RULEHUB_PROFILE", config().get("profile")) == "lean"


def project(rules):
    if not enabled():
        return rules
    import hashlib
    result = []
    for rule in rules:
        body = rule.body
        digest = hashlib.sha256(body.encode()).hexdigest()
        if digest in REVIEWED.get(rule.id, ()):
            if rule.id in SHORT and rule.always:
                body = SHORT[rule.id] + "\n"
            elif rule.id == "java-08-workflow":
                body = re.sub(r"## 第二步：[^\n]+\n.*?每套方案必须包含：",
                              "## 第二步：比较有实质差异的可行方案，不规定数量\n\n按适用性说明：", body, flags=re.S)
                body = re.sub(r"### 数量例外.*?(?=### 与用户方案)", "", body, flags=re.S)
                body = re.sub(r"^- 用户方案可计入四套之一.*$", "- 用同一标准评估用户方案，不凑数。", body, flags=re.M)
                body = body.replace("四方案", "多方案").replace("满足任一条件必须启用", "以下为候选场景，按授权与收益决定")
                body = body.replace("无依赖的子任务必须并行下发", "仅在已授权且收益明确时并行")
            elif rule.id == "java-12-pipeline":
                body = body.replace("需求、接口、测试、实现各由独立子代理完成，主代理只编排和裁决评审意见。",
                                    "按授权和实际收益决定分工，主代理负责交付和复核，保留阶段评审和机器闸门。")
        result.append(replace(rule, body=body))
    return result
