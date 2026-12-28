"""Regression tests for the catalog review: restore scope, links, file protection, metadata, sync apply."""

from __future__ import annotations

import argparse
import io
import json
import os
import stat
import tarfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tests._loader import load_plugin_package
from tests.fixtures.prime_tree import build_synthetic_prime_tree

pkg = load_plugin_package()

MARKER = ".prime-importer-backup.json"
SECRET = "DEMO_SECRET_AUTH"
FAKE_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0"


def cli_args(**overrides) -> argparse.Namespace:
    from prime_importer.cli import setup_cli

    parser = argparse.ArgumentParser()
    setup_cli(parser)
    args = parser.parse_args([])
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


class TreeCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        paths = build_synthetic_prime_tree(self.base)
        self.agent = paths["agent_dir"]
        self.project = paths["project_dir"]
        self.home = paths["hermes_home"]
        (self.home / "memories").mkdir(parents=True)
        self.imports = self.home / "skills" / "prime-imports"
        self.data = self.home / "plugin-data" / "prime-importer"

    def run_cli(self, *, tty: bool = False, answer: str = "", **overrides) -> tuple[int, str]:
        from prime_importer.cli import handle_cli

        out = io.StringIO()
        with redirect_stdout(out), mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", return_value=answer):
            stdin.isatty.return_value = tty
            rc = handle_cli(cli_args(**overrides), hermes_home_override=self.home)
        return rc, out.getvalue()

    def do_import(self, **overrides) -> tuple[int, str]:
        return self.run_cli(source=str(self.agent), yes=True, **overrides)

    def snapshot(self) -> dict[str, bytes]:
        return {
            str(p.relative_to(self.home)): p.read_bytes()
            for p in sorted(self.home.rglob("*"))
            if p.is_file() and not p.is_symlink()
        }

    def make_archive(self, members: dict[str, bytes], *, marker: bool = True, extra=()) -> Path:
        path = self.base / "crafted.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            for info in extra:
                tar.addfile(info)
            if marker:
                info = tarfile.TarInfo(MARKER)
                info.size = 2
                tar.addfile(info, io.BytesIO(b"{}"))
        return path


class RestoreScopeTests(TreeCase):
    def assert_refused(self, archive: Path) -> str:
        before = self.snapshot()
        rc, out = self.run_cli(restore=str(archive), yes=True)
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.snapshot(), before)
        return out

    def test_members_outside_the_known_set_are_refused_and_nothing_is_written(self) -> None:
        for name in (
            ".env",
            "auth.json",
            "config.yaml",
            "plugins/evil/__init__.py",
            "skills/other/SKILL.md",
            "skills/prime-imports",
            "plugin-data/prime-importer/import-sync.json",
            "memories/sub/MEMORY.md",
            "skills/prime-imports/../../config.yaml",
            "skills/prime-imports/x/auth.json",
            "skills/prime-imports/x/.ENV",
        ):
            with self.subTest(name=name):
                self.assert_refused(self.make_archive({"memories/MEMORY.md": b"new\n", name: b"x"}))

    def test_duplicate_special_and_unmarked_archives_are_refused(self) -> None:
        fifo = tarfile.TarInfo("skills/prime-imports/x/pipe")
        fifo.type = tarfile.FIFOTYPE
        hard = tarfile.TarInfo("skills/prime-imports/x/hard")
        hard.type, hard.linkname = tarfile.LNKTYPE, "memories/MEMORY.md"
        dup = tarfile.TarInfo("memories/MEMORY.md")
        for extra in (fifo, hard, dup):
            with self.subTest(extra=extra.name):
                self.assert_refused(self.make_archive({"memories/MEMORY.md": b"new\n"}, extra=[extra]))
        self.assert_refused(self.make_archive({"memories/MEMORY.md": b"new\n"}, marker=False))
        junk = self.base / "junk.tar.gz"
        junk.write_bytes(b"not an archive")
        self.assert_refused(junk)

    def test_restore_never_writes_through_a_link(self) -> None:
        env = self.home / ".env"
        env.write_text("KEEP=1\n", encoding="utf-8")
        outside = self.base / "outside"
        outside.mkdir()
        cases = {
            "memories/MEMORY.md": (self.home / "memories" / "MEMORY.md", env),
            "skills/prime-imports/x/SKILL.md": (self.imports / "x", outside),
        }
        for name, (link, target) in cases.items():
            for make in ("symlink", "hardlink"):
                if make == "hardlink" and target.is_dir():
                    continue
                with self.subTest(name=name, make=make):
                    link.parent.mkdir(parents=True, exist_ok=True)
                    link.symlink_to(target) if make == "symlink" else os.link(target, link)
                    self.assert_refused(self.make_archive({name: b"evil"}))
                    self.assertEqual(env.read_text(encoding="utf-8"), "KEEP=1\n")
                    self.assertEqual(list(outside.iterdir()), [])
                    link.unlink()

    def test_linked_archive_is_refused(self) -> None:
        real = self.make_archive({"memories/MEMORY.md": b"new\n"})
        link = self.base / "link.tar.gz"
        link.symlink_to(real)
        self.assert_refused(link)

    def test_restore_previews_members_and_needs_an_explicit_yes(self) -> None:
        memory = self.home / "memories" / "MEMORY.md"
        memory.write_text("current\n", encoding="utf-8")
        archive = self.make_archive({"memories/MEMORY.md": b"old\n", "memories/MEMORY.md.lock": b""})
        for kwargs, code in (({"dry_run": True}, 0), ({}, 1), ({"tty": True}, 0), ({"tty": True, "json_output": True}, 1)):
            with self.subTest(kwargs=kwargs):
                rc, out = self.run_cli(restore=str(archive), **kwargs)
                self.assertEqual(rc, code)
                self.assertIn("memories/MEMORY.md", out)
                self.assertEqual(memory.read_text(encoding="utf-8"), "current\n")
        rc, _ = self.run_cli(restore=str(archive), tty=True, answer="y")
        self.assertEqual(rc, 0)
        self.assertEqual(memory.read_text(encoding="utf-8"), "old\n")
        self.assertFalse((self.home / "memories" / "MEMORY.md.lock").exists())

    def test_tampered_backup_is_refused(self) -> None:
        (self.home / "memories" / "MEMORY.md").write_text("before\n", encoding="utf-8")
        self.do_import()
        archive = next((self.data / "backups").iterdir())
        with tarfile.open(archive) as tar:
            marker = tar.extractfile(MARKER).read()
        path = self.base / "tampered.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            for name, data in (("memories/MEMORY.md", b"changed\n"), (MARKER, marker)):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        self.assert_refused(path)


class LinkedSourceTests(TreeCase):
    def assert_not_leaked(self, *needles: str) -> None:
        for name, data in self.snapshot().items():
            for needle in needles:
                self.assertNotIn(needle.encode(), data, name)

    def opened_paths(self, action) -> set[str]:
        """Real paths of every file opened while *action* runs."""
        opened: set[str] = set()
        active = [True]

        def hook(event, hook_args):
            if active[0] and event == "open" and isinstance(hook_args[0], (str, bytes, os.PathLike)):
                opened.add(os.path.realpath(os.fsdecode(hook_args[0])))

        import sys

        sys.addaudithook(hook)
        try:
            action()
        finally:
            active[0] = False
        return opened

    def test_credential_aliases_are_never_opened_or_copied(self) -> None:
        auth = self.agent / "auth.json"
        skill = self.agent / "skills" / "deploy-checklist"
        inside = skill / "credentials.json"
        inside.write_text(json.dumps({"k": SECRET}), encoding="utf-8")
        (skill / "notes.txt").symlink_to(inside)
        os.link(auth, skill / "hard.txt")
        (skill / "auth.json.bak").write_text(SECRET, encoding="utf-8")
        for rel in ("settings.json", "harness/harness_state.json", "harness/refinement_history.jsonl", "cron-jobs.json"):
            alias = self.agent / rel
            alias.unlink(missing_ok=True)
            alias.symlink_to(auth)
        os.link(auth, self.agent / "sessions" / "hard.jsonl")
        linked = self.agent / "skills" / "linked"
        linked.mkdir()
        (linked / "SKILL.md").symlink_to(inside)

        result: list[tuple[int, str]] = []
        opened = self.opened_paths(lambda: result.append(self.do_import(json_output=True)))
        rc, out = result[0]
        self.assertEqual(rc, 0, out)
        aliases = {
            auth, inside, skill / "hard.txt", skill / "auth.json.bak", self.agent / "sessions" / "hard.jsonl",
            self.agent / "models.json", self.agent / ".env",
        }
        self.assertEqual(opened & {str(p) for p in aliases}, set())
        self.assertNotIn(SECRET, out)
        self.assert_not_leaked(SECRET)
        copied = {p.name for p in (self.imports / "deploy-checklist").rglob("*") if p.is_file()}
        self.assertEqual(copied, {"SKILL.md", "rollback.md"})
        report = json.loads(out)
        self.assertGreaterEqual(len(report["rejected_paths"]), 5)

    def test_linked_directories_are_rejected(self) -> None:
        outside = self.base / "private"
        (outside / "s").mkdir(parents=True)
        (outside / "s" / "SKILL.md").write_text(
            "---\nname: private\ndescription: d\n---\nPRIVATE_BODY\n", encoding="utf-8"
        )
        repo = self.base / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".agents").mkdir()
        (repo / ".agents" / "skills").symlink_to(outside)
        rc, out = self.run_cli(source=str(self.agent), project=[str(repo)], yes=True, json_output=True)
        self.assertEqual(rc, 0)
        self.assertFalse((self.imports / "private").exists())
        self.assertTrue(any(".agents" in r["path"] for r in json.loads(out)["rejected_paths"]))

    def test_linked_destinations_stop_the_import_before_reading(self) -> None:
        env = self.home / ".env"
        env.write_text("TOKEN_VALUE=1\n", encoding="utf-8")
        outside = self.base / "elsewhere"
        outside.mkdir()
        memory = self.home / "memories" / "MEMORY.md"
        (self.home / "skills").mkdir()
        self.data.mkdir(parents=True)
        for link, target in ((memory, env), (self.imports, outside), (self.data / "backups", outside),
                             (self.data / "archives", outside)):
            with self.subTest(link=link.name):
                link.symlink_to(target)
                rcs: list[int] = []
                opened = self.opened_paths(lambda: rcs.append(self.do_import()[0]))
                self.assertEqual(rcs, [1])
                self.assertNotIn(str(env), opened)
                self.assertEqual(env.read_text(encoding="utf-8"), "TOKEN_VALUE=1\n")
                self.assertEqual(list(outside.iterdir()), [])
                link.unlink()

    def test_backup_skips_links_and_import_leaves_that_skill_alone(self) -> None:
        self.do_import()
        env = self.home / ".env"
        env.write_text("HOME_SECRET=1\n", encoding="utf-8")
        dest = self.imports / "deploy-checklist"
        (dest / "alias.txt").symlink_to(env)
        (dest / ".env").write_text("MINE=1\n", encoding="utf-8")
        src = self.agent / "skills" / "deploy-checklist" / "SKILL.md"
        src.write_text(src.read_text(encoding="utf-8") + "- more\n", encoding="utf-8")
        added = self.agent / "skills" / "added"
        added.mkdir()
        (added / "SKILL.md").write_text("---\nname: added\ndescription: d\n---\nBody\n", encoding="utf-8")
        rc, out = self.do_import(overwrite=True, json_output=True)
        self.assertEqual(rc, 0, out)
        self.assertTrue((self.imports / "added" / "SKILL.md").is_file())
        skills = {s["name"]: s for s in json.loads(out)["skills"]}
        self.assertEqual(skills["deploy-checklist"]["status"], "conflict")
        self.assertEqual((dest / ".env").read_text(encoding="utf-8"), "MINE=1\n")
        archive = next((self.data / "backups").iterdir())
        with tarfile.open(archive) as tar:
            names = tar.getnames()
        self.assertIn("skills/prime-imports/deploy-checklist/SKILL.md", names)
        self.assertFalse([n for n in names if n.endswith(("alias.txt", ".env"))])


@unittest.skipIf(os.name == "nt", "POSIX permission bits")
class ProtectedFileTests(TreeCase):
    def test_backup_overflow_and_sync_state_are_owner_only(self) -> None:
        (self.home / "memories" / "MEMORY.md").write_text("x" * 2150, encoding="utf-8")
        for name in ("backups", "archives"):
            (self.data / name).mkdir(parents=True)
            (self.data / name).chmod(0o755)
        old = os.umask(0)
        try:
            rc, out = self.do_import()
        finally:
            os.umask(old)
        self.assertEqual(rc, 0, out)
        for name in ("backups", "archives"):
            folder = self.data / name
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            files = list(folder.iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(stat.S_IMODE(files[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.data / "import-sync.json").stat().st_mode), 0o600)

    def test_backup_does_not_record_the_account_name(self) -> None:
        (self.home / "memories" / "MEMORY.md").write_text("note\n", encoding="utf-8")
        self.do_import()
        with tarfile.open(next((self.data / "backups").iterdir())) as tar:
            for member in tar.getmembers():
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "", ""))


class MetadataRedactionTests(TreeCase):
    def test_secrets_in_names_titles_and_paths_are_redacted_everywhere(self) -> None:
        settings = self.agent / "settings.json"
        settings.write_text(json.dumps({
            "extensions": [f"https://user:{FAKE_TOKEN}@host.example/x.ts"],
            "packages": [f"git+https://{FAKE_TOKEN}@host.example/p", "https://h.example/p?token=querysecret99"],
            "mcpServers": {FAKE_TOKEN: {"type": "http", "url": "https://h.example"}},
        }), encoding="utf-8")
        (self.agent / "cron-jobs.json").write_text(
            json.dumps({"jobs": [{"id": "1", "label": f"run {FAKE_TOKEN}"}]}), encoding="utf-8")
        (self.agent / "sessions" / f"{FAKE_TOKEN}.jsonl").write_text("\n".join([
            json.dumps({"type": "session", "id": "s9"}),
            json.dumps({"type": "session_info", "name": f"name {FAKE_TOKEN}\n§\nInjected entry"}),
            json.dumps({"type": "compaction", "summary": "Overflowing summary " + "y" * 2300}),
            json.dumps({"type": "compaction", "summary": "Short durable summary"}),
        ]) + "\n", encoding="utf-8")
        skill = self.agent / "skills" / "tok"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            f"---\nname: tok\ndescription: uses {FAKE_TOKEN}\n---\nBody\n", encoding="utf-8")

        with mock.patch.object(Path, "home", return_value=self.base / "home"):
            outputs = [self.run_cli(source=str(self.agent), dry_run=True, json_output=j, show_content=True)[1]
                       for j in (True, False)]
            outputs.append(self.do_import()[1])
            outputs.append(self.run_cli(list_backups=True)[1])
        for out in outputs:
            self.assertNotIn(FAKE_TOKEN, out)
            self.assertNotIn("querysecret99", out)
            self.assertNotIn(str(self.base / "home"), out)
        memory = (self.home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        self.assertNotIn(FAKE_TOKEN, memory)
        self.assertNotIn("\n§\nInjected entry", memory)
        archive = next((self.data / "archives").iterdir()).read_text(encoding="utf-8")
        self.assertIn("Overflowing summary", archive)
        self.assertNotIn(FAKE_TOKEN, archive)
        self.assertNotIn(str(self.base / "home"), archive)

    def test_redaction_is_stable_when_applied_twice(self) -> None:
        from prime_importer.security import redact_secrets

        once, _ = redact_secrets("password=hunter2hunter2 and Authorization: Bearer abcdefghijklmnop")
        self.assertEqual(redact_secrets(once), (once, 0))


class SyncApplyTests(TreeCase):
    def setUp(self) -> None:
        super().setUp()
        self.do_import()
        self.src = self.agent / "skills" / "deploy-checklist" / "SKILL.md"
        self.src.write_text(self.src.read_text(encoding="utf-8") + "- UPSTREAM STEP\n", encoding="utf-8")
        (self.agent / "sessions" / "new.jsonl").write_text("\n".join([
            json.dumps({"type": "session", "id": "new"}),
            json.dumps({"type": "compaction", "summary": "Staged memory " + "word " * 40 + "TAILWORD"}),
        ]) + "\n", encoding="utf-8")
        self.dest = self.imports / "deploy-checklist" / "SKILL.md"

    def test_sync_without_apply_shows_everything_and_writes_nothing(self) -> None:
        before = self.snapshot()
        for kwargs, code in (({}, 1), ({"dry_run": True}, 0), ({"dry_run": True, "yes": True}, 0),
                             ({"json_output": True}, 1), ({"tty": True}, 0), ({"tty": True, "answer": "n"}, 0)):
            with self.subTest(kwargs=kwargs):
                rc, out = self.run_cli(sync=True, **kwargs)
                self.assertEqual(rc, code, out)
                self.assertIn("+- UPSTREAM STEP", out)
                self.assertIn("TAILWORD", out)
                self.assertEqual(self.snapshot(), before)

    def test_sync_applies_after_yes_flag_or_prompt(self) -> None:
        rc, out = self.run_cli(sync=True, tty=True, answer="y")
        self.assertEqual(rc, 0)
        self.assertIn("UPSTREAM STEP", self.dest.read_text(encoding="utf-8"))
        self.assertIn("TAILWORD", (self.home / "memories" / "MEMORY.md").read_text(encoding="utf-8"))
        self.src.write_text(self.src.read_text(encoding="utf-8") + "- SECOND\n", encoding="utf-8")
        rc, out = self.run_cli(sync=True, yes=True)
        self.assertEqual(rc, 0)
        self.assertLess(out.index("+- SECOND"), out.index("Results"))
        self.assertIn("SECOND", self.dest.read_text(encoding="utf-8"))

    def test_only_previewed_content_is_applied(self) -> None:
        from prime_importer import cli

        def edit_then_accept(*_args, **_kwargs):
            self.src.write_text(self.src.read_text(encoding="utf-8") + "- LATE\n", encoding="utf-8")
            extra = self.src.parent / "references" / "rollback.md"
            extra.write_text("LATE FILE\n", encoding="utf-8")
            return "y"

        before = self.dest.read_text(encoding="utf-8")
        with mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", side_effect=edit_then_accept), \
                redirect_stdout(io.StringIO()) as out:
            stdin.isatty.return_value = True
            rc = cli.handle_cli(cli_args(sync=True), hermes_home_override=self.home)
        self.assertEqual(rc, 1)
        self.assertIn("changed since", out.getvalue())
        self.assertEqual(self.dest.read_text(encoding="utf-8"), before)
        self.assertIn("LATE", self.run_cli(sync=True)[1])

    def test_import_prompt_defaults_to_no(self) -> None:
        before = self.snapshot()
        self.run_cli(source=str(self.agent), overwrite=True, tty=True, answer="")
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
