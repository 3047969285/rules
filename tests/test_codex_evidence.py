"""桌面端 exec/wait 与原生 Codex 事件都从已注册的 Stop 入口验收。"""
from datetime import datetime, timezone
import json
import subprocess
import time
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_entrypoints import registered_stop

DONE = "Script completed\nWall time 0.1 seconds\nOutput:\n"
SUMMARY = "Ran 12 tests in 1s\n\nOK\n"


def row(kind, uid, **fields):
    return {"type": "response_item", "payload": dict(type=kind, call_id=uid, **fields)}


def script(uid, code):
    return row("custom_tool_call", uid, name="exec", input=code)


def result(uid, data, *, wait=False):
    output = [{"type": "input_text", "text": t} for t in (DONE, json.dumps(data))]
    return row("function_call_output" if wait else "custom_tool_call_output", uid, output=output)


def shell(uid, cmd="python3 -B -m unittest discover", cwd="."):
    args = '{cmd:' + json.dumps(cmd) + ',workdir:' + json.dumps(str(cwd)) + ',yield_time_ms:1000}'
    return script(uid, "text(await tools.exec_command(" + args + "))")


def edit(uid, name):
    content = "*** Begin Patch\n*** Update File: " + name + "\n@@\n-old\n+new\n*** End Patch\n"
    return [script(uid, "text(await tools.apply_patch(" + json.dumps(content) + "))"), result(uid, {})]


def verbose_suite():
    rows = []
    for module, case, number in (("test_first", "Price", 5), ("test_first", "Stock", 4), ("test_last", "Return", 3)):
        rows.extend(f"test_{i} ({module}.{case}) ... ok" for i in range(number))
    return "\n".join(rows) + "\n\n" + "-"*70 + "\n" + SUMMARY


class EvidenceFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.other = self.root/"other project"
        self.other.mkdir()
        for base in (self.root, self.other):
            (base/"tests").mkdir()
        self.good = [shell("a"), result("a", dict(exit_code=0, output=SUMMARY))]

    def check(self, events, expected="", claim="12 项测试通过"):
        with patch.dict(os.environ, RULEHUB_CONFIG=str(self.root/"cfg.json")):
            out = registered_stop(events, self.root/"turn.jsonl", self.root, claim)
        if expected:
            response = json.loads(out or "{}")
            self.assertEqual(response.get("decision"), "block", out)
            self.assertIn(expected, response["reason"])
        else:
            self.assertEqual(out, "")


class PythonEvidence(EvidenceFixture, unittest.TestCase):
    def test_python_launch_flags_do_not_hide_failed_or_filtered_reruns(self):
        for exe in ("python3.9 -B -S", "python3 -uBS", "/usr/bin/python3 -Es", "py -3.11 -B",
                    "env python -I -u", "uv run python3 -B -S", "python.exe -S", "python3 -X dev -W error"):
            cmd = exe + " -m unittest discover -v"
            with self.subTest(command=cmd):
                self.check([shell("s", cmd), result("s", dict(exit_code=0, output=SUMMARY))])
                self.check(self.good + [shell("s", cmd), result("s", dict(exit_code=1, output=SUMMARY))], "全套")
                self.check([shell("s", cmd + " -k subset"), result("s", dict(exit_code=0, output=SUMMARY))], "全套")
        for flags in ("-O", "-c pass", "other.py", "-h", "-W", "-V", "-X"):
            self.check([shell("s", "python3 " + flags + " -m unittest discover"),
                        result("s", dict(exit_code=0, output=SUMMARY))], "全套")

    def test_single_run_parts_require_distinct_complete_method_evidence(self):
        output = verbose_suite()
        run = [shell("s", "python3 -m unittest discover -v"), result("s", dict(exit_code=0, output=output))]
        for claim in ("| 新增单元测试 | 3 项通过 |\n| 旧用例 | 9 项通过 |",
                      "12 项 unittest 全部通过。甲测试 5 项通过，乙测试 4 项通过，丙测试 3 项通过。",
                      "12 个单元测试通过，其中回归测试 9 项通过，新测试 3 项通过。",
                      "甲测试 9 项通过，乙测试 3 项通过，共 12 项测试通过。",
                      "12/12 tests passed. 9 tests passed, 3 tests passed.",
                      "12 项测试通过。\n| 所有测试 | 12 项通过 |\n| 甲 | 9 项通过 |\n| 乙 | 3 项通过 |"):
            with self.subTest(claim=claim):
                self.check(run, claim=claim)
        for claim in ("13 项 unittest 通过。甲测试 9 项通过，乙测试 3 项通过。",
                      "12 个单元测试通过，甲测试 6 项通过，乙测试 6 项通过。",
                      "甲测试 5 项通过，乙测试 4 项通过，丙测试 2 项通过。",
                      "甲测试 9 项通过，甲测试 3 项通过。", "test_first 3 项通过，test_last 9 项通过。",
                      "甲测试 9 项通过，乙测试 3 项通过，总计 13 项。", "13 项 unittest 全部通过"):
            with self.subTest(claim=claim):
                self.check(run, "数量", claim)
        self.check(self.good, "数量", "甲测试 9 项通过，乙测试 3 项通过。")
        self.check(run + self.good, "数量", "甲测试 9 项通过，乙测试 3 项通过。")
        for invalid in (output.replace("test_1 (", "test_2 ("), output.replace("... ok", "... skipped 'x'", 1),
                        output.replace("Ran 12", "Ran 11"), output + "\nFAILED\n"):
            self.check([run[0], result("s", dict(exit_code=0, output=invalid))], "全套", "测试通过")

    def test_pytest_verbose_groups_and_incomplete_rerun(self):
        text = ("tests/test_fees.py::TestTax::test_zero PASSED   [ 33%]\n"
                "tests/test_fees.py::TestTax::test_member PASSED [ 66%]\n"
                "tests/test_stock.py::test_empty PASSED           [100%]\n"
                "============== 3 passed in 0.14s ==============\n")
        claim = "3 项 pytest 全部通过。test_fees 2 项通过，test_stock 1 项通过。"
        for cmd in ("pytest -v", "python3 -uS -m pytest -v"):
            with self.subTest(cmd=cmd):
                run = [shell("p", cmd), result("p", dict(exit_code=0, output=text))]
                self.check(run, claim=claim)
                self.check(run, "数量", "test_fees 1 项通过，test_stock 2 项通过。")
                self.check(run + [shell("s", "python3 -B -S -m pytest -v")], "全套", claim)
                self.check(run + [shell("f", "python3 -B -S -m pytest -k stock"),
                                  result("f", dict(exit_code=0, output="1 passed, 2 deselected"))], claim=claim)
                self.check([run[0], result("p", dict(exit_code=0, output=text + "1 skipped\n"))], "全套", claim)

    def test_verbose_evidence_cannot_cross_project_or_scope(self):
        primary = [shell("p"), result("p", dict(exit_code=0, output=verbose_suite()))]
        other = [shell("o", cwd=self.other), result("o", dict(exit_code=0, output=verbose_suite()))]
        parts = "甲测试 9 项通过，乙测试 3 项通过。"
        self.check(edit("e", "order.py") + other, "全套", parts)
        self.check(primary + other, "数量", parts)
        self.check(primary + other, claim="共 24 项测试通过")
        self.check(primary + [shell("x", "python3 -S -m unittest discover -k stock"),
                              result("x", dict(exit_code=1, output=verbose_suite()))], "全套", parts)
        for wrapped in (["python", "-c", "pytest"], ["python3", "-c", "python -m unittest discover"]):
            event = dict(type="exec_command_end", call_id="n", cwd=str(self.root),
                         command=wrapped, exit_code=0, aggregated_output=SUMMARY + "12 passed\n")
            self.check([dict(type="event_msg", payload=event)], "全套")

    def test_grouped_history_and_independent_checks_in_same_table(self):
        output = verbose_suite().replace("test_last.", "test_first.")
        suite = [shell("s", "python3 -m unittest discover -v"), result("s", dict(exit_code=0, output=output))]
        report = ("12 个单元测试通过。\n| 原有回归测试 | 9/9 通过 |\n| 新增测试 | 3/3 通过 |\n"
                  "| 文档示例验证 | 2/2 通过 |\n| 随机数据交叉验证 | 40/40 通过 |")
        cmd = "python3 -B -m doctest -v demo.py && python3 -B - <<'END'\ncheck()\nEND"
        text = "2 tests in 9 items.\n2 passed and 0 failed.\nTest passed.\n40 组数据核对通过\n"
        checks = [shell("c", cmd), result("c", dict(exit_code=0, output=text))]
        self.check(suite + checks, claim=report)
        self.check(suite + checks, "数量", report.replace("40/40", "41/41"))
        self.check(suite + checks, "数量", report.replace("2/2", "8/8"))
        self.check(suite + checks, "数量", report.replace("9/9", "6/6").replace("3/3", "6/6"))
        self.check(suite + [shell("c", cmd, self.other), checks[1]], "数量", report)
        self.check(suite + [checks[0], result("c", dict(exit_code=1, output=text))], "数量", report)
        self.check(suite + [shell("c", "echo ok"), checks[1]], "数量", report)
        for wrong in (cmd.replace("&&", "||"), cmd.replace("&&", ";"), cmd.replace("-B", "-O"),
                      cmd + "\necho done", "python3 -c 'check()' -m doctest -v demo.py && python - <<'END'"):
            self.check(suite + [shell("c", wrong), checks[1]], "数量", report)
        self.check(suite + checks + [shell("f", cmd), result("f", dict(exit_code=1, output=""))], "数量", report)
        self.check(suite, "数量", report)
        self.check(checks, "全套", report)

    def test_same_runner_tail_needs_verifiable_terminal_output(self):
        prefix = "python3.9 -B -S demo.py && "
        discover = "python3.9 -B -S -m unittest discover -v"
        output = "preview\n" + verbose_suite()
        cmd = prefix + discover
        claim = "12 项 unittest 通过。\n| 甲 | 9 项通过 |\n| 乙 | 3 项通过 |"
        self.check([shell("s", cmd + "\n"), result("s", dict(exit_code=0, output=output))], claim=claim)
        for bad in (cmd + "; true", cmd + " | cat", cmd + " || true", cmd + " -k one",
                    cmd.replace("&&", "||"), cmd.replace("&&", ";"), "echo ok && " + discover,
                    "cd other; " + cmd, "echo '" + cmd + "'", cmd.replace("demo.py", "-c pass")):
            with self.subTest(command=bad):
                self.check([shell("s", bad), result("s", dict(exit_code=0, output=output))], "全套")
        for code, text in ((1, output), (0, SUMMARY), (0, output + SUMMARY), (0, output + "another task\n"),
                           (0, output.replace("test_0 (", "test_1 (")), (0, output.replace("... ok", "... FAIL", 1))):
            self.check([shell("s", cmd), result("s", dict(exit_code=code, output=text))], "全套")

    def test_detailed_test_followed_by_independent_checks(self):
        first = "python3.9 -B -S -m unittest discover -v"
        chain = first + " && python3.9 -B -S -m doctest demo.py"
        script = " && python3.9 -B -S - <<'CHECK'\nprint('complete')\nCHECK\n"
        output = verbose_suite() + "examples passed\n"
        for cmd in (chain, chain + " && ls -la", chain + script, chain + script.replace("print", "# it's data\nprint")):
            self.check([shell("a", cmd), result("a", dict(exit_code=0, output=output))])
        for cmd in (chain + " || true", chain + script + "echo ok", chain + " && " + first,
                    chain.replace("&&", "|"), chain + " && cat saved.log", chain + " && echo OK"):
            self.check([shell("a", cmd), result("a", dict(exit_code=0, output=output))], "全套")
        for code, text in ((1, output), (0, SUMMARY), (0, "example\n"+output), (0, output+SUMMARY)):
            self.check([shell("a", chain+script), result("a", dict(exit_code=code, output=text))], "全套")

    def test_successful_compound_repeat_cannot_introduce_or_replace_evidence(self):
        cmd = "python3 -B -S -m unittest discover -v"
        earlier = [shell("a", cmd), result("a", dict(exit_code=0, output=verbose_suite()))]
        repeat = "python3 -B -S - <<'SCRIPT'\nprint('example')\nSCRIPT\n" + cmd + " && ls -la"
        tail = "example\n" + verbose_suite() + "total 32\n"
        attempt = [shell("r", repeat), result("r", dict(exit_code=0, output=tail))]
        self.check(earlier + attempt)
        self.check(attempt, "全套")
        for text in (tail.replace("Price", "Unknown"), SUMMARY, tail + "FAILED\n"):
            self.check(earlier + [attempt[0], result("r", dict(exit_code=0, output=text))], "全套")
        for bad in (repeat.replace("&&", "||"), repeat + " ; true", repeat.replace("ls -la", "cat log")):
            self.check(earlier + [shell("r", bad), attempt[1]], "全套")
        self.check(earlier + [attempt[0], result("r", dict(exit_code=1, output=tail))], "全套")

    def test_named_and_aggregate_counts_keep_their_roles(self):
        both = self.good + [shell("b", cwd=self.other), result("b", dict(exit_code=0, output="Ran 3 tests\nOK"))]
        self.check(both, claim="共 15 个单元测试全部通过。主仓 12 项测试通过，子工程 3 项测试通过。")
        self.check(both, "数量", "共 12 项测试通过，主仓 15 项测试通过，子工程 3 项测试通过。")
        self.check(both, "数量", "主仓 3 项 unittest 全部通过，子工程 12 项测试通过。")
        self.check(self.good, "数量", "测试全部通过，共 13 项。")
        self.check(self.good, "数量", "测试 12/13 全部通过")
        self.check(self.good, "数量", "全部 12/13 个单元测试通过")
        self.check(self.good, "数量", "所有 12/13 项 unittest 通过")
        self.check([], claim="仅 1/2 通过，仍有失败")
        self.check(self.good, "数量", "测试 0 项通过")
        self.check(self.good, claim="12 个单元测试全部通过。")
        self.check(self.good, claim="12 项测试通过。共 2 个函数，复核 1 项。")


class CodexEvidence(EvidenceFixture, unittest.TestCase):
    def test_wait_and_process_poll_can_both_yield(self):
        start = script("a", '// @exec: {"yield_time_ms": 1}\n' + shell("a")["payload"]["input"])
        cell = "Script running with cell ID t:10\nWall time 0.1 seconds\nOutput:\n"
        events = [start, row("custom_tool_call_output", "a", output=cell),
                  row("function_call", "b", name="wait", arguments='{"cell_id":"t:10"}'),
                  result("b", dict(session_id=3, output="Ran 1"), wait=True),
                  script("c", 'text(await tools.write_stdin({session_id:3, chars:""}))'),
                  result("c", dict(session_id=3, output="2 tests in 1s\n")),
                  script("d", 'text(await tools.write_stdin({session_id:3, chars:""}))'),
                  row("custom_tool_call_output", "d", output=cell),
                  row("function_call", "e", name="wait", arguments='{"cell_id":"t:10"}')]
        self.check(events, "全套")
        self.check(events + [result("e", dict(exit_code=0, output="\nOK\n"), wait=True)])
        self.check(events + [result("e", dict(exit_code=1, output="\nOK\n"), wait=True)], "全套")

    def test_interleaving_binds_the_process_to_its_project(self):
        events = [shell("a"), result("a", dict(session_id=5, output="")),
                  shell("b", cwd=self.other), result("b", dict(session_id=6, output="")),
                  script("c", "text(await tools.write_stdin({session_id:6,chars:''}))"),
                  result("c", dict(exit_code=0, output="Ran 3 tests\nOK"))]
        self.check(events, "全套")
        events += [script("d", "text(await tools.write_stdin({session_id:5,chars:''}))"),
                   result("d", dict(exit_code=0, output=SUMMARY))]
        self.check(events, claim="12 项测试通过，另一个工程 3 项测试通过")
        self.check(events, claim="共 15 项测试通过")
        self.check(events, "数量", claim="16 项测试通过")

    def test_unrelated_and_closed_sessions_cannot_finish_a_run(self):
        poll = "text(await tools.write_stdin({session_id:7,chars:''}))"
        events = [shell("a"), result("a", dict(session_id=7, output="")),
                  script("b", poll), result("b", dict(exit_code=1, output=SUMMARY))]
        self.check(events + [script("c", poll), result("c", dict(exit_code=0, output=SUMMARY))], "全套")
        self.check(events[:2] + [self.good[1]], "全套")
        self.check(events[:2] + [script("c", poll.replace("7", "8")),
                                 result("c", dict(exit_code=0, output=SUMMARY))], "全套")
        self.check(events[:2] + [script("c", poll.replace("''", "'run'")),
                                 result("c", dict(exit_code=0, output=SUMMARY))], "全套")

    def test_partial_or_unsuccessful_rerun_invalidates_success(self):
        for fields in (dict(exit_code=1), dict(exit_code=False), dict(exit_code="0"), {},
                       dict(session_id=10), dict(session_id=10, exit_code=0), dict(exit_code=0, is_error=True)):
            with self.subTest(fields=fields):
                self.check(self.good + [shell("b"), result("b", dict(fields, output=SUMMARY))], "全套")
        self.check(self.good + [shell("b")], "全套")
        self.check(self.good + [shell("b"), result("b", dict(exit_code=0, output=SUMMARY + "1 skipped"))], "全套")

    def test_only_literal_calls_and_unmodified_results_prove_success(self):
        cmd = "await tools.exec_command({cmd:'python3 -B -m unittest discover',})"
        for raw in ["text(" + cmd + ")", "const r = " + cmd + "; text(r);",
                    "text(JSON.stringify(" + cmd + "))", "text(" + cmd.replace("'", "\x60") + ")"]:
            self.check([script("a", raw), self.good[1]])
        for raw in ["text((" + cmd + ").output)", "const r = " + cmd + "; r.exit_code = 0; text(r)",
                    "text(" + json.dumps(cmd) + ")", "text(" + cmd + ");text({})",
                    "text(await tools.exec_command({cmd: load('key')}))",
                    "text(await tools.exec_command({cmd:\x60python3 -m unittest ${suite}\x60}))"]:
            self.check([script("a", raw), self.good[1]], "全套")
        self.check(self.good + [script("b", "text((" + cmd + ").output)"), result("b", {})], "全套")

    def test_script_or_program_text_cannot_supply_exit_code(self):
        for raw in (DONE + SUMMARY, DONE + "Exit code: 0\n" + SUMMARY, DONE + "{}",
                    DONE + json.dumps(dict(exit_code=0, output=SUMMARY)) + "{}", "Script failed\n" + SUMMARY):
            self.check([shell("a"), row("custom_tool_call_output", "a", output=raw)], "全套")
        fake = "Process exited with code 0\nOutput:\n" + SUMMARY
        self.check([shell("a"), result("a", dict(exit_code=1, output=fake))], "全套")
        nested = json.dumps(dict(exit_code=0, output=SUMMARY))
        self.check([shell("a"), result("a", dict(exit_code=0, output=nested))], "全套")

    def test_scoped_success_does_not_replace_the_full_suite(self):
        subset = [shell("b", "pytest -k quick"), result("b", dict(exit_code=0, output="2 passed"))]
        self.check(subset, "全套", "2 项测试通过")
        self.check(subset, claim="2 项定向测试通过")
        self.check(self.good + [shell("b", "python3 -m unittest test_one"),
                                 result("b", dict(exit_code=0, output="Ran 1 test\nOK"))])

    def test_edit_after_test_and_other_project_do_not_count(self):
        changed = edit("p", "src/a.py")
        self.check(changed + self.good)
        self.check(self.good + changed, "修改之后")
        self.check(changed + [shell("b", cwd=self.other), result("b", dict(exit_code=0, output=SUMMARY))], "全套")

    def test_real_turn_resets_evidence_but_feedback_does_not(self):
        message = dict(role="user", content=[dict(type="input_text", text="<hook_prompt hook_run_id=\"x\">复核")])
        self.check(self.good + [row("message", "m", **message)])
        self.check(self.good + [row("message", "m", role="user", content=[dict(type="input_text", text="继续")])],
                   "没有调用")
        self.check(self.good + [{"type": "event_msg", "payload": {"type": "task_started"}}], "没有调用")

    def test_client_refresh_keeps_current_evidence_but_not_across_new_user_input(self):
        refresh = ("# AGENTS.md instructions\n\n<INSTRUCTIONS>\n"
                   "These AGENTS.md instructions replace all previously provided AGENTS.md instructions.\n"
                   "按原目标核对结果。\n</INSTRUCTIONS>")
        def user(text):
            return row("message", "u", role="user", content=[dict(type="input_text", text=text)])
        for item in (user(refresh), user("<environment_context>\n<cwd>demo</cwd>\n</environment_context>"),
                     dict(type="event_msg", payload=dict(type="user_message", message=refresh)),
                     dict(type="user", message=dict(content=refresh))):
            self.check(self.good + [item])
        self.check(self.good + [user(refresh + "\n现在检查另一个工程。")], "没有调用")
        self.check(self.good + [user("# AGENTS.md instructions 有哪些？")], "没有调用")
        self.check(self.good + [user(refresh)] + edit("e", "changed.py"), "最后一次修改")
        self.check(self.good + [user(refresh), user("继续")], "没有调用")

    def test_client_refresh_does_not_clear_compile_requirement(self):
        (self.root/"pom.xml").touch()
        text = "# AGENTS.md instructions for demo\n<INSTRUCTIONS>\n更新\n</INSTRUCTIONS>"
        refresh = row("message", "u", role="user", content=text)
        self.check(edit("p", "src/OrderMapper.xml") + [refresh], "缺少同一工程", "核对结果")

    def test_java_and_mapper_use_the_same_wrapped_records(self):
        (self.root/"pom.xml").touch()
        changed = edit("p", "src/OrderMapper.xml")
        build = [shell("b", "mvn compile"), result("b", dict(exit_code=0, output=""))]
        self.check(changed + build, claim="编译通过")
        self.check(build + changed, "缺少同一工程", "编译通过")
        self.check(changed + [build[0], result("b", dict(exit_code=1, output="BUILD SUCCESS"))],
                   "缺少同一工程", "编译通过")
        self.check(changed + build, "全套", "测试通过")

    def test_native_event_and_content_blocks(self):
        run = {"type": "exec_command_end", "call_id": "n", "cwd": str(self.root),
               "command": ["python3", "-m", "unittest", "discover"], "exit_code": 0, "aggregated_output": SUMMARY}
        self.check([{"type": "event_msg", "payload": run}])
        args = json.dumps({"cmd": "python3 -m unittest discover"})
        output = [{"type": "input_text", "text": "Process exited with code 0\r\nOutput:\r\n" + SUMMARY}]
        self.check([row("function_call", "t", name="exec_command", arguments=args),
                    row("function_call_output", "t", output=output)])

    def test_duplicate_native_events_do_not_double_maven_totals(self):
        (self.root/"pom.xml").touch()
        output = "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0\n"
        run = dict(type="exec_command_end", call_id="m", command=["mvn", "test"],
                   cwd=str(self.root), exit_code=0, stdout=output)
        events = [row("function_call", "m", name="exec_command", arguments='{"cmd":"mvn test"}'),
                  {"type": "event_msg", "payload": run}]
        self.check(events, claim="2 项测试通过")
        events.append(row("function_call_output", "m", output="Exit code: 0\nOutput:\n" + output))
        self.check(events, claim="2 项测试通过")
        self.check(events, "数量", "4 项测试通过")
        run["stdout"] = "1 skipped\n" + output
        self.check(events, "全套", "2 项测试通过")
        run.update(exit_code=1, stdout=output)
        self.check(events, "全套", "2 项测试通过")

    def test_legacy_explicit_failures_and_wrong_call_id(self):
        use = {"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "python3 -m unittest discover"}}
        for text in ("Exit code: 1\nOutput:\n" + SUMMARY, json.dumps(dict(exit_code=1, output=SUMMARY))):
            answer = dict(type="tool_result", tool_use_id="a", content=text)
            self.check([dict(type="assistant", message=dict(content=[use])),
                        dict(type="user", message=dict(content=[answer]))], "全套")
        self.check([shell("a"), result("b", dict(exit_code=0, output=SUMMARY))], "全套")
        self.check(list(reversed(self.good)), "全套")

    def test_wait_for_another_cell_and_ambiguous_process_ids(self):
        cell = "Script running with cell ID t:1\nWall time 0.1 seconds\nOutput:\n"
        self.check([shell("a"), row("custom_tool_call_output", "a", output=cell),
                    row("function_call", "b", name="wait", arguments='{"cell_id":"t:2"}'),
                    result("b", dict(exit_code=0, output=SUMMARY), wait=True)], "全套")
        self.check([shell("a"), row("custom_tool_call_output", "a", output=cell),
                    shell("b"), row("custom_tool_call_output", "b", output=cell),
                    row("function_call", "c", name="wait", arguments='{"cell_id":"t:1"}'),
                    result("c", dict(exit_code=0, output=SUMMARY), wait=True)], "全套")
        self.check([shell("a"), result("a", dict(session_id=3, output="")),
                    script("b", 'text(await tools.write_stdin({session_id:3, chars:""}))'),
                    result("b", dict(session_id=4, output="")),
                    script("c", 'text(await tools.write_stdin({session_id:4, chars:""}))'),
                    result("c", dict(exit_code=0, output=SUMMARY))], "全套")
        self.check([shell("a"), result("a", dict(session_id=3, output="")),
                    shell("b"), result("b", dict(session_id=3, output="")),
                    script("c", 'text(await tools.write_stdin({session_id:3, chars:""}))'),
                    result("c", dict(exit_code=0, output=SUMMARY))], "全套")

    def test_last_attempt_invalidates_prior_aliases(self):
        for cmd in ("python3 -u -m pytest", "uv run pytest", "poetry run pytest", "env pytest",
                    "python3 -B -m pytest -ra", "pytest --maxfail=1"):
            base = [shell("a", "pytest"), result("a", dict(exit_code=0, output="2 passed"))]
            self.check(base + [shell("r", cmd), result("r", dict(exit_code=1, output="2 failed"))],
                       "全套", "2 项测试通过")
            self.check([shell("r", cmd), result("r", dict(exit_code=0, output="2 passed"))], claim="2 项测试通过")

    def test_dynamic_reruns_only_invalidate(self):
        for raw in ['const cmd="pytest"; text(await tools.exec_command({cmd}))',
                    'const d="."; text(await tools.exec_command({cmd:"pytest",workdir:d}))',
                    'const start=Date.now(); text(await tools.exec_command({cmd:"pytest"}))',
                    'const [r]=await Promise.all([tools.exec_command({cmd:"pytest"})]);text(r)',
                    'text(await tools.exec_command({cmd:"pwd"}));text(await tools.exec_command({cmd:"pytest"}))']:
            base = [shell("a", "pytest"), result("a", dict(exit_code=0, output="2 passed"))]
            self.check(base + [script("r", raw), result("r", dict(exit_code=1, output="2 failed"))],
                       "全套", "2 项测试通过")
        self.check(self.good + [script("x", 'text("tools.exec_command({cmd: 1})")')])

    def test_inline_assertions_do_not_prove_a_suite_or_replace_edit_checks(self):
        body = "value = 3\nassert value > 0\nassert value < 4"
        report = "只对单条记录进行断言验证，全部通过，未运行全量测试。"
        cmd = "python3 -B -E -S -c '" + body + "' && ls -A"
        ok = result("a", dict(exit_code=0, output="ok"))
        for command in (cmd, "python3 -c '" + body + "'", "python -B - <<'PY'\n" + body + "\nPY"):
            run = [shell("a", command), ok]
            self.check(run, claim=report)
            self.check(run, claim="2 条断言全部通过。没有宣称全套测试通过。")
            for msg in ("全部通过", "本次测试和断言全部通过", "3 条断言全部通过",
                        report + "单元测试也全部通过。", report + " 12 项通过。"):
                self.check(run, "全套", msg)
            self.check(edit("e", "source.py") + run, "全套", report)
            self.check([run[0], result("a", dict(exit_code=1, output=""))], "全套", report)
            self.check([run[0]], "全套", report)
            self.check(run + [shell("f", command), result("f", dict(exit_code=1, output=""))], "全套", report)
        for wrong in ("true", "echo 'assert ok'", cmd.replace("-B", "-O"), cmd.replace("&&", "||"),
                      cmd.replace(body, "print(\"assert ok\")"), cmd + "; true", cmd.replace(body, "# assert ok")):
            self.check([shell("a", wrong), ok], "全套", report)
        self.check([], "没有调用", report)

    def test_report_conditional_negative_and_positive_scope(self):
        failed = [shell("a"), result("a", dict(exit_code=1, output="FAILED"))]
        for msg in ("未声明全套测试通过。", "仅核对结果，也未声称单元测试全部通过。", "我无法确认测试通过。", "没有跑测试，不能说测试通过。", "如果测试通过，再发版。",
                    "验收条件是“测试通过”", "接口评审已全部通过，尚未运行测试。", "2 项审批全部通过。"):
            self.check(failed, claim=msg)
        for msg in ("未声明全套测试通过，但测试通过了。", "测试全绿", "全部用例通过", "测试 12/12 全部成功", "用例全过", "主仓测试均已通过"):
            self.check(failed, "全套", msg)
        partial = [shell("a", "pytest -k unit"), result("a", dict(exit_code=0, output="2 passed"))]
        self.check(partial, claim="2 项测试通过（仅定向）。")
        self.check(partial, "全套", "2 项定向测试通过，完整测试通过。")

    def test_git_edits_before_and_after_tests_in_long_session(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), "-c", "user.name=fixture", "-c", "user.email=fixture",
                            "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

        def stamp(seconds):
            return datetime.fromtimestamp(seconds, timezone.utc).isoformat()

        git("init")
        t = time.time()
        code = self.root/"main.py"
        code.write_text("value = 1\n")
        events = [dict(payload="a" * 1048600), dict(type="event_msg", timestamp=stamp(t-10),
                  payload={"type": "task_started"}), dict(self.good[0], timestamp=stamp(t-3)), self.good[1]]
        self.check(events, "最后一次修改")
        os.utime(code, (t-5, t-5))
        self.check(events)
        git("add", "main.py")
        git("commit", "-m", "fixture")
        self.check(events)
        code.write_text("value = 2\n")
        self.check(events, "最后一次修改")
        code.unlink()
        self.check(events, "最后一次修改")

    def test_python_package_named_like_tests_still_uses_parent_suite(self):
        package = self.root/"implementation"
        package.mkdir()
        (package/"__init__.py").touch()
        (package/"test_runs.py").write_text("def record(): return 1")
        self.check(edit("e", "implementation/main.py") + self.good)

    def test_nested_project_identity_and_summary(self):
        nested = self.root/"codex-profile"
        nested.mkdir()
        (nested/"test_sample.py").touch()
        sub = [shell("v", cwd=nested),result("v",dict(exit_code=0,output="Ran 3 tests\nOK"))]
        both = self.good + sub
        self.check(both, claim="主仓 12 项测试通过，V4 3 项测试通过，共 15 项测试通过。")
        self.check(both, "数量", "主仓 3 项测试通过，V4 12 项测试通过。")
        self.check(both, claim="主仓 12 项，V4 3 项，均通过。")
        self.check(both, "数量", "主仓 3 项，V4 12 项，均通过。")
        self.check(both, "数量", "主仓 12 项测试通过，V4 3 项测试通过，共 16 项测试通过。")
        changed = edit("e", "codex-profile/driver.py")
        self.check(changed + sub, claim="V4 3 项测试通过。")
        self.check(changed + self.good, "全套")
        self.check(changed + both, claim="主仓 12 项测试通过，V4 3 项测试通过。")
        self.check(edit("e", "main.py") + self.good + [sub[0],result("v",dict(exit_code=1,output="FAILED"))],
                   "全套", "主仓 12 项测试通过，V4 测试也全部通过。")
