import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_rulehub import Base, HookRunner, run, write  # noqa: E402

BAD_JAVA = "public class A {\n    public void f() {\n        Pattern p = Pattern.compile(\"a\");\n    }\n}\n"
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def row(rule, hook="rule_review", t=None, detail="d"):
    return {"t": t if t is not None else time.time(), "hook": hook, "rule": rule, "detail": detail}


class TrialHookTests(HookRunner, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = os.path.join(self.tmp.name, "v.jsonl")

    def cfg(self, *rules):
        path = os.path.join(self.tmp.name, "c.json")
        write(path, json.dumps({"experimental": {r: 1.0 for r in rules}}))
        return path

    def call_logged(self, script, payload, *rules):
        return self.call(script, payload, self.cfg(*rules) if rules else None, {"RULEHUB_VIOLATIONS": self.log})

    def logged(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_java_guard_denies_normally_but_only_logs_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/A.java", "content": BAD_JAVA}}
        self.assertIn("deny", self.call_logged("java_guard.py", payload))
        self.assertNotIn("trial", self.logged()[0])
        self.assertEqual(self.call_logged("java_guard.py", payload, "java-05-code-style"), "")
        self.assertTrue(self.logged()[-1]["trial"])
        self.assertEqual(self.logged()[-1]["rule"], "java-05-code-style")

    def test_other_rules_in_the_same_file_still_deny_during_trial(self):
        mixed = BAD_JAVA + "public class B {\n    public void g() {\n        throw new RuntimeException(\"x\");\n    }\n}\n"
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/A.java", "content": mixed}}
        out = self.call_logged("java_guard.py", payload, "java-05-code-style")
        self.assertIn("deny", out)
        self.assertIn("RuntimeException", out)
        self.assertNotIn("Pattern.compile", out)

    def test_java_guard_post_scan_stays_silent_for_trial_rules(self):
        with tempfile.TemporaryDirectory() as d:
            java = os.path.join(d, "A.java")
            write(java, BAD_JAVA)
            payload = {"hook_event_name": "PostToolUse", "tool_input": {"file_path": java}}
            self.assertIn("Pattern.compile", self.call_logged("java_guard.py", payload))
            only_style = self.call_logged("java_guard.py", payload, "java-05-code-style")
            self.assertNotIn("Pattern.compile", only_style)
            self.assertIn("JavaDoc", only_style)
            self.assertEqual(self.call_logged("java_guard.py", payload, "java-05-code-style", "java-07-javadoc"), "")

    def test_test_file_ask_is_logged_but_silent_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/src/test/java/ATest.java", "content": "class ATest {}\n"}}
        self.assertIn("ask", self.call_logged("java_guard.py", payload))
        self.assertEqual(self.call_logged("java_guard.py", payload, "java-11-artifact-boundary"), "")
        self.assertEqual(self.logged()[-1]["rule"], "java-11-artifact-boundary")

    def test_secret_guard_logs_but_does_not_block_during_trial(self):
        payload = {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/p/f.txt", "content": f"key = {AWS}\n"}}
        self.assertIn("deny", self.call_logged("secret_guard.py", payload))
        self.assertEqual(self.call_logged("secret_guard.py", payload, "security-confidentiality"), "")
        self.assertTrue(self.logged()[-1]["trial"])
        self.assertNotIn(AWS, json.dumps(self.logged()))

    def test_stop_gate_logs_but_does_not_block_during_trial(self):
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "pom.xml"), "<project/>")
            java = os.path.join(d, "A.java")
            write(java, "class A {}\n")
            transcript = os.path.join(d, "t.jsonl")
            write(transcript, json.dumps({"message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": java}}]}}) + "\n")
            stop = {"transcript_path": transcript}
            self.assertIn("block", self.call_logged("stop_gate.py", stop))
            self.assertEqual(self.call_logged("stop_gate.py", stop, "java-09-checklist"), "")
            self.assertEqual(self.logged()[-1]["rule"], "java-09-checklist")

    def test_stage_gate_logs_but_does_not_block_during_trial(self):
        from rulehub import task
        with tempfile.TemporaryDirectory() as d:
            proj = os.path.join(d, "shop")
            write(os.path.join(proj, "pom.xml"), "<project/>")
            env = {"RULEHUB_DEVDOCS": os.path.join(d, "docs"), "RULEHUB_CACHE": os.path.join(d, "cache"), "RULEHUB_VIOLATIONS": self.log}
            os.makedirs(env["RULEHUB_DEVDOCS"])
            os.environ.update(env)
            self.addCleanup(lambda: [os.environ.pop(k, None) for k in env])
            for name in ("A.java", "B.java"):
                task.gate_decision(os.path.join(proj, "src/main/java", name), "s")
            payload = lambda n: {"hook_event_name": "PreToolUse", "session_id": "s", "tool_input": {"file_path": os.path.join(proj, "src/main/java", n)}}
            self.assertIn("deny", self.call("stage_gate.py", payload("C.java"), None, env))
            self.assertEqual(self.call("stage_gate.py", payload("C.java"), self.cfg("java-12-pipeline"), env), "")
            self.assertTrue(self.logged()[-1]["trial"])


class ExperimentCommandTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.tmp.name, "config.json")
        self.log = os.path.join(self.tmp.name, "v.jsonl")
        os.environ.update(RULEHUB_CONFIG=self.cfg, RULEHUB_VIOLATIONS=self.log)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("RULEHUB_CONFIG", "RULEHUB_VIOLATIONS")])

    def exp(self, *args):
        return run("--source", self.src, "experiment", *args)

    def config(self):
        with open(self.cfg, encoding="utf-8") as f:
            return json.load(f)

    def test_start_and_stop_change_only_the_trial_list_and_keep_other_config(self):
        write(self.cfg, json.dumps({"hooks": {"rule_router": False}}))
        self.assertEqual(self.exp("start", "java-scoped")[0], 0)
        data = self.config()
        self.assertIn("java-scoped", data["experimental"])
        self.assertEqual(data["hooks"], {"rule_router": False})
        self.assertEqual(self.exp("stop", "java-scoped")[0], 0)
        self.assertEqual(self.config()["experimental"], {})

    def test_start_rejects_unknown_duplicate_and_missing_rule(self):
        self.assertIn("没有这条规则", self.exp("start", "nope")[2])
        self.assertEqual(self.exp("start", "core-always")[0], 0)
        self.assertIn("已在试运行", self.exp("start", "core-always")[2])
        self.assertIn("不在试运行", self.exp("stop", "on-demand")[2])
        self.assertIn("需要指定规则", self.exp("start")[2])

    def test_start_works_when_config_file_does_not_exist_yet(self):
        self.assertFalse(os.path.exists(self.cfg))
        self.assertEqual(self.exp("start", "core-always")[0], 0)
        self.assertTrue(os.path.exists(self.cfg))

    def test_trial_report_counts_real_events_and_keeps_old_log(self):
        self.assertIn("还没有记录", self.exp("report")[1])
        self.exp("start", "core-always")
        self.assertIn("试运行  core-always  触发 0", self.exp("report")[1])
        start = self.config()["experimental"]["core-always"]
        rows = [row("core-always", t=start-1), row("core-always", t=start),
                row("core-always", hook="verdict", detail="rejected"), row("java-scoped")]
        original = "".join(json.dumps(item)+"\n" for item in rows)
        write(self.log, original)
        code, out, _ = self.exp("report")
        self.assertEqual(code, 0)
        self.assertIn("试运行  core-always  触发 1", out)
        self.assertIn("正式  java-scoped  触发 1", out)
        self.assertNotIn("裁决", out)
        self.assertNotIn("精度", out)
        self.assertNotIn("verdict", run("--source", self.src, "violations")[1])
        with self.assertRaises(SystemExit) as error:
            self.exp("verdict", "core-always", "upheld")
        self.assertEqual(error.exception.code, 2)
        with open(self.log, encoding="utf-8") as stream:
            self.assertEqual(stream.read(), original)


class RouterTests(HookRunner, unittest.TestCase):
    def test_old_trial_data_does_not_prompt_or_write_a_stamp(self):
        with tempfile.TemporaryDirectory() as root:
            config = os.path.join(root, "config.json")
            log = os.path.join(root, "v.jsonl")
            write(config, json.dumps({"experimental": {"core": 1}}))
            rows = [row("core"), row("core", hook="verdict", detail="upheld")]*12
            write(log, "".join(json.dumps(item)+"\n" for item in rows))
            env = {"RULEHUB_VIOLATIONS": log, "RULEHUB_CACHE": root}
            for text in ("继续", "报告里说测试通过了，是什么意思？"):
                message = self.call("rule_router.py", {"prompt": text}, config, env)
                self.assertIn("additionalContext", message)
                self.assertNotIn("试运行", message)
            self.assertFalse(os.path.exists(os.path.join(root, "experiment_notice")))
