"""使用真实 quality 和写前检查，验证同一段代码不同写法的结果。"""
from pathlib import Path
import json
import re
import tempfile
import unittest

import test_rulehub as cli


class JavaBoundaries(cli.HookRunner, unittest.TestCase):
    pre = cli.PreWriteGuardTests.pre

    def test_method_and_enum_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"Op.java"
            for constant in ("FAST", "FAST(1)", "FAST(make(1))"):
                for size in (60, 61):
                    body = "        @Override\n        public void run() {\n"+"            work();\n"*(size-2)+"        }\n"
                    path.write_text("enum Op {\n    "+constant+" {\n"+body+"    };\n    abstract void run();\n}\n")
                    with self.subTest(constant=constant, size=size):
                        code, out, err = cli.run("quality", str(path))
                        self.assertEqual(code, int(size > 60), err)
                        self.assertIn("1 个函数", out)
                        if size > 60:
                            self.assertIn("run 共 61 行", out)
                        result = self.call("java_guard.py", {"hook_event_name":"PostToolUse",
                                           "tool_input":{"file_path":str(path)}})
                        self.assertEqual("超过 60 行" in result, size > 60)

    def test_structured_loop_boundaries(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"Service.java"
            statements = [
                "do { result.add(mapper.selectById(id)); } while (more());",
                "do { mapper.updateStatus(id); } while (mapper.countAll()>0);",
                "for (int i:ids) result.add(mapper.selectById(i));",
                "for (int i:ids) if (valid(i)) mapper.selectById(i);",
                "for (int i:mapper.selectIds()) use(i);",
                "do { use(id); } while (more()); mapper.selectById(id);",
                "while (more()) { mapper.updateDto(id); }",
            ]
            methods = [f"void read{i}() {{ {s} }}" for i, s in enumerate(statements)]
            path.write_text("class Service {\n"+"\n".join(methods)+"\n}")
            code, out, err = cli.run("quality", str(path))
            self.assertEqual(code, 0, err)
            self.assertEqual(out.count("循环查询"), 4, out)
            self.assertEqual(out.count("循环写入"), 1, out)

    def test_xml_tokens_and_comments(self):
        for sql in ("select id, t.* from orders t", "select id, * from orders",
                    "select\n * from orders", "SELECT\n o.* FROM orders o", "where\n 1 = 1",
                    "SeLeCt <!-- fields -->\n * FROM orders", "select <![CDATA[ * ]]> from orders",
                    "select /*fields*/ * from orders", "select &#42; from orders", "select id from orders where id=\u0024{id}"):
            with self.subTest(sql=sql):
                result = self.pre("/p/OrderMapper.xml", content="<mapper><select>"+sql+"</select></mapper>")
                self.assertTrue(result and result["permissionDecision"] == "deny")
        for text in ("<!-- SELECT * FROM orders -->", "select id from orders /* where 1=1 */",
                     "SELECT 'select * from demo' AS message", "select count(*) from orders",
                     "select id from orders -- where 1=1\nwhere id = #{id}", "<!--\n where 1=1\n-->"):
            self.assertIsNone(self.pre("/p/OrderMapper.xml", content="<mapper><select>"+text+"</select></mapper>"), text)

    def test_java_text_and_comments(self):
        for text in ('String message = "new Thread()";', 'String code = "@Select";',
                     'int a = 2; // throw new RuntimeException()', 'String message = "catch (E e) {}";'):
            self.assertIsNone(self.pre("/p/A.java", content=text))
        for text in ('/* explanation */ new Thread(job);', 'throw new\n RuntimeException();',
                     'log.info("status " + status);', 'catch (Exception e) { /* ignored */ }'):
            self.assertIsNotNone(self.pre("/p/A.java", content=text))

    def test_unicode_positions_and_incomplete_parse(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"Sample.java"
            header = 'class Sample { String label = "🌳";\n    @Outer(value = @Middle(inner = @Inner(1)))\n    public void run() {\n'
            path.write_text(header+"        use();\n"*59+"    }\n}\n")
            status, out, _ = cli.run("quality", str(path))
            self.assertEqual(status, 1)
            self.assertIn(":3: run 共 61 行", out)
            path.write_text("class Sample { void run( { } }")
            self.assertEqual(cli.run("quality", str(path))[0], 2)

    def test_xml_attributes_and_text_boundaries(self):
        sigil = chr(36) + "{value}"
        for content in (f'<select><bind name="k" value="{sigil}"/></select>', "select '" + sigil + "'"):
            self.assertIsNotNone(self.pre("/p/OrderMapper.xml", content=content))
        for content in ("select count(*) from t where 1=10", "select id from t where 1=1.2",
                        "<select>select id</select><select>* from t</select>", "<!-- from " + sigil + " -->"):
            self.assertIsNone(self.pre("/p/OrderMapper.xml", content=content))

    def test_local_includes_nested_and_cycles(self):
        prefix = '<mapper namespace="demo"><select>select id, <include refid="demo.cols"/> from orders t</select>'
        sql = prefix + '<sql id="cols"><include refid="inner"/></sql><sql id="inner">t.*</sql></mapper>'
        self.assertIsNotNone(self.pre("/p/OrderMapper.xml", content=sql))
        for value in ("count(*)", "qty * price", '<include refid="cols"/>'):
            self.assertIsNone(self.pre("/p/OrderMapper.xml", content=sql.replace("t.*", value)))

    def test_documentation_uses_declarations_not_indentation(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"Item.java"
            target.write_text("interface API { int read(); }\nclass Item {\n"
                              "  Item() {}\n        public int get() { return 0; }\n"
                              "  /** 返回数量 */ public int count() { return 0; }\n}")
            out = self.call("java_guard.py",dict(hook_event_name="PostToolUse",tool_input=dict(file_path=str(target))))
            self.assertEqual(out.count("方法缺 JavaDoc"), 3, out)
        self.assertIsNotNone(self.pre("/p/Item.java", content='@org.apache.ibatis.annotations.Select("query")'))

    def test_invalid_file_does_not_hide_valid_sibling(self):
        from rulehub import java_source
        sources = {Path("Bad.java"): "class Bad { void bad( }", Path("Good.java"): "class Good { void ok() {} }"}
        errors = []
        found = java_source.parse(sources, errors=errors)
        self.assertEqual(set(found), {Path("Good.java")})
        self.assertIn("Bad.java", errors[0])

    def test_registered_event_matchers_include_codex_patches(self):
        hooks = Path(self.HOOKS)
        manifest = json.loads((hooks/"hooks.json").read_text())["hooks"]
        for event in ("PreToolUse", "PostToolUse"):
            for name in ("apply_patch", "Edit", "Write", "MultiEdit"):
                self.assertTrue(any(re.fullmatch(group["matcher"], name) for group in manifest[event]))
        patch = "*** Begin Patch\n*** Add File: OrderMapper.xml\n+SELECT\n+ * FROM orders\n*** End Patch"
        for inp in ({"command":patch}, {"patch":patch}, patch):
            data = {"hook_event_name":"PreToolUse", "tool_name":"apply_patch", "tool_input":inp}
            self.assertIn("deny", self.call("java_guard.py", data))

    def test_java_missing_parser_is_not_a_pass(self):
        from unittest.mock import patch
        import os
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"Orders.java"
            path.write_text("class Orders { void run() {} }")
            with patch.dict(os.environ, RULEHUB_JAVA=str(Path(temp)/"missing")):
                self.assertEqual(cli.run("quality", str(path))[0], 2)
                result = self.call("java_guard.py", {"hook_event_name":"PostToolUse",
                                   "tool_input":{"file_path":str(path)}})
                self.assertIn("未完整核验", result)
