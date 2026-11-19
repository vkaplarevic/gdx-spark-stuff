# Metrics Collector: Prometheus Idiomaticity Review

Scope: `metrics_collector/` (`src/main.py`, `src/core/*`, `src/collectors/*`, `tests/`, `config.yaml`, `Dockerfile`) plus how it plugs into `prometheus/prometheus.yml`, `docker-compose*.yaml` and the Grafana dashboards.
Reviewed against: prometheus_client 0.26.0, psutil 5.9.8, the 20 unit tests (all pass), and a live `/metrics` dump.

---

## 1. What is already good

| Area | Why it's correct |
|---|---|
| Custom `Collector` + `*MetricFamily` objects built on each scrape | This is the documented pattern for exporters that proxy another system (psutil/NVML). Unlike module-level `Gauge`s, it never leaves stale series behind. |
| `CollectorRegistry(auto_describe=False)` | Avoids an extra `collect()` call at registration time. |
| Partial results when one collector fails | Same as node_exporter: one broken subsystem doesn't take down the whole scrape. |
| No client-side timestamps | Correct. Prometheus sets the scrape timestamp. |
| Base units in most names (`_bytes`, `_celsius`, `_watts`, `_seconds`) | MiB→bytes and mW→W conversions are done in the exporter. |
| NVML first, `nvidia-smi` as fallback, handles cached | Keeps scrapes cheap. |
| Pull model over HTTP and a Prometheus scrape job | The right model for a long-running daemon. |

---

## 2. Findings (ordered by impact)

### P1. CPU utilization is a sampled gauge, not a counter
`cpu.py` calls `psutil.cpu_percent(interval=None)`, which returns usage *since the previous call in this process*. Because of that:
- the sampling window depends on whoever scraped last (Prometheus, a `curl`, a second Prometheus replica, the healthcheck), so the value means something different from one scrape to the next;
- psutil state is global, so creating a collector "primes" it and two instances interfere with each other;
- the first scrape after startup is meaningless (`0.0` in the live dump);
- spikes between scrapes are averaged out, and `rate()`/`irate()` can't be used.

**Idiomatic fix:** export the monotonic counters and let PromQL compute the rate:

```python
from prometheus_client.core import CounterMetricFamily

def collect(self):
    fam = CounterMetricFamily(
        "dgx_cpu_seconds_total",          # family name WITHOUT _total is also accepted
        "Seconds the CPUs spent in each mode.",
        labels=["cpu", "mode"],
    )
    for cpu_idx, times in enumerate(psutil.cpu_times(percpu=True)):
        for mode, value in times._asdict().items():
            fam.add_metric([str(cpu_idx), mode], value)
    yield fam
```

PromQL: `1 - avg(rate(dgx_cpu_seconds_total{mode="idle"}[1m]))` for overall utilization, and `... by (cpu)` per core.
This removes `sample_interval_sec`, `per_cpu`, the priming in `__init__`, and most of the reason for the global lock (see P6).

### P2. CPU, memory, swap, load and core counts duplicate node_exporter
The same compose stack already runs node_exporter, which exposes `node_cpu_seconds_total`, `node_memory_MemTotal_bytes`/`MemAvailable_bytes`, `node_memory_SwapTotal_bytes`, `node_load1/5/15`, etc. Exporting the same signals twice under different names is an anti-pattern ("one exporter per thing"). It doubles the series, and dashboards end up depending on two sources of truth.

**Recommendation:** keep this exporter focused on what node_exporter can't do (GPU / NVML and DGX-specific signals). Either:
- **A (recommended, chosen):** set `cpu.enabled: false` and `memory.enabled: false` by default and point the Grafana panels at `node_*` metrics (see section 5), or
- **B:** keep them for standalone (no node_exporter) use, but apply P1/P3/P4 so they follow the same conventions as node_exporter.

> Side note: in `docker-compose.yaml`, `/proc:/host/proc:ro` is mounted into `metrics-collector`, but psutil still reads `/proc`. With `pid: host` that still shows host-wide data, so the mount is dead weight. Either remove it or set `psutil.PROCFS_PATH = "/host/proc"`.

### P3. Percentages and derived values should be ratios or left to PromQL
The Prometheus naming guide says to use base units, and for utilization that means a `0–1` ratio, not a percentage. It also says not to export values that can be computed from other series.

| Current | Problem | Suggestion |
|---|---|---|
| `system_cpu_utilization_percent{mode="all"}` | percent; constant label `mode="all"` adds nothing | drop it and use `rate(dgx_cpu_seconds_total)` (P1) |
| `system_cpu_core_utilization_percent{core}` | percent, sampled | drop it (P1); label is `cpu` in node_exporter |
| `system_memory_utilization_percent` | derivable | drop it: `1 - available / total` |
| `system_swap_utilization_percent` | derivable | drop it: `used / total` |
| `system_gpu_vram_utilization_percent` | derivable | drop it: `used / total` |
| `system_gpu_vram_free_bytes` | derivable (`total - used`) on discrete GPUs | optional, fine to keep |
| `system_gpu_utilization_percent` | NVML reports a 0–100 sampled value | `dgx_gpu_utilization_ratio` (value / 100) |
| `system_gpu_memory_utilization_percent` | same | `dgx_gpu_memory_bandwidth_utilization_ratio` (value / 100). The current name is easy to confuse with VRAM capacity |
| `system_cpu_count{type="logical"/"physical"}` | OK; node_exporter users derive it with `count(node_cpu_seconds_total{mode="idle"})` | keep (only if B) |

### P4. Namespace and self-metrics naming
- `system_` is a generic prefix that says nothing about which exporter produced the series, and it is easy to confuse with node_exporter's domain. Use one application namespace for everything, e.g. `dgx_`.
- The self-metrics don't share a prefix (`system_collector_up` vs `metrics_collector_scrape_duration_seconds`), and there is only one duration for the whole scrape. Use node_exporter's well-known shape instead:

```text
dgx_scrape_collector_success{collector="gpu"}            1
dgx_scrape_collector_duration_seconds{collector="gpu"}   0.0042
```

Prometheus already records the total scrape time itself as `scrape_duration_seconds{job="metrics-collector"}`, so the global gauge isn't needed.
- Add a build info metric: `dgx_exporter_build_info{version="0.1.0", python_version="3.12"} 1` (use `InfoMetricFamily` or a gauge set to 1).

### P5. Use the `*_info` pattern for GPU metadata instead of putting `gpu_name` on every series
Today every GPU series carries `gpu_name` (and soon probably driver/UUID). Idiomatic version:

```text
dgx_gpu_info{gpu="0", uuid="GPU-…", name="NVIDIA GB10", driver_version="580.95"} 1
dgx_gpu_temperature_celsius{gpu="0"} 47
```

Join in PromQL when needed: `dgx_gpu_temperature_celsius * on(gpu) group_left(name) dgx_gpu_info`.
Consider `uuid` as the identity label too (DCGM exporter does this). Indexes can change across reboots or driver reorders; UUIDs don't.

### P6. Don't fall back to `0` for unknown values; skip the sample
In `_collect_via_cli`, `safe_float("[N/A]")` returns `0.0`. A GPU with `power.draw = [Not Supported]` then reports **0 W**, and with `memory.total = [N/A]` it reports **0 bytes VRAM** (this happens on unified-memory parts such as the DGX Spark GB10; check what `nvidia-smi` prints on the target box). In Prometheus, "unknown" means *no sample*, not zero. The NVML path already does the right thing by skipping on exception, so make the CLI path match:

```python
def _parse(v: str) -> float | None:
    try:
        return float(v)
    except ValueError:
        return None   # caller skips add_metric
```

The same applies to NVML `NVMLError_NotSupported`: skip it and log once at DEBUG, not on every scrape.

### P7. Hand-rolled HTTP handler loses standard exposition features
`MetricsHandler` re-implements `/metrics` on top of `generate_latest()`. Compared with `prometheus_client.exposition.MetricsHandler` / `make_wsgi_app`, it is missing:
- **content negotiation**: Prometheus sends `Accept: application/openmetrics-text…`; the library picks the encoder with `choose_encoder()`, but this handler always sends text 0.0.4;
- **gzip** when `Accept-Encoding: gzip` (Prometheus always sends it);
- **`?name[]=` filtering** through `restricted_registry`.

It also contains about 100 lines of path routing, plus the class attributes and `server` attributes duplicated, which tests have to monkey-patch.

**Idiomatic fix:** subclass the library handler and only add the extra routes:

```python
from prometheus_client.exposition import MetricsHandler as PromMetricsHandler

def make_handler(registry, active_collectors):
    Base = PromMetricsHandler.factory(registry)

    class Handler(Base):
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path == "/metrics":
                return super().do_GET()          # negotiation + gzip + name[] filter
            if path == "/healthz":
                return self._json(200, {"status": "ok",
                                        "collectors": [c.name for c in active_collectors]})
            self.send_error(404)

        def log_message(self, fmt, *args):
            logger.debug("%s %s", self.address_string(), fmt % args)

    return Handler

server = ThreadingHTTPServer((host, port), make_handler(registry, active_collectors))
```

(If you don't need `/healthz` on the same port, `prometheus_client.start_http_server(port, addr, registry)` is enough on its own.)

### P8. Simplify the orchestrator: drop the cache, the lock timeout and the special case for GPU
`DGXMetricsCollector.collect` currently:
- caches results for `cache_ttl_sec`. Prometheus best practice is to collect fresh on every scrape. With a 15 s scrape interval the 1 s cache almost never hits, and when it does it also replays the old self-metrics;
- raises `TimeoutError` → custom 503. If collection hangs for 10 s, Prometheus's own `scrape_timeout` (10 s by default) reports `up == 0` anyway;
- hard-codes `if collector.name == "gpu" and not fams: up = 0`, which leaks a collector-specific rule into generic code.

Suggested shape (node_exporter-style):

```python
class CollectorUnavailable(Exception):
    """Raised by a collector when its backend is absent (e.g. no GPU)."""

class ExporterCollector(Collector):           # prometheus_client.registry.Collector
    def __init__(self, collectors, lock):
        self._collectors, self._lock = collectors, lock

    def collect(self) -> Iterable[Metric]:
        success = GaugeMetricFamily("dgx_scrape_collector_success",
                                    "Whether a collector succeeded.", labels=["collector"])
        duration = GaugeMetricFamily("dgx_scrape_collector_duration_seconds",
                                     "Duration of a collector scrape.", labels=["collector"])
        with self._lock:                      # only protects against close() during shutdown
            for c in self._collectors:
                start = time.perf_counter()
                try:
                    yield from list(c.collect())
                    ok = 1
                except CollectorUnavailable:
                    ok = 0
                except Exception:
                    logger.exception("collector %s failed", c.name)
                    ok = 0
                success.add_metric([c.name], ok)
                duration.add_metric([c.name], time.perf_counter() - start)
        yield success
        yield duration
```

After P1, nothing needs serializing except NVML shutdown, and NVML itself is thread-safe. A plain `with lock:` is enough, and `cache_ttl_sec` can be removed from the config.

### P9. Base class and typing: build on prometheus_client's own types
- `BaseCollector.collect() -> Iterable[Metric]` is good, but `main.py` uses `List[Any]` everywhere. Type it as `Metric`.
- Consider subclassing `prometheus_client.registry.Collector` (a `Protocol` in 0.26), or at least documenting conformance to it.
- Optional: implement `describe()` returning the static families. That lets `CollectorRegistry(auto_describe=True)` detect duplicate metric names at startup, which is cheap insurance against two collectors emitting the same name.

### P10. Less boilerplate when building metric families
`memory.py` spends 4 lines per metric. `GaugeMetricFamily` accepts `value=` for unlabelled series:

```python
yield GaugeMetricFamily("dgx_memory_total_bytes", "Total physical RAM.", value=vm.total)
```

The GPU collector creates the same 8 family definitions twice (NVML and CLI). Move them into a single spec table, e.g. `GPU_METRICS = [("temperature_celsius", "GPU die temperature.", extract_fn), …]`, and have both backends produce a `dict[str, float | None]` per GPU that one emitter turns into families. That also gets rid of the `float(...)` wrappers.

### P11. Add the standard runtime collectors
A custom registry loses the default `process_*` / `python_*` metrics (RSS, open FDs, CPU of the exporter itself, GC). Add them back explicitly:

```python
from prometheus_client import ProcessCollector, PlatformCollector, GCCollector
ProcessCollector(registry=registry)
PlatformCollector(registry=registry)
GCCollector(registry=registry)
```

### P12. Worthwhile GPU signals that are missing (NVML)
| Metric | Type | NVML call |
|---|---|---|
| `dgx_gpu_energy_joules_total` | counter | `nvmlDeviceGetTotalEnergyConsumption` (mJ → J) |
| `dgx_gpu_sm_clock_hertz`, `dgx_gpu_memory_clock_hertz` | gauge | `nvmlDeviceGetClockInfo` (MHz → Hz) |
| `dgx_gpu_power_limit_watts` | gauge | `nvmlDeviceGetEnforcedPowerLimit` |
| `dgx_gpu_throttle_reasons{reason}` | gauge (0/1 per bit) | `nvmlDeviceGetCurrentClocksEventReasons` |
| `dgx_gpu_fan_speed_ratio` | gauge | `nvmlDeviceGetFanSpeed` / 100 (if present) |
| `dgx_gpu_ecc_errors_total{type}` | counter | `nvmlDeviceGetTotalEccErrors` (if supported) |

Energy as a counter is the idiomatic way to get accurate average power: `rate(dgx_gpu_energy_joules_total[5m])`.
Also consider whether the off-the-shelf **NVIDIA DCGM exporter** covers your needs. It is the canonical GPU exporter, and this collector could then focus purely on custom signals.

### P13. Tests: assert on samples, not text substrings
Tests like `assertIn('system_collector_up{collector="cpu"} 1.0', payload)` depend on float formatting and label order. Idiomatic alternatives:

```python
reg = CollectorRegistry(auto_describe=False)
reg.register(collector)
assert reg.get_sample_value("dgx_scrape_collector_success", {"collector": "cpu"}) == 1
```

or `prometheus_client.parser.text_string_to_metric_families(payload)` for end-to-end HTTP tests. Also add a lint test, `promtool check metrics < payload` (in CI with the `prom/prometheus` image), which catches naming and unit violations automatically.

### P14. Smaller issues
- `main()` loads config twice (once in `main`, again in `run_server`), and the env-var port parsing is convoluted. Load it once and pass the dict in.
- `config.load_config` uses `print()` for warnings; use `logging`.
- `README.md` still says the textfile volume holds `.prom` files "written by the DGX metrics collector". That's out of date now that it serves HTTP.
- `prometheus.yml`: add `scrape_timeout` explicitly and consider a separate `scrape_interval` for GPU if you want higher resolution (for example 5 s).

---

## 3. Proposed target metric set

```text
# exporter health
dgx_exporter_build_info{version}                                   1
dgx_scrape_collector_success{collector}                            gauge 0/1
dgx_scrape_collector_duration_seconds{collector}                   gauge

# GPU
dgx_gpu_info{gpu,uuid,name,driver_version}                         1
dgx_gpu_utilization_ratio{gpu}                                     gauge 0–1
dgx_gpu_memory_bandwidth_utilization_ratio{gpu}                    gauge 0–1
dgx_gpu_memory_total_bytes{gpu}                                    gauge   (omit if N/A)
dgx_gpu_memory_used_bytes{gpu}                                     gauge   (omit if N/A)
dgx_gpu_temperature_celsius{gpu}                                   gauge
dgx_gpu_power_usage_watts{gpu}                                     gauge
dgx_gpu_power_limit_watts{gpu}                                     gauge
dgx_gpu_energy_joules_total{gpu}                                   counter
dgx_gpu_sm_clock_hertz{gpu}                                        gauge

# CPU / memory: only if not relying on node_exporter (option B)
dgx_cpu_seconds_total{cpu,mode}                                    counter
dgx_memory_total_bytes / _available_bytes / _used_bytes            gauge
dgx_swap_total_bytes / _used_bytes                                 gauge
dgx_load1 / dgx_load5 / dgx_load15                                 gauge
```

The breaking renames are accepted. Section 5 describes the matching dashboard changes.

---

## 4. Suggested implementation order

1. **P6** (N/A → skip sample). This is a correctness bug.
2. **P7** (subclass the library `MetricsHandler`): gzip and OpenMetrics with no behaviour change.
3. **P8 + P4** (orchestrator refactor, `dgx_scrape_collector_*`, drop the cache).
4. **P2 + P3 + P5**: hand CPU/memory over to node_exporter (option A), rename the GPU metrics, and add `dgx_gpu_info`. Do this together with the **section 5 dashboard rewrite** (G1–G6) and the `prometheus.yml` relabeling in one change, so the stack is never half-migrated. The metric-name break is intended.
5. **P10, P11, P12**: GPU spec table, runtime collectors, new GPU signals, then dashboard panels G7.
6. **P13**: test hardening, `promtool check metrics`, and the dashboard validation script from section 5.

---

## 5. Grafana dashboard update (`grafana/provisioning/dashboards/dgx_system_dashboard.json`)

The provisioned dashboard (uid `dgx-system-telemetry`) has 5 panels that query 6 `system_*` metrics. After the changes above, every one of those metrics disappears. The provider in `grafana/provisioning/dashboards/dashboards.yaml` reloads the JSON every 15 s, so editing the file is enough; no Grafana restart is needed.

> [!IMPORTANT]
> `allowUiUpdates: true` means that if someone saved UI edits to this dashboard, Grafana keeps the DB copy until the file's `version` changes. Bump `"version"` (1 → 2) in the JSON when you apply this migration.

### G1. Align the `instance` label across both jobs (in `prometheus/prometheus.yml`)
node_exporter series get `instance="node-exporter:9100"` and collector series get `instance="metrics-collector:8000"`. A single dashboard `$instance` variable can't filter both. Give both targets the same host identity:

```yaml
scrape_configs:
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

Every query below filters on `host="$host"`, so adding a second DGX later is just one more target.

### G2. Add template variables
Add to the dashboard root (currently there is no `templating` block):

```json
"templating": {
  "list": [
    {
      "name": "host", "label": "Host", "type": "query",
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "query": { "query": "label_values(up{job=~\"node-exporter|metrics-collector\"}, host)", "refId": "host" },
      "refresh": 2, "includeAll": false, "multi": false
    },
    {
      "name": "gpu", "label": "GPU", "type": "query",
      "datasource": { "type": "prometheus", "uid": "prometheus" },
      "query": { "query": "label_values(dgx_gpu_info{host=\"$host\"}, gpu)", "refId": "gpu" },
      "refresh": 2, "includeAll": true, "multi": true, "current": { "text": "All", "value": "$__all" }
    }
  ]
}
```

### G3. Panel-by-panel migration of the existing panels

The `name` label is attached through the info metric. To keep the expressions short, the snippets use this join suffix:

`JOIN = * on(host, gpu) group_left(name) dgx_gpu_info`

| id | Panel | Old `expr` | New `expr` | New `legendFormat` | Field config changes |
|---|---|---|---|---|---|
| 1 | GPU Compute Utilization | `system_gpu_utilization_percent` | `dgx_gpu_utilization_ratio{host="$host", gpu=~"$gpu"} JOIN` | `GPU {{gpu}} ({{name}})` | `unit: "percentunit"`, `min: 0`, `max: 1` |
| 2 | GPU Memory Utilization | `system_gpu_vram_utilization_percent` | `dgx_gpu_memory_used_bytes{host="$host", gpu=~"$gpu"} / dgx_gpu_memory_total_bytes JOIN` | `GPU {{gpu}} ({{name}})` | `unit: "percentunit"`, `min: 0`, `max: 1`; title → "GPU Memory Utilization" |
| 3 | GPU Die Temperature | `system_gpu_temperature_celsius` | `dgx_gpu_temperature_celsius{host="$host", gpu=~"$gpu"} JOIN` | `GPU {{gpu}} ({{name}})` | unchanged (`celsius`, thresholds 70/85) |
| 4 | CPU Utilization | `system_cpu_utilization_percent{mode="all"}` | `1 - avg(rate(node_cpu_seconds_total{host="$host", mode="idle"}[$__rate_interval]))` | `Total CPU` | `unit: "percentunit"`, `min: 0`, `max: 1` |
| 5 (A) | Memory & Swap | `system_memory_utilization_percent` | `1 - node_memory_MemAvailable_bytes{host="$host"} / node_memory_MemTotal_bytes{host="$host"}` | `RAM` | `unit: "percentunit"`, `min: 0`, `max: 1` |
| 5 (B) | Memory & Swap | `system_swap_utilization_percent` | `1 - node_memory_SwapFree_bytes{host="$host"} / node_memory_SwapTotal_bytes{host="$host"}` | `Swap` | same as A |

Notes:
- Using `percentunit` (0–1 input) lets the queries use the ratio metrics directly, with no `100 *` multiplication.
- `$__rate_interval` instead of a hard-coded `[1m]` adapts to the 15 s scrape interval and to zoom level.
- On a unified-memory GPU (DGX Spark GB10), `dgx_gpu_memory_*_bytes` may be absent (P6), so panel 2 would show "No data". Either replace it with the node_exporter RAM panel (the GPU uses system RAM there), or add a fallback query `B` for panel 2: `1 - node_memory_MemAvailable_bytes{host="$host"} / node_memory_MemTotal_bytes{host="$host"}` with legend `Unified memory`.

Example: the full target block for panel 1 after migration:

```json
"targets": [
  {
    "datasource": { "type": "prometheus", "uid": "prometheus" },
    "expr": "dgx_gpu_utilization_ratio{host=\"$host\", gpu=~\"$gpu\"} * on(host, gpu) group_left(name) dgx_gpu_info",
    "legendFormat": "GPU {{gpu}} ({{name}})",
    "refId": "A"
  }
]
```

### G4. Add a per-core CPU panel (replaces the per-core gauge we drop)
`system_cpu_core_utilization_percent` was never on the dashboard, but per-core information is still useful as a heatmap or timeseries:

```promql
1 - avg by (cpu) (rate(node_cpu_seconds_total{host="$host", mode="idle"}[$__rate_interval]))
```

Panel: `timeseries` with `unit: percentunit` and legend hidden, or `heatmap` with `calculate: false`.

### G5. Add an "Exporter health" row
New row at the bottom (`"type": "row"`, title "Exporter Health"), with three panels:

| Panel | Type | Query | Notes |
|---|---|---|---|
| Scrape targets up | stat | `up{host="$host", job=~"node-exporter\|metrics-collector"}` | value mappings 1→UP (green), 0→DOWN (red); legend `{{job}}` |
| Collector success | state-timeline | `dgx_scrape_collector_success{host="$host"}` | legend `{{collector}}`; mappings 1→OK, 0→FAIL |
| Collector duration | timeseries | `dgx_scrape_collector_duration_seconds{host="$host"}` | `unit: s`; legend `{{collector}}` |

Optional fourth panel: `dgx_exporter_build_info` as a table that shows `version`.

### G6. Global dashboard settings
- `"refresh": "10s"` is faster than the 15 s scrape interval, so every other refresh redraws the same data. Set it to `"15s"` or `"30s"`, and set `timepicker.refresh_intervals` to `["15s", "30s", "1m", "5m"]`.
- Drop the deprecated `"style": "dark"` key (ignored since Grafana 9+). Optionally update `schemaVersion`, though Grafana migrates it automatically.
- Set `"datasource"` on every target, not just on the panel, so current Grafana doesn't rewrite the file on save.
- Rename the rows: "GPU Telemetry (DGX)" stays; "CPU & Memory Telemetry" → "Host (node_exporter)" so it's clear where the data comes from.

### G7. New GPU panels (after P12 is implemented)

| Panel | Query | Unit |
|---|---|---|
| GPU Power vs Limit | A: `dgx_gpu_power_usage_watts{host="$host", gpu=~"$gpu"} JOIN`; B: `dgx_gpu_power_limit_watts{...} JOIN` (dashed line override) | `watt` |
| GPU Avg Power (energy-based) | `rate(dgx_gpu_energy_joules_total{host="$host", gpu=~"$gpu"}[$__rate_interval]) JOIN` | `watt` |
| GPU Energy over range | `increase(dgx_gpu_energy_joules_total{host="$host", gpu=~"$gpu"}[$__range]) / 3.6e6` (stat) | `kwatth` |
| SM Clock | `dgx_gpu_sm_clock_hertz{host="$host", gpu=~"$gpu"} JOIN` | `hertz` |
| Throttle reasons | `dgx_gpu_throttle_reasons{host="$host", gpu=~"$gpu"} == 1` (state-timeline, legend `{{reason}}`) | none |
| GPU Inventory | `dgx_gpu_info{host="$host"}` (table, Format = Table, hide `Value`/`Time`) | none |

### G8. Validate the dashboard automatically
Add a small check (e.g. `make check-dashboards`) so a future rename doesn't silently break panels:

```bash
# every metric referenced in the dashboard must exist in Prometheus
jq -r '.. | .expr? // empty' grafana/provisioning/dashboards/*.json \
  | grep -oE '\b(dgx|node)_[a-z0-9_]+' | sort -u \
  | while read m; do
      curl -sf "http://localhost:9090/api/v1/series?match[]=$m" | jq -e '.data | length > 0' >/dev/null \
        || echo "MISSING: $m"
    done
```

Also update the README metric list (`system_*` → `dgx_*` / node_exporter) in the same change.
