# Schema & API Compatibility Notes

Verified directly against upstream source checkouts on 2026-12-23.

## Verified Upstream Commits

| Repository | Commit SHA |
| --- | --- |
| `NousResearch/hermes-agent` | `a48108b56a949b821d3ed5b5a9491b4cc64bca48` |
| `NousResearch/hermes-official-plugins` | `4ee5f2e99f354acd93753763439c268fa40af808` |
| `PrimeIntellect-ai/prime-agent` | `eafe024b8409266056b15144c9b65cf89ac30743` |

---

## 1. Hermes Agent Plugin Contract (`NousResearch/hermes-agent`)

### Plugin Registration & Manifest
- **Entry point (`__init__.py`):** `register(ctx)` receives `PluginContext` (`hermes_cli/plugins_context.py`).
- **CLI subcommand registration:** `ctx.register_cli_command(name="import-prime", help=..., description=..., setup_fn=..., handler_fn=...)`.
  - `setup_fn(parser)` registers arguments on the `argparse` subparser.
  - `handler_fn(args)` runs when `hermes import-prime ...` is invoked.
  - `hermes plugins validate` (`hermes_cli/plugin_validate.py`) probes `register(ctx)` in a scratch subprocess and verifies that `provides_tools`, `provides_hooks`, and `provides_middleware` match actual registrations verbatim.
  - Public plugin API allowlist (`hermes_cli/data/plugin_api.json`): `hermes_constants`, `plugins.plugin_storage`, `hermes_cli.cli_output`, `hermes_yaml`, `hermes_cli.config`, `hermes_sdk`. Importing any undocumented core module triggers a `private core imports` warning.
  - Runtime core override check (`hermes_cli/plugin_validate_core_override.py`) rejects any attribute assignment, `setattr`, or `sys.modules` mutation targeting Hermes modules.
  - Install security scan (`hermes_cli/plugins_install_scan.py`) scans code and docs; avoiding `subprocess`, network clients, `eval`/`exec`, and raw `.env` file reads ensures a `safe` verdict.
- **Manifest (`plugin.yaml`):**
  - `name: prime-importer`, `kind: standalone`, `requires_hermes: ">=0.21.6"`, `python_dependencies: []`, `provides_tools: []`, `provides_hooks: []`, `provides_middleware: []`, `requires_env: []`.
- **Profile & Plugin Data Paths:**
  - Active profile root: `hermes_constants.get_hermes_home()` (honors `HERMES_HOME` and `-p <profile>`).
  - Persistent plugin storage: `plugins.plugin_storage.plugin_data_dir("prime-importer")` (`<HERMES_HOME>/plugin-data/prime-importer/`), used for `import-sync.json`, `backups/` `.tar.gz` restore points, and `archives/` full overflow exports.

### Hermes Skills (`tools/skill_manager_tool.py`, `agent/skill_utils.py`, `tools/skill_linter.py`)
- Skills root: `<HERMES_HOME>/skills/` (imported skills land under `<HERMES_HOME>/skills/prime-imports/<skill-name>/SKILL.md`).
- Hard validation rules (`skill_manager_tool.py`):
  - `name`: required, max 64 chars, `^[a-z0-9][a-z0-9._-]*$`.
  - `description`: required, non-empty, max 1024 chars.
  - Non-empty Markdown body after closing `---`.
- Index budget (`agent/skill_utils.py`):
  - `SKILL_PROMPT_DESC_LIMIT = 60` (`get_skill_desc_limit()`). Descriptions longer than 60 chars are truncated in the Hermes skill index and trigger an advisory `description-length` warning in `skill_linter.py` (without failing load).
- Importer behavior: preserve the Markdown body verbatim; emit an advisory warning when a skill's `description` exceeds 60 characters.

### Hermes Curated Memory (`tools/memory_tool.py`, `tools/memory_tool_store.py`)
- Memory directory: `<HERMES_HOME>/memories/` (`MEMORY.md` and `USER.md`).
- Entry delimiter: `"\n§\n"` (U+00A7 flanked by newlines). Entries themselves must never contain a standalone `§` line.
- Default character caps (`agent-importers/importer.py` & `memory_tool_store.py`):
  - `MEMORY.md`: `2,200` chars (configurable via `config.yaml` `memory.memory_char_limit`).
  - `USER.md`: `1,375` chars (configurable via `config.yaml` `memory.user_char_limit`).
- Warning threshold: 80% of cap (`1,760` chars for `MEMORY.md`, `1,100` chars for `USER.md`).
- Entries exceeding the cap are never dropped silently — they are routed to a Markdown overflow archive under `plugin_data_dir("prime-importer")/archives/`.

### Catalog Entry Template (`NousResearch/hermes-agent/plugin-catalog/prime-importer.yaml`)
- Required keys per `plugin-catalog/README.md`: `name`, `repo`, `sha` (40-hex commit SHA), `description`, `maintainer`, `tier: community`, `category: tools`, `requires_hermes: ">=0.21.6"`, `version`, `capabilities` (`provides_tools: []`, `provides_hooks: []`, `provides_middleware: []`, `requires_env: []`).

---

## 2. Prime Agent Storage & Schemas (`PrimeIntellect-ai/prime-agent`)

### Root Directory Resolution (`crates/pa-types/src/platform/dirs.rs`, `crates/pa-daemon/src/paths.rs`)
- Global agent directory: `$PRIME_AGENT_CODING_AGENT_DIR` (with `~` expansion) or `~/.prime/agent`.
- Sessions directory override: `$PRIME_AGENT_SESSION_DIR` or `<agent_dir>/sessions`.

### Skills & Python-Backed Skills (`crates/pa-core/src/skills/discovery.rs`, `loader.rs`, `packages/resolve/discovery.rs`, `kernel/bootstrap/mod.rs`)
- Discovery locations:
  1. Global: `<agent_dir>/skills/`
  2. Project-local: `<project>/.prime/agent/skills/`
  3. Ancestor `.agents/skills/` directories from `<project>` up to `.git` root (or filesystem root)
- Skill entry shapes:
  - Directory containing `SKILL.md` (stops recursion inside that directory).
  - Direct `*.md` files at the root of a skills directory.
- Frontmatter:
  - `name` (defaults to parent directory name when missing/empty), `description` (required to load in Prime Agent), `disable-model-invocation: bool` (default `false`).
- Python-backed skill detection (`skills/discovery.rs` `detect_python_skill` & `kernel/bootstrap/runtime_code.rs`):
  - Presence of `<skill_dir>/pyproject.toml` and `<skill_dir>/src/<import_name>/__init__.py` where `import_name = name.replace("-", "_")`.
  - Also inspected for kernel bootstrap / `rlm` runtime markers (`rlm.spawn`, `rlm.create_session`, `rlm.host_request`, `rlm.progress_note`, `rlm.rename`, `prime-agent-runtime`, `__PRIME_AGENT_PYTHON_SKILL_IMPORT_ERRORS__`).

### Continual Harness State (`crates/pa-core/src/refinement/mod.rs`, `CHANGELOG.md` 0.10.5)
- **Current locations:**
  - Global: `<agent_dir>/harness/harness_state.json` and `<agent_dir>/harness/refinement_history.jsonl` (plus `<agent_dir>/harness/refinements.jsonl`).
  - Per-session local: `<agent_dir>/session-artifacts/<session_id>/harness/harness_state.json` and `refinement_history.jsonl`.
- **Legacy locations (from pre-0.10.5 era):**
  - Orphan global: `<agent_dir>/harness_state.json` and `<agent_dir>/refinement_history.jsonl`.
  - Shared local: `<agent_dir>/sessions/harness/harness_state.json`.
- **`harness_state.json` schema:**
  - `schema`: `1`
  - `entries`: `{ "prompt": {...}, "memory": {...}, "skill": {...}, "subagent": {...}, "factory": {...} }`
  - Each `HarnessEntry`: `id`, `kind`, `title`, `content`, `path`, `scope` (`"local"` | `"global"`), `reference`, `arguments`, `metadata`, `source`, `created_at`, `updated_at`, `version`.
  - `refinements`: array of `HarnessRefinementEvent` (`id`, `trigger`, `changes`, `evidence`, `outcome`, `created_at`).
- **`refinement_history.jsonl` schema:**
  - One JSON object per line (`RefinementResult`): `id`, `summary`, `rationale`, `expectedOutcome`, `appliedEdits`, `harnessStatePath`, `rollbackOf`, `scope`.

### Historical Sessions (All Generations) & RLM Children (`crates/pa-core/src/session/discovery.rs`, `crates/pa-daemon/src/session_scan.rs`, `crates/pa-core/src/session_engine/rlm_host.rs`)
- **Generation 1 (legacy root JSONL):** `<agent_dir>/*.jsonl` whose first parseable record is `{"type": "session", ...}` (ignoring non-session files like `telemetry.jsonl` or `refinement_history.jsonl`).
- **Generation 2 (legacy per-working-directory subdirs):** `<agent_dir>/sessions/<cwd-slug>/*.jsonl` (for example `--Users-alice-proj--/*.jsonl`).
- **Generation 3 (current flat sessions dir):** `<agent_dir>/sessions/*.jsonl` (`<uuidv7>.jsonl`).
- **RLM child sessions:** `<agent_dir>/session-artifacts/<parent-id>/<child-id>/**/*.jsonl` (and nested child trees under `session-artifacts/`), as well as headers carrying `parentSession` / `rlmDepth`.

### Session JSONL Event Schema (`crates/pa-types/src/session.rs`)
- **Header (line 1, `type: "session"`):** `version` (optional, e.g. `3`), `id`, `timestamp` (ISO-8601), `cwd`, `parentSession` (optional), `rlmDepth` (optional), `forkOriginLog` (optional), `git` (`repoUrl`, `commit`, `branch`).
- **Tree entries (`id`, `parentId`, `timestamp`):**
  - `type: "message"` with `message.role`:
    - `user`: user prompt text (`content` string or content block array)
    - `assistant`: model response text/blocks
    - `compactionSummary`: `summary`, `tokensBefore`, `customInstructions`, `harnessDigest`, `harnessStateFingerprint`
    - `branchSummary`: `summary`, `fromId`
    - `custom`: `customType`, `content`, `details`
    - `toolResult` / `bashExecution`: noisy execution stdout — **strictly ignored** during fact extraction
  - `type: "compaction"`: `summary`, `firstKeptEntryId`, `tokensBefore`, `customInstructions`, `harnessDigest`
  - `type: "branch_summary"`: `fromId`, `summary`
  - `type: "custom"`: `customType` (e.g. `prime-agent.refinement`, `thread_goal_state`), `data`
  - `type: "custom_message"`: `customType` (e.g. `refinement_outcome`, `refinement_notice`, `goal_context`), `content`, `display`, `details`
  - `type: "session_info"`: `name`
  - `type: "label"`: `targetId`, `label`
  - `type: "git_state"`: `git`
  - `type: "tool_started"` / `type: "tool_progress"`: **strictly ignored**

### Unsupported / Report-Only Artifacts
- `settings.json` (`mcpServers` including `bearerTokenEnvVar` / `bearer_token_env_var` / `oauth` / `headers` / `clientSecret`, `packages`, `extensions`, `shellPath`, `factory`)
- Project & global `AGENTS.md` / `AGENTS.MD` / `CLAUDE.md` / `CLAUDE.MD`
- Harness `subagent` / `factory` entries and `rlm.spawn` references
- TypeScript extensions (`extensions` setting, `pi-extensions`, `*.ts` extension modules)
- Persistent thread goals (`thread_goal_state`, `goal_context` in session JSONL)
- Cron schedules & heartbeats (`cron-jobs.json`, `session-artifacts/*/scheduled-jobs.json`)
