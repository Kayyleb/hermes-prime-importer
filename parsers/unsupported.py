"""Inventory scanner for Prime Agent artifacts with no 1:1 automated Hermes target."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from ..models import UnsupportedItem
from ..security import is_secret_key_name, read_regular_text, redact_secrets, unsafe_reason


def _summarize_mcp_server(name: str, cfg: dict[str, Any]) -> str:
    srv_type = str(cfg.get("type") or ("http" if cfg.get("url") else "stdio"))
    if srv_type == "http":
        url, _ = redact_secrets(str(cfg.get("url") or ""))
        auth_hints: list[str] = []
        token_env = cfg.get("bearerTokenEnvVar") or cfg.get("bearer_token_env_var")
        if token_env:
            auth_hints.append(f"bearerTokenEnvVar={token_env}")
        if cfg.get("oauth"):
            auth_hints.append("oauth=true")
        headers = cfg.get("headers")
        if isinstance(headers, dict):
            secret_hdrs = [k for k in headers if is_secret_key_name(str(k)) or "authorization" in str(k).lower()]
            if secret_hdrs:
                auth_hints.append(f"stripped_headers={','.join(sorted(secret_hdrs))}")
        if cfg.get("clientSecret"):
            auth_hints.append("stripped_clientSecret")
        extra = f" ({'; '.join(auth_hints)})" if auth_hints else ""
        return f"http url={url}{extra}"

    cmd = str(cfg.get("command") or "")
    env = cfg.get("env")
    env_names: list[str] = []
    if isinstance(env, dict):
        env_names = sorted(str(k) for k in env)
    env_note = f" env_refs=[{', '.join(env_names)}]" if env_names else ""
    return f"stdio command={cmd}{env_note}"


def scan_unsupported_artifacts(
    *,
    settings_files: Iterable[tuple[str, Path]],
    agents_md_files: Iterable[tuple[str, Path]],
    cron_files: Iterable[Path],
    agent_dir: Path | None,
) -> list[UnsupportedItem]:
    """Build a read-only inventory of unsupported / manual-migration Prime Agent artifacts."""
    items: list[UnsupportedItem] = []

    for scope, settings_path in settings_files:
        try:
            data = json.loads(read_regular_text(settings_path))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue

        mcp_servers = data.get("mcpServers")
        if isinstance(mcp_servers, dict) and scope == "global":
            for srv_name, srv_cfg in sorted(mcp_servers.items()):
                if not isinstance(srv_cfg, dict):
                    continue
                items.append(
                    UnsupportedItem(
                        category="mcp_server",
                        name=str(srv_name),
                        source_path=str(settings_path),
                        details=_summarize_mcp_server(str(srv_name), srv_cfg),
                        migration_hint="Add under `mcp_servers:` in Hermes config.yaml and set secret env vars via `hermes setup`.",
                    )
                )

        extensions = data.get("extensions")
        if isinstance(extensions, list) and extensions:
            for ext in extensions:
                items.append(
                    UnsupportedItem(
                        category="ts_extension",
                        name=str(ext),
                        source_path=str(settings_path),
                        details="Prime Agent TypeScript extension reference",
                        migration_hint="TypeScript extensions are incompatible with Hermes; rewrite as a Hermes Python plugin or skill.",
                    )
                )

        packages = data.get("packages")
        if isinstance(packages, list) and packages:
            for pkg in packages:
                pkg_label = pkg.get("source") if isinstance(pkg, dict) else str(pkg)
                items.append(
                    UnsupportedItem(
                        category="package",
                        name=str(pkg_label),
                        source_path=str(settings_path),
                        details=f"Prime package entry ({scope})",
                        migration_hint="Review package contents manually and install equivalent Hermes plugins or skills.",
                    )
                )

        factory_cfg = data.get("factory")
        if isinstance(factory_cfg, dict) and factory_cfg.get("enabled") is True:
            items.append(
                UnsupportedItem(
                    category="factory",
                    name="factory.enabled",
                    source_path=str(settings_path),
                    details="Prime Agent factory runtime is enabled",
                    migration_hint="Hermes does not run Prime Agent's factory runtime; port any specs manually.",
                )
            )

    if agent_dir is not None and agent_dir.is_dir():
        ext_dir = agent_dir / "extensions"
        if unsafe_reason(ext_dir, agent_dir) is None and ext_dir.is_dir():
            for child in sorted(ext_dir.iterdir()):
                if child.suffix == ".ts" or child.is_dir():
                    items.append(
                        UnsupportedItem(
                            category="ts_extension",
                            name=child.name,
                            source_path=str(child),
                            details="Local Prime TypeScript extension directory/file",
                            migration_hint="TypeScript extensions cannot run in Hermes; port manually if needed.",
                        )
                    )

    for scope, ctx_path in agents_md_files:
        items.append(
            UnsupportedItem(
                category="agents_md",
                name=f"{scope}:{ctx_path.name}",
                source_path=str(ctx_path),
                details=f"Context instruction file ({ctx_path.stat().st_size if ctx_path.exists() else 0} bytes)",
                migration_hint="Hermes reads project-level AGENTS.md natively; global rules can be merged into SOUL.md or MEMORY.md manually.",
            )
        )

    for cron_path in cron_files:
        try:
            data = json.loads(read_regular_text(cron_path))
        except (OSError, ValueError):
            continue
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            continue
        for job in jobs:
            if not isinstance(job, dict):
                continue
            jid = str(job.get("id") or "job")
            label = str(job.get("label") or jid)
            status = str(job.get("status") or "unknown")
            sched = job.get("schedule") if isinstance(job.get("schedule"), dict) else {}
            expr = f"{sched.get('kind', '?')}: {sched.get('expression', '')}".strip()
            items.append(
                UnsupportedItem(
                    category="schedule_heartbeat",
                    name=label,
                    source_path=str(cron_path),
                    details=f"status={status}, schedule=({expr})",
                    migration_hint="Recreate active schedules in Hermes using `hermes cron add`.",
                )
            )

    return items
