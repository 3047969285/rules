"""核对本轮工具结果与任务记录，不从回复措辞推断测试成功。"""
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_rulehub as cli
from test_pipeline import PipelineBase
from rulehub import task, verification


class EvidenceCases(unittest.TestCase):
    setUp = cli.EvidenceGateTests.setUp

    def runs(self, *attempts):
        uses, success, results = [], set(), {}
        for uid, (cmd, output, *failed) in enumerate(attempts):
            uses.append(dict(id=uid, name="Bash", input=dict(command=cmd, workdir=self.proj)))
            if output is not None:
                results[uid] = output
                if not failed:
                    success.add(uid)
        _, latest = verification.review_runs(uses, success, results)
        return sorted((name, scope, count) for (project, name), (_, scope, count) in latest.items()
                      if project == str(Path(self.proj).resolve()))

    def test_only_current_success_counts(self):
        for command in ("pytest", "pytest -k speed"):
            for output in ("", "no tests ran", "1 passed, 1 failed", "1 passed, 1 skipped", "1 passed, 1 xfailed",
                           "1 passed, 1 xpassed", "0 passed, 2 deselected"):
                self.assertFalse(self.runs((command, output)), output)
            self.assertFalse(self.runs((command, "2 passed", 1)))
            self.assertFalse(self.runs((command, "2 passed", 124)))
        self.assertEqual(self.runs(("pytest", "272 passed in 1s")), [("pytest", "full", 272)])

    def test_runner_and_project_must_match(self):
        for cmd in ("pytest --collect-only", "pytest --help", "cd /elsewhere && pytest -k speed",
                    "pytest --co tests/test_speed.py", "echo pytest"):
            self.assertFalse(self.runs((cmd, "2 passed")), cmd)
        cli.write(str(Path(self.proj)/"pyproject.toml"), "[tool.pytest.ini_options]")
        self.assertFalse(self.runs(("gradle test", "4 tests completed")))

    def test_supplement_preserves_full_but_failed_reruns_invalidate(self):
        first = ("pytest", "3 passed")
        expected = [("pytest", "full", 3)]
        self.assertEqual(self.runs(first, first), expected)
        for command in ("PYTEST_ADDOPTS=-kone pytest", "pytest -k one"):
            self.assertEqual(self.runs(first, (command, "1 passed")), expected)
            self.assertEqual(self.runs((command, "1 passed")), [("pytest", "targeted", 1)])
        for command in ("pytest && echo OK", "pytest || true", "echo go; pytest", "pytest | tee log",
                        "python3 -m pytest > report", "pytest -k one"):
            for output in ("1 failed", None):
                self.assertFalse(self.runs(first, (command, output)), command)
        self.assertEqual(self.runs(first, ("echo 'pytest && false'", "pytest && false")), expected)

    def test_mixed_suites_same_project(self):
        runs = self.runs(("pytest", "3 passed"), ("npm test", "Tests: 2 passed, 2 total"),
                         ("npm run build", "build completed"))
        self.assertEqual(runs, [("npm", "full", 2), ("pytest", "full", 3)])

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
            self.assertFalse(self.runs((cmd, result)), cmd)

    def test_aliases_share_the_same_latest_result(self):
        for first, last, output in (
            ("pytest", "python3 -B -m py.test -q", "2 passed"),
            ("npm run test", "pnpm test", "Tests: 2 passed, 2 total"),
            ("swift test", "xcodebuild -scheme Demo test", "Executed 2 tests, with 0 failures"),
            ("mvn test", "./mvnw verify", "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0"),
        ):
            with self.subTest(last=last):
                records = self.runs((first, output), (last, output))
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0][1:], ("full", 2))
                self.assertFalse(self.runs((first, output), (last, "FAILED")))

    def test_one_command_supplies_scope_and_count_without_reparsing(self):
        with patch.object(verification, "parse_command", wraps=verification.parse_command) as parse:
            self.assertEqual(self.runs(("python3 -B -m pytest -q", "2 passed")), [("pytest", "full", 2)])
            self.assertEqual(parse.call_count, 1)

    def test_task_wrapper_keeps_project_and_uses_its_own_output(self):
        cli.write(str(Path(self.proj)/"pom.xml"), "<project/>")
        green = 'rulehub task green --project . --cmd "./mvnw test"'
        summary = "已记录绿（退出码 0），通过 2 项"
        console = "Tests run: 2, Failures: 0, Errors: 0, Skipped: 0"
        for cmd in (green.replace("green", "red"), green.replace("test", "test -Dtest=One"),
                    green.replace("project .", "project other"), green.replace("./mvnw test", "pytest"),
                    "rulehub task green --cmd", "rulehub task green --cmd 'mvn test' --project"):
            self.assertFalse(self.runs((cmd, summary)), cmd)
        self.assertFalse(self.runs((green, console)))
        self.assertEqual(self.runs(("mvn test", console), (green, summary)), [("mvn", "full", 2)])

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
                self.assertEqual([run[1:] for run in self.runs((command, output))], [("targeted", 2)])

    def test_game_parameter_results_use_real_runner_scope(self):
        cli.write(str(Path(self.proj)/"pubspec.yaml"), "name: tuning\n")
        self.code = str(Path(self.proj)/"lib"/"jump.dart")
        for runner in ("dart", "flutter"):
            selected = runner + " test test/jump_test.dart -r expanded"
            report = "00:00 +0: loading test/jump_test.dart\n00:00 +3: All tests passed!"
            with self.subTest(runner=runner):
                self.assertEqual(self.runs((selected, report)), [(runner, "targeted", 3)])
                self.assertEqual(self.runs((runner+" test", report)), [(runner, "full", 3)])
                for invalid in ("00:00 +0: All tests passed!", "00:00 +3 ~1: All tests passed!",
                                "00:01 +3 -1: Some tests failed.", "3 passed"):
                    self.assertFalse(self.runs((selected, invalid)))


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
