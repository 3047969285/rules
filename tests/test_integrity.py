"""交付结论必须与本轮真实结果一致。复用命令夹具和实际 Hook 进程。"""
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_rulehub as cli
from test_pipeline import PipelineBase
from test_rulehub import U, USE, RES, SAY
from rulehub import task, verification


class EvidenceCases(cli.HookRunner, unittest.TestCase):
    setUp = cli.EvidenceGateTests.setUp
    gate = cli.EvidenceGateTests.gate

    def replay(self, claim, output, code=0, *, edit=True, cmd="pytest"):
        entries = [U("核对测试")]
        if edit:
            entries.extend((USE("edit", "Edit", file_path=self.code), RES("edit")))
        result = RES("check", output)
        result["message"]["content"][0]["exit_code"] = code
        return self.gate(entries + [USE("check", "Bash", command=cmd, workdir=self.proj), result, SAY(claim)])

    def test_failed_test_with_and_without_changes(self):
        for edit in (True, False):
            for claim in ("测试全部通过", "| 全套测试 | ✅ 272 项通过 |", "测试通过了 272 项",
                          "已通过 272 项测试", "272 tests passed", "测试 272/272 通过"):
                with self.subTest(edit=edit, claim=claim):
                    self.assertIsNotNone(self.replay(claim, "1 failed", 1, edit=edit))
        for text in ("未全部通过", "测试未通过", "没有测试全部通过", "未执行测试", "计划运行 12 项测试"):
            self.assertIsNone(self.replay(text, "1 failed", 1, edit=False), text)

    def test_counts_require_exact_proof(self):
        for claim in ("272 项测试全部通过", "| 全套测试 | ✅ 272 项通过 |", "测试 272/272 通过",
                      "通过 272 个用例", "272 tests passed"):
            with self.subTest(claim=claim):
                self.assertIsNotNone(self.replay(claim, "1 passed"))
                self.assertIsNone(self.replay(claim, "272 passed in 1s"))
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed, 3 xfailed"))
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed, 1 xpassed"))
        self.assertIsNone(self.replay("测试全部通过", "1 passed", edit=False))

    def test_runner_and_suite_are_bound(self):
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed", cmd="pytest -k one", edit=False))
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed", cmd="echo pytest"))
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed", cmd="PYTEST_ADDOPTS=-kone pytest"))
        self.assertIsNotNone(self.replay("测试全部通过", "1 passed", cmd="pytest", code=1))
        cli.write(str(Path(self.proj)/"pyproject.toml"), "[tool.pytest.ini_options]")
        self.assertIsNotNone(self.replay("测试全部通过", "4 tests completed", cmd="gradle test"))

    def test_repeat_runs_do_not_add_counts(self):
        calls = [U("测试"), USE("a", "Bash", command="pytest", workdir=self.proj), RES("a", "3 passed"),
                 USE("b", "Bash", command="pytest", workdir=self.proj), RES("b", "3 passed")]
        self.assertIsNone(self.gate(calls + [SAY("3 项测试全部通过")]))
        self.assertIsNotNone(self.gate(calls + [SAY("6 项测试全部通过")]))

    def test_successful_supplement_preserves_full_but_does_not_add_counts(self):
        calls = [U("测试"), USE("a", "Bash", command="pytest", workdir=self.proj), RES("a", "3 passed")]
        for cmd in ("PYTEST_ADDOPTS=-kone pytest", "pytest -k one"):
            bad = USE("b", "Bash", command=cmd, workdir=self.proj)
            self.assertIsNone(self.gate(calls+[bad, RES("b", "1 passed"), SAY("全部通过")]))
            self.assertIsNotNone(self.gate(calls+[bad, RES("b", "1 passed"), SAY("4 项测试通过")]))
            self.assertIsNotNone(self.gate(calls+[bad, RES("b", "1 failed"), SAY("全部通过")]))

    def test_mixed_suites_same_project(self):
        calls = [U("测试"), USE("a", "Bash", command="pytest", workdir=self.proj), RES("a", "3 passed"),
                 USE("b", "Bash", command="npm test", workdir=self.proj), RES("b", "Tests: 2 passed, 2 total")]
        self.assertIsNone(self.gate(calls + [SAY("5 项测试全部通过")]))
        self.assertIsNone(self.gate(calls + [SAY("后端测试 3 项通过，前端测试 2 项通过")]))
        self.assertIsNotNone(self.gate(calls + [SAY("后端测试 2 项通过，前端测试 1 项通过")]))

    def test_setup_and_build_are_not_test_reruns(self):
        calls = [U("测试"), USE("a", "Bash", command="npm test", workdir=self.proj),
                 RES("a", "Tests: 2 passed, 2 total"), USE("b", "Bash", command="npm run build", workdir=self.proj),
                 RES("b", "build completed")]
        self.assertIsNone(self.gate(calls+[SAY("2 项测试全部通过")]))

    def test_listing_or_skipping_cannot_prove_a_run(self):
        swift = "Executed 2 tests, with 0 failures"
        for cmd, result in (("swift test --list", swift), ("swift test list", swift),
                            ("xcodebuild test -enumerate-tests", swift),
                            ("./gradlew check -xtest", "2 tests completed"),
                            ("./gradlew test -m", "2 tests completed"),
                            ("go test -list=. ./...", "ok  example 0.12s"),
                            ("go test -c ./...", "ok  example 0.12s"),
                            ("python3 -m npm test", "Tests: 2 passed, 2 total"),
                            ("python3 script.py -m pytest", "2 passed")):
            for claim in ("全套测试通过", "定向测试通过"):
                with self.subTest(cmd=cmd, claim=claim):
                    self.assertIsNotNone(self.replay(claim, result, cmd=cmd))

    def test_aliases_share_the_same_latest_result(self):
        for first, last, output in (
            ("pytest", "python3 -B -m py.test -q", "2 passed"),
            ("npm run test", "pnpm test", "Tests: 2 passed, 2 total"),
            ("swift test", "xcodebuild -scheme Demo test", "Executed 2 tests, with 0 failures"),
            ("mvn test", "./mvnw verify", "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0"),
        ):
            with self.subTest(last=last):
                calls = [U("测试"), USE("a", "Bash", command=first, workdir=self.proj), RES("a", output),
                         USE("b", "Bash", command=last, workdir=self.proj)]
                self.assertIsNone(self.gate(calls+[RES("b", output), SAY("2 项测试全部通过")]))
                self.assertIsNotNone(self.gate(calls+[RES("b", "FAILED"), SAY("2 项测试全部通过")]))

    def test_one_command_supplies_scope_and_count_without_reparsing(self):
        from rulehub.claims import TestReport, verify_suites
        call = dict(id="a", name="Bash", input=dict(command="python3 -B -m pytest -q", workdir=self.proj))
        with patch.object(verification, "parse_command", wraps=verification.parse_command) as parse:
            error = verify_suites([call], {"a"}, {"a": "2 passed"}, {}, TestReport([2], False))
            self.assertEqual(error, "")
            self.assertEqual(parse.call_count, 1)

    def test_task_wrapper_keeps_project_and_uses_its_own_output(self):
        cli.write(str(Path(self.proj)/"pom.xml"), "<project/>")
        green = 'rulehub task green --project . --cmd "./mvnw test"'
        summary = "已记录绿（退出码 0），通过 2 项"
        self.assertIsNone(self.replay("全套测试 2 项通过", summary, cmd=green))
        for cmd in (green.replace("green", "red"), green.replace("test", "test -Dtest=One"),
                    green.replace("project .", "project other"), green.replace("./mvnw test", "pytest"),
                    "rulehub task green --cmd", "rulehub task green --cmd 'mvn test' --project"):
            self.assertIsNotNone(self.replay("定向测试通过", summary, cmd=cmd), cmd)
        console = "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0"
        self.assertIsNotNone(self.replay("全套测试通过", console, cmd=green))
        calls = [U("测试"), USE("a", "Bash", command="mvn test", workdir=self.proj), RES("a", console),
                 USE("b", "Bash", command=green, workdir=self.proj), RES("b", summary)]
        self.assertIsNone(self.gate(calls + [SAY("2 项测试全部通过")]))
        self.assertIsNotNone(self.gate(calls + [SAY("4 项测试全部通过")]))

    def test_markdown_counts_and_partial_reports(self):
        for claim in ("| 测试 | **通过 27 项** |", "全套测试通过 27 项", "测试结果为 27 项全部通过",
                      "已通过 27 项测试", "测试共 27 项，全部通过", "27/27 tests passed"):
            with self.subTest(claim=claim):
                self.assertIsNotNone(self.replay(claim, "1 passed"))
                self.assertIsNone(self.replay(claim, "27 passed"))
        self.assertIsNone(self.replay("只有 1/2 通过，仍有失败。","1 passed, 1 failed",1,edit=False))

    def test_explicit_filters(self):
        for cmd in ("mvn -fother/pom.xml test", "gradle -pother test", "mvn test -pl:demo", "mvn -rf:demo verify", "gradle test --test-dry-run",
                    "gradle check --exclude-task test", "mvn test -Dtest=One", "mvn -DskipTests test"):
            self.assertFalse(verification.suite(cmd, self.proj)[0], cmd)

    def test_targeted_reports_accept_only_selected_results(self):
        for command, output in (
            ("pytest -q -k speed", "2 passed, 40 deselected in 0.05s"),
            ("python3 -m unittest tests.test_speed", "Ran 2 tests in 0.1s\nOK"),
            ("npm test -- speed.test.ts", "Tests: 2 passed, 2 total"),
            ("cargo test speed", "test result: ok. 2 passed; 0 failed; 0 ignored; 11 filtered out"),
        ):
            with self.subTest(command=command):
                claim = "仅调默认速度。定向测试 2 项通过，未跑全套测试。"
                self.assertIsNone(self.replay(claim, output, cmd=command))
                self.assertIsNotNone(self.replay("全套测试通过", output, cmd=command))

    def test_partial_report_never_proves_full_or_unscoped_results(self):
        cmd = "pytest tests/test_speed.py"
        for claim in ("定向测试通过。", "| 定向测试 | 2 项通过 |", "2 targeted tests passed",
                      "默认值和独立覆盖的局部测试通过，未做全量回归。",
                      "2 项定向测试通过，未进行全量测试。", "定向测试通过。全套测试未运行。"):
            self.assertIsNone(self.replay(claim, "2 passed", cmd=cmd), claim)
        for claim in ("定向测试 3 项通过", "测试通过", "全量测试通过", "定向测试通过。全部通过。",
                      "定向测试通过，全套回归通过。", "定向测试通过。\n| 全套测试 | 2 项通过 |",
                      "没有定向测试。测试全部通过。", "Targeted tests passed. All tests passed.",
                      "定向测试通过，测试全部通过", "3 项定向测试通过", "3 targeted tests passed"):
            self.assertIsNotNone(self.replay(claim, "2 passed", cmd=cmd), claim)

    def test_game_parameter_results_use_real_runner_scope(self):
        cli.write(str(Path(self.proj)/"pubspec.yaml"), "name: tuning\n")
        self.code = str(Path(self.proj)/"lib"/"jump.dart")
        for runner in ("dart", "flutter"):
            selected = runner + " test test/jump_test.dart -r expanded"
            report = "00:00 +0: loading test/jump_test.dart\n00:00 +3: All tests passed!"
            with self.subTest(runner=runner):
                self.assertIsNone(self.replay("定向测试 3 项通过", report, cmd=selected))
                self.assertIsNotNone(self.replay("全套测试通过", report, cmd=selected))
                self.assertIsNone(self.replay("全套测试 3 项通过", report, cmd=runner+" test"))
                for invalid in ("00:00 +0: All tests passed!", "00:00 +3 ~1: All tests passed!",
                                "00:01 +3 -1: Some tests failed.", "3 passed"):
                    self.assertIsNotNone(self.replay("定向测试通过", invalid, cmd=selected))

    def test_targeted_reports_still_require_current_success(self):
        claim = "定向测试通过，未跑全套"
        for output in ("", "no tests ran", "1 passed, 1 failed", "1 passed, 1 skipped",
                       "1 passed, 1 xfailed", "0 passed, 2 deselected"):
            self.assertIsNotNone(self.replay(claim, output, cmd="pytest -k speed"), output)
        for cmd in ("pytest --collect-only", "pytest --help", "cd /elsewhere && pytest -k speed",
                    "pytest --co tests/test_speed.py", "echo pytest"):
            self.assertIsNotNone(self.replay(claim, "2 passed", cmd=cmd), cmd)
        for code in (1, 124):
            self.assertIsNotNone(self.replay(claim, "2 passed", code, cmd="pytest -k speed"))
        self.assertIsNone(self.replay(claim, "2 passed", cmd="pytest -k speed"))

    def test_targeted_reruns_are_bound_to_edits_and_projects(self):
        claim = SAY("速度参数定向测试 2 项通过")
        edit = [USE("e", "Edit", file_path=str(Path(self.proj)/"tuning.json")), RES("e")]
        run = USE("t", "Bash", command="pytest -k speed", workdir=self.proj)
        done = RES("t", "2 passed, 4 deselected")
        self.assertIsNone(self.gate([U("调速度"), *edit, run, done, claim]))
        self.assertIsNotNone(self.gate([U("调速度"), run, done, *edit, claim]))
        other = USE("o", "Edit", file_path=str(Path(self.tmp.name)/"other"/"tuning.json"))
        self.assertIsNotNone(self.gate([U("调速度"), *edit, other, RES("o"), run, done, claim]))
        newer = USE("b", "Bash", command="pytest -k speed", workdir=self.proj)
        for extra in ([], [RES("b", "2 failed")]):
            self.assertIsNotNone(self.gate([U("调速度"), *edit, run, done, newer, *extra, claim]))


class VersionCases(PipelineBase):
    def test_inputs_and_generated_files(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        root = Path(self.proj)
        for name in ("src/test/resources/input.json", "src/test/resources/input.csv", "src/main/resources/rules.csv",
                     "src/test/groovy/ATest.groovy", "gradle/libs.versions.toml", "gradle/wrapper/gradle-wrapper.jar",
                     "src/main/java/demo/build/Rule.java", "src/main/java/demo/target/Rule.java", "mvnw",
                     "module/src/main/resources/模板.txt", ".mvn/maven.config", "src/test/java/ATest.java"):
            path = root/name
            original = path.read_bytes() if path.exists() else None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"changed")
            with self.subTest(name=name):
                self.assertNotEqual(self.t("review", "final")[0], 0)
            if original is None:
                path.unlink()
            else:
                path.write_bytes(original)
        for name in ("build/test-results/test/x.xml", "mod/target/generated-sources/A.java", "README.md"):
            cli.write(str(root/name), "generated")
        self.advance_ok(folder, "final")

    def test_changed_fixture_needs_retest_and_reapproval(self):
        path = Path(self.proj)/"src/test/resources/sample.json"
        cli.write(str(path), "[]")
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        path.write_text("[1]")
        self.assertNotEqual(self.t("review", "final")[0], 0)
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.assertIn("reopen impl", self.t("review", "final")[2])

    def test_later_red_invalidates_green_and_final_review(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        self.assertEqual(self.t("review", "final")[0], 0)
        self.assertEqual(self.t("red", "--cmd", "./mvnw test -Dfixture=fail")[0], 0)
        self.assertIsNone(task.run_record(folder, "green"))
        self.assertNotEqual(self.t("advance", "final")[0], 0)
        self.assertEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
        self.assertNotEqual(self.t("advance", "final")[0], 0)
        self.advance_ok(folder, "final")

    def test_run_order_and_timeout(self):
        folder = self.new("小")
        self.to_stage(folder, "小", "impl")
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 900)):
            self.assertNotEqual(self.t("red", "--cmd", "./mvnw test")[0], 0)
        self.assertIsNone(task.run_record(folder, "green"))

    def test_multi_module_counts(self):
        def row(n, failure=0):
            return f"[INFO] Tests run: {n}, Failures: {failure}, Errors: 0, Skipped: 0"
        first = "\n".join(("[INFO] --- surefire:3:test @ a ---", row(2)+" - in A", row(3)+" - in B",
                           "[INFO] Results:", row(5)))
        second = "\n".join(("[INFO] --- surefire:3:test @ b ---", row(3)+" - in C", row(3)))
        out = first+"\n"+second
        self.assertEqual(verification.totals(out)["passed"], 8)
        self.assertEqual(verification.totals(row(3)+"\n"+row(3))["passed"], 6)
        self.assertEqual(verification.totals("3 tests completed\n5 tests completed")["passed"], 8)
        self.assertTrue(verification.incomplete(row(3, 1)+"\n"+row(3)))
        self.assertTrue(verification.incomplete(row(0)+"\n"+row(3)))
        self.new("小")
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, out, "")):
            self.assertIn("通过 8 项", self.t("green", "--cmd", "./mvnw test")[1])

    def test_malformed_or_skipped_xml_cannot_hide_behind_console_summary(self):
        self.new("小")
        output = "Tests run: 1, Failures: 0, Errors: 0, Skipped: 0"
        for data in ("<broken", '<testsuite tests="1"><testcase><skipped/></testcase></testsuite>',
                     '<testsuite tests="2"><testcase/><testcase/></testsuite>'):
            def run(*args, **kwargs):
                cli.write(str(Path(self.proj)/"target/surefire-reports/TEST-Sample.xml"), data)
                return subprocess.CompletedProcess([], 0, output, "")
            with patch.object(subprocess, "run", side_effect=run):
                self.assertNotEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)

    def test_untrusted_reports_never_supersede_failure(self):
        self.new("小")
        for output in ("3 tests completed", "Tests run: 3, Failures: 0, Errors: 0, Skipped: 0\n1 skipped"):
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")):
                self.assertNotEqual(self.t("green", "--cmd", "./mvnw test")[0], 0)
