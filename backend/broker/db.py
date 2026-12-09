"""SQLite storage. Every piece of state lives here, so a restart is just reopening the file."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);

-- What the broker knows -------------------------------------------------------

CREATE TABLE IF NOT EXISTS nodes (
    id             TEXT PRIMARY KEY,
    type           TEXT NOT NULL,
    team           TEXT NOT NULL,
    gpus           INTEGER NOT NULL,
    price_per_hour REAL NOT NULL,
    interruptible  INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL CHECK (status IN ('launching', 'ready', 'terminated')),
    draining       INTEGER NOT NULL DEFAULT 0,
    launched_at    INTEGER NOT NULL,
    ready_at       INTEGER,
    idle_since     INTEGER,
    terminated_at  INTEGER,
    end_reason     TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    team              TEXT NOT NULL,
    gpus              INTEGER NOT NULL CHECK (gpus IN (1, 2, 4, 8)),
    estimated_seconds INTEGER NOT NULL CHECK (estimated_seconds > 0),
    priority          TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high')),
    status            TEXT NOT NULL
                      CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    client_key        TEXT,
    node_id           TEXT REFERENCES nodes (id),
    submitted_at      INTEGER NOT NULL,
    started_at        INTEGER,
    finished_at       INTEGER,
    interruptions     INTEGER NOT NULL DEFAULT 0,
    UNIQUE (team, client_key)
);
CREATE INDEX IF NOT EXISTS jobs_by_status ON jobs (status, submitted_at);
CREATE INDEX IF NOT EXISTS jobs_by_node ON jobs (node_id, status);

-- One row each time a job runs on a node. A job has more than one only if a node was
-- taken from under it. GPU-hours and usage cost are computed from these.
CREATE TABLE IF NOT EXISTS runs (
    job_id     INTEGER NOT NULL REFERENCES jobs (id),
    node_id    TEXT NOT NULL REFERENCES nodes (id),
    started_at INTEGER NOT NULL,
    ended_at   INTEGER
);
CREATE INDEX IF NOT EXISTS runs_by_job ON runs (job_id);

CREATE TABLE IF NOT EXISTS launch_backoff (
    node_type     TEXT NOT NULL,
    interruptible INTEGER NOT NULL,
    failures      INTEGER NOT NULL,
    retry_at      INTEGER NOT NULL,
    PRIMARY KEY (node_type, interruptible)
);

-- The simulated world. The broker never reads these tables -------------------

CREATE TABLE IF NOT EXISTS provider_nodes (
    id             TEXT PRIMARY KEY,
    type           TEXT NOT NULL,
    price_per_hour REAL NOT NULL,
    state          TEXT NOT NULL
                   CHECK (state IN ('launching', 'ready', 'failed', 'reclaimed', 'terminated')),
    launched_at    INTEGER NOT NULL,
    ready_at       INTEGER,
    fails_at       INTEGER,
    reclaim_at     INTEGER,
    notified       INTEGER NOT NULL DEFAULT 0,
    ended_at       INTEGER
);

CREATE TABLE IF NOT EXISTS sim_outcomes (
    job_id         INTEGER PRIMARY KEY REFERENCES jobs (id),
    actual_seconds INTEGER NOT NULL,
    outcome        TEXT NOT NULL CHECK (outcome IN ('succeeded', 'failed', 'cancelled'))
);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open (and if needed create) the database. Use ":memory:" for a throwaway one."""
    # isolation_level=None turns off the driver's implicit transactions; we open them
    # ourselves in transaction() so that each command is one explicit unit of work.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Commit everything done inside the block, or nothing."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
