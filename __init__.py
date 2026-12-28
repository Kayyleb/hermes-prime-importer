"""prime-importer — ``hermes import-prime`` community plugin for Hermes Agent.

Lightweight entry point: all discovery, parsing, mapping, and storage modules are
lazy-imported inside the CLI callbacks so plugin registration completes well within
``plugins.load_timeout_seconds``.
"""

from __future__ import annotations

HELP = "Preview and import skills, Continual Harness state, and session memories from Prime Agent"
DESCRIPTION = (
    "Local, read-only, preview-first migration and incremental digest-based sync from Prime Agent "
    "(~/.prime/agent and optional --project directories) into the active Hermes profile. "
    "Credentials and secrets are strictly excluded."
)


def _setup_cli(parser) -> None:
    from .cli import setup_cli

    setup_cli(parser)


def _handle_cli(args) -> None:
    from .cli import handle_cli

    exit_code = handle_cli(args)
    if exit_code:
        raise SystemExit(exit_code)


def register(ctx) -> None:
    """Plugin entry point called by the Hermes plugin loader."""
    ctx.register_cli_command(
        name="import-prime",
        help=HELP,
        description=DESCRIPTION,
        setup_fn=_setup_cli,
        handler_fn=_handle_cli,
    )


__all__ = ["register"]
