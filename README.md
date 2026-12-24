# `hermes-prime-importer`

A zero-dependency community plugin for **Hermes Agent** (`NousResearch/hermes-agent`) that performs local, read-only, preview-first migration and incremental digest-based sync from **Prime Agent** (`PrimeIntellect-ai/prime-agent`) into the active Hermes profile.

## Features

- **Preview-first & non-destructive:** Shows a full dry-run plan before writing anything; never modifies Prime Agent files.
- **Verbatim Markdown skills:** Imports skills from `~/.prime/agent/skills/`, `<project>/.prime/agent/skills/`, and ancestor `.agents/skills/` directories into `<HERMES_HOME>/skills/prime-imports/` while preserving Markdown bodies verbatim.
- **Python-backed skill & flag detection:** Detects Prime Agent Python-backed skills (`pyproject.toml` + `src/<pkg>/__init__.py` and `rlm` kernel markers) and `disable-model-invocation: true`, blocking or skipping them safely by default.
- **Continual Harness & session memory migration:** Extracts, scores, deduplicates, and merges `harness_state.json`, `refinement_history.jsonl`, and multi-generation JSONL session transcripts (flat, per-cwd subdirectories, legacy root JSONL, and RLM child sessions) into `<HERMES_HOME>/memories/MEMORY.md` and `USER.md` using Hermes's `§` delimiter and character caps (`2,200` / `1,375`), exporting any overflow to `<plugin_data_dir>/archives/`.
- **Backup, restore, and incremental sync:** Creates `.tar.gz` restore points before modifying Hermes state (`--list-backups`, `--restore`) and tracks source/destination digests in `<plugin_data_dir>/import-sync.json` (`--sync`) without clobbering user-edited skills.
- **Report-only inventory:** Surfaces MCP servers, `AGENTS.md`, subagent/factory specs, `rlm.spawn` usage, TypeScript extensions, persistent thread goals, and cron/heartbeat schedules with manual migration hints.

## Security & Privacy Disclosure

- **Zero third-party dependencies:** Python standard library only (`python_dependencies: []`).
- **Strictly offline & deterministic:** Zero network requests, zero LLM calls, zero subprocesses, zero background daemons, and zero self-updating logic.
- **Profile-scoped storage:** All state, backups, and overflow archives live under `plugins.plugin_storage.plugin_data_dir("prime-importer")` inside the active `HERMES_HOME`.
- **Credential exclusion:** Never reads, copies, logs, or imports `auth.json`, `models.json`, `credentials.json`, `.env` files, `Authorization` headers, `clientSecret`, or URL `user:pass@` credentials. Any secret-like tokens encountered in transcripts or harness notes are redacted before preview or storage.

## Installation

Once listed in the Hermes plugin catalog:

```bash
hermes plugins install prime-importer
```

Or install from this repository directly:

```bash
hermes plugins install https://github.com/Kayyleb/hermes-prime-importer
```

## CLI Usage

```bash
# Preview migration from default ~/.prime/agent into active Hermes profile
hermes import-prime --dry-run

# Include one or more project directories
hermes import-prime --project /path/to/repo --dry-run

# Apply migration non-interactively
hermes import-prime --project /path/to/repo --yes

# Incremental sync for previously imported sources
hermes import-prime --sync

# Emit structured JSON report
hermes import-prime --dry-run --json

# Manage restore-point backups
hermes import-prime --list-backups
hermes import-prime --restore pre-prime-import-20261223-120000.tar.gz --yes
```

## Manual Migration Guide (Report-Only Artifacts)

Prime Agent features without a 1:1 Hermes equivalent are listed in the report for manual migration:
- **MCP servers (`settings.json`):** Copy non-secret server `command`/`args`/`url` into `mcp_servers:` in Hermes `config.yaml` and configure secret env vars or tokens via `hermes setup`.
- **Context files (`AGENTS.md` / `CLAUDE.md`):** Hermes reads project-level `AGENTS.md` natively; merge global instructions into `SOUL.md` or `MEMORY.md`.
- **Schedules & heartbeats (`cron-jobs.json`, `scheduled-jobs.json`):** Recreate active schedules with `hermes cron add`.
- **Python-backed skills, `rlm.spawn`, factory/subagent specs, TypeScript extensions, and thread goals:** Port custom logic into Hermes Markdown skills, plugins, or `delegate_task` workflows.

## License

MIT — see [LICENSE](LICENSE).
