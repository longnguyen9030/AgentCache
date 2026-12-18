"""Anomaly detectors. Recomputed for every session touched by a scan.

Only measured facts are reported (gaps, model/effort switches, compactions); nothing is estimated.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime


def _t(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def run(con: sqlite3.Connection, cfg: dict, session_ids=None, pricing=None) -> int:
    d = cfg["detectors"]
    if session_ids is None:
        session_ids = [r[0] for r in con.execute("SELECT id FROM sessions")]
    total = 0
    for sid in session_ids:
        con.execute("DELETE FROM anomalies WHERE session_id=?", (sid,))
        found = []
        reqs = [dict(r) for r in con.execute(
            "SELECT * FROM v_requests WHERE session_id=? AND is_sidechain=0 ORDER BY ts", (sid,))]
        comps = [_t(r[0]) for r in con.execute("SELECT ts FROM compactions WHERE session_id=?", (sid,))]
        cw_sess = con.execute("SELECT context_window FROM sessions WHERE id=?", (sid,)).fetchone()
        cw_sess = cw_sess[0] if cw_sess else None
        found += _cache_drop(reqs, comps, d, pricing)
        found += _context(reqs, d, cw_sess, pricing)
        found += _dup_tools(con, sid, d)
        for a in found:
            con.execute("INSERT INTO anomalies(session_id, request_key, ts, kind, severity, detail_json) VALUES (?,?,?,?,?,?)",
                        (sid, a.get("request_key"), a.get("ts"), a["kind"], a["severity"], json.dumps(a["detail"])))
        total += len(found)
    con.commit()
    return total


def _hit(r):
    if r["cache_read"] is None or not r["prompt_tokens"]:
        return None
    return r["cache_read"] / r["prompt_tokens"]


def _cache_drop(reqs, comps, d, pricing):
    out = []
    win, pts, min_prompt = d["cache_drop_window"], d["cache_drop_points"], d["cache_drop_min_prompt"]
    hist: list[float] = []
    prev = None
    for r in reqs:
        h = _hit(r)
        if h is None:
            prev = r
            continue
        if len(hist) >= min(win, 3) and (r["prompt_tokens"] or 0) >= min_prompt:
            med = statistics.median(hist[-win:])
            if med - h >= pts:
                causes = []
                t0, t1 = _t(prev["ts"]) if prev else None, _t(r["ts"])
                gap = (t1 - t0).total_seconds() if t0 and t1 else None
                if gap is not None and gap > 3600:
                    causes.append("idle > 1h (1h cache TTL expired)")
                elif gap is not None and gap > 300:
                    causes.append("idle > 5m (5m cache TTL expired)")
                if prev and prev["model"] != r["model"]:
                    causes.append(f"model switched {prev['model']} → {r['model']}")
                if prev and prev["effort"] != r["effort"]:
                    causes.append(f"effort switched {prev['effort']} → {r['effort']}")
                if t0 and t1 and any(c and t0 <= c <= t1 for c in comps):
                    causes.append("context compacted")
                writes = (r["cache_write_5m"] or 0) + (r["cache_write_1h"] or 0) + (r["cache_write_unspecified"] or 0)
                cost = pricing.cost(r) if pricing else None
                out.append({
                    "kind": "cache_drop", "ts": r["ts"], "request_key": r["key"],
                    "severity": "high" if r["prompt_tokens"] >= 100000 else "medium",
                    "detail": {"hit_rate": round(h, 4), "median_prev": round(med, 4), "prompt_tokens": r["prompt_tokens"],
                               "cache_write_tokens": writes, "uncached_input": r["uncached_input"],
                               "gap_sec": round(gap) if gap is not None else None, "model": r["model"],
                               "causes": causes or ["no measurable cause in log (prefix changed?)"],
                               "request_cost_usd": round(cost["total"], 4) if cost else None},
                })
        hist.append(h)
        prev = r
    return out


def _context(reqs, d, cw_sess, pricing):
    out = []
    rs = [r for r in reqs if r["prompt_tokens"] is not None]
    deltas = [b["prompt_tokens"] - a["prompt_tokens"] for a, b in zip(rs, rs[1:])]
    mad = None
    if len(deltas) >= 5:
        med = statistics.median(deltas)
        mad = statistics.median(abs(x - med) for x in deltas)
    thr = max(d["context_jump_min_tokens"], d["context_jump_mad_k"] * mad if mad else 0)
    for (a, b), delta in zip(zip(rs, rs[1:]), deltas):
        if delta > thr:
            out.append({"kind": "context_jump", "ts": b["ts"], "request_key": b["key"],
                        "severity": "high" if delta > 3 * thr else "medium",
                        "detail": {"delta_tokens": delta, "threshold": round(thr), "from": a["prompt_tokens"],
                                   "to": b["prompt_tokens"], "model": b["model"]}})
    warned = False
    for r in rs:
        cw = r["context_window"] or cw_sess or (pricing.context_window(r["model"]) if pricing else None)
        if not cw:
            continue
        u = r["prompt_tokens"] / cw
        if u >= d["context_util_warn"] and not warned:
            warned = True
            out.append({"kind": "context_util", "ts": r["ts"], "request_key": r["key"],
                        "severity": "high" if u >= 0.95 else "medium",
                        "detail": {"utilization": round(u, 4), "prompt_tokens": r["prompt_tokens"], "context_window": cw,
                                   "window_source": "log" if (r["context_window"] or cw_sess) else "pricing.json"}})
        elif u < d["context_util_warn"] * 0.5:
            warned = False  # re-arm after compaction / reset
    return out


def _dup_tools(con, sid, d):
    out = []
    groups = defaultdict(list)
    for t in con.execute("SELECT * FROM tool_calls WHERE session_id=? AND args_hash IS NOT NULL ORDER BY ts", (sid,)):
        groups[(t["tool_name"], t["args_hash"])].append(t)
    for (name, h), ts in groups.items():
        if len(ts) < d["dup_tool_min_count"]:
            continue
        chars = [t["result_chars"] for t in ts if t["result_chars"] is not None]
        repeated = sum(chars[1:]) if len(chars) > 1 else (0 if chars else None)
        out.append({"kind": "dup_tool", "ts": ts[-1]["ts"], "request_key": ts[-1]["request_key"],
                    "severity": "high" if len(ts) >= 4 or (repeated or 0) > 20000 else "low",
                    "detail": {"tool": name, "mcp_server": ts[0]["mcp_server"], "args_hash": h[:12], "count": len(ts),
                               "repeated_result_chars": repeated, "first": ts[0]["ts"], "last": ts[-1]["ts"]}})
    return out
