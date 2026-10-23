"""HomeLab Health Checker - a lightweight system & service health monitor.

Subpackages / modules:
    config      - load and validate the YAML/JSON config
    collectors  - gather CPU/memory/disk/process/service metrics
    alerting    - evaluate thresholds and dispatch notifications
    report      - render text / HTML reports
    server      - stdlib HTTP API exposing metrics and reports
    cli         - command-line entrypoint
"""

__version__ = "1.0.0"
