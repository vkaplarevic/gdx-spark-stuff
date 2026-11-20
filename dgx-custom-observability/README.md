# DGX Custom Observability & Metrics Collection Stack

An observability platform tailored for a home headless DGX / GPU server, combining Prometheus, Node Exporter, Grafana, and an extensible, containerized native HTTP Prometheus metrics exporter daemon.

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
| - CPU Collector       |              | Reads /proc, /sys     |              | - prometheus:9090     |
| - RAM Collector       |              | Textfile Collector:   |              | - node-exporter:9100  |
| - GPU Collector (NVML)|              |  /textfile/*.prom <---+----+         | - metrics-collector:  |
|                       |              +-----------------------+    |         |    8000/metrics       |
| Endpoints:            |                                           |         +-----------+-----------+
| - GET /metrics        +-------------------------------------------+                     |
| - GET /healthz        |  (Batch/Spark custom .prom files)                               v
+-----------------------+                                                     +-----------------------+
                                                                              |        grafana        |
                                                                              |    (Port 3000 UI)     |
                                                                              | Provisioned datasource|
                                                                              +-----------------------+
```

---

## 2. The Metrics Collector (HTTP Daemon Exporter)

The purpose of **Metrics Collector** is to serve DGX GPU hardware metrics and custom accelerator signals to Prometheus directly over HTTP, making them seamlessly visible in Grafana. To eliminate metric duplication and adhere to Prometheus best practices ("one exporter per domain"), physical host CPU and memory metrics are collected natively by `node_exporter`.

### How the Daemon Works
- The Docker container runs a lightweight, native multi-threaded HTTP server as PID 1 on port `8000`.
- **Endpoints**:
  - `GET /metrics`: Standard Prometheus exposition format with content negotiation (OpenMetrics/text 0.0.4), gzip compression, and `?name[]=` filtering.
  - `GET /healthz`: Health check endpoint returning JSON status and active collector names.
- **Graceful Driver Context**: NVML is initialized once during startup and device handles are cached, eliminating driver init/shutdown thrashing.
- **Automatic Fallback & Warnings**: If no compatible CUDA/NVIDIA driver or GPU is available, it emits a warning log and raises `CollectorUnavailable` so the daemon continues running cleanly.
- **Graceful Shutdown**: Responds to `SIGTERM` / `SIGINT` to cleanly close server sockets and release NVML resources.

### Metric Collectors Included
1. **GPU Collector** (`src/collectors/gpu.py`):
   - Multi-GPU support (DGX Station / DGX A100 / Home server)
   - GPU metadata (`dgx_gpu_info{gpu, uuid, name, driver_version}`)
   - GPU compute core utilization ratio 0–1 (`dgx_gpu_utilization_ratio{gpu}`)
   - GPU memory bandwidth utilization ratio 0–1 (`dgx_gpu_memory_bandwidth_utilization_ratio{gpu}`)
   - VRAM total and used bytes (`dgx_gpu_memory_total_bytes{gpu}`, `dgx_gpu_memory_used_bytes{gpu}`)
   - GPU temperature in Celsius (`dgx_gpu_temperature_celsius{gpu}`)
   - GPU power draw in Watts (`dgx_gpu_power_usage_watts{gpu}`)
   - GPU enforced power limit in Watts (`dgx_gpu_power_limit_watts{gpu}`)
   - GPU total energy consumption counter in Joules (`dgx_gpu_energy_joules_total{gpu}`)
   - GPU SM clock frequency in Hertz (`dgx_gpu_sm_clock_hertz{gpu}`)
   - GPU memory clock frequency in Hertz (`dgx_gpu_memory_clock_hertz{gpu}`)
   - Dual-mode driver access: Fast NVML (`pynvml`) with fallback to `nvidia-smi` CLI
   - **Graceful Handling of N/A**: Omits samples for unsupported metrics (e.g. unified memory parts) rather than incorrectly falling back to zero.

2. **Self & Exporter Health Metrics**:
   - `dgx_scrape_collector_success{collector="gpu"}`: Collector success status (1=OK, 0=FAIL/Unavailable)
   - `dgx_scrape_collector_duration_seconds{collector="gpu"}`: Scrape execution duration in seconds
   - `dgx_exporter_build_info{version="0.1.0", python_version="..."}`: Exporter build information
   - Standard runtime metrics: `process_*` and `python_*` (GC, memory RSS, open FDs)

### Prometheus Native Exporter Engine
* **Direct Metric Exposition**: All collectors directly instantiate and yield standard `prometheus_client` metric families (`GaugeMetricFamily`, `CounterMetricFamily`).
* **Zero Abstraction Overhead**: Eliminates intermediate custom dataclasses, adapter converters, and custom string regex parsers.
* **Standard Exposition**: Subclasses library `MetricsHandler` with full support for OpenMetrics, Gzip compression, and query filtering.

---

## 3. How to Extend the Collector

The architecture maintains an extensible **Class Hierarchy for Collectors**:
* All collectors inherit from `BaseCollector` (`src/core/collector.py`).
* All collectors directly yield standard `prometheus_client` `MetricFamily` objects (e.g. `GaugeMetricFamily`, `CounterMetricFamily`).
* Metrics are automatically collected, aggregated, and serialized directly by `prometheus_client.generate_latest()`.

### Adding a New Collector (e.g., Disk or Spark)
Create a new file in `metrics_collector/src/collectors/disk.py`:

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
        disk_free = GaugeMetricFamily(
            "dgx_disk_free_bytes",
            "Free disk space in bytes.",
            labels=["mount"],
        )
        disk_free.add_metric(["/"], float(usage.free))
        yield disk_free

        disk_total = GaugeMetricFamily(
            "dgx_disk_total_bytes",
            "Total filesystem capacity in bytes.",
            labels=["mount"],
        )
        disk_total.add_metric(["/"], float(usage.total))
        yield disk_total
```

Import it in `metrics_collector/src/collectors/__init__.py`:
```python
from .disk import DiskCollector
```

Enable or configure it in `config.yaml`:
```yaml
collectors:
  disk:
    enabled: true
```

---

## 4. Emitting Prometheus Metrics from Custom Workloads

Different workloads require different metric delivery patterns:

| Workload Type | Lifecycle | Recommended Pattern | Delivery Mechanism |
| :--- | :--- | :--- | :--- |
| **Long-Running Servers** (APIs, Model Serving, Daemons, Spark Web UIs) | Permanent / Persistent | **HTTP Pull (`/metrics`)** | Server exposes port; Prometheus scrapes periodically |
| **Batch Scripts & Workflows** (Spark jobs, ETL, Model Training, Cron tasks) | Finite / Ephemeral | **Textfile Collector (`.prom`)** | Job atomically writes `.prom` file; Node Exporter scrapes |
| **Remote Ephemeral Jobs** (Multi-node clusters, Remote Workers) | Finite on Remote Node | **Prometheus Pushgateway** | Job pushes metrics via HTTP POST/PUT before exiting |

---

### Pattern 1: Long-Running Servers (HTTP `/metrics` Pull Model)

Use this pattern for services that stay running indefinitely (FastAPI/Flask apps, PyTorch/Triton inference engines, long-running consumer daemons).

#### 1. Instrumenting Your Application (Python)
Install the official Prometheus Python client:
```bash
pip install prometheus-client
```

Expose metrics over HTTP:
```python
import time
from prometheus_client import start_http_server, Counter, Gauge, Histogram

# 1. Define metrics with descriptive names and labels
REQUESTS_TOTAL = Counter(
    "api_requests_total",
    "Total HTTP requests received",
    ["method", "endpoint", "status"]
)
IN_FLIGHT_REQUESTS = Gauge(
    "api_in_flight_requests",
    "Current number of requests being processed"
)
INFERENCE_LATENCY = Histogram(
    "model_inference_latency_seconds",
    "Time spent running model inference",
    buckets=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0]
)

def handle_inference():
    IN_FLIGHT_REQUESTS.inc()
    start_time = time.time()
    try:
        # Simulate inference workload
        time.sleep(0.05)
        REQUESTS_TOTAL.labels(method="POST", endpoint="/predict", status="200").inc()
    finally:
        INFERENCE_LATENCY.observe(time.time() - start_time)
        IN_FLIGHT_REQUESTS.dec()

if __name__ == "__main__":
    # Start an HTTP server on port 8000 to expose /metrics
    start_http_server(8000)
    print("Serving Prometheus metrics at http://localhost:8000/metrics")

    while True:
        handle_inference()
        time.sleep(1)
```

#### 2. Registering in Prometheus
Add your service target to [`prometheus/prometheus.yml`](prometheus/prometheus.yml):
```yaml
scrape_configs:
  # Existing scrape jobs...
  - job_name: 'my-model-service'
    scrape_interval: 10s
    static_configs:
      - targets: ['host.docker.internal:8000']  # or 'container-name:8000'
```

---

### Pattern 2: Batch Scripts & Workflows (Node Exporter Textfile Collector)

Use this pattern for **Spark jobs, nightly ETL workflows, backup scripts, and machine learning training tasks** running locally on your DGX server. 

When a batch job terminates, its metrics must remain readable until the next run. Writing an atomic `.prom` file to Node Exporter's textfile directory ensures metrics persist and are scraped without keeping an HTTP server alive.

#### 1. Best-Practice Metric Design for Batch Jobs
Always record:
* **Last Success Timestamp** (`job_last_success_timestamp_seconds`): A Unix epoch timestamp. In Grafana or Prometheus alerting, `time() - job_last_success_timestamp_seconds > 86400` alerts you if a daily job failed to run.
* **Duration** (`job_duration_seconds`): How long the batch run took.
* **Status** (`job_status`): `1` for success, `0` for failure.
* **Processed Quantities** (`job_records_processed_total`): Counts of rows, partitions, or samples handled.

#### 2. Production Python Batch Script Example
```python
import os
import tempfile
import time

def export_batch_metrics(prom_file_path: str, metrics: dict):
    """
    Atomically write metrics in Prometheus format with 0644 permissions.
    """
    target_dir = os.path.dirname(prom_file_path)
    if target_dir:
        os.makedirs(target_dir, mode=0o755, exist_ok=True)

    lines = [
        "# HELP spark_job_last_success_timestamp_seconds Epoch timestamp of last successful run",
        "# TYPE spark_job_last_success_timestamp_seconds gauge",
        f"spark_job_last_success_timestamp_seconds{{job=\"{metrics['job_name']}\"}} {metrics['last_success_ts']}",
        
        "# HELP spark_job_duration_seconds Execution duration of the batch job in seconds",
        "# TYPE spark_job_duration_seconds gauge",
        f"spark_job_duration_seconds{{job=\"{metrics['job_name']}\"}} {metrics['duration_sec']:.2f}",
        
        "# HELP spark_job_records_processed_total Total records processed in this run",
        "# TYPE spark_job_records_processed_total counter",
        f"spark_job_records_processed_total{{job=\"{metrics['job_name']}\"}} {metrics['records_processed']}",
        
        "# HELP spark_job_status Status of the batch job (1=success, 0=failure)",
        "# TYPE spark_job_status gauge",
        f"spark_job_status{{job=\"{metrics['job_name']}\"}} {1 if metrics['success'] else 0}",
    ]
    content = "\n".join(lines) + "\n"

    # Atomic write pattern: write to tmp file -> chmod 0644 -> atomic replace
    tmp_fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix="batch_", suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_path, 0o644)  # Ensure 'nobody' in node-exporter can read it
        os.replace(tmp_path, prom_file_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

# Example Spark / Batch Job Workflow:
if __name__ == "__main__":
    job_name = "daily_customer_etl"
    output_prom = "/var/lib/node_exporter/textfile/spark_daily_etl.prom"
    start_time = time.time()
    success = False
    records_count = 0

    try:
        print("Running batch job...")
        # Your Spark processing logic here
        time.sleep(2.5)  # Simulate batch workload
        records_count = 150000
        success = True
    finally:
        duration = time.time() - start_time
        export_batch_metrics(
            output_prom,
            {
                "job_name": job_name,
                "last_success_ts": int(time.time()) if success else 0,
                "duration_sec": duration,
                "records_processed": records_count,
                "success": success,
            }
        )
        print(f"Metrics saved to {output_prom}")
```

#### 3. Containerized Sharing via Docker Volume
In your workflow's `docker-compose.yaml` or `docker run`, mount the shared `textfile_metrics` volume:
```yaml
services:
  spark-job:
    image: my-spark-app:latest
    volumes:
      - textfile_metrics:/var/lib/node_exporter/textfile
```
Node Exporter immediately scrapes `spark_daily_etl.prom` and exposes the metrics to Prometheus.

---

### Pattern 3: Remote / Distributed Workflows (Prometheus Pushgateway)

Use this pattern when workflows run on **remote worker nodes, Kubernetes pods, or Spark clusters** that do not share a local filesystem volume with Node Exporter.

1. **Add Pushgateway to `docker-compose.yaml`**:
   ```yaml
   pushgateway:
     image: prom/pushgateway:latest
     container_name: pushgateway
     restart: unless-stopped
     ports:
       - "9091:9091"
   ```
2. **Add Pushgateway to `prometheus/prometheus.yml`**:
   ```yaml
     - job_name: 'pushgateway'
       honor_labels: true
       static_configs:
         - targets: ['pushgateway:9091']
   ```
3. **Pushing from Any Remote Python Script**:
   ```python
   from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

   registry = CollectorRegistry()
   g = Gauge('batch_job_duration_seconds', 'Duration of remote job', registry=registry)
   g.set(45.2)

   # Pushes directly to the DGX server over HTTP
   push_to_gateway('http://<dgx-server-ip>:9091', job='spark_remote_job', registry=registry)
   ```

---

## 5. Deployment on a Server

### Prerequisites
1. Docker & Docker Compose (`docker compose version >= 2.0`)
2. NVIDIA Container Toolkit installed on the DGX host (`nvidia-ctk runtime configure --runtime=docker`)

### Quickstart with Makefile
```bash
# Build the metrics collector Docker image
make build

# Start the full observability stack (Prometheus, Node Exporter, Grafana, Collector)
make up

# Follow live logs from the metrics collector HTTP server container
make logs

# Stop the stack
make down
```

### Starting the Stack Directly via Docker Compose

### CDI / GPU Automatic Fallback
If Docker daemon reports `failed to discover GPU vendor from CDI: no known GPU vendor found` or if the NVIDIA container toolkit is missing:
- `make run` and `make up` (powered by `run_docker.sh`) automatically detect this condition, print a prominent warning, and launch without `--gpus all` / GPU reservations.
- The metrics collector continues gathering CPU and memory metrics without interruption.

### Accessing the Web Interfaces
- **Grafana UI**: `http://<your-dgx-ip>:3000` (User: `admin` / Password: `admin`)
  - Prometheus datasource is pre-configured automatically!
- **Prometheus TSDB**: `http://<your-dgx-ip>:9090`
- **Node Exporter**: `http://<your-dgx-ip>:9100/metrics`
- **DGX Custom Metrics Exporter**: `http://<your-dgx-ip>:8000/metrics` (Health check: `http://<your-dgx-ip>:8000/healthz`)

### Inspecting Exporter Endpoints (CLI)
A CLI tool is available in `scripts/check_endpoints.py` to inspect and pretty-print `/healthz` and `/metrics`:
```bash
# Query default localhost:8000 (both endpoints)
python scripts/check_endpoints.py
# or via Makefile
make check-endpoints

# Query remote host or custom port
python scripts/check_endpoints.py --host 192.168.1.50 --port 8000
python scripts/check_endpoints.py http://remote-node:8000

# Query only health check or only metrics with pattern filter
python scripts/check_endpoints.py --healthz
python scripts/check_endpoints.py --metrics -f dgx_gpu
```

### Running Unit Tests Locally
```bash
python3 -m unittest discover -s metrics_collector/tests
```

---

## 6. Prometheus Operations & Data Storage

### Configuration Lifecycle: How Metrics Are Registered

You **never need to rebuild the Prometheus Docker image** to add, modify, or register metrics. The stack supports two dynamic registration models:

#### 1. Zero-Friction Automatic Discovery (Batch & Textfile Metrics)
* When writing metrics via the **Textfile Collector** (`.prom` files written by Spark scripts, ETL pipelines, or custom batch workloads), no reloads or restarts are necessary.
* Node Exporter continuously scans the shared volume, and Prometheus immediately ingests any new or updated metrics on the very next 15-second scrape cycle.

#### 2. Live Configuration Updates (Adding HTTP Scrape Targets)
* [`prometheus/prometheus.yml`](prometheus/prometheus.yml) is mounted directly from your host into the container (`./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro`).
* When adding a new HTTP target (e.g. an API or model server) to `prometheus.yml`, you can apply changes without downtime:
  * **Zero-Downtime Hot Reload** (Prometheus lifecycle API is enabled by default):
    ```bash
    curl -X POST http://localhost:9090/-/reload
    ```
  * **Container Restart**:
    ```bash
    docker compose restart prometheus
    ```

---

### On-Disk Metric Storage (TSDB Architecture)

Prometheus writes all metrics to a high-performance, append-only Time Series Database (TSDB).

#### Default Host Filesystem Location
In the default Docker Compose configuration, metric data is persisted in a named volume (`prometheus_data`). On standard Linux systems, the physical files reside on the host filesystem at:

```text
/var/lib/docker/volumes/dgx-custom-observability_prometheus_data/_data/
```

> **Verify Path**: You can inspect the exact physical mount point on your machine at any time:
> ```bash
> docker volume inspect dgx-custom-observability_prometheus_data --format '{{ .Mountpoint }}'
> ```

#### TSDB Directory Layout
Inside this storage path (mounted as `/prometheus` inside the container), Prometheus organizes data into self-contained 2-hour blocks:

```text
/var/lib/docker/volumes/dgx-custom-observability_prometheus_data/_data/
├── wal/             # Write-Ahead Log (crash recovery and in-flight writes)
├── chunks_head/     # Active in-memory time-series chunks
├── 01J8.../         # Compacted 2-hour immutable historical block
│   ├── meta.json    # Block metadata and statistics
│   ├── index        # Inverted index for lightning-fast label queries
│   └── chunks/      # Compressed metric sample data
└── lock             # TSDB exclusive process lock
```

#### Storing Metrics on a Dedicated NVMe / Drive
If your DGX server has a dedicated high-speed NVMe or large storage array (e.g. `/mnt/nvme/prometheus_data`), you can store metrics directly on that drive by switching from a named volume to a host bind mount in [`docker-compose.yaml`](docker-compose.yaml):

```yaml
services:
  prometheus:
    image: prom/prometheus:latest
    volumes:
      - ./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro
      - /mnt/nvme/prometheus_data:/prometheus   # Host bind mount
```
Ensure the target directory on your host is writable by user `nobody` (`chown -R 65534:65534 /mnt/nvme/prometheus_data`).
