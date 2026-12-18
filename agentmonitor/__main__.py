"""CLI: python -m agentmonitor <scan|serve|rebuild|check-pricing|reconcile|privacy-check>"""
from __future__ import annotations

import argparse
import json
import sys

from .app import App


def _progress(i, n, path, nbytes):
    print(f"  [{i}/{n}] +{nbytes / 1e6:.1f} MB  {path}", file=sys.stderr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agentmonitor")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="incremental scan of the configured log folders")
    sv = sub.add_parser("serve", help="scan, then start the dashboard (background re-scan)")
    sv.add_argument("--open", action="store_true", help="open the browser")
    sv.add_argument("--no-scan", action="store_true")
    sub.add_parser("rebuild", help="wipe derived data and re-read every log")
    sub.add_parser("redetect", help="re-run anomaly detectors on all sessions")
    sub.add_parser("check-pricing", help="models seen in logs that pricing.json does not price")
    sub.add_parser("reconcile", help="compare per-request sums with the agents' cumulative counters")
    sub.add_parser("privacy-check", help="verify no log text ended up in the database")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    app = App()
    if a.cmd == "scan":
        print(json.dumps(app.scan(_progress), indent=2))
    elif a.cmd == "rebuild":
        print(json.dumps(app.rebuild(_progress), indent=2))
    elif a.cmd == "redetect":
        print(f"anomalies: {app.redetect()}")
    elif a.cmd == "serve":
        if not a.no_scan:
            print(json.dumps(app.scan(_progress)))
        from .server import serve
        serve(app, a.open)
    elif a.cmd == "check-pricing":
        from .tools import check_pricing
        return check_pricing(app)
    elif a.cmd == "reconcile":
        from .tools import reconcile
        return reconcile(app)
    elif a.cmd == "privacy-check":
        from .tools import privacy_check
        return privacy_check(app)
    return 0


if __name__ == "__main__":
    sys.exit(main())
