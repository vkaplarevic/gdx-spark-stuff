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

### Core Collector Class Diagram

The collector subsystem centers on `BaseCollector` (`src/core/collector.py`), which concrete collectors implement, and `DGXMetricsCollector` (`src/main.py`), which orchestrates scrapes on behalf of `prometheus_client.CollectorRegistry`.

```mermaid
classDiagram
    class Collector {
        <<prometheus_client>>
        +collect()* Iterable~Metric~
        +describe() Iterable~Metric~
    }

    class CollectorRegistry {
        <<prometheus_client>>
        +register(collector)
        +collect() Iterable~Metric~
    }

    class BaseCollector {
        <<abstract>>
        +str name
        +Dict~str, Any~ config
        +bool enabled
        +Logger logger
        +__init__(name: str, config: Dict~str, Any~ = None)
        +collect()* Iterable~Metric~
        +describe() Iterable~Metric~
        +close() None
    }

    class CollectorUnavailable {
        <<exception>>
    }

    class DGXMetricsCollector {
        +List~BaseCollector~ active_collectors
        +Lock lock
        +str version
        +__init__(active_collectors: List~BaseCollector~, lock: Lock, version: str = "0.1.0")
        +describe() Iterable~Metric~
        +collect() Iterable~Metric~
    }

    class GPUCollector {
        +collect() Iterable~Metric~
        +describe() Iterable~Metric~
        +close() None
    }

    class DiskUsageCollector {
        +collect() Iterable~Metric~
        +describe() Iterable~Metric~
        +close() None
    }

    class MetricsHandler {
        +CollectorRegistry registry
        +List~BaseCollector~ active_collectors
        +do_GET() None
        +do_HEAD() None
    }

    Collector <|-- BaseCollector : inherits
    BaseCollector <|-- GPUCollector : implements
    BaseCollector <|-- DiskUsageCollector : implements
    BaseCollector ..> CollectorUnavailable : raises on missing backend

    CollectorRegistry o-- DGXMetricsCollector : registers & scrapes
    MetricsHandler --> CollectorRegistry : serves /metrics via
    DGXMetricsCollector o-- "0..*" BaseCollector : orchestrates collect() & describe()
    DGXMetricsCollector ..> CollectorUnavailable : catches
```

> **Note on `close()` ownership**: Unlike `collect()` and `describe()`, which are invoked by `DGXMetricsCollector`, `close()` is called by `run_server()` (`src/main.py`) during graceful daemon shutdown while holding the same `collection_lock` shared with `DGXMetricsCollector`.

### `BaseCollector` Interface & Lifecycle (`src/core/collector.py`)

`BaseCollector` inherits from `prometheus_client.registry.Collector` and `abc.ABC`. It defines the contract that every telemetry collector plugin must satisfy.

#### Constructor & Instance Attributes
```python
def __init__(self, name: str, config: Dict[str, Any] = None)
```
* **`name: str`**: Unique collector identifier (matching its `@register_collector("<name>")` key). Used as the `collector` label on `dgx_scrape_collector_success` and `dgx_scrape_collector_duration_seconds`, in `/healthz`, and in log messages.
* **`config: Dict[str, Any]`**: Collector-specific configuration dictionary loaded from `config.yaml` (defaults to `{}`).
* **`enabled: bool`**: Derived from `self.config.get("enabled", True)` (also checked by `build_collectors()` before instantiation).
* **`logger: logging.Logger`**: Scoped logger initialized as `logging.getLogger(f"collector.{name}")`.
* **`CollectorUnavailable(Exception)`**: Companion exception raised when a collector's backend is legitimately absent on the host (e.g., no NVIDIA driver/GPU or no monitored disk paths), distinguishing expected unavailability from unexpected runtime bugs.

#### Method Details

##### 1. `collect(self) -> Iterable[Metric]` *(abstract, required)*
Collects live telemetry and yields `prometheus_client.core.Metric` family objects (`GaugeMetricFamily`, `CounterMetricFamily`, `InfoMetricFamily`, etc.) populated with current samples.

* **Who calls it & when**: Triggered on every `GET /metrics` HTTP scrape. `MetricsHandler` delegates to `CollectorRegistry.collect()`, which calls `DGXMetricsCollector.collect()`.
* **Thread safety**: Because `ThreadingHTTPServer` serves concurrent requests on separate threads, `DGXMetricsCollector.collect()` acquires `self.lock` (`collection_lock`) before iterating over `self.active_collectors`. This prevents concurrent scrapes from racing inside collector state (e.g., NVML calls or TTL caches) or colliding with shutdown cleanup.
* **Timing & error isolation**: `DGXMetricsCollector.collect()` wraps each `list(collector.collect())` call with `time.perf_counter()` and a `try / except` block:
  * **Success**: Extends the response with the yielded metric families and records `dgx_scrape_collector_success{collector="<name>"} = 1.0`.
  * **`CollectorUnavailable`**: Logs at `DEBUG` level (preventing log spam on hosts without that hardware/path), omits the collector's metrics, and sets `dgx_scrape_collector_success = 0.0`.
  * **Any other `Exception`**: Logs the full stack trace via `logger.exception(...)`, isolates the failure so other collectors still report, and sets `dgx_scrape_collector_success = 0.0`.
  * Always records `dgx_scrape_collector_duration_seconds{collector="<name>"}`.
* **Examples**: `GPUCollector.collect()` queries cached NVML handles (falling back to `nvidia-smi` CLI, or raising `CollectorUnavailable`); `DiskUsageCollector.collect()` returns TTL-cached directory sizes or traverses configured host paths.

##### 2. `describe(self) -> Iterable[Metric]` *(optional, defaults to `return []`)*
Yields empty `Metric` family definitions (metric name, help text, type, and label names—without sample values) declaring the static metrics a collector can produce.

* **Who calls it & when**:
  * Part of the `prometheus_client.registry.Collector` protocol. When `registry.register(DGXMetricsCollector(...))` runs at startup in `run_server()`, `CollectorRegistry` invokes `DGXMetricsCollector.describe()` to register metric names and check for naming collisions without executing a live `collect()` scrape (especially since `CollectorRegistry(auto_describe=False)` is used).
  * `DGXMetricsCollector.describe()` yields its own exporter health families (`dgx_exporter_build_info`, `dgx_scrape_collector_success`, `dgx_scrape_collector_duration_seconds`) and then forwards to every active collector via `yield from collector.describe()`.
  * Also used for metric schema introspection and unit tests.
* **Examples**: `GPUCollector.describe()` yields `dgx_gpu_info` plus every metric in `GPU_METRIC_SPECS`; `DiskUsageCollector.describe()` yields `dgx_disk_usage_bytes`.

##### 3. `close(self) -> None` *(optional, defaults to no-op `pass`)*
Releases long-lived resources held by the collector (native library handles, cached state, open descriptors) when the exporter stops. Implementations should be idempotent and safe to call even if initialization was partial.

* **Who calls it & when**: Called by `run_server()` (`src/main.py`) in its `finally:` block during graceful shutdown (`SIGTERM`, `SIGINT`, or `KeyboardInterrupt`), after `server.serve_forever()` exits and `server.server_close()` completes.
* **Concurrency & fault tolerance**: `run_server()` acquires the same `collection_lock` used by `DGXMetricsCollector.collect()` before calling `collector.close()` on each collector, ensuring no in-flight scrape is still accessing native resources (such as NVML handles) during teardown. Each `close()` call is wrapped in `try / except` so a cleanup error in one collector never blocks others from closing.
* **Examples**: `GPUCollector.close()` clears cached device handles and calls `pynvml.nvmlShutdown()`; `DiskUsageCollector.close()` clears its measurement cache and missing-target tracking state.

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
