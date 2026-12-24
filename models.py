"""Typed data models for prime-importer discovery, planning, and reporting."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class SourceItem:
    """Any discovered Prime Agent artifact before parsing."""

    kind: str  # skill | harness_entry | refinement | session | unsupported
    scope: str  # global | project | session | rlm_child
    source_path: Path
    title: str
    digest: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SkillPlan:
    """Planned or executed migration for one Prime Agent skill."""

    name: str
    description: str
    source_path: Path
    source_dir: Optional[Path]
    dest_dir: Path
    scope: str  # global | project | agents
    is_python_backed: bool = False
    python_markers: list[str] = field(default_factory=list)
    disable_model_invocation: bool = False
    frontmatter_warnings: list[str] = field(default_factory=list)
    raw_content: str = ""
    body: str = ""
    supporting_files: list[Path] = field(default_factory=list)
    digest: str = ""
    action: str = "create"  # create | update | skip | conflict | block
    status: str = "pending"  # pending | imported | skipped | conflict | blocked | error
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "source_path": str(self.source_path),
            "dest_dir": str(self.dest_dir),
            "scope": self.scope,
            "is_python_backed": self.is_python_backed,
            "python_markers": list(self.python_markers),
            "disable_model_invocation": self.disable_model_invocation,
            "frontmatter_warnings": list(self.frontmatter_warnings),
            "action": self.action,
            "status": self.status,
            "reason": self.reason,
            "digest": self.digest,
        }


@dataclass
class MemoryEntry:
    """A single candidate entry destined for MEMORY.md, USER.md, or overflow archive."""

    target: str  # memory | user
    content: str
    source_kind: str
    source_path: str
    scope: str = "global"
    score: float = 0.0
    timestamp: str = ""
    entry_hash: str = ""
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Conflict:
    """Destination conflict surfaced during preview or apply."""

    kind: str
    name: str
    source_path: str
    destination_path: str
    reason: str
    resolution: str = "skip"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UnsupportedItem:
    """Report-only Prime Agent feature or config artifact with no 1:1 Hermes target."""

    category: str
    name: str
    source_path: str
    details: str
    migration_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MemoryMergePlan:
    """Planned or applied merge against MEMORY.md or USER.md."""

    target: str  # memory | user
    destination: Path
    cap: int
    warning_threshold: int
    existing_count: int = 0
    existing_chars: int = 0
    added_entries: list[MemoryEntry] = field(default_factory=list)
    duplicate_count: int = 0
    overflow_entries: list[MemoryEntry] = field(default_factory=list)
    final_chars: int = 0
    usage_ratio: float = 0.0
    near_cap_warning: bool = False
    archive_path: Optional[Path] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "destination": str(self.destination),
            "cap": self.cap,
            "warning_threshold": self.warning_threshold,
            "existing_count": self.existing_count,
            "existing_chars": self.existing_chars,
            "added_count": len(self.added_entries),
            "added_entries": [e.to_dict() for e in self.added_entries],
            "duplicate_count": self.duplicate_count,
            "overflow_count": len(self.overflow_entries),
            "final_chars": self.final_chars,
            "usage_ratio": round(self.usage_ratio, 4),
            "near_cap_warning": self.near_cap_warning,
            "archive_path": str(self.archive_path) if self.archive_path else None,
        }


@dataclass
class Report:
    """Top-level migration preview or execution report."""

    source_root: str
    project_roots: list[str]
    target_root: str
    plugin_data_dir: str
    dry_run: bool = True
    sync_mode: bool = False
    skills: list[SkillPlan] = field(default_factory=list)
    memory_plan: Optional[MemoryMergePlan] = None
    user_plan: Optional[MemoryMergePlan] = None
    unsupported: list[UnsupportedItem] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    redacted_count: int = 0
    excluded_secret_files: list[str] = field(default_factory=list)
    backup_path: Optional[str] = None
    archive_paths: list[str] = field(default_factory=list)
    session_stats: dict[str, int] = field(default_factory=dict)
    harness_stats: dict[str, int] = field(default_factory=dict)
    summary: dict[str, int] = field(default_factory=dict)

    def compute_summary(self) -> dict[str, int]:
        skill_counts = {
            "skills_imported": sum(1 for s in self.skills if s.status == "imported"),
            "skills_would_import": sum(1 for s in self.skills if s.status == "pending" and s.action in ("create", "update")),
            "skills_skipped": sum(1 for s in self.skills if s.status == "skipped"),
            "skills_conflict": sum(1 for s in self.skills if s.status == "conflict"),
            "skills_blocked": sum(1 for s in self.skills if s.status == "blocked"),
            "skills_error": sum(1 for s in self.skills if s.status == "error"),
        }
        mem_added = len(self.memory_plan.added_entries) if self.memory_plan else 0
        user_added = len(self.user_plan.added_entries) if self.user_plan else 0
        mem_over = len(self.memory_plan.overflow_entries) if self.memory_plan else 0
        user_over = len(self.user_plan.overflow_entries) if self.user_plan else 0
        self.summary = {
            **skill_counts,
            "memory_entries_added": mem_added,
            "user_entries_added": user_added,
            "memory_overflow_archived": mem_over + user_over,
            "unsupported_items": len(self.unsupported),
            "conflicts": len(self.conflicts),
            "warnings": len(self.warnings),
            "redacted_secrets": self.redacted_count,
        }
        return self.summary

    def to_dict(self) -> dict[str, Any]:
        self.compute_summary()
        return {
            "source_root": self.source_root,
            "project_roots": list(self.project_roots),
            "target_root": self.target_root,
            "plugin_data_dir": self.plugin_data_dir,
            "dry_run": self.dry_run,
            "sync_mode": self.sync_mode,
            "summary": dict(self.summary),
            "skills": [s.to_dict() for s in self.skills],
            "memory_plan": self.memory_plan.to_dict() if self.memory_plan else None,
            "user_plan": self.user_plan.to_dict() if self.user_plan else None,
            "unsupported": [u.to_dict() for u in self.unsupported],
            "conflicts": [c.to_dict() for c in self.conflicts],
            "warnings": list(self.warnings),
            "redacted_count": self.redacted_count,
            "excluded_secret_files": list(self.excluded_secret_files),
            "backup_path": self.backup_path,
            "archive_paths": list(self.archive_paths),
            "session_stats": dict(self.session_stats),
            "harness_stats": dict(self.harness_stats),
        }
