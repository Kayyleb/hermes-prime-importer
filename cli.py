"""CLI parser, preview-first migration workflow, sync handler, and backup restore."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

from .discovery import DiscoveryResult, discover_prime_agent
from .mapper import dedupe_and_rank_memories, plan_memory_merge, plan_skills
from .models import MemoryMergePlan, Report
from .parsers.harness import parse_harness_sources
from .parsers.sessions import parse_session_sources
from .parsers.skills import parse_skills
from .parsers.unsupported import scan_unsupported_artifacts
from .storage import (
    apply_memory_merge,
    apply_skill_plan,
    compute_discovery_digest,
    create_backup,
    display_hermes_home_label,
    list_backups,
    load_sync_manifest,
    read_memory_entries,
    read_memory_limits,
    resolve_hermes_home,
    resolve_plugin_data_dir,
    restore_backup,
    update_sync_manifest_entry,
    write_overflow_archive,
)


def setup_cli(parser: argparse.ArgumentParser) -> None:
    """Attach ``hermes import-prime`` arguments to *parser*."""
    parser.add_argument(
        "--source",
        help="Path to Prime Agent directory (default: $PRIME_AGENT_CODING_AGENT_DIR or ~/.prime/agent)",
    )
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        metavar="DIR",
        help="Project folder to scan for .prime/agent/skills, .agents/skills, and AGENTS.md (repeatable)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying the active Hermes profile",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Apply without interactive confirmation prompt (preview is still shown)",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing Hermes skills on name conflicts (default: skip/conflict)",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Incrementally re-import previously synced Prime Agent sources whose digests changed",
    )
    parser.add_argument(
        "--include-disabled",
        action="store_true",
        help="Import skills marked with disable-model-invocation: true",
    )
    parser.add_argument(
        "--include-python-skills",
        action="store_true",
        help="Copy Python-backed Prime skills (normally blocked) for manual adaptation",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip creating a pre-import .tar.gz restore point in plugin storage",
    )
    parser.add_argument(
        "--list-backups",
        action="store_true",
        help="List saved pre-import .tar.gz backup archives for the active Hermes profile",
    )
    parser.add_argument(
        "--restore",
        metavar="ARCHIVE",
        help="Restore memories and prime-imports skills from a saved .tar.gz backup archive",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print structured JSON output",
    )


def _out_helpers():
    """Use public hermes_cli.cli_output helpers when running inside Hermes, else plain stdout."""
    try:
        from hermes_cli.cli_output import (
            print_error,
            print_header,
            print_info,
            print_success,
            print_warning,
            prompt_yes_no,
        )

        return print_header, print_info, print_success, print_warning, print_error, prompt_yes_no
    except Exception:
        def _p(prefix: str):
            return lambda msg: print(f"{prefix}{msg}" if prefix else msg)

        def _ask(question: str, default: bool = True) -> bool:
            suffix = " [Y/n]: " if default else " [y/N]: "
            try:
                ans = input(question + suffix).strip().lower()
            except EOFError:
                return False
            if not ans:
                return default
            return ans in ("y", "yes")

        return _p("=== "), _p(""), _p("OK: "), _p("WARN: "), _p("ERROR: "), _ask


def build_migration_plan(
    discovery: DiscoveryResult,
    hermes_home: Path,
    data_dir: Path,
    *,
    overwrite: bool = False,
    include_disabled: bool = False,
    include_python_skills: bool = False,
    sync_skills: Optional[dict[str, Optional[str]]] = None,
    sync_mode: bool = False,
) -> Report:
    """Build a complete read-only migration plan without modifying disk."""
    dest_skills_root = hermes_home / "skills" / "prime-imports"
    parsed_skills, skill_warnings = parse_skills(
        discovery.skill_dirs,
        dest_skills_root,
        include_disabled=include_disabled,
        include_python_skills=include_python_skills,
    )
    planned_skills, conflicts = plan_skills(
        parsed_skills,
        overwrite=overwrite,
        sync_skills=sync_skills,
    )

    h_entries, h_unsupported, h_redacted, harness_stats = parse_harness_sources(
        discovery.global_harness_files,
        discovery.global_refinement_logs,
        discovery.local_harness_files,
        discovery.local_refinement_logs,
    )
    s_entries, s_unsupported, s_redacted, session_stats = parse_session_sources(
        discovery.session_files
    )
    other_unsupported = scan_unsupported_artifacts(
        settings_files=discovery.settings_files,
        agents_md_files=discovery.agents_md_files,
        cron_files=discovery.cron_files,
        agent_dir=discovery.agent_dir,
    )

    ranked = dedupe_and_rank_memories([*h_entries, *s_entries])
    mem_cap, user_cap = read_memory_limits(hermes_home)
    mem_path = hermes_home / "memories" / "MEMORY.md"
    user_path = hermes_home / "memories" / "USER.md"

    memory_plan = plan_memory_merge(
        target="memory",
        destination=mem_path,
        existing_entries=read_memory_entries(mem_path),
        incoming_entries=ranked,
        cap=mem_cap,
    )
    user_plan = plan_memory_merge(
        target="user",
        destination=user_path,
        existing_entries=read_memory_entries(user_path),
        incoming_entries=ranked,
        cap=user_cap,
    )

    warnings = list(skill_warnings)
    for mp, label in ((memory_plan, "MEMORY.md"), (user_plan, "USER.md")):
        if mp.near_cap_warning:
            pct = int(mp.usage_ratio * 100)
            warnings.append(
                f"{label} will reach {pct}% of cap ({mp.final_chars}/{mp.cap} chars, warning threshold {mp.warning_threshold})"
            )
        if mp.overflow_entries:
            warnings.append(
                f"{len(mp.overflow_entries)} {label} candidate(s) exceed cap and will be exported to overflow archive"
            )

    report = Report(
        source_root=str(discovery.agent_dir) if discovery.agent_dir else "",
        project_roots=[str(p) for p in discovery.project_roots],
        target_root=str(hermes_home),
        plugin_data_dir=str(data_dir),
        dry_run=True,
        sync_mode=sync_mode,
        skills=planned_skills,
        memory_plan=memory_plan,
        user_plan=user_plan,
        unsupported=[*h_unsupported, *s_unsupported, *other_unsupported],
        conflicts=conflicts,
        warnings=warnings,
        redacted_count=h_redacted + s_redacted,
        excluded_secret_files=[str(p) for p in discovery.excluded_secret_files],
        session_stats=session_stats,
        harness_stats=harness_stats,
    )
    report.compute_summary()
    return report


def execute_migration_plan(
    report: Report,
    discovery: DiscoveryResult,
    hermes_home: Path,
    data_dir: Path,
    *,
    overwrite: bool = False,
    include_disabled: bool = False,
    include_python_skills: bool = False,
    create_backup_snapshot: bool = True,
    existing_sync_entry: Optional[dict[str, Any]] = None,
) -> Report:
    """Apply a planned migration atomically with optional backup and sync state update."""
    report.dry_run = False
    if create_backup_snapshot:
        backup = create_backup(hermes_home, data_dir)
        if backup is not None:
            report.backup_path = str(backup)

    for skill in report.skills:
        if skill.status != "pending" or skill.action not in ("create", "update"):
            continue
        try:
            apply_skill_plan(skill)
            skill.status = "imported"
            skill.reason = "updated" if skill.action == "update" else "imported"
        except OSError as exc:
            skill.status = "error"
            skill.reason = str(exc)

    if report.memory_plan is not None:
        apply_memory_merge(report.memory_plan)
    if report.user_plan is not None:
        apply_memory_merge(report.user_plan)

    overflow_mem = report.memory_plan.overflow_entries if report.memory_plan else []
    overflow_user = report.user_plan.overflow_entries if report.user_plan else []
    archive_path = write_overflow_archive(data_dir, overflow_mem, overflow_user)
    if archive_path is not None:
        report.archive_paths.append(str(archive_path))
        if report.memory_plan and overflow_mem:
            report.memory_plan.archive_path = archive_path
        if report.user_plan and overflow_user:
            report.user_plan.archive_path = archive_path

    digest = compute_discovery_digest(discovery)
    update_sync_manifest_entry(
        data_dir,
        discovery=discovery,
        source_digest=digest,
        overwrite=overwrite,
        include_disabled=include_disabled,
        include_python_skills=include_python_skills,
        skills=report.skills,
        existing_entry=existing_sync_entry,
    )
    report.compute_summary()
    return report


def _has_planned_changes(report: Report) -> bool:
    pending_skills = any(s.status == "pending" and s.action in ("create", "update") for s in report.skills)
    mem_add = bool(report.memory_plan and report.memory_plan.added_entries)
    user_add = bool(report.user_plan and report.user_plan.added_entries)
    mem_over = bool(report.memory_plan and report.memory_plan.overflow_entries)
    user_over = bool(report.user_plan and report.user_plan.overflow_entries)
    return pending_skills or mem_add or user_add or mem_over or user_over


def print_text_report(report: Report) -> None:
    print_header, print_info, print_success, print_warning, print_error, _ = _out_helpers()
    print()
    print_header("Prime Agent -> Hermes Migration " + ("Preview" if report.dry_run else "Results"))
    print_info(f"Source:       {report.source_root or '(project directories only)'}")
    if report.project_roots:
        print_info(f"Projects:     {', '.join(report.project_roots)}")
    print_info(f"Target:       {report.target_root}")
    print_info(f"Plugin data:  {report.plugin_data_dir}")
    print_info("Credentials:  strictly excluded (never read or imported)")

    if report.skills:
        print()
        print_header("Skills")
        for s in report.skills:
            marker = {
                "imported": "✓",
                "pending": "+",
                "skipped": "-",
                "conflict": "!",
                "blocked": "x",
                "error": "E",
            }.get(s.status, "?")
            detail = s.reason or f"-> {s.dest_dir}"
            print_info(f"  [{marker}] {s.name} ({s.scope}) [{s.status}]: {detail}")

    for mp, label in ((report.memory_plan, "MEMORY.md"), (report.user_plan, "USER.md")):
        if mp is None:
            continue
        print()
        print_header(f"Memory ({label})")
        print_info(
            f"  existing={mp.existing_count} ({mp.existing_chars} chars), "
            f"adding={len(mp.added_entries)}, duplicates={mp.duplicate_count}, "
            f"overflow={len(mp.overflow_entries)}, projected={mp.final_chars}/{mp.cap} chars"
        )
        for entry in mp.added_entries[:8]:
            snippet = entry.content if len(entry.content) <= 96 else entry.content[:93] + "..."
            print_info(f"    + [{entry.source_kind}] {snippet}")
        if len(mp.added_entries) > 8:
            print_info(f"    ... and {len(mp.added_entries) - 8} more")

    if report.unsupported:
        print()
        print_header(f"Report-Only / Unsupported Artifacts ({len(report.unsupported)})")
        for item in report.unsupported[:15]:
            print_info(f"  [{item.category}] {item.name}: {item.details}")
            print_info(f"      hint: {item.migration_hint}")
        if len(report.unsupported) > 15:
            print_info(f"  ... and {len(report.unsupported) - 15} more")

    if report.warnings:
        print()
        for w in report.warnings:
            print_warning(w)

    if report.redacted_count or report.excluded_secret_files:
        print()
        print_info(
            f"Security filter: redacted {report.redacted_count} secret pattern(s); "
            f"excluded {len(report.excluded_secret_files)} credential file(s)."
        )

    if report.backup_path:
        print_info(f"Restore point: {report.backup_path}")
    for arch in report.archive_paths:
        print_info(f"Overflow archive: {arch}")

    print()
    summary = report.compute_summary()
    if report.dry_run:
        print_info(
            f"Preview summary: {summary['skills_would_import']} skill(s), "
            f"{summary['memory_entries_added']} MEMORY.md entries, "
            f"{summary['user_entries_added']} USER.md entries, "
            f"{summary['memory_overflow_archived']} archived, "
            f"{summary['conflicts']} conflict(s), "
            f"{summary['unsupported_items']} report-only item(s)."
        )
    elif summary["skills_error"] > 0:
        print_error(f"Completed with {summary['skills_error']} skill error(s).")
    else:
        print_success(
            f"Done: {summary['skills_imported']} skill(s) imported, "
            f"{summary['memory_entries_added']} MEMORY.md + {summary['user_entries_added']} USER.md entries merged."
        )


def _run_sync(args: argparse.Namespace, hermes_home: Path, data_dir: Path) -> int:
    _, print_info, print_success, _, print_error, _ = _out_helpers()
    manifest = load_sync_manifest(data_dir)
    sources: dict[str, Any] = manifest.get("sources") or {}
    if not sources:
        msg = "No Prime Agent sync sources registered yet. Run `hermes import-prime` first."
        if args.json_output:
            print(json.dumps({"synced": 0, "message": msg}, indent=2))
        else:
            print_info(msg)
        return 0

    reports: list[dict[str, Any]] = []
    synced = unchanged = 0
    for key in sorted(sources):
        entry = sources[key]
        if not isinstance(entry, dict):
            continue
        raw_agent = entry.get("agent_dir") or None
        raw_projects = [Path(p) for p in (entry.get("project_roots") or [])]
        discovery = discover_prime_agent(
            source_dir=Path(raw_agent) if raw_agent else None,
            project_dirs=raw_projects,
        )
        if discovery.agent_dir is None and not discovery.project_roots:
            continue
        current_digest = compute_discovery_digest(discovery)
        if current_digest == entry.get("digest"):
            unchanged += 1
            if not args.json_output:
                print_info(f"Source {key}: unchanged since last import.")
            continue

        overwrite = bool(args.overwrite or entry.get("overwrite", False))
        inc_disabled = bool(args.include_disabled or entry.get("include_disabled", False))
        inc_py = bool(args.include_python_skills or entry.get("include_python_skills", False))
        report = build_migration_plan(
            discovery,
            hermes_home,
            data_dir,
            overwrite=overwrite,
            include_disabled=inc_disabled,
            include_python_skills=inc_py,
            sync_skills=entry.get("imported_skills") or {},
            sync_mode=True,
        )
        if not args.dry_run:
            report = execute_migration_plan(
                report,
                discovery,
                hermes_home,
                data_dir,
                overwrite=overwrite,
                include_disabled=inc_disabled,
                include_python_skills=inc_py,
                create_backup_snapshot=not args.no_backup,
                existing_sync_entry=entry,
            )
        reports.append(report.to_dict())
        synced += 1
        if not args.json_output:
            print_text_report(report)

    if args.json_output:
        print(json.dumps({"synced": synced, "unchanged": unchanged, "reports": reports}, indent=2))
    elif synced == 0:
        print_success(f"All {unchanged} Prime Agent source(s) are already up to date.")
    return 0


def handle_cli(args: argparse.Namespace, *, hermes_home_override: Optional[Path] = None) -> int:
    """Execute ``hermes import-prime`` for *args*."""
    print_header, print_info, print_success, _, print_error, prompt_yes_no = _out_helpers()
    hermes_home = resolve_hermes_home(hermes_home_override)
    data_dir = resolve_plugin_data_dir(hermes_home)

    if getattr(args, "list_backups", False):
        backups = list_backups(data_dir)
        if args.json_output:
            print(json.dumps({"backups": [str(b) for b in backups]}, indent=2))
        elif not backups:
            print_info(f"No backups found in {data_dir / 'backups'}.")
        else:
            print_header("Saved Prime Importer Backups")
            for b in backups:
                print_info(f"  {b}")
        return 0

    if getattr(args, "restore", None):
        archive = Path(args.restore).expanduser()
        if not archive.is_absolute() and not archive.exists():
            archive = data_dir / "backups" / args.restore
        if not archive.is_file():
            print_error(f"Backup archive not found: {archive}")
            return 1
        if not args.dry_run and not args.yes:
            if not sys.stdin.isatty():
                print_info(f"Non-interactive session — re-run with --restore {shlex.quote(str(archive))} --yes")
                return 0
            if not prompt_yes_no(f"Restore backup {archive.name} into {display_hermes_home_label(hermes_home)}?", default=False):
                print_info("Restore cancelled.")
                return 0
        if args.dry_run:
            print_info(f"Dry run: would restore {archive} into {hermes_home}")
            return 0
        restored = restore_backup(archive, hermes_home)
        if args.json_output:
            print(json.dumps({"restored": restored, "archive": str(archive)}, indent=2))
        else:
            print_success(f"Restored {len(restored)} file(s) from {archive.name}.")
        return 0

    if getattr(args, "sync", False):
        return _run_sync(args, hermes_home, data_dir)

    source_override = Path(args.source) if getattr(args, "source", None) else None
    project_dirs = [Path(p) for p in (getattr(args, "project", None) or [])]
    if source_override is not None and not source_override.expanduser().exists():
        msg = f"Prime Agent source directory not found: {source_override}"
        if args.json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            print_error(msg)
        return 1

    discovery = discover_prime_agent(source_dir=source_override, project_dirs=project_dirs)
    if discovery.agent_dir is None and not discovery.project_roots:
        msg = "No Prime Agent directory found (~/.prime/agent) and no valid --project directories provided."
        if args.json_output:
            print(json.dumps({"error": msg}, indent=2))
        else:
            print_error(msg)
        return 1

    report = build_migration_plan(
        discovery,
        hermes_home,
        data_dir,
        overwrite=bool(args.overwrite),
        include_disabled=bool(args.include_disabled),
        include_python_skills=bool(args.include_python_skills),
    )

    if args.dry_run or not _has_planned_changes(report):
        if args.json_output:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print_text_report(report)
        return 0

    if not args.yes:
        if not args.json_output:
            print_text_report(report)
        if not sys.stdin.isatty():
            if args.json_output:
                print(json.dumps(report.to_dict(), indent=2))
            else:
                print_info("Non-interactive session — preview only. Re-run with `--yes` to apply.")
            return 0
        if not prompt_yes_no("Proceed with Prime Agent import?", default=True):
            print_info("Import cancelled.")
            return 0

    applied = execute_migration_plan(
        report,
        discovery,
        hermes_home,
        data_dir,
        overwrite=bool(args.overwrite),
        include_disabled=bool(args.include_disabled),
        include_python_skills=bool(args.include_python_skills),
        create_backup_snapshot=not args.no_backup,
    )
    if args.json_output:
        print(json.dumps(applied.to_dict(), indent=2))
    else:
        print_text_report(applied)
    return 1 if applied.summary.get("skills_error", 0) > 0 else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Standalone CLI entry point for local testing."""
    parser = argparse.ArgumentParser(prog="hermes import-prime")
    setup_cli(parser)
    args = parser.parse_args(argv)
    return handle_cli(args)
