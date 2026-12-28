# Changelog

All notable changes to `hermes-prime-importer` are documented in this file.

## [0.2.0] - 2026-12-27

Security changes from the Hermes plugin catalog review.

### Changed
- **`--sync` no longer writes on its own.** It shows a preview with a diff of every staged skill file and the full text of every staged memory, then needs the prompt or `--yes`. Scheduled runs must pass `--yes`.
- `--restore` previews each file and needs the same approval. It accepts only `memories/MEMORY.md`, `memories/USER.md` and files below `skills/prime-imports/`. Any other member, link, special file, duplicate, credential filename or content mismatch refuses the whole archive before anything is written. Backups from 0.1.0 still restore; other files they hold from `memories/` are ignored.
- Symlinks, hard links and Windows junctions below the source, project and Hermes directories are refused before they are opened, and listed in the report. A linked `MEMORY.md`, `USER.md`, `skills/prime-imports` or plugin storage folder stops the command.
- Only previewed content is applied. A skill or memory file that changes after the preview is not written.
- Confirmation prompts default to "no", so Ctrl-C no longer counts as approval.
- A run that has changes to make but nobody to approve them exits with status 1. `--json` never prompts. Failures now set the exit status under `hermes`.
- A destination skill that holds a link or credential file is reported as a conflict and never replaced, even with `--overwrite`.

### Added
- `--show-content` shows the same diffs for an import or a restore.
- A warning when a skill contains secret-like values. They are masked in the output, but skills are copied as written.

### Fixed
- Backups, overflow archives and `import-sync.json` are readable by their owner only, and backups no longer record the account name.
- Secrets in names, titles, labels, paths and URLs are redacted in reports, imported memories and overflow archives. The home directory is shown as `~`.
- Copies of credential files such as `auth.json.bak` and `.env~` are excluded, as are `.netrc`, `.npmrc`, `.pypirc`, `.pgpass`, `.git-credentials`, `oauth_creds.json` and SSH private keys.
- `--dry-run` no longer creates the plugin storage folder.

## [0.1.0] - 2026-12-23

### Added
- Initial release of `prime-importer` (`hermes import-prime`) for Hermes Agent (`>=0.21.6`).
- Zero-dependency standard-library implementation (`python_dependencies: []`) with lazy CLI loading.
- Multi-generation Prime Agent discovery across global (`~/.prime/agent`), project-local (`.prime/agent/skills`, `.agents/skills`), Continual Harness state, and all historical session formats (root JSONL, per-cwd subdirectories, flat `sessions/*.jsonl`, and `session-artifacts/` RLM child sessions).
- Verbatim Markdown skill import with Python-backed skill detection, `disable-model-invocation` handling, and Hermes `60`-char description index warnings.
- Ranked, deduplicated `§`-delimited `MEMORY.md` (`2,200` chars) and `USER.md` (`1,375` chars) merges with `80%` threshold warnings and full overflow Markdown archive exports.
- Profile-scoped `.tar.gz` backup/restore (`--list-backups`, `--restore`) and incremental digest sync (`--sync`, `import-sync.json`) protecting locally edited skills.
- Strict credential exclusion (`auth.json`, `models.json`, `.env`, `credentials.json`), secret/URL/header redaction, and path traversal/symlink guards.
- Report-only inventory for MCP servers, `AGENTS.md`, subagent/factory specs, `rlm.spawn`, TypeScript extensions, persistent thread goals, and cron/heartbeat schedules.
