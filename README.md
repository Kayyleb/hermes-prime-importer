# `hermes-prime-importer`

> Local, read-only, preview-first migration and incremental digest-based sync from **Prime Agent** (`PrimeIntellect-ai/prime-agent`) into **Hermes Agent** (`NousResearch/hermes-agent`).

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](pyproject.toml)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero%20(stdlib%20only)-brightgreen.svg)](plugin.yaml)

`hermes-prime-importer` adds the `hermes import-prime` subcommand to Hermes Agent. It inspects Prime Agent's local state (`~/.prime/agent` and optional `--project` repositories), shows a full preview first, creates a `.tar.gz` restore point, and migrates skills, Continual Harness notes, and durable session learnings into the active Hermes profile.

---

## Highlights

- **Preview-first & non-destructive:** Always computes and renders the full plan before touching disk (`--dry-run` or interactive confirmation; non-interactive sessions require `--yes`). Prime Agent source directories are strictly read-only.
- **Verbatim Markdown skills:** Imports skills from `~/.prime/agent/skills/`, `<project>/.prime/agent/skills/`, and ancestor `.agents/skills/` into `<HERMES_HOME>/skills/prime-imports/` while preserving Markdown bodies verbatim.
- **Python-backed skill & disabled guards:** Detects Prime Agent Python-backed skills (`pyproject.toml` + `src/<pkg>/__init__.py` and `rlm` kernel markers) and `disable-model-invocation: true`, blocking or skipping them safely by default.
- **Continual Harness & multi-generation session mining:** Extracts, scores, deduplicates, and merges `harness_state.json`, `refinement_history.jsonl`, and all historical JSONL session generations (root JSONL, per-cwd subdirectories, flat `sessions/*.jsonl`, and `session-artifacts/` RLM children) while strictly ignoring noisy raw `toolResult` / `bashExecution` stdout.
- **Hermes memory budgets & overflow archiving:** Merges entries into `<HERMES_HOME>/memories/MEMORY.md` (`2,200` chars) and `USER.md` (`1,375` chars) using Hermes's `§` delimiter, warns at `80%` capacity, and archives overflow entries to `<plugin_data_dir>/archives/`.
- **Incremental digest sync & safe restore:** Tracks source and destination digests in `<plugin_data_dir>/import-sync.json` (`--sync`) without overwriting user-edited skills, and saves pre-import `.tar.gz` snapshots (`--list-backups`, `--restore`).
- **Report-only inventory:** Surfaces MCP servers, `AGENTS.md`, subagent/factory specs, `rlm.spawn` usage, TypeScript extensions, persistent thread goals, and cron/heartbeat schedules with manual migration hints.

---

## Security & Trust Disclosure

- **Zero third-party dependencies:** Pure Python standard library only (`python_dependencies: []`).
- **Strictly offline & deterministic:** Zero network calls, zero LLM calls, zero subprocesses, zero background daemons, and zero self-updating code.
- **Profile-scoped storage:** All plugin state (`import-sync.json`, `backups/`, `archives/`) lives under `plugins.plugin_storage.plugin_data_dir("prime-importer")` inside the active `HERMES_HOME`.
- **Strict credential exclusion:** Never reads, copies, hashes, logs, or imports `auth.json`, `models.json`, `credentials.json`, `.env` files, `Authorization` headers, `clientSecret`, or URL `user:pass@` credentials. Secret-like tokens encountered in transcripts or harness notes are redacted prior to preview and storage.

---

## Installation

### From the Hermes Plugin Catalog (once listed)

```bash
hermes plugins install prime-importer
```

### Direct from GitHub

```bash
hermes plugins install https://github.com/Kayyleb/hermes-prime-importer
hermes plugins enable prime-importer
```

---

## Usage

```bash
# Preview migration from ~/.prime/agent into the active Hermes profile
hermes import-prime --dry-run

# Include one or more project repositories
hermes import-prime --project /path/to/repo --dry-run

# Apply non-interactively (after reviewing preview)
hermes import-prime --project /path/to/repo --yes

# Incremental sync when Prime Agent files change
hermes import-prime --sync

# Emit structured JSON report
hermes import-prime --dry-run --json

# List and restore pre-import backups
hermes import-prime --list-backups
hermes import-prime --restore pre-prime-import-20261223-120000.tar.gz --yes
```

### CLI Options

| Flag | Description |
| --- | --- |
| `--source DIR` | Prime Agent root directory (default: `$PRIME_AGENT_CODING_AGENT_DIR` or `~/.prime/agent`) |
| `--project DIR` | Project folder for `.prime/agent/skills/`, `.agents/skills/`, and `AGENTS.md` (repeatable) |
| `--dry-run` | Preview migration plan without modifying Hermes state |
| `-y`, `--yes` | Apply without interactive prompt (preview is still shown) |
| `--overwrite` | Replace conflicting destination skills instead of skipping |
| `--sync` | Re-import registered sources whose non-credential digest changed |
| `--include-disabled` | Include skills marked `disable-model-invocation: true` |
| `--include-python-skills` | Copy Python-backed Prime skills for manual adaptation (with warning) |
| `--no-backup` | Skip creating a `.tar.gz` restore point before writing |
| `--list-backups` | List saved `.tar.gz` restore points in plugin storage |
| `--restore ARCHIVE` | Restore `memories/` and `skills/prime-imports/` from a `.tar.gz` backup |
| `--json` | Output structured JSON report |

---

## Architecture

| Module | Responsibility |
| --- | --- |
| [`__init__.py`](__init__.py) | Lightweight `register(ctx)` entry point registering `hermes import-prime` |
| [`cli.py`](cli.py) | Argument parsing, dry-run preview, confirmation flow, and text/JSON reporting |
| [`models.py`](models.py) | Typed dataclasses (`SourceItem`, `SkillPlan`, `MemoryEntry`, `Conflict`, `Report`) |
| [`security.py`](security.py) | Symlink/traversal confinement, credential exclusion, and secret redaction |
| [`discovery.py`](discovery.py) | Multi-generation Prime Agent directory, harness, and session tree scanner |
| [`parsers/`](parsers) | Zero-dep frontmatter, skills, harness, JSONL sessions, and unsupported inventory parsers |
| [`mapper.py`](mapper.py) | Skill conflict planning, memory scoring/ranking, dedupe, and budget calculations |
| [`storage.py`](storage.py) | Atomic writes, `§`-delimited memory merges, `.tar.gz` backup/restore, and `import-sync.json` |

See [`SCHEMA_COMPAT.md`](SCHEMA_COMPAT.md) for the exact upstream commit SHAs and verified on-disk schemas.

---

## Manual Migration Guide (Report-Only Artifacts)

Artifacts without a 1:1 automated Hermes target are listed in the preview/report with migration hints:

- **MCP servers (`settings.json`):** Copy non-secret `command`/`args`/`url` definitions under `mcp_servers:` in Hermes `config.yaml` and configure API tokens via `hermes setup`.
- **Context files (`AGENTS.md` / `CLAUDE.md`):** Hermes reads project-level `AGENTS.md` natively; merge global instructions into `SOUL.md` or `MEMORY.md`.
- **Schedules & heartbeats (`cron-jobs.json`, `scheduled-jobs.json`):** Recreate active schedules using `hermes cron add`.
- **Python-backed skills, `rlm.spawn`, subagent/factory specs, TypeScript extensions, and thread goals:** Port custom workflows into Hermes Markdown skills, Python plugins, or `delegate_task` workflows.

---

## Contributing

Contributions via issues and pull requests are welcome! All pull requests require maintainer review and approval (`@Kayyleb`) before merging into `main`. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for guidelines, security constraints, and local test commands.

## License

MIT — see [`LICENSE`](LICENSE).
