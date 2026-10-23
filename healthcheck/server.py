"""HTTP API server built on the standard library.

Endpoints:
    GET /            - index with links
    GET /health      - liveness/overall status as JSON (200 OK / 503 if CRIT)
    GET /metrics     - Prometheus text exposition
    GET /metrics/json- full snapshot + alerts as JSON
    GET /report      - HTML report (or text with ?format=text)

A background thread re-collects metrics every `interval` seconds and runs the
alert notifiers; HTTP handlers serve the most recent snapshot (thread-safe).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from . import __version__
from . import collectors, report
from .alerting import Alert, build_notifiers, dispatch, evaluate, overall_status

logger = logging.getLogger("healthcheck.server")


class HealthState:
    """Thread-safe holder for the latest snapshot + alerts, refreshed in the
    background."""

    def __init__(self, config):
        self.config = config
        self._lock = threading.Lock()
        self._snapshot: Dict[str, Any] = {}
        self._alerts: List[Alert] = []
        self._notifiers = build_notifiers(config)
        self._stop = threading.Event()
        self.refresh(notify=False)  # prime immediately

    def refresh(self, notify: bool = True) -> None:
        snapshot = collectors.collect_all(self.config)
        alerts = evaluate(snapshot, self.config)
        with self._lock:
            self._snapshot = snapshot
            self._alerts = alerts
        if notify:
            dispatch(alerts, snapshot, self._notifiers)

    def get(self) -> Tuple[Dict[str, Any], List[Alert]]:
        with self._lock:
            return dict(self._snapshot), list(self._alerts)

    def run_loop(self) -> None:
        # First tick already primed in __init__; wait then loop.
        while not self._stop.wait(self.config.interval):
            try:
                self.refresh(notify=True)
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("background refresh failed: %s", exc)

    def stop(self) -> None:
        self._stop.set()


def make_handler(state: HealthState):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"HealthChecker/{__version__}"

        def log_message(self, fmt: str, *args: Any) -> None:
            logger.info("%s - %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: str, content_type: str) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            snapshot, alerts = state.get()

            if path == "/":
                self._send(200, _INDEX_HTML, "text/html; charset=utf-8")
            elif path == "/health":
                status = overall_status(alerts)
                code = 503 if status == "CRIT" else 200
                payload = {
                    "status": status,
                    "hostname": snapshot.get("hostname"),
                    "alerts": len(alerts),
                    "timestamp": snapshot.get("timestamp"),
                }
                self._send(code, json.dumps(payload), "application/json")
            elif path == "/metrics":
                body = report.render_prometheus(snapshot, alerts)
                self._send(200, body, "text/plain; version=0.0.4; charset=utf-8")
            elif path == "/metrics/json":
                payload = {
                    "snapshot": snapshot,
                    "alerts": [a.to_dict() for a in alerts],
                    "status": overall_status(alerts),
                }
                self._send(200, json.dumps(payload, default=str), "application/json")
            elif path == "/report":
                fmt = (query.get("format") or ["html"])[0]
                if fmt == "text":
                    self._send(200, report.render_text(snapshot, alerts),
                               "text/plain; charset=utf-8")
                else:
                    self._send(200, report.render_html(snapshot, alerts),
                               "text/html; charset=utf-8")
            else:
                self._send(404, json.dumps({"error": "not found"}), "application/json")

    return Handler


_INDEX_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>HomeLab Health Checker</title>
<style>body{font-family:system-ui,sans-serif;margin:2rem}a{display:block;margin:.3rem 0}</style>
</head><body>
<h1>HomeLab Health Checker</h1>
<p>Available endpoints:</p>
<a href="/health">/health</a>
<a href="/report">/report (HTML)</a>
<a href="/report?format=text">/report?format=text</a>
<a href="/metrics">/metrics (Prometheus)</a>
<a href="/metrics/json">/metrics/json</a>
</body></html>
"""


def serve(config, host: str = "0.0.0.0", port: int = 8080) -> None:
    """Start the background collector and the HTTP server (blocking)."""
    state = HealthState(config)
    worker = threading.Thread(target=state.run_loop, name="collector", daemon=True)
    worker.start()

    handler = make_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler)
    logger.info("serving on http://%s:%d (interval=%ss)", host, port, config.interval)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("shutting down")
    finally:
        state.stop()
        httpd.server_close()
