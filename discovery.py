"""Multi-generation Prime Agent directory and session tree discovery (strictly read-only)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .security import is_credential_file, open_regular_text, unsafe_reason

_NON_SESSION_ROOT_JSONL = frozenset({
    "telemetry.jsonl",
    "refinement_history.jsonl",
    "refinements.jsonl",
    "inbox.jsonl",
})


@dataclass
class DiscoveryResult:
    """All Prime Agent locations discovered on disk."""

    agent_dir: Optional[Path] = None
    sessions_dir: Optional[Path] = None
    project_roots: list[Path] = field(default_factory=list)
    skill_dirs: list[tuple[str, Path]] = field(default_factory=list)  # (scope, dir)
    global_harness_files: list[Path] = field(default_factory=list)
    global_refinement_logs: list[Path] = field(default_factory=list)
    local_harness_files: list[tuple[str, Path]] = field(default_factory=list)  # (session_id, path)
    local_refinement_logs: list[tuple[str, Path]] = field(default_factory=list)
    session_files: list[tuple[str, Path]] = field(default_factory=list)  # (generation, path)
    settings_files: list[tuple[str, Path]] = field(default_factory=list)
    agents_md_files: list[tuple[str, Path]] = field(default_factory=list)
    cron_files: list[Path] = field(default_factory=list)
    excluded_secret_files: list[Path] = field(default_factory=list)
    rejected_paths: list[tuple[Path, str]] = field(default_factory=list)  # (path, reason), never opened


def resolve_prime_agent_dir(explicit_source: Optional[Path] = None) -> Optional[Path]:
    """Resolve Prime Agent's root directory (explicit -> env override -> ~/.prime/agent)."""
    if explicit_source is not None:
        candidate = Path(explicit_source).expanduser()
        return candidate.resolve(strict=False) if candidate.exists() else None
    env_dir = (os.environ.get("PRIME_AGENT_CODING_AGENT_DIR") or "").strip()
    if env_dir:
        candidate = Path(env_dir).expanduser()
        return candidate.resolve(strict=False) if candidate.exists() else None
    default_dir = Path.home() / ".prime" / "agent"
    return default_dir.resolve(strict=False) if default_dir.exists() else None


def resolve_prime_sessions_dir(agent_dir: Optional[Path]) -> Optional[Path]:
    """Resolve Prime Agent's sessions root ($PRIME_AGENT_SESSION_DIR or <agent_dir>/sessions)."""
    env_dir = (os.environ.get("PRIME_AGENT_SESSION_DIR") or "").strip()
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if candidate.is_dir():
            return candidate.resolve(strict=False)
    if agent_dir is not None:
        candidate = agent_dir / "sessions"
        if unsafe_reason(candidate, agent_dir) is None and candidate.is_dir():
            return candidate
    return None


def _looks_like_session_jsonl(path: Path) -> bool:
    """Return True iff *path* starts with a parseable Prime Agent session header JSON line."""
    if path.suffix.lower() != ".jsonl" or path.name in _NON_SESSION_ROOT_JSONL:
        return False
    try:
        with open_regular_text(path) as handle:
            for _ in range(5):
                line = handle.readline(65_536)
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                obj = json.loads(stripped)
                return isinstance(obj, dict) and obj.get("type") == "session"
    except (OSError, ValueError):
        return False
    return False


def _find_git_root(start_dir: Path) -> Optional[Path]:
    current = start_dir.resolve(strict=False)
    while True:
        if (current / ".git").exists():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _collect_ancestor_agents_skills(project_dir: Path) -> list[Path]:
    """Mirror Prime Agent's `collect_ancestor_agents_skill_dirs`: project up to git root (or fs root)."""
    dirs: list[Path] = []
    start = project_dir.resolve(strict=False)
    git_root = _find_git_root(start)
    current = start
    while True:
        candidate = current / ".agents" / "skills"
        if candidate.is_dir():
            dirs.append(candidate)
        if git_root is not None and current == git_root:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return dirs


def _collect_context_files(directory: Path) -> list[Path]:
    found: list[Path] = []
    for name in ("AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD"):
        candidate = directory / name
        if os.path.lexists(candidate):
            found.append(candidate)
            break
    return found


def _scan_credentials_shallow(root: Path, excluded: list[Path]) -> None:
    """Record credential filenames present in *root* without reading their bytes."""
    if not root.is_dir():
        return
    try:
        for child in sorted(root.iterdir()):
            if child.is_file() and is_credential_file(child):
                excluded.append(child)
    except OSError:
        return


def discover_prime_agent(
    source_dir: Optional[Path] = None,
    project_dirs: Iterable[Path] = (),
) -> DiscoveryResult:
    """Discover all Prime Agent directories, skills, harness stores, and session generations."""
    result = DiscoveryResult()
    agent_dir = resolve_prime_agent_dir(source_dir)
    result.agent_dir = agent_dir
    seen_skill_dirs: set[Path] = set()
    seen_sessions: set[Path] = set()

    # Every root below is already resolved, so a path that passes has no link anywhere in it.
    def accepted(path: Path, root: Path) -> bool:
        """True if *path* exists and is safe to use; records why when it is refused."""
        if not os.path.lexists(path):
            return False
        reason = unsafe_reason(path, root)
        if reason is not None:
            if (path, reason) not in result.rejected_paths:
                result.rejected_paths.append((path, reason))
            return False
        return True

    def accepted_file(path: Path, root: Path) -> bool:
        return accepted(path, root) and path.is_file()

    def add_skill_dir(scope: str, path: Path, root: Path) -> None:
        if accepted(path, root) and path.is_dir() and path not in seen_skill_dirs:
            seen_skill_dirs.add(path)
            result.skill_dirs.append((scope, path))

    def add_session(generation: str, path: Path, root: Path) -> None:
        if path in seen_sessions or not accepted_file(path, root):
            return
        if _looks_like_session_jsonl(path):
            seen_sessions.add(path)
            result.session_files.append((generation, path))

    if agent_dir is not None and agent_dir.is_dir():
        _scan_credentials_shallow(agent_dir, result.excluded_secret_files)
        add_skill_dir("global", agent_dir / "skills", agent_dir)

        # Global settings & AGENTS.md
        settings_path = agent_dir / "settings.json"
        if accepted_file(settings_path, agent_dir):
            result.settings_files.append(("global", settings_path))
        for ctx_file in _collect_context_files(agent_dir):
            if not accepted_file(ctx_file, agent_dir):
                continue
            result.agents_md_files.append(("global", ctx_file))

        # Global Continual Harness state (current + legacy 0.10.5 orphan paths)
        for path in (
            agent_dir / "harness" / "harness_state.json",
            agent_dir / "harness_state.json",
        ):
            if accepted_file(path, agent_dir):
                result.global_harness_files.append(path)

        for path in (
            agent_dir / "harness" / "refinement_history.jsonl",
            agent_dir / "harness" / "refinements.jsonl",
            agent_dir / "refinement_history.jsonl",
        ):
            if accepted_file(path, agent_dir):
                result.global_refinement_logs.append(path)

        # Cron jobs (global fallback)
        cron_global = agent_dir / "cron-jobs.json"
        if accepted_file(cron_global, agent_dir):
            result.cron_files.append(cron_global)

        # Generation 1: legacy root JSONL files directly under ~/.prime/agent/
        try:
            for child in sorted(agent_dir.iterdir()):
                if child.suffix.lower() == ".jsonl":
                    add_session("gen1_root", child, agent_dir)
        except OSError:
            pass

        # Sessions directory: Generation 3 (flat) & Generation 2 (per-cwd subdirs)
        sessions_dir = resolve_prime_sessions_dir(agent_dir)
        result.sessions_dir = sessions_dir
        if sessions_dir is None:
            accepted(agent_dir / "sessions", agent_dir)  # records a refused link
        if sessions_dir is not None and sessions_dir.is_dir():
            # Legacy shared local harness file (<sessions_dir>/harness/harness_state.json)
            legacy_shared_harness = sessions_dir / "harness" / "harness_state.json"
            if accepted_file(legacy_shared_harness, sessions_dir):
                result.local_harness_files.append(("shared_legacy", legacy_shared_harness))

            try:
                for entry in sorted(sessions_dir.iterdir()):
                    if entry.suffix.lower() == ".jsonl" and not entry.is_dir():
                        add_session("gen3_flat", entry, sessions_dir)
                    elif (
                        entry.is_dir()
                        and not entry.name.startswith(".")
                        and entry.name != "harness"
                        and accepted(entry, sessions_dir)
                    ):
                        for sub_entry in sorted(entry.iterdir()):
                            if sub_entry.suffix.lower() == ".jsonl":
                                add_session("gen2_cwd_subdir", sub_entry, sessions_dir)
            except OSError:
                pass

        # Per-session artifacts: local harness_state, refinement_history, scheduled jobs, and RLM child sessions
        artifacts_dir = agent_dir / "session-artifacts"
        if accepted(artifacts_dir, agent_dir) and artifacts_dir.is_dir():
            try:
                for session_art in sorted(artifacts_dir.iterdir()):
                    if not session_art.is_dir() or not accepted(session_art, artifacts_dir):
                        continue
                    session_id = session_art.name
                    local_h = session_art / "harness" / "harness_state.json"
                    if accepted_file(local_h, artifacts_dir):
                        result.local_harness_files.append((session_id, local_h))
                    local_r = session_art / "harness" / "refinement_history.jsonl"
                    if accepted_file(local_r, artifacts_dir):
                        result.local_refinement_logs.append((session_id, local_r))
                    sched = session_art / "scheduled-jobs.json"
                    if accepted_file(sched, artifacts_dir):
                        result.cron_files.append(sched)
            except OSError:
                pass

            # Walk session-artifacts/** for RLM child session JSONL files
            for dirpath, dirnames, filenames in os.walk(artifacts_dir, followlinks=False):
                dirnames.sort()
                # Skip harness dir when looking for child session transcripts
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "harness"]
                folder = Path(dirpath)
                for fname in sorted(filenames):
                    if fname.endswith(".jsonl"):
                        add_session("rlm_child", folder / fname, artifacts_dir)

    # Project-local discovery (.prime/agent/skills, .agents/skills, settings.json, AGENTS.md)
    seen_projects: set[Path] = set()
    for raw_proj in project_dirs:
        proj = Path(raw_proj).expanduser().resolve(strict=False)
        if not proj.is_dir() or proj in seen_projects:
            continue
        seen_projects.add(proj)
        result.project_roots.append(proj)

        _scan_credentials_shallow(proj, result.excluded_secret_files)
        if accepted(proj / ".prime" / "agent", proj):
            _scan_credentials_shallow(proj / ".prime" / "agent", result.excluded_secret_files)

        add_skill_dir("project", proj / ".prime" / "agent" / "skills", proj)
        for agents_dir in _collect_ancestor_agents_skills(proj):
            add_skill_dir("agents", agents_dir, agents_dir.parent.parent)

        proj_settings = proj / ".prime" / "agent" / "settings.json"
        if accepted_file(proj_settings, proj):
            result.settings_files.append(("project", proj_settings))

        for ctx_file in _collect_context_files(proj):
            if not accepted_file(ctx_file, proj):
                continue
            result.agents_md_files.append(("project", ctx_file))

    return result
