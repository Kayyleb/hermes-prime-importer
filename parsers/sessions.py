"""Read-only parser for Prime Agent append-only JSONL sessions and RLM child trees."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

from ..models import MemoryEntry, UnsupportedItem
from ..security import open_regular_text, sanitize_label, sanitize_memory_text

_USER_PROFILE_CUE_RE = re.compile(
    r"\b(?:my name is|call me|i prefer|i always|i use|i'm a|i am a|my timezone|please always respond)\b",
    re.IGNORECASE,
)
_DURABLE_RULE_CUE_RE = re.compile(
    r"\b(?:always use|never use|do not use|don't use|prefer |convention:|rule:|remember that|project uses)\b",
    re.IGNORECASE,
)


def _entry_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _extract_text_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                txt = str(block.get("text") or "").strip()
                if txt:
                    parts.append(txt)
            elif isinstance(block, str) and block.strip():
                parts.append(block.strip())
        return "\n".join(parts).strip()
    return ""


def _parse_single_session(generation: str, path: Path) -> tuple[list[MemoryEntry], list[UnsupportedItem], int, dict[str, Any]]:
    entries: list[MemoryEntry] = []
    unsupported: list[UnsupportedItem] = []
    redacted_total = 0
    meta: dict[str, Any] = {
        "generation": generation,
        "session_id": sanitize_label(path.stem),
        "cwd": "",
        "name": "",
        "rlm_depth": 0,
        "parent_session": "",
        "compactions": 0,
        "user_messages": 0,
    }
    rlm_spawn_seen = False

    try:
        with open_regular_text(path) as handle:
            for raw_line in handle:
                stripped = raw_line.strip()
                if not stripped:
                    continue
                try:
                    row = json.loads(stripped)
                except ValueError:
                    # Tolerate torn tail lines in append-only JSONL.
                    continue
                if not isinstance(row, dict):
                    continue

                rtype = row.get("type")
                ts = str(row.get("timestamp") or "")

                if rtype == "session":
                    meta["session_id"] = sanitize_label(str(row.get("id") or meta["session_id"]))
                    meta["cwd"] = str(row.get("cwd") or "")
                    meta["parent_session"] = str(row.get("parentSession") or "")
                    if isinstance(row.get("rlmDepth"), int):
                        meta["rlm_depth"] = row["rlmDepth"]
                    continue

                if rtype == "session_info":
                    if row.get("name"):
                        meta["name"] = sanitize_label(str(row["name"]))
                    continue

                # Strictly ignore raw tool output / execution heartbeat noise.
                if rtype in ("tool_started", "tool_progress"):
                    if row.get("toolName") in ("python_repl", "rlm_spawn") and "rlm.spawn" in json.dumps(row.get("args") or {}):
                        rlm_spawn_seen = True
                    continue

                if rtype == "compaction":
                    meta["compactions"] += 1
                    summary = str(row.get("summary") or "").strip()
                    if summary:
                        clean, rc = sanitize_memory_text(summary)
                        redacted_total += rc
                        if clean:
                            label = meta["name"] or meta["session_id"][:12]
                            rendered = f"[session:{label} compaction] {clean}"
                            entries.append(
                                MemoryEntry(
                                    target="memory",
                                    content=rendered,
                                    source_kind="session_compaction",
                                    source_path=str(path),
                                    scope="rlm_child" if generation == "rlm_child" else "session",
                                    score=0.74 if generation != "rlm_child" else 0.55,
                                    timestamp=ts,
                                    entry_hash=_entry_hash(rendered),
                                    tags=["session", generation, "compaction"],
                                )
                            )
                    continue

                if rtype == "branch_summary":
                    summary = str(row.get("summary") or "").strip()
                    if summary:
                        clean, rc = sanitize_memory_text(summary)
                        redacted_total += rc
                        if clean:
                            label = meta["name"] or meta["session_id"][:12]
                            rendered = f"[session:{label} branch] {clean}"
                            entries.append(
                                MemoryEntry(
                                    target="memory",
                                    content=rendered,
                                    source_kind="session_branch",
                                    source_path=str(path),
                                    scope="rlm_child" if generation == "rlm_child" else "session",
                                    score=0.66 if generation != "rlm_child" else 0.50,
                                    timestamp=ts,
                                    entry_hash=_entry_hash(rendered),
                                    tags=["session", generation, "branch_summary"],
                                )
                            )
                    continue

                if rtype == "custom":
                    ctype = str(row.get("customType") or "")
                    data = row.get("data")
                    if ctype == "thread_goal_state" and isinstance(data, dict):
                        objective = str(data.get("objective") or "").strip()
                        status = str(data.get("status") or "unknown")
                        if objective:
                            clean_obj, rc = sanitize_memory_text(objective)
                            redacted_total += rc
                            unsupported.append(
                                UnsupportedItem(
                                    category="thread_goal",
                                    name=f"goal:{meta['session_id'][:12]}",
                                    source_path=str(path),
                                    details=f"status={status}; objective={clean_obj[:140]}",
                                    migration_hint="Hermes does not import Prime persistent thread goals; convert active objectives into tasks or cron prompts.",
                                )
                            )
                    elif ctype == "prime-agent.refinement" and isinstance(data, dict):
                        summary = str(data.get("summary") or "").strip()
                        if summary:
                            clean, rc = sanitize_memory_text(summary)
                            redacted_total += rc
                            if clean:
                                rendered = f"[session-refinement] {clean}"
                                entries.append(
                                    MemoryEntry(
                                        target="memory",
                                        content=rendered,
                                        source_kind="refinement",
                                        source_path=str(path),
                                        scope="session",
                                        score=0.64,
                                        timestamp=ts,
                                        entry_hash=_entry_hash(rendered),
                                        tags=["session", "refinement"],
                                    )
                                )
                    continue

                if rtype == "custom_message":
                    ctype = str(row.get("customType") or "")
                    if ctype in ("refinement_outcome", "refinement_notice"):
                        txt = _extract_text_content(row.get("content"))
                        if txt:
                            clean, rc = sanitize_memory_text(txt)
                            redacted_total += rc
                            if clean:
                                rendered = f"[session-refinement] {clean}"
                                entries.append(
                                    MemoryEntry(
                                        target="memory",
                                        content=rendered,
                                        source_kind="refinement",
                                        source_path=str(path),
                                        scope="session",
                                        score=0.60,
                                        timestamp=ts,
                                        entry_hash=_entry_hash(rendered),
                                        tags=["session", ctype],
                                    )
                                )
                    continue

                if rtype == "message":
                    msg = row.get("message")
                    if not isinstance(msg, dict):
                        continue
                    role = msg.get("role")
                    # Strictly ignore raw tool output and bash stdout.
                    if role in ("toolResult", "bashExecution"):
                        continue
                    if role == "compactionSummary":
                        meta["compactions"] += 1
                        summary = str(msg.get("summary") or "").strip()
                        if summary:
                            clean, rc = sanitize_memory_text(summary)
                            redacted_total += rc
                            if clean:
                                label = meta["name"] or meta["session_id"][:12]
                                rendered = f"[session:{label} compaction] {clean}"
                                entries.append(
                                    MemoryEntry(
                                        target="memory",
                                        content=rendered,
                                        source_kind="session_compaction",
                                        source_path=str(path),
                                        scope="rlm_child" if generation == "rlm_child" else "session",
                                        score=0.74 if generation != "rlm_child" else 0.55,
                                        timestamp=ts,
                                        entry_hash=_entry_hash(rendered),
                                        tags=["session", generation, "compactionSummary"],
                                    )
                                )
                        continue
                    if role == "branchSummary":
                        summary = str(msg.get("summary") or "").strip()
                        if summary:
                            clean, rc = sanitize_memory_text(summary)
                            redacted_total += rc
                            if clean:
                                label = meta["name"] or meta["session_id"][:12]
                                rendered = f"[session:{label} branch] {clean}"
                                entries.append(
                                    MemoryEntry(
                                        target="memory",
                                        content=rendered,
                                        source_kind="session_branch",
                                        source_path=str(path),
                                        scope="rlm_child" if generation == "rlm_child" else "session",
                                        score=0.66,
                                        timestamp=ts,
                                        entry_hash=_entry_hash(rendered),
                                        tags=["session", generation, "branchSummary"],
                                    )
                                )
                        continue
                    if role == "assistant":
                        content = msg.get("content")
                        if isinstance(content, list):
                            for blk in content:
                                if isinstance(blk, dict) and blk.get("type") == "toolCall":
                                    args_str = json.dumps(blk.get("arguments") or {})
                                    if "rlm.spawn" in args_str:
                                        rlm_spawn_seen = True
                        continue
                    if role == "user":
                        meta["user_messages"] += 1
                        txt = _extract_text_content(msg.get("content"))
                        if not txt or "```" in txt or len(txt) > 320:
                            continue
                        is_user_pref = bool(_USER_PROFILE_CUE_RE.search(txt))
                        is_rule = bool(_DURABLE_RULE_CUE_RE.search(txt))
                        if not (is_user_pref or is_rule):
                            continue
                        clean, rc = sanitize_memory_text(txt)
                        redacted_total += rc
                        if not clean:
                            continue
                        target = "user" if is_user_pref else "memory"
                        entries.append(
                            MemoryEntry(
                                target=target,
                                content=clean,
                                source_kind="session_user_fact",
                                source_path=str(path),
                                scope="session",
                                score=0.78 if is_user_pref else 0.65,
                                timestamp=ts,
                                entry_hash=_entry_hash(clean),
                                tags=["session", "user_statement"],
                            )
                        )
    except (OSError, ValueError):
        return entries, unsupported, redacted_total, meta

    if rlm_spawn_seen:
        unsupported.append(
            UnsupportedItem(
                category="rlm_spawn",
                name=f"rlm.spawn in {meta['session_id'][:12]}",
                source_path=str(path),
                details="Session invoked recursive rlm.spawn subagents",
                migration_hint="Hermes uses delegate_task/subagents rather than Prime's Python rlm.spawn kernel.",
            )
        )

    return entries, unsupported, redacted_total, meta


def parse_session_sources(
    session_files: Iterable[tuple[str, Path]],
) -> tuple[list[MemoryEntry], list[UnsupportedItem], int, dict[str, int]]:
    """Parse all discovered Prime Agent session files across all storage generations."""
    entries: list[MemoryEntry] = []
    unsupported: list[UnsupportedItem] = []
    redacted_total = 0
    stats = {
        "total_sessions": 0,
        "gen1_root": 0,
        "gen2_cwd_subdir": 0,
        "gen3_flat": 0,
        "rlm_child": 0,
        "compactions": 0,
    }

    for generation, path in session_files:
        stats["total_sessions"] += 1
        stats[generation] = stats.get(generation, 0) + 1
        e, u, rc, meta = _parse_single_session(generation, path)
        entries.extend(e)
        unsupported.extend(u)
        redacted_total += rc
        stats["compactions"] += int(meta.get("compactions", 0))

    return entries, unsupported, redacted_total, stats
