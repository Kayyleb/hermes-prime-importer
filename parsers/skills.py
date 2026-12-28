"""Parser for Prime Agent Markdown skills and Python-backed skill detection."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterable, Optional

from ..mapper import digest_files
from ..models import SkillPlan, StagedFile
from ..security import read_regular_bytes, read_regular_text, safe_skill_name, unsafe_reason
from .frontmatter import parse_frontmatter, render_frontmatter

HERMES_DESC_INDEX_LIMIT = 60
HERMES_DESC_HARD_LIMIT = 1024

_PYTHON_KERNEL_MARKERS = (
    "prime-agent-runtime",
    "__PRIME_AGENT_PYTHON_SKILL_IMPORT_ERRORS__",
    "rlm.spawn",
    "rlm.create_session",
    "rlm.host_request",
    "rlm.progress_note",
    "rlm.rename",
    "import rlm",
    "from rlm",
)

_IGNORE_DIR_NAMES = frozenset({
    ".git",
    ".github",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
})


def _detect_python_backed(skill_dir: Optional[Path], name: str, raw_content: str) -> tuple[bool, list[str]]:
    """Mirror Prime Agent's `detect_python_skill` + kernel bootstrap marker checks."""
    markers: list[str] = []
    if skill_dir is not None and skill_dir.is_dir():
        pyproject = skill_dir / "pyproject.toml"
        import_name = name.replace("-", "_")
        pkg_init = skill_dir / "src" / import_name / "__init__.py"
        if pyproject.is_file() and pkg_init.is_file():
            markers.append(f"pyproject.toml + src/{import_name}/__init__.py")
        elif pyproject.is_file():
            markers.append("pyproject.toml")

        for py_file in sorted(skill_dir.rglob("*.py")):
            if any(part in _IGNORE_DIR_NAMES for part in py_file.parts):
                continue
            if unsafe_reason(py_file, skill_dir) is not None:
                continue
            try:
                text = read_regular_text(py_file)
            except (OSError, ValueError):
                continue
            for marker in _PYTHON_KERNEL_MARKERS:
                if marker in text:
                    markers.append(f"{py_file.name}:{marker}")

    for marker in _PYTHON_KERNEL_MARKERS:
        if marker in raw_content:
            markers.append(f"SKILL.md:{marker}")

    deduped = list(dict.fromkeys(markers))
    is_python = bool(
        (skill_dir is not None and (skill_dir / "pyproject.toml").is_file()
         and (skill_dir / "src" / name.replace("-", "_") / "__init__.py").is_file())
        or any("rlm" in m or "prime-agent-runtime" in m or "PYTHON_SKILL" in m for m in deduped)
    )
    return is_python, deduped


def _stage_supporting_files(skill_dir: Path) -> tuple[list[StagedFile], list[str]]:
    """Hash every file that would be copied with the skill; describe the ones that are refused."""
    files: list[StagedFile] = []
    refused: list[str] = []
    for dirpath, dirnames, filenames in os.walk(skill_dir, followlinks=False):
        folder = Path(dirpath)
        kept = sorted(d for d in dirnames if d not in _IGNORE_DIR_NAMES and not d.startswith("."))
        dirnames[:] = []
        for name in kept:
            reason = unsafe_reason(folder / name, skill_dir)
            if reason is None:
                dirnames.append(name)
            else:
                refused.append(f"{(folder / name).relative_to(skill_dir).as_posix()} ({reason})")
        for fname in sorted(filenames):
            candidate = folder / fname
            if candidate.name == "SKILL.md" and folder == skill_dir:
                continue
            rel = candidate.relative_to(skill_dir).as_posix()
            reason = unsafe_reason(candidate, skill_dir)
            if reason is None:
                try:
                    data = read_regular_bytes(candidate)
                    mode = stat.S_IMODE(candidate.lstat().st_mode) & 0o755
                    files.append(StagedFile.from_bytes(rel, data, mode=mode, source=candidate))
                    continue
                except (OSError, ValueError):
                    reason = "unreadable"
            refused.append(f"{rel} ({reason})")
    return files, refused


def _build_skill_plan(
    *,
    skill_file: Path,
    skill_dir: Optional[Path],
    scope: str,
    dest_skills_root: Path,
    include_disabled: bool,
    include_python_skills: bool,
) -> Optional[SkillPlan]:
    try:
        raw_content = read_regular_text(skill_file)
    except (OSError, ValueError):
        return None

    fm, body, has_fm = parse_frontmatter(raw_content)
    fallback_name = skill_dir.name if skill_dir is not None else skill_file.stem
    raw_name = str(fm.get("name") or "").strip() or fallback_name
    safe_name = safe_skill_name(raw_name)
    description = str(fm.get("description") or "").strip()
    disabled = fm.get("disable-model-invocation") is True

    warnings: list[str] = []
    if not has_fm:
        # Standalone root .md file without frontmatter: synthesize minimal header, preserve body verbatim.
        if not description:
            first_line = next((ln.strip().lstrip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
            description = (first_line or f"Imported Prime Agent skill: {safe_name}")[:120]
        raw_content = render_frontmatter({"name": safe_name, "description": description}, body)
        warnings.append("synthesized missing YAML frontmatter for standalone .md skill")
    elif not description:
        # Prime Agent ignores skills with empty descriptions; Hermes also requires a description.
        dest_dir = dest_skills_root / safe_name
        return SkillPlan(
            name=safe_name,
            description="",
            source_path=skill_file,
            source_dir=skill_dir,
            dest_dir=dest_dir,
            scope=scope,
            disable_model_invocation=disabled,
            frontmatter_warnings=["missing frontmatter 'description'"],
            raw_content=raw_content,
            body=body,
            action="skip",
            status="skipped",
            reason="missing required frontmatter description",
        )

    if raw_name != safe_name:
        warnings.append(f"normalized skill name {raw_name!r} -> {safe_name!r}")
    if len(description) > HERMES_DESC_INDEX_LIMIT:
        warnings.append(
            f"description is {len(description)} chars (Hermes skill index clips at {HERMES_DESC_INDEX_LIMIT} chars)"
        )
    if len(description) > HERMES_DESC_HARD_LIMIT:
        warnings.append(
            f"description exceeds Hermes hard cap ({len(description)} > {HERMES_DESC_HARD_LIMIT} chars)"
        )

    is_python, python_markers = _detect_python_backed(skill_dir, raw_name, raw_content)
    staged = [StagedFile.from_bytes("SKILL.md", raw_content.encode("utf-8"), content=raw_content.encode("utf-8"))]
    if skill_dir is not None:
        supporting, refused = _stage_supporting_files(skill_dir)
        staged.extend(supporting)
        warnings.extend(f"not copied: {item}" for item in refused)
    digest = digest_files({f.path: f.sha256 for f in staged})
    dest_dir = dest_skills_root / safe_name

    action = "create"
    status = "pending"
    reason = ""

    if disabled and not include_disabled:
        action = "skip"
        status = "skipped"
        reason = "disable-model-invocation is true (pass --include-disabled to import)"
    elif is_python and not include_python_skills:
        action = "block"
        status = "blocked"
        reason = (
            "Python-backed Prime skill ("
            + (", ".join(python_markers[:2]) or "rlm kernel")
            + ") — pass --include-python-skills to copy docs for manual adaptation"
        )
    elif is_python:
        warnings.append(
            "Python-backed Prime skill copied for manual adaptation (Prime rlm kernel runtime is not available in Hermes)"
        )

    return SkillPlan(
        name=safe_name,
        description=description,
        source_path=skill_file,
        source_dir=skill_dir,
        dest_dir=dest_dir,
        scope=scope,
        is_python_backed=is_python,
        python_markers=python_markers,
        disable_model_invocation=disabled,
        frontmatter_warnings=warnings,
        raw_content=raw_content,
        body=body,
        staged_files=staged,
        digest=digest,
        action=action,
        status=status,
        reason=reason,
    )


def parse_skills(
    skill_dirs: Iterable[tuple[str, Path]],
    dest_skills_root: Path,
    *,
    include_disabled: bool = False,
    include_python_skills: bool = False,
) -> tuple[list[SkillPlan], list[str]]:
    """Discover and parse skills from Prime Agent skill directories (first-wins on name collision)."""
    plans: list[SkillPlan] = []
    warnings: list[str] = []
    seen_real_files: set[Path] = set()
    seen_names: dict[str, Path] = {}

    def usable(path: Path, root: Path) -> bool:
        reason = unsafe_reason(path, root) if os.path.lexists(path) else None
        if reason is not None:
            warnings.append(f"skipped {path}: {reason}")
        return reason is None

    for scope, root_dir in skill_dirs:
        if not root_dir.is_dir():
            continue
        # Check direct *.md files at root_dir (when root_dir itself is not a single skill)
        root_skill_md = root_dir / "SKILL.md"
        if usable(root_skill_md, root_dir) and root_skill_md.is_file():
            real = root_skill_md.resolve(strict=False)
            if real not in seen_real_files:
                seen_real_files.add(real)
                plan = _build_skill_plan(
                    skill_file=root_skill_md,
                    skill_dir=root_dir,
                    scope=scope,
                    dest_skills_root=dest_skills_root,
                    include_disabled=include_disabled,
                    include_python_skills=include_python_skills,
                )
                if plan is not None:
                    seen_names.setdefault(plan.name, root_skill_md)
                    plans.append(plan)
            continue

        # Walk subdirectories looking for SKILL.md (stopping at each SKILL.md dir)
        for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
            folder = Path(dirpath)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in _IGNORE_DIR_NAMES and not d.startswith(".") and usable(folder / d, root_dir)
            )
            if folder != root_dir and "SKILL.md" in filenames:
                skill_md = folder / "SKILL.md"
                if usable(skill_md, root_dir):
                    real = skill_md.resolve(strict=False)
                    if real not in seen_real_files:
                        seen_real_files.add(real)
                        plan = _build_skill_plan(
                            skill_file=skill_md,
                            skill_dir=folder,
                            scope=scope,
                            dest_skills_root=dest_skills_root,
                            include_disabled=include_disabled,
                            include_python_skills=include_python_skills,
                        )
                        if plan is not None:
                            if plan.name in seen_names:
                                plan.action = "skip"
                                plan.status = "skipped"
                                plan.reason = f"shadowed by higher-priority skill at {seen_names[plan.name]}"
                            else:
                                seen_names[plan.name] = skill_md
                            plans.append(plan)
                dirnames.clear()
                continue

            if folder == root_dir:
                for fname in sorted(filenames):
                    if not fname.endswith(".md") or fname == "SKILL.md":
                        continue
                    md_path = folder / fname
                    if not usable(md_path, root_dir):
                        continue
                    real = md_path.resolve(strict=False)
                    if real in seen_real_files:
                        continue
                    seen_real_files.add(real)
                    plan = _build_skill_plan(
                        skill_file=md_path,
                        skill_dir=None,
                        scope=scope,
                        dest_skills_root=dest_skills_root,
                        include_disabled=include_disabled,
                        include_python_skills=include_python_skills,
                    )
                    if plan is not None:
                        if plan.name in seen_names:
                            plan.action = "skip"
                            plan.status = "skipped"
                            plan.reason = f"shadowed by higher-priority skill at {seen_names[plan.name]}"
                        else:
                            seen_names[plan.name] = md_path
                        plans.append(plan)

    for plan in plans:
        for w in plan.frontmatter_warnings:
            warnings.append(f"skill '{plan.name}': {w}")
    return plans, warnings
