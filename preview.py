"""Describe staged content (file lists and diffs) so it can be inspected before it is applied."""

from __future__ import annotations

import difflib
import hashlib
from typing import Optional

from .mapper import inspect_skill_dir
from .models import SkillPlan
from .security import read_regular_bytes, redact_secrets


def _as_text(data: bytes) -> Optional[str]:
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def diff_file(name: str, old: Optional[bytes], new: Optional[bytes]) -> str:
    """Unified diff of one file; None means the file does not exist on that side."""
    old_text, new_text = _as_text(old or b""), _as_text(new or b"")
    if old_text is None or new_text is None:
        digest = f"{len(new)} bytes, sha256 {hashlib.sha256(new).hexdigest()}" if new is not None else "removed"
        return f"binary file {name}: {digest}"
    lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile="/dev/null" if old is None else f"current/{name}",
            tofile="/dev/null" if new is None else f"staged/{name}",
            lineterm="",
        )
    )
    return "\n".join(lines) if lines else f"{name}: empty, or only line endings differ"


def describe_skill(plan: SkillPlan, *, with_diff: bool) -> None:
    """Fill in the file list, the secret-like count and, on request, the diff of a pending skill."""
    if plan.status != "pending":
        return
    current = inspect_skill_dir(plan.dest_dir)[0] if plan.dest_dir.is_dir() else {}
    staged = {f.path: f for f in plan.staged_files}
    diffs: list[str] = []
    for name in sorted(current.keys() | staged.keys()):
        item = staged.get(name)
        if item is None:
            change = "remove"
        elif name not in current:
            change = "add"
        else:
            change = "unchanged" if current[name] == item.sha256 else "change"
        plan.changes.append({"path": name, "change": change, "size": item.size if item else 0})
        new = item.read() if item else None
        if new is not None:
            plan.secret_like_values += redact_secrets(_as_text(new) or "")[1]
        if with_diff and change != "unchanged":
            old = read_regular_bytes(plan.dest_dir / name, plan.dest_dir) if name in current else None
            diffs.append(diff_file(name, old, new))
    plan.diff = "\n".join(diffs)
