# Diagnostic & Validation Scripts

Utility scripts for validating, testing, and inspecting components of the DGX Custom Observability stack.

---

## 1. Summary & Role in the Observability Stack

### What This Subproject Does
The `scripts/` directory houses command-line diagnostic and verification tools designed to test both runtime exporter endpoints and static configuration assets without requiring a web browser.

### How It Fits Into the Whole Project
In the DGX Custom Observability stack:
* **Exporter Inspection (`check_endpoints.py`)**: Interacts directly with `metrics-collector` (port 8000), verifying that the HTTP server, health check (`/healthz`), and Prometheus exposition (`/metrics`) endpoints are functioning properly.
* **Dashboard Quality Gate (`check_dashboards.py`)**: Validates the JSON provisioning assets under `grafana/provisioning/dashboards/`, ensuring all referenced metric names adhere to the project's standard prefixes (`dgx_*`, `node_*`, `up`) and optionally verifying them against a live `prometheus` instance.
* **Makefile Integration**: Both scripts are integrated into top-level developer workflows via `make check-endpoints` and `make check-dashboards`.

```
                +--------------------------------------------------+
                |                    scripts/                      |
                |                                                  |
                |   +---------------------+  +-----------------+   |
                |   |  check_endpoints.py |  |check_dashboards |   |
                |   +----------+----------+  +--------+--------+   |
                +--------------|----------------------|------------+
                               |                      |
            Inspects HTTP API  |                      | Validates JSON & PromQL
                               v                      v
                    +--------------------+   +-------------------+
                    | metrics_collector  |   |      grafana      |
                    |    (Port 8000)     |   |    provisioning   |
                    +--------------------+   +-------------------+
                                                      |
                                                      | Optional live query
                                                      v
                                             +-------------------+
                                             |    prometheus     |
                                             |    (Port 9090)    |
                                             +-------------------+
```

---

## 2. Exporter Endpoint Inspector (`check_endpoints.py`)

A rich CLI utility for testing, timing, and pretty-printing the endpoints of `metrics-collector`.

### Key Features
* **Dual Endpoint Querying**: Simultaneously checks `/healthz` and `/metrics`.
* **Sample Parsing & Statistics**: Parses metric types, label dimensions, and sample values.
* **ANSI Color Output**: Formats outputs with color-coded status badges, response durations, and metric value tables.
* **Metric Pattern Filtering**: Filters metric families by regex or substring (e.g. only GPU metrics).
* **Remote Host Support**: Accepts custom `--host`/`--port` or full URL targets.

### CLI Syntax & Flags
```bash
python scripts/check_endpoints.py [URL] [options]
```

| Flag | Short | Default | Description |
| :--- | :--- | :--- | :--- |
| `URL` | | `http://localhost:8000` | Optional target URL |
| `--host` | `-H` | `localhost` | Target hostname or IP |
| `--port` | `-p` | `8000` | Target port |
| `--healthz` | | `False` | Only check `/healthz` |
| `--metrics` | | `False` | Only check `/metrics` |
| `--filter` | `-f` | None | Filter metric names by regex or substring |
| `--no-color` | `-c` | `False` | Disable ANSI color formatting |
| `--timeout` | `-t` | `5.0` | HTTP request timeout in seconds |

### Usage Examples
```bash
# Query default localhost:8000 (both endpoints)
python scripts/check_endpoints.py

# Run via Makefile
make check-endpoints

# Filter metrics by substring (e.g. only GPU metrics)
python scripts/check_endpoints.py --metrics -f dgx_gpu

# Pass arguments through Makefile
make check-endpoints ARGS="-f dgx_gpu"

# Query remote host
python scripts/check_endpoints.py --host 192.168.1.50 --port 8000
python scripts/check_endpoints.py http://dgx-server:8000

# Inspect only the JSON health status
python scripts/check_endpoints.py --healthz
```

---

## 3. Dashboard Schema & Metric Validator (`check_dashboards.py`)

A linting script that validates Grafana dashboard JSON files in `grafana/provisioning/dashboards/`.

### Key Features
* **JSON Syntax Check**: Validates that all dashboard files are valid JSON.
* **PromQL Extraction**: Recursively traverses dashboard JSON models to extract PromQL expressions from panel targets, alert rules, and template variables.
* **Metric Prefix Validation**: Enforces standard metric naming conventions:
  - Allowed prefixes: `dgx_` (from `metrics_collector`), `node_` (from `node_exporter`), and `up` (Prometheus internal).
  - Deprecated prefixes: Flags and rejects legacy `system_*` metrics.
* **Optional Live Prometheus Verification**: If the `PROMETHEUS_URL` environment variable is set, it checks every referenced metric against the `/api/v1/label/__name__/values` endpoint of the live Prometheus instance.

### CLI Syntax & Usage Examples
```bash
# Validate dashboard JSON files locally
python scripts/check_dashboards.py

# Run via Makefile
make check-dashboards

# Validate against a live Prometheus instance
PROMETHEUS_URL=http://localhost:9090 python scripts/check_dashboards.py
```

---

## 4. Integration with Test Suite

The endpoint inspector script itself is covered by automated unit tests in `metrics_collector/tests/test_check_endpoints.py`, which validates endpoint fetching, response parsing, and filtering against simulated HTTP servers.

Run the test suite:
```bash
make test
# or
python3 -m unittest discover -s metrics_collector/tests
```
