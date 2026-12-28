"""Profile-scoped storage, atomic writes, §-delimited memory merge, tar.gz backup/restore, and sync state."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import tarfile
import tempfile
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Optional, Sequence

from .discovery import DiscoveryResult
from .mapper import (
    DEFAULT_MEMORY_CHAR_LIMIT,
    DEFAULT_USER_CHAR_LIMIT,
    ENTRY_DELIMITER,
    skill_tree_digest,
)
from .models import MemoryEntry, MemoryMergePlan, SkillPlan, StalePlanError
from .security import (
    BACKUP_MEMORY_MEMBERS,
    UnsafePathError,
    ensure_unlinked,
    open_regular,
    read_regular_bytes,
    read_regular_text,
    redact_metadata,
    unsafe_reason,
    validate_backup_member,
)

PLUGIN_NAME = "prime-importer"
SYNC_MANIFEST_NAME = "import-sync.json"
BACKUP_MARKER = ".prime-importer-backup.json"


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
    """Return `<HERMES_HOME>/plugin-data/prime-importer`, created via `plugins.plugin_storage` when active."""
    data_dir = hermes_home / "plugin-data" / PLUGIN_NAME
    ensure_unlinked(data_dir, hermes_home)
    if not create:
        return data_dir
    try:
        from hermes_constants import get_hermes_home
        from plugins.plugin_storage import plugin_data_dir

        if Path(get_hermes_home()).resolve(strict=False) == hermes_home.resolve(strict=False):
            plugin_data_dir(PLUGIN_NAME)
    except Exception:
        pass
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def check_destinations(hermes_home: Path) -> None:
    """Refuse a profile whose importer-owned paths are links, before any of them is read."""
    data_dir = hermes_home / "plugin-data" / PLUGIN_NAME
    for path in (
        hermes_home / "memories" / "MEMORY.md",
        hermes_home / "memories" / "USER.md",
        hermes_home / "skills" / "prime-imports",
        data_dir / "backups",
        data_dir / "archives",
        data_dir / SYNC_MANIFEST_NAME,
    ):
        ensure_unlinked(path, hermes_home)


def _umask() -> int:
    current = os.umask(0)
    os.umask(current)
    return current


def atomic_write(path: Path, data: bytes, *, root: Path, mode: Optional[int] = None) -> None:
    """Replace *path* atomically (temp file + fsync + rename) without following a link below *root*.

    *mode* defaults to the current mode of the file, or the umask default for a new one.
    """
    ensure_unlinked(path, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = stat.S_IMODE(path.lstat().st_mode)
        except FileNotFoundError:
            mode = 0o666 & ~_umask()
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def read_memory_limits(hermes_home: Path) -> tuple[int, int]:
    """Read `(memory_char_limit, user_char_limit)` from target profile's config.yaml."""
    cfg_path = hermes_home / "config.yaml"
    try:
        raw = read_regular_text(cfg_path, hermes_home)
    except (OSError, ValueError):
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
    try:
        raw = read_regular_text(path, path.parent.parent)
    except FileNotFoundError:
        return []
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    return [part.strip() for part in normalized.split(ENTRY_DELIMITER) if part.strip()]


def apply_memory_merge(plan: MemoryMergePlan) -> None:
    """Persist added entries to `MEMORY.md` / `USER.md` using `ENTRY_DELIMITER`."""
    if not plan.added_entries:
        return
    existing = read_memory_entries(plan.destination)
    if existing != plan.existing_entries:
        raise StalePlanError(f"{plan.destination.name} changed since the preview; run the command again")
    combined = existing + [entry.content for entry in plan.added_entries]
    payload = ENTRY_DELIMITER.join(combined) + "\n"
    atomic_write(plan.destination, payload.encode("utf-8"), root=plan.destination.parent.parent)


def _create_private_file(data_dir: Path, folder: str, prefix: str, suffix: str) -> tuple[BinaryIO, Path]:
    """Create a new owner-only file in an owner-only folder; never reuses or follows an existing path."""
    directory = data_dir / folder
    ensure_unlinked(directory, data_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)  # tightens a folder that version 0.1.0 created
    ts = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    counter = 0
    while True:
        path = directory / f"{prefix}-{ts}{f'-{counter}' if counter else ''}{suffix}"
        try:
            return os.fdopen(os.open(path, flags, 0o600), "wb"), path
        except FileExistsError:
            counter += 1


def write_overflow_archive(
    data_dir: Path,
    overflow_memory: Sequence[MemoryEntry],
    overflow_user: Sequence[MemoryEntry],
) -> Optional[Path]:
    """Write overflow memory/user entries into `plugin_data_dir/archives/` so nothing is lost."""
    if not overflow_memory and not overflow_user:
        return None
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
            lines.extend(_overflow_lines(entry))
        lines.append("")
    if overflow_memory:
        lines.append("## Overflow Agent & Project Notes (`MEMORY.md`)")
        lines.append("")
        for entry in overflow_memory:
            lines.extend(_overflow_lines(entry))
        lines.append("")
    handle, archive_path = _create_private_file(data_dir, "archives", "prime-overflow", ".md")
    try:
        with handle:
            handle.write("\n".join(lines).encode("utf-8"))
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise
    return archive_path


def _overflow_lines(entry: MemoryEntry) -> list[str]:
    source = redact_metadata(entry.source_path).replace("`", "'").replace("\n", " ")
    return [f"- **[{entry.source_kind}]** (score={entry.score:.2f}, source=`{source}`)", f"  {entry.content}"]


def apply_skill_plan(plan: SkillPlan) -> None:
    """Write one skill into `<HERMES_HOME>/skills/prime-imports/<name>`, exactly as previewed.

    The skill is built in a temporary sibling directory and swapped in, so a failure or a source
    that changed after the preview leaves the destination as it was.
    """
    dest = plan.dest_dir
    parent = dest.parent
    ensure_unlinked(dest, parent)
    parent.mkdir(parents=True, exist_ok=True)
    if skill_tree_digest(dest) != plan.dest_digest or (not plan.dest_digest and dest.exists()):
        raise StalePlanError(f"destination {dest} changed since the preview; run the command again")
    work = Path(tempfile.mkdtemp(dir=parent, prefix=".tmp_import_"))
    staging, previous = work / "new", work / "old"
    try:
        staging.mkdir()
        for item in plan.staged_files:
            atomic_write(staging / item.path, item.read(), root=staging, mode=item.mode)
        if dest.exists():
            os.replace(dest, previous)
        try:
            os.replace(staging, dest)
        except BaseException:
            if previous.exists():
                os.replace(previous, dest)
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def create_backup(hermes_home: Path, data_dir: Path) -> tuple[Optional[Path], list[str]]:
    """Snapshot the files the importer may replace. Returns ``(archive, names left out)``.

    Links and credential files are left out unopened; the importer never replaces a skill that
    holds one, so a restore does not need them.
    """
    candidates = [hermes_home / name for name in sorted(BACKUP_MEMORY_MEMBERS)]
    for dirpath, dirnames, filenames in os.walk(hermes_home / "skills" / "prime-imports", followlinks=False):
        dirnames.sort()
        candidates.extend(Path(dirpath) / name for name in sorted(filenames))
        candidates.extend(p for p in (Path(dirpath) / d for d in dirnames) if p.is_symlink())

    members: list[tuple[str, bytes, os.stat_result]] = []
    skipped: list[str] = []
    for path in candidates:
        name = path.relative_to(hermes_home).as_posix()
        try:
            st = os.lstat(path)
            validate_backup_member(name)
            members.append((name, read_regular_bytes(path, hermes_home), st))
        except FileNotFoundError:
            continue
        except UnsafePathError:
            skipped.append(name)
    if not members:
        return None, skipped

    handle, archive_path = _create_private_file(data_dir, "backups", "pre-prime-import", ".tar.gz")
    now = int(time.time())
    marker = {
        "version": 2,
        "created_at": time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)),
        "file_count": len(members),
        "files": {name: hashlib.sha256(data).hexdigest() for name, data, _st in members},
    }

    def add(tar: tarfile.TarFile, name: str, data: bytes, mode: int, mtime: int) -> None:
        # A fresh TarInfo keeps the account name and ids out of the archive.
        info = tarfile.TarInfo(name)
        info.size, info.mode, info.mtime = len(data), mode, mtime
        tar.addfile(info, io.BytesIO(data))

    try:
        with handle, tarfile.open(fileobj=handle, mode="w:gz") as tar:
            for name, data, st in members:
                add(tar, name, data, stat.S_IMODE(st.st_mode) & 0o755, int(st.st_mtime))
            add(tar, BACKUP_MARKER, json.dumps(marker, indent=2).encode("utf-8"), 0o600, now)
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise
    return archive_path, skipped


def list_backups(data_dir: Path) -> list[Path]:
    backups_dir = data_dir / "backups"
    if not backups_dir.is_dir():
        return []
    return sorted(
        (p for p in backups_dir.glob("pre-prime-import-*.tar.gz") if unsafe_reason(p, data_dir) is None),
        reverse=True,
    )


@dataclass
class RestoreItem:
    name: str
    destination: Path
    data: bytes
    mode: int
    action: str  # create | replace | unchanged
    current: bytes = b""


@dataclass
class RestorePlan:
    archive: Path
    items: list[RestoreItem] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)

    def to_dict(self, *, applied: bool) -> dict[str, Any]:
        return redact_metadata({
            "archive": str(self.archive),
            "applied": applied,
            "files": [{"path": i.name, "action": i.action, "size": len(i.data)} for i in self.items],
            "ignored": list(self.ignored),
            "restored": [str(i.destination) for i in self.items if i.action != "unchanged"] if applied else [],
        })


def _is_legacy_memory_extra(name: str) -> bool:
    """Version 0.1.0 backed up everything in memories/, such as Hermes's own MEMORY.md.lock."""
    parts = name.split("/")
    return len(parts) == 2 and parts[0] == "memories" and parts[1] not in ("", ".", "..")


def plan_restore(archive_path: Path, hermes_home: Path) -> RestorePlan:
    """Validate a whole backup and compare it with the profile. Writes nothing.

    One member that `create_backup` could not have written refuses the entire archive.
    """
    plan = RestorePlan(archive=archive_path)
    contents: dict[str, tuple[bytes, int]] = {}
    marker: Any = None
    try:
        with open_regular(archive_path) as handle, tarfile.open(fileobj=handle, mode="r:gz") as tar:
            for member in tar:
                name = member.name
                if not member.isreg():
                    raise UnsafePathError(f"backup holds a link or special file: {name!r}")
                if name in contents or name in plan.ignored or (name == BACKUP_MARKER and marker is not None):
                    raise UnsafePathError(f"backup lists a file twice: {name!r}")
                extracted = tar.extractfile(member)
                assert extracted is not None
                if name == BACKUP_MARKER:
                    marker = json.loads(extracted.read())
                elif name not in BACKUP_MEMORY_MEMBERS and _is_legacy_memory_extra(name):
                    plan.ignored.append(name)
                else:
                    validate_backup_member(name)
                    contents[name] = (extracted.read(), member.mode & 0o755)
    except UnsafePathError:
        raise
    except (tarfile.TarError, EOFError, zlib.error, ValueError) as exc:
        raise UnsafePathError(f"not a readable prime-importer backup: {archive_path}") from exc
    if not isinstance(marker, dict):
        raise UnsafePathError(f"not a prime-importer backup (no {BACKUP_MARKER}): {archive_path}")
    if "files" in marker and marker["files"] != {n: hashlib.sha256(d).hexdigest() for n, (d, _m) in contents.items()}:
        raise UnsafePathError(f"backup content does not match its file list: {archive_path}")

    for name, (data, mode) in sorted(contents.items()):
        dest = hermes_home.joinpath(*validate_backup_member(name))
        try:
            current = read_regular_bytes(dest, hermes_home)
            action = "unchanged" if current == data else "replace"
        except FileNotFoundError:
            current, action = b"", "create"
        plan.items.append(RestoreItem(name, dest, data, mode, action, current))
    return plan


def apply_restore(plan: RestorePlan, hermes_home: Path) -> list[str]:
    changed = [item for item in plan.items if item.action != "unchanged"]
    for item in changed:
        ensure_unlinked(item.destination, hermes_home)
    for item in changed:
        atomic_write(item.destination, item.data, root=hermes_home, mode=item.mode)
    return [str(item.destination) for item in changed]


def restore_backup(archive_path: Path, hermes_home: Path) -> list[str]:
    """Validate and restore a backup created by `create_backup` into *hermes_home*."""
    return apply_restore(plan_restore(archive_path, hermes_home), hermes_home)


# ─── Incremental digest sync manifest (plugin_data_dir/import-sync.json) ──────


def sync_manifest_path(data_dir: Path) -> Path:
    return data_dir / SYNC_MANIFEST_NAME


def load_sync_manifest(data_dir: Path) -> dict[str, Any]:
    path = sync_manifest_path(data_dir)
    try:
        data = json.loads(read_regular_text(path, data_dir))
    except (OSError, ValueError):
        return {"version": 1, "sources": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        return {"version": 1, "sources": {}}
    return data


def save_sync_manifest(data_dir: Path, manifest: dict[str, Any]) -> None:
    payload = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    atomic_write(sync_manifest_path(data_dir), payload.encode("utf-8"), root=data_dir, mode=0o600)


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
                if unsafe_reason(p, sdir) is None and p.is_file():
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
        if p in seen:
            continue
        seen.add(p)
        try:
            content_hash = hashlib.sha256(read_regular_bytes(p)).hexdigest()
        except (OSError, ValueError):
            content_hash = "unreadable"
        h.update(f"{p}\0{content_hash}\0".encode("utf-8", "replace"))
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
