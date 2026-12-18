"""Incremental, read-only scanning of JSONL session logs.

For each file we remember the byte offset of the last complete line plus a hash of the
first 4 KB. Next scan reads only new bytes. A shrunk file or a changed head means the file
was rewritten: it is re-read from 0, which is safe because every write is an idempotent upsert.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import sqlite3
import time
from contextlib import nullcontext
from datetime import datetime, timezone

from .base import REGISTRY, Ctx
from . import claude, codex  # noqa: F401  (registers parsers)

HEAD_BYTES = 4096
CHUNK = 8 * 1024 * 1024


def _head_hash(path: str, n: int = HEAD_BYTES) -> str:
    """Hash of the first n bytes (stored as '<len>:<sha>' so a short file can still grow)."""
    with open(path, "rb") as f:
        data = f.read(n)
    return f"{len(data)}:{hashlib.sha256(data).hexdigest()}"


def _stored_len(h: str | None) -> int:
    try:
        return int((h or "0:").split(":", 1)[0])
    except ValueError:
        return 0


def _stored_hash(h: str | None) -> str:
    return h or f"0:{hashlib.sha256(b'').hexdigest()}"


def discover(roots: list[dict]) -> list[tuple[str, str]]:
    out = []
    for root in roots:
        if not root.get("enabled", True):
            continue
        parser = REGISTRY.get(root.get("source"))
        base = os.path.expanduser(root.get("path", ""))
        if not parser or not os.path.isdir(base):
            continue
        for p in glob.glob(os.path.join(base, parser.pattern), recursive=True):
            if os.path.isfile(p):
                out.append((root["source"], os.path.normpath(p)))
    return sorted(set(out), key=lambda t: t[1])


def scan_file(con: sqlite3.Connection, source: str, path: str, key: bytes) -> dict:
    parser = REGISTRY[source]
    st = os.stat(path)
    row = con.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
    head = _head_hash(path)
    offset, state, bad = 0, {}, 0
    if row:
        if row["size"] == st.st_size and row["mtime"] == st.st_mtime:
            return {"path": path, "new_bytes": 0, "lines": 0, "touched": set()}
        offset, state, bad = row["offset"], json.loads(row["state_json"] or "{}"), row["bad_lines"]
        # rewritten / truncated / rotated file -> start over (writes are idempotent)
        if st.st_size < offset or _head_hash(path, _stored_len(row["head_hash"])) != _stored_hash(row["head_hash"]):
            offset, state, bad = 0, {}, 0
    ctx = Ctx(con, source, path, state, key)
    lines = 0
    start = offset
    with open(path, "rb") as f:  # read-only
        f.seek(offset)
        buf = b""
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            buf += chunk
            parts = buf.split(b"\n")
            buf = parts.pop()  # incomplete tail waits for the next scan
            for raw in parts:
                offset += len(raw) + 1
                raw = raw.strip()
                if not raw or not parser.wants(raw):
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    bad += 1
                    continue
                if isinstance(obj, dict):
                    parser.handle(obj, ctx)
                    lines += 1
    con.execute(
        """INSERT INTO files(path, source, size, mtime, offset, head_hash, state_json, last_scan, bad_lines)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, offset=excluded.offset,
             head_hash=excluded.head_hash, state_json=excluded.state_json, last_scan=excluded.last_scan,
             bad_lines=excluded.bad_lines""",
        (path, source, st.st_size, st.st_mtime, offset, head, json.dumps(ctx.state), _now(), bad),
    )
    con.commit()
    return {"path": path, "new_bytes": offset - start, "lines": lines, "touched": ctx.touched}


def scan(con: sqlite3.Connection, roots: list[dict], key: bytes, progress=None, lock=None) -> dict:
    lock = lock or nullcontext()
    t0 = time.time()
    files = discover(roots)
    touched: set[str] = set()
    total_bytes = total_lines = 0
    errors = []
    for i, (source, path) in enumerate(files):
        try:
            with lock:  # per file, so the dashboard stays responsive during a long first scan
                r = scan_file(con, source, path, key)
        except (OSError, sqlite3.Error) as e:
            with lock:
                con.rollback()
            errors.append({"path": path, "error": str(e)})
            continue
        touched |= r["touched"]
        total_bytes += r["new_bytes"]
        total_lines += r["lines"]
        if progress and r["new_bytes"]:
            progress(i + 1, len(files), path, r["new_bytes"])
    with lock:
        con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('last_scan', ?)", (_now(),))
        con.commit()
    return {"files": len(files), "new_bytes": total_bytes, "lines": total_lines,
            "touched_sessions": sorted(touched), "errors": errors, "seconds": round(time.time() - t0, 2)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
