"""Tests for Continual Harness, multi-generation JSONL sessions, and unsupported inventory."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()


class HarnessAndSessionsTests(unittest.TestCase):
    def test_extracts_harness_sessions_and_filters_tool_stdout(self) -> None:
        from prime_importer.discovery import discover_prime_agent
        from prime_importer.parsers.harness import parse_harness_sources
        from prime_importer.parsers.sessions import parse_session_sources
        from prime_importer.parsers.unsupported import scan_unsupported_artifacts

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            disc = discover_prime_agent(source_dir=paths["agent_dir"], project_dirs=[paths["project_dir"]])

            h_entries, h_unsup, h_redacted, h_stats = parse_harness_sources(
                disc.global_harness_files,
                disc.global_refinement_logs,
                disc.local_harness_files,
                disc.local_refinement_logs,
            )
            s_entries, s_unsup, s_redacted, s_stats = parse_session_sources(disc.session_files)
            other_unsup = scan_unsupported_artifacts(
                settings_files=disc.settings_files,
                agents_md_files=disc.agents_md_files,
                cron_files=disc.cron_files,
                agent_dir=disc.agent_dir,
            )

            self.assertEqual(h_stats["global_harness_files"], 1)
            self.assertEqual(h_stats["local_harness_files"], 1)
            self.assertEqual(s_stats["total_sessions"], 4)
            self.assertEqual(s_stats["rlm_child"], 1)

            all_text = "\n".join(e.content for e in [*h_entries, *s_entries])
            self.assertIn("SQLite WAL mode", all_text)
            self.assertIn("port 5433", all_text)
            self.assertIn("OAuth PKCE flow", all_text)
            self.assertIn("Child confirmed all unit tests pass", all_text)
            self.assertIn("Legacy root session migrated CI", all_text)
            # Raw toolResult stdout must NEVER be imported
            self.assertNotIn("NOISY_RAW_STDOUT_DO_NOT_IMPORT", all_text)

            # User preference facts route to target="user"
            user_targets = [e for e in [*h_entries, *s_entries] if e.target == "user"]
            self.assertTrue(any("Alice" in e.content for e in user_targets))
            self.assertTrue(any("Neovim" in e.content for e in user_targets))

            # Unsupported inventory covers MCP, AGENTS.md, subagent, thread_goal, ts_extension, cron
            cats = {u.category for u in [*h_unsup, *s_unsup, *other_unsup]}
            self.assertTrue(
                {"mcp_server", "agents_md", "subagent", "thread_goal", "ts_extension", "schedule_heartbeat", "factory"}.issubset(cats)
            )


if __name__ == "__main__":
    unittest.main()
