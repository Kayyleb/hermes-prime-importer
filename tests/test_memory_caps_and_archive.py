"""Tests for §-delimited memory merge, 2200/1375 char caps, 80% warning threshold, and overflow archive."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package

pkg = load_plugin_package()


class MemoryCapsAndArchiveTests(unittest.TestCase):
    def test_memory_caps_warning_threshold_and_overflow_archive(self) -> None:
        from prime_importer.mapper import ENTRY_DELIMITER, dedupe_and_rank_memories, plan_memory_merge
        from prime_importer.models import MemoryEntry
        from prime_importer.storage import (
            apply_memory_merge,
            read_memory_entries,
            read_memory_limits,
            write_overflow_archive,
        )

        with TemporaryDirectory() as tmp:
            hermes_home = Path(tmp) / ".hermes"
            data_dir = hermes_home / "plugin-data" / "prime-importer"
            (hermes_home / "memories").mkdir(parents=True)
            data_dir.mkdir(parents=True)

            # Default caps: 2200 / 1375
            mem_cap, user_cap = read_memory_limits(hermes_home)
            self.assertEqual((mem_cap, user_cap), (2200, 1375))

            # Pre-seed existing MEMORY.md with one entry
            mem_path = hermes_home / "memories" / "MEMORY.md"
            mem_path.write_text("Existing memory note", encoding="utf-8")

            candidates = [
                MemoryEntry(
                    target="memory",
                    content="Existing memory note",  # duplicate -> skipped
                    source_kind="harness_memory",
                    source_path="/tmp/h.json",
                    score=0.95,
                    entry_hash="dup",
                ),
                MemoryEntry(
                    target="memory",
                    content="High priority global note: " + ("A" * 1800),
                    source_kind="harness_memory",
                    source_path="/tmp/h.json",
                    score=0.99,
                    entry_hash="h1",
                ),
                MemoryEntry(
                    target="memory",
                    content="Overflow session note: " + ("B" * 600),
                    source_kind="session_compaction",
                    source_path="/tmp/s.jsonl",
                    score=0.60,
                    entry_hash="s1",
                ),
                MemoryEntry(
                    target="user",
                    content="User profile note: " + ("U" * 1150),
                    source_kind="session_user_fact",
                    source_path="/tmp/s.jsonl",
                    score=0.80,
                    entry_hash="u1",
                ),
            ]

            ranked = dedupe_and_rank_memories(candidates)
            mem_plan = plan_memory_merge(
                target="memory",
                destination=mem_path,
                existing_entries=read_memory_entries(mem_path),
                incoming_entries=ranked,
                cap=mem_cap,
            )
            user_path = hermes_home / "memories" / "USER.md"
            user_plan = plan_memory_merge(
                target="user",
                destination=user_path,
                existing_entries=[],
                incoming_entries=ranked,
                cap=user_cap,
            )

            # Duplicate detected, 1 added within cap, 1 overflowed
            self.assertEqual(mem_plan.duplicate_count, 1)
            self.assertEqual(len(mem_plan.added_entries), 1)
            self.assertEqual(len(mem_plan.overflow_entries), 1)
            self.assertLessEqual(mem_plan.final_chars, 2200)
            # Both exceed 80% warning threshold (1760 / 1100)
            self.assertTrue(mem_plan.near_cap_warning)
            self.assertTrue(user_plan.near_cap_warning)

            apply_memory_merge(mem_plan)
            apply_memory_merge(user_plan)

            written_mem = mem_path.read_text(encoding="utf-8")
            self.assertIn(ENTRY_DELIMITER, written_mem)
            self.assertLessEqual(len(written_mem.strip()), 2200)

            arch = write_overflow_archive(data_dir, mem_plan.overflow_entries, user_plan.overflow_entries)
            self.assertIsNotNone(arch)
            self.assertTrue(arch.is_file())
            self.assertIn("Overflow session note", arch.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
