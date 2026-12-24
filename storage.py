"""Profile-scoped storage, atomic writes, §-delimited memory merge, tar.gz backup/restore, and sync state."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, Sequence

from .discovery import DiscoveryResult
from .mapper import (
    DEFAULT_MEMORY_CHAR_LIMIT,
    DEFAULT_USER_CHAR_LIMIT,
    ENTRY_DELIMITER,
    skill_tree_digest,
)
from .models import MemoryEntry, MemoryMergePlan, SkillPlan
from .security import is_credential_file, is_within_root, safe_relative_path, validate_tar_member_path

PLUGIN_NAME = "prime-importer"
SYNC_MANIFEST_NAME = "import-sync.json"


def resolve_hermes_home(override: Optional[Path] = None) -> Path:
    """Resolve active Hermes profile root from HERMES_HOME / hermes_constants."""
    if override is not None:
        return Path(override).expanduser().resolve(strict=False)
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()).resolve(strict=False)
    except Exception:
        env_home = (os.environ.get("HERMES_HOME") or "").strip()
        if env_home:
            return Path(env_home).expanduser().resolve(strict=False)
        return (Path.home() / ".hermes").resolve(strict=False)


def display_hermes_home_label(hermes_home: Path) -> str:
    try:
        from hermes_constants import display_hermes_home, get_hermes_home

        if Path(get_hermes_home()).resolve(strict=False) == hermes_home.resolve(strict=False):
            return str(display_hermes_home())
    except Exception:
        pass
    home_str = str(Path.home())
    target_str = str(hermes_home)
    if target_str == home_str or target_str.startswith(home_str + os.sep):
        return "~" + target_str[len(home_str):]
    return target_str


def resolve_plugin_data_dir(hermes_home: Path, *, create: bool = True) -> Path:
    """Return `<HERMES_HOME>/plugin-data/prime-importer` via `plugins.plugin_storage` when active."""
    try:
        from hermes_constants import get_hermes_home
        from plugins.plugin_storage import plugin_data_dir

        if Path(get_hermes_home()).resolve(strict=False) == hermes_home.resolve(strict=False):
            return Path(plugin_data_dir(PLUGIN_NAME))
    except Exception:
        pass
    data_dir = hermes_home / "plugin-data" / PLUGIN_NAME
    if create:
        data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _umask() -> int:
    current = os.umask(0)
    os.umask(current)
    return current


def atomic_write_text(path: Path, content: str) -> None:
    """Write *content* atomically via temp file + fsync + replace."""
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = target.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o666 & ~_umask()
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_")
    try:
        os.chmod(tmp_name, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def read_memory_limits(hermes_home: Path) -> tuple[int, int]:
    """Read `(memory_char_limit, user_char_limit)` from target profile's config.yaml."""
    cfg_path = hermes_home / "config.yaml"
    if not cfg_path.is_file():
        return DEFAULT_MEMORY_CHAR_LIMIT, DEFAULT_USER_CHAR_LIMIT
    raw = ""
    try:
        raw = cfg_path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return DEFAULT_MEMORY_CHAR_LIMIT, DEFAULT_USER_CHAR_LIMIT

    parsed: Any = None
    try:
        from hermes_yaml import safe_load

        parsed = safe_load(raw)
    except Exception:
        parsed = None

    if isinstance(parsed, dict):
        mem = parsed.get("memory")
        if isinstance(mem, dict):
            return (
                _coerce_limit(mem.get("memory_char_limit"), DEFAULT_MEMORY_CHAR_LIMIT),
                _coerce_limit(mem.get("user_char_limit"), DEFAULT_USER_CHAR_LIMIT),
            )

    # Lightweight stdlib fallback when running outside Hermes runtime.
    mem_limit = DEFAULT_MEMORY_CHAR_LIMIT
    user_limit = DEFAULT_USER_CHAR_LIMIT
    in_memory_block = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_memory_block = stripped == "memory:" or stripped.startswith("memory:")
            continue
        if in_memory_block and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.split("#", 1)[0].strip()
            if k == "memory_char_limit":
                mem_limit = _coerce_limit(v, mem_limit)
            elif k == "user_char_limit":
                user_limit = _coerce_limit(v, user_limit)
    return mem_limit, user_limit


def _coerce_limit(value: Any, default: int) -> int:
    try:
        num = int(value)
        return num if num > 0 else default
    except (TypeError, ValueError):
        return default


def read_memory_entries(path: Path) -> list[str]:
    """Read an existing Hermes `MEMORY.md` or `USER.md` split on `ENTRY_DELIMITER`."""
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    return [part.strip() for part in normalized.split(ENTRY_DELIMITER) if part.strip()]


def apply_memory_merge(plan: MemoryMergePlan) -> None:
    """Persist added entries to `MEMORY.md` / `USER.md` using `ENTRY_DELIMITER`."""
    if not plan.added_entries:
        return
    existing = read_memory_entries(plan.destination)
    combined = existing + [entry.content for entry in plan.added_entries]
    payload = ENTRY_DELIMITER.join(combined) + "\n"
    atomic_write_text(plan.destination, payload)


def _unique_timestamped_path(directory: Path, prefix: str, suffix: str) -> Path:
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    candidate = directory / f"{prefix}-{ts}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{prefix}-{ts}-{counter}{suffix}"
        counter += 1
    return candidate


def write_overflow_archive(
    data_dir: Path,
    overflow_memory: Sequence[MemoryEntry],
    overflow_user: Sequence[MemoryEntry],
) -> Optional[Path]:
    """Write overflow memory/user entries into `plugin_data_dir/archives/` so nothing is lost."""
    if not overflow_memory and not overflow_user:
        return None
    archives_dir = data_dir / "archives"
    archives_dir.mkdir(parents=True, exist_ok=True)
    archive_path = _unique_timestamped_path(archives_dir, "prime-overflow", ".md")
    lines = [
        "# Prime Agent Memory Overflow Archive",
        "",
        "Entries below exceeded Hermes's active character caps for `MEMORY.md` / `USER.md`.",
        "They are preserved here for manual review or search.",
        "",
    ]
    if overflow_user:
        lines.append("## Overflow User Profile Facts (`USER.md`)")
        lines.append("")
        for entry in overflow_user:
            lines.append(f"- **[{entry.source_kind}]** (score={entry.score:.2f}, source=`{entry.source_path}`)")
            lines.append(f"  {entry.content}")
        lines.append("")
    if overflow_memory:
        lines.append("## Overflow Agent & Project Notes (`MEMORY.md`)")
        lines.append("")
        for entry in overflow_memory:
            lines.append(f"- **[{entry.source_kind}]** (score={entry.score:.2f}, source=`{entry.source_path}`)")
            lines.append(f"  {entry.content}")
        lines.append("")
    atomic_write_text(archive_path, "\n".join(lines))
    return archive_path


def apply_skill_plan(plan: SkillPlan) -> None:
    """Copy/write one skill into `<HERMES_HOME>/skills/prime-imports/<name>` preserving verbatim body."""
    dest = plan.dest_dir
    if plan.action == "update" and dest.exists():
        # Stage in a temp sibling directory and swap cleanly.
        parent = dest.parent
        parent.mkdir(parents=True, exist_ok=True)
        backup_old = parent / f".tmp_old_{plan.name}_{int(time.time() * 1000)}"
        staging = parent / f".tmp_new_{plan.name}_{int(time.time() * 1000)}"
        try:
            _write_skill_dir(staging, plan)
            os.replace(dest, backup_old)
            os.replace(staging, dest)
            shutil.rmtree(backup_old, ignore_errors=True)
        except BaseException:
            if backup_old.exists() and not dest.exists():
                os.replace(backup_old, dest)
            shutil.rmtree(staging, ignore_errors=True)
            raise
    else:
        _write_skill_dir(dest, plan)


def _write_skill_dir(target_dir: Path, plan: SkillPlan) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target_dir / "SKILL.md", plan.raw_content)
    if plan.source_dir is None:
        return
    for src_file in plan.supporting_files:
        if is_credential_file(src_file):
            continue
        rel = safe_relative_path(src_file, plan.source_dir)
        if rel is None:
            continue
        dst_file = target_dir / rel
        if not is_within_root(dst_file, target_dir, follow_symlinks=False):
            continue
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)


def create_backup(hermes_home: Path, data_dir: Path) -> Optional[Path]:
    """Create a `.tar.gz` restore-point snapshot of memories and `skills/prime-imports` before apply."""
    targets = [
        hermes_home / "memories",
        hermes_home / "skills" / "prime-imports",
    ]
    files_to_pack: list[tuple[Path, str]] = []
    for target in targets:
        if not target.exists():
            continue
        for item in sorted(target.rglob("*")):
            if item.is_file() and not is_credential_file(item) and is_within_root(item, hermes_home):
                rel = item.relative_to(hermes_home).as_posix()
                files_to_pack.append((item, rel))
    if not files_to_pack:
        return None

    backups_dir = data_dir / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    archive_path = _unique_timestamped_path(backups_dir, "pre-prime-import", ".tar.gz")
    with tarfile.open(archive_path, "w:gz") as tar:
        for src, arcname in files_to_pack:
            tar.add(src, arcname=arcname, recursive=False)
        # Include a small metadata marker inside the archive.
        meta_bytes = json.dumps({"created_at": ts, "file_count": len(files_to_pack)}, indent=2).encode("utf-8")
        info = tarfile.TarInfo(name=".prime-importer-backup.json")
        info.size = len(meta_bytes)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(meta_bytes))
    return archive_path


def list_backups(data_dir: Path) -> list[Path]:
    backups_dir = data_dir / "backups"
    if not backups_dir.is_dir():
        return []
    return sorted(backups_dir.glob("pre-prime-import-*.tar.gz"), reverse=True)


def restore_backup(archive_path: Path, hermes_home: Path) -> list[str]:
    """Safely restore a `.tar.gz` backup created by `create_backup` into *hermes_home*."""
    if not archive_path.is_file():
        raise FileNotFoundError(f"Backup archive not found: {archive_path}")
    restored: list[str] = []
    with tarfile.open(archive_path, "r:gz") as tar:
        members = tar.getmembers()
        validated: list[tuple[tarfile.TarInfo, Path]] = []
        for member in members:
            if member.name == ".prime-importer-backup.json":
                continue
            if member.issym() or member.islnk():
                raise ValueError(f"Refusing symlink/hardlink in backup archive: {member.name!r}")
            if not member.isfile():
                continue
            dest = validate_tar_member_path(member.name, hermes_home)
            validated.append((member, dest))

        for member, dest in validated:
            extracted = tar.extractfile(member)
            if extracted is None:
                continue
            data = extracted.read()
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tmp_restore_")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, dest)
            except BaseException:
                Path(tmp_name).unlink(missing_ok=True)
                raise
            restored.append(str(dest))
    return restored


# ─── Incremental digest sync manifest (plugin_data_dir/import-sync.json) ──────


def sync_manifest_path(data_dir: Path) -> Path:
    return data_dir / SYNC_MANIFEST_NAME


def load_sync_manifest(data_dir: Path) -> dict[str, Any]:
    path = sync_manifest_path(data_dir)
    if not path.is_file():
        return {"version": 1, "sources": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError):
        return {"version": 1, "sources": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        return {"version": 1, "sources": {}}
    return data


def save_sync_manifest(data_dir: Path, manifest: dict[str, Any]) -> None:
    atomic_write_text(
        sync_manifest_path(data_dir),
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    )


def source_sync_key(agent_dir: Optional[Path], project_roots: Sequence[Path]) -> str:
    raw = json.dumps(
        {
            "agent_dir": str(agent_dir.resolve(strict=False)) if agent_dir else "",
            "projects": sorted(str(p.resolve(strict=False)) for p in project_roots),
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compute_discovery_digest(discovery: DiscoveryResult) -> str:
    """Compute a deterministic digest of all discovered non-credential Prime Agent files."""
    files: list[Path] = []
    for _scope, sdir in discovery.skill_dirs:
        if sdir.is_dir():
            for p in sorted(sdir.rglob("*")):
                if p.is_file() and not is_credential_file(p) and is_within_root(p, sdir):
                    files.append(p)
    files.extend(discovery.global_harness_files)
    files.extend(discovery.global_refinement_logs)
    files.extend(p for _sid, p in discovery.local_harness_files)
    files.extend(p for _sid, p in discovery.local_refinement_logs)
    files.extend(p for _gen, p in discovery.session_files)
    files.extend(p for _sc, p in discovery.settings_files)
    files.extend(p for _sc, p in discovery.agents_md_files)
    files.extend(discovery.cron_files)

    seen: set[Path] = set()
    h = hashlib.sha256()
    for p in sorted(files):
        resolved = p.resolve(strict=False)
        if resolved in seen or is_credential_file(resolved):
            continue
        seen.add(resolved)
        try:
            content_hash = hashlib.sha256(resolved.read_bytes()).hexdigest()
        except OSError:
            content_hash = "unreadable"
        h.update(f"{resolved}\0{content_hash}\0".encode("utf-8", "replace"))
    return h.hexdigest()


def update_sync_manifest_entry(
    data_dir: Path,
    *,
    discovery: DiscoveryResult,
    source_digest: str,
    overwrite: bool,
    include_disabled: bool,
    include_python_skills: bool,
    skills: Sequence[SkillPlan],
    existing_entry: Optional[dict[str, Any]] = None,
) -> None:
    manifest = load_sync_manifest(data_dir)
    key = source_sync_key(discovery.agent_dir, discovery.project_roots)
    entry = dict(existing_entry or manifest["sources"].get(key) or {})
    imported_skills: dict[str, Optional[str]] = dict(entry.get("imported_skills") or {})
    for s in skills:
        if s.status == "imported" and s.dest_dir.exists():
            imported_skills[s.name] = skill_tree_digest(s.dest_dir)
    had_error = any(s.status == "error" for s in skills)
    entry.update(
        {
            "agent_dir": str(discovery.agent_dir) if discovery.agent_dir else "",
            "project_roots": [str(p) for p in discovery.project_roots],
            "overwrite": bool(overwrite),
            "include_disabled": bool(include_disabled),
            "include_python_skills": bool(include_python_skills),
            "last_import": int(time.time()),
            "imported_skills": dict(sorted(imported_skills.items())),
        }
    )
    if had_error:
        entry.pop("digest", None)
    else:
        entry["digest"] = source_digest
    manifest["sources"][key] = entry
    save_sync_manifest(data_dir, manifest)
