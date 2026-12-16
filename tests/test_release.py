"""使用临时文件和模拟 Git 输出覆盖交付边界。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_rulehub import HookRunner, run
from unittest.mock import patch

from rulehub import files, verification, release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.head, self.base = "a"*40, "b"*40
        self.url = "https://github.com/example/rule-demo.git"
        self.ref = "refs/heads/main"
        self.args = (self.root, "example/rule-demo", "main", self.head)
        self.responses = {
            ("rev-parse", "--show-toplevel"): str(self.root),
            ("symbolic-ref", "--quiet", "--short", "HEAD"): "main",
            ("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"): "origin/main",
            ("rev-parse", "HEAD"): self.head,
            ("status", "--porcelain=v1", "--untracked-files=all"): "",
            ("remote", "get-url", "--all", "origin"): self.url,
            ("remote", "get-url", "--push", "--all", "origin"): self.url,
            ("ls-remote", "--exit-code", "--refs", "origin", self.ref): self.base+"\t"+self.ref,
            ("show", "-s", "--format=%P", self.head): self.base,
            ("diff", "--check", self.base, self.head, "--"): "",
        }

    def run_check(self, published=False):
        def git(repo, *args):
            return self.responses[args]
        with patch.object(release, "git", git), patch.object(release, "config", return_value={}):
            release.verify(*self.args, published=published)

    def test_branch_and_verified_single_commit(self):
        self.run_check()
        with self.assertRaises(ValueError):
            self.run_check(True)
        key = ("ls-remote", "--exit-code", "--refs", "origin", self.ref)
        self.responses[key] = self.head+"\t"+self.ref
        self.run_check(True)
        with self.assertRaises(ValueError):
            self.run_check()

    def test_remote_and_dirty_state_fail_closed(self):
        for field, wrong in (("remote", self.url+"\n"+self.url), ("remote", self.url.replace("example/","other/")),
                             ("status"," M unreviewed"), ("symbolic-ref","other"), ("show","f"*40),
                             ("ls-remote",self.base+"\trefs/heads/wrong")):
            with self.subTest(field=field), patch.dict(self.responses):
                key = next(k for k in self.responses if k[0] == field)
                self.responses[key] = wrong
                with self.assertRaises(ValueError):
                    self.run_check()

    def test_work_path_refused_before_git(self):
        with patch.object(release,"git",side_effect=AssertionError), \
                patch.object(release,"config",return_value={"work_roots":[str(self.root.parent)]}):
            with self.assertRaises(ValueError):
                release.verify(*self.args)

    def test_failure_restores_first_write(self):
        one, two = self.root/"one", self.root/"two"
        one.write_bytes(b"before")
        original = files.replace
        def fail_second(p, v):
            if p == two:
                raise OSError("stop")
            original(p, v)
        with patch.object(files, "replace", fail_second), self.assertRaises(OSError):
            files.commit({one:b"before",two:None}, {one:b"after",two:b"other"})
        self.assertEqual(one.read_bytes(), b"before")
        self.assertFalse(two.exists())

    def test_whole_suite_does_not_include_filtered_or_simulated_runs(self):
        for cmd in ("pytest --collect-only", "pytest --help", "pytest -kfoo", "pytest --lf",
                    "python3 -m unittest discover -s tests/one", "mvn -N test", "mvn test -Dgroups=unit",
                    "./gradlew check -xtest", "./gradlew test -m", "mvn -DskipTests test",
                    "mvn test -Dtest=OnlyOne", "mvn test -q || true", "go test -run=One ./..."):
            self.assertFalse(verification.suite(cmd, str(self.root))[0], cmd)
        for cmd in ("pytest -q", "mvn test -DskipTests=false", "./gradlew check",
                    "python3 -B -m unittest discover -s tests", "go test ./..."):
            self.assertTrue(verification.suite(cmd, str(self.root))[0], cmd)

class ReadabilityTests(HookRunner, unittest.TestCase):
    def test_python_limit_includes_empty_lines_and_comments(self):
        from rulehub.quality import spans
        text = "@reviewed\ndef parse():\n" + "    # explanation\n\n"*29 + "    return 1\n"
        self.assertEqual(list(spans(".py", text)), [("parse", 2, 61)])
        self.assertEqual(list(spans(".py", text.replace("def ", "async def "))), [("parse", 2, 61)])

    def test_java_comments_literals_multi_line_and_constructor(self):
        from rulehub.quality import spans
        body = ('class Delivery {\n    @Deprecated\n    public Delivery(\n'
                '            String value) throws Exception {\n'
                '        // } {\n        String literal = "}";\n'
                '        if (value != null) { verify(); }\n'
                '        /* }\n         } */\n    }\n'
                '    void send() { run(); }\n}\n')
        self.assertEqual(list(spans(".java", body)), [("Delivery", 3, 10), ("send", 11, 11)])

    def test_cli_60_ok_61_fails_and_unknown_unverified(self):
        with TemporaryDirectory() as tmp:
            for ext in (".py",".java"):
                path = Path(tmp)/("Example"+ext)
                for n in (60,61):
                    text = ("def run():\n"+"    pass\n"*(n-1) if ext == ".py" else
                            "class Example {\n    void run() {\n"+"        work();\n"*(n-2)+"    }\n}\n")
                    path.write_text(text)
                    self.assertEqual(run("quality", str(path))[0], int(n > 60))
            path = Path(tmp)/"demo.txt"
            path.write_text("example")
            self.assertEqual(run("quality", str(path))[0], 2)

    def test_java_post_hook_uses_shared_limit(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"Sample.java"
            for n in (60,61):
                path.write_text("class Sample {\n    void run() {\n"+"        work();\n"*(n-2)+"    }\n}\n")
                result = self.call("java_guard.py", {"hook_event_name": "PostToolUse",
                                           "tool_input": {"file_path":str(path)}})
                self.assertEqual("60 行" in result, n > 60)

    def test_rulehub_follows_its_own_function_limit(self):
        from rulehub.quality import spans, LIMIT
        root = Path(__file__).resolve().parents[1]
        for path in (p for folder in ("rulehub", "hooks", "codex-profile", "tests") for p in (root/folder).glob("*.py")):
            for name, start, end in spans(".py", path.read_text()):
                self.assertLessEqual(end-start+1, LIMIT, (path.name, name))
