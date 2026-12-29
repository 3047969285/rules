import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_rulehub import Base, run, write  # noqa: E402
from rulehub.model import load_rules  # noqa: E402
from rulehub import targets  # noqa: E402


class PackageTests(Base):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.tmp.name, "install-packages")

    def package(self, *flags):
        return run("--source", self.src, "package", self.out, *flags)

    def test_platforms_share_rendering_and_match_live_sync(self):
        project = Path(self.tmp.name)/"project"
        project.mkdir()
        self.assertEqual(self.sync("--project", str(project))[0], 0)
        with patch.object(targets, "render_codex", wraps=targets.render_codex) as render:
            self.assertEqual(self.package()[0], 0)
            self.assertEqual(render.call_count, 1)
        for platform in ("Mac", "Windows"):
            for folder in ("codex", "Claude", "cursor"):
                base = Path(self.out)/platform/folder
                for file in base.rglob("*"):
                    if not file.is_file() or file.name == "INSTALL.md":
                        continue
                    rel = file.relative_to(base)
                    home = project if folder == "cursor" and rel.parts[0] == "rules" else Path(self.home)
                    dest = home/("."+folder.lower())/rel
                    if file.name == "AGENTS.rulehub.md":
                        self.assertIn(file.read_text().strip(), (dest.parent/"AGENTS.md").read_text())
                    else:
                        self.assertEqual(file.read_bytes(), dest.read_bytes(), str(rel))

    def test_generates_six_tool_packages_and_checks_them(self):
        code, out, err = self.package()
        self.assertEqual(code, 0, err)
        self.assertIn("已生成", out)
        expected = {
            "Mac/codex/AGENTS.rulehub.md",
            "Mac/codex/skills/rs-java-scoped/SKILL.md",
            "Mac/codex/agents/rule-reviewer.toml",
            "Mac/Claude/rules/rs-core-always.md",
            "Mac/Claude/skills/rs-on-demand/SKILL.md",
            "Mac/cursor/rules/rs-java-scoped.mdc",
            "Mac/cursor/rulehub/user-rules-paste.txt",
            "Mac/cursor/agents/rule-reviewer.md",
            "Windows/codex/AGENTS.rulehub.md",
            "Windows/Claude/rules/rs-core-always.md",
            "Windows/cursor/rules/rs-java-scoped.mdc",
        }
        for rel in expected:
            self.assertTrue(os.path.isfile(os.path.join(self.out, rel)), rel)
        self.assertIn("%USERPROFILE%", self.read("Windows/codex/INSTALL.md"))
        self.assertIn("~/.codex/", self.read("Mac/codex/INSTALL.md"))
        self.assertEqual(self.package("--check")[0], 0)

    def test_packages_are_idempotent_and_source_is_unchanged(self):
        original = self.read_source("a/core-always.mdc")
        self.assertEqual(self.package()[0], 0)
        before = self.read("Mac/codex/skills/rs-java-scoped/SKILL.md")
        code, out, err = self.package()
        self.assertEqual(code, 0, err)
        self.assertIn("0 个文件", out)
        self.assertEqual(self.read("Mac/codex/skills/rs-java-scoped/SKILL.md"), before)
        self.assertEqual(self.read_source("a/core-always.mdc"), original)

    def test_dry_run_and_check_do_not_write(self):
        code, out, err = self.package("--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("将生成", out)
        self.assertFalse(os.path.exists(self.out))
        code, out, _ = self.package("--check")
        self.assertEqual(code, 1)
        self.assertIn("缺失", out)
        self.assertFalse(os.path.exists(self.out))

    def test_foreign_output_is_preserved_and_rejected(self):
        write(os.path.join(self.out, "keep.txt"), "user data\n")
        code, _, err = self.package()
        self.assertEqual(code, 2)
        self.assertIn("拒绝覆盖", err)
        self.assertEqual(self.read("keep.txt"), "user data\n")

    def test_rebuild_removes_stale_generated_files(self):
        self.assertEqual(self.package()[0], 0)
        stale = os.path.join(self.out, "Mac", "Claude", "skills", "rs-on-demand", "SKILL.md")
        self.assertTrue(os.path.isfile(stale))
        os.remove(os.path.join(self.src, "c", "on-demand.mdc"))
        self.assertEqual(self.package()[0], 0)
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(self.package("--check")[0], 0)

    def test_each_rule_is_available_in_its_own_scope_without_hooks(self):
        source = Path(__file__).resolve().parents[1] / "rules-source"
        rules, issues = load_rules(source)
        self.assertFalse(issues)
        self.assertTrue(next(r for r in rules if r.id == "prompt-optimize").always)
        code, _, err = run("--source", str(source), "package", self.out)
        self.assertEqual(code, 0, err)
        for platform in ("Mac", "Windows"):
            for rule in rules:
                name = targets.sid(rule)
                entry = ("codex/AGENTS.rulehub.md", f"Claude/rules/{name}.md",
                         "cursor/rulehub/user-rules-paste.txt")
                skill = f"skills/{name}/SKILL.md"
                detail = ("codex/" + targets.codex_path(name), f"Claude/{skill}" if rule.kind == "ondemand" else entry[1],
                          f"cursor/rules/{name}.mdc")
                with self.subTest(platform=platform, rule=rule.id):
                    for path in entry if rule.always else detail:
                        self.assertEqual(self.read(platform, path).count(rule.body.strip()), 1, path)
                    if not rule.always:
                        for path in (entry[0], entry[2]):
                            self.assertNotIn(rule.body.strip(), self.read(platform, path), path)
            paste = next((source/"extra").glob("USER-RULES-*.txt"))
            self.assertEqual(paste.read_text(), self.read(platform, "cursor/rulehub/user-rules-paste.txt"))

    def test_game_design_is_discoverable_but_not_always_loaded(self):
        source = Path(__file__).resolve().parents[1] / "rules-source"
        rules, issues = load_rules(source)
        self.assertFalse(issues)
        games = [rule for rule in rules if rule.id == "game-design"]
        self.assertEqual([rule.kind for rule in games], ["ondemand"])
        for term in ("人物", "对白", "后果", "可玩", "起点和保留项", "空场景重导"):
            self.assertIn(term, games[0].body)
        code, _, err = run("--source", str(source), "package", self.out)
        self.assertEqual(code, 0, err)
        routes = {
            "codex": ("AGENTS.rulehub.md", "skills/rs-game-design/SKILL.md"),
            "Claude": ("rules/rs-00-core-digest.md", "skills/rs-game-design/SKILL.md"),
            "cursor": ("rulehub/user-rules-paste.txt", "rules/rs-game-design.mdc"),
        }
        for platform in ("Mac", "Windows"):
            for client, (entry, detail) in routes.items():
                with self.subTest(platform=platform, client=client):
                    guide = self.read(platform, client, entry)
                    index = ("rules/rs-00-rule-index.mdc" if client == "cursor" else
                             "skills/rs-00-rule-index/SKILL.md")
                    self.assertIn("00-rule-index", guide)
                    self.assertIn("game-design", self.read(platform, client, index))
                    self.assertNotIn("开放式创作默认大改", games[0].body)
                    self.assertNotIn("可以推倒重写", games[0].body)
                    self.assertIn("game-reference-modeling", self.read(platform, client, detail))
                    self.assertIn("同角度渲染", games[0].body)
                    self.assertIn("相同零件共享网格", games[0].body)
                    self.assertIn("空场景重导", games[0].body)
                    self.assertNotIn(games[0].body, guide)
                    self.assertIn(games[0].body, self.read(platform, client, detail))

    def test_source_errors_leave_existing_package_untouched(self):
        self.assertEqual(self.package()[0], 0)
        before = self.read("Windows/Claude/rules/rs-core-always.md")
        write(os.path.join(self.src, "bad.mdc"), "missing frontmatter\n")
        code, _, _ = self.package()
        self.assertEqual(code, 2)
        self.assertEqual(self.read("Windows/Claude/rules/rs-core-always.md"), before)

    def test_package_cannot_be_nested_in_or_replace_the_source(self):
        code, _, err = run("--source", self.src, "package", self.src)
        self.assertEqual(code, 2)
        self.assertIn("规则源目录之外", err)
        nested = os.path.join(self.src, "packages")
        code, _, err = run("--source", self.src, "package", nested)
        self.assertEqual(code, 2)
        self.assertIn("规则源目录之外", err)

    def read(self, *parts):
        with open(os.path.join(self.out, *parts), encoding="utf-8") as f:
            return f.read()

    def read_source(self, *parts):
        with open(os.path.join(self.src, *parts), encoding="utf-8") as f:
            return f.read()


if __name__ == "__main__":
    unittest.main()
