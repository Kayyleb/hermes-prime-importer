"""Security guards: link and path checks, credential exclusion, backup member rules, and redaction."""

from __future__ import annotations

import errno
import io
import os
import re
import stat
from pathlib import Path
from typing import Any, BinaryIO, Optional

# Credential-bearing files that must NEVER be read, copied, hashed, or logged.
CREDENTIAL_FILENAMES = frozenset({
    "auth.json",
    "models.json",
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    "credentials.json",
    ".credentials.json",
    "auth-profiles.json",
    "oauth_creds.json",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
    "id_rsa",
    "id_ecdsa",
    "id_ed25519",
})
# Copies of a credential file kept under a derived name: auth.json.bak, .env~, models.json.old.1
_COPY_SUFFIX_RE = re.compile(r"(?:~|[._-](?:bak|backup|old|orig|save|copy|tmp|swp|\d+))+$")

_SECRET_KEY_RE = re.compile(
    r"(?:^|[_.-])(?:api[_-]?key|apikey|token|secret|password|passwd|credentials?|"
    r"auth(?:orization)?|private[_-]?key|access[_-]?key|client[_-]?secret|"
    r"bearer[_-]?token)(?:[_.-]|$)|key$",
    re.IGNORECASE,
)

# URL userinfo credentials: https://user:pass@example.com -> https://[REDACTED]@example.com
_URL_USERINFO_RE = re.compile(
    r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)(?!\[REDACTED)([^/\s:@]*:[^/\s@]+|[^/\s:@]{16,})(@)",
)
# Secrets passed as URL query parameters or command-line flags.
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:[a-z_-]*token|[a-z_-]*key|secret|password|sig|signature)=)(?!\[REDACTED)([^&\s#\"']+)"
)
_FLAG_SECRET_RE = re.compile(
    r"(?i)(--(?:api-?key|[a-z-]*token|password|secret|client-secret)[= ])(?!\[REDACTED|-)([^\s\"']{6,})"
)

# Authorization / bearer header values.
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*(?:bearer|basic|token)\s+)(?!\[REDACTED)([^\s\"',;]+)"
)
_BEARER_INLINE_RE = re.compile(
    r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]{12,})"
)

# Key-value / JSON secret assignments.
_KV_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|private[_-]?key|password|passwd|secret[_-]?key|bearer[_-]?token|"
    r"prime[_-]?api[_-]?key|openai[_-]?api[_-]?key|anthropic[_-]?api[_-]?key|"
    r"serper[_-]?api[_-]?key)['\"]?\s*[:=]\s*['\"]?)(?!\[REDACTED)([^\s'\",;}\]]{6,})(['\"]?)"
)

# Known high-entropy vendor token shapes (constructed dynamically so static scanners do not
# mistake pattern definitions for hardcoded credentials).
_TOKEN_PREFIXES = (
    "sk-" + "ant-",
    "sk-" + "proj-",
    "sk-" + "live-",
    "gh" + "p_",
    "github_" + "pat_",
    "gh" + "o_",
    "gh" + "s_",
    "gh" + "u_",
    "hf" + "_",
    "xox" + "b-",
    "xox" + "p-",
    "gl" + "pat-",
    "AI" + "za",
)
_VENDOR_TOKEN_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(p) for p in _TOKEN_PREFIXES) + r")[A-Za-z0-9._-]{10,}\b"
)
_PEM_PRIVATE_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)

_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_STANDALONE_SECTION_RE = re.compile(r"(?m)^[ \t]*§[ \t]*$")


def is_credential_file(path: Path) -> bool:
    """Return True if *path* is a known credential store that must never be read."""
    return is_credential_name(path.name)


def is_credential_name(raw_name: str) -> bool:
    """True for a credential filename in any letter case, or a backup copy of one."""
    name = raw_name.lower().rstrip(" .")
    if name in CREDENTIAL_FILENAMES or _COPY_SUFFIX_RE.sub("", name) in CREDENTIAL_FILENAMES:
        return True
    return name.startswith(".env.") and name != ".env.example"


class UnsafePathError(ValueError):
    """A path was refused before any of its content was read, copied, or replaced."""


def _is_link(st: os.stat_result) -> bool:
    # Windows junctions are not reported as symlinks.
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return stat.S_ISLNK(st.st_mode) or (
        junction is not None and getattr(st, "st_reparse_tag", 0) == junction
    )


def _check_file_stat(path: Path, st: os.stat_result) -> None:
    if _is_link(st):
        raise UnsafePathError(f"linked path refused: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise UnsafePathError(f"not a regular file: {path}")
    # Another name for the same file may be a credential store, and nothing on disk says which.
    if st.st_nlink > 1:
        raise UnsafePathError(f"hard-linked file refused: {path}")


def ensure_unlinked(path: Path, root: Path) -> None:
    """Raise unless *path* is inside *root* and nothing between them, or at *path*, is a link.

    Uses only ``lstat``. Parts that do not exist yet are fine. *root* itself is the directory the
    user selected and may be reached through a link.
    """
    base = Path(os.path.abspath(root))
    target = Path(os.path.abspath(path))
    if not target.is_relative_to(base):
        raise UnsafePathError(f"path is outside {base}: {target}")
    current = base
    st: Optional[os.stat_result] = None
    for part in target.relative_to(base).parts:
        if st is not None and not stat.S_ISDIR(st.st_mode):
            raise UnsafePathError(f"not a directory: {current}")
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return
        if _is_link(st):
            raise UnsafePathError(f"linked path refused: {current}")
    if st is not None and not stat.S_ISDIR(st.st_mode):
        _check_file_stat(current, st)


def unsafe_reason(path: Path, root: Path) -> Optional[str]:
    """Explain why *path* must not be read, or return None. Never opens the file."""
    try:
        if is_credential_file(path):
            return "credential file"
        ensure_unlinked(path, root)
    except UnsafePathError as exc:
        return str(exc).split(":", 1)[0]
    except OSError as exc:
        return exc.strerror or "unreadable"
    return None


def open_regular(path: Path, root: Optional[Path] = None) -> BinaryIO:
    """Open a regular, unlinked, non-credential file for reading.

    The checks run before the open and again on the opened descriptor, so a file that is swapped
    in between is refused as well.
    """
    if is_credential_file(path):
        raise UnsafePathError(f"credential file refused: {path}")
    if root is not None:
        ensure_unlinked(path, root)
    before = os.lstat(path)
    _check_file_stat(path, before)
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):
        flags |= getattr(os, name, 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePathError(f"linked path refused: {path}") from exc
        raise
    try:
        after = os.fstat(fd)
        _check_file_stat(path, after)
        if not os.path.samestat(before, after):
            raise UnsafePathError(f"file changed while it was opened: {path}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def open_regular_text(path: Path, root: Optional[Path] = None) -> io.TextIOWrapper:
    return io.TextIOWrapper(open_regular(path, root), encoding="utf-8-sig", errors="replace")


def read_regular_bytes(path: Path, root: Optional[Path] = None) -> bytes:
    with open_regular(path, root) as handle:
        return handle.read()


def read_regular_text(path: Path, root: Optional[Path] = None) -> str:
    with open_regular_text(path, root) as handle:
        return handle.read()


def is_secret_key_name(key: str) -> bool:
    """Return True if an env var, JSON field, or header name is likely secret-bearing."""
    return bool(_SECRET_KEY_RE.search((key or "").strip()))


def safe_skill_name(raw_name: str) -> str:
    """Sanitize *raw_name* into a Hermes-compatible skill directory name."""
    cleaned = (raw_name or "").strip().lower()
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", cleaned)
    cleaned = cleaned.strip("-._")
    if not cleaned:
        cleaned = "imported-skill"
    if not cleaned[0].isalnum():
        cleaned = f"s-{cleaned}"
    cleaned = cleaned[:64].rstrip("-._") or "imported-skill"
    if not _SKILL_NAME_RE.fullmatch(cleaned) or ".." in cleaned:
        return "imported-skill"
    return cleaned


BACKUP_MEMORY_MEMBERS = frozenset({"memories/MEMORY.md", "memories/USER.md"})
BACKUP_SKILLS_PREFIX = ("skills", "prime-imports")


def validate_backup_member(name: str) -> tuple[str, ...]:
    """Return the path parts of a known backup member, or raise.

    Known members are the two memory files and files below ``skills/prime-imports/``: exactly
    what the importer writes, and so all that a restore may replace.
    """
    parts = tuple(name.split("/"))
    if (
        any(p in ("", ".", "..") for p in parts)
        or "\\" in name
        or any(ord(c) < 32 for c in name)
        or (os.name == "nt" and ":" in name)
    ):
        raise UnsafePathError(f"invalid path in backup: {name!r}")
    if any(is_credential_name(p) for p in parts):
        raise UnsafePathError(f"credential file in backup: {name!r}")
    if name not in BACKUP_MEMORY_MEMBERS and not (len(parts) > 2 and parts[:2] == BACKUP_SKILLS_PREFIX):
        raise UnsafePathError(f"not a file this importer backs up: {name!r}")
    return parts


def redact_secrets(text: str) -> tuple[str, int]:
    """Redact credentials, tokens, headers, and URL userinfo from *text*.

    Returns ``(redacted_text, redaction_count)``.
    """
    if not text:
        return "", 0
    count = 0

    def _sub(pattern: re.Pattern[str], repl: Any, value: str) -> str:
        nonlocal count
        new_value, n = pattern.subn(repl, value)
        count += n
        return new_value

    out = _sub(_PEM_PRIVATE_BLOCK_RE, "[REDACTED_PRIVATE_KEY]", text)
    out = _sub(_URL_USERINFO_RE, r"\1[REDACTED]\3", out)
    out = _sub(_URL_QUERY_SECRET_RE, r"\1[REDACTED]", out)
    out = _sub(_FLAG_SECRET_RE, r"\1[REDACTED]", out)
    out = _sub(_AUTH_HEADER_RE, r"\1[REDACTED]", out)
    out = _sub(_BEARER_INLINE_RE, r"\1[REDACTED]", out)
    out = _sub(_KV_SECRET_RE, r"\1[REDACTED]\3", out)
    out = _sub(_VENDOR_TOKEN_RE, "[REDACTED_TOKEN]", out)
    return out, count


def sanitize_memory_text(text: str) -> tuple[str, int]:
    """Redact secrets and neutralize standalone '§' delimiter lines in memory text."""
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    redacted, count = redact_secrets(normalized)
    # Hermes splits MEMORY.md / USER.md on '\n§\n'; a standalone '§' line breaks parsing.
    safe = _STANDALONE_SECTION_RE.sub("-", redacted)
    return safe.strip(), count


# C0/C1 controls except newline and tab, plus bidirectional overrides: imported text must not be
# able to restyle or hide parts of the preview that a person approves.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def strip_controls(text: str) -> str:
    return _CONTROL_RE.sub("", text)


def sanitize_label(text: str, limit: int = 80) -> str:
    """Make a source-provided name or title safe to embed: one line, redacted, no control characters."""
    clean, _ = redact_secrets(strip_controls(" ".join((text or "").split())))
    return clean[:limit].strip()


def _home_prefixes() -> list[str]:
    try:
        home = Path.home()
        found = {str(home), str(home.resolve(strict=False))}
    except (OSError, RuntimeError):
        return []
    return sorted((h for h in found if len(h) > 1), key=len, reverse=True)


def redact_metadata(value: Any) -> Any:
    """Redact secrets, control characters, and the home directory from every string in *value*."""
    if isinstance(value, str):
        text, _ = redact_secrets(strip_controls(value))
        for home in _home_prefixes():
            text = re.sub(re.escape(home) + r"(?![\w.-])", "~", text)
        return text
    if isinstance(value, dict):
        return {redact_metadata(k): redact_metadata(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_metadata(v) for v in value]
    return value
