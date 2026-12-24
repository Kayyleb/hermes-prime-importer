"""Integration tests: plugin registration, CLI dry-run vs apply, and Hermes validator checks."""

from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import REPO_ROOT, load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()


class _FakeCtx:
    def __init__(self) -> None:
        self.commands: list[dict] = []

    def register_cli_command(self, name: str, help: str, setup_fn, handler_fn=None, description: str = ""):
        self.commands.append(
            {
                "name": name,
                "help": help,
                "description": description,
                "setup_fn": setup_fn,
                "handler_fn": handler_fn,
            }
        )


class PluginIntegrationTests(unittest.TestCase):
    def test_register_exposes_import_prime_and_lazy_loads(self) -> None:
        ctx = _FakeCtx()
        pkg.register(ctx)
        self.assertEqual(len(ctx.commands), 1)
        cmd = ctx.commands[0]
        self.assertEqual(cmd["name"], "import-prime")

        parser = argparse.ArgumentParser(prog="hermes")
        sub = parser.add_subparsers(dest="cmd")
        cmd_parser = sub.add_parser(cmd["name"], help=cmd["help"])
        cmd["setup_fn"](cmd_parser)
        parsed = parser.parse_args(["import-prime", "--dry-run", "--json"])
        self.assertTrue(parsed.dry_run)
        self.assertTrue(parsed.json_output)

    def test_end_to_end_dry_run_is_non_destructive_then_apply(self) -> None:
        from prime_importer.cli import handle_cli

        with TemporaryDirectory() as tmp:
            paths = build_synthetic_prime_tree(Path(tmp))
            hermes_home = paths["hermes_home"]
            hermes_home.mkdir(parents=True)

            parser = argparse.ArgumentParser()
            from prime_importer.cli import setup_cli

            setup_cli(parser)

            # Dry run
            buf = io.StringIO()
            args_dry = parser.parse_args(
                ["--source", str(paths["agent_dir"]), "--project", str(paths["project_dir"]), "--dry-run", "--json"]
            )
            with redirect_stdout(buf):
                rc = handle_cli(args_dry, hermes_home_override=hermes_home)
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["dry_run"])
            self.assertGreater(payload["summary"]["skills_would_import"], 0)
            self.assertFalse((hermes_home / "memories" / "MEMORY.md").exists())
            self.assertFalse((hermes_home / "skills" / "prime-imports").exists())

            # Real apply
            buf2 = io.StringIO()
            args_apply = parser.parse_args(
                ["--source", str(paths["agent_dir"]), "--project", str(paths["project_dir"]), "--yes", "--json"]
            )
            with redirect_stdout(buf2):
                rc2 = handle_cli(args_apply, hermes_home_override=hermes_home)
            self.assertEqual(rc2, 0)
            applied = json.loads(buf2.getvalue())
            self.assertFalse(applied["dry_run"])
            self.assertGreaterEqual(applied["summary"]["skills_imported"], 3)
            self.assertTrue((hermes_home / "memories" / "MEMORY.md").is_file())
            self.assertTrue((hermes_home / "memories" / "USER.md").is_file())
            self.assertTrue((hermes_home / "plugin-data" / "prime-importer" / "import-sync.json").is_file())

    def test_hermes_upstream_validator_if_available(self) -> None:
        upstream_hermes = Path("/tmp/upstream-check/hermes-agent")
        if not upstream_hermes.is_dir():
            self.skipTest("upstream hermes-agent checkout not present")
        sys.path.insert(0, str(upstream_hermes))
        try:
            from hermes_cli.plugin_validate import validate_plugin_dir
        except Exception as exc:
            self.skipTest(f"could not import hermes_cli.plugin_validate: {exc}")
        finally:
            if str(upstream_hermes) in sys.path:
                sys.path.remove(str(upstream_hermes))

        sys.path.insert(0, str(upstream_hermes))
        try:
            report = validate_plugin_dir(REPO_ROOT)
            self.assertTrue(report.ok, f"Validation failed: {report.failures}")
            self.assertEqual(report.warnings, [], f"Unexpected warnings: {report.warnings}")
        finally:
            sys.path.remove(str(upstream_hermes))


if __name__ == "__main__":
    unittest.main()
