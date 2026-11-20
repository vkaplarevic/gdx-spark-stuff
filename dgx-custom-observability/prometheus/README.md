# Prometheus TSDB & Metric Ingestion

The central Time Series Database (TSDB) and metrics aggregation engine for the DGX Custom Observability stack.

---

## 1. Summary & Role in the Observability Stack

### What This Subproject Does
Prometheus acts as the central storage and query backbone of the monitoring stack. It operates on a **pull-based architecture**, periodically querying HTTP endpoints exposed by target exporters, indexing time-stamped metric samples, evaluating alert conditions, and executing PromQL queries.

### How It Fits Into the Whole Project
In the DGX Custom Observability stack:
* **Aggregation Hub**: Prometheus pulls metrics every 15 seconds from:
  1. `metrics-collector:8000`: GPU accelerator metrics (`dgx_gpu_*`).
  2. `node-exporter:9100`: Host kernel/OS metrics (`node_*`) and Spark/batch workload metrics from the textfile collector.
  3. `localhost:9090`: Prometheus internal health and scrape performance metrics.
* **Storage**: Ingests high-frequency metrics into an append-only, compressed on-disk TSDB persisted in the `prometheus_data` Docker volume.
* **Visualization Layer**: Serves as the primary data source for Grafana (`http://prometheus:9090`), powering real-time system and GPU dashboards.
* **Dynamic Integration**: Ingests custom metrics from user jobs (Spark batch runs, Python scripts, ML model servers) with zero required Docker container rebuilds.

```
                                  +-----------------------+
                                  |      Prometheus       |
                                  |     (Port: 9090)      |
                                  +-----------+-----------+
                                              |
                     +------------------------+------------------------+
                     | Scrapes (every 15s)    | Scrapes (every 15s)    | Scrapes
                     v                        v                        v
          +-----------------------+  +-----------------------+  +---------------+
          |   metrics-collector   |  |     node-exporter     |  |  prometheus   |
          |      (Port: 8000)     |  |      (Port: 9100)     |  |  (Self: 9090) |
          +-----------------------+  +-----------+-----------+  +---------------+
                                                 ^
                                                 | Reads *.prom
                                     +-----------+-----------+
                                     |   textfile_metrics    |
                                     |  (Spark / Batch Jobs) |
                                     +-----------------------+
```

---

## 2. Scrape Configuration (`prometheus.yml`)

The configuration file at `prometheus/prometheus.yml` defines the scrape rules:

```yaml
global:
  scrape_interval: 15s

scrape_configs:
  - job_name: 'prometheus'
    static_configs:
      - targets: ['localhost:9090']

  - job_name: 'node-exporter'
    static_configs:
      - targets: ['node-exporter:9100']
        labels: { host: 'dgx-spark' }

  - job_name: 'metrics-collector'
    scrape_timeout: 10s
    static_configs:
      - targets: ['metrics-collector:8000']
        labels: { host: 'dgx-spark' }
```

### Adding New Scrape Targets
Add new scrape jobs directly to `prometheus.yml`. Because the file is bind-mounted (`./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro`), changes can be reloaded without downtime.

---

## 3. Emitting Prometheus Metrics from Custom Workloads

Different workloads require different metric delivery patterns:

| Workload Type | Lifecycle | Recommended Pattern | Delivery Mechanism |
| :--- | :--- | :--- | :--- |
| **Long-Running Servers** (APIs, Model Serving, Daemons, Spark Web UIs) | Permanent / Persistent | **HTTP Pull (`/metrics`)** | Server exposes port; Prometheus scrapes periodically |
| **Batch Scripts & Workflows** (Spark jobs, ETL, Model Training, Cron tasks) | Finite / Ephemeral | **Textfile Collector (`.prom`)** | Job atomically writes `.prom` file; Node Exporter scrapes |
| **Remote Ephemeral Jobs** (Multi-node clusters, Remote Workers) | Finite on Remote Node | **Prometheus Pushgateway** | Job pushes metrics via HTTP POST/PUT before exiting |

---

### Pattern 1: Long-Running Servers (HTTP `/metrics` Pull Model)

Use this pattern for persistent services (FastAPI/Flask apps, PyTorch/Triton inference engines, long-running consumer daemons).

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
    start_http_server(8000)
    print("Serving Prometheus metrics at http://localhost:8000/metrics")

    while True:
        handle_inference()
        time.sleep(1)
```

#### 2. Registering in Prometheus
Add your service target to `prometheus/prometheus.yml`:
```yaml
scrape_configs:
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

if __name__ == "__main__":
    job_name = "daily_customer_etl"
    output_prom = "/var/lib/node_exporter/textfile/spark_daily_etl.prom"
    start_time = time.time()
    success = False
    records_count = 0

    try:
        print("Running batch job...")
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
In your batch workflow's `docker-compose.yaml` or container execution, mount the shared `textfile_metrics` volume:
```yaml
services:
  spark-job:
    image: my-spark-app:latest
    volumes:
      - textfile_metrics:/var/lib/node_exporter/textfile
```
Node Exporter scans this path automatically and exposes the metrics at `http://node-exporter:9100/metrics`.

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
3. **Pushing from Remote Python Script**:
   ```python
   from prometheus_client import CollectorRegistry, Gauge, push_to_gateway

   registry = CollectorRegistry()
   g = Gauge('batch_job_duration_seconds', 'Duration of remote job', registry=registry)
   g.set(45.2)

   push_to_gateway('http://<dgx-server-ip>:9091', job='spark_remote_job', registry=registry)
   ```

---

## 4. Configuration Lifecycle & Hot Reloading

You **never need to rebuild the Prometheus Docker image** to add, modify, or register metrics:

### Zero-Friction Automatic Discovery (Batch & Textfile Metrics)
* When writing `.prom` files via the Textfile Collector, Node Exporter scans the volume continuously and Prometheus immediately ingests any new or updated metrics on the next scrape cycle (within 15 seconds).

### Live Configuration Updates (Adding HTTP Scrape Targets)
* When adding a new HTTP target to `prometheus.yml`, apply changes with zero downtime using the lifecycle API:
  ```bash
  curl -X POST http://localhost:9090/-/reload
  ```
* Or restart the container:
  ```bash
  docker compose restart prometheus
  ```

---

## 5. On-Disk Metric Storage (TSDB Architecture)

Prometheus writes all metrics to a high-performance, append-only Time Series Database (TSDB).

### Default Host Filesystem Location
In Docker Compose, metric data is persisted in a named volume (`prometheus_data`). The physical files reside on the host filesystem at:
```text
/var/lib/docker/volumes/dgx-custom-observability_prometheus_data/_data/
```

Verify the path:
```bash
docker volume inspect dgx-custom-observability_prometheus_data --format '{{ .Mountpoint }}'
```

### TSDB Directory Layout
Mounted inside the container as `/prometheus`:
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

### Storing Metrics on a Dedicated NVMe / Drive
To store metrics on a high-speed NVMe or large storage array (e.g. `/mnt/nvme/prometheus_data`), switch from the named volume to a host bind mount in `docker-compose.yaml`:

```yaml
services:
  prometheus:
    image: prom/prometheus:latest
    volumes:
      - ./prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro
      - /mnt/nvme/prometheus_data:/prometheus   # Host bind mount
```
Ensure the target directory is writable by user `nobody` (`chown -R 65534:65534 /mnt/nvme/prometheus_data`).
