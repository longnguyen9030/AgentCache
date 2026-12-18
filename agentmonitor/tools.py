"""Verification commands: pricing coverage, reconciliation with cumulative counters, privacy check."""
from __future__ import annotations

import json
import random
from collections import defaultdict

from .app import App
from .ingest import reader


def check_pricing(app: App) -> int:
    p = app.pricing()
    rows = app.con.execute("SELECT model, source, COUNT(*) n FROM v_requests GROUP BY model, source ORDER BY n DESC").fetchall()
    missing = 0
    print(f"pricing.json updated_at={p.data.get('updated_at')}")
    for r in rows:
        mid = p.find(r["model"])
        mark = f"-> {mid}" if mid else "-> CHƯA CÓ GIÁ (cost = N/A)"
        missing += mid is None
        print(f"  {r['source']:6} {str(r['model']):32} {r['n']:>7} req  {mark}")
    return 1 if missing else 0


def reconcile(app: App) -> int:
    """Codex: sum of per-response usage vs the last cumulative thread_token_usage (or total_token_usage).
    Claude: one row per message.id and per requestId (cost-state is a per-process snapshot, shown as info)."""
    con = app.con
    bad = 0
    print("== Codex: per-request sum vs cumulative thread_token_usage ==")
    for s in con.execute("SELECT id, logged_usage_json FROM sessions WHERE source='codex' AND logged_usage_json IS NOT NULL"):
        logged = json.loads(s["logged_usage_json"])
        c = con.execute("""SELECT SUM(prompt_tokens) i, SUM(cache_read) c, SUM(output) o, COUNT(*) n
                           FROM v_requests WHERE session_id=?""", (s["id"],)).fetchone()
        diff = {k: (c[k2] or 0) - (logged.get(k) or 0) for k, k2 in
                (("input_tokens", "i"), ("cached_input_tokens", "c"), ("output_tokens", "o"))}
        ok = all(v == 0 for v in diff.values())
        bad += not ok
        print(f"  {'OK ' if ok else 'DIFF'} {s['id'][:48]:48} req={c['n']:>5} " + ("" if ok else json.dumps(diff)))
    print("== Claude: dedupe integrity (1 request = 1 message.id = 1 requestId) ==")
    for s in con.execute("SELECT id, logged_usage_json FROM sessions WHERE source='claude'"):
        r = con.execute("""SELECT COUNT(*) n, COUNT(DISTINCT turn_id) rid,
                                  SUM(turn_id IS NULL) no_rid FROM requests WHERE session_id=?""", (s["id"],)).fetchone()
        if not r["n"]:
            continue
        ok = r["n"] == r["rid"] + (r["no_rid"] or 0)
        bad += not ok
        info = ""
        if s["logged_usage_json"]:
            logged = json.loads(s["logged_usage_json"])
            lt = sum(int(v.get("cacheReadInputTokens", 0) or 0) for v in logged.values())
            ct = con.execute("SELECT SUM(cache_read) FROM requests WHERE session_id=?", (s["id"],)).fetchone()[0] or 0
            info = f"  (info: cost-state cache_read={lt:,} vs log={ct:,}; cost-state chỉ là snapshot của process cuối)"
        print(f"  {'OK ' if ok else 'DIFF'} {s['id'][:48]:48} req={r['n']:>5} requestIds={r['rid']:>5}{info}")
    return 1 if bad else 0


def _strings(o, out):
    if isinstance(o, str):
        if len(o) >= 40:
            out.append(o)
    elif isinstance(o, dict):
        for k, v in o.items():
            if k in ("content", "text", "input", "arguments", "output", "message", "thinking", "lastPrompt"):
                _strings(v, out)
            elif isinstance(v, (dict, list)):
                _strings(v, out)
    elif isinstance(o, list):
        for v in o:
            _strings(v, out)


def privacy_check(app: App, samples: int = 400) -> int:
    """Pick random content strings from the logs and make sure none appears in the DB file."""
    app.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    from . import config as config_mod
    db_path = config_mod.resolve(app.cfg, app.cfg["db_path"])
    blob = db_path.read_bytes()
    # identifiers we store on purpose (cwd paths, session ids, tool and model names) are not content
    allowed = [r[0] for r in app.con.execute(
        """SELECT path FROM projects UNION SELECT native_id FROM sessions UNION SELECT tool_name FROM tool_calls
           UNION SELECT model FROM requests WHERE model IS NOT NULL UNION SELECT key FROM requests""")]
    rng = random.Random(7)
    pool = []
    for source, path in reader.discover(app.cfg["log_roots"]):
        lines = []  # reservoir sample, the file is streamed (logs can be > 1 GB)
        try:
            with open(path, "rb") as f:
                for i, line in enumerate(f):
                    if len(lines) < 60:
                        lines.append(line)
                    else:
                        j = rng.randint(0, i)
                        if j < 60:
                            lines[j] = line
        except OSError:
            continue
        for raw in lines:
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            found = []
            _strings(o, found)
            for s in found:
                mid = len(s) // 2
                snip = s[max(0, mid - 16): mid + 16]
                if len(snip.strip()) >= 24 and not any(snip in p for p in allowed):
                    pool.append(snip)
    rng.shuffle(pool)
    pool = pool[:samples]
    leaks = [s for s in pool if s.encode("utf-8") in blob]
    print(f"privacy-check: {len(pool)} đoạn text lấy ngẫu nhiên từ log, {len(leaks)} đoạn xuất hiện trong DB.")
    for s in leaks[:10]:
        print("  LEAK:", repr(s[:40]))
    return 1 if leaks or not pool else 0
