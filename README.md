# HomeLab Health Checker

A lightweight monitor for a computer or home server. It collects **CPU, memory,
disk, process, and service health**, evaluates them against configurable
thresholds, raises alerts, and exposes everything through a small HTTP API. It
ships as a Docker image and with Kubernetes manifests (plus a sample service to
watch).

Built with Python 3 using only `psutil` and `PyYAML` as dependencies — the API
runs on the standard library (no web framework).

## Features

- **System metrics** (via `psutil`): CPU %, memory/swap %, per-mount disk usage,
  load average, process count and top CPU/memory consumers.
- **Service health** (Linux): systemd unit state via `systemctl is-active`, with
  recent `journalctl` logs. Degrades gracefully on non-Linux (marked "n/a").
- **Process watch**: alert if a named process is not running.
- **Threshold alerting**: per-metric `warn`/`crit` levels → `WARN`/`CRIT` alerts,
  delivered to the log and/or an optional webhook (Slack/Discord/Alertmanager).
- **Reports**: human-readable text, standalone HTML, and Prometheus exposition.
- **HTTP API**: `/health`, `/metrics`, `/metrics/json`, `/report`.
- **Docker + Kubernetes**: containerized API with a `/health` probe; k8s
  Deployment/Service/ConfigMap and a sample nginx workload.

## Layout

```
homelab-health-checker/
├── healthcheck/           # Python package
│   ├── config.py          # config loading + validation (YAML/JSON)
│   ├── collectors.py      # system + service metric collection
│   ├── alerting.py        # threshold evaluation + notifiers
│   ├── report.py          # text / HTML / Prometheus rendering
│   ├── server.py          # stdlib HTTP API + background collector
│   ├── cli.py             # command-line entrypoint
│   └── __main__.py        # `python -m healthcheck`
├── tests/                 # unittest suite (no pytest required)
├── k8s/                   # Kubernetes manifests + sample service
├── config.yaml            # default configuration
├── Dockerfile
└── requirements.txt
```

## Install

```bash
pip install -r requirements.txt
```

## Usage (CLI)

```bash
# One-shot check: prints a text report; exit code 0=OK, 1=WARN, 2=CRIT
python -m healthcheck -c config.yaml check

# Generate a report to a file
python -m healthcheck -c config.yaml report --format html -o report.html
python -m healthcheck -c config.yaml report --format json

# Run the HTTP API (background collector refreshes every `interval` seconds)
python -m healthcheck -c config.yaml serve --host 0.0.0.0 --port 8080
```

The non-zero exit codes make `check` convenient for cron jobs or CI gates.

## HTTP API

| Endpoint          | Description                                               |
|-------------------|-----------------------------------------------------------|
| `GET /health`     | Overall status JSON. Returns **503** when status is CRIT  |
| `GET /metrics`    | Prometheus text exposition                                |
| `GET /metrics/json` | Full snapshot + alerts as JSON                          |
| `GET /report`     | HTML report (`?format=text` for plain text)               |

The `/health` → 503-on-CRIT behavior lets Kubernetes liveness/readiness probes
react to unhealthy state automatically.

## Configuration

See [`config.yaml`](config.yaml). Each threshold takes optional `warn`/`crit`
levels; omit a level to skip it. `disk_percent` applies to every mounted
filesystem (minus `ignore_fs_types`). Example:

```yaml
interval: 15
thresholds:
  cpu_percent: { warn: 80, crit: 95 }
  disk_percent: { warn: 80, crit: 90 }
watch_processes: [sshd, dockerd]
watch_services:  [ssh, docker]        # Linux/systemd only
notifiers:
  webhook: { enabled: true, url: "https://hooks.example.com/..." }
```

## Docker

```bash
docker build -t homelab-health-checker:latest .
docker run --rm -p 8080:8080 homelab-health-checker:latest
# then: curl localhost:8080/report?format=text
```

For host-level visibility you can mount host paths or run with `--pid=host`
depending on what you want the container to see.

## Kubernetes

Manifests live in [`k8s/`](k8s/), applied in order:

```bash
kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/01-configmap.yaml
kubectl apply -f k8s/02-healthcheck.yaml     # monitor Deployment + Service
kubectl apply -f k8s/03-sample-service.yaml  # sample nginx workload to watch

kubectl -n homelab get pods
kubectl -n homelab port-forward svc/healthcheck 8080:80
```

Build and push the image to a registry your cluster can reach, then update the
`image:` field in `k8s/02-healthcheck.yaml` (it defaults to
`homelab-health-checker:latest` with `imagePullPolicy: IfNotPresent`, which works
with local clusters like kind/minikube after a local build/load).

## Testing

```bash
python -m unittest discover -s tests -v
```

The suite (22 tests) covers config merging/validation, threshold evaluation for
every metric, report rendering (text/HTML/Prometheus), and the HTTP endpoints
including the 503-on-CRIT path. Tests feed synthetic snapshots so they are
deterministic and don't depend on host state.

## Notes

- **Platform**: system metrics work anywhere `psutil` runs (Linux, macOS,
  Windows). systemd service checks and `journalctl` logs are Linux-only and are
  reported as "n/a" elsewhere, so the tool still runs and reports system metrics.
- **Security**: the optional webhook posts to a user-configured URL only. The API
  serves read-only metrics; don't expose it to untrusted networks without a proxy.
