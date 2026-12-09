"""Run with python3 app.py; binds to localhost unless explicitly overridden."""

import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from threading import Lock

from backtest import ARTIFACT
from desk import build_report
from market_data import ET, SECTOR, demo_market, expected_session, load_market, sessions
from strategies import RULES


ROOT = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html"), "/ui.js": ("ui.js", "text/javascript"),
          "/style.css": ("style.css", "text/css"), "/backtest": ("backtest.html", "text/html"),
          "/backtest.js": ("backtest.js", "text/javascript")}


def source_info(data, latest_session, selected=None):
    detail = data.detail
    if not data.sample:
        expected = expected_session(datetime.now(ET)).isoformat()
        detail += f" Latest available SPY/QQQ session: {latest_session}."
        if latest_session < expected:
            detail += f" Data not current: waiting for {expected} bars. Retry market data to check again."
    if selected and selected != latest_session:
        detail += f" Viewing historical session: {selected}."
    return {"source": data.source, "detail": detail, "sample": data.sample}


def sample_portfolio(data):
    day = sessions(data)[0]
    holds = []
    for symbol, strategy, entry_pct, stopped in (
            ("NVDA", "S9-CANSLIM-LEADER", .94, False),
            ("NET", "S10-BEST-POSITION", .97, False),
            ("AMD", "S2-MOMO-BO", .99, True)):
        c = data.bars[symbol][-1].close
        entry = round(c * entry_pct, 2)
        stop = round(entry * .978, 2)
        holds.append({"symbol": symbol, "shares": 20, "entry": entry, "initial_stop": stop,
                      "stop": round(c * 1.005, 2) if stopped else stop, "strategy": strategy,
                      "opened": data.bars[symbol][-7].date, "trimmed": False})
    return {"equity": 100000, "pilot": True, "holdings": holds}


class DeskServer(ThreadingHTTPServer):
    def __init__(self, address, demo):
        super().__init__(address, Handler)
        self.demo = demo
        self.loader = ThreadPoolExecutor(max_workers=1)
        self.lock = Lock()
        self.loaded_at = monotonic()
        self.requested_session = expected_session(datetime.now(ET))
        self.previous = None
        self.pending = None if demo else self.loader.submit(load_market)

    def market(self, sample, refresh=False):
        if sample or self.demo:
            return demo_market()
        with self.lock:
            if self.pending.done():
                data = self.pending.result()
                expected = expected_session(datetime.now(ET))
                retry = 60 if data.sample or sessions(data)[0] < expected.isoformat() else 900
                if refresh and (expected != self.requested_session or monotonic() - self.loaded_at >= retry):
                    self.previous = data if not data.sample else None
                    self.pending = self.loader.submit(load_market)
                    self.loaded_at = monotonic()
                    self.requested_session = expected
                else:
                    return data
            pending = self.pending
            previous = self.previous
        if previous and not pending.done():
            return previous
        try:
            return pending.result(timeout=2)
        except TimeoutError:
            return demo_market("Nasdaq is still loading. All demo prices and signals are fictional. "
                               "Retry market data to check again.")


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def send_content(self, payload, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def json(self, data, status=200):
        self.send_content(json.dumps(data, allow_nan=False).encode(), "application/json", status)

    def get_route(self):
        route = urlsplit(self.path)
        return route.path, parse_qs(route.query).get("mode") == ["demo"]

    def do_GET(self):
        path, sample = self.get_route()
        if path in STATIC:
            name, content_type = STATIC[path]
            return self.send_content((ROOT / name).read_bytes(), content_type)
        if path == "/api/backtest":
            try:
                payload = ARTIFACT.read_bytes()
            except FileNotFoundError:
                return self.json({"error": "No historical snapshot is available. Run python3 backtest.py to generate one."},
                                 HTTPStatus.SERVICE_UNAVAILABLE)
            return self.send_content(payload, "application/json")
        if path == "/api/config":
            data = self.server.market(sample, refresh=True)
            days = sessions(data)
            return self.json({"dates": days, **source_info(data, days[0]), "forced_demo": self.server.demo,
                              "rules": RULES, "universe": sorted(SECTOR),
                              "example": sample_portfolio(data) if data.sample else None})
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        path, sample = self.get_route()
        if path != "/api/report":
            return self.send_error(HTTPStatus.NOT_FOUND)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 20_000 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a JSON report request under 20 KB.")
            raw = json.loads(self.rfile.read(size))
            if not isinstance(raw, dict) or not isinstance(raw.get("date"), str):
                raise ValueError("Choose a completed session.")
            data = self.server.market(sample)
            if data.sample and not (sample or self.server.demo):
                return self.json({"error": "Market data is unavailable. Retry market data or switch to the offline demo."},
                                 HTTPStatus.CONFLICT)
            days = sessions(data)
            if raw["date"] not in days:
                raise ValueError("Session not available for this data mode. Reload to refresh dates.")
            result = build_report(data, raw["date"], raw.get("portfolio", {}))
            self.json({**result, **source_info(data, days[0], raw["date"])})
        except ValueError as e:
            self.json({"error": str(e)}, HTTPStatus.BAD_REQUEST)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--demo", action="store_true", help="offline, fictional-data mode")
    flags = parser.parse_args()
    with DeskServer((flags.host, flags.port), flags.demo) as server:
        print(f"Trading desk: http://{flags.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.loader.shutdown()


if __name__ == "__main__":
    main()
