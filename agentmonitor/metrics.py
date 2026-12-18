"""Aggregations for the dashboard. Every measurement is returned as {"v": value|None, "n": known, "of": total}
so the UI can show N/A (v is None) or mark partial coverage (n < of). Missing data is never filled in.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import threading
from collections import defaultdict
from datetime import datetime

from .pricing import Pricing

GROUP_DIMS = ("source", "project", "session", "model", "effort", "day")
SESSION_LEVEL = {"source", "project", "session", "day"}  # dims where tool/compaction metrics make sense


def _day(ts: str | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return ts[:10]


def M(v, n, of):
    return {"v": v, "n": n, "of": of}


class Store:
    """In-memory snapshot of the DB, rebuilt when a scan finished or pricing.json changed."""

    def __init__(self, con: sqlite3.Connection, pricing_getter, db_lock=None):
        self.con = con
        self.db_lock = db_lock or threading.RLock()
        self.pricing_getter = pricing_getter
        self._lock = threading.Lock()
        self._version = None
        self.requests: list[dict] = []
        self.tools: list[dict] = []
        self.compactions: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self.anomalies: list[dict] = []

    def refresh(self, force: bool = False) -> None:
        pricing: Pricing = self.pricing_getter()
        with self.db_lock:
            row = self.con.execute("SELECT v FROM meta WHERE k='data_version'").fetchone()
        version = ((row[0] if row else None), pricing.mtime)
        with self._lock, self.db_lock:
            if not force and version == self._version:
                return
            con = self.con
            self.sessions = {}
            for s in con.execute("""SELECT s.*, p.name AS project, p.path AS project_path
                                    FROM sessions s LEFT JOIN projects p ON p.id = s.project_id"""):
                d = dict(s)
                d["project"] = d["project"] or "(unknown)"
                self.sessions[d["id"]] = d
            reqs = []
            for r in con.execute("SELECT * FROM v_requests ORDER BY session_id, ts"):
                d = dict(r)
                s = self.sessions.get(d["session_id"], {})
                d["project"] = s.get("project", "(unknown)")
                d["day"] = _day(d["ts"])
                d["session"] = d["session_id"]
                d["effort"] = d["effort"] or None
                cw = d["context_window"] or s.get("context_window") or pricing.context_window(d["model"])
                d["window"] = cw
                d["cost"] = pricing.cost(d)
                reqs.append(d)
            self.requests = reqs
            self.tools = []
            for t in con.execute("""SELECT t.*, r.model, r.effort FROM tool_calls t
                                    LEFT JOIN requests r ON r.key = t.request_key ORDER BY t.session_id, t.ts"""):
                d = dict(t)
                s = self.sessions.get(d["session_id"], {})
                d.update(source=s.get("source"), project=s.get("project", "(unknown)"), day=_day(d["ts"]), session=d["session_id"])
                self.tools.append(d)
            self.compactions = []
            for c in con.execute("SELECT * FROM compactions"):
                d = dict(c)
                s = self.sessions.get(d["session_id"], {})
                d.update(source=s.get("source"), project=s.get("project", "(unknown)"), day=_day(d["ts"]), session=d["session_id"])
                self.compactions.append(d)
            self.anomalies = [dict(a) | {"detail": json.loads(a["detail_json"])} for a in
                              con.execute("SELECT * FROM anomalies ORDER BY ts DESC")]
            for a in self.anomalies:
                s = self.sessions.get(a["session_id"], {})
                a.update(source=s.get("source"), project=s.get("project", "(unknown)"), day=_day(a["ts"]))
            self._version = version

    # ---------- filtering ----------
    @staticmethod
    def _match(d: dict, f: dict) -> bool:
        for k in ("source", "project", "model", "effort", "session"):
            if f.get(k) and d.get(k) != f[k]:
                return False
        if f.get("date_from") and (d.get("day") or "") < f["date_from"]:
            return False
        if f.get("date_to") and (d.get("day") or "9999") > f["date_to"]:
            return False
        if not f.get("sidechain", True) and d.get("is_sidechain"):
            return False
        return True

    def filtered(self, f: dict):
        self.refresh()
        reqs = [r for r in self.requests if self._match(r, f)]
        tf = {k: v for k, v in f.items() if k not in ("model", "effort")}
        tools = [t for t in self.tools if self._match(t, tf) and
                 (not f.get("model") or t.get("model") == f["model"]) and
                 (not f.get("effort") or t.get("effort") == f["effort"])]
        comps = [c for c in self.compactions if self._match(c, tf)] if not (f.get("model") or f.get("effort")) else None
        return reqs, tools, comps


# ---------- measurement table ----------
def _sum(rows, col):
    vals = [r[col] for r in rows if r[col] is not None]
    return M(sum(vals) if vals else None, len(vals), len(rows))


def _pct(vals, q):
    if not vals:
        return None
    vals = sorted(vals)
    k = (len(vals) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def measure(reqs: list[dict], tools: list[dict] | None, comps: list[dict] | None, sessions: dict | None = None) -> dict:
    n = len(reqs)
    out = {"requests": M(n, n, n)}
    for col in ("uncached_input", "cache_read", "cache_write_5m", "cache_write_1h", "cache_write_unspecified",
                "output", "reasoning_output", "prompt_tokens"):
        out[col] = _sum(reqs, col)
    w = [r for r in reqs if any(r[c] is not None for c in ("cache_write_5m", "cache_write_1h", "cache_write_unspecified"))]
    out["cache_write"] = M(sum((r["cache_write_5m"] or 0) + (r["cache_write_1h"] or 0) + (r["cache_write_unspecified"] or 0) for r in w)
                           if w else None, len(w), n)
    known = [r for r in reqs if r["cache_read"] is not None and r["prompt_tokens"]]
    tot_prompt = sum(r["prompt_tokens"] for r in known)
    out["hit_rate"] = M(sum(r["cache_read"] for r in known) / tot_prompt if tot_prompt else None, len(known), n)
    ctx = [r["prompt_tokens"] for r in reqs if r["prompt_tokens"] is not None]
    out["ctx_avg"] = M(statistics.fmean(ctx) if ctx else None, len(ctx), n)
    out["ctx_p95"] = M(_pct(ctx, 0.95), len(ctx), n)
    out["ctx_max"] = M(max(ctx) if ctx else None, len(ctx), n)
    util = [r["prompt_tokens"] / r["window"] for r in reqs if r["prompt_tokens"] is not None and r.get("window")]
    out["util_avg"] = M(statistics.fmean(util) if util else None, len(util), n)
    out["util_max"] = M(max(util) if util else None, len(util), n)
    # context growth between consecutive main-thread requests of the same session
    by_s = defaultdict(list)
    for r in reqs:
        if not r["is_sidechain"] and r["prompt_tokens"] is not None:
            by_s[r["session_id"]].append(r)
    deltas = []
    for rs in by_s.values():
        rs.sort(key=lambda r: r["ts"] or "")
        deltas += [b["prompt_tokens"] - a["prompt_tokens"] for a, b in zip(rs, rs[1:])]
    pos = [d for d in deltas if d > 0]
    out["growth_avg"] = M(statistics.fmean(pos) if pos else None, len(pos), len(deltas))
    out["growth_max"] = M(max(deltas) if deltas else None, len(deltas), len(deltas))
    # cost
    priced = [r for r in reqs if r["cost"] is not None]
    def csum(key):
        vals = [r["cost"].get(key) for r in priced if r["cost"].get(key) is not None]
        return M(sum(vals) if vals else None, len(vals), n)
    out["cost"] = csum("total")
    for k in ("input", "cache_read", "output"):
        out[f"cost_{k}"] = csum(k)
    cw_vals = [sum(r["cost"].get(k, 0) for k in ("cache_write_5m", "cache_write_1h", "cache_write_unspecified")) for r in priced]
    out["cost_cache_write"] = M(sum(cw_vals) if cw_vals else None, len(cw_vals), n)
    out["cost_no_cache"] = csum("no_cache_total")
    out["savings"] = csum("savings")
    # session-level metrics (only meaningful when tools/comps were given)
    if tools is None:
        for k in ("tool_calls", "dup_calls", "dup_rate", "result_chars", "dup_result_chars", "compactions"):
            out[k] = M(None, 0, 0)
    else:
        seen = defaultdict(int)
        dup = dup_chars = chars = 0
        chars_known = 0
        for t in sorted(tools, key=lambda t: t["ts"] or ""):
            k = (t["session_id"], t["tool_name"], t["args_hash"])
            seen[k] += 1
            if t["result_chars"] is not None:
                chars += t["result_chars"]
                chars_known += 1
            if seen[k] > 1 and t["args_hash"]:
                dup += 1
                dup_chars += t["result_chars"] or 0
        nt = len(tools)
        out["tool_calls"] = M(nt, nt, nt)
        out["dup_calls"] = M(dup, nt, nt)
        out["dup_rate"] = M(dup / nt if nt else None, nt, nt)
        out["result_chars"] = M(chars if chars_known else None, chars_known, nt)
        out["dup_result_chars"] = M(dup_chars if chars_known else None, chars_known, nt)
        out["compactions"] = M(len(comps), len(comps), len(comps)) if comps is not None else M(None, 0, 0)
    if sessions is not None:
        ids = {r["session_id"] for r in reqs}
        lc = [sessions[i]["logged_cost_usd"] for i in ids if i in sessions and sessions[i]["logged_cost_usd"] is not None]
        out["logged_cost"] = M(sum(lc) if lc else None, len(lc), len(ids))
    else:
        out["logged_cost"] = M(None, 0, 0)
    return out


def breakdown(store: Store, group: str, f: dict) -> list[dict]:
    if group not in GROUP_DIMS:
        group = "model"
    reqs, tools, comps = store.filtered(f)
    groups = defaultdict(list)
    for r in reqs:
        groups[r.get(group)].append(r)
    tg, cg = defaultdict(list), defaultdict(list)
    if group in SESSION_LEVEL:
        for t in tools:
            tg[t.get(group)].append(t)
        for c in comps or []:
            cg[c.get(group)].append(c)
    rows = []
    for key in set(groups) | (set(tg) if group in SESSION_LEVEL else set()):
        m = measure(groups.get(key, []), tg.get(key, []) if group in SESSION_LEVEL else None,
                    cg.get(key, []) if group in SESSION_LEVEL and comps is not None else None,
                    store.sessions if group in ("session", "project", "source") else None)
        label = key
        if group == "session" and key in store.sessions:
            s = store.sessions[key]
            label = f"{s['project']} · {s['native_id'][:8]}"
        rows.append({"key": key, "label": label if label is not None else "(N/A)", "m": m})
    rows.sort(key=lambda r: -(r["m"]["cost"]["v"] or 0) - (r["m"]["prompt_tokens"]["v"] or 0) / 1e12)
    return rows


def overview(store: Store, f: dict) -> dict:
    reqs, tools, comps = store.filtered(f)
    total = measure(reqs, tools, comps, store.sessions)
    daily = defaultdict(list)
    for r in reqs:
        daily[r["day"]].append(r)
    series = []
    for day in sorted(k for k in daily if k):
        m = measure(daily[day], None, None)
        series.append({"day": day, "cost": m["cost"], "hit_rate": m["hit_rate"], "prompt_tokens": m["prompt_tokens"],
                       "requests": m["requests"]["v"]})
    anomalies = [a for a in store.anomalies if Store._match(a, {k: v for k, v in f.items() if k not in ("model", "effort")})]
    counts = defaultdict(int)
    for a in anomalies:
        counts[a["kind"]] += 1
    unpriced = sorted({r["model"] for r in reqs if r["cost"] is None and r["model"]})
    return {"total": total, "series": series, "anomaly_counts": counts, "unpriced_models": unpriced}


def session_list(store: Store, f: dict) -> list[dict]:
    rows = breakdown(store, "session", f)
    for r in rows:
        s = store.sessions.get(r["key"], {})
        r.update(source=s.get("source"), project=s.get("project"), started_at=s.get("started_at"), last_at=s.get("last_at"),
                 models=sorted({q["model"] for q in store.requests if q["session_id"] == r["key"] and q["model"]}))
    rows.sort(key=lambda r: r.get("last_at") or "", reverse=True)
    return rows


def session_detail(store: Store, sid: str) -> dict | None:
    store.refresh()
    s = store.sessions.get(sid)
    if not s:
        return None
    reqs = [r for r in store.requests if r["session_id"] == sid]
    reqs.sort(key=lambda r: r["ts"] or "")
    tools = [t for t in store.tools if t["session_id"] == sid]
    comps = [c for c in store.compactions if c["session_id"] == sid]
    series = []
    for r in reqs:
        hit = r["cache_read"] / r["prompt_tokens"] if r["cache_read"] is not None and r["prompt_tokens"] else None
        series.append({k: r[k] for k in ("key", "ts", "model", "effort", "is_sidechain", "uncached_input", "cache_read",
                                         "cache_write_5m", "cache_write_1h", "cache_write_unspecified", "prompt_tokens",
                                         "output", "reasoning_output", "window", "origin")}
                      | {"hit_rate": hit, "cost": r["cost"]["total"] if r["cost"] else None})
    agg = defaultdict(lambda: {"count": 0, "result_chars": 0, "chars_known": 0, "first": None, "last": None})
    for t in tools:
        a = agg[(t["tool_name"], t["args_hash"])]
        a["count"] += 1
        if t["result_chars"] is not None:
            a["result_chars"] += t["result_chars"]
            a["chars_known"] += 1
        a["first"] = a["first"] or t["ts"]
        a["last"] = t["ts"]
        a["mcp_server"] = t["mcp_server"]
    tool_rows = [{"tool_name": k[0], "args_hash": (k[1] or "")[:12], **v} for k, v in agg.items()]
    tool_rows.sort(key=lambda r: (-r["count"], -r["result_chars"]))
    # reconciliation against the agent's own cumulative counters
    recon = None
    if s.get("logged_usage_json"):
        logged = json.loads(s["logged_usage_json"])
        if s["source"] == "codex":
            recon = {"logged": {k: logged.get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")},
                     "computed": {"input_tokens": sum(r["prompt_tokens"] or 0 for r in reqs),
                                  "cached_input_tokens": sum(r["cache_read"] or 0 for r in reqs),
                                  "output_tokens": sum(r["output"] or 0 for r in reqs),
                                  "total_tokens": sum((r["prompt_tokens"] or 0) + (r["output"] or 0) for r in reqs)}}
        else:
            recon = {"logged": logged, "computed": _claude_model_totals(reqs)}
    return {
        "session": {k: s.get(k) for k in ("id", "source", "native_id", "project", "project_path", "parent_id", "started_at",
                                           "last_at", "context_window", "logged_cost_usd", "rate_primary_pct", "rate_secondary_pct")},
        "measure": measure(reqs, tools, comps, store.sessions),
        "series": series,
        "compactions": [c["ts"] for c in comps],
        "tools": tool_rows,
        "anomalies": [a for a in store.anomalies if a["session_id"] == sid],
        "reconcile": recon,
    }


def _claude_model_totals(reqs):
    out = defaultdict(lambda: defaultdict(int))
    for r in reqs:
        m = out[r["model"]]
        m["inputTokens"] += r["uncached_input"] or 0
        m["outputTokens"] += r["output"] or 0
        m["cacheReadInputTokens"] += r["cache_read"] or 0
        m["cacheCreationInputTokens"] += (r["cache_write_5m"] or 0) + (r["cache_write_1h"] or 0) + (r["cache_write_unspecified"] or 0)
        if r["cost"]:
            m["costUSD"] += r["cost"]["total"]
    return {k: dict(v) for k, v in out.items()}


def tools_view(store: Store, f: dict) -> dict:
    _, tools, _ = store.filtered(f)
    by_server = defaultdict(lambda: {"calls": 0, "dup": 0, "chars": 0})
    by_tool = defaultdict(lambda: {"calls": 0, "dup": 0, "chars": 0, "dup_chars": 0, "sessions": set(), "mcp_server": None})
    seen = defaultdict(int)
    for t in sorted(tools, key=lambda t: t["ts"] or ""):
        k = (t["session_id"], t["tool_name"], t["args_hash"])
        seen[k] += 1
        is_dup = seen[k] > 1 and bool(t["args_hash"])
        srv = t["mcp_server"] or "(built-in)"
        by_server[srv]["calls"] += 1
        by_server[srv]["dup"] += is_dup
        by_server[srv]["chars"] += t["result_chars"] or 0
        b = by_tool[t["tool_name"]]
        b["calls"] += 1
        b["dup"] += is_dup
        b["chars"] += t["result_chars"] or 0
        b["dup_chars"] += (t["result_chars"] or 0) if is_dup else 0
        b["sessions"].add(t["session_id"])
        b["mcp_server"] = srv
    tools_rows = [{"tool": k, **{kk: (len(vv) if kk == "sessions" else vv) for kk, vv in v.items()}} for k, v in by_tool.items()]
    tools_rows.sort(key=lambda r: -r["chars"])
    servers = [{"server": k, **v} for k, v in by_server.items()]
    servers.sort(key=lambda r: -r["calls"])
    return {"servers": servers, "tools": tools_rows}


def filter_options(store: Store) -> dict:
    store.refresh()
    def uniq(key):
        return sorted({r.get(key) for r in store.requests if r.get(key)})
    days = uniq("day")
    return {"source": uniq("source"), "project": uniq("project"), "model": uniq("model"), "effort": uniq("effort"),
            "date_min": days[0] if days else None, "date_max": days[-1] if days else None}
