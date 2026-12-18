"""SQLite schema. Only numbers, model/tool names, cwd paths, timestamps and hashes are stored.

Never store prompt text, source code, tool outputs or assets here.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path        TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    size        INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    offset      INTEGER NOT NULL DEFAULT 0,
    head_hash   TEXT,
    state_json  TEXT NOT NULL DEFAULT '{}',
    last_scan   TEXT,
    bad_lines   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS projects (
    id    INTEGER PRIMARY KEY,
    path  TEXT UNIQUE NOT NULL,
    name  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id                  TEXT PRIMARY KEY,         -- '<source>:<native id>'
    source              TEXT NOT NULL,
    native_id           TEXT NOT NULL,
    project_id          INTEGER REFERENCES projects(id),
    parent_id           TEXT,
    started_at          TEXT,
    last_at             TEXT,
    context_window      INTEGER,
    -- cumulative snapshots written by the agent: overwritten, never summed
    logged_cost_usd     REAL,
    logged_usage_json   TEXT,
    rate_primary_pct    REAL,
    rate_secondary_pct  REAL
);

CREATE TABLE IF NOT EXISTS requests (
    key                      TEXT PRIMARY KEY,    -- claude:<message.id> | codex:<response_id> | codex:tc:<sid>:<total>
    source                   TEXT NOT NULL,
    origin                   TEXT NOT NULL,       -- message | record | token_count
    session_id               TEXT NOT NULL,
    turn_id                  TEXT,
    ts                       TEXT,
    model                    TEXT,
    effort                   TEXT,
    is_sidechain             INTEGER NOT NULL DEFAULT 0,
    uncached_input           INTEGER,
    cache_read               INTEGER,
    cache_write_5m           INTEGER,
    cache_write_1h           INTEGER,
    cache_write_unspecified  INTEGER,
    prompt_tokens            INTEGER,             -- full context sent = uncached + read + writes
    output                   INTEGER,
    reasoning_output         INTEGER,
    context_window           INTEGER,
    speed                    TEXT,
    inference_geo            TEXT
);
CREATE INDEX IF NOT EXISTS ix_req_session ON requests(session_id, ts);

CREATE TABLE IF NOT EXISTS tool_calls (
    key           TEXT PRIMARY KEY,               -- '<source>:<call id>'
    session_id    TEXT NOT NULL,
    request_key   TEXT,
    ts            TEXT,
    tool_name     TEXT NOT NULL,
    mcp_server    TEXT,
    args_hash     TEXT,                           -- HMAC-SHA256 with local key, never the args
    result_chars  INTEGER                         -- length only, never the content
);
CREATE INDEX IF NOT EXISTS ix_tool_session ON tool_calls(session_id, tool_name, args_hash);

CREATE TABLE IF NOT EXISTS compactions (
    session_id  TEXT NOT NULL,
    ts          TEXT NOT NULL,
    PRIMARY KEY (session_id, ts)
);

CREATE TABLE IF NOT EXISTS anomalies (
    id           INTEGER PRIMARY KEY,
    session_id   TEXT NOT NULL,
    request_key  TEXT,
    ts           TEXT,
    kind         TEXT NOT NULL,                   -- cache_drop | context_jump | context_util | dup_tool
    severity     TEXT NOT NULL,
    detail_json  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_anom_session ON anomalies(session_id);

CREATE TABLE IF NOT EXISTS meta (
    k  TEXT PRIMARY KEY,
    v  TEXT
);

-- Requests that count. Codex 'token_count' rows are a fallback for old logs and are
-- only used when the session has no per-response 'record' rows.
CREATE VIEW IF NOT EXISTS v_requests AS
SELECT r.* FROM requests r
WHERE r.origin <> 'token_count'
   OR NOT EXISTS (SELECT 1 FROM requests r2
                  WHERE r2.session_id = r.session_id AND r2.origin = 'record');
"""


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    migrate(con)
    return con


def migrate(con: sqlite3.Connection) -> None:
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    if ver < 1:
        con.executescript(SCHEMA)
        con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        con.commit()
    # future: if ver < 2: ALTER TABLE ...


def wipe(con: sqlite3.Connection) -> None:
    """Drop all derived data (used by 'rebuild'). Log files are never touched."""
    for t in ("anomalies", "compactions", "tool_calls", "requests", "sessions", "projects", "files", "meta"):
        con.execute(f"DELETE FROM {t}")
    con.commit()
