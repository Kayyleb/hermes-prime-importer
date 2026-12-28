"""Tests for incremental digest-based --sync, user-edit protection, and tar.gz backup/restore."""

from __future__ import annotations

import argparse
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()


class SyncAndRestoreTests(unittest.TestCase):
    def _args(self, **overrides) -> argparse.Namespace:
        defaults = {
            "source": None,
            "project": [],
            "dry_run": False,
            "yes": True,
            "overwrite": False,
            "sync": False,
            "show_content": False,
            "include_disabled": False,
            "include_python_skills": False,
            "no_backup": False,
            "list_backups": False,
            "restore": None,
            "json_output": True,
        }
        defaults.update(overrides)
        return argparse.Namespace(**defaults)

    def test_incremental_sync_and_backup_restore(self) -> None:
        from prime_importer.cli import handle_cli
        from prime_importer.storage import list_backups, load_sync_manifest, resolve_plugin_data_dir

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            hermes_home = paths["hermes_home"]
            hermes_home.mkdir(parents=True)
            # Pre-seed an existing MEMORY.md so backup captures it
            (hermes_home / "memories").mkdir(parents=True)
            (hermes_home / "memories" / "MEMORY.md").write_text("Pre-existing Hermes note\n", encoding="utf-8")

            # Initial import
            with redirect_stdout(io.StringIO()):
                rc = handle_cli(
                    self._args(source=str(paths["agent_dir"]), project=[str(paths["project_dir"])]),
                    hermes_home_override=hermes_home,
                )
            self.assertEqual(rc, 0)

            data_dir = resolve_plugin_data_dir(hermes_home)
            manifest = load_sync_manifest(data_dir)
            self.assertEqual(len(manifest["sources"]), 1)
            backups = list_backups(data_dir)
            self.assertEqual(len(backups), 1)

            # Immediate --sync should be a no-op
            with redirect_stdout(io.StringIO()):
                rc_sync1 = handle_cli(self._args(sync=True), hermes_home_override=hermes_home)
            self.assertEqual(rc_sync1, 0)

            # User edits imported skill locally -> sync must NOT clobber it without --overwrite
            dest_skill = hermes_home / "skills" / "prime-imports" / "deploy-checklist" / "SKILL.md"
            dest_skill.write_text(dest_skill.read_text(encoding="utf-8") + "\n# User edit\n", encoding="utf-8")

            # Modify source project skill -> sync updates unmodified skill, skips user-edited skill
            src_proj_skill = paths["project_dir"] / ".prime" / "agent" / "skills" / "repo-tests" / "SKILL.md"
            src_proj_skill.write_text(
                "---\nname: repo-tests\ndescription: Run repo test suite.\n---\nRun pytest -v.\n",
                encoding="utf-8",
            )
            src_global_skill = paths["agent_dir"] / "skills" / "deploy-checklist" / "SKILL.md"
            src_global_skill.write_text(
                src_global_skill.read_text(encoding="utf-8") + "\n- Added upstream step\n",
                encoding="utf-8",
            )

            with redirect_stdout(io.StringIO()):
                rc_sync2 = handle_cli(self._args(sync=True), hermes_home_override=hermes_home)
            self.assertEqual(rc_sync2, 0)
            self.assertIn("# User edit", dest_skill.read_text(encoding="utf-8"))
            self.assertIn("Run pytest -v.", (hermes_home / "skills" / "prime-imports" / "repo-tests" / "SKILL.md").read_text(encoding="utf-8"))

            # Restore from initial backup -> MEMORY.md returns to original content
            with redirect_stdout(io.StringIO()):
                rc_restore = handle_cli(self._args(restore=str(backups[0])), hermes_home_override=hermes_home)
            self.assertEqual(rc_restore, 0)
            self.assertEqual(
                (hermes_home / "memories" / "MEMORY.md").read_text(encoding="utf-8"),
                "Pre-existing Hermes note\n",
            )


if __name__ == "__main__":
    unittest.main()
