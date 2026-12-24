"""Tests for verbatim Markdown skill preservation, Python-backed skill detection, and disabled flags."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()


class SkillsPreservationTests(unittest.TestCase):
    def test_verbatim_markdown_body_and_warnings(self) -> None:
        from prime_importer.discovery import discover_prime_agent
        from prime_importer.parsers.skills import parse_skills
        from prime_importer.storage import apply_skill_plan

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            disc = discover_prime_agent(source_dir=paths["agent_dir"], project_dirs=[paths["project_dir"]])
            dest_root = paths["hermes_home"] / "skills" / "prime-imports"

            plans, warnings = parse_skills(disc.skill_dirs, dest_root)
            by_name = {p.name: p for p in plans}

            # Plain Markdown skill is ready to import and preserves body verbatim
            deploy = by_name["deploy-checklist"]
            self.assertEqual(deploy.status, "pending")
            self.assertFalse(deploy.is_python_backed)
            self.assertTrue(any(">60" in w or "60 chars" in w for w in deploy.frontmatter_warnings))

            apply_skill_plan(deploy)
            written = (dest_root / "deploy-checklist" / "SKILL.md").read_text(encoding="utf-8")
            original = (paths["agent_dir"] / "skills" / "deploy-checklist" / "SKILL.md").read_text(encoding="utf-8")
            self.assertEqual(written, original)
            self.assertTrue((dest_root / "deploy-checklist" / "references" / "rollback.md").is_file())

            # Disabled skill is skipped by default
            self.assertEqual(by_name["retired-helper"].status, "skipped")
            self.assertTrue(by_name["retired-helper"].disable_model_invocation)

            # Python-backed skill is blocked by default
            py_skill = by_name["kernel-analyzer"]
            self.assertTrue(py_skill.is_python_backed)
            self.assertEqual(py_skill.status, "blocked")
            self.assertTrue(any("pyproject.toml" in m for m in py_skill.python_markers))

            # Project & .agents/skills are also parsed
            self.assertEqual(by_name["repo-tests"].status, "pending")
            self.assertEqual(by_name["shared-lint"].status, "pending")

    def test_include_disabled_and_include_python_flags(self) -> None:
        from prime_importer.discovery import discover_prime_agent
        from prime_importer.parsers.skills import parse_skills

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            disc = discover_prime_agent(source_dir=paths["agent_dir"])
            dest_root = paths["hermes_home"] / "skills" / "prime-imports"

            plans, _ = parse_skills(
                disc.skill_dirs,
                dest_root,
                include_disabled=True,
                include_python_skills=True,
            )
            by_name = {p.name: p for p in plans}
            self.assertEqual(by_name["retired-helper"].status, "pending")
            self.assertEqual(by_name["kernel-analyzer"].status, "pending")
            self.assertTrue(
                any("not available in Hermes" in w for w in by_name["kernel-analyzer"].frontmatter_warnings)
            )


if __name__ == "__main__":
    unittest.main()
