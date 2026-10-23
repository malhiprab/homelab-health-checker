"""Command-line entrypoint for HomeLab Health Checker.

Subcommands:
    serve   - run the HTTP API with a background collector
    check   - one-shot collection; prints text report; exit code reflects status
    report  - generate a report (text/html/json) to stdout or a file
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import List, Optional

from . import __version__, collectors, report
from .alerting import build_notifiers, dispatch, evaluate, overall_status
from .config import load_config

# Exit codes reflect worst severity (useful for cron/scripts/CI).
EXIT_OK = 0
EXIT_WARN = 1
EXIT_CRIT = 2
_EXIT_BY_STATUS = {"OK": EXIT_OK, "WARN": EXIT_WARN, "CRIT": EXIT_CRIT}


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="healthcheck",
        description="HomeLab Health Checker - monitor system & service health.",
    )
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", default=None,
                        help="path to config file (YAML or JSON)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")

    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="run the HTTP API server")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8080)

    sub.add_parser("check", help="one-shot check; prints report, exit code = status")

    p_report = sub.add_parser("report", help="generate a report")
    p_report.add_argument("--format", choices=["text", "html", "json"], default="text")
    p_report.add_argument("-o", "--output", default=None,
                          help="write to file instead of stdout")

    return parser


def _run_check(config) -> int:
    snapshot = collectors.collect_all(config)
    alerts = evaluate(snapshot, config)
    print(report.render_text(snapshot, alerts))
    dispatch(alerts, snapshot, build_notifiers(config))
    return _EXIT_BY_STATUS.get(overall_status(alerts), EXIT_OK)


def _run_report(config, fmt: str, output: Optional[str]) -> int:
    import json as _json

    snapshot = collectors.collect_all(config)
    alerts = evaluate(snapshot, config)
    if fmt == "text":
        content = report.render_text(snapshot, alerts)
    elif fmt == "html":
        content = report.render_html(snapshot, alerts)
    else:
        content = _json.dumps(
            {"snapshot": snapshot, "alerts": [a.to_dict() for a in alerts],
             "status": overall_status(alerts)},
            indent=2, default=str,
        )
    if output:
        with open(output, "w", encoding="utf-8") as fh:
            fh.write(content)
        print(f"wrote {fmt} report to {output}")
    else:
        print(content)
    return _EXIT_BY_STATUS.get(overall_status(alerts), EXIT_OK)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)

    try:
        config = load_config(args.config)
    except Exception as exc:
        print(f"error loading config: {exc}", file=sys.stderr)
        return EXIT_CRIT

    if args.command == "serve":
        from . import server
        server.serve(config, host=args.host, port=args.port)
        return EXIT_OK
    if args.command == "check":
        return _run_check(config)
    if args.command == "report":
        return _run_report(config, args.format, args.output)

    return EXIT_OK  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
