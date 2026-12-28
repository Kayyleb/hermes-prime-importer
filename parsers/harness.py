"""Parser for Prime Agent Continual Harness state (harness_state.json & refinement history)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable

from ..models import MemoryEntry, UnsupportedItem
from ..security import read_regular_text, sanitize_label, sanitize_memory_text


def _entry_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _classify_target(kind: str, title: str, content: str, path_hint: str) -> str:
    """Route harness items to 'user' profile or 'memory' notes."""
    joined = f"{title} {path_hint} {content}".lower()
    if any(
        cue in joined
        for cue in (
            "user preference",
            "user profile",
            "preferred language",
            "preferred editor",
            "timezone",
            "my name is",
            "call me ",
            "communication style",
            "response style",
        )
    ):
        return "user"
    return "memory"


def _parse_harness_file(
    path: Path,
    scope: str,
    session_id: str | None,
) -> tuple[list[MemoryEntry], list[UnsupportedItem], int, int]:
    entries_out: list[MemoryEntry] = []
    unsupported_out: list[UnsupportedItem] = []
    redacted_total = 0
    refinement_count = 0

    try:
        data = json.loads(read_regular_text(path))
    except (OSError, ValueError):
        return entries_out, unsupported_out, redacted_total, refinement_count
    if not isinstance(data, dict):
        return entries_out, unsupported_out, redacted_total, refinement_count

    raw_entries = data.get("entries")
    if isinstance(raw_entries, dict):
        for kind in ("memory", "prompt", "skill", "subagent", "factory"):
            bucket = raw_entries.get(kind)
            if not isinstance(bucket, dict):
                continue
            for entry_id, item in sorted(bucket.items()):
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or entry_id).strip()
                content = str(item.get("content") or "").strip()
                path_hint = str(item.get("path") or "").strip()
                updated_at = str(item.get("updated_at") or item.get("created_at") or "")
                entry_scope = str(item.get("scope") or scope)

                if kind in ("subagent", "factory"):
                    unsupported_out.append(
                        UnsupportedItem(
                            category="subagent" if kind == "subagent" else "factory",
                            name=f"{title} ({entry_id})",
                            source_path=str(path),
                            details=f"Harness {kind} spec (scope={entry_scope}, path={path_hint or 'general'})",
                            migration_hint=(
                                "Recreate subagent/factory workflows manually in Hermes skills or delegation config."
                            ),
                        )
                    )
                    continue

                if kind == "skill":
                    ref = item.get("reference")
                    if isinstance(ref, dict) and ref.get("type") == "python":
                        unsupported_out.append(
                            UnsupportedItem(
                                category="rlm_spawn",
                                name=f"harness skill:{title}",
                                source_path=str(path),
                                details="Python harness skill reference (requires Prime rlm runtime)",
                                migration_hint="Port logic into a Hermes skill or tool manually.",
                            )
                        )
                        continue

                if not content:
                    continue

                clean_title, rc1 = sanitize_memory_text(" ".join(title.split()))
                clean_content, rc2 = sanitize_memory_text(content)
                redacted_total += rc1 + rc2
                if not clean_content:
                    continue

                prefix = f"[{kind}] {clean_title}: " if clean_title else f"[{kind}] "
                if session_id and entry_scope == "local":
                    prefix = f"[session:{sanitize_label(session_id)[:12]}] " + prefix
                rendered = f"{prefix}{clean_content}".strip()
                target = _classify_target(kind, clean_title, clean_content, path_hint)
                base_score = 0.95 if (kind == "memory" and entry_scope == "global") else (0.85 if entry_scope == "global" else 0.72)

                entries_out.append(
                    MemoryEntry(
                        target=target,
                        content=rendered,
                        source_kind=f"harness_{kind}",
                        source_path=str(path),
                        scope=entry_scope,
                        score=base_score,
                        timestamp=updated_at,
                        entry_hash=_entry_hash(rendered),
                        tags=[kind, entry_scope],
                    )
                )

    raw_refinements = data.get("refinements")
    if isinstance(raw_refinements, list):
        for ref_ev in raw_refinements:
            if not isinstance(ref_ev, dict):
                continue
            refinement_count += 1
            outcome = str(ref_ev.get("outcome") or "").strip()
            evidence = str(ref_ev.get("evidence") or "").strip()
            created_at = str(ref_ev.get("created_at") or "")
            summary_raw = outcome or evidence
            if not summary_raw or len(summary_raw) < 12:
                continue
            clean_summary, rc = sanitize_memory_text(summary_raw)
            redacted_total += rc
            if not clean_summary:
                continue
            rendered = f"[refinement] {clean_summary}"
            entries_out.append(
                MemoryEntry(
                    target="memory",
                    content=rendered,
                    source_kind="refinement",
                    source_path=str(path),
                    scope=scope,
                    score=0.68 if scope == "global" else 0.58,
                    timestamp=created_at,
                    entry_hash=_entry_hash(rendered),
                    tags=["refinement", scope],
                )
            )

    return entries_out, unsupported_out, redacted_total, refinement_count


def _parse_refinement_jsonl(
    path: Path,
    scope: str,
) -> tuple[list[MemoryEntry], int, int]:
    entries_out: list[MemoryEntry] = []
    redacted_total = 0
    count = 0
    try:
        lines = read_regular_text(path).splitlines()
    except (OSError, ValueError):
        return entries_out, redacted_total, count

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        count += 1
        summary = str(obj.get("summary") or "").strip()
        rationale = str(obj.get("rationale") or "").strip()
        applied_edits = obj.get("appliedEdits")
        if isinstance(applied_edits, list):
            for edit in applied_edits:
                if not isinstance(edit, dict) or not edit.get("applied"):
                    continue
                if edit.get("kind") in ("subagent", "factory"):
                    continue
                after = edit.get("after") if isinstance(edit.get("after"), dict) else {}
                title = str(after.get("title") or edit.get("title") or edit.get("id") or "").strip()
                content = str(after.get("content") or edit.get("content") or "").strip()
                if not content:
                    continue
                clean_title, rc1 = sanitize_memory_text(" ".join(title.split()))
                clean_content, rc2 = sanitize_memory_text(content)
                redacted_total += rc1 + rc2
                if not clean_content:
                    continue
                rendered = f"[refinement:{clean_title}] {clean_content}" if clean_title else f"[refinement] {clean_content}"
                entries_out.append(
                    MemoryEntry(
                        target=_classify_target("memory", clean_title, clean_content, ""),
                        content=rendered,
                        source_kind="refinement",
                        source_path=str(path),
                        scope=str(obj.get("scope") or scope),
                        score=0.70 if scope == "global" else 0.60,
                        timestamp=str(after.get("updated_at") or ""),
                        entry_hash=_entry_hash(rendered),
                        tags=["refinement_history", scope],
                    )
                )
        elif summary:
            text_raw = f"{summary}" + (f" ({rationale})" if rationale and rationale != summary else "")
            clean_text, rc = sanitize_memory_text(text_raw)
            redacted_total += rc
            if clean_text:
                rendered = f"[refinement] {clean_text}"
                entries_out.append(
                    MemoryEntry(
                        target="memory",
                        content=rendered,
                        source_kind="refinement",
                        source_path=str(path),
                        scope=str(obj.get("scope") or scope),
                        score=0.62,
                        entry_hash=_entry_hash(rendered),
                        tags=["refinement_history", scope],
                    )
                )

    return entries_out, redacted_total, count


def parse_harness_sources(
    global_harness_files: Iterable[Path],
    global_refinement_logs: Iterable[Path],
    local_harness_files: Iterable[tuple[str, Path]],
    local_refinement_logs: Iterable[tuple[str, Path]],
) -> tuple[list[MemoryEntry], list[UnsupportedItem], int, dict[str, int]]:
    """Parse all discovered global and per-session Continual Harness files."""
    entries: list[MemoryEntry] = []
    unsupported: list[UnsupportedItem] = []
    redacted_total = 0
    stats = {
        "global_harness_files": 0,
        "local_harness_files": 0,
        "refinement_logs": 0,
        "refinement_events": 0,
    }

    for path in global_harness_files:
        stats["global_harness_files"] += 1
        e, u, rc, rc_ev = _parse_harness_file(path, "global", None)
        entries.extend(e)
        unsupported.extend(u)
        redacted_total += rc
        stats["refinement_events"] += rc_ev

    for session_id, path in local_harness_files:
        stats["local_harness_files"] += 1
        e, u, rc, rc_ev = _parse_harness_file(path, "local", session_id)
        entries.extend(e)
        unsupported.extend(u)
        redacted_total += rc
        stats["refinement_events"] += rc_ev

    for path in global_refinement_logs:
        stats["refinement_logs"] += 1
        e, rc, cnt = _parse_refinement_jsonl(path, "global")
        entries.extend(e)
        redacted_total += rc
        stats["refinement_events"] += cnt

    for _session_id, path in local_refinement_logs:
        stats["refinement_logs"] += 1
        e, rc, cnt = _parse_refinement_jsonl(path, "local")
        entries.extend(e)
        redacted_total += rc
        stats["refinement_events"] += cnt

    return entries, unsupported, redacted_total, stats
