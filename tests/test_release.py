"""使用临时文件和模拟 Git 输出覆盖交付边界。"""
import os
from pathlib import Path
import subprocess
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

    def test_invalid_local_boundaries_stop_before_git(self):
        target = self.root/"local.json"
        with patch.dict(os.environ, RULEHUB_CONFIG=str(target)), patch.object(release,"git",side_effect=AssertionError):
            for raw in ("{", "[]", '{"work_roots":["relative"]}', '{"work_roots":null}'):
                target.write_text(raw)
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

    def test_explicit_project_and_cross_runner_output(self):
        cmd = 'rulehub task green --project other --cmd "./mvnw test"'
        self.assertEqual(verification.suite(cmd, str(self.root)), (True, str((self.root/"other").resolve())))
        self.assertFalse(verification.confirmed_result("pytest", "Ran 5 tests in 1s\nOK"))
        self.assertFalse(verification.confirmed_result("npm test", "# pass 3\n# skipped 1"))
        self.assertFalse(verification.confirmed_result("mvn test", "4 tests completed"))
        self.assertFalse(verification.confirmed_result("./gradlew test", "4 tests completed, 2 skipped"))
        self.assertTrue(verification.confirmed_result("pytest", "\x1b[32m3 passed\x1b[0m in 0.1s"))
        self.assertTrue(verification.confirmed_result(cmd, "已记录绿（退出码 0），通过 4 项"))
        self.assertEqual(verification.totals("4 tests completed, 0 failed")["passed"], 4)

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
                    self.assertEqual(run("quality", "--max-function-lines", "60", str(path))[0], int(n > 60))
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

class ChangeReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "orders.py"
        self.git("init", "--quiet")
        self.original = "def legacy():\n" + "".join(f"    work({i})\n" for i in range(65))
        self.file.write_text(self.original + "\ndef ok():\n    return True\n")
        self.git("add", "--", self.file.name)
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "fixture")

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git", "-C", str(self.root), *args], env=env, check=True, capture_output=True)

    def test_only_changed_methods_are_gated_including_deletions(self):
        self.file.write_text(self.file.read_text().replace("return True", "return False"))
        self.assertEqual(run("quality", "--max-function-lines", "60", str(self.file))[0], 1)
        self.assertEqual(run("quality", "--max-function-lines", "60", "--changed", str(self.file))[0], 0)
        self.file.write_text(self.file.read_text().replace("    work(4)\n", ""))
        self.git("add", self.file.name)
        self.assertEqual(run("quality", "--max-function-lines", "60", "--changed", str(self.file))[0], 1)

    def test_untracked_and_non_repository_are_not_silently_skipped(self):
        fresh = self.root / "a [copy].py"
        fresh.write_text(self.original)
        self.assertEqual(run("quality", "--max-function-lines", "60", "--changed", str(fresh))[0], 1)
        with TemporaryDirectory() as other:
            path = Path(other) / "example.py"
            path.write_text(self.original)
            self.assertEqual(run("quality", "--changed", str(path))[0], 2)

    def test_reuse_stays_advisory_and_single_use_wrapper_blocks(self):
        self.file.write_text("def _one(x):\n    return _two(x)\n\ndef _two(x):\n    return process(x)\n")
        code, out, _ = run("quality", str(self.file))
        self.assertEqual(code, 1)
        self.assertIn("单次短函数 _two", out)
        self.assertIn("转发", out)
        body = "\n    data = parse(x)\n    validate(data)\n    return save(data)\n"
        self.file.write_text("def save_one(x):" + body)
        second = self.root / "payments.py"
        second.write_text("def save_two(x):" + body)
        code, out, _ = run("quality", str(self.file), str(second))
        self.assertEqual(code, 0)
        self.assertIn("相同实现", out)
        self.assertNotIn("validate(data)", out)
        second.write_text("def save_two(x):" + body.replace("save(data)", "display(data)"))
        self.assertNotIn("相同实现", run("quality", str(self.file), str(second))[1])

    def test_java_private_chain_and_record_constructor(self):
        path = self.root / "Order.java"
        path.write_text("record Order(int id) {\n    public Order {\n"+"        work();\n"*59+"    }\n}\n")
        self.assertEqual(run("quality", "--max-function-lines", "60", str(path))[0], 1)
        path.write_text("class Order {\n    private int a(int x) { return b(x); }\n"
                        "    private int b(int x) { return c(x); }\n}\n")
        self.assertIn("转发", run("quality", str(path))[1])
        path.write_text(path.read_text().replace("return b(x)", "return b(x + 1)"))
        self.assertNotIn("转发", run("quality", str(path))[1])

    def test_framework_decorators_and_public_api_are_not_private_delegates(self):
        self.file.write_text("def forward(x):\n    return _inner(x)\n\n"
                             "def _inner(x):\n    return process(x)\n\n"
                             "@transaction\ndef _tx(x):\n    return _inner(x)\n")
        self.assertNotIn("转发", run("quality", str(self.file))[1])

    def test_module_reuse_is_scoped_and_advisory(self):
        shared = self.root/"shared"
        shared.mkdir()
        common = shared/"shared.py"
        code = "def normalize(row):\n    x = parse(row)\n    validate(x)\n    return store(x)\n"
        common.write_text(code+self.original)
        self.git("add", "shared/shared.py")
        self.git("-c","user.name=Fixture","-c","user.email=fixture@localhost","commit","-qm","shared")
        self.file.write_text(code.replace("normalize", "submit"))
        command = ("quality", "--changed", "--reuse-root", str(shared), str(self.file))
        rc, out, _ = run(*command)
        self.assertEqual(rc, 0)
        self.assertIn("相同实现", out)
        self.assertIn("shared.py", out)
        self.assertNotIn("超过 60 行", out)
        self.assertNotIn("相同实现", run("quality", "--changed", str(self.file))[1])
        with TemporaryDirectory() as outside:
            self.assertEqual(run("quality", "--reuse-root", outside, str(self.file))[0], 2)
        common.unlink()
        common.symlink_to(self.file)
        self.assertEqual(run(*command)[0], 2)

    def test_unused_private_methods_and_delegation(self):
        path = self.root/"Orders.java"
        path.write_text("class Orders { private int unused() { return 1; } }")
        self.assertIn("未见引用", run("quality", str(path))[1])
        for body in ("@Deprecated private int unused() { return 1; }",
                     "private int used(){return 1;} int call(){return used();}",
                     "private int used(){return 1;} Object callback(){return this::used;}"):
            path.write_text("class Orders { " + body + " }")
            self.assertNotIn("未见引用", run("quality", str(path))[1])
