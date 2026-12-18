#!/usr/bin/env python3
"""Stop 证据闸门与独立复核 先确定性检查声称有没有证据 再让最便宜的模型对照规则复核 每次结束最多拦一次"""
import json
import os
import re
import sys

from _cfg import enabled, log_violation, reviewers, trial
from rulehub.experiment import VERDICT_HINT
from rulehub import preflight
from rulehub.verification import has_tests, inline_assertions, is_source, project_root, test_attempts
from rulehub.claims import TestReport, claims, factual, targeted_only, verify_suites
from _secrets import redact
from _turn import CODE_EXT
from stop_gate import compile_problem, obj, read_turn
from rulehub.review_run import ask_reviewer, extract_json
from rulehub.reviewer import IDS, instructions

CLAIM = re.compile(r"已实测|实测(?:通过|过|结果|确认|有效)|经实测|验证通过|已验证|测试(?:已|全部|全部已|均已|都)?通过|全部通过|全过|都通过|编译通过|已拦截|都被拦|已生效|运行正常|已跑通|跑通了|已修复|已完成|搞定了?")
NEGATION = re.compile(r"[未没不无]")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
KEY_LINE = re.compile(r"Ran \d+ tests?|^OK\b|FAILED|passed|failed|Error|Traceback|✔|✘|错误|失败")


def code_edits(uses):
    return [(i, u) for i, u in enumerate(uses)
            if u.get("name") in EDIT_TOOLS and str((u.get("input") or {}).get("file_path", "")).endswith(CODE_EXT)]


def find_claim(text):
    """第一个肯定的完成或验证声称 前两个字里带 未 没 不 无 的当作否定 不算"""
    return next((m for m in CLAIM.finditer(text) if not NEGATION.search(text[max(0, m.start() - 2):m.start()])), None)


def evidence_problem(uses, final, succeeded, results):
    """测试声明独立于编辑事件。普通完成声明仍按改动类型决定是否必须验证。"""
    final = factual(final)
    claim = find_claim(final)
    edits = code_edits(uses)
    assertions = 0
    if not edits and "断言" in final:
        last = next((u for u in reversed(uses) if u.get("name") == "Bash"), None)
        if last and last.get("id") in succeeded:
            assertions = inline_assertions((last.get("input") or {}).get("command"))
    explicit, counts = claims(final, assertions=assertions)
    if not claim and not explicit:
        return None
    if not uses:
        return "code-first-facts", "回答声称已验证或完成，但本轮没有调用任何工具。请先核实结果，或明确未验证。"
    if not edits and not explicit:
        return None
    if edits and not any(u.get("name") == "Bash" for u in uses[edits[-1][0]+1:]):
        return "code-first-facts", "最后一次修改之后没有运行任何命令验证。请先验证，或明确未验证。"
    relevant = {}
    for index, edit in edits:
        location = edit["input"]["file_path"]
        root = project_root(location, tests=True)
        if not root and explicit and os.path.isabs(location):
            root = os.path.dirname(os.path.realpath(location))
        if root and (explicit or root in relevant or (not is_source(location) and has_tests(root))):
            relevant[root] = index
    if relevant or explicit:
        report = TestReport(counts, targeted_only(final), final)
        problem = verify_suites(uses, succeeded, results, relevant, report)
        if problem:
            return "craft-excellence", problem


def clip(text, limit):
    """超长时保留头尾各一半 中间的省略要明说"""
    return text if len(text) <= limit else text[:limit // 2] + " …（中间省略）… " + text[-(limit // 2):]


def packet(prompt, uses, results, final):
    ops = []
    for u in uses[-15:]:
        inp = u.get("input") or {}
        if u.get("name") == "Bash":
            raw = inp.get("command", "")
            cmd, out = redact(str(raw)), redact(results.get(u.get("id"), ""))
            # 复核摘要可标注脚本中的测试片段。认定成功时始终核对原始整条命令。
            test = next((run.name for run in test_attempts(raw, None)), "无")
            key = " | ".join(l.strip() for l in out.splitlines() if KEY_LINE.search(l))[:300]
            ops.append(f"Bash: {clip(cmd, 400)} [含测试命令: {test}]\n  输出: {clip(out, 1600)}"
                       + (f"\n  关键行: {key}" if key and len(out) > 1600 else ""))
        elif u.get("name") in EDIT_TOOLS:
            ops.append(f"{u['name']} {inp.get('file_path', '')}")
        else:
            ops.append(str(u.get("name")))
    prompt, final = redact(prompt), redact(final)
    text = f"用户原话:\n{prompt[:1500]}\n\n本轮操作:\n" + ("\n".join(ops) or "(无)") + f"\n\n准备给用户的回答:\n{final[:2500]}"
    return redact(text)[:12000]


def review(prompt, uses, results, final, *, authorized=False):
    model = reviewers()["claude"]
    data = extract_json(ask_reviewer(instructions() + "\n\n=== 待复核内容 ===\n" + packet(prompt, uses, results, final), model, authorized=authorized))
    items = (data or {}).get("violations", [])
    if not isinstance(items, list):
        return model, []
    return model, [(v["rule"], str(v.get("evidence", ""))[:200]) for v in items
                   if isinstance(v, dict) and v.get("rule") in IDS and str(v.get("evidence", "")).strip()][:5]


def block(reason):
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))


def main():
    combined = "--all" in sys.argv[1:]
    evidence = enabled("evidence_gate")
    if not evidence and not (combined and enabled("stop_gate")):
        return
    data = obj(sys.stdin.read())
    if data.get("stop_hook_active") or not isinstance(data.get("transcript_path"), str):
        return
    try:
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
        events = read_turn(data["transcript_path"], cwd)
    except (OSError, ValueError):
        print(json.dumps({"systemMessage": "未能读取本轮工具记录，请手动复核编译与测试。"}, ensure_ascii=False))
        return
    reason = compile_problem(events) if combined else ""
    final = data.get("last_assistant_message") or events.final
    if not evidence or not final:
        return block(reason) if reason else None
    if events.unverified and claims(factual(final))[0]:
        return block("本轮 Git 输入变化未完整核验，无法确认测试对应最后一次修改。请核对工程状态。")
    prompt, results = events.prompt, events.results
    succeeded = {uid for uid, ok in events.status.items() if ok or (ok is None and uid in events.returned)}
    uses = [u for u in events.uses if u["name"] not in EDIT_TOOLS or u["id"] in succeeded]
    problem = evidence_problem(uses, final, succeeded, results)
    if problem:
        log_violation("evidence_gate", problem[0], problem[1][:120])
        if not trial(problem[0]):
            reason = (reason + "\n证据闸门（规则 " + problem[0] + "）：" + problem[1] + "\n" + VERDICT_HINT).strip()
    if reason:
        return block(reason)
    if enabled("rule_review") and (uses or find_claim(final)):
        turn = data.get("turn_id")
        if isinstance(turn, str) and turn.strip() and turn == os.environ.get("RULEHUB_REVIEW_TURN"):
            if external_review(prompt, uses, results, final):
                return
    paths = [u["input"]["file_path"] for _, u in code_edits(uses) if u.get("id") in succeeded]
    violations = []
    if note := preflight.notice(paths, data.get("cwd"), violations=violations):
        if trial("craft-excellence"):
            log_violation("evidence_gate", "craft-excellence", "结束时发现源码质量复核项或未验证项")
        elif violations:
            log_violation("evidence_gate", "craft-excellence", "超长或单次短函数，需整理本轮改动")
            block("代码规范（规则 craft-excellence）：\n" + "\n".join(violations[:5])[:800] + "\n" + VERDICT_HINT)
        else:
            print(json.dumps({"systemMessage": note}, ensure_ascii=False))


def external_review(prompt, uses, results, final):
    model, findings = review(prompt, uses, results, final, authorized=True)
    if findings:
        for rule, evidence in findings:
            log_violation("rule_review", rule, evidence)
        enforced = [(rule, evidence) for rule, evidence in findings if not trial(rule)]
        if enforced:
            block(f"独立复核（{model}，只读）对照你的规则发现疑似违规。请你作为裁决者逐条判断：属实就先改正再结束；不属实用一句话说明理由后结束。\n"
                  + "\n".join(f"- [{rule}] {evidence}" for rule, evidence in enforced) + "\n" + VERDICT_HINT)
            return True
    return False


main()
