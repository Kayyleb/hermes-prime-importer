"""Tests for multi-generation Prime Agent discovery."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()


class DiscoveryTests(unittest.TestCase):
    def test_discovers_all_session_generations_and_skills(self) -> None:
        from prime_importer.discovery import discover_prime_agent

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            res = discover_prime_agent(
                source_dir=paths["agent_dir"],
                project_dirs=[paths["project_dir"]],
            )

            self.assertEqual(res.agent_dir, paths["agent_dir"].resolve())
            self.assertEqual(len(res.project_roots), 1)

            skill_scopes = {scope for scope, _ in res.skill_dirs}
            self.assertEqual(skill_scopes, {"global", "project", "agents"})

            gens = {gen for gen, _ in res.session_files}
            self.assertEqual(gens, {"gen1_root", "gen2_cwd_subdir", "gen3_flat", "rlm_child"})

            # Non-session telemetry.jsonl must not be treated as a session
            session_names = {p.name for _, p in res.session_files}
            self.assertNotIn("telemetry.jsonl", session_names)

            # Credential files are flagged as excluded without reading
            excluded_names = {p.name for p in res.excluded_secret_files}
            self.assertTrue({"auth.json", "models.json", ".env"}.issubset(excluded_names))

            # Global + local harness files discovered
            self.assertEqual(len(res.global_harness_files), 1)
            self.assertEqual(len(res.local_harness_files), 1)

    def test_missing_source_returns_empty_result(self) -> None:
        from prime_importer.discovery import discover_prime_agent

        with TemporaryDirectory() as tmp:
            res = discover_prime_agent(source_dir=Path(tmp) / "does-not-exist")
            self.assertIsNone(res.agent_dir)
            self.assertEqual(res.session_files, [])
            self.assertEqual(res.skill_dirs, [])


if __name__ == "__main__":
    unittest.main()
