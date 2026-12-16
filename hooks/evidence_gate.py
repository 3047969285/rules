#!/usr/bin/env python3
"""Stop 证据闸门与独立复核 先确定性检查声称有没有证据 再让最便宜的模型对照规则复核 每次结束最多拦一次"""
import json
import os
import re
import sys

from _cfg import changes, enabled, log_violation, reviewers, trial
from rulehub.experiment import VERDICT_HINT
from rulehub import preflight
from rulehub.verification import confirmed_result, is_source, project_root, suite
from _secrets import redact
from stop_gate import obj, outcome
from rulehub.review_run import ask_reviewer, extract_json
from rulehub.reviewer import IDS, instructions

CLAIM = re.compile(r"已实测|实测(?:通过|过|结果|确认|有效)|经实测|验证通过|已验证|测试(?:已|全部|全部已|均已|都)?通过|全部通过|全过|都通过|编译通过|已拦截|都被拦|已生效|运行正常|已跑通|跑通了|已修复|已完成|搞定了?")
NEGATION = re.compile(r"[未没不无]")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
CODE_EXT = (".py", ".java", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".json", ".toml", ".yml", ".yaml", ".xml", ".sh", ".mdc",
            ".html", ".css", ".swift", ".kt", ".go", ".rs", ".c", ".cpp", ".h", ".sql", ".gradle")
TEST_CMD = re.compile(r"unittest|pytest|py\.test|\bmvnw?\b.*\b(?:test|verify|install|package)\b|\bgradlew?\b.*\b(?:test|check|build)\b|"
                      r"\b(?:npm|yarn|pnpm) (?:run |run-script )?test|go test|cargo test|swift test|xcodebuild.*\btest\b")
KEY_LINE = re.compile(r"Ran \d+ tests?|^OK\b|FAILED|passed|failed|Error|Traceback|✔|✘|错误|失败")
SYNTHETIC = ("Stop hook feedback", "<system-reminder>", "[Request interrupted")


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def is_real_user(entry):
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSynthetic"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return False
    text = text_of(content)
    return bool(text.strip()) and not text.startswith(SYNTHETIC)


def codex_turn(payloads, cwd, last):
    """按调用标识关联 Codex 操作和实际退出状态，异步轮询沿用原命令标识。"""
    prompt, uses, results, succeeded = "", [], {}, set()
    sessions, polls, final = {}, {}, ""
    for item in payloads:
        kind, name, uid = item.get("type"), item.get("name"), item.get("call_id")
        if kind == "message":
            content = item.get("content") or []
            text = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            if item.get("role") == "user":
                prompt = text
            elif item.get("role") == "assistant" and item.get("phase") != "commentary":
                final = text
        elif kind in ("custom_tool_call", "function_call") and isinstance(uid, str):
            args = obj(item.get("arguments"))
            if name == "apply_patch":
                patch = {"tool_name": name, "tool_input": {"command": item.get("input")}, "cwd": cwd}
                for change in changes(patch):
                    uses.append({"name":"Edit", "id":uid, "input":{"file_path":change["file_path"]}})
            elif name == "write_stdin" and str(args.get("session_id")) in sessions:
                polls[uid] = sessions[str(args["session_id"])]
            elif name in ("exec_command", "shell_command"):
                uses.append({"name":"Bash", "id":uid, "input":{"command":args.get("cmd", args.get("command", "")), "workdir":args.get("workdir") or cwd}})
            else:
                uses.append({"name":name, "id":uid})
        elif kind in ("function_call_output", "custom_tool_call_output") and isinstance(uid, str):
            ref = polls.get(uid, uid)
            output = str(item.get("output", ""))
            running = re.search(r"^Process running with session ID (\d+)", output[:512].split("Output:",1)[0], re.M)
            if running:
                sessions[running[1]] = ref
            elif outcome(item) is True:
                succeeded.add(ref)
            payload = obj(output).get("output", output)
            results[ref] = (results.get(ref, "") + "\n" + str(payload)).strip()
    uses = [u for u in uses if u["name"] != "Edit" or u["id"] in succeeded]
    return prompt, uses, results, last or final, succeeded


def parse_turn(path, cwd=None, last=None):
    """返回 (用户原话, 本轮工具调用列表, 工具结果表, 最终回答)"""
    entries, payloads = [], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    continue
                item = obj(entry.get("payload"))
                if entry.get("type") == "response_item":
                    if item.get("type") == "message" and item.get("role") == "user":
                        payloads.clear()
                    payloads.append(item)
                elif entry.get("type") in ("assistant", "user"):
                    if is_real_user(entry):
                        entries.clear()
                    entries.append(entry)
            except ValueError:
                pass
    if payloads:
        return codex_turn(payloads, cwd, last)
    start = max((i for i, e in enumerate(entries) if is_real_user(e)), default=-1)
    prompt = text_of(entries[start]["message"]["content"]) if start >= 0 else ""
    uses, results, final, succeeded = [], {}, "", set()
    for e in entries[start + 1:]:
        content = (e.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        if e.get("type") == "assistant":
            uses += [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
            text = text_of(content)
            final = text if text.strip() else final
        else:
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    results[b.get("tool_use_id")] = text_of(b.get("content"))
                    if b.get("tool_use_id") and not b.get("is_error") and b.get("exit_code", 0) == 0:
                        succeeded.add(b["tool_use_id"])
    return prompt, uses, results, final, succeeded


def code_edits(uses):
    return [(i, u) for i, u in enumerate(uses)
            if u.get("name") in EDIT_TOOLS and str((u.get("input") or {}).get("file_path", "")).endswith(CODE_EXT)]


def find_claim(text):
    """第一个肯定的完成或验证声称 前两个字里带 未 没 不 无 的当作否定 不算"""
    return next((m for m in CLAIM.finditer(text) if not NEGATION.search(text[max(0, m.start() - 2):m.start()])), None)


def evidence_problem(uses, final, succeeded, results):
    """返回 (规则, 说明) 或 None"""
    claim = find_claim(final)
    if not claim:
        return None
    if not uses:
        return "code-first-facts", f"你的回答声称了验证或完成（命中「{claim.group(0)}」），但本轮没有调用任何工具，没有证据支撑。请先实际运行验证，或把表述改成「未验证」。"
    edits = code_edits(uses)
    if not edits:
        return None
    last = edits[-1][0]
    after = [u for u in uses[last + 1:] if u.get("name") == "Bash"]
    path = str(edits[-1][1]["input"].get("file_path", ""))
    if not after:
        return "code-first-facts", f"你修改了代码文件（{os.path.basename(path)}）并声称「{claim.group(0)}」，但最后一次修改之后没有运行任何命令验证。请先验证，或改成「未验证」。"
    checks = [call for call in after if TEST_CMD.search(str((call.get("input") or {}).get("command", "")))]
    if checks and checks[-1].get("id") not in succeeded:
        return "craft-excellence", "最后一次测试缺少对应的成功结果，请核对退出状态并如实说明。"
    tests_claimed = re.search(r"测试.*通过|全过|全部通过", final)
    relevant = {}
    for index, edit in edits:
        location = edit["input"]["file_path"]
        root = project_root(location, tests=True)
        java = is_source(location)
        if not root and tests_claimed and os.path.isabs(location):
            root = os.path.dirname(os.path.realpath(location))
        if root and (tests_claimed or not java or root in relevant):
            relevant[root] = index
    for root, index in relevant.items():
        found = False
        for call in uses[index+1:]:
            if call.get("name") != "Bash":
                continue
            params = call.get("input") or {}
            command = params.get("command", "")
            if not TEST_CMD.search(str(command)):
                continue
            cwd = params.get("workdir")
            whole, directory = suite(command, cwd)
            if directory == root or (directory is None and not cwd and len(relevant) == 1):
                uid = call.get("id")
                found = whole and uid in succeeded and confirmed_result(command, results.get(uid, ""))
        if not found:
            return "craft-excellence", ("改动工程有测试，缺少对应的全套测试成功记录。"
                                        "请核对实际通过数量与运行范围。空输出、跳过、过滤或其他工程的成功均不能证明本工程全部通过。")
    return None


def clip(text, limit):
    """超长时保留头尾各一半 中间的省略要明说"""
    return text if len(text) <= limit else text[:limit // 2] + " …（中间省略）… " + text[-(limit // 2):]


def packet(prompt, uses, results, final):
    ops = []
    for u in uses[-15:]:
        inp = u.get("input") or {}
        if u.get("name") == "Bash":
            cmd, out = redact(str(inp.get("command", ""))), redact(results.get(u.get("id"), ""))
            test = TEST_CMD.search(cmd)
            key = " | ".join(l.strip() for l in out.splitlines() if KEY_LINE.search(l))[:300]
            ops.append(f"Bash: {clip(cmd, 400)} [含测试命令: {test.group(0) if test else '无'}]\n  输出: {clip(out, 1600)}"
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
    if not enabled("evidence_gate"):
        return
    data = json.load(sys.stdin)
    if data.get("stop_hook_active") or not data.get("transcript_path"):
        return
    prompt, uses, results, final, succeeded = parse_turn(data["transcript_path"], data.get("cwd"), data.get("last_assistant_message"))
    if not final:
        return
    if data.get("cwd"):
        for use in uses:
            if use.get("name") == "Bash":
                params = use.setdefault("input", {})
                params["workdir"] = os.path.join(data["cwd"], params.get("workdir") or ".")
    problem = evidence_problem(uses, final, succeeded, results)
    if problem:
        log_violation("evidence_gate", problem[0], problem[1][:120])
        if not trial(problem[0]):
            block("证据闸门（规则 " + problem[0] + "）：" + problem[1] + "\n" + VERDICT_HINT)
            return
    if enabled("rule_review") and (uses or find_claim(final)):
        turn = data.get("turn_id")
        if isinstance(turn, str) and turn.strip() and turn == os.environ.get("RULEHUB_REVIEW_TURN"):
            if external_review(prompt, uses, results, final):
                return
    paths = [u["input"]["file_path"] for _, u in code_edits(uses) if u.get("id") in succeeded]
    if note := preflight.notice(paths, data.get("cwd")):
        if trial("craft-excellence"):
            log_violation("evidence_gate", "craft-excellence", "结束时发现源码质量复核项或未验证项")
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
