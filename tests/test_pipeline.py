import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rulehub import task  # noqa: E402
from test_rulehub import HookRunner, run, write  # noqa: E402

PASS = '{"verdict":"pass","findings":[]}'
FAIL = '{"verdict":"fail","findings":[{"rule":"1","evidence":"需求里有一条无法验收"}]}'


def prd(level):
    return "# 需求文档\n\n" + "".join(f"## {h}\n有实质内容\n\n" for h in task.PRD_SECTIONS[level])


def api(manifest="- src/main/java/com/shop/OrderController.java"):
    return ("# 接口文档\n\n## 接口清单\n路径 /orders 方法 POST 参数 userId 校验 非空 响应 订单号 状态码 200 鉴权 登录 幂等 订单号唯一\n\n"
            f"## 新增与修改文件清单\n{manifest}\n\n## 事务与并发\n下单加事务\n\n## 错误码与异常\n库存不足抛业务异常\n")


def plan(level, skip=()):
    return "# 测试计划\n\n" + "".join(
        f"## {d}\n" + ("不适用：这个接口没有该维度" if d in skip else "- 一条具体用例") + "\n\n" for d in task.REQUIRED_DIMS[level])


class PipelineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proj = os.path.join(self.tmp.name, "shop")
        write(os.path.join(self.proj, "pom.xml"), "<project/>")
        wrapper = os.path.join(self.proj, "mvnw")
        write(wrapper, "#!/bin/sh\nif [ \"$2\" = '-Dfixture=fail' ]; then echo 'Tests run: 1, Failures: 1, Errors: 0, Skipped: 0'; exit 1; fi\necho 'Tests run: 1, Failures: 0, Errors: 0, Skipped: 0'\n")
        os.chmod(wrapper, 0o755)
        self.docs = os.path.join(self.tmp.name, "devdocs")
        os.makedirs(self.docs)
        self.verdict_file = os.path.join(self.tmp.name, "verdict.txt")
        stub = os.path.join(self.tmp.name, "stub.sh")
        write(stub, '#!/bin/sh\ncat > /dev/null\ncat "$VERDICT_FILE"\n')
        os.chmod(stub, 0o755)
        patcher = mock.patch.dict(os.environ, {
            "RULEHUB_DEVDOCS": self.docs, "RULEHUB_CACHE": os.path.join(self.tmp.name, "cache"), "RULEHUB_REVIEWER_CMD": stub,
            "VERDICT_FILE": self.verdict_file, "RULEHUB_VIOLATIONS": os.devnull, "RULEHUB_CONFIG": "/nonexistent"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.verdict(PASS)

    def perform_write(self, path, session="s"):
        payload = dict(session_id=session, tool_name="Write",
                       tool_input={"file_path": path, "content": "class A {}\n"})
        for event in ("PreToolUse", "PostToolUse"):
            if event == "PostToolUse":
                write(path, payload["tool_input"]["content"])
            command = [sys.executable, os.path.join(HookRunner.HOOKS, "stage_gate.py")]
            result = subprocess.run(command, input=json.dumps(dict(payload, hook_event_name=event)),
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, "", result.stderr)

    def verdict(self, text):
        write(self.verdict_file, text)

    def t(self, *args):
        if args[0] == "review":
            args = (*args, "--allow-external")  # 隔离的本地桩，显式走外部评审分支
        return run("task", *args, "--project", self.proj)

    def new(self, level="标准"):
        code, out, err = self.t("new", "--name", "下单", "--level", level, "--reason", "新增接口")
        self.assertEqual(code, 0, err)
        return task.active_task(self.proj)

    def src(self, name="OrderController.java", test=False):
        sub = "src/test/java/com/shop" if test else "src/main/java/com/shop"
        return os.path.join(self.proj, sub, name)

    def advance_ok(self, tpath, stage):
        self.assertEqual(self.t("review", stage)[0], 0, stage)
        self.assertEqual(self.t("advance", stage)[0], 0, stage)

    def fill(self, tpath, level):
        write(os.path.join(tpath, "prd.md"), prd(level))
        if level == "标准":
            write(os.path.join(tpath, "api.md"), api())
        write(os.path.join(tpath, "test-plan.md"), plan(level))

    def to_stage(self, tpath, level, last):
        """推进到 last 之后"""
        self.fill(tpath, level)
        for stage in task.STAGES[level]:
            if stage == "tests":
                self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
            if stage == "impl":
                self.perform_write(self.src())
                self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
            self.advance_ok(tpath, stage)
            if stage == last:
                return


class TaskCommandTests(PipelineBase):
    def test_new_task_validations_and_templates(self):
        for args, expect in ((("--name", "x", "--level", "极简", "--reason", "r"), "极简"), (("--name", "x", "--level", "小", "--reason", " "), "理由")):
            code, _, err = self.t("new", *args)
            self.assertEqual(code, 2)
            self.assertIn(expect, err)
        code, _, err = run("task", "new", "--name", "x", "--level", "小", "--reason", "r", "--project", self.tmp.name)
        self.assertEqual(code, 2)
        self.assertIn("不在 Maven", err)
        big = self.new("标准")
        self.assertEqual(sorted(os.listdir(big)), ["api.md", "prd.md", "state.json", "test-plan.md"])
        self.assertIn(task.PLACEHOLDER, task.read(os.path.join(big, "prd.md")))
        self.assertEqual(self.t("new", "--name", "y", "--level", "小", "--reason", "r")[0], 2)
        self.assertIn(self.docs, big)

    def test_small_task_has_no_api_stage(self):
        small = self.new("小")
        self.assertFalse(os.path.exists(os.path.join(small, "api.md")))
        self.assertEqual(task.STAGES["小"], ["prd", "tests", "impl", "final"])

    def test_review_needs_complete_artifact_and_failing_review_blocks(self):
        tpath = self.new("小")
        code, _, err = self.t("review", "prd")
        self.assertEqual(code, 2)
        self.assertIn("还不完整", err)
        write(os.path.join(tpath, "prd.md"), prd("小"))
        self.verdict(FAIL)
        code, out, _ = self.t("review", "prd")
        self.assertEqual(code, 1)
        self.assertIn("无法验收", out)
        code, _, err = self.t("advance", "prd")
        self.assertEqual(code, 2)
        self.assertIn("评审没有通过", err)
        self.verdict("胡言乱语")
        self.assertIn("unavailable", self.t("review", "prd")[1])
        self.verdict(PASS)
        self.advance_ok(tpath, "prd")

    def test_unavailable_reviewer_reports_the_real_error(self):
        broken = os.path.join(self.tmp.name, "broken.sh")
        write(broken, "#!/bin/sh\ncat > /dev/null\necho 'network-outbound denied' >&2\nexit 1\n")
        os.chmod(broken, 0o755)
        tpath = self.new("小")
        write(os.path.join(tpath, "prd.md"), prd("小"))
        with mock.patch.dict(os.environ, {"RULEHUB_REVIEWER_CMD": broken}):
            code, out, _ = self.t("review", "prd")
        self.assertEqual(code, 1)
        self.assertNotIn("network-outbound denied", out)
        self.assertIn("退出码 1", out)
        self.assertEqual(task.load_state(tpath)["reviews"]["prd"]["verdict"], "unavailable")

    def test_artifact_changed_after_review_needs_new_review(self):
        tpath = self.new("小")
        write(os.path.join(tpath, "prd.md"), prd("小"))
        self.assertEqual(self.t("review", "prd")[0], 0)
        write(os.path.join(tpath, "prd.md"), prd("小") + "\n多加一条\n")
        code, _, err = self.t("advance", "prd")
        self.assertEqual(code, 2)
        self.assertIn("重新评审", err)

    def test_stages_cannot_be_skipped(self):
        tpath = self.new("标准")
        write(os.path.join(tpath, "api.md"), api())
        code, _, err = self.t("review", "api")
        self.assertEqual(code, 2)
        self.assertIn("该评审的阶段是 prd", err)
        self.assertIn("下一阶段是 prd", self.t("advance", "api")[2])

    def test_relative_files_and_empty_cases(self):
        self.assertEqual(task.manifest(api("- src\\order module\\Order.java")), ["src/order module/Order.java"])
        for path in ("C:\\Order.java", "../Order.java", "/tmp/Order.java"):
            self.assertTrue(task.validate_api(api("- " + path)))
        for empty in ("-", "- 待定", "写法：- 一条用例", "不适用：理由"):
            self.assertTrue(task.validate_tests("标准", plan("标准").replace("- 一条具体用例", empty)))

    def test_combined_review_commits_once_and_checks_source_before_and_after(self):
        tpath = self.new("标准")
        self.to_stage(tpath, "标准", "api")
        write(self.src("OrderTest.java", test=True), "class OrderTest {}")
        self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
        with mock.patch.object(task.files, "commit", wraps=task.files.commit) as save, \
                mock.patch.object(task, "source_digest", wraps=task.source_digest) as digest:
            task.review(tpath, "tests", local="pass", note="核对失败记录", advance_now=True)
        self.assertEqual(save.call_count, 1)
        self.assertEqual(digest.call_count, 2)
        self.assertEqual(task.next_stage(task.load_state(tpath)), "impl")

    def test_api_validation(self):
        tpath = self.new("标准")
        write(os.path.join(tpath, "prd.md"), prd("标准"))
        self.advance_ok(tpath, "prd")
        write(os.path.join(tpath, "api.md"), api().replace("幂等", "").replace("- src/main/java/com/shop/OrderController.java", ""))
        code, _, err = self.t("review", "api")
        self.assertEqual(code, 2)
        self.assertIn("「幂等」", err)
        self.assertIn("至少要有一个文件", err)
        write(os.path.join(tpath, "api.md"), api())
        self.advance_ok(tpath, "api")

    def test_tests_need_all_dimensions_and_a_real_red(self):
        tpath = self.new("标准")
        self.to_stage(tpath, "标准", "api")
        write(os.path.join(tpath, "test-plan.md"), plan("标准").replace("## 性能\n- 一条具体用例", "## 性能\n待定"))
        code, _, err = self.t("review", "tests")
        self.assertEqual(code, 2)
        self.assertIn("「性能」维度", err)
        write(os.path.join(tpath, "test-plan.md"), plan("标准", skip=("性能", "并发")))
        self.assertIn("红的记录", self.t("review", "tests")[2])
        code, _, err = self.t("red", "--cmd", "./mvnw test")
        self.assertEqual(code, 2)
        self.assertIn("先失败", err)
        self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
        self.advance_ok(tpath, "tests")

    def test_green_must_be_after_last_source_write_and_must_pass(self):
        tpath = self.new("小")
        self.to_stage(tpath, "小", "tests")
        self.assertIsNone(task.gate_decision(self.src(), "s"))
        code, _, err = self.t("review", "impl")
        self.assertEqual(code, 2)
        self.assertIn("绿的全套测试", err)
        self.assertEqual(self.t("green", "--cmd", "./mvnw test -Dfixture=fail")[0], 2)
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.assertEqual(self.t("review", "impl")[0], 0)
        self.assertIsNone(task.gate_decision(self.src("Other.java"), "s"))
        self.assertEqual(self.t("review", "impl")[0], 0)
        self.perform_write(self.src("Other.java"))
        code, _, err = self.t("advance", "impl")
        self.assertEqual(code, 2)
        self.assertIn("绿的全套测试", err)

    def test_full_standard_flow_reaches_done_and_next_task_is_allowed(self):
        tpath = self.new("标准")
        self.to_stage(tpath, "标准", "final")
        self.assertTrue(task.load_state(tpath)["done"])
        self.assertIn("没有进行中的任务", self.t("status")[1])
        self.assertIsNone(task.active_task(self.proj))
        self.new("小")

    def test_full_small_flow(self):
        tpath = self.new("小")
        self.to_stage(tpath, "小", "final")
        self.assertEqual(task.load_state(tpath)["stages"], ["prd", "tests", "impl", "final"])

    def test_final_prompt_lists_earlier_stage_verdicts_only_at_final(self):
        tpath = self.new("小")
        self.to_stage(tpath, "小", "impl")
        state = task.load_state(tpath)
        final = task.stage_prompt(tpath, state, "final")
        self.assertIn("=== 各阶段评审结论 ===", final)
        for stage in ("prd", "tests", "impl"):
            self.assertIn(f"{stage}: pass", final)
        self.assertNotIn("final: ", final.split("=== 各阶段评审结论 ===")[1].split("===")[0])
        self.assertNotIn("各阶段评审结论", task.stage_prompt(tpath, state, "impl"))

    def test_status_reports_next_step(self):
        self.new("小")
        out = self.t("status")[1]
        self.assertIn("下一阶段 prd", out)
        self.assertIn("需求文档缺少或未填写", out)

    def test_default_requires_local_review_without_invoking_a_command(self):
        path = self.new("小")
        write(os.path.join(path, "prd.md"), prd("小"))
        args = ["task", "review", "prd", "--project", self.proj]
        with mock.patch.object(task, "ask_reviewer", side_effect=AssertionError("unauthorized")):
            self.assertEqual(run(*args)[0], 2)
            self.assertEqual(run(*args, "--local-verdict", "pass")[0], 2)
            self.assertEqual(run(*args, "--local-verdict", "fail", "--note", "缺少边界")[0], 1)
            self.assertEqual(self.t("advance", "prd")[0], 2)
            self.assertEqual(run(*args, "--local-verdict", "pass", "--note", "已核对验收边界")[0], 0)
            self.assertEqual(task.load_state(path)["reviews"]["prd"]["model"], "local")
            self.assertEqual(self.t("advance", "prd")[0], 0)

    def test_external_prompt_omits_project_diff_raw_logs_and_credentials(self):
        path = self.new("小")
        state = task.load_state(path)
        marker = "synthetic" + "Marker"
        write(os.path.join(path, "prd.md"), prd("小") + "password=" + marker)
        state["files_written"] = [self.src(), os.path.join(self.tmp.name, "foreign.java")]
        state["reason"] = "sensitive-reason"
        with mock.patch.object(task, "run_record", return_value={"cmd":"raw-shell", "exit":0, "tail":"private-output"}), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("no global diff")):
            packet = task.stage_prompt(path, state, "impl")
        self.assertIn("OrderController.java", packet)
        self.assertIn("[已脱敏]", packet)
        for value in [marker, "private-output", "raw-shell", "foreign.java", "sensitive-reason", self.proj]:
            self.assertNotIn(value, packet)

    def test_skipped_review_never_advances_and_local_review_still_works(self):
        cfg = os.path.join(self.tmp.name, "c.json")
        write(cfg, json.dumps({"hooks":{"stage_review":False}}))
        with mock.patch.dict(os.environ, RULEHUB_CONFIG=cfg, RULEHUB_REVIEWER_CMD="/usr/bin/false"):
            tpath = self.new("标准")
            self.fill(tpath, "标准")
            for args in ((), ("--advance",)):
                code, out, _ = self.t("review", "prd", *args)
                self.assertIn("skipped", out)
                self.assertNotEqual(code, 0)
                self.assertNotEqual(self.t("advance", "prd")[0], 0)
                self.assertEqual(task.load_state(tpath)["stages"], [])
            args = ("task", "review", "prd", "--project", self.proj, "--local-verdict", "pass",
                    "--note", "独立核对需求与验收条件")
            self.assertEqual(run(*args, "--advance")[0], 0)
            self.assertEqual(task.load_state(tpath)["stages"], ["prd"])

    def test_old_skipped_stage_must_be_reviewed_before_continuing(self):
        tpath = self.new("标准")
        self.fill(tpath, "标准")
        self.advance_ok(tpath, "prd")
        state = task.load_state(tpath)
        state["reviews"]["prd"]["verdict"] = "skipped"
        task.save_state(tpath, state)
        code, _, err = self.t("review", "api")
        self.assertNotEqual(code, 0)
        self.assertIn("reopen prd", err)
        self.assertEqual(self.t("reopen", "prd")[0], 0)
        self.advance_ok(tpath, "prd")

    def test_ambiguous_stage_result_is_not_approval(self):
        tpath = self.new("标准")
        self.fill(tpath, "标准")
        for raw in ('{"verdict":"fail","verdict":"pass","findings":[]}',
                    '{"verdict":"pass","findings":[1],"findings":[]}',
                    '{"verdict":"pass","findings":[],"status":"fail"}',
                    '{"verdict":"pass","findings":[{"rule":"x","evidence":"y"}]}'):
            self.verdict(raw)
            code, out, _ = self.t("review", "prd", "--advance")
            self.assertNotEqual(code, 0)
            self.assertIn("unavailable", out)
            self.assertEqual(task.load_state(tpath)["stages"], [])


class StageGateTests(PipelineBase):
    def test_scope_is_based_on_risk_not_previous_edits(self):
        self.assertIsNone(task.gate_decision(self.src(), "s1"))
        self.assertIsNone(task.gate_decision(self.src("Another.java"), "s1"))
        self.perform_write(self.src(), "s1")
        self.assertIsNone(task.gate_decision(self.src(), "s1"))
        self.assertIsNone(task.gate_decision(self.src("Another.java"), "s1"))
        self.assertEqual(task.gate_decision(self.src("Another.java"), "s1", standard=True)[0], "deny")
        self.assertIsNone(task.gate_decision(self.src("Another.java"), "other-session"))

    def test_non_java_and_non_project_files_are_ignored(self):
        for p in (os.path.join(self.proj, "README.md"), os.path.join(self.tmp.name, "loose", "A.java")):
            for i in range(3):
                self.assertIsNone(task.gate_decision(p + str(i if p.endswith(".java") else ""), "s"))

    def test_small_task_gate_follows_stages(self):
        tpath = self.new("小")
        self.assertEqual(task.gate_decision(self.src(test=True, name="OrderTest.java"), "s")[0], "deny")
        self.assertEqual(task.gate_decision(self.src(), "s")[0], "deny")
        write(os.path.join(tpath, "prd.md"), prd("小"))
        self.advance_ok(tpath, "prd")
        self.assertIsNone(task.gate_decision(self.src(test=True, name="OrderTest.java"), "s"))
        self.assertIn("先写测试", task.gate_decision(self.src(), "s")[1])
        write(os.path.join(tpath, "test-plan.md"), plan("小"))
        self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
        self.advance_ok(tpath, "tests")
        self.assertIsNone(task.gate_decision(self.src(), "s"))
        self.assertEqual(task.load_state(tpath)["last_source_write"], 0)
        self.perform_write(self.src())
        state = task.load_state(tpath)
        self.assertEqual(len(state["files_written"]), 1)
        self.assertGreater(state["last_source_write"], 0)

    def test_standard_task_needs_api_before_tests_and_enforces_manifest(self):
        tpath = self.new("标准")
        write(os.path.join(tpath, "prd.md"), prd("标准"))
        self.advance_ok(tpath, "prd")
        self.assertEqual(task.gate_decision(self.src(test=True, name="OrderTest.java"), "s")[0], "deny")
        write(os.path.join(tpath, "api.md"), api())
        self.advance_ok(tpath, "api")
        self.assertIsNone(task.gate_decision(self.src(test=True, name="OrderTest.java"), "s"))
        write(os.path.join(tpath, "test-plan.md"), plan("标准"))
        self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
        self.advance_ok(tpath, "tests")
        self.assertIsNone(task.gate_decision(self.src(), "s"))
        decision, reason = task.gate_decision(self.src("Surprise.java"), "s")
        self.assertEqual(decision, "deny")
        self.assertIn("不在接口文档", reason)

    def test_skip_is_session_scoped_and_can_be_closed(self):
        code, out, _ = self.t("skip", "--reason", "用户说直接做", "--session-id", "s")
        self.assertEqual(code, 0)
        for name in ("A.java", "B.java", "C.java"):
            self.assertIsNone(task.gate_decision(self.src(name), "s"))
        self.assertIn("跳过", self.t("status", "--session-id", "s")[1])
        self.assertTrue(task.tests_allowed(self.src(test=True), "s"))
        for other in ("", "other"):
            self.assertIsNone(task.active_task(self.proj, other))
            self.assertTrue(task.tests_allowed(self.src(test=True), other))
            self.perform_write(self.src("A.java"), other)
            os.remove(self.src("A.java"))
            self.assertEqual(task.gate_decision(self.src("B.java"), other, standard=True)[0], "deny")
        self.assertEqual(self.t("end-skip", "--session-id", "other")[0], 2)
        self.assertEqual(self.t("skip", "--reason", "重复跳过", "--session-id", "s")[0], 2)
        self.assertEqual(self.t("end-skip", "--session-id", "s")[0], 0)
        self.assertIsNone(task.active_task(self.proj, "s"))
        self.assertEqual(task.gate_decision(self.src(), "s", standard=True)[0], "deny")
        self.assertEqual(self.t("end-skip", "--session-id", "s")[0], 2)
        self.assertEqual(self.t("skip", "--reason", " ")[0], 2)

    def test_skip_requires_a_session_and_expires_even_without_explicit_close(self):
        with mock.patch.dict(os.environ, {"RULEHUB_SESSION_ID": "", "CODEX_THREAD_ID": "", "CLAUDE_CODE_SESSION_ID": ""}):
            self.assertEqual(self.t("skip", "--reason", "直接做")[0], 2)
            self.assertEqual(task.tasks_of(self.proj), [])
        with mock.patch.dict(os.environ, {"RULEHUB_SESSION_ID": "local-session"}):
            self.assertEqual(self.t("skip", "--reason", "直接做，token=demo-placeholder")[0], 0)
            self.assertIsNone(task.active_task(self.proj))
            self.assertIn("跳过", self.t("status")[1])
            path = task.active_task(self.proj, "local-session")
            record = task.load_state(path)
            self.assertNotIn("local-session", json.dumps(record))
            self.assertNotIn("demo-placeholder", record["reason"])
            for delta in (-1, 3600, 7200):
                with mock.patch.object(task.time, "time", return_value=record["created"] + delta):
                    self.assertIsNone(task.active_task(self.proj, "local-session"))

    def test_old_unscoped_skip_is_inert_without_rewriting_it(self):
        old = task.make_task_dir(self.proj, "skip")
        state = {"project": self.proj, "name": "skip", "level": "跳过", "created": task.time.time(), "done": False}
        task.save_state(old, state)
        self.assertIsNone(task.active_task(self.proj, "s"))
        self.assertEqual(task.gate_decision(self.src(), "s", standard=True)[0], "deny")
        self.assertEqual(self.t("end-skip", "--session-id", "s")[0], 2)
        self.new("小")
        self.assertEqual(state, task.load_state(old))

    def test_new_task_supersedes_skip_and_skip_cannot_bypass_a_pending_task(self):
        self.assertEqual(self.t("skip", "--reason", "直接做", "--session-id", "s")[0], 0)
        normal = self.new("小")
        self.assertEqual(task.active_task(self.proj, "s"), normal)
        self.assertEqual(self.t("skip", "--reason", "直接做", "--session-id", "other")[0], 2)
        self.assertEqual(self.t("end-skip", "--session-id", "s")[0], 2)
        self.assertEqual(task.gate_decision(self.src(), "s")[0], "deny")
        self.assertFalse(task.tests_allowed(self.src(test=True), "s"))
        self.to_stage(normal, "小", "final")
        self.assertIsNone(task.active_task(self.proj, "s"))

    def test_same_named_projects_are_isolated_and_aliases_match(self):
        other = os.path.join(self.tmp.name, "other", "shop")
        write(os.path.join(other, "pom.xml"), "<project/>")
        alias = os.path.join(self.tmp.name, "alias")
        os.symlink(self.proj, alias)
        skip = task.skip_task(alias, "直接做", "s")
        self.assertEqual(task.active_task(self.proj, "s"), skip)
        self.assertIsNone(task.active_task(other, "s"))
        ordinary = task.new_task(other, "other", "小", "普通变更")
        self.assertEqual(task.active_task(other, "s"), ordinary)
        self.assertEqual(task.active_task(alias, "s"), skip)
        self.assertIsNone(task.active_task(self.proj))
        replacement = os.path.join(self.tmp.name, "replacement")
        os.symlink(other, replacement)
        os.replace(replacement, alias)
        self.assertEqual(task.active_task(self.proj, "s"), skip)
        self.assertEqual(task.active_task(alias, "s"), ordinary)
        self.assertNotEqual(self.new("小"), ordinary)

    def test_ordinary_edits_do_not_persist_a_session_inventory(self):
        self.perform_write(self.src(), "../session/example")
        self.assertFalse(os.path.exists(os.path.join(task.cache_dir(), "sessions")))
        self.assertIsNone(task.write_context(self.src(), "../session/example"))

    def test_task_state_files_are_protected_but_documents_are_not(self):
        tpath = self.new("小")
        for name in ("state.json", "red.json", "green.json", "reviews/prd.md"):
            self.assertEqual(task.gate_decision(os.path.join(tpath, name), "s")[0], "deny", name)
        self.assertIsNone(task.gate_decision(os.path.join(tpath, "prd.md"), "s"))

    def test_gate_fails_open_when_devdocs_is_unavailable(self):
        with mock.patch.dict(os.environ, {"RULEHUB_DEVDOCS": "/nonexistent/volume/DevDocs"}):
            for name in ("A.java", "B.java", "C.java"):
                self.assertIsNone(task.gate_decision(self.src(name), "s"))
            code, _, err = self.t("new", "--name", "x", "--level", "小", "--reason", "r")
            self.assertEqual(code, 2)
            self.assertIn("固态文档目录不可用", err)

    def test_gate_can_be_switched_off(self):
        cfg = os.path.join(self.tmp.name, "c.json")
        write(cfg, json.dumps({"hooks": {"stage_gate": False}}))
        with mock.patch.dict(os.environ, {"RULEHUB_CONFIG": cfg}):
            for name in ("A.java", "B.java", "C.java"):
                self.assertIsNone(task.gate_decision(self.src(name), "s"))


class HookIntegrationTests(PipelineBase, HookRunner):
    def hook(self, script, path, **extra):
        payload = {"hook_event_name": "PreToolUse", "session_id": "hs", "tool_input": dict({"file_path": path, "content": "class A {}\n"}, **extra)}
        env = {k: os.environ[k] for k in ("RULEHUB_DEVDOCS", "RULEHUB_CACHE")}
        out = self.call(script, payload, extra_env=env)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def patch(self, script, text):
        data = {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "session_id": "hs",
                "cwd": self.proj, "tool_input": {"command": "*** Begin Patch\n" + text + "\n*** End Patch"}}
        out = self.call(script, data)
        return json.loads(out)["hookSpecificOutput"] if out else None

    def test_codex_actual_patch_shape_reaches_all_three_guards(self):
        sql = "*** Update File: src/main/resources/mapper/UserMapper.xml\n@@\n-select id from app\n+SELECT * FROM app"
        self.assertEqual(self.patch("java_guard.py", sql)["permissionDecision"], "deny")
        self.assertIn("标准", self.patch("stage_gate.py", sql)["permissionDecisionReason"])
        self.assertIsNone(self.patch("java_guard.py", sql.replace("SELECT *", "SELECT id")))
        self.assertEqual(self.patch("stage_gate.py", "*** Add File: A.java\n+@Transactional")["permissionDecision"], "deny")
        multi = "*** Add File: README.md\n+ok\n*** Add File: src/main/java/A.java\n+throw new RuntimeException();"
        self.assertEqual(self.patch("java_guard.py", multi)["permissionDecision"], "deny")
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        self.assertEqual(self.patch("secret_guard.py", multi + "\n+" + key)["permissionDecision"], "deny")
        self.assertIsNone(self.patch("secret_guard.py", "*** Update File: a.txt\n@@\n-" + key + "\n+removed"))

    def test_multi_file_edits_still_check_every_target_and_protected_renames(self):
        target = os.path.join(self.docs, "some", "state.json")
        move = "*** Update File: a.txt\n*** Move to: " + target + "\n@@\n-a\n+b"
        self.assertEqual(self.patch("stage_gate.py", move)["permissionDecision"], "deny")
        multi = "*** Add File: A.java\n+class A {}\n*** Add File: B.java\n+class B {}"
        self.assertIsNone(self.patch("stage_gate.py", multi))
        risky = multi.replace("class B", "@Transactional class B")
        self.assertEqual(self.patch("stage_gate.py", risky)["permissionDecision"], "deny")
        self.assertIsNone(self.patch("stage_gate.py", "*** Add File: C.java\n+class C {}"))

    def test_direct_high_risk_edit_cannot_be_classified_as_simple(self):
        self.assertIn("标准", self.hook("stage_gate.py", self.src(), content="@PostMapping")["permissionDecisionReason"])
        self.assertIsNone(self.hook("stage_gate.py", self.src(), content="// @PostMapping"))
        self.assertEqual(self.t("skip", "--session-id", "hs", "--reason", "直接做")[0], 0)
        self.assertIsNone(self.hook("stage_gate.py", self.src(), content="@Transactional"))

    def test_transaction_annotation_and_literals_are_distinct(self):
        risk = "@org.springframework.transaction.annotation.Transactional"
        for sample in ('String s = "' + risk + '";', 'String s = """\n' + risk + '\n""";', '/* ' + risk + ' */'):
            self.assertIsNone(self.hook("stage_gate.py", self.src(), content=sample))
        self.assertIn("标准", self.hook("stage_gate.py", self.src(), content=risk)["permissionDecisionReason"])

    def test_non_api_change_can_document_reason_without_forged_endpoints(self):
        text = api().replace(api().splitlines()[3], "不适用，纯 SQL 优化")
        self.assertEqual(task.validate_api(text), [])
        self.assertTrue(task.validate_api(text.replace("不适用，纯 SQL 优化", "不适用")))
        self.assertTrue(task.validate_api(text.replace("- src/main/java/com/shop/OrderController.java", "")))

    def test_stage_gate_checks_risk_even_after_an_ordinary_write(self):
        self.perform_write(self.src(), "hs")
        self.assertIsNone(self.hook("stage_gate.py", self.src("Two.java")))
        got = self.hook("stage_gate.py", self.src("Two.java"), content="@PostMapping")
        self.assertEqual(got["permissionDecision"], "deny")

    def test_both_hooks_limit_skip_to_matching_session(self):
        test_file = os.path.join(self.proj, "src/test/resources/data.xml")
        self.assertEqual(self.t("skip", "--reason", "直接做", "--session-id", "other")[0], 0)
        self.assertEqual(self.hook("java_guard.py", test_file)["permissionDecision"], "ask")
        self.perform_write(self.src("One.java"), "hs")
        self.assertEqual(self.hook("stage_gate.py", self.src("Two.java"), content="@Transactional")["permissionDecision"], "deny")
        self.assertEqual(self.t("skip", "--reason", "直接做", "--session-id", "hs")[0], 0)
        self.assertIsNone(self.hook("java_guard.py", test_file))
        self.assertIsNone(self.hook("stage_gate.py", self.src("Two.java"), content="@Transactional"))
        self.assertEqual(self.t("end-skip", "--session-id", "hs")[0], 0)
        self.assertEqual(self.hook("java_guard.py", test_file)["permissionDecision"], "ask")
        self.assertEqual(self.hook("stage_gate.py", self.src("Two.java"), content="@Transactional")["permissionDecision"], "deny")

    def test_java_guard_stops_asking_about_tests_once_the_task_allows_them(self):
        test_file = self.src(test=True, name="OrderTest.java")
        self.assertIsNone(self.hook("java_guard.py", test_file))
        tpath = self.new("小")
        self.assertEqual(self.hook("java_guard.py", test_file)["permissionDecision"], "ask")
        write(os.path.join(tpath, "prd.md"), prd("小"))
        self.advance_ok(tpath, "prd")
        self.assertIsNone(self.hook("java_guard.py", test_file))


class DoctorTests(PipelineBase):
    def test_doctor_reports_devdocs(self):
        src = os.path.join(self.tmp.name, "rules")
        write(os.path.join(src, "a.mdc"), "---\ndescription: d\nalwaysApply: true\n---\n正文\n")
        out = run("--source", src, "--home", os.path.join(self.tmp.name, "home"), "doctor")[1]
        self.assertIn("[ok] 固态文档目录可用", out)
        with mock.patch.dict(os.environ, {"RULEHUB_DEVDOCS": "/nonexistent/volume/DevDocs"}):
            self.assertIn("[warn] 固态文档目录不可用", run("--source", src, "--home", os.path.join(self.tmp.name, "home"), "doctor")[1])


if __name__ == "__main__":
    unittest.main()
