"""Cost from pricing.json, computed at query time (never stored), so price updates apply retroactively.

Rule: if a token category is > 0 and its price is missing, the request's cost is None (N/A).
"""
from __future__ import annotations

import fnmatch
import json
import os
from functools import lru_cache
from pathlib import Path

PRICE_FIELDS = ("input", "cache_read", "cache_write_5m", "cache_write_1h", "cache_write_unspecified", "output")
TOKEN_FIELDS = {  # price field -> request column
    "input": "uncached_input", "cache_read": "cache_read", "cache_write_5m": "cache_write_5m",
    "cache_write_1h": "cache_write_1h", "cache_write_unspecified": "cache_write_unspecified", "output": "output",
}


class Pricing:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.mtime = os.path.getmtime(self.path) if self.path.exists() else 0
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"models": {}}
        self.models: dict = self.data.get("models", {})
        self._patterns = sorted(
            ((pat, mid) for mid, m in self.models.items() for pat in m.get("match", [])),
            key=lambda t: -len(t[0]),
        )
        self._find = lru_cache(maxsize=512)(self._find_uncached)

    def stale(self) -> bool:
        return self.path.exists() and os.path.getmtime(self.path) != self.mtime

    def _find_uncached(self, model: str | None):
        if not model:
            return None
        if model in self.models:
            return model
        for pat, mid in self._patterns:
            if fnmatch.fnmatchcase(model, pat):
                return mid
        return None

    def find(self, model: str | None) -> str | None:
        return self._find(model)

    def context_window(self, model: str | None) -> int | None:
        mid = self.find(model)
        cw = self.models[mid].get("context_window") if mid else None
        return cw if isinstance(cw, int) else None

    def rates(self, model: str | None, prompt_tokens: int | None, speed: str | None, geo: str | None):
        """Effective $/MTok per price field, or None when the model is not priced."""
        mid = self.find(model)
        if not mid:
            return None
        m = self.models[mid]
        rates = {f: m.get(f) for f in PRICE_FIELDS}
        for tier in sorted(m.get("tiers") or [], key=lambda t: t.get("above_prompt_tokens", 0)):
            thr = tier.get("above_prompt_tokens")
            if thr is not None and prompt_tokens is not None and prompt_tokens > thr:
                rates.update({f: tier.get(f, rates[f]) for f in PRICE_FIELDS if f in tier})
        if speed and speed not in ("standard", "default"):
            override = m.get(speed)
            if not isinstance(override, dict):
                return {f: None for f in PRICE_FIELDS}  # unknown speed tier -> N/A
            rates.update({f: override[f] for f in PRICE_FIELDS if f in override})
        if geo and geo not in ("global", "not_available") and m.get("geo_modifier"):
            mult = (self.data.get("modifiers", {}).get("inference_geo", {}) or {}).get(geo)
            if not isinstance(mult, (int, float)):
                return {f: None for f in PRICE_FIELDS}
            rates = {f: (v * mult if isinstance(v, (int, float)) else v) for f, v in rates.items()}
        return rates

    def cost(self, r) -> dict | None:
        """Cost breakdown in USD for one request row, or None (N/A)."""
        rates = self.rates(r["model"], r["prompt_tokens"], r["speed"], r["inference_geo"])
        if rates is None:
            return None
        out = {}
        for f, col in TOKEN_FIELDS.items():
            tokens = r[col]
            if tokens is None:
                if col in ("uncached_input", "cache_read", "output"):
                    return None  # core counts missing -> cannot price
                continue
            if tokens == 0:
                out[f] = 0.0
                continue
            price = rates.get(f)
            if not isinstance(price, (int, float)):
                return None
            out[f] = tokens * price / 1e6
        out["total"] = sum(out.values())
        # what the same prompt would cost with no caching at all (every prompt token at base input)
        base_in, base_out = rates.get("input"), rates.get("output")
        if r["prompt_tokens"] is not None and isinstance(base_in, (int, float)) and isinstance(base_out, (int, float)):
            out["no_cache_total"] = r["prompt_tokens"] * base_in / 1e6 + (r["output"] or 0) * base_out / 1e6
            out["savings"] = out["no_cache_total"] - out["total"]
        return out


_cache: dict[str, Pricing] = {}


def get(path: str | Path) -> Pricing:
    key = str(path)
    p = _cache.get(key)
    if p is None or p.stale():
        p = _cache[key] = Pricing(path)
    return p
