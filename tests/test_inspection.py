"""隔离文件、Git 暂存区和构造的报告。不调用项目构建脚本。"""
import io
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_rulehub import run


class InspectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.py = self.root / "Orders.py"
        self.java = self.root / "Order.java"

    def check(self, path, body):
        path.write_text(body)
        code, out, err = run("quality", str(path))
        self.assertEqual((code, err), (0, ""))
        return out

    def test_nesting_and_separate_functions(self):
        body = "def f(row):\n    if row:\n        for x in row:\n            if x:\n                if valid(x):\n                    save(x)\n"
        self.assertIn("嵌套 4", self.check(self.py, body))
        flat = "def f(v):\n    if v == 1: return 1\n" + "".join(
            f"    elif v == {i}: return {i}\n" for i in range(2, 11))
        self.assertIn("分支 10", self.check(self.py, flat))
        self.assertNotIn("嵌套", self.check(self.py, flat))
        self.assertNotIn("嵌套", self.check(self.py, body.replace("for x in row:", "def child(x):")))

    def test_similar_python_keeps_roles_and_api(self):
        first = "def save(item):\n    row = decode(item)\n    validate(row)\n    return db.store(row, 10)\n"
        other = first.replace("save", "put").replace("item", "value").replace("row", "entry")
        self.assertIn("改名", self.check(self.py, first + other))
        for different in [other.replace("10", "16"), other.replace("db.", "other."), other.replace("store", "read")]:
            self.assertNotIn("改名", self.check(self.py, first + different))

    def test_similar_java_preserves_literals_and_calls(self):
        first = 'int a(int v){\n int n = parse(v);\n check(n);\n return store(n,"a");\n}\n'
        other = 'int b(int j){\n int total = parse(j);\n check(total);\n return store(total,"a");\n}\n'
        body = "class A {\n" + first + other + "}"
        self.assertIn("改名", self.check(self.java, body))
        for diff in [other.replace('"a"', '"b"'), other.replace("store", "read")]:
            self.assertNotIn("改名", self.check(self.java, "class A {\n" + first + diff + "}"))

    def test_java_layers_and_queries_ignore_comments_and_text(self):
        content = ("class OrderController {\n void get() {\n for (int i: ids) {\n"
                   "    orderMapper.selectById(i);\n }\n }\n}\n")
        result = self.check(self.java, content)
        self.assertIn("跨层", result)
        self.assertIn("循环查询", result)
        self.assertIn("Order.java:4", result)
        for safe in ["orderService.get(i);", "orderMapper.toDto(i);", "// orderMapper.selectById(i);",
                     'log("orderMapper.selectById(i);");']:
            self.assertIn("复核提示 0", self.check(self.java, content.replace("orderMapper.selectById(i);", safe)))
        service = content.replace("Controller", "ServiceImpl")
        self.assertNotIn("跨层", self.check(self.java, service))
        self.assertIn("跨层", self.check(self.java, service.replace("orderMapper.selectById", "orderController.get")))

    def test_java_depth_and_closed_loop(self):
        body = ("class A { void get() { if(a){ for(Item i: rows){ if(c){ if(d){ work(); } } } }\n"
                "itemMapper.selectList(query); } }")
        result = self.check(self.java, body)
        self.assertIn("嵌套 4", result)
        self.assertNotIn("循环查询", result)

    def test_python_cursor(self):
        code = "def load(ids):\n    for key in ids:\n        cursor.execute(query, key)\n"
        self.assertIn("循环查询", self.check(self.py, code))
        self.assertNotIn("循环查询", self.check(self.py, code.replace("cursor", "plan")))
        self.assertNotIn("循环查询", self.check(self.py, code.replace("execute(query, key)", "fetchone()")))

    def test_checkstyle_report_is_scoped_and_private(self):
        report = self.root / "result.xml"
        self.java.write_text("class A { void Bad(){ work(88); } }\n")
        args = ["quality", "--checkstyle-report", str(report), str(self.java)]
        xml = ('<checkstyle><file name="' + str(self.java) + '"><error line="1" '
               'message="do-not-print" source="com.puppycrawl.tools.checkstyle.checks.coding.MagicNumberCheck"/>'
               '</file></checkstyle>')
        report.write_text(xml)
        status, out, err = run(*args)
        self.assertEqual(status, 0)
        self.assertIn("MagicNumber", out)
        self.assertNotIn("do-not-print", out + err)
        os.utime(report, (1, 1))
        self.assertEqual(run(*args)[0], 2)
        for invalid in ["<broken>", "<!DOCTYPE report>" + xml, xml.replace("Order.java", "Other.java")]:
            report.write_text(invalid)
            self.assertEqual(run(*args)[0], 2)

    def test_frontend_syntax_and_length(self):
        from rulehub.frontend import parser_path
        if not parser_path().is_file() or not shutil.which("node"):
            self.skipTest("未安装可选的 TypeScript 解析器")
        for ext in [".js", ".tsx", ".ts", ".jsx"]:
            f = self.root / ("demo" + ext)
            for size in [60, 61]:
                f.write_text("const render = (row) => {\n" + "  work(row);\n" * (size-2) + "};\n")
                self.assertEqual(run("quality", "--max-function-lines", "60", str(f))[0], int(size > 60))
            f.write_text("function broken( {")
            self.assertEqual(run("quality", str(f))[0], 2)
        ts = self.root / "sample.tsx"
        code = "class A {\n @decorator\n render(row: string) {\n" + "  work(row);\n"*57 + "  return <b>{row}</b>;\n }\n}\n"
        self.assertIn("1 个函数", self.check(ts, code))

    def test_missing_parser_is_not_a_pass(self):
        js = self.root / "app.js"
        js.write_text("process.exit(7)")
        with patch.dict(os.environ, RULEHUB_TYPESCRIPT=str(self.root / "missing")):
            self.assertEqual(run("quality", str(js))[0], 2)

    def test_private_values_never_echoed(self):
        cases = [".".join(["10", "34", "3", "9"]), "person@" + "domain.test", "139" + "12345678",
                 "auth " + "--password " + "demo-" + "fictional", "Authorization: " + "Bearer " + "fake" * 5,
                 "token=" + "fake" * 6, "psql " + "--password=" + "fixture-" * 2]
        for value in cases:
            with patch("sys.stdin", io.StringIO(value)):
                code, out, err = run("privacy", "--stdin")
                self.assertEqual(code, 1)
                self.assertNotIn(value, out + err)
                self.assertNotIn(value[-6:], out + err)
        for safe in ["curl --token $TOKEN", 'export PASSWORD="' + chr(36) + '{DB_PASS}"', "python3 -m unittest"]:
            with patch("sys.stdin", io.StringIO(safe)):
                self.assertEqual(run("privacy", "--stdin")[0], 0)

    def test_staged_reads_index_not_worktree(self):
        def git(*args):
            subprocess.run(["git", "-C", self.root, *args], capture_output=True, check=True)
        git("init", "-q")
        self.py.write_text("user@" + "domain.test\n")
        git("add", "--", self.py.name)
        self.py.write_text("safe\n")
        self.assertEqual(run("privacy", "--staged", str(self.root))[0], 1)
        git("add", "--", self.py.name)
        self.py.write_text("user@" + "domain.test\n")
        self.assertEqual(run("privacy", "--staged", str(self.root))[0], 0)
        self.py.write_bytes(b"test\x00data")
        git("add", "--", self.py.name)
        self.assertEqual(run("privacy", "--staged", str(self.root))[0], 2)

    def test_query_before_loop_and_counted_loop(self):
        sample = "class OrderService { void get() { %s } }"
        once = "for (Item item : itemMapper.selectList(query)) { use(item); }"
        many = "for (int i=0; i<max; i++) { itemMapper.selectById(i); }"
        self.assertNotIn("循环查询", self.check(self.java, sample % once))
        self.assertIn("循环查询", self.check(self.java, sample % many))
        self.assertIn("循环查询", self.check(self.java, sample % "for (int i : ids) dao.findById(i);"))

    def test_java_comments_and_strings_are_never_normalized_as_names(self):
        first = 'int a(int v){\n int n = parse(v);\n check(n);\n return store(n,"n");\n}\n'
        other = 'int b(int j){\n int total = parse(j);\n check(total);\n return store(total,"total");\n}\n'
        self.assertNotIn("改名", self.check(self.java, "class A {\n" + first + other + "}"))

    def test_private_command_protection_and_no_prefix(self):
        from hooks._secrets import scan, redact
        value = "synth" + "etic" + "sample"
        text = "task --token " + value
        self.assertNotIn(value, redact(text))
        hard, soft = scan("credential " + 'password = "' + value + '"')
        self.assertTrue(soft)
        self.assertNotIn(value[:4], str(soft))

    def test_frontend_never_executes_code_or_prints_source(self):
        from rulehub.frontend import parser_path
        if not parser_path().is_file() or not shutil.which("node"):
            self.skipTest("未安装可选的 TypeScript 解析器")
        js = self.root / "app.js"
        contents = "throw new Error('do-not-print');\nfunction f(){if(a){if(b){if(c){if(d){ok()}}}}}\n"
        output = self.check(js, contents)
        self.assertIn("嵌套 4", output)
        self.assertNotIn("do-not-print", output)
        ts = self.root / "arrow.ts"
        ts.write_text("const f = <T>\n  (arg: T) => {\n" + "  run();\n" * 58 + "};\n")
        self.assertEqual(run("quality", "--max-function-lines", "60", str(ts))[0], 1)

    def test_empty_or_ambiguous_privacy_input_fails(self):
        with patch("sys.stdin", io.StringIO("")):
            self.assertEqual(run("privacy", "--stdin")[0], 2)
        self.assertEqual(run("privacy", "--staged", str(self.root))[0], 2)

    def test_private_addresses_and_placeholders(self):
        from hooks._secrets import private_kinds
        for network in ["172.16", "172.31", "192.168"]:
            self.assertIn("内网地址", private_kinds(network + ".4.8"))
        for network in ["172.15", "172.32", "127.0", "192.167"]:
            self.assertNotIn("内网地址", private_kinds(network + ".4.8"))
        self.assertFalse(private_kinds("echo --token $API_KEY"))

    def test_diff_only_flags_changed_functions(self):
        def git(*args):
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git", "-C", self.root, *args], env=env, capture_output=True, check=True)
        git("init", "-q")
        loop = "def fetch(keys):\n    for key in keys:\n        cursor.execute(query, key)\n"
        self.py.write_text(loop + "\ndef clean():\n    return 1\n")
        git("add", "--", self.py.name)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "file")
        self.py.write_text(loop + "\ndef clean():\n    return 2\n")
        args = ("quality", "--changed", str(self.py))
        self.assertNotIn("循环查询", run(*args)[1])
        self.py.write_text(loop.replace("query,", "statement,"))
        git("add", "--", self.py.name)
        self.assertIn("循环查询", run(*args)[1])
