"""同一变更在真实注册入口、结构复用和独立验收下应得到相同结论。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_entrypoints as installed
import test_rulehub as cli
from test_pipeline import PipelineBase
from rulehub import config, frontend, java_source, quality, preflight, verification
from rulehub.parse_receipt import Receipt


class Scope(PipelineBase):
    event = installed.WriteEntry.event

    def test_mixed_patch_keeps_java_checks(self):
        java = self.src("Mixed.java")
        cli.write(java, "class Mixed { void run() {} }")
        payload = ("*** Begin Patch\n*** Add File: page.ts\n+const count = 1\n"
                   f"*** Update File: {java}\n@@\n-class Mixed {{ void run() {{}} }}\n"
                   "+class Mixed { void run() { new Thread(); } }\n*** End Patch")
        result = self.event("PreToolUse", "apply_patch", {"command": payload})
        self.assertEqual(result["permissionDecision"], "deny")
        result = self.event("PostToolUse", "apply_patch", {"command": payload})
        self.assertIn("JavaDoc", result["additionalContext"])

    def test_mapper_formatting_and_semantic_changes(self):
        path = self.src("OrderMapper.xml")
        old = ('<mapper namespace="demo">\n  <select id="find">select id from t where label=\'a  b\''
               '<if test="active"> and active=1</if></select>\n</mapper>')
        cli.write(path, old)
        for changed in (old.replace('  <select', '     <select'), old.replace('  <select', '<!--note-->\n  <select'),
                        old.replace('id from', 'id\n    from')):
            self.assertEqual(self.event("PreToolUse", "Write", dict(file_path=path, content=changed)), {})
        for before, after in (("active=1", "active=0"), ("a  b", "a b"), ('test="active"', 'test="valid"'),
                              ('id="find"', 'id="load"'), ("demo", "other"), ("select id", "select distinct id")):
            result = self.event("PreToolUse", "Edit", dict(file_path=path, old_string=before, new_string=after))
            self.assertIn("标准", result["permissionDecisionReason"])
        special = old.replace("a  b", "<![CDATA[<!--a-->]]>")
        cli.write(path, special)
        result = self.event("PreToolUse", "Write", dict(file_path=path, content=special.replace("<!--a-->", "<!--b-->")))
        self.assertIn("标准", result["permissionDecisionReason"])

    def test_transaction_body_and_neighbor(self):
        path = self.src()
        original = ('class Account {\n@Transactional(rollbackFor={Exception.class})\n'
                    'void transfer() {\n if (ok) { debit(); }\n log("}");\n credit();\n}\nvoid other() { show(); }\n}')
        cli.write(path, original)
        for before, after in (("credit();", ""), ("debit()", "other()"), ("ok", "!ok"), ('"}"', '"{"')):
            change = dict(file_path=path, old_string=before, new_string=after)
            self.assertEqual(self.event("PreToolUse", "Edit", change)["permissionDecision"], "deny")
        for before, after in (("credit();", "/* } */ credit ( );"), ("show()", "display()")):
            change = dict(file_path=path, old_string=before, new_string=after)
            self.assertEqual(self.event("PreToolUse", "Edit", change), {})
        for body in ('  credit();\n+ audit();\n }', '- credit();\n+ cancel();', '+ audit();'):
            payload = f'*** Begin Patch\n*** Update File: {path}\n@@\n{body}\n*** End Patch'
            result = self.event("PreToolUse", "apply_patch", {"command":payload})
            self.assertEqual(result["permissionDecision"], "deny")
        cli.write(path, '@org.springframework.transaction.annotation.Transactional\nclass C { void save(){ commit(); } }')
        change = dict(file_path=path, old_string="commit()", new_string="rollback()")
        self.assertEqual(self.event("PreToolUse", "Edit", change)["permissionDecision"], "deny")


class Batch(unittest.TestCase):
    def test_one_config_per_event_and_fresh_next_event(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"settings.json"
            with patch.dict(os.environ, RULEHUB_CONFIG=str(path)):
                path.write_text('{"java_scope":["first"]}')
                with config.event_settings():
                    path.write_text('{"java_scope":["second"]}')
                    self.assertEqual(config.config()["java_scope"], ["first"])
                    self.assertEqual(config.config(strict=True)["java_scope"], ["second"])
                with config.event_settings():
                    self.assertEqual(config.config()["java_scope"], ["second"])
        with patch.object(verification, "project_root", side_effect=AssertionError):
            self.assertFalse(verification.is_test_file("src/main/java/ExampleTest.java"))

    def test_multilanguage_dedup_preserves_each_diagnostic(self):
        source = {Path(n+".py"): "def total():\n"+"    run()\n"*60 for n in ("a","b")}
        source.update({Path(n+".ts"): "function total(){\n"+"  run()\n"*60+"}" for n in ("a","b")})
        source[Path("unused.java")] = "not valid"
        with patch.object(quality, "python_functions", wraps=quality.python_functions) as py, \
                patch.object(frontend, "parse", wraps=frontend.parse) as web, \
                patch.object(java_source, "parse", side_effect=AssertionError("unrelated JVM")):
            violations = []
            with redirect_stdout(StringIO()):
                status = quality.inspect_sources(source, {Path("unused.java"):[]}, violations=violations)
            self.assertEqual((status,py.call_count,len(web.call_args.args[0])), (1,1,1))
            self.assertEqual({msg.split(":")[0] for msg in violations}, {"a.py","b.py","a.ts","b.ts"})

    def test_reuse_requires_same_session_content_parser_and_success(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,RULEHUB_CACHE=temp):
            sources = {Path("A.java"): "class PrivateType { void secretMethod(){ work(); } }"}
            with Receipt("s",publish=True) as receipt:
                expected = java_source.parse(sources, receipt=receipt)
            path, = (Path(temp)/"parse-v1").iterdir()
            for word in ("PrivateType", "secretMethod", "work"):
                self.assertNotIn(word, path.read_text())
            with patch.object(java_source,"run_batch",wraps=java_source.run_batch) as run:
                with Receipt("s",publish=True) as receipt:
                    self.assertEqual(java_source.parse(sources, receipt=receipt),expected)
                self.assertEqual(run.call_count,0)
                with Receipt("other") as receipt:
                    self.assertEqual(java_source.parse(sources, receipt=receipt),expected)
                with Receipt("s",publish=True) as receipt:
                    bad = {Path("bad.java"):"class X { invalid( }"}
                    with self.assertRaises(ValueError):
                        java_source.parse(bad, receipt=receipt)
                self.assertEqual(run.call_count,2)
                path.write_bytes(b"invalid")
                with Receipt("s") as receipt:
                    self.assertEqual(java_source.parse(sources,receipt=receipt),expected)
                self.assertEqual(run.call_count,3)
                self.assertFalse(path.exists())
                java_source.parse(sources)
                self.assertEqual(run.call_count,4)

    def test_common_checks_cover_unknown_extensions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", temp, *args], check=True, capture_output=True)
            git("init","-q")
            for ext in ("rs", "go", "swift", "cpp", "dart", "future"):
                src = root/("demo."+ext)
                src.write_text("<<<<<<< ours\nchange\n=======\nother\n>>>>>>> theirs\n")
                git("add",src.name)
                with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError,"合并标记"):
                    preflight.inspect(root,"--cached")
                src.write_text("clean\n")
                git("add",src.name)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(preflight.inspect(root,"--cached"),0)
            self.assertIn("6 个文件仅完成通用检查",output.getvalue())
