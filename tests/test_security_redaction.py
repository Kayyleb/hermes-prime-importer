"""Tests for path traversal, symlink confinement, credential exclusion, and secret redaction."""

from __future__ import annotations

import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._loader import load_plugin_package

pkg = load_plugin_package()


class SecurityRedactionTests(unittest.TestCase):
    def test_redacts_urls_headers_kv_and_neutralizes_section_delimiter(self) -> None:
        from prime_importer.security import redact_secrets, sanitize_memory_text

        sample = (
            "Clone https://alice:topsecretpass@git.example.com/org/repo.git\n"
            "Header Authorization: Bearer abcdefghijklmnop123456\n"
            "api_key=demo_value_123456\n"
            "§\n"
            "Keep this normal note."
        )
        redacted, count = redact_secrets(sample)
        self.assertGreaterEqual(count, 3)
        self.assertNotIn("topsecretpass", redacted)
        self.assertNotIn("abcdefghijklmnop123456", redacted)
        self.assertNotIn("demo_value_123456", redacted)

        sanitized, _ = sanitize_memory_text(sample)
        self.assertNotIn("\n§\n", sanitized)
        self.assertIn("Keep this normal note.", sanitized)

    def test_credential_files_excluded_and_symlink_escape_rejected(self) -> None:
        from prime_importer.security import (
            UnsafePathError,
            is_credential_file,
            read_regular_bytes,
            unsafe_reason,
            validate_backup_member,
        )

        self.assertTrue(is_credential_file(Path("/tmp/auth.json")))
        self.assertTrue(is_credential_file(Path("/tmp/models.json")))
        self.assertTrue(is_credential_file(Path("/tmp/.env")))
        self.assertTrue(is_credential_file(Path("/tmp/.env.production")))
        self.assertTrue(is_credential_file(Path("/tmp/Auth.JSON")))
        self.assertTrue(is_credential_file(Path("/tmp/auth.json.bak.1")))
        self.assertTrue(is_credential_file(Path("/tmp/.env~")))
        for name in ("SKILL.md", ".env.example", "models.json.md", "author.json", "tokens.md"):
            self.assertFalse(is_credential_file(Path("/tmp") / name), name)

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "skill"
            root.mkdir()
            outside = Path(tmp) / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            link = root / "leak.txt"
            link.symlink_to(outside)

            self.assertIsNotNone(unsafe_reason(link, root))
            with self.assertRaises(UnsafePathError):
                read_regular_bytes(link)

        for name in ("../../etc/passwd", "/etc/passwd"):
            with self.assertRaises(UnsafePathError):
                validate_backup_member(name)

    def test_restore_rejects_tar_symlink_member(self) -> None:
        from prime_importer.storage import restore_backup

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "bad.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo(name="memories/evil")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
            with self.assertRaises(ValueError):
                restore_backup(archive, root / "hermes")


if __name__ == "__main__":
    unittest.main()
