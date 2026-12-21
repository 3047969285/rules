#!/usr/bin/env python3
"""结束时核对构建与源码。仅在本轮明确授权时附加独立复核意见。"""
import json
import os
import re
import sys

from _cfg import enabled, log_violation, reviewers, trial
from rulehub import preflight
from rulehub.verification import EDIT_TOOLS, review_runs
from _secrets import redact
from stop_gate import compile_problem, obj, read_turn
from rulehub.review_run import ask_reviewer, extract_json
from rulehub.reviewer import IDS, instructions

KEY_LINE = re.compile(r"Ran \d+ tests?|^OK\b|FAILED|passed|failed|Error|Traceback|✔|✘|错误|失败")


def clip(text, limit):
    """超长时保留头尾各一半 中间的省略要明说"""
    return text if len(text) <= limit else text[:limit // 2] + " …（中间省略）… " + text[-(limit // 2):]


def packet(events, uses, succeeded, final):
    results = events.results
    names, latest = review_runs(uses, succeeded, results)
    labels = {uid: " [不作本版成功依据]" for uid in names}
    if not events.unverified:
        for uid, scope, count in latest.values():
            kind = "全套" if scope == "full" else "定向"
            number = f" {count} 项" if type(count) is int else ""
            labels[uid] = f" [{kind}通过{number}]"
    ops = []
    for use in uses[-15:]:
        uid, name, params = use["id"], use["name"], use["input"]
        if name in EDIT_TOOLS:
            ops.append(f"{name} {params.get('file_path', '')}")
        elif name == "Bash":
            cmd = redact(str(params.get("command", "")))
            out = redact(results.get(uid, ""))
            test = names.get(uid, "无")
            key = " | ".join(line.strip() for line in out.splitlines() if KEY_LINE.search(line))[:300]
            ops.append(f"Bash: {clip(cmd, 400)} [含测试命令: {test}]{labels.get(uid, '')}\n  输出: {clip(out, 1600)}"
                       + (f"\n  关键行: {key}" if key and len(out) > 1600 else ""))
        else:
            ops.append(str(name))
    prompt, final = redact(events.prompt), redact(final)
    text = f"用户原话:\n{prompt[:1500]}\n\n本轮操作:\n" + ("\n".join(ops) or "(无)") + f"\n\n准备给用户的回答:\n{final[:2500]}"
    return redact(text)[:12000]


def external_review(events, uses, succeeded, final):
    model = reviewers()["claude"]
    prompt = instructions() + "\n\n=== 待复核内容 ===\n" + packet(events, uses, succeeded, final)
    data = extract_json(ask_reviewer(prompt, model, authorized=True))
    items = (data or {}).get("violations", [])
    if not isinstance(items, list):
        return ""
    notes = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("rule"), str) or item["rule"] not in IDS:
            continue
        if not isinstance(item.get("evidence"), str):
            continue
        rule, detail = item["rule"], redact(item["evidence"])[:200].strip()
        if not detail:
            continue
        log_violation("rule_review", rule, detail)
        if not trial(rule):
            notes.append(f"- [{rule}] {detail}")
            if len(notes) == 5:
                break
    return f"独立复核建议（{model}）\n" + "\n".join(notes) if notes else ""


def main():
    combined = "--all" in sys.argv[1:]
    evidence = enabled("evidence_gate")
    if not evidence and not (combined and enabled("stop_gate")):
        return
    data = obj(sys.stdin.read())
    if data.get("stop_hook_active") or not isinstance(data.get("transcript_path"), str):
        return
    turn = data.get("turn_id")
    review = (evidence and isinstance(turn, str) and bool(turn.strip())
              and turn == os.environ.get("RULEHUB_REVIEW_TURN") and enabled("rule_review"))
    try:
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
        events = read_turn(data["transcript_path"], cwd, review=review)
    except (OSError, ValueError):
        print(json.dumps({"systemMessage": "未能读取本轮工具记录，请手动复核编译与测试。"}, ensure_ascii=False))
        return
    reason = compile_problem(events) if combined else ""
    notes = []
    if evidence:
        uses, succeeded = events.confirmed()
        paths = [u["input"].get("file_path") for u in uses if u["name"] in EDIT_TOOLS]
        violations = []
        note = preflight.notice(paths, cwd, violations=violations)
        if violations:
            log_violation("evidence_gate", "craft-excellence", "超长或单次短函数，需整理本轮改动")
            if not trial("craft-excellence"):
                reason = (reason + "\n代码规范（规则 craft-excellence）\n" + "\n".join(violations[:5])[:800]).strip()
        elif note and trial("craft-excellence"):
            log_violation("evidence_gate", "craft-excellence", "结束时发现源码质量复核项或未验证项")
        elif note:
            notes.append(note)
        if events.unverified:
            notes.append("本轮 Git 变化未完整读取，无法确认全部受影响文件。")
        if review and not reason and uses:
            final = data.get("last_assistant_message") or events.final
            if isinstance(final, str) and final.strip():
                notes.append(external_review(events, uses, succeeded, final))
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    elif any(notes):
        print(json.dumps({"systemMessage": "\n".join(filter(None, notes))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
