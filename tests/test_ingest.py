"""Synthetic fixtures only: no real log content in the repo."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agentmonitor import db, detectors
from agentmonitor.config import DEFAULTS
from agentmonitor.ingest import reader
from agentmonitor.pricing import Pricing

ROOT = Path(__file__).resolve().parent.parent
KEY = b"k" * 32


def claude_line(mid, out, sid="s1", ts="2026-12-01T10:00:00Z", model="claude-opus-5-5", **usage):
    u = {"input_tokens": 10, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 100,
         "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 100},
         "output_tokens": out, "output_tokens_details": {"thinking_tokens": 3}}
    u.update(usage)
    return {"type": "assistant", "sessionId": sid, "timestamp": ts, "cwd": "D:\\proj\\robloxanim", "requestId": "req_" + mid,
            "perTurnEffort": "medium", "isSidechain": False,
            "message": {"id": mid, "model": model, "usage": u,
                        "content": [{"type": "tool_use", "id": "tu_" + mid, "name": "mcp__Roblox_Studio__script_read",
                                     "input": {"path": "SECRET_SCRIPT_PATH_SHOULD_NOT_BE_STORED"}}]}}


def codex_lines():
    sid = "th1"
    meta = {"timestamp": "2026-12-01T10:00:00Z", "type": "session_meta", "payload": {"id": sid, "cwd": "D:\\proj\\robloxanim", "context_window": 400000}}
    tc = {"timestamp": "2026-12-01T10:00:01Z", "type": "turn_context", "payload": {"turn_id": "t1", "model": "gpt-6.1-sol", "effort": "low"}}
    def rec(rid, inp, cached, out, total):
        return {"timestamp": "2026-12-01T10:00:02Z", "type": "token_usage_record",
                "payload": {"response_id": rid, "turn_id": "t1", "model": None,
                            "usage": {"input_tokens": inp, "cached_input_tokens": cached, "cache_write_input_tokens": 0,
                                      "output_tokens": out, "reasoning_output_tokens": 1, "total_tokens": inp + out},
                            "thread_token_usage": total}}
    def tcount(total, last):
        return {"timestamp": "2026-12-01T10:00:03Z", "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": total, "last_token_usage": last, "model_context_window": 400000},
                            "rate_limits": {"primary": {"used_percent": 12.0}, "secondary": {"used_percent": 40.0}}}}
    u1 = {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 10, "total_tokens": 1010}
    u2 = {"input_tokens": 1100, "cached_input_tokens": 1000, "output_tokens": 20, "total_tokens": 1120}
    t1 = {k: u1[k] for k in u1}
    t2 = {k: u1[k] + u2[k] for k in u1}
    call = {"timestamp": "2026-12-01T10:00:02Z", "type": "response_item",
            "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "cat SECRET_FILE"}}
    out = {"timestamp": "2026-12-01T10:00:02Z", "type": "response_item",
           "payload": {"type": "custom_tool_call_output", "call_id": "c1", "output": "x" * 500}}
    return [meta, tc, rec("r1", 1000, 0, 10, t1), tcount(t1, u1), tcount(t1, u1), call, out,
            rec("r2", 1100, 1000, 20, t2), tcount(t2, u2), tcount(t2, u2)]


def write(path, objs, mode="w", tail=""):
    with open(path, mode, encoding="utf-8", newline="\n") as f:
        for o in objs:
            f.write(json.dumps(o) + "\n")
        f.write(tail)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "claude" / "p").mkdir(parents=True)
        (self.tmp / "codex" / "2026").mkdir(parents=True)
        self.roots = [{"source": "claude", "path": str(self.tmp / "claude")}, {"source": "codex", "path": str(self.tmp / "codex")}]
        self.con = db.connect(self.tmp / "t.db")

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self):
        return reader.scan(self.con, self.roots, KEY)

    def q(self, sql, *a):
        return self.con.execute(sql, a).fetchall()


class ClaudeTests(Base):
    def test_streamed_lines_counted_once(self):
        f = self.tmp / "claude" / "p" / "s1.jsonl"
        write(f, [claude_line("m1", 5), claude_line("m1", 5), claude_line("m1", 42), claude_line("m2", 7)])
        self.scan()
        rows = self.q("SELECT key, output, prompt_tokens, cache_write_1h, reasoning_output FROM requests ORDER BY key")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["output"], 42)              # largest output kept
        self.assertEqual(rows[0]["prompt_tokens"], 10 + 900 + 100)  # Claude input excludes cache
        self.assertEqual(rows[0]["cache_write_1h"], 100)
        self.assertEqual(rows[0]["reasoning_output"], 3)
        self.assertEqual(len(self.q("SELECT * FROM tool_calls")), 2)

    def test_resume_copy_in_other_file_not_double_counted(self):
        write(self.tmp / "claude" / "p" / "a.jsonl", [claude_line("m1", 5)])
        write(self.tmp / "claude" / "p" / "b.jsonl", [claude_line("m1", 5, sid="s2")])
        self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 1)

    def test_synthetic_and_errors_skipped(self):
        bad = claude_line("m9", 1, model="<synthetic>")
        err = claude_line("m8", 1); err["isApiErrorMessage"] = True
        write(self.tmp / "claude" / "p" / "s.jsonl", [bad, err])
        self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 0)

    def test_missing_fields_stay_null(self):
        o = claude_line("m1", 5)
        del o["message"]["usage"]["cache_read_input_tokens"]
        del o["message"]["usage"]["output_tokens_details"]
        write(self.tmp / "claude" / "p" / "s.jsonl", [o])
        self.scan()
        r = self.q("SELECT cache_read, prompt_tokens, reasoning_output FROM requests")[0]
        self.assertIsNone(r["cache_read"])
        self.assertIsNone(r["prompt_tokens"])
        self.assertIsNone(r["reasoning_output"])
        p = Pricing(ROOT / "pricing.json")
        full = dict(self.q("SELECT * FROM requests")[0])
        self.assertIsNone(p.cost(full))  # no estimation -> N/A

    def test_tool_result_length_only(self):
        f = self.tmp / "claude" / "p" / "s.jsonl"
        user = {"type": "user", "sessionId": "s1", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu_m1", "content": [{"type": "text", "text": "SECRET_OUTPUT" * 10}]}]}}
        write(f, [claude_line("m1", 5), user])
        self.scan()
        self.assertEqual(self.q("SELECT result_chars FROM tool_calls")[0][0], 130)
        self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        blob = (self.tmp / "t.db").read_bytes()
        self.assertNotIn(b"SECRET", blob)


class CodexTests(Base):
    def test_cumulative_not_summed(self):
        write(self.tmp / "codex" / "2026" / "rollout-x.jsonl", codex_lines())
        self.scan()
        v = self.q("SELECT SUM(prompt_tokens), SUM(cache_read), SUM(output), COUNT(*) FROM v_requests")[0]
        self.assertEqual(tuple(v), (2100, 1000, 30, 2))   # per-response, not cumulative
        r = self.q("SELECT model, effort, uncached_input, context_window FROM v_requests ORDER BY key")[0]
        self.assertEqual((r["model"], r["effort"], r["context_window"]), ("gpt-6.1-sol", "low", 400000))
        logged = json.loads(self.q("SELECT logged_usage_json FROM sessions")[0][0])
        self.assertEqual(logged["input_tokens"], 2100)    # snapshot equals sum
        self.assertEqual(self.q("SELECT result_chars FROM tool_calls")[0][0], 500)

    def test_fallback_token_count_dedup(self):
        lines = [l for l in codex_lines() if l["type"] != "token_usage_record"]
        write(self.tmp / "codex" / "2026" / "rollout-y.jsonl", lines)
        self.scan()
        v = self.q("SELECT SUM(prompt_tokens), SUM(output), COUNT(*) FROM v_requests")[0]
        self.assertEqual(tuple(v), (2100, 30, 2))          # repeated token_count collapsed


class IncrementalTests(Base):
    def test_append_and_partial_line(self):
        f = self.tmp / "claude" / "p" / "s.jsonl"
        partial = json.dumps(claude_line("m2", 9))
        write(f, [claude_line("m1", 5)], tail=partial[:40])        # half-written line
        r1 = self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 1)
        with open(f, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(partial[40:] + "\n")
        r2 = self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 2)
        self.assertLess(r2["new_bytes"], os.path.getsize(f))        # only the new part was read
        r3 = self.scan()
        self.assertEqual(r3["new_bytes"], 0)

    def test_truncate_rewrite_rereads_without_double_count(self):
        f = self.tmp / "claude" / "p" / "s.jsonl"
        write(f, [claude_line("m1", 5), claude_line("m2", 6), claude_line("m3", 7)])
        self.scan()
        write(f, [claude_line("m1", 5)])                           # file rewritten, shorter
        self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 3)  # idempotent, nothing doubled
        write(f, [claude_line("m1", 5), claude_line("m4", 1)])
        self.scan()
        self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 4)

    def test_logs_opened_read_only(self):
        f = self.tmp / "claude" / "p" / "s.jsonl"
        write(f, [claude_line("m1", 5)])
        os.chmod(f, 0o444)
        try:
            self.scan()
            self.assertEqual(self.q("SELECT COUNT(*) FROM requests")[0][0], 1)
        finally:
            os.chmod(f, 0o666)


class PricingTests(unittest.TestCase):
    def setUp(self):
        self.p = Pricing(ROOT / "pricing.json")

    def row(self, **kw):
        r = dict(model="claude-opus-5-5", uncached_input=1_000_000, cache_read=0, cache_write_5m=0, cache_write_1h=0,
                 cache_write_unspecified=0, prompt_tokens=1_000_000, output=0, speed=None, inference_geo=None)
        r.update(kw)
        return r

    def test_basic_and_unknown(self):
        self.assertAlmostEqual(self.p.cost(self.row())["total"], 4.0)
        self.assertIsNone(self.p.cost(self.row(model="mystery-model")))

    def test_unpriced_category_gives_na(self):
        # Codex cache writes have no TTL in the log -> no price -> N/A when > 0
        r = self.row(model="gpt-6.1-sol", uncached_input=100, cache_write_unspecified=50, prompt_tokens=150)
        self.assertIsNone(self.p.cost(r))
        r["cache_write_unspecified"] = 0
        self.assertIsNotNone(self.p.cost(r))

    def test_long_context_tier(self):
        short = self.p.cost(self.row(model="gpt-6.1-sol", uncached_input=272000, prompt_tokens=272000))
        long_ = self.p.cost(self.row(model="gpt-6.1-sol", uncached_input=272001, prompt_tokens=272001))
        self.assertAlmostEqual(short["total"], 272000 * 2 / 1e6)
        self.assertAlmostEqual(long_["total"], 272001 * 4 / 1e6)

    def test_fast_and_geo(self):
        self.assertAlmostEqual(self.p.cost(self.row(speed="fast"))["total"], 8.0)
        self.assertAlmostEqual(self.p.cost(self.row(inference_geo="us"))["total"], 4.4)
        self.assertIsNone(self.p.cost(self.row(model="claude-sonnet-5-5", speed="fast")))


class DetectorTests(Base):
    def test_cache_drop_and_dup_tool(self):
        lines = []
        for i in range(6):
            lines.append(claude_line(f"m{i}", 5, ts=f"2026-12-01T10:0{i}:00Z", input_tokens=100, cache_read_input_tokens=50000,
                                     cache_creation_input_tokens=1000, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 1000}))
        lines.append(claude_line("m9", 5, ts="2026-12-01T11:30:00Z", input_tokens=100, cache_read_input_tokens=0,
                                 cache_creation_input_tokens=51000, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 51000}))
        write(self.tmp / "claude" / "p" / "s.jsonl", lines)
        res = self.scan()
        detectors.run(self.con, {"detectors": DEFAULTS["detectors"]}, res["touched_sessions"], Pricing(ROOT / "pricing.json"))
        kinds = [r[0] for r in self.q("SELECT kind FROM anomalies")]
        self.assertIn("cache_drop", kinds)
        self.assertIn("dup_tool", kinds)   # same tool + same args 7 times
        d = json.loads(self.q("SELECT detail_json FROM anomalies WHERE kind='cache_drop'")[0][0])
        self.assertTrue(any("idle" in c for c in d["causes"]))


if __name__ == "__main__":
    unittest.main()
