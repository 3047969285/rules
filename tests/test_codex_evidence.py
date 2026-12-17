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


class CodexEvidence(unittest.TestCase):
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

    def test_report_conditional_negative_and_positive_scope(self):
        failed = [shell("a"), result("a", dict(exit_code=1, output="FAILED"))]
        for msg in ("我无法确认测试通过。", "没有跑测试，不能说测试通过。", "如果测试通过，再发版。",
                    "验收条件是“测试通过”", "接口评审已全部通过，尚未运行测试。", "2 项审批全部通过。"):
            self.check(failed, claim=msg)
        for msg in ("测试全绿", "全部用例通过", "测试 12/12 全部成功", "用例全过", "主仓测试均已通过"):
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
