"""Glue: one App object owns config, DB connection, pricing and the in-memory metrics store."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from . import config as config_mod
from . import db, detectors, pricing as pricing_mod
from .ingest import reader
from .metrics import Store


class App:
    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or config_mod.load()
        self.con = db.connect(config_mod.resolve(self.cfg, self.cfg["db_path"]))
        self.scan_lock = threading.Lock()
        self.db_lock = threading.RLock()
        self.last_result: dict | None = None
        self.scanning = False
        self.store = Store(self.con, self.pricing, self.db_lock)

    def pricing(self):
        return pricing_mod.get(config_mod.resolve(self.cfg, self.cfg["pricing_path"]))

    def scan(self, progress=None) -> dict:
        if not self.scan_lock.acquire(blocking=False):
            return {"busy": True}
        self.scanning = True
        try:
            res = reader.scan(self.con, self.cfg["log_roots"], self.cfg["hmac_key"].encode(), progress, self.db_lock)
            with self.db_lock:
                if res["touched_sessions"]:
                    res["anomalies"] = detectors.run(self.con, self.cfg, res["touched_sessions"], self.pricing())
                    self.bump()
            res["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            res["touched_sessions"] = len(res["touched_sessions"])
            self.last_result = res
            return res
        finally:
            self.scanning = False
            self.scan_lock.release()

    def redetect(self) -> int:
        with self.db_lock:
            n = detectors.run(self.con, self.cfg, None, self.pricing())
            self.bump()
            return n

    def rebuild(self, progress=None) -> dict:
        with self.scan_lock:
            with self.db_lock:
                db.wipe(self.con)
        return self.scan(progress)

    def bump(self) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('data_version', ?)", (str(time.time()),))
        self.con.commit()

    def background(self, stop: threading.Event) -> None:
        while not stop.wait(max(5, int(self.cfg.get("scan_interval_sec", 30)))):
            try:
                self.scan()
            except Exception as e:  # keep the loop alive
                self.last_result = {"error": str(e)}
