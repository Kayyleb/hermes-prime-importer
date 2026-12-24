# Contributing to `hermes-prime-importer`

Thank you for helping improve `hermes-prime-importer`! External contributions are welcome via pull requests, and every PR is reviewed and approved by the maintainer (`@Kayyleb`) before merging into `main`.

## Core Design & Security Rules

All contributions **must** preserve the plugin's non-negotiable guarantees:

1. **Zero third-party dependencies:** Standard library Python only (`python_dependencies: []`).
2. **Strictly offline & deterministic:** No network calls, no LLM calls, no subprocesses, no background daemons, and no self-updating logic.
3. **Lightweight plugin registration:** `__init__.py` must lazy-import CLI/parser modules inside callbacks so `register(ctx)` finishes instantaneously.
4. **No Hermes core overrides:** Use only public Hermes plugin APIs (`ctx.register_cli_command`, `hermes_constants`, `plugins.plugin_storage`, `hermes_cli.cli_output`, `hermes_yaml:safe_load`).
5. **Read-only on Prime Agent & strict credential exclusion:** Never write to Prime Agent directories, and never read, copy, or log credential files or secret values.

## Development Workflow

1. Fork `Kayyleb/hermes-prime-importer` and create a feature branch from `main`.
2. Make focused changes with tests in `tests/`.
3. Run the unit and integration test suite locally:
   ```bash
   python3 -m unittest discover -s tests -v
   ```
4. If you have Hermes Agent installed, verify the plugin passes validation cleanly:
   ```bash
   hermes plugins validate .
   ```
5. Open a pull request against `main` using the PR template.

## Reporting Bugs or Suggesting Features

Please use the GitHub issue templates and include:
- Hermes Agent and Python versions
- Prime Agent layout/version (if known)
- Output of `hermes import-prime --dry-run --json` (with any personal paths sanitized)
