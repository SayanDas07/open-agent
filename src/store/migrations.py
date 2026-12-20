"""Versioned schema migrations, tracked with ``PRAGMA user_version``.

Never edit a released migration; append a new one. Large data (event logs,
artifacts) lives in run folders on disk, and the database holds state and
pointers only. See ``src/docs/DESIGN.md`` (3.13 Data model and storage).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    """One schema step."""

    version: int
    description: str
    sql: str


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        description="agents cache, runs, sessions, node runs",
        sql="""
        -- Discovery cache. Rows are replaced on refresh, so nothing references it.
        CREATE TABLE agents (
            id           TEXT PRIMARY KEY,
            binary_path  TEXT,                        -- NULL when not installed
            version      TEXT,
            auth_state   TEXT NOT NULL
                         CHECK (auth_state IN ('ok', 'logged_out', 'unknown', 'not_installed')),
            auth_detail  TEXT,                        -- auth method, or why the state is unknown
            caps_json    TEXT,                        -- NULL when not installed
            models_json  TEXT NOT NULL DEFAULT '[]',  -- detected models; config merges at read time
            efforts_json TEXT NOT NULL DEFAULT '[]',  -- agent-level effort levels (agent's names)
            efforts_source TEXT CHECK (efforts_source IN ('builtin', 'live')),
            checked_at   TEXT NOT NULL
        ) STRICT;

        CREATE TABLE runs (
            id          TEXT PRIMARY KEY,
            input_json  TEXT NOT NULL,
            status      TEXT NOT NULL CHECK (status IN
                        ('pending', 'running', 'waiting', 'succeeded', 'failed', 'cancelled')),
            cwd         TEXT NOT NULL,
            started_at  TEXT NOT NULL,
            ended_at    TEXT
        ) STRICT;
        CREATE INDEX runs_started_at ON runs (started_at);

        CREATE TABLE sessions (
            id                TEXT PRIMARY KEY,
            run_id            TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
            name              TEXT NOT NULL,
            agent             TEXT NOT NULL,
            agent_session_id  TEXT,                   -- NULL until the agent reports it
            created_at        TEXT NOT NULL,
            last_used_at      TEXT NOT NULL,
            UNIQUE (run_id, name)
        ) STRICT;

        CREATE TABLE node_runs (
            id           INTEGER PRIMARY KEY,
            run_id       TEXT NOT NULL REFERENCES runs (id) ON DELETE CASCADE,
            node_id      TEXT NOT NULL,
            attempt      INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1),
            loop_round   INTEGER NOT NULL DEFAULT 0 CHECK (loop_round >= 0),
            agent        TEXT,                        -- NULL for non-agent nodes
            model        TEXT,
            effort       TEXT,                        -- the agent's own effort level name
            permissions  TEXT CHECK (permissions IN ('read', 'edit', 'full')),
            session_id   TEXT REFERENCES sessions (id),
            status       TEXT NOT NULL CHECK (status IN
                         ('pending', 'running', 'succeeded', 'failed', 'cancelled', 'skipped')),
            output_json  TEXT,
            usage_json   TEXT,
            error        TEXT,
            started_at   TEXT,
            ended_at     TEXT,
            UNIQUE (run_id, node_id, loop_round, attempt)
        ) STRICT;
        CREATE INDEX node_runs_session_id ON node_runs (session_id);
        """,
    ),
    Migration(
        version=2,
        description="profiles, workflow runs, worktrees, resume state",
        sql="""
        -- The discovery cache is replaceable; rebuild it for profile-based sources.
        DROP TABLE agents;
        CREATE TABLE agents (
            id           TEXT PRIMARY KEY,
            binary_path  TEXT,
            version      TEXT,
            auth_state   TEXT NOT NULL
                         CHECK (auth_state IN ('ok', 'logged_out', 'unknown', 'not_installed')),
            auth_detail  TEXT,
            caps_json    TEXT,
            models_json  TEXT NOT NULL DEFAULT '[]',
            efforts_json TEXT NOT NULL DEFAULT '[]',
            efforts_source TEXT CHECK (efforts_source IN ('profile', 'live')),
            checked_at   TEXT NOT NULL
        ) STRICT;

        ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'exec'
            CHECK (kind IN ('exec', 'workflow'));
        ALTER TABLE runs ADD COLUMN workflow TEXT;        -- workflow name
        ALTER TABLE runs ADD COLUMN workflow_path TEXT;   -- file it was loaded from
        ALTER TABLE runs ADD COLUMN workflow_hash TEXT;   -- sha256 of that file at start
        ALTER TABLE runs ADD COLUMN repo TEXT;            -- the user's repository
        ALTER TABLE runs ADD COLUMN base_branch TEXT;     -- branch checked out at start
        ALTER TABLE runs ADD COLUMN base_commit TEXT;     -- commit the run branched from
        ALTER TABLE runs ADD COLUMN branch TEXT;          -- openagent/<run-id>
        ALTER TABLE runs ADD COLUMN worktree TEXT;        -- path of the run worktree
        ALTER TABLE runs ADD COLUMN pid INTEGER;          -- orchestrator process while running
        ALTER TABLE runs ADD COLUMN state_json TEXT;      -- engine snapshot for resume
        ALTER TABLE runs ADD COLUMN error TEXT;
        ALTER TABLE runs ADD COLUMN merged_at TEXT;
        ALTER TABLE runs ADD COLUMN discarded_at TEXT;

        ALTER TABLE node_runs ADD COLUMN lane TEXT;       -- worktree lane the node ran in
        ALTER TABLE node_runs ADD COLUMN commit_sha TEXT; -- commit made after the node
        """,
    ),
    Migration(
        version=3,
        description="ACP-only agents: forget cached detection results",
        sql="""
        DELETE FROM agents;
        """,
    ),
    Migration(
        version=4,
        description="Checkpoint cumulative agent budgets and compact session handoffs",
        sql="""
        ALTER TABLE runs ADD COLUMN prompt_count INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE runs ADD COLUMN reported_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE runs ADD COLUMN reported_usd REAL NOT NULL DEFAULT 0;
        ALTER TABLE sessions ADD COLUMN context_tokens INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE sessions ADD COLUMN summary TEXT NOT NULL DEFAULT '';
        """,
    ),
    Migration(
        version=5,
        description="Context window size as reported by the agent",
        sql="""
        ALTER TABLE sessions ADD COLUMN context_window INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    Migration(
        version=6,
        description="Conversation history owned by openagent",
        sql="""
        CREATE TABLE turns (
            id          INTEGER PRIMARY KEY,
            session_id  TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
            request     TEXT NOT NULL,                -- what was asked
            answer      TEXT NOT NULL,                -- the agent's final answer (bounded)
            tools_json  TEXT NOT NULL DEFAULT '[]',   -- titles of the tools it used
            tokens      INTEGER NOT NULL,             -- estimated size when sent again
            compacted   INTEGER NOT NULL DEFAULT 0 CHECK (compacted IN (0, 1)),
            created_at  TEXT NOT NULL
        ) STRICT;
        CREATE INDEX turns_by_session ON turns (session_id, id);
        ALTER TABLE sessions ADD COLUMN history_summary TEXT NOT NULL DEFAULT '';
        """,
    ),
)
