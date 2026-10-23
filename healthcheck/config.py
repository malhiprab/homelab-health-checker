"""Configuration loading and validation.

Supports YAML (if PyYAML is installed) or JSON. Provides sane defaults so the
tool runs even with an empty or missing config file.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

try:
    import yaml  # type: ignore
    _HAVE_YAML = True
except ImportError:  # pragma: no cover - exercised only without PyYAML
    _HAVE_YAML = False


DEFAULTS: Dict[str, Any] = {
    "interval": 15,
    "thresholds": {
        "cpu_percent": {"warn": 80, "crit": 95},
        "memory_percent": {"warn": 80, "crit": 95},
        "swap_percent": {"warn": 50, "crit": 90},
        "disk_percent": {"warn": 80, "crit": 90},
        "load_per_cpu": {"warn": 1.0, "crit": 2.0},
    },
    "watch_processes": [],
    "watch_services": [],
    "ignore_fs_types": ["tmpfs", "devtmpfs", "squashfs", "overlay"],
    "notifiers": {
        "log": {"enabled": True},
        "webhook": {"enabled": False, "url": ""},
    },
}


@dataclass
class Threshold:
    warn: Optional[float] = None
    crit: Optional[float] = None


@dataclass
class Config:
    interval: int = 15
    thresholds: Dict[str, Threshold] = field(default_factory=dict)
    watch_processes: List[str] = field(default_factory=list)
    watch_services: List[str] = field(default_factory=list)
    ignore_fs_types: List[str] = field(default_factory=list)
    notifiers: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Config":
        merged = _deep_merge(DEFAULTS, raw or {})
        thresholds = {
            name: Threshold(warn=spec.get("warn"), crit=spec.get("crit"))
            for name, spec in (merged.get("thresholds") or {}).items()
        }
        interval = int(merged.get("interval", 15))
        if interval < 1:
            raise ValueError("interval must be >= 1 second")
        return cls(
            interval=interval,
            thresholds=thresholds,
            watch_processes=list(merged.get("watch_processes") or []),
            watch_services=list(merged.get("watch_services") or []),
            ignore_fs_types=list(merged.get("ignore_fs_types") or []),
            notifiers=merged.get("notifiers") or {},
        )


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge override into a copy of base."""
    out = dict(base)
    for key, val in (override or {}).items():
        if key in out and isinstance(out[key], dict) and isinstance(val, dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(path: Optional[str]) -> Config:
    """Load config from a YAML/JSON file, or return defaults if path is None/missing."""
    if not path or not os.path.exists(path):
        return Config.from_dict({})

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    raw: Dict[str, Any]
    if path.endswith((".yaml", ".yml")):
        if not _HAVE_YAML:
            raise RuntimeError(
                "PyYAML is required to read YAML config; install it or use JSON."
            )
        raw = yaml.safe_load(text) or {}
    elif path.endswith(".json"):
        raw = json.loads(text) if text.strip() else {}
    else:
        # Try YAML first (if available), then JSON.
        if _HAVE_YAML:
            raw = yaml.safe_load(text) or {}
        else:
            raw = json.loads(text) if text.strip() else {}

    if not isinstance(raw, dict):
        raise ValueError("config root must be a mapping/object")
    return Config.from_dict(raw)
