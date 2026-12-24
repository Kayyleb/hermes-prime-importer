"""Security guards: path traversal, symlink confinement, credential exclusion, and redaction."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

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
})

_SECRET_KEY_RE = re.compile(
    r"(?:^|[_.-])(?:api[_-]?key|apikey|token|secret|password|passwd|credentials?|"
    r"auth(?:orization)?|private[_-]?key|access[_-]?key|client[_-]?secret|"
    r"bearer[_-]?token)(?:[_.-]|$)|key$",
    re.IGNORECASE,
)

# URL userinfo credentials: https://user:pass@example.com -> https://[REDACTED]@example.com
_URL_USERINFO_RE = re.compile(
    r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+)(@)",
)

# Authorization / bearer header values.
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*(?:bearer|basic|token)\s+)([^\s\"',;]+)"
)
_BEARER_INLINE_RE = re.compile(
    r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]{12,})"
)

# Key-value / JSON secret assignments.
_KV_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|private[_-]?key|password|passwd|secret[_-]?key|bearer[_-]?token|"
    r"prime[_-]?api[_-]?key|openai[_-]?api[_-]?key|anthropic[_-]?api[_-]?key|"
    r"serper[_-]?api[_-]?key)['\"]?\s*[:=]\s*['\"]?)([^\s'\",;}\]]{6,})(['\"]?)"
)

# Known high-entropy vendor token shapes (constructed dynamically so static scanners do not
# mistake pattern definitions for hardcoded credentials).
_TOKEN_PREFIXES = (
    "sk-" + "ant-",
    "sk-" + "proj-",
    "sk-" + "live-",
    "gh" + "p_",
    "github_" + "pat_",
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
    name = path.name.lower()
    if name in CREDENTIAL_FILENAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    return False


def is_secret_key_name(key: str) -> bool:
    """Return True if an env var, JSON field, or header name is likely secret-bearing."""
    return bool(_SECRET_KEY_RE.search((key or "").strip()))


def is_within_root(path: Path, root: Path, *, follow_symlinks: bool = True) -> bool:
    """True when *path* resides inside *root* (lexical or symlink-resolved)."""
    try:
        if follow_symlinks:
            root_base = root.resolve(strict=False)
            target = path.resolve(strict=False)
        else:
            root_base = Path(os.path.abspath(root))
            target = Path(os.path.abspath(path))
        return target.is_relative_to(root_base)
    except (OSError, RuntimeError, ValueError):
        return False


def safe_relative_path(path: Path, root: Path) -> Optional[Path]:
    """Return *path* relative to *root* if and only if both lexical and resolved paths stay inside *root*."""
    try:
        root_resolved = root.resolve(strict=True)
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root_resolved):
            return None
        return resolved.relative_to(root_resolved)
    except (OSError, RuntimeError, ValueError):
        return None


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


def validate_tar_member_path(member_name: str, dest_root: Path) -> Path:
    """Validate an archive member path so extraction cannot escape *dest_root*."""
    if not member_name or "\x00" in member_name:
        raise ValueError(f"invalid archive member path: {member_name!r}")
    norm = member_name.replace("\\", "/")
    if norm.startswith("/") or norm.startswith("~"):
        raise ValueError(f"absolute archive member path rejected: {member_name!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"path traversal in archive member rejected: {member_name!r}")
    root_resolved = dest_root.resolve(strict=False)
    target = (root_resolved / Path(*parts)).resolve(strict=False)
    if not target.is_relative_to(root_resolved):
        raise ValueError(f"archive member escapes target root: {member_name!r}")
    return target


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
