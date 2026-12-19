# DGX Custom Observability & Metrics Collection Stack

An observability platform tailored for headless DGX and GPU-accelerated servers, combining Prometheus, Node Exporter, Grafana, and an extensible, containerized native HTTP Prometheus metrics exporter daemon.

---

## 1. Project Architecture

```
                                  +------------------------------------+
                                  |         Headless DGX Server        |
                                  +------------------------------------+
                                                    |
         +------------------------------------------+------------------------------------------+
         |                                          |                                          |
         v                                          v                                          v
+-----------------------+              +-----------------------+              +-----------------------+
|   metrics-collector   |              |     node-exporter     |              |      prometheus       |
| (Native HTTP Exporter)|              |     (Host metrics)    |              |     (TSDB / Pull)     |
| Port: 8000            |              | Port: 9100            |              |                       |
|                       |              |                       |              | Scrapes:              |
| - GPU Collector (NVML)|              | Reads /proc, /sys     |              | - prometheus:9090     |
| - Health Checks       |              | Textfile Collector:   |              | - node-exporter:9100  |
|                       |              |  /textfile/*.prom <---+----+         | - metrics-collector:  |
| Endpoints:            |              +-----------------------+    |         |    8000/metrics       |
| - GET /metrics        +-------------------------------------------+         +-----------+-----------+
| - GET /healthz        |  (Batch/Spark custom .prom files)                               |
+-----------------------+                                                                 v
                                                                              +-----------------------+
                                                                              |        grafana        |
                                                                              |    (Port 3000 UI)     |
                                                                              | Provisioned datasource|
                                                                              +-----------------------+
```

---

## 2. Subprojects & Directory Guide

The codebase is organized into modular subprojects, each with its own comprehensive documentation:

| Subproject | Description | Documentation |
| :--- | :--- | :--- |
| **`metrics_collector/`** | Lightweight, native multi-threaded HTTP exporter daemon in Python exposing DGX GPU hardware metrics (NVML/nvidia-smi) and health checks over HTTP port 8000. | [metrics_collector/README.md](metrics_collector/README.md) |
| **`prometheus/`** | Time Series Database (TSDB) configuration (`prometheus.yml`), scrape jobs, storage architecture, hot-reloading, and custom workload integration patterns. | [prometheus/README.md](prometheus/README.md) |
| **`grafana/`** | Pre-provisioned dashboards and datasources, single-pane-of-glass visualization for DGX GPU & host OS metrics, and dashboard management. | [grafana/README.md](grafana/README.md) |
| **`scripts/`** | Diagnostic and verification CLI utilities: `check_endpoints.py` (exporter inspection) and `check_dashboards.py` (dashboard linting & validation). | [scripts/README.md](scripts/README.md) |

---

## 3. Deployment & Quickstart

### Prerequisites
1. Docker & Docker Compose (`docker compose version >= 2.0`)
2. NVIDIA Container Toolkit installed on the DGX host (`nvidia-ctk runtime configure --runtime=docker`)

### Quickstart with Makefile
The project provides a `Makefile` orchestrating all operational workflows:

```bash
# Build the metrics collector Docker image
make build

# Start the full observability stack (Prometheus, Node Exporter, Grafana, Collector)
make up

# Inspect running container status
make status

# Follow live logs from the metrics collector HTTP server container
make logs

# Stop the stack
make down
```

### CDI / GPU Automatic Fallback
If Docker daemon reports `failed to discover GPU vendor from CDI: no known GPU vendor found` or if the NVIDIA container toolkit is missing:
- `make run` and `make up` (powered by `run_docker.sh`) automatically detect this condition, print a prominent warning, and launch without `--gpus all` / GPU reservations.
- The metrics collector daemon starts cleanly in fallback mode without crashing.

---

## 4. Accessing the Services & Web Interfaces

| Service | Host Port | Target / Endpoint | Credentials | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Grafana UI** | `3000` | `http://<dgx-ip>:3000` | None (anonymous `Admin`) | Real-time dashboards (Prometheus pre-provisioned) |
| **Prometheus TSDB** | `9090` | `http://<dgx-ip>:9090` | None | Time-series query engine & scrape targets |
| **Metrics Collector** | `8000` | `http://<dgx-ip>:8000/metrics`<br>`http://<dgx-ip>:8000/healthz` | None | DGX GPU hardware metrics & exporter health |
| **Node Exporter** | `9100` | `http://<dgx-ip>:9100/metrics` | None | Host OS, CPU, RAM, disk, & textfile metrics |

> **Note (Local Network Only):** Authentication is disabled on the Grafana instance (`GF_AUTH_ANONYMOUS_ENABLED=true` with `Admin` role, login form and basic auth disabled) for frictionless access within a trusted local network. Do **not** expose port `3000` directly to public or untrusted networks without re-enabling authentication.

---

## 5. Development, Diagnostics & Testing

### Inspecting Exporter Endpoints
Query and pretty-print exporter status and metrics in your terminal using `scripts/check_endpoints.py`:
```bash
# Query default localhost:8000
make check-endpoints
# Or run with custom options
python scripts/check_endpoints.py --metrics -f dgx_gpu
```
For detailed flags and options, see [scripts/README.md](scripts/README.md).

### Validating Grafana Dashboards
Validate dashboard JSON syntax and metric name conventions using `scripts/check_dashboards.py`:
```bash
make check-dashboards
```
For detailed validation rules, see [grafana/README.md](grafana/README.md) and [scripts/README.md](scripts/README.md).

### Running Unit Tests
Execute the local unit test suite covering collector metrics and CLI utilities:
```bash
make test
# Or directly via unittest
python3 -m unittest discover -s metrics_collector/tests
```
For details on extending collectors, see [metrics_collector/README.md](metrics_collector/README.md).

---

## 6. Custom Workload Integration

Custom applications and workflows running on your DGX server can emit metrics to the stack using three primary patterns:

1. **Long-Running Services (HTTP Pull)**: APIs and daemons expose a `/metrics` HTTP endpoint and are added to `prometheus/prometheus.yml`.
2. **Batch Scripts & Workflows (Node Exporter Textfile Collector)**: Spark jobs, ETL pipelines, and training tasks atomically write `.prom` files into the shared `textfile_metrics` volume, automatically ingested by Node Exporter and Prometheus without server restarts.
3. **Remote Distributed Jobs (Prometheus Pushgateway)**: Remote worker nodes push ephemeral metrics over HTTP via Pushgateway.

For end-to-end code examples and production atomic write snippets, see [prometheus/README.md](prometheus/README.md).
