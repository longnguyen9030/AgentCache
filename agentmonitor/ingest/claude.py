"""Claude Code session logs (~/.claude/projects/<project>/<session>.jsonl).

Normalisation notes
- One API response is written as several 'assistant' lines sharing message.id (one per
  content block). They carry the same usage, so the request key is message.id and the
  upsert keeps the copy with the largest output_tokens.
- message.id is globally unique, so a resumed session that replays history into a new file
  does not double count.
- usage.input_tokens EXCLUDES cache reads and cache writes.
- '<synthetic>' messages and API-error placeholders are not real requests and are skipped.
- 'cost-state' carries cumulative totals: stored as a snapshot, never summed.
"""
from __future__ import annotations

import json

from .base import Ctx, Parser, num, register, text_len

_KEEP = (b'"assistant"', b'"tool_result"', b'compact_boundary', b'"cost-state"')


class ClaudeParser(Parser):
    source = "claude"

    def wants(self, raw: bytes) -> bool:
        if raw.startswith(b'{"type":"api-request'):
            return False
        return any(k in raw for k in _KEEP)

    def handle(self, o: dict, ctx: Ctx) -> None:
        t = o.get("type")
        if t == "assistant":
            self._assistant(o, ctx)
        elif t == "user":
            self._user(o, ctx)
        elif t == "system" and o.get("subtype") == "compact_boundary":
            sid = o.get("sessionId")
            if sid:
                ctx.compaction(ctx.session(sid, o.get("timestamp"), o.get("cwd")), o.get("timestamp"))
        elif t == "cost-state":
            self._cost_state(o, ctx)

    def _assistant(self, o: dict, ctx: Ctx) -> None:
        m = o.get("message") or {}
        mid, sid = m.get("id"), o.get("sessionId")
        if not mid or not sid or m.get("model") in (None, "<synthetic>") or o.get("isApiErrorMessage"):
            return
        ts = o.get("timestamp")
        session = ctx.session(sid, ts, o.get("cwd"))
        u = m.get("usage")
        key = f"claude:{mid}"
        if isinstance(u, dict):
            cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else None
            total_write = num(u, "cache_creation_input_tokens")
            w5 = num(cc, "ephemeral_5m_input_tokens") if cc else None
            w1 = num(cc, "ephemeral_1h_input_tokens") if cc else None
            if total_write is not None and (w5 is not None or w1 is not None):
                wu = total_write - (w5 or 0) - (w1 or 0)
                wu = wu if wu > 0 else 0
            else:
                wu = total_write
            uncached, read = num(u, "input_tokens"), num(u, "cache_read_input_tokens")
            prompt = None
            if uncached is not None and read is not None:
                prompt = uncached + read + (w5 or 0) + (w1 or 0) + (wu or 0)
            details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else None
            ctx.request({
                "key": key, "source": "claude", "origin": "message", "session_id": session,
                "turn_id": o.get("requestId"), "ts": ts, "model": m.get("model"),
                "effort": o.get("perTurnEffort"), "is_sidechain": 1 if o.get("isSidechain") else 0,
                "uncached_input": uncached, "cache_read": read,
                "cache_write_5m": w5, "cache_write_1h": w1, "cache_write_unspecified": wu,
                "prompt_tokens": prompt, "output": num(u, "output_tokens"),
                "reasoning_output": num(details, "thinking_tokens"),
                "context_window": None,  # not in Claude logs; pricing.json may supply it
                "speed": u.get("speed") if isinstance(u.get("speed"), str) else None,
                "inference_geo": u.get("inference_geo") if isinstance(u.get("inference_geo"), str) else None,
            })
        content = m.get("content")
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") in ("tool_use", "server_tool_use") and b.get("id"):
                    ctx.tool_call(b["id"], session, ts, b.get("name") or "?", b.get("input"), request_key=key)

    def _user(self, o: dict, ctx: Ctx) -> None:
        content = (o.get("message") or {}).get("content")
        if not isinstance(content, list):
            return
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
                ctx.tool_result(b["tool_use_id"], text_len(b.get("content")))

    def _cost_state(self, o: dict, ctx: Ctx) -> None:
        sid = o.get("sessionId")
        if not sid:
            return
        session = ctx.session(sid)
        usage = o.get("modelUsage")
        nums = None
        if isinstance(usage, dict):  # keep numbers only
            nums = {m: {k: v for k, v in d.items() if isinstance(v, (int, float))}
                    for m, d in usage.items() if isinstance(d, dict)}
        cost = o.get("totalCostUSD")
        ctx.session_snapshot(session,
                             logged_cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
                             logged_usage_json=json.dumps(nums) if nums is not None else None)


register(ClaudeParser())
