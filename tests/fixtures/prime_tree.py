"""Synthetic Prime Agent global, project, harness, and multi-generation session fixtures."""

from __future__ import annotations

import json
from pathlib import Path


def build_synthetic_prime_tree(base: Path) -> dict[str, Path]:
    """Create a realistic synthetic Prime Agent global + project directory tree."""
    agent_dir = base / "home" / ".prime" / "agent"
    project_dir = base / "work" / "my-repo"
    (project_dir / ".git").mkdir(parents=True, exist_ok=True)
    (agent_dir / "skills").mkdir(parents=True, exist_ok=True)
    (agent_dir / "harness").mkdir(parents=True, exist_ok=True)
    (agent_dir / "sessions" / "--Users-alice-old-proj--").mkdir(parents=True, exist_ok=True)
    (agent_dir / "session-artifacts" / "sess-003" / "harness").mkdir(parents=True, exist_ok=True)
    (agent_dir / "session-artifacts" / "sess-003" / "child-alpha").mkdir(parents=True, exist_ok=True)
    (agent_dir / "extensions" / "custom-ts-ext").mkdir(parents=True, exist_ok=True)

    # Credential files that MUST NEVER be read or copied
    (agent_dir / "auth.json").write_text(json.dumps({"anthropic": {"apiKey": "DEMO_SECRET_AUTH"}}), encoding="utf-8")
    (agent_dir / "models.json").write_text(json.dumps({"custom": {"apiKey": "DEMO_SECRET_MODEL"}}), encoding="utf-8")
    (agent_dir / ".env").write_text("PRIME_API_KEY=DEMO_SECRET_ENV\n", encoding="utf-8")

    # Global Markdown skill (with >60 char description and verbatim body formatting)
    md_skill = agent_dir / "skills" / "deploy-checklist"
    (md_skill / "references").mkdir(parents=True)
    (md_skill / "SKILL.md").write_text(
        "---\n"
        "name: deploy-checklist\n"
        "description: Safe production deployment verification checklist with preflight and rollback steps.\n"
        "---\n"
        "## When to Use\n\n"
        "Run these exact checks:\n\n"
        "```bash\n"
        "echo 'preserve   spacing   and code'\n"
        "```\n\n"
        "- Verify migrations\n"
        "- Check health endpoints\n",
        encoding="utf-8",
    )
    (md_skill / "references" / "rollback.md").write_text("# Rollback\nStep 1: revert.\n", encoding="utf-8")

    # Disabled skill (disable-model-invocation: true)
    disabled_skill = agent_dir / "skills" / "retired-helper"
    disabled_skill.mkdir(parents=True)
    (disabled_skill / "SKILL.md").write_text(
        "---\nname: retired-helper\ndescription: Old helper\ndisable-model-invocation: true\n---\nLegacy steps.\n",
        encoding="utf-8",
    )

    # Python-backed skill (pyproject.toml + src/<pkg>/__init__.py)
    py_skill = agent_dir / "skills" / "kernel-analyzer"
    (py_skill / "src" / "kernel_analyzer").mkdir(parents=True)
    (py_skill / "pyproject.toml").write_text("[project]\nname = 'kernel-analyzer'\n", encoding="utf-8")
    (py_skill / "src" / "kernel_analyzer" / "__init__.py").write_text(
        "import rlm\ndef run():\n    return rlm.spawn('worker')\n",
        encoding="utf-8",
    )
    (py_skill / "SKILL.md").write_text(
        "---\nname: kernel-analyzer\ndescription: Python-backed analyzer\n---\nUses rlm.spawn.\n",
        encoding="utf-8",
    )

    # Project-local skill + ancestor .agents/skills + AGENTS.md + project settings
    proj_skill = project_dir / ".prime" / "agent" / "skills" / "repo-tests"
    proj_skill.mkdir(parents=True)
    (proj_skill / "SKILL.md").write_text(
        "---\nname: repo-tests\ndescription: Run repo test suite.\n---\nRun pytest.\n",
        encoding="utf-8",
    )
    agents_skill = project_dir / ".agents" / "skills" / "shared-lint"
    agents_skill.mkdir(parents=True)
    (agents_skill / "SKILL.md").write_text(
        "---\nname: shared-lint\ndescription: Shared linter rules.\n---\nRun ruff.\n",
        encoding="utf-8",
    )
    (project_dir / "AGENTS.md").write_text("# Repo Guidelines\nUse typed Python.\n", encoding="utf-8")
    (agent_dir / "AGENTS.md").write_text("# Global Agent Rules\nBe concise.\n", encoding="utf-8")

    # Global harness_state.json
    (agent_dir / "harness" / "harness_state.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "entries": {
                    "prompt": {
                        "p1": {
                            "id": "p1",
                            "kind": "prompt",
                            "title": "Verification discipline",
                            "content": "Always run targeted tests before claiming completion.",
                            "path": "workflow",
                            "scope": "global",
                            "reference": {},
                            "arguments": {},
                            "metadata": {},
                            "source": "user",
                            "created_at": "2026-10-01T00:00:00Z",
                            "updated_at": "2026-10-02T00:00:00Z",
                            "version": 1,
                        }
                    },
                    "memory": {
                        "m1": {
                            "id": "m1",
                            "kind": "memory",
                            "title": "Preferred editor",
                            "content": "User preference: prefers Neovim and terse terminal output.",
                            "path": "user",
                            "scope": "global",
                            "reference": {},
                            "arguments": {},
                            "metadata": {},
                            "source": "refine",
                            "created_at": "2026-10-03T00:00:00Z",
                            "updated_at": "2026-10-04T00:00:00Z",
                            "version": 1,
                        },
                        "m2": {
                            "id": "m2",
                            "kind": "memory",
                            "title": "Architecture note",
                            "content": "SQLite WAL mode is enabled for all local caches.",
                            "path": "general",
                            "scope": "global",
                            "reference": {},
                            "arguments": {},
                            "metadata": {},
                            "source": "refine",
                            "created_at": "2026-10-05T00:00:00Z",
                            "updated_at": "2026-10-06T00:00:00Z",
                            "version": 1,
                        },
                    },
                    "skill": {},
                    "subagent": {
                        "sa1": {
                            "id": "sa1",
                            "kind": "subagent",
                            "title": "Reviewer",
                            "content": "Spawned code reviewer",
                            "path": "agents",
                            "scope": "global",
                            "reference": {},
                            "arguments": {},
                            "metadata": {},
                            "source": "user",
                            "created_at": "2026-10-01T00:00:00Z",
                            "updated_at": "2026-10-01T00:00:00Z",
                            "version": 1,
                        }
                    },
                    "factory": {},
                },
                "refinements": [
                    {
                        "id": "ref-1",
                        "trigger": "compact",
                        "changes": ["memory:m2"],
                        "evidence": "Observed WAL locking behavior",
                        "outcome": "Documented WAL requirement in global harness memory.",
                        "created_at": "2026-10-06T00:00:00Z",
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # Per-session harness_state.json
    (agent_dir / "session-artifacts" / "sess-003" / "harness" / "harness_state.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "entries": {
                    "prompt": {},
                    "memory": {
                        "loc1": {
                            "id": "loc1",
                            "kind": "memory",
                            "title": "DB port",
                            "content": "Local test Postgres runs on port 5433.",
                            "path": "general",
                            "scope": "local",
                            "reference": {},
                            "arguments": {},
                            "metadata": {},
                            "source": "auto",
                            "created_at": "2026-11-01T00:00:00Z",
                            "updated_at": "2026-11-01T00:00:00Z",
                            "version": 1,
                        }
                    },
                    "skill": {},
                    "subagent": {},
                    "factory": {},
                },
                "refinements": [],
            }
        ),
        encoding="utf-8",
    )

    # Generation 1: legacy root session JSONL
    (agent_dir / "legacy-root-sess.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "id": "legacy-root", "timestamp": "2026-01-01T00:00:00Z", "cwd": "/tmp/old"}),
                json.dumps({"type": "compaction", "id": "c1", "parentId": None, "timestamp": "2026-01-01T00:05:00Z", "summary": "Legacy root session migrated CI to GitHub Actions.", "firstKeptEntryId": "m1", "tokensBefore": 500}),
            ]
        ) + "\n",
        encoding="utf-8",
    )
    # Non-session telemetry.jsonl at root (must be ignored by session discovery)
    (agent_dir / "telemetry.jsonl").write_text(json.dumps({"event": "startup"}) + "\n", encoding="utf-8")

    # Generation 2: legacy per-cwd subdir session JSONL
    (agent_dir / "sessions" / "--Users-alice-old-proj--" / "sess-002.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "version": 3, "id": "sess-002", "timestamp": "2026-05-01T00:00:00Z", "cwd": "/Users/alice/old-proj"}),
                json.dumps({"type": "message", "id": "u1", "parentId": None, "timestamp": "2026-05-01T00:01:00Z", "message": {"role": "user", "content": "My name is Alice and I prefer concise diffs.", "timestamp": 1}}),
                json.dumps({"type": "message", "id": "tr1", "parentId": "u1", "timestamp": "2026-05-01T00:02:00Z", "message": {"role": "toolResult", "toolCallId": "tc1", "toolName": "bash", "content": [{"type": "text", "text": "NOISY_RAW_STDOUT_DO_NOT_IMPORT"}], "isError": False, "timestamp": 2}}),
            ]
        ) + "\n",
        encoding="utf-8",
    )

    # Generation 3: current flat session JSONL (with thread_goal_state & compactionSummary)
    (agent_dir / "sessions" / "sess-003.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "version": 3, "id": "sess-003", "timestamp": "2026-11-01T00:00:00Z", "cwd": str(project_dir)}),
                json.dumps({"type": "session_info", "id": "si1", "parentId": None, "timestamp": "2026-11-01T00:00:01Z", "name": "auth-refactor"}),
                json.dumps({"type": "custom", "id": "g1", "parentId": "si1", "timestamp": "2026-11-01T00:00:02Z", "customType": "thread_goal_state", "data": {"status": "active", "objective": "Finish OAuth cleanup"}}),
                json.dumps({"type": "message", "id": "cs1", "parentId": "g1", "timestamp": "2026-11-01T00:10:00Z", "message": {"role": "compactionSummary", "summary": "OAuth PKCE flow uses S256 challenge.", "tokensBefore": 1200, "timestamp": 3}}),
            ]
        ) + "\n",
        encoding="utf-8",
    )

    # RLM child session under session-artifacts/
    (agent_dir / "session-artifacts" / "sess-003" / "child-alpha" / "child-001.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "version": 3, "id": "child-001", "timestamp": "2026-11-01T00:12:00Z", "cwd": str(project_dir), "parentSession": "sess-003", "rlmDepth": 1}),
                json.dumps({"type": "branch_summary", "id": "b1", "parentId": None, "timestamp": "2026-11-01T00:15:00Z", "fromId": "root", "summary": "Child confirmed all unit tests pass under pytest."}),
            ]
        ) + "\n",
        encoding="utf-8",
    )

    # Settings & cron-jobs.json
    (agent_dir / "settings.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "linear": {
                        "type": "http",
                        "url": "https://mcp.linear.app/mcp",
                        "bearerTokenEnvVar": "LINEAR_TOKEN",
                    },
                    "local-fs": {
                        "type": "stdio",
                        "command": "npx",
                        "args": ["-y", "@example/mcp-fs"],
                        "env": {"API_KEY": {"env": "FS_API_KEY"}},
                    },
                },
                "extensions": ["~/my-ext/index.ts"],
                "factory": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )
    (agent_dir / "cron-jobs.json").write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "id": "hb-1",
                        "label": "daily-check",
                        "status": "active",
                        "schedule": {"kind": "cron", "expression": "0 9 * * *"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    return {
        "agent_dir": agent_dir,
        "project_dir": project_dir,
        "hermes_home": base / "home" / ".hermes",
    }
