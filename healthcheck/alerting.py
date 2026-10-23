"""Threshold evaluation and alert dispatch.

evaluate() turns a metrics snapshot + Config into a list of Alert objects.
Notifiers deliver alerts (log to stdout/logger; optional webhook POST).
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger("healthcheck.alerting")

# Severity ordering for comparisons/sorting.
SEVERITY_ORDER = {"OK": 0, "WARN": 1, "CRIT": 2}


@dataclass
class Alert:
    severity: str          # "WARN" or "CRIT"
    metric: str            # e.g. "cpu_percent", "disk_percent:/", "service:ssh"
    message: str
    value: Optional[float] = None
    threshold: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _check_threshold(metric: str, value: float, spec) -> Optional[Alert]:
    """Return the most severe breached alert for a numeric metric, else None."""
    if spec is None:
        return None
    # Check crit first (more severe), then warn.
    if spec.crit is not None and value >= spec.crit:
        return Alert("CRIT", metric, f"{metric} is {value:.1f} (>= {spec.crit})",
                     value=round(value, 2), threshold=spec.crit)
    if spec.warn is not None and value >= spec.warn:
        return Alert("WARN", metric, f"{metric} is {value:.1f} (>= {spec.warn})",
                     value=round(value, 2), threshold=spec.warn)
    return None


def evaluate(snapshot: Dict[str, Any], config) -> List[Alert]:
    """Evaluate a snapshot against configured thresholds -> list of Alerts."""
    alerts: List[Alert] = []
    th = config.thresholds

    # CPU
    cpu = snapshot.get("cpu") or {}
    if "percent" in cpu:
        a = _check_threshold("cpu_percent", cpu["percent"], th.get("cpu_percent"))
        if a:
            alerts.append(a)

    # Memory + swap
    mem = snapshot.get("memory") or {}
    if "percent" in mem:
        a = _check_threshold("memory_percent", mem["percent"], th.get("memory_percent"))
        if a:
            alerts.append(a)
    if "swap_percent" in mem:
        a = _check_threshold("swap_percent", mem["swap_percent"], th.get("swap_percent"))
        if a:
            alerts.append(a)

    # Disks (per mountpoint)
    disk_spec = th.get("disk_percent")
    for disk in snapshot.get("disks") or []:
        a = _check_threshold(
            f"disk_percent:{disk['mountpoint']}", disk["percent"], disk_spec
        )
        if a:
            alerts.append(a)

    # Load per CPU
    load = snapshot.get("load") or {}
    if load.get("per_cpu") is not None:
        a = _check_threshold("load_per_cpu", load["per_cpu"], th.get("load_per_cpu"))
        if a:
            alerts.append(a)

    # Watched processes (not running -> CRIT)
    for wp in snapshot.get("watched_processes") or []:
        if not wp.get("running"):
            alerts.append(Alert(
                "CRIT", f"process:{wp['name']}",
                f"watched process '{wp['name']}' is not running",
            ))

    # Services (supported and not active -> CRIT)
    for svc in snapshot.get("services") or []:
        if svc.get("supported") and not svc.get("active"):
            alerts.append(Alert(
                "CRIT", f"service:{svc['name']}",
                f"service '{svc['name']}' is {svc.get('state', 'unknown')}",
            ))

    alerts.sort(key=lambda a: SEVERITY_ORDER.get(a.severity, 0), reverse=True)
    return alerts


def overall_status(alerts: List[Alert]) -> str:
    """Reduce a list of alerts to a single OK/WARN/CRIT status."""
    status = "OK"
    for a in alerts:
        if SEVERITY_ORDER.get(a.severity, 0) > SEVERITY_ORDER.get(status, 0):
            status = a.severity
    return status


# --------------------------------------------------------------------------- #
# Notifiers
# --------------------------------------------------------------------------- #
class LogNotifier:
    """Writes alerts to the logger (and thus stdout when configured)."""

    def send(self, alerts: List[Alert], snapshot: Dict[str, Any]) -> None:
        if not alerts:
            logger.info("health OK on %s - no alerts", snapshot.get("hostname"))
            return
        for a in alerts:
            level = logging.CRITICAL if a.severity == "CRIT" else logging.WARNING
            logger.log(level, "[%s] %s", a.severity, a.message)


class WebhookNotifier:
    """POSTs a JSON payload of alerts to a configured URL."""

    def __init__(self, url: str, timeout: float = 5.0):
        self.url = url
        self.timeout = timeout

    def send(self, alerts: List[Alert], snapshot: Dict[str, Any]) -> None:
        if not alerts or not self.url:
            return
        payload = {
            "hostname": snapshot.get("hostname"),
            "status": overall_status(alerts),
            "alerts": [a.to_dict() for a in alerts],
            "timestamp": snapshot.get("timestamp"),
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(req, timeout=self.timeout)  # nosec - user-configured URL
        except (urllib.error.URLError, OSError) as exc:
            logger.error("webhook delivery failed: %s", exc)


def build_notifiers(config) -> List[Any]:
    """Instantiate notifiers from config."""
    notifiers: List[Any] = []
    cfg = config.notifiers or {}
    if (cfg.get("log") or {}).get("enabled", True):
        notifiers.append(LogNotifier())
    webhook = cfg.get("webhook") or {}
    if webhook.get("enabled") and webhook.get("url"):
        notifiers.append(WebhookNotifier(webhook["url"]))
    return notifiers


def dispatch(alerts: List[Alert], snapshot: Dict[str, Any], notifiers: List[Any]) -> None:
    for n in notifiers:
        try:
            n.send(alerts, snapshot)
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("notifier %s failed: %s", type(n).__name__, exc)
