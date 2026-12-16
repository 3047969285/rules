"""真实临时 Git 仓库与内存源码，覆盖漏检、误报、版本边界和调用次数。"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_rulehub import run, HookRunner
from rulehub import frontend


class CodeRules(unittest.TestCase):
    def test_anonymous_method_and_python_lambda_limits(self):
        for n in (60, 61):
            java = ("class A {\n private final Runnable task = new Runnable() {\n"
                    " @Override\n public void run() {\n" + "   process();\n"*(n-2) + " }\n };\n}")
            py = "compute = lambda x: (\n" + "    x +\n"*(n-2) + "    0)\n"
            for code, ext in [(java, ".java"), (py, ".py")]:
                with self.subTest(ext=ext, n=n):
                    out = self.report(code, ext, status=int(n>60))
                    self.assertIn("1 个函数", out)
                    if n == 61:
                        self.assertIn("61 行", out)

    def test_repeatable_conditions_are_not_setup_expressions(self):
        template = "class OrdersService { void run() { %s } }"
        for stmt in ("while (mapper.countAll() > 0) { process(); }",
                     "for(int i=0; i < mapper.countAll(); i++) process(i);",
                     "for(int i=0; i < n; i=mapper.findNext(i)) process(i);",
                     "for (int id : ids) { userDao.getUserById(id); }"):
            with self.subTest(stmt=stmt):
                self.assertIn("循环查询", self.report(template % stmt))
        for stmt in ("for (int i=mapper.countAll();i>0;i--) process(i);",
                     "for (Row r:mapper.selectList(q)) use(r);", "while(valid()) { work(); } mapper.countAll();"):
            self.assertNotIn("循环查询", self.report(template % stmt))
        self.assertIn("循环写入", self.report(template % "for (Row r:rows) orderMapper.updateStatus(r);"))
        self.assertNotIn("循环写入", self.report(template % "for (Row r:rows) orderMapper.updateDto(r);"))
        self.assertIn("循环查询", self.report("def run():\n    while cursor.query(q): work()", ".py"))
        self.assertNotIn("循环查询", self.report("def run():\n    for x in cursor.query(q): work(x)", ".py"))

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def report(self, code, suffix=".java", status=0):
        path = self.root / ("Sample" + suffix)
        path.write_text(code)
        rc, out, err = run("quality", str(path))
        self.assertEqual(rc, status, err)
        return out

    def test_cross_layer_writes_and_mapping(self):
        template = "class RowController { void run(){ %s; } }"
        for method in ("insert", "updateById", "deleteById", "saveAll", "selectById"):
            self.assertIn("跨层", self.report(template % ("rowMapper." + method + "(x)")))
        for expression in ("rowMapper.toDto(x)", "service.save(x)", "rowMapper.map(x)", "rowMapper.updateDto(x)"):
            self.assertNotIn("跨层", self.report(template % expression))

    def test_stream_queries_and_writes_have_call_boundaries(self):
        template = "class RowService { void run(){ %s; } }"
        for value in ("ids.forEach(k -> mapper.selectById(k))", "ids.stream().map(k -> repoMapper.find(k)).toList()",
                      "ids.parallelStream().map(mapper::selectById).toList()",
                      "ids.stream().filter(k -> dao.exists(k)).count()", "ids.forEach(k -> { mapper.selectById(k); })"):
            self.assertIn("循环查询", self.report(template % value))
        self.assertIn("循环写入", self.report(template % "rows.forEach(v -> rowMapper.insert(v))"))
        self.assertIn("循环写入", self.report(template % "for (Row r: rows) { dao.update(r); }"))
        for value in ("items.forEach(this::render); mapper.selectById(k)",
                      "mapper.selectList(query).stream().map(this::map).toList()",
                      "value.map(k -> mapper.selectById(k))", "rows.stream().map(x -> x.id).toList(); dao.find(k)"):
            self.assertNotIn("循环查询", self.report(template % value))

    def test_python_comprehension(self):
        for value in ("[cursor.execute(sql,k) for k in keys]", "(db.query(k) for k in keys)",
                      "{k: db.query(k) for k in keys}"):
            self.assertIn("循环查询", self.report("def f():\n    return " + value, ".py"))
        self.assertNotIn("循环查询", self.report("def f():\n    return [k for k in db.query(sql)]", ".py"))

    def test_lambda_lines_do_not_change_switch_case(self):
        for size in (60, 61):
            source = "class A {\n Runnable run = () -> {\n" + "  work();\n"*(size-2) + " };\n}"
            self.assertIn("1 个函数", self.report(source, status=int(size > 60)))
        self.assertIn("1 个函数", self.report("class A { void f(){ switch(x){ case READY -> {go();} default -> {} } } }"))
        self.report("class A { void run() {", status=2)
        expr = "class A {\n Function<Integer,Integer> map = x ->\n" + "  x +\n"*59 + "  0;\n}"
        self.assertIn("Lambda", self.report(expr, status=1))

    def test_parameter_review_excludes_receiver_and_generic_types(self):
        self.assertNotIn("参数过多", self.report("class A { void f(Map<X,Y> m, int a,int b,int c,int d){} }"))
        self.assertIn("参数过多", self.report("class A { void f(Map<X,Y> m, int a,int b,int c,int d,int e){} }"))
        self.assertNotIn("参数过多", self.report("class A:\n def f(self,a,b,c,d,e): pass", ".py"))
        self.assertIn("参数过多", self.report("def f(a,b,c,d,*,e,f): pass", ".py"))

    def test_class_size_is_not_a_failure(self):
        for n in (300, 301):
            java = "class A {\n" + " // comment\n" * (n - 2) + "}\n"
            py = "class A:\n" + "    # comment\n" * (n - 2) + "    pass\n"
            for source, suffix in ((java, ".java"), (py, ".py")):
                self.assertEqual("类职责" in self.report(source, suffix), n > 300)

    def test_frontend_thresholds(self):
        if not frontend.parser_path().is_file() or not shutil.which("node"):
            self.skipTest("未安装前端解析器")
        out = self.report("class A {\n" + "\n"*299 + "run(a,b,c,d,e,f){} }", ".ts")
        self.assertIn("参数过多", out)
        self.assertIn("类职责", out)

    def test_numbered_microsteps_not_transaction_or_shared_helpers(self):
        calls = "".join(f"    x = step{i}(x);\n" for i in range(1, 7))
        helpers = "".join(f"private int step{i}(int x) {{return x + {i};}}\n" for i in range(1, 7))
        code = "class A {\n int run(int x){\n" + calls + "return x;\n}\n" + helpers + "}"
        self.assertIn("零碎", self.report(code))
        self.assertNotIn("零碎", self.report(code.replace("private int", "@Transactional private int")))
        self.assertNotIn("零碎", self.report(code.replace("return x;", calls + "return x;")))
        py = "def run(x):\n" + calls.replace("step", "_step") + "    return x\n"
        py += "".join(f"def _step{i}(x): return x+{i}\n" for i in range(1, 7))
        self.assertIn("零碎", self.report(py, ".py"))
        self.assertNotIn("零碎", self.report(py.replace("def _", "@boundary\ndef _"), ".py"))

    def test_python_only_counts_calls_owned_by_the_current_scope(self):
        helpers = "".join(f"    def _step{i}(self): return {i}\n" for i in range(3))
        template = "class A:\n" + helpers + "    def run(self):\n        %s\n"
        calls = "self._step0(), self._step1(), self._step2()"
        for body in (repr(calls), "pass  # " + calls, calls.replace("self.", "other."),
                     calls.replace("self.", ""), "def nested(): return " + calls):
            with self.subTest(body=body):
                self.assertNotIn("零碎", self.report(template % body, ".py"))
        self.assertIn("零碎", self.report(template % (calls + "  # " + calls), ".py"))
        self.assertIn("零碎", self.report(template % calls + "class B:\n" + helpers, ".py"))
        shared = "    def again(self): return self._step0()\n"
        self.assertNotIn("零碎", self.report(template % calls + shared, ".py"))

    def test_java_ignores_examples_and_other_receivers(self):
        helpers = "".join(f"private int step{i}() {{ return {i}; }}\n" for i in range(3))
        template = "class A {\n" + helpers + "void run() {\n%s\n}\n}\n"
        calls = "step0(); step1(); step2();"
        for body in ("/* " + calls + " */", 'String s = "' + calls + '";', calls.replace("step", "other . step")):
            with self.subTest(body=body):
                self.assertNotIn("零碎", self.report(template % body))
        self.assertIn("零碎", self.report(template % (calls.replace("step", "this.step") + " // " + calls)))
        self.assertIn("零碎", self.report(template % calls + "class B {\n" + helpers + "}"))
        overloaded = template.replace("void run", "private int step0(int n) { return n; }\nvoid run")
        self.assertNotIn("零碎", self.report(overloaded % calls))

    def test_diagnostic_distinguishes_same_file_names_without_absolute_paths(self):
        paths = [self.root / name / "maths.py" for name in ("orders", "reports")]
        for path in paths:
            path.parent.mkdir()
            path.write_text("def total(x):\n    y = x + 1\n    z = y * y\n    return z\n")
        status, out, _ = run("quality", *map(str, paths))
        self.assertEqual(status, 0)
        self.assertNotIn(str(self.root), out)
        for folder in ("orders", "reports"):
            self.assertIn(folder + "/maths.py:1", out)


class VersionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve()
        self.path = self.repo / "订单 [v1].py"
        self.body = "def legacy():\n" + "".join(f"    work({n})\n" for n in range(60))
        self.git("init", "--quiet")
        self.path.write_text(self.body + "    return None\n\ndef next_one(): pass\n")
        self.commit()

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(self.repo), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git","-C",self.repo,*args],check=True,capture_output=True,env=env)

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "sample")

    def test_tail_deletion_and_sibling_boundary(self):
        args = ("quality", "--changed", str(self.path))
        self.path.write_text(self.body + "\ndef next_one(): pass\n")
        self.assertEqual(run(*args)[0], 1)
        self.path.write_text(self.body + "    return None\n")
        self.assertEqual(run(*args)[0], 0)
        self.path.write_text(self.body + "    return None\n\ndef next_one(): return 1\n")
        self.assertEqual(run(*args)[0], 0)

    def test_one_batch_uses_constant_git_processes(self):
        paths = [self.repo / f"item {i}.py" for i in range(12)]
        for path in paths:
            path.write_text("def good(): return 1\n")
        self.commit()
        paths[1].write_text(self.body)
        paths[9].write_text("def good(): return 2\n")
        with patch("subprocess.Popen", wraps=subprocess.Popen) as calls:
            result, out, err = run("quality", "--changed", *map(str, paths))
        self.assertEqual(result, 1, err)
        self.assertIn("2 个函数", out)
        self.assertLessEqual(calls.call_count, 3)

    def test_staged_source_is_independent_of_worktree(self):
        self.path.write_text(self.body)
        self.git("add", "-A")
        self.path.write_text("def ok(): pass\n")
        args = ("preflight", "--staged", str(self.repo))
        self.assertEqual(run(*args)[0], 1)
        self.git("add", "-A")
        self.path.write_text(self.body)
        self.assertEqual(run(*args)[0], 0)
        secret = "person@" + "domain.test"
        self.path.write_text("# "+secret+"\n")
        self.git("add", "-A")
        rc, out, err = run(*args)
        self.assertEqual(rc, 1)
        self.assertNotIn(secret, out + err)

    def test_staged_and_committed_objects_are_different(self):
        from rulehub import preflight
        self.path.write_text(self.body)
        self.commit()
        self.path.write_text("def short(): pass\n")
        self.git("add", "-A")
        with redirect_stdout(io.StringIO()) as report:
            self.assertEqual(preflight.inspect(self.repo, "HEAD^", "HEAD"), 1)
        self.assertIn("超过 60 行", report.getvalue())
        self.assertEqual(run("preflight", "--staged", str(self.repo))[0], 0)


    def test_nested_and_different_repositories_keep_ranges_separate(self):
        extra = self.repo/"vendor"
        extra.mkdir()
        other = extra/self.path.name
        def inner(*argv):
            subprocess.run(["git", "-C", extra, *argv], capture_output=True, check=True)
        inner("init", "-q")
        other.write_text(self.body)
        inner("add", "-A")
        inner("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "baseline")
        args = ("quality", "--changed", str(self.path), str(other))
        self.assertIn("0 个函数", run(*args)[1])
        other.write_text(self.body.replace("work(8)", "run(8)"))
        code, out, _ = run(*args)
        self.assertEqual(code, 1)
        self.assertIn("1 个函数", out)

    def test_preflight_rejects_ambiguous_snapshots(self):
        args = ("preflight", "--staged", str(self.repo))
        self.assertEqual(run(*args)[0], 2)
        self.path.write_bytes(b"a\x00b")
        self.git("add", "-A")
        self.assertEqual(run(*args)[0], 2)
        self.path.unlink()
        self.path.symlink_to("missing")
        self.git("add", "-A")
        self.assertEqual(run(*args)[0], 2)
        self.path.unlink()
        self.git("add", "-A")
        self.assertEqual(run(*args)[0], 0)

    def test_git_check_reassesses_exact_commit(self):
        from rulehub import release
        self.path.write_text(self.body)
        self.commit()
        head = subprocess.check_output(["git","-C",self.repo,"rev-parse","HEAD"], text=True).strip()
        args = ("git-check", "--repo", str(self.repo), "--personal", "demo/repo", "--branch", "main", "--commit", head)
        with patch.object(release, "verify"):
            self.assertEqual(run(*args)[0], 1)
            self.assertEqual(run(*args, "--published")[0], 0)


class StopQualityTests(HookRunner, unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cwd = self.root/"project"
        self.cwd.mkdir()
        self.path = self.cwd/"sample.py"
        self.path.write_text("def update():\n" + "    work()\n" * 60)

    def run_stop(self, path, success=True, trial=False):
        config = self.root/"config.json"
        config.write_text(json.dumps({"experimental":{"craft-excellence":1} if trial else {}}))
        transcript = self.root/"events.jsonl"
        events = [
            {"type":"user", "message":{"content":"edit code"}},
            {"type":"assistant","message":{"content":[{"type":"tool_use","name":"Edit","id":"edit",
                                                     "input":{"file_path":str(path)}}]}},
            {"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"edit",
                                                 "content":"ok","is_error":not success}]}},
            {"type":"assistant","message":{"content":[{"type":"text","text":"review notes"}]}}]
        transcript.write_text("".join(json.dumps(e)+"\n" for e in events))
        payload = {"hook_event_name":"Stop","cwd":str(self.cwd),"transcript_path":str(transcript)}
        return self.call("evidence_gate.py", payload, str(config), {"RULEHUB_VIOLATIONS":str(self.root/"log")})

    def test_only_successful_local_edits_trigger_a_notice(self):
        message = json.loads(self.run_stop(self.path))
        self.assertIn("60 行", message["systemMessage"])
        self.assertNotIn("decision", message)
        self.assertEqual(self.run_stop(self.path, success=False), "")
        outside = self.root/"external.py"
        outside.write_bytes(self.path.read_bytes())
        self.assertEqual(self.run_stop(outside), "")
        link = self.cwd/"alias.py"
        link.symlink_to(outside)
        self.assertEqual(self.run_stop(link), "")

    def test_trial_logs_no_contents_and_does_not_warn(self):
        self.assertEqual(self.run_stop(self.path, trial=True), "")
        row = json.loads((self.root/"log").read_text())
        self.assertTrue(row["trial"])
        self.assertNotIn(self.path.name, str(row))
        self.assertNotIn("work()", str(row))
