# DGX Metrics Collector (HTTP Exporter Daemon)

A lightweight, native HTTP Prometheus metrics exporter daemon written in Python for headless DGX servers and GPU-accelerated machines.

---

## 1. Summary & Role in the Observability Stack

### What This Subproject Does
The **Metrics Collector** collects DGX GPU accelerator hardware metrics (compute core utilization, memory bandwidth, VRAM allocation, thermals, power draw, clock frequencies, and energy consumption) directly via the NVIDIA Management Library (`NVML` / `pynvml`), with fallback to `nvidia-smi` CLI. It exposes these metrics along with exporter health status over a native HTTP server in standard Prometheus exposition format.

### How It Fits Into the Whole Project
In the DGX Custom Observability stack:
* **Separation of Concerns**: To adhere to Prometheus's core architectural principle ("one exporter per domain"), physical host CPU, memory, and filesystem metrics are collected by `node_exporter` (port 9100). The `metrics_collector` specializes exclusively in GPU hardware telemetry and custom accelerator signals on port 8000.
* **Metric Ingestion**: Scraped every 15 seconds by the central Prometheus TSDB (`job_name: 'metrics-collector'`).
* **Visualization**: Directly feeds the panels of the pre-provisioned Grafana DGX System Dashboard (`grafana/provisioning/dashboards/dgx_system_dashboard.json`).
* **Validation**: Verified and debugged using CLI tools (`scripts/check_endpoints.py`) and a comprehensive unit test suite (`metrics_collector/tests/`).

```
+-----------------------------------------------------------------------------------+
|                                DGX Server Host                                    |
|                                                                                   |
|  +--------------------+        Scraped every 15s         +---------------------+  |
|  | metrics_collector  | -------------------------------> |     prometheus      |  |
|  |  (Port: 8000)      |   http://metrics-collector:8000  |     (Port: 9090)    |  |
|  |  - /metrics        |                 /metrics         +----------+----------+  |
|  |  - /healthz        |                                             |             |
|  +--------------------+                                             v             |
|                                                          +---------------------+  |
|                                                          |       grafana       |  |
|                                                          |     (Port: 3000)    |  |
|                                                          +---------------------+  |
+-----------------------------------------------------------------------------------+
```

---

## 2. Exporter Architecture & Endpoints

### How the Daemon Works
* **Native HTTP Server**: Runs as PID 1 inside the container using Python's standard library `ThreadingHTTPServer`.
* **Zero Abstraction Overhead**: Directly instantiates and yields standard `prometheus_client` metric families (`GaugeMetricFamily`, `CounterMetricFamily`), avoiding custom dataclasses or intermediate parsers.
* **Graceful Driver Initialization**: NVML is initialized once during startup and device handles are cached, eliminating driver init/shutdown thrashing on every scrape.
* **Graceful Fallback & Headless Operation**: If no compatible NVIDIA driver or GPU is detected (e.g. during local testing or non-GPU development nodes), it logs a warning and raises `CollectorUnavailable` so the daemon continues running cleanly.
* **Graceful Shutdown**: Handles `SIGTERM` and `SIGINT` to gracefully drain active requests, close sockets, and shut down NVML.

### HTTP Endpoints
| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/metrics` | `GET` | Standard Prometheus exposition format. Supports content negotiation (OpenMetrics / Prometheus text 0.0.4), Gzip compression, and selective metric filtering via `?name[]=<metric_name>`. |
| `/healthz` | `GET` | Health check returning a JSON payload with overall status (`healthy` / `degraded`), uptime, and active collector registrations. |

---

## 3. Exported Metrics Reference

### GPU Hardware Metrics (`src/collectors/gpu.py`)
All GPU metrics include the `gpu` index label (e.g., `gpu="0"`).

| Metric Name | Type | Description |
| :--- | :--- | :--- |
| `dgx_gpu_info` | Gauge | Metadata labels: `gpu`, `uuid`, `name`, `driver_version`. Always set to `1.0`. |
| `dgx_gpu_utilization_ratio` | Gauge | GPU compute core utilization ratio between `0.0` and `1.0`. |
| `dgx_gpu_memory_bandwidth_utilization_ratio` | Gauge | Memory controller bandwidth utilization ratio between `0.0` and `1.0`. |
| `dgx_gpu_memory_total_bytes` | Gauge | Total installed GPU VRAM capacity in bytes. |
| `dgx_gpu_memory_used_bytes` | Gauge | Current allocated GPU VRAM in bytes. |
| `dgx_gpu_temperature_celsius` | Gauge | GPU core temperature in degrees Celsius. |
| `dgx_gpu_power_usage_watts` | Gauge | Instantaneous GPU power consumption in Watts. |
| `dgx_gpu_power_limit_watts` | Gauge | Enforced GPU power cap in Watts. |
| `dgx_gpu_energy_joules_total` | Counter | Monotonically increasing total energy consumed by the GPU in Joules. |
| `dgx_gpu_sm_clock_hertz` | Gauge | Streaming Multiprocessor (SM) clock frequency in Hertz. |
| `dgx_gpu_memory_clock_hertz` | Gauge | Memory controller clock frequency in Hertz. |

> **Graceful Handling of N/A**: Metrics not supported by the underlying hardware (e.g. unified memory parts or older architectures) omit samples rather than incorrectly falling back to zero.

### Exporter & Scrape Health Metrics
| Metric Name | Type | Description |
| :--- | :--- | :--- |
| `dgx_scrape_collector_success` | Gauge | Success status per collector (`collector="gpu"`): `1` for success, `0` for error or unavailable. |
| `dgx_scrape_collector_duration_seconds` | Gauge | Scrape execution latency per collector in seconds. |
| `dgx_exporter_build_info` | Gauge | Exporter version metadata (`version="0.1.0"`, `python_version="..."`). |
| `process_*` & `python_*` | Various | Standard process runtime metrics (CPU seconds, memory RSS, open file descriptors, garbage collection statistics). |

---

## 4. Configuration (`config.yaml`)

Configuration is managed via `config.yaml` and can be bind-mounted into the Docker container without rebuilding the image:

```yaml
server:
  host: "0.0.0.0"
  port: 8000
  log_level: "INFO"

collectors:
  gpu:
    enabled: true
    scrape_timeout_seconds: 5.0
```

---

## 5. How to Extend the Collector

The collector uses a modular registry pattern:
1. All collectors inherit from `BaseCollector` (`src/core/collector.py`).
2. Collectors register using `@register_collector("<name>")`.
3. Collectors yield standard `prometheus_client.core.Metric` families (`GaugeMetricFamily`, `CounterMetricFamily`).

### Example: Adding a Disk Space Collector
Create `metrics_collector/src/collectors/disk.py`:

```python
import psutil
from typing import Iterable
from prometheus_client.core import GaugeMetricFamily, Metric
from ..core.collector import BaseCollector
from ..core.registry import register_collector

@register_collector("disk")
class DiskCollector(BaseCollector):
    def describe(self) -> Iterable[Metric]:
        yield GaugeMetricFamily("dgx_disk_free_bytes", "Free disk space in bytes.", labels=["mount"])
        yield GaugeMetricFamily("dgx_disk_total_bytes", "Total filesystem capacity in bytes.", labels=["mount"])

    def collect(self) -> Iterable[Metric]:
        usage = psutil.disk_usage("/")
        disk_free = GaugeMetricFamily("dgx_disk_free_bytes", "Free disk space in bytes.", labels=["mount"])
        disk_free.add_metric(["/"], float(usage.free))
        yield disk_free

        disk_total = GaugeMetricFamily("dgx_disk_total_bytes", "Total filesystem capacity in bytes.", labels=["mount"])
        disk_total.add_metric(["/"], float(usage.total))
        yield disk_total
```

Register the collector in `metrics_collector/src/collectors/__init__.py`:
```python
from .disk import DiskCollector
```

Enable it in `config.yaml`:
```yaml
collectors:
  gpu:
    enabled: true
  disk:
    enabled: true
```

---

## 6. Inspecting Exporter Endpoints (CLI)

The repository provides a dedicated diagnostic script in `scripts/check_endpoints.py` to inspect and pretty-print the `/healthz` and `/metrics` endpoints.

### Usage Examples
```bash
# Query default localhost:8000 (displays health status and all metrics)
python scripts/check_endpoints.py

# Or via project Makefile
make check-endpoints

# Inspect endpoints on a remote DGX server
python scripts/check_endpoints.py --host 192.168.1.50 --port 8000
python scripts/check_endpoints.py http://dgx-server:8000

# Query only /healthz
python scripts/check_endpoints.py --healthz

# Query /metrics filtered by pattern (e.g. only GPU metrics)
python scripts/check_endpoints.py --metrics -f dgx_gpu
```

---

## 7. Running Unit Tests

Unit tests verify collector registration, Prometheus metric format compliance, graceful degradation, and the endpoint inspection script:

```bash
# Run unit tests locally
python3 -m unittest discover -s metrics_collector/tests

# Or via Makefile
make test
```

---

## 8. Building & Running

### Build Docker Image
```bash
# Using Makefile
make build

# Or directly with Docker
docker build -t dgx-metrics-collector:latest -f metrics_collector/Dockerfile metrics_collector
```

### Standalone Run
```bash
# Run standalone container with GPU access
docker run --rm -p 8000:8000 --gpus all dgx-metrics-collector:latest

# Or using the fallback runner script
./run_docker.sh run
```
