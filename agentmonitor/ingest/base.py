"""Parser interface, registry and the shared write helpers every parser uses.

Adding a new agent source = one module with a Parser subclass + register().
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from pathlib import PurePath, PureWindowsPath

REGISTRY: dict[str, "Parser"] = {}


def register(parser: "Parser") -> "Parser":
    REGISTRY[parser.source] = parser
    return parser


class Parser:
    source: str = ""
    pattern: str = "**/*.jsonl"

    def wants(self, raw: bytes) -> bool:
        """Cheap byte-level prefilter so huge irrelevant lines are never JSON-decoded."""
        return True

    def handle(self, obj: dict, ctx: "Ctx") -> None:
        raise NotImplementedError


class Ctx:
    """Per-file ingest context: DB handle, persisted parser state, touched sessions."""

    def __init__(self, con: sqlite3.Connection, source: str, path: str, state: dict, key: bytes):
        self.con = con
        self.source = source
        self.path = path
        self.state = state
        self._key = key
        self.touched: set[str] = set()

    # ---------- hashing (privacy: args are reduced to an HMAC, never stored) ----------
    def hash_args(self, args) -> str | None:
        if args is None:
            return None
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                pass
        canon = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hmac.new(self._key, canon.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    # ---------- writes ----------
    def project_id(self, cwd: str | None) -> int | None:
        if not cwd:
            return None
        norm = cwd.rstrip("\\/") or cwd
        name = (PureWindowsPath(norm).name if ("\\" in norm or ":" in norm) else PurePath(norm).name) or norm
        self.con.execute("INSERT OR IGNORE INTO projects(path, name) VALUES (?, ?)", (norm, name))
        return self.con.execute("SELECT id FROM projects WHERE path=?", (norm,)).fetchone()[0]

    def session(self, native_id: str, ts: str | None = None, cwd: str | None = None,
                parent: str | None = None, context_window: int | None = None) -> str:
        sid = f"{self.source}:{native_id}"
        pid = self.project_id(cwd)
        self.con.execute(
            """INSERT INTO sessions(id, source, native_id, project_id, parent_id, started_at, last_at, context_window)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 project_id     = COALESCE(sessions.project_id, excluded.project_id),
                 parent_id      = COALESCE(sessions.parent_id, excluded.parent_id),
                 started_at     = CASE WHEN excluded.started_at IS NOT NULL AND (sessions.started_at IS NULL OR excluded.started_at < sessions.started_at) THEN excluded.started_at ELSE sessions.started_at END,
                 last_at        = CASE WHEN excluded.last_at IS NOT NULL AND (sessions.last_at IS NULL OR excluded.last_at > sessions.last_at) THEN excluded.last_at ELSE sessions.last_at END,
                 context_window = COALESCE(excluded.context_window, sessions.context_window)""",
            (sid, self.source, native_id, pid, parent and f"{self.source}:{parent}", ts, ts, context_window),
        )
        self.touched.add(sid)
        return sid

    def request(self, row: dict) -> None:
        """Idempotent upsert. A repeated key keeps the copy with the largest output count
        (Claude writes one message across several streamed lines)."""
        cols = ["key", "source", "origin", "session_id", "turn_id", "ts", "model", "effort", "is_sidechain",
                "uncached_input", "cache_read", "cache_write_5m", "cache_write_1h", "cache_write_unspecified",
                "prompt_tokens", "output", "reasoning_output", "context_window", "speed", "inference_geo"]
        vals = [row.get(c) for c in cols]
        upd = ", ".join(f"{c}=excluded.{c}" for c in cols[1:])
        self.con.execute(
            f"""INSERT INTO requests({','.join(cols)}) VALUES ({','.join('?' * len(cols))})
                ON CONFLICT(key) DO UPDATE SET {upd}
                WHERE COALESCE(excluded.output, -1) >= COALESCE(requests.output, -1)""",
            vals,
        )
        self.touched.add(row["session_id"])

    def tool_call(self, key: str, session_id: str, ts: str | None, name: str, args,
                  request_key: str | None = None, namespace: str | None = None) -> None:
        server = namespace
        if server and server.startswith("mcp__"):
            server = server[5:].rstrip("_")
        if not server and name.startswith("mcp__"):
            parts = name.split("__")
            server = parts[1] if len(parts) >= 3 else None
        self.con.execute(
            """INSERT INTO tool_calls(key, session_id, request_key, ts, tool_name, mcp_server, args_hash)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET request_key = COALESCE(tool_calls.request_key, excluded.request_key)""",
            (f"{self.source}:{key}", session_id, request_key, ts, name, server, self.hash_args(args)),
        )
        self.touched.add(session_id)

    def tool_result(self, key: str, chars: int | None) -> None:
        self.con.execute("UPDATE tool_calls SET result_chars=? WHERE key=?", (chars, f"{self.source}:{key}"))

    def compaction(self, session_id: str, ts: str | None) -> None:
        if ts:
            self.con.execute("INSERT OR IGNORE INTO compactions(session_id, ts) VALUES (?,?)", (session_id, ts))
            self.touched.add(session_id)

    def session_snapshot(self, session_id: str, **fields) -> None:
        """Overwrite cumulative counters (never add them up)."""
        allowed = {"logged_cost_usd", "logged_usage_json", "rate_primary_pct", "rate_secondary_pct", "context_window"}
        sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not sets:
            return
        self.con.execute(
            f"UPDATE sessions SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
            (*sets.values(), session_id),
        )


# ---------- small helpers shared by parsers ----------
def num(d: dict | None, key: str):
    """Integer field or None when missing (missing data must stay N/A, never 0)."""
    if not isinstance(d, dict):
        return None
    v = d.get(key)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def text_len(content) -> int | None:
    """Length of a tool result, counting only text parts. Content itself is discarded."""
    if content is None:
        return None
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, str):
                total += len(part)
            elif isinstance(part, dict):
                t = part.get("text")
                if isinstance(t, str):
                    total += len(t)
        return total
    if isinstance(content, dict):
        return text_len(content.get("content") if "content" in content else content.get("text"))
    return None
