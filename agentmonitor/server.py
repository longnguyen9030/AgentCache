"""Local HTTP server: JSON API + static dashboard. Binds to 127.0.0.1 only.

POST endpoints require the X-AgentMonitor header and a localhost Origin, so other web pages
open in the browser cannot trigger scans or change config.
"""
from __future__ import annotations

import json
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config as config_mod
from . import metrics
from .app import App

WEB = Path(__file__).resolve().parent.parent / "web"
FILTER_KEYS = ("source", "project", "model", "effort", "session", "date_from", "date_to")


def _filters(q: dict) -> dict:
    f = {k: q[k][0] for k in FILTER_KEYS if q.get(k) and q[k][0]}
    f["sidechain"] = q.get("sidechain", ["1"])[0] != "0"
    return f


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "AgentMonitor"

        def log_message(self, *a):  # quiet
            pass

        # ---------- helpers ----------
        def _json(self, obj, status=200):
            body = json.dumps(obj, default=_default, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _post_allowed(self) -> bool:
            if self.headers.get("X-AgentMonitor") != "1":
                return False
            origin = self.headers.get("Origin")
            if origin:
                host = urlparse(origin).hostname
                return host in ("127.0.0.1", "localhost", "::1")
            return True

        # ---------- GET ----------
        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            try:
                if u.path.startswith("/api/"):
                    return self._api_get(u.path[5:], q)
                return self._static(u.path)
            except Exception as e:  # pragma: no cover
                return self._json({"error": str(e)}, 500)

        def _api_get(self, ep, q):
            s = app.store
            if ep == "status":
                p = app.pricing()
                with app.db_lock:
                    counts = {t: app.con.execute(f"SELECT COUNT(*) FROM {v}").fetchone()[0]
                              for t, v in (("files", "files"), ("sessions", "sessions"), ("requests", "v_requests"),
                                           ("tool_calls", "tool_calls"), ("anomalies", "anomalies"))}
                    last = app.con.execute("SELECT v FROM meta WHERE k='last_scan'").fetchone()
                return self._json({"scanning": app.scanning, "last_scan": last[0] if last else None,
                                   "last_result": app.last_result, "counts": counts,
                                   "pricing_updated_at": p.data.get("updated_at")})
            if ep == "filters":
                return self._json(metrics.filter_options(s))
            if ep == "overview":
                return self._json(metrics.overview(s, _filters(q)))
            if ep == "breakdown":
                return self._json(metrics.breakdown(s, q.get("group", ["model"])[0], _filters(q)))
            if ep == "sessions":
                return self._json(metrics.session_list(s, _filters(q)))
            if ep == "session":
                d = metrics.session_detail(s, q.get("id", [""])[0])
                return self._json(d if d else {"error": "not found"}, 200 if d else 404)
            if ep == "anomalies":
                s.refresh()
                f = _filters(q)
                f.pop("model", None), f.pop("effort", None)
                kind = q.get("kind", [""])[0]
                rows = [a for a in s.anomalies if metrics.Store._match(a, f) and (not kind or a["kind"] == kind)]
                return self._json(rows[:2000])
            if ep == "tools":
                return self._json(metrics.tools_view(s, _filters(q)))
            if ep == "config":
                with app.db_lock:
                    files = [dict(r) for r in app.con.execute(
                        "SELECT path, source, size, offset, last_scan, bad_lines FROM files ORDER BY path")]
                roots = [dict(r, exists=os.path.isdir(os.path.expanduser(r["path"]))) for r in app.cfg["log_roots"]]
                return self._json({"log_roots": roots, "files": files, "detectors": app.cfg["detectors"],
                                   "scan_interval_sec": app.cfg["scan_interval_sec"]})
            if ep == "pricing":
                p = app.pricing()
                s.refresh()
                seen = sorted({r["model"] for r in s.requests if r["model"]})
                return self._json({"updated_at": p.data.get("updated_at"), "sources": p.data.get("sources"),
                                   "models": [{"model": m, "priced_as": p.find(m)} for m in seen],
                                   "entries": {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")}
                                               for k, v in p.models.items()}})
            return self._json({"error": "unknown endpoint"}, 404)

        def _static(self, path):
            if path in ("", "/"):
                path = "/index.html"
            f = (WEB / path.lstrip("/")).resolve()
            if WEB not in f.parents or not f.is_file():
                self.send_error(404)
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(str(f))[0] or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        # ---------- POST ----------
        def do_POST(self):
            if not self._post_allowed():
                return self._json({"error": "forbidden"}, 403)
            ep = urlparse(self.path).path[5:]
            try:
                body = self._body()
                if ep == "scan":
                    threading.Thread(target=app.scan, daemon=True).start()
                    return self._json({"started": True})
                if ep == "rebuild":
                    threading.Thread(target=app.rebuild, daemon=True).start()
                    return self._json({"started": True})
                if ep == "redetect":
                    return self._json({"anomalies": app.redetect()})
                if ep == "config":
                    roots = body.get("log_roots")
                    if isinstance(roots, list):
                        clean = []
                        for r in roots:
                            if r.get("source") in ("claude", "codex") and isinstance(r.get("path"), str) and r["path"].strip():
                                clean.append({"source": r["source"], "path": r["path"].strip(), "enabled": bool(r.get("enabled", True))})
                        app.cfg["log_roots"] = clean
                    if isinstance(body.get("detectors"), dict):
                        for k, v in body["detectors"].items():
                            if k in app.cfg["detectors"] and isinstance(v, (int, float)):
                                app.cfg["detectors"][k] = v
                    config_mod.save(app.cfg)
                    return self._json({"ok": True})
                if ep == "browse":
                    return self._json({"path": _browse(body.get("initial"))})
                return self._json({"error": "unknown endpoint"}, 404)
            except Exception as e:
                return self._json({"error": str(e)}, 500)

    return H


def _browse(initial: str | None) -> str | None:
    """Native folder picker on the local machine (server runs locally)."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError:
        return None
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        p = filedialog.askdirectory(initialdir=os.path.expanduser(initial or "~"), title="Chọn thư mục session logs")
    finally:
        root.destroy()
    return p or None


def _default(o):
    if isinstance(o, set):
        return sorted(o)
    raise TypeError(type(o))


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind the same port; never share it.
    allow_reuse_address = False
    daemon_threads = True


def _port_busy(host: str, port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def serve(app: App, open_browser: bool = False) -> None:
    host, port = app.cfg.get("host", "127.0.0.1"), int(app.cfg.get("port", 8765))
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("AgentMonitor only binds to localhost.")
    url = f"http://{host}:{port}/"
    try:
        if _port_busy(host, port):
            raise OSError("port in use")
        httpd = _Server((host, port), make_handler(app))
    except OSError:
        # already running (e.g. run.bat clicked twice): just open the existing dashboard
        print(f"AgentMonitor đã chạy sẵn ở {url}")
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        return
    stop = threading.Event()
    threading.Thread(target=app.background, args=(stop,), daemon=True).start()
    print(f"AgentMonitor: {url}  (Ctrl+C để dừng)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.server_close()
