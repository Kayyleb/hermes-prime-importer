"""Mapping, ranking, deduplication, and budgeting for Prime Agent -> Hermes migration."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .models import Conflict, MemoryEntry, MemoryMergePlan, SkillPlan

ENTRY_DELIMITER = "\n§\n"
DEFAULT_MEMORY_CHAR_LIMIT = 2200
DEFAULT_USER_CHAR_LIMIT = 1375
WARNING_RATIO = 0.80


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def skill_tree_digest(skill_dir: Path) -> str:
    """Compute a deterministic digest of all regular files inside *skill_dir*."""
    h = hashlib.sha256()
    if not skill_dir.is_dir():
        return ""
    for path in sorted(p for p in skill_dir.rglob("*") if p.is_file()):
        try:
            rel = path.relative_to(skill_dir).as_posix()
            file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            h.update(f"{rel}\0{file_hash}\0".encode("utf-8", "replace"))
        except OSError:
            h.update(b"unreadable\0")
    return h.hexdigest()


def plan_skills(
    parsed_skills: Sequence[SkillPlan],
    *,
    overwrite: bool = False,
    sync_skills: Optional[Mapping[str, Optional[str]]] = None,
) -> tuple[list[SkillPlan], list[Conflict]]:
    """Resolve destination conflicts and sync state for parsed skills."""
    conflicts: list[Conflict] = []
    sync_map = dict(sync_skills or {})

    for plan in parsed_skills:
        if plan.status in ("skipped", "blocked", "error"):
            continue
        dest = plan.dest_dir
        if not dest.exists():
            plan.action = "create"
            plan.status = "pending"
            continue

        dest_digest = skill_tree_digest(dest)
        if dest_digest == plan.digest and plan.digest:
            plan.action = "skip"
            plan.status = "skipped"
            plan.reason = "unchanged at destination"
            continue

        if plan.name in sync_map:
            recorded_digest = sync_map[plan.name]
            if recorded_digest is None or dest_digest == recorded_digest:
                plan.action = "update"
                plan.status = "pending"
                plan.reason = "source updated since last sync"
                continue
            if overwrite:
                plan.action = "update"
                plan.status = "pending"
                plan.reason = "overwrite enabled (local edits replaced)"
                continue
            reason = f"destination {dest} was modified locally since last sync (use --overwrite to replace)"
            plan.action = "conflict"
            plan.status = "conflict"
            plan.reason = reason
            conflicts.append(
                Conflict(
                    kind="skill",
                    name=plan.name,
                    source_path=str(plan.source_path),
                    destination_path=str(dest),
                    reason=reason,
                )
            )
            continue

        if overwrite:
            plan.action = "update"
            plan.status = "pending"
            plan.reason = "overwrite enabled"
        else:
            reason = f"destination {dest} already exists (use --overwrite to replace)"
            plan.action = "conflict"
            plan.status = "conflict"
            plan.reason = reason
            conflicts.append(
                Conflict(
                    kind="skill",
                    name=plan.name,
                    source_path=str(plan.source_path),
                    destination_path=str(dest),
                    reason=reason,
                )
            )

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
        existing_count=len(existing_clean),
        existing_chars=existing_chars,
        added_entries=added,
        duplicate_count=duplicates,
        overflow_entries=overflow,
        final_chars=current_len,
        usage_ratio=usage_ratio,
        near_cap_warning=current_len >= warning_threshold,
    )
