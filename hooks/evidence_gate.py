#!/usr/bin/env python3
"""结束时核对构建与源码。仅在本轮明确授权时附加独立复核意见。"""
import json
import os
import re
import sys
from typing import NamedTuple

from _cfg import enabled, log_violation, reviewers, trial
from rulehub import preflight, review_run
from rulehub.verification import EDIT_TOOLS, review_runs
from _secrets import redact
from stop_gate import compile_problem, obj, read_turn
from rulehub.review_run import ask_reviewer
from rulehub.reviewer import IDS, instructions

KEY_LINE = re.compile(r"Ran \d+ tests?|^OK\b|FAILED|passed|failed|Error|Traceback|✔|✘|错误|失败")


def clip(text, limit):
    """超长时保留头尾各一半 中间的省略要明说"""
    if len(text) <= limit:
        return text
    marker = " …（中间省略）… "
    half = (limit - len(marker)) // 2
    return text[:half] + marker + text[-half:]


def packet(events, uses, succeeded, final):
    results = events.results
    names, latest = review_runs(uses, succeeded, results)
    labels = {uid: " [不作本版成功依据]" for uid in names}
    if not events.unverified:
        for uid, scope, count in latest.values():
            kind = "全套" if scope == "full" else "定向"
            number = f" {count} 项" if type(count) is int else ""
            labels[uid] = f" [{kind}通过{number}]"
    # 上文写入仅用于本地验收和判定时效，不能扩大本次外部复核的材料范围。
    visible = [u for u in uses if u["id"] not in events.prior]
    incomplete = events.unverified or len(visible) != len(uses) or len(visible) > 15
    uses = visible
    ops = []
    if len(uses) > 15:
        ops.append(f"此前 {len(uses) - 15} 次操作已省略")
    for use in uses[-15:]:
        uid, name, params = use["id"], use["name"], use["input"]
        if name in EDIT_TOOLS:
            ops.append(f"{name} {params.get('file_path', '')}")
        elif name == "Bash":
            cmd = redact(str(params.get("command", "")))
            out = redact(results.get(uid, ""))
            incomplete |= len(cmd) > 400 or len(out) > 1600
            test = names.get(uid, "无")
            key = " | ".join(line.strip() for line in out.splitlines() if KEY_LINE.search(line))[:300]
            ops.append(f"Bash: {clip(cmd, 400)} [含测试命令: {test}]{labels.get(uid, '')}\n  输出: {clip(out, 1600)}"
                       + (f"\n  关键行: {key}" if key and len(out) > 1600 else ""))
        else:
            ops.append(str(name))
    # 给目标和结论单独留出空间，避免长日志覆盖要审的内容。
    prompt, final = redact(events.prompt), redact(final)
    prefix = f"用户原话:\n{clip(prompt, 1500)}\n\n本轮操作:\n"
    suffix = f"\n\n准备给用户的回答:\n{clip(final, 2500)}"
    evidence = redact("\n".join(ops) or "(无)")
    budget = 12000 - len(prefix) - len(suffix)
    incomplete |= len(prompt) > 1500 or len(final) > 2500 or len(evidence) > budget
    return prefix + clip(evidence, budget) + suffix, incomplete


class Review(NamedTuple):
    status: str
    message: str


def external_review(events, uses, succeeded, final, *, authorized=False):
    if not authorized:
        return Review("skipped", "本轮复核未启用")
    if not any(u["id"] not in events.prior for u in uses) or not isinstance(final, str) or not final.strip():
        return Review("skipped", "缺少可复核材料")
    model = reviewers()["claude"]
    summary, incomplete = packet(events, uses, succeeded, final)
    prompt = instructions() + "\n\n=== 待复核内容 ===\n" + summary
    raw = ask_reviewer(prompt, model, authorized=authorized)
    if not raw:
        return Review("unknown", review_run.last_error or "未收到复核结果")
    data = review_run.extract_json(raw)
    if data is None or not isinstance(data.get("violations"), list):
        return Review("unknown", "未收到唯一、有效的复核记录")
    items = data["violations"]
    # 兼容仅含 violations 的旧格式。显式结论必须与记录一致。
    if set(data) != {"violations"} and (set(data) != {"status", "violations"}
            or data["status"] != ("fail" if items else "pass")):
        return Review("unknown", "复核结论不完整或与记录冲突")
    if not items:
        if incomplete:
            return Review("unknown", "复核材料有省略或未完整核实，现有结论仅覆盖已审部分")
        return Review("pass", "所审材料未发现违规")
    notes = []
    invalid = False
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("rule"), str)
                or item["rule"] not in IDS or not isinstance(item.get("evidence"), str)
                or not item["evidence"].strip()):
            invalid = True
            continue
        rule, detail = item["rule"], redact(item["evidence"].strip())[:200]
        log_violation("rule_review", rule, detail)
        if not trial(rule) and len(notes) < 5:
            notes.append(f"- [{rule}] {detail}")
    if not notes and invalid:
        return Review("unknown", "复核记录缺少可核实的依据")
    # 试运行项仍只记日志，不能将其计作通过。
    return Review("fail", "\n".join(notes))


def main():
    combined = "--all" in sys.argv[1:]
    evidence = enabled("evidence_gate")
    if not evidence and not (combined and enabled("stop_gate")):
        return
    data = obj(sys.stdin.read())
    if data.get("stop_hook_active") or not isinstance(data.get("transcript_path"), str):
        return
    turn = data.get("turn_id")
    requested = (evidence and isinstance(turn, str) and bool(turn.strip())
                 and turn == os.environ.get("RULEHUB_REVIEW_TURN"))
    review = requested and enabled("rule_review")
    try:
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else None
        events = read_turn(data["transcript_path"], cwd, review=review)
    except (OSError, ValueError):
        msg = "未能读取本轮工具记录，请手动复核编译与测试。"
        print(json.dumps({"systemMessage": msg + ("独立复核未执行。" if requested else "")}, ensure_ascii=False))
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
    if requested:
        final = data.get("last_assistant_message") or events.final
        if reason:
            reason += "\n独立复核未执行，本地检查未通过。"
        else:
            result = external_review(events, uses, succeeded, final, authorized=review)
            if result.message:
                label = {"pass": "通过", "fail": "未通过", "unknown": "证据不足", "skipped": "未执行"}[result.status]
                notes.append(f"独立复核{label}\n{result.message}")
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    elif any(notes):
        print(json.dumps({"systemMessage": "\n".join(filter(None, notes))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
