"""Report rendering: human-readable text, HTML, and Prometheus exposition."""

from __future__ import annotations

import html
import time
from typing import Any, Dict, List

from .alerting import Alert, overall_status


def human_bytes(n: float) -> str:
    """Format a byte count as a human-readable string."""
    if n is None:
        return "-"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    size = float(n)
    for unit in units:
        if abs(size) < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} EB"


def _fmt_ts(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


# --------------------------------------------------------------------------- #
# Text report
# --------------------------------------------------------------------------- #
def render_text(snapshot: Dict[str, Any], alerts: List[Alert]) -> str:
    lines: List[str] = []
    status = overall_status(alerts)
    lines.append("=" * 60)
    lines.append(f" HomeLab Health Report  [{status}]")
    lines.append("=" * 60)
    lines.append(f"Host     : {snapshot.get('hostname')}")
    lines.append(f"Platform : {snapshot.get('platform')}")
    lines.append(f"Time     : {_fmt_ts(snapshot.get('timestamp', time.time()))}")
    if not snapshot.get("psutil_available"):
        lines.append("WARNING  : psutil not installed - system metrics unavailable")
    lines.append("")

    cpu = snapshot.get("cpu") or {}
    if cpu:
        lines.append(f"CPU      : {cpu.get('percent', 0):.1f}%  "
                     f"({cpu.get('cores', '?')} logical cores)")
    mem = snapshot.get("memory") or {}
    if mem:
        lines.append(f"Memory   : {mem.get('percent', 0):.1f}%  "
                     f"({human_bytes(mem.get('used'))} / {human_bytes(mem.get('total'))})")
        lines.append(f"Swap     : {mem.get('swap_percent', 0):.1f}%  "
                     f"({human_bytes(mem.get('swap_used'))} / {human_bytes(mem.get('swap_total'))})")
    load = snapshot.get("load") or {}
    if load.get("load1") is not None:
        lines.append(f"Load     : {load['load1']:.2f} {load['load5']:.2f} "
                     f"{load['load15']:.2f}  (per-cpu {load.get('per_cpu', 0):.2f})")

    disks = snapshot.get("disks") or []
    if disks:
        lines.append("")
        lines.append("Disks:")
        for d in disks:
            lines.append(f"  {d['mountpoint']:<20} {d['percent']:5.1f}%  "
                         f"{human_bytes(d['used'])} / {human_bytes(d['total'])}  ({d['fstype']})")

    procs = snapshot.get("processes") or {}
    if procs.get("count"):
        lines.append("")
        lines.append(f"Processes: {procs['count']} total")
        if procs.get("top_cpu"):
            top = procs["top_cpu"][0]
            lines.append(f"  top CPU : {top['name']} (pid {top['pid']}) {top['cpu_percent']:.1f}%")
        if procs.get("top_memory"):
            top = procs["top_memory"][0]
            lines.append(f"  top MEM : {top['name']} (pid {top['pid']}) {top['memory_percent']:.1f}%")

    watched = snapshot.get("watched_processes") or []
    if watched:
        lines.append("")
        lines.append("Watched processes:")
        for w in watched:
            mark = "OK" if w["running"] else "DOWN"
            lines.append(f"  [{mark:>4}] {w['name']}")

    services = snapshot.get("services") or []
    if services:
        lines.append("")
        lines.append("Services:")
        for s in services:
            if not s.get("supported"):
                lines.append(f"  [ n/a] {s['name']} (systemctl unavailable)")
            else:
                mark = "OK" if s.get("active") else "DOWN"
                lines.append(f"  [{mark:>4}] {s['name']} ({s.get('state')})")

    lines.append("")
    lines.append("-" * 60)
    if alerts:
        lines.append(f"ALERTS ({len(alerts)}):")
        for a in alerts:
            lines.append(f"  [{a.severity}] {a.message}")
    else:
        lines.append("No alerts. All monitored metrics within thresholds.")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# HTML report
# --------------------------------------------------------------------------- #
_STATUS_COLOR = {"OK": "#2e7d32", "WARN": "#f9a825", "CRIT": "#c62828"}


def render_html(snapshot: Dict[str, Any], alerts: List[Alert]) -> str:
    status = overall_status(alerts)
    color = _STATUS_COLOR.get(status, "#555")
    esc = html.escape

    def row(label: str, value: str) -> str:
        return f"<tr><th>{esc(label)}</th><td>{esc(value)}</td></tr>"

    cpu = snapshot.get("cpu") or {}
    mem = snapshot.get("memory") or {}
    load = snapshot.get("load") or {}

    disk_rows = "".join(
        f"<tr><td>{esc(d['mountpoint'])}</td><td>{d['percent']:.1f}%</td>"
        f"<td>{esc(human_bytes(d['used']))} / {esc(human_bytes(d['total']))}</td>"
        f"<td>{esc(d['fstype'])}</td></tr>"
        for d in (snapshot.get("disks") or [])
    ) or "<tr><td colspan='4'>no disks</td></tr>"

    def status_badge(ok: bool, extra: str = "") -> str:
        c = "#2e7d32" if ok else "#c62828"
        label = "UP" if ok else "DOWN"
        return f"<span style='color:{c};font-weight:bold'>{label}</span>{esc(extra)}"

    svc_rows = "".join(
        f"<tr><td>{esc(s['name'])}</td><td>"
        + ("<span style='color:#888'>n/a</span>" if not s.get("supported")
           else status_badge(bool(s.get('active')), f" ({s.get('state')})"))
        + "</td></tr>"
        for s in (snapshot.get("services") or [])
    ) or "<tr><td colspan='2'>none</td></tr>"

    proc_rows = "".join(
        f"<tr><td>{esc(w['name'])}</td><td>{status_badge(bool(w['running']))}</td></tr>"
        for w in (snapshot.get("watched_processes") or [])
    ) or "<tr><td colspan='2'>none</td></tr>"

    alert_rows = "".join(
        f"<tr><td><span style='color:{_STATUS_COLOR.get(a.severity, '#555')};"
        f"font-weight:bold'>{esc(a.severity)}</span></td><td>{esc(a.message)}</td></tr>"
        for a in alerts
    ) or "<tr><td colspan='2'>No alerts.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HomeLab Health - {esc(str(snapshot.get('hostname')))}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #222; background: #fafafa; }}
  h1 {{ margin-bottom: .2rem; }}
  .badge {{ display:inline-block; padding:.2rem .7rem; border-radius:6px; color:#fff;
            background:{color}; font-weight:bold; }}
  table {{ border-collapse: collapse; margin: .8rem 0 1.6rem; width: 100%; max-width: 760px;
           background:#fff; box-shadow:0 1px 3px rgba(0,0,0,.1); }}
  th, td {{ text-align:left; padding:.45rem .7rem; border-bottom:1px solid #eee; }}
  th {{ background:#f3f3f3; width: 180px; }}
  caption {{ text-align:left; font-weight:bold; margin:.4rem 0; font-size:1.05rem; }}
  .muted {{ color:#888; font-size:.85rem; }}
</style>
</head>
<body>
  <h1>HomeLab Health Report</h1>
  <p>Status: <span class="badge">{esc(status)}</span></p>
  <table>
    <caption>System</caption>
    {row("Host", str(snapshot.get("hostname")))}
    {row("Platform", str(snapshot.get("platform")))}
    {row("Time", _fmt_ts(snapshot.get("timestamp", time.time())))}
    {row("CPU", f"{cpu.get('percent', 0):.1f}% ({cpu.get('cores', '?')} cores)")}
    {row("Memory", f"{mem.get('percent', 0):.1f}% ({human_bytes(mem.get('used'))} / {human_bytes(mem.get('total'))})")}
    {row("Swap", f"{mem.get('swap_percent', 0):.1f}%")}
    {row("Load (1/5/15)", (f"{load.get('load1'):.2f} / {load.get('load5'):.2f} / {load.get('load15'):.2f}" if load.get('load1') is not None else 'n/a'))}
  </table>

  <table>
    <caption>Disks</caption>
    <tr><th>Mount</th><th>Used%</th><th>Used / Total</th><th>FS</th></tr>
    {disk_rows}
  </table>

  <table>
    <caption>Watched processes</caption>
    <tr><th>Name</th><th>State</th></tr>
    {proc_rows}
  </table>

  <table>
    <caption>Services</caption>
    <tr><th>Name</th><th>State</th></tr>
    {svc_rows}
  </table>

  <table>
    <caption>Alerts ({len(alerts)})</caption>
    <tr><th>Severity</th><th>Message</th></tr>
    {alert_rows}
  </table>
  <p class="muted">Generated by HomeLab Health Checker.</p>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# Prometheus exposition
# --------------------------------------------------------------------------- #
def render_prometheus(snapshot: Dict[str, Any], alerts: List[Alert]) -> str:
    """Minimal Prometheus text exposition for the key gauges."""
    out: List[str] = []

    def gauge(name: str, value: Any, help_text: str, labels: str = "") -> None:
        if value is None:
            return
        out.append(f"# HELP {name} {help_text}")
        out.append(f"# TYPE {name} gauge")
        lbl = f"{{{labels}}}" if labels else ""
        out.append(f"{name}{lbl} {float(value)}")

    cpu = snapshot.get("cpu") or {}
    mem = snapshot.get("memory") or {}
    load = snapshot.get("load") or {}

    gauge("healthcheck_cpu_percent", cpu.get("percent"), "CPU utilisation percent")
    gauge("healthcheck_memory_percent", mem.get("percent"), "Memory utilisation percent")
    gauge("healthcheck_swap_percent", mem.get("swap_percent"), "Swap utilisation percent")
    if load.get("per_cpu") is not None:
        gauge("healthcheck_load_per_cpu", load.get("per_cpu"), "1-min load average per CPU")

    # Per-disk gauges
    disks = snapshot.get("disks") or []
    if disks:
        out.append("# HELP healthcheck_disk_percent Disk utilisation percent")
        out.append("# TYPE healthcheck_disk_percent gauge")
        for d in disks:
            mp = d["mountpoint"].replace("\\", "/").replace('"', "")
            out.append(f'healthcheck_disk_percent{{mountpoint="{mp}"}} {float(d["percent"])}')

    # Service up/down
    services = snapshot.get("services") or []
    if services:
        out.append("# HELP healthcheck_service_up Service active (1) or not (0)")
        out.append("# TYPE healthcheck_service_up gauge")
        for s in services:
            if s.get("supported"):
                out.append(f'healthcheck_service_up{{name="{s["name"]}"}} {1 if s.get("active") else 0}')

    gauge("healthcheck_alerts_total", len(alerts), "Number of active alerts")
    status_val = {"OK": 0, "WARN": 1, "CRIT": 2}.get(overall_status(alerts), 0)
    gauge("healthcheck_status", status_val, "Overall status (0=OK,1=WARN,2=CRIT)")
    return "\n".join(out) + "\n"
