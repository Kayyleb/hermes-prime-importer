"""Mapping, ranking, deduplication, and budgeting for Prime Agent -> Hermes migration."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path, PurePosixPath
from typing import Mapping, Optional, Sequence

from .models import Conflict, MemoryEntry, MemoryMergePlan, SkillPlan
from .security import read_regular_bytes, unsafe_reason

ENTRY_DELIMITER = "\n§\n"
DEFAULT_MEMORY_CHAR_LIMIT = 2200
DEFAULT_USER_CHAR_LIMIT = 1375
WARNING_RATIO = 0.80


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def digest_files(files: Mapping[str, str]) -> str:
    """Digest a ``{relative POSIX path: sha256}`` mapping."""
    h = hashlib.sha256()
    for rel in sorted(files, key=PurePosixPath):
        h.update(f"{rel}\0{files[rel]}\0".encode("utf-8", "replace"))
    return h.hexdigest()


def inspect_skill_dir(skill_dir: Path) -> tuple[dict[str, str], list[str]]:
    """Hash the regular files in *skill_dir*; list links and credential files without opening them."""
    files: dict[str, str] = {}
    refused: list[str] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
        folder = Path(dirpath)
        linked = [d for d in dirnames if unsafe_reason(folder / d, skill_dir) is not None]
        dirnames[:] = sorted(d for d in dirnames if d not in linked)
        refused.extend((folder / d).relative_to(skill_dir).as_posix() for d in linked)
        for fname in sorted(filenames):
            path = folder / fname
            rel = path.relative_to(skill_dir).as_posix()
            try:
                if unsafe_reason(path, skill_dir) is None:
                    files[rel] = hashlib.sha256(read_regular_bytes(path)).hexdigest()
                    continue
            except (OSError, ValueError):
                pass
            refused.append(rel)
    return files, refused


def skill_tree_digest(skill_dir: Path) -> str:
    """Compute a deterministic digest of all regular, non-credential files inside *skill_dir*."""
    return digest_files(inspect_skill_dir(skill_dir)[0]) if skill_dir.is_dir() else ""


def plan_skills(
    parsed_skills: Sequence[SkillPlan],
    *,
    overwrite: bool = False,
    sync_skills: Optional[Mapping[str, Optional[str]]] = None,
) -> tuple[list[SkillPlan], list[Conflict]]:
    """Resolve destination conflicts and sync state for parsed skills."""
    conflicts: list[Conflict] = []
    sync_map = dict(sync_skills or {})

    def conflict(plan: SkillPlan, reason: str) -> None:
        plan.action = plan.status = "conflict"
        plan.reason = reason
        conflicts.append(
            Conflict(
                kind="skill",
                name=plan.name,
                source_path=str(plan.source_path),
                destination_path=str(plan.dest_dir),
                reason=reason,
            )
        )

    for plan in parsed_skills:
        if plan.status in ("skipped", "blocked", "error"):
            continue
        dest = plan.dest_dir
        problem = unsafe_reason(dest, dest.parent)
        if problem is not None:
            conflict(plan, f"destination {dest} refused: {problem}")
            continue
        if not dest.exists():
            plan.action = "create"
            plan.status = "pending"
            continue
        if not dest.is_dir():
            conflict(plan, f"destination {dest} is not a directory")
            continue

        dest_files, refused = inspect_skill_dir(dest)
        dest_digest = digest_files(dest_files)
        plan.dest_digest = dest_digest
        if dest_digest == plan.digest and plan.digest:
            plan.action = "skip"
            plan.status = "skipped"
            plan.reason = "unchanged at destination"
            continue

        # An update replaces the whole directory. These files are never read, so they would be
        # missing from the backup and lost.
        if refused:
            conflict(
                plan,
                f"destination {dest} holds links or credential files that are never read or replaced "
                f"({', '.join(refused[:3])}); move them out first",
            )
            continue

        update_reason = "overwrite enabled" if overwrite else ""
        if plan.name in sync_map:
            if sync_map[plan.name] in (None, dest_digest):
                update_reason = "source updated since last sync"
            elif overwrite:
                update_reason = "overwrite enabled (local edits replaced)"
        if update_reason:
            plan.action = "update"
            plan.status = "pending"
            plan.reason = update_reason
        elif plan.name in sync_map:
            conflict(plan, f"destination {dest} was modified locally since last sync (use --overwrite to replace)")
        else:
            conflict(plan, f"destination {dest} already exists (use --overwrite to replace)")

    return list(parsed_skills), conflicts


def dedupe_and_rank_memories(entries: Sequence[MemoryEntry]) -> list[MemoryEntry]:
    """Deduplicate candidate memory entries by normalized content and rank by relevance score."""
    best_by_norm: dict[str, MemoryEntry] = {}
    for entry in entries:
        norm = normalize_text(entry.content)
        if not norm:
            continue
        existing = best_by_norm.get(norm)
        if existing is None or entry.score > existing.score:
            best_by_norm[norm] = entry

    return sorted(
        best_by_norm.values(),
        key=lambda e: (-e.score, e.timestamp or "", e.entry_hash, e.content),
        reverse=False,
    )


def plan_memory_merge(
    *,
    target: str,
    destination: Path,
    existing_entries: Sequence[str],
    incoming_entries: Sequence[MemoryEntry],
    cap: int,
) -> MemoryMergePlan:
    """Plan §-delimited merge into MEMORY.md or USER.md respecting char caps."""
    warning_threshold = int(cap * WARNING_RATIO)
    existing_clean = [e.strip() for e in existing_entries if e.strip()]
    existing_chars = len(ENTRY_DELIMITER.join(existing_clean)) if existing_clean else 0
    seen = {normalize_text(e) for e in existing_clean}

    added: list[MemoryEntry] = []
    overflow: list[MemoryEntry] = []
    duplicates = 0
    current_len = existing_chars
    has_any = bool(existing_clean)

    for entry in incoming_entries:
        if entry.target != target:
            continue
        norm = normalize_text(entry.content)
        if not norm:
            continue
        if norm in seen:
            duplicates += 1
            continue
        seen.add(norm)
        candidate_len = len(entry.content) if not has_any else current_len + len(ENTRY_DELIMITER) + len(entry.content)
        if candidate_len <= cap:
            added.append(entry)
            current_len = candidate_len
            has_any = True
        else:
            overflow.append(entry)

    usage_ratio = (current_len / cap) if cap > 0 else 0.0
    return MemoryMergePlan(
        target=target,
        destination=destination,
        cap=cap,
        warning_threshold=warning_threshold,
        existing_entries=existing_clean,
        existing_count=len(existing_clean),
        existing_chars=existing_chars,
        added_entries=added,
        duplicate_count=duplicates,
        overflow_entries=overflow,
        final_chars=current_len,
        usage_ratio=usage_ratio,
        near_cap_warning=current_len >= warning_threshold,
    )
