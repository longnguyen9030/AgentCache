"""Codex rollout logs (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl).

Normalisation notes
- 'token_usage_record' = usage of ONE response, keyed by response_id. This is the primary source.
- token_usage_record.thread_token_usage is CUMULATIVE: stored as the reconciliation snapshot.
- 'event_msg/token_count' has total_token_usage (CUMULATIVE, can lag the last responses) and last_token_usage. The
  cumulative total is stored only as a snapshot. For old logs without token_usage_record a
  fallback row is written from last_token_usage, keyed by the cumulative total so repeated
  emissions of the same total collapse into one row (see v_requests).
- input_tokens INCLUDES cached_input_tokens (and cache writes), unlike Claude.
- Lines carry no session id, so the file's session/turn state is persisted between scans.
"""
from __future__ import annotations

import json

from .base import Ctx, Parser, num, register, text_len

_MAX_TURNS = 200


class CodexParser(Parser):
    source = "codex"
    pattern = "**/rollout-*.jsonl"

    def wants(self, raw: bytes) -> bool:
        # skip bulky message/reasoning items early
        head = raw[:160]
        return not (b'"payload":{"type":"message"' in head or b'"payload":{"type":"reasoning"' in head)

    def handle(self, o: dict, ctx: Ctx) -> None:
        t, p, ts = o.get("type"), o.get("payload") or {}, o.get("timestamp")
        st = ctx.state
        if t == "session_meta":
            native = p.get("id") or p.get("session_id")
            if not native:
                return
            st.update(sid=native, cwd=p.get("cwd"), parent=p.get("parent_thread_id"),
                      cw=p.get("context_window") if isinstance(p.get("context_window"), int) else st.get("cw"))
            ctx.session(native, ts, p.get("cwd"), parent=p.get("parent_thread_id"), context_window=st.get("cw"))
            return
        if not st.get("sid"):
            return
        session = ctx.session(st["sid"], ts)
        if t == "turn_context":
            turn = p.get("turn_id")
            st["model"], st["effort"], st["turn"] = p.get("model"), p.get("effort"), turn
            if p.get("cwd") and p.get("cwd") != st.get("cwd"):
                st["cwd"] = p["cwd"]
            if turn:
                turns = st.setdefault("turns", {})
                turns[turn] = [p.get("model"), p.get("effort")]
                if len(turns) > _MAX_TURNS:
                    for k in list(turns)[: len(turns) - _MAX_TURNS]:
                        turns.pop(k)
        elif t == "token_usage_record":
            rid = p.get("response_id")
            if rid:
                turn = p.get("turn_id")
                tm = (st.get("turns") or {}).get(turn) or [st.get("model"), st.get("effort")]
                self._request(ctx, f"codex:{rid}", "record", session, ts, p.get("usage"),
                              p.get("model") or tm[0], tm[1], turn)
            tu = p.get("thread_token_usage")
            if isinstance(tu, dict):  # cumulative, written after each response: snapshot only
                st["thread_usage"] = True
                ctx.session_snapshot(session, logged_usage_json=json.dumps(
                    {k: v for k, v in tu.items() if isinstance(v, (int, float))}))
        elif t == "compacted":
            ctx.compaction(session, ts)
        elif t == "event_msg":
            pt = p.get("type")
            if pt == "token_count":
                self._token_count(ctx, session, ts, p)
        elif t == "response_item":
            pt = p.get("type")
            if pt in ("function_call", "custom_tool_call", "local_shell_call", "web_search_call") and p.get("call_id"):
                args = p.get("arguments") if "arguments" in p else p.get("input", p.get("action"))
                ctx.tool_call(p["call_id"], session, ts, p.get("name") or pt, args, namespace=p.get("namespace"))
            elif pt in ("function_call_output", "custom_tool_call_output", "local_shell_call_output") and p.get("call_id"):
                ctx.tool_result(p["call_id"], text_len(p.get("output")))

    def _token_count(self, ctx: Ctx, session: str, ts, p: dict) -> None:
        st = ctx.state
        info = p.get("info") if isinstance(p.get("info"), dict) else None
        rl = p.get("rate_limits") if isinstance(p.get("rate_limits"), dict) else {}
        prim = (rl.get("primary") or {}).get("used_percent") if isinstance(rl.get("primary"), dict) else None
        sec = (rl.get("secondary") or {}).get("used_percent") if isinstance(rl.get("secondary"), dict) else None
        cw = info.get("model_context_window") if info else None
        if isinstance(cw, int):
            st["cw"] = cw
        total = info.get("total_token_usage") if info else None
        ctx.session_snapshot(session, rate_primary_pct=prim, rate_secondary_pct=sec,
                             context_window=cw if isinstance(cw, int) else None,
                             logged_usage_json=json.dumps({k: v for k, v in total.items() if isinstance(v, (int, float))})
                             if isinstance(total, dict) and not st.get("thread_usage") else None)
        if not info or not isinstance(total, dict) or num(total, "total_tokens") is None:
            return
        # fallback row; ignored by v_requests when token_usage_record rows exist
        self._request(ctx, f"codex:tc:{st['sid']}:{total['total_tokens']}", "token_count", session, ts,
                      info.get("last_token_usage"), st.get("model"), st.get("effort"), st.get("turn"))

    def _request(self, ctx: Ctx, key, origin, session, ts, u, model, effort, turn) -> None:
        if not isinstance(u, dict):
            return
        inp, cached, write = num(u, "input_tokens"), num(u, "cached_input_tokens"), num(u, "cache_write_input_tokens")
        uncached = None
        if inp is not None and cached is not None:
            uncached = max(inp - cached - (write or 0), 0)
        ctx.request({
            "key": key, "source": "codex", "origin": origin, "session_id": session, "turn_id": turn, "ts": ts,
            "model": model, "effort": effort, "is_sidechain": 1 if ctx.state.get("parent") else 0,
            "uncached_input": uncached, "cache_read": cached,
            "cache_write_5m": None, "cache_write_1h": None, "cache_write_unspecified": write,
            "prompt_tokens": inp,  # Codex input_tokens is already the whole prompt
            "output": num(u, "output_tokens"), "reasoning_output": num(u, "reasoning_output_tokens"),
            "context_window": ctx.state.get("cw"), "speed": None, "inference_geo": None,
        })


register(CodexParser())
