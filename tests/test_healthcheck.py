"""Unit tests for the HomeLab Health Checker.

Run with:  python -m unittest discover -s tests -v
These tests avoid relying on real host metrics by feeding synthetic snapshots
into the alerting/report layers, and exercise config loading + the HTTP layer.
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from healthcheck.config import Config, load_config
from healthcheck.alerting import evaluate, overall_status, Alert, _check_threshold
from healthcheck import report
from healthcheck.server import HealthState, make_handler


def sample_config(**over):
    base = {
        "interval": 1,
        "thresholds": {
            "cpu_percent": {"warn": 80, "crit": 95},
            "memory_percent": {"warn": 80, "crit": 95},
            "disk_percent": {"warn": 80, "crit": 90},
            "load_per_cpu": {"warn": 1.0, "crit": 2.0},
        },
        "watch_processes": [],
        "watch_services": [],
    }
    base.update(over)
    return Config.from_dict(base)


def snap(cpu=10.0, mem=20.0, swap=0.0, disks=None, per_cpu=0.1,
         watched=None, services=None):
    return {
        "timestamp": time.time(),
        "hostname": "testhost",
        "platform": "testplatform",
        "psutil_available": True,
        "is_linux": True,
        "cpu": {"percent": cpu, "cores": 4, "physical_cores": 2},
        "memory": {"total": 100, "used": int(mem), "available": 100 - int(mem),
                   "percent": mem, "swap_total": 10, "swap_used": 0,
                   "swap_percent": swap},
        "disks": disks if disks is not None else
                 [{"device": "/dev/sda1", "mountpoint": "/", "fstype": "ext4",
                   "total": 100, "used": 30, "free": 70, "percent": 30.0}],
        "load": {"load1": 0.4, "load5": 0.3, "load15": 0.2, "cores": 4,
                 "per_cpu": per_cpu},
        "processes": {"count": 42, "top_cpu": [], "top_memory": []},
        "watched_processes": watched if watched is not None else [],
        "services": services if services is not None else [],
    }


class ConfigTests(unittest.TestCase):
    def test_defaults_applied(self):
        cfg = Config.from_dict({})
        self.assertEqual(cfg.interval, 15)
        self.assertIn("cpu_percent", cfg.thresholds)

    def test_override_merges(self):
        cfg = Config.from_dict({"interval": 30,
                                "thresholds": {"cpu_percent": {"warn": 50}}})
        self.assertEqual(cfg.interval, 30)
        self.assertEqual(cfg.thresholds["cpu_percent"].warn, 50)
        # crit retained from defaults via deep merge
        self.assertEqual(cfg.thresholds["cpu_percent"].crit, 95)

    def test_invalid_interval(self):
        with self.assertRaises(ValueError):
            Config.from_dict({"interval": 0})

    def test_load_missing_path_returns_defaults(self):
        cfg = load_config("does-not-exist-12345.yaml")
        self.assertEqual(cfg.interval, 15)


class ThresholdTests(unittest.TestCase):
    def test_check_threshold_levels(self):
        cfg = sample_config()
        spec = cfg.thresholds["cpu_percent"]
        self.assertIsNone(_check_threshold("cpu_percent", 10, spec))
        self.assertEqual(_check_threshold("cpu_percent", 85, spec).severity, "WARN")
        self.assertEqual(_check_threshold("cpu_percent", 99, spec).severity, "CRIT")

    def test_no_alerts_when_healthy(self):
        cfg = sample_config()
        self.assertEqual(evaluate(snap(), cfg), [])
        self.assertEqual(overall_status([]), "OK")

    def test_cpu_crit(self):
        cfg = sample_config()
        alerts = evaluate(snap(cpu=99.0), cfg)
        self.assertTrue(any(a.metric == "cpu_percent" and a.severity == "CRIT"
                            for a in alerts))
        self.assertEqual(overall_status(alerts), "CRIT")

    def test_disk_per_mount(self):
        cfg = sample_config()
        disks = [{"device": "/dev/sda1", "mountpoint": "/data", "fstype": "ext4",
                  "total": 100, "used": 95, "free": 5, "percent": 95.0}]
        alerts = evaluate(snap(disks=disks), cfg)
        self.assertTrue(any(a.metric == "disk_percent:/data" for a in alerts))

    def test_process_down_alerts(self):
        cfg = sample_config()
        watched = [{"name": "sshd", "running": False}]
        alerts = evaluate(snap(watched=watched), cfg)
        self.assertTrue(any(a.metric == "process:sshd" and a.severity == "CRIT"
                            for a in alerts))

    def test_service_down_alerts(self):
        cfg = sample_config()
        services = [{"name": "docker", "active": False, "state": "inactive",
                     "supported": True}]
        alerts = evaluate(snap(services=services), cfg)
        self.assertTrue(any(a.metric == "service:docker" for a in alerts))

    def test_unsupported_service_no_alert(self):
        cfg = sample_config()
        services = [{"name": "docker", "active": None, "state": "unknown",
                     "supported": False}]
        self.assertEqual(evaluate(snap(services=services), cfg), [])


class ReportTests(unittest.TestCase):
    def test_human_bytes(self):
        self.assertEqual(report.human_bytes(0), "0.0 B")
        self.assertEqual(report.human_bytes(1024), "1.0 KB")
        self.assertEqual(report.human_bytes(1024 ** 3), "1.0 GB")

    def test_text_report_contains_status(self):
        txt = report.render_text(snap(cpu=99.0),
                                 [Alert("CRIT", "cpu_percent", "cpu high")])
        self.assertIn("CRIT", txt)
        self.assertIn("ALERTS", txt)

    def test_html_report_valid(self):
        htmlout = report.render_html(snap(), [])
        self.assertIn("<!DOCTYPE html>", htmlout)
        self.assertIn("HomeLab Health Report", htmlout)

    def test_prometheus_exposition(self):
        prom = report.render_prometheus(snap(cpu=50.0), [])
        self.assertIn("healthcheck_cpu_percent 50.0", prom)
        self.assertIn("# TYPE healthcheck_cpu_percent gauge", prom)
        self.assertIn("healthcheck_disk_percent", prom)


class _StubState:
    """Mimics HealthState.get() with a fixed snapshot for handler tests."""
    def __init__(self, snapshot, alerts):
        self._s = snapshot
        self._a = alerts

    def get(self):
        return dict(self._s), list(self._a)


class ServerHandlerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        snapshot = snap(cpu=50.0)
        state = _StubState(snapshot, [])
        handler = make_handler(state)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _get(self, path):
        url = f"http://127.0.0.1:{self.port}{path}"
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode("utf-8"), r.headers.get("Content-Type")

    def test_health_ok(self):
        status, body, ctype = self._get("/health")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["status"], "OK")
        self.assertIn("application/json", ctype)

    def test_metrics_prometheus(self):
        status, body, ctype = self._get("/metrics")
        self.assertEqual(status, 200)
        self.assertIn("healthcheck_cpu_percent", body)

    def test_metrics_json(self):
        status, body, _ = self._get("/metrics/json")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("snapshot", data)
        self.assertIn("alerts", data)

    def test_report_html(self):
        status, body, ctype = self._get("/report")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)

    def test_report_text(self):
        status, body, ctype = self._get("/report?format=text")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", ctype)

    def test_404(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self._get("/nope")
        self.assertEqual(cm.exception.code, 404)


class HealthStateCritTests(unittest.TestCase):
    """/health returns 503 when a CRIT alert is present."""
    def test_health_503_on_crit(self):
        snapshot = snap(cpu=99.0)
        alerts = [Alert("CRIT", "cpu_percent", "cpu high")]
        state = _StubState(snapshot, alerts)
        handler = make_handler(state)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        time.sleep(0.2)
        try:
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5)
            self.assertEqual(cm.exception.code, 503)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
