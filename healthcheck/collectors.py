"""Metric collectors.

Gathers CPU, memory, swap, disk, load, process and (Linux) systemd service
health. Uses psutil for portable system metrics and shells out to systemctl /
journalctl for service state on Linux. Everything degrades gracefully on
platforms where a given source is unavailable.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional

try:
    import psutil  # type: ignore
    _HAVE_PSUTIL = True
except ImportError:  # pragma: no cover
    _HAVE_PSUTIL = False

IS_LINUX = platform.system() == "Linux"


def psutil_available() -> bool:
    return _HAVE_PSUTIL


# --------------------------------------------------------------------------- #
# System metrics
# --------------------------------------------------------------------------- #
def collect_cpu() -> Dict[str, Any]:
    """CPU utilisation percent (non-blocking) and core count."""
    _require_psutil()
    # interval=None gives the percentage since the previous call (non-blocking).
    percent = psutil.cpu_percent(interval=None)
    return {
        "percent": float(percent),
        "cores": psutil.cpu_count(logical=True) or 0,
        "physical_cores": psutil.cpu_count(logical=False) or 0,
    }


def collect_memory() -> Dict[str, Any]:
    _require_psutil()
    vm = psutil.virtual_memory()
    sm = psutil.swap_memory()
    return {
        "total": vm.total,
        "available": vm.available,
        "used": vm.used,
        "percent": float(vm.percent),
        "swap_total": sm.total,
        "swap_used": sm.used,
        "swap_percent": float(sm.percent),
    }


def collect_disks(ignore_fs_types: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Per-mountpoint disk usage, skipping ignored filesystem types."""
    _require_psutil()
    ignore = set(ignore_fs_types or [])
    disks: List[Dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        if part.fstype in ignore or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disks.append({
            "device": part.device,
            "mountpoint": part.mountpoint,
            "fstype": part.fstype,
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
            "percent": float(usage.percent),
        })
    return disks


def collect_load() -> Dict[str, Any]:
    """Load averages and load-per-CPU. Returns None values where unsupported."""
    cores = (psutil.cpu_count(logical=True) if _HAVE_PSUTIL else os.cpu_count()) or 1
    load1 = load5 = load15 = None
    getloadavg = getattr(os, "getloadavg", None)
    if getloadavg is not None:
        try:
            load1, load5, load15 = getloadavg()
        except OSError:
            pass
    return {
        "load1": load1,
        "load5": load5,
        "load15": load15,
        "cores": cores,
        "per_cpu": (load1 / cores) if load1 is not None else None,
    }


def collect_processes(top_n: int = 5) -> Dict[str, Any]:
    """Total process count plus the top CPU/memory consumers."""
    _require_psutil()
    procs: List[Dict[str, Any]] = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        try:
            info = p.info
            procs.append({
                "pid": info["pid"],
                "name": info.get("name") or "",
                "cpu_percent": float(info.get("cpu_percent") or 0.0),
                "memory_percent": float(info.get("memory_percent") or 0.0),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    top_cpu = sorted(procs, key=lambda x: x["cpu_percent"], reverse=True)[:top_n]
    top_mem = sorted(procs, key=lambda x: x["memory_percent"], reverse=True)[:top_n]
    return {"count": len(procs), "top_cpu": top_cpu, "top_memory": top_mem}


def process_running(name: str) -> bool:
    """True if at least one process matches the given name (case-insensitive)."""
    if not _HAVE_PSUTIL:
        return False
    target = name.lower()
    for p in psutil.process_iter(["name"]):
        try:
            pname = (p.info.get("name") or "").lower()
            if pname == target or target in pname:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


# --------------------------------------------------------------------------- #
# Service health (Linux / systemd)
# --------------------------------------------------------------------------- #
def service_status(name: str) -> Dict[str, Any]:
    """Return systemd unit status via `systemctl is-active`.

    On non-Linux systems or when systemctl is unavailable, returns
    state "unknown" with supported=False so callers can skip gracefully.
    """
    if not IS_LINUX or shutil.which("systemctl") is None:
        return {"name": name, "active": None, "state": "unknown", "supported": False}
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", name],
            capture_output=True, text=True, timeout=5, check=False,
        )
        state = (proc.stdout or proc.stderr).strip() or "unknown"
    except (subprocess.TimeoutExpired, OSError):
        state = "unknown"
    return {
        "name": name,
        "active": state == "active",
        "state": state,
        "supported": True,
    }


def service_logs(name: str, lines: int = 20) -> List[str]:
    """Recent journald log lines for a unit (Linux only; empty elsewhere)."""
    if not IS_LINUX or shutil.which("journalctl") is None:
        return []
    try:
        proc = subprocess.run(
            ["journalctl", "-u", name, "-n", str(lines), "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    except (subprocess.TimeoutExpired, OSError):
        return []


# --------------------------------------------------------------------------- #
# Aggregate snapshot
# --------------------------------------------------------------------------- #
def collect_all(config) -> Dict[str, Any]:
    """Collect a full metrics snapshot using the provided Config."""
    snapshot: Dict[str, Any] = {
        "timestamp": time.time(),
        "hostname": platform.node(),
        "platform": platform.platform(),
        "psutil_available": _HAVE_PSUTIL,
        "is_linux": IS_LINUX,
    }

    if _HAVE_PSUTIL:
        snapshot["cpu"] = collect_cpu()
        snapshot["memory"] = collect_memory()
        snapshot["disks"] = collect_disks(config.ignore_fs_types)
        snapshot["processes"] = collect_processes()
    else:
        snapshot["cpu"] = {}
        snapshot["memory"] = {}
        snapshot["disks"] = []
        snapshot["processes"] = {"count": 0, "top_cpu": [], "top_memory": []}

    snapshot["load"] = collect_load()

    snapshot["watched_processes"] = [
        {"name": name, "running": process_running(name)}
        for name in config.watch_processes
    ]
    snapshot["services"] = [
        service_status(name) for name in config.watch_services
    ]
    return snapshot


def _require_psutil() -> None:
    if not _HAVE_PSUTIL:
        raise RuntimeError(
            "psutil is required for system metrics. Install it: pip install psutil"
        )
