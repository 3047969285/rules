import os
from pathlib import Path
import unittest
from dataclasses import replace
from unittest.mock import patch
from rulehub import targets, lean
from rulehub.model import load_rules
from rulehub.package import build_files
from rulehub.config import DEFAULT_REVIEWERS


class LeanTests(unittest.TestCase):
    def setUp(self):
        self.rules, _ = load_rules(str(Path(__file__).resolve().parents[1] / "rules-source"))

    def test_opt_in_and_rollback(self):
        with patch.dict(os.environ, RULEHUB_PROFILE="full"):
            before = build_files(self.rules, DEFAULT_REVIEWERS)
            with patch.dict(os.environ, RULEHUB_PROFILE="lean"):
                after = build_files(self.rules, DEFAULT_REVIEWERS)
                self.assertEqual(set(before), set(after))
                for key in before:
                    if "security-confidentiality" in key or ("rs-java-" in key and "java-08-" not in key and "java-12-" not in key):
                        self.assertEqual(before[key], after[key])
                for prefix in ("Windows", "Mac"):
                    for name in ("codex/AGENTS.rulehub.md", "cursor/rulehub/user-rules-paste.txt", "Claude/rules/rs-prompt-optimize.md"):
                        key = prefix + "/" + name
                        self.assertLess(len(after[key]), len(before[key]))
                self.assertNotIn("至少 4 套", after["Mac/Claude/rules/rs-java-08-workflow.md"])
            self.assertEqual(before, build_files(self.rules, DEFAULT_REVIEWERS))

    def test_unreviewed_edits_survive(self):
        with patch.dict(os.environ, RULEHUB_PROFILE="lean"):
            changed = [replace(r, body=r.body + "新增条款") for r in self.rules]
            self.assertEqual(changed, lean.project(changed))
            self.assertIn("新增条款", targets.agents_block(changed))
