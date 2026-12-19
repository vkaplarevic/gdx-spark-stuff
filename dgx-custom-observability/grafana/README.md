# Grafana Visualization & Provisioned Dashboards

The visualization and analytics layer of the DGX Custom Observability stack, delivering real-time interactive monitoring for DGX GPU accelerators and host systems.

---

## 1. Summary & Role in the Observability Stack

### What This Subproject Does
Grafana provides the web-based visualization frontend for the entire platform. It renders metric graphs, heatmaps, gauges, and status panels by executing PromQL queries against Prometheus.

### How It Fits Into the Whole Project
In the DGX Custom Observability stack:
* **Turnkey Provisioning**: Automatically configures the Prometheus datasource and loads pre-built dashboards at boot—no manual UI import or setup required.
* **Unified Single Pane of Glass**: Integrates hardware accelerator metrics from `metrics-collector` (`dgx_gpu_*`) with operating system metrics from `node-exporter` (`node_*`).
* **Interactive UI**: Accessible on port `3000` (`http://<dgx-ip>:3000`) with authentication disabled (anonymous `Admin` access for local network use).
* **Automated CI/CD Validation**: Dashboards are tested against metric conventions and syntax using `scripts/check_dashboards.py` (via `make check-dashboards`).

```
+-----------------------------------------------------------------------------------+
|                                DGX Server Host                                    |
|                                                                                   |
|  +--------------------+        +---------------------+                            |
|  | metrics_collector  |        |    node_exporter    |                            |
|  |  (dgx_gpu_* stats) |        |    (node_* stats)   |                            |
|  +---------+----------+        +----------+----------+                            |
|            |                              |                                       |
|            +--------------+---------------+                                       |
|                           | (Scrapes)                                             |
|                           v                                                       |
|                +---------------------+                                            |
|                |     prometheus      |                                            |
|                |  (TSDB on port 9090)|                                            |
|                +----------+----------+                                            |
|                           |                                                       |
|                           | PromQL Queries                                        |
|                           v                                                       |
|                +---------------------+                                            |
|                |       grafana       | <--- Provisioned Datasource & Dashboards   |
|                |     (Port: 3000)    |                                            |
|                +---------------------+                                            |
+-----------------------------------------------------------------------------------+
```

---

## 2. Declarative Provisioning Architecture

Grafana uses declarative YAML files to automatically provision datasources and dashboards upon startup.

### Datasource Provisioning (`provisioning/datasources/prometheus.yaml`)
Configures Prometheus as the default data source pointing to the internal container network URL:

```yaml
apiVersion: 1

datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus
    access: proxy
    url: http://prometheus:9090
    isDefault: true
    editable: true
```

### Dashboard Provisioning (`provisioning/dashboards/dashboards.yaml`)
Configures the dashboard provider to continuously watch the provisioning folder:

```yaml
apiVersion: 1

providers:
  - name: 'DGX Dashboards'
    orgId: 1
    folder: ''
    type: file
    disableDeletion: false
    updateIntervalSeconds: 15
    allowUiUpdates: true
    options:
      path: /etc/grafana/provisioning/dashboards
```
* **Auto-Reload (Hot-Swap)**: Because `./grafana/provisioning` is bind-mounted into the container (`./grafana/provisioning:/etc/grafana/provisioning:ro` in `docker-compose.yaml`), adding, editing, or deleting `.json` dashboard files in `grafana/provisioning/dashboards/` is detected and applied automatically within 15 seconds — **no Docker image rebuild or container restart required**.
* **UI Updates Allowed**: Modifications made in the Grafana UI can be saved.

### Adding a New Dashboard (Hot-Swap)
1. Place a new `.json` dashboard file in `grafana/provisioning/dashboards/` with a unique `uid` and `title` so it does not collide with existing dashboards.
2. Optionally run `make check-dashboards` to verify JSON syntax and metric naming conventions.
3. Wait up to 15 seconds and refresh the Grafana UI — the new dashboard appears automatically.

> **Note:** Automatic hot-reload applies only to `.json` dashboard files. If you modify `provisioning/dashboards/dashboards.yaml` or `provisioning/datasources/prometheus.yaml`, apply the change by calling Grafana's provisioning reload API (`POST /api/admin/provisioning/dashboards/reload`) or running `docker compose restart grafana` (no image rebuild needed).

---

## 3. Pre-Built Dashboards

### DGX System Dashboard (`provisioning/dashboards/dgx_system_dashboard.json`)
The pre-built dashboard organizes system metrics into logical sections:

1. **GPU Telemetry (from `metrics-collector`)**:
   - **Compute Core Utilization**: Multi-GPU gauge and time-series (`dgx_gpu_utilization_ratio`).
   - **Memory Bandwidth Utilization**: Real-time memory bus load (`dgx_gpu_memory_bandwidth_utilization_ratio`).
   - **VRAM Capacity & Usage**: Memory allocated vs total available bytes (`dgx_gpu_memory_used_bytes`, `dgx_gpu_memory_total_bytes`).
   - **Thermals**: Per-GPU core temperatures in Celsius (`dgx_gpu_temperature_celsius`).
   - **Power Draw & Limits**: Instantaneous wattage vs enforced power limits (`dgx_gpu_power_usage_watts`, `dgx_gpu_power_limit_watts`).
   - **Clock Frequencies**: SM clock speed in Hertz (`dgx_gpu_sm_clock_hertz`).
   - **Energy Consumption**: Total Joules consumed (`dgx_gpu_energy_joules_total`).

2. **Host OS & Hardware Telemetry (from `node-exporter`)**:
   - **CPU Core Utilization**: Overall and per-core processor activity (`node_cpu_seconds_total`).
   - **RAM Allocation**: Used, available, and total system RAM (`node_memory_MemTotal_bytes`, `node_memory_MemAvailable_bytes`).
   - **Swap Usage**: Allocated vs free swap (`node_memory_SwapTotal_bytes`, `node_memory_SwapFree_bytes`).

3. **Observability Stack Health**:
   - **Scrape Status & Durations**: Exporter response times and success flags (`dgx_scrape_collector_success`, `dgx_scrape_collector_duration_seconds`, `up`).
   - **Build Info**: Exporter version and runtime information (`dgx_exporter_build_info`).

---

## 4. Validating Dashboards (`scripts/check_dashboards.py`)

A validation tool is located in `scripts/check_dashboards.py` to ensure dashboards maintain high quality and valid queries.

### What It Checks
* **JSON Syntax**: Parses all files in `grafana/provisioning/dashboards/*.json` for valid JSON syntax.
* **Metric Prefix Conventions**: Ensures all metric queries reference standard prefixes (`dgx_*`, `node_*`, or `up`).
* **Blocks Deprecated Metrics**: Detects and rejects legacy `system_*` prefixes.
* **Optional Live Verification**: Can connect to a live Prometheus instance to verify all queried metrics currently exist in the database.

### Running the Validation Script
```bash
# Validate dashboard JSON files locally
python scripts/check_dashboards.py

# Or via Makefile
make check-dashboards

# Validate against a live Prometheus instance
PROMETHEUS_URL=http://localhost:9090 python scripts/check_dashboards.py
```

---

## 5. Web UI Access & Operations

### Accessing Grafana
* **URL**: `http://<your-dgx-ip>:3000/` *(use the root `/` path, not `/login`)*
* **Authentication**: Disabled (anonymous `Admin` access enabled)
* **Default Home Dashboard**: Automatically opens `DGX System & GPU Telemetry` (`GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH`)

> **Note:** Authentication is removed because this Grafana instance is intended strictly for trusted local network access. Do not expose port `3000` outside your local network without re-enabling login authentication in `docker-compose.yaml`.
>
> **Troubleshooting ("Welcome to Grafana" blank login box):** Because `GF_AUTH_DISABLE_LOGIN_FORM=true` hides the login inputs on `/login`, navigating directly to `http://<your-dgx-ip>:3000/login` (or having a stale `grafana_session` cookie from before anonymous access was enabled) will show an empty *"Welcome to Grafana"* card. Make sure the container was recreated (`docker compose up -d grafana`), clear cookies for `<your-dgx-ip>` (or test in an incognito window), and navigate to `http://<your-dgx-ip>:3000/`.

### Data Persistence
Grafana persists user sessions, alerts, and runtime configuration in the `grafana_data` named Docker volume. To inspect the mount point on your host:
```bash
docker volume inspect dgx-custom-observability_grafana_data --format '{{ .Mountpoint }}'
```

### Saving Dashboard Customizations to Version Control
When you edit a dashboard via the Grafana web interface and want to commit the changes:
1. Open the dashboard settings (Gear icon).
2. Click **JSON Model** and copy the updated JSON.
3. Replace the contents of `grafana/provisioning/dashboards/dgx_system_dashboard.json`.
4. Run `make check-dashboards` to ensure naming conventions and syntax are satisfied.
