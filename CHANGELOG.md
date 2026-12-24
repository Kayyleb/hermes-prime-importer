# Changelog

All notable changes to `hermes-prime-importer` are documented in this file.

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
