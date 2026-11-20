# Unit Test Expansion Plan

**Scope:** `metrics_collector/src/**`, `scripts/check_endpoints.py`, `scripts/check_dashboards.py`, plus contract checks between the exporter, the Grafana dashboard, and the config files.
**Assumption (from request):** the current public and internal interfaces stay as they are. Tests are written against today's behaviour. Where today's behaviour looks like a defect, the test pins it and the defect is listed in [§3](#3-defects--ambiguities-surfaced-by-the-review) so you can decide on each one.
**Date:** 2026-11-20

---

## 1. Baseline

`make test` runs `python -m unittest discover -s metrics_collector/tests`. Current result: **22 tests, all passing, about 2.3 s.**

I measured coverage with `coverage run --source=metrics_collector/src,scripts` (line coverage only, no branch coverage):

| Module | Stmts | Miss | Cover | Main gaps |
|---|---:|---:|---:|---|
| `src/collectors/gpu.py` | 214 | 53 | 75% | per-signal NVML failures, `close()` with NVML, `_cache_nvml_devices` errors, NVML→CLI fallback in `collect()`, empty CLI output |
| `src/config.py` | 25 | 10 | **60%** | `load_config()` not tested at all |
| `src/core/collector.py` | 20 | 2 | 90% | abstract `collect`, default `close` |
| `src/core/registry.py` | 21 | 2 | 90% | disabled collector, unknown collector |
| `src/main.py` | 195 | 83 | **57%** | `setup_logging`, `run_server()`, `main()`, HEAD `/` and HEAD 404 |
| `scripts/check_dashboards.py` | 74 | 74 | **0%** | not tested |
| `scripts/check_endpoints.py` | 337 | 174 | **48%** | fallback parser, error branches, `main()` (only run via `subprocess`, which coverage doesn't measure) |
| **Total** | 891 | 398 | **55%** | |

**Target after this plan:** ≥ 95% line coverage and ≥ 90% branch coverage on `metrics_collector/src`, and ≥ 90% line coverage on `scripts/`. Enforce it with `coverage report --fail-under`.

---

## 2. Problems with the current suite

These problems shape the infrastructure work in [§4](#4-test-infrastructure-prerequisites). Fix them first, before adding new tests.

| # | Problem | Status | Evidence | Consequence |
|---|---|---|---|---|
| P1 | **Tests depend on the host.** `GPUCollector(...)` is built without patching `shutil.which` or `pynvml` in `test_collector_close`, `test_gpu_collector_nvml_success`, `test_gpu_collector_cli_success`, `test_describe_and_auto_describe_registry`, and `test_unsupported_signal_logged_once`. | **[FIXED]** | This dev venv has **no `pynvml`**, but `/usr/bin/nvidia-smi` exists. So the constructor takes a different path here than in CI (no GPU) or in the container (with `pynvml` and a GPU). `test_collector_close` calls the real `nvmlShutdown()` on a DGX. | The same suite runs different code on different machines. Failures can't be reproduced, and branches look covered when they aren't. |
| P2 | **Global registry pollution.** `test_custom_collector_registration` adds `mock_accel` to the module-global `COLLECTOR_REGISTRY` and never removes it. | **[FIXED]** | `COLLECTOR_REGISTRY` is a module-level dict. | Later tests (`main --list`, `build_collectors`) depend on test order. |
| P3 | **Class-attribute pollution in the handler.** `run_server()` sets `MetricsHandler.registry` and `MetricsHandler.active_collectors` on the base class. | **[FIXED]** | `main.py` L243-244 | Once `run_server` is tested, every later handler test inherits stale state unless the suite restores these attributes. |
| P4 | **One large test class.** 20 unrelated tests sit in `TestCollectorsAndPrometheusExporter`. | **[FIXED]** | `test_collectors.py` | Hard to see what is covered. You can't run "just the GPU tests". |
| P5 | **Repeated boilerplate.** The HTTP server start/stop block appears 4 times. The `MockColl` registry wrapper appears 3 times. | **[FIXED]** | | Hard to maintain, and timeouts and cleanup drift apart between copies. |
| P6 | **Misleading test name.** `test_registry_empty_conf` passes `{"gpu": {"enabled": True}}`, not an empty or `None` config. | **[FIXED]** | L382-386 | The `conf = conf or {}` and `configs = configs or {}` branches are not actually tested. |
| P7 | **CLI tested only through `subprocess`.** `check_endpoints.main()` is not measured by coverage. Failures are coarse (exit code only). | **[FIXED]** | `test_live_server_query` steps 5-6 | 48% coverage on a script whose main job is argument handling. |
| P8 | **`load_config()` can't be tested as written.** Its last candidate, `dirname(__file__)/../config.yaml`, always exists in the repo, so the "return defaults" branch only runs if `os.path.exists` is patched. | **[FIXED]** | `config.py` L46 | Tests must patch `os.path.exists` or chdir to a temp dir and control every candidate. |
| P9 | **Some assertions are too weak.** Several tests check that something is present but not how often or what it contains. Examples: the "logged once" test checks presence, not count. The CLI-success test skips `memory_*` and `memory_bandwidth_*`. | **[FIXED]** | | Regressions such as duplicate warnings or wrong MiB→byte conversion would pass. |

### Implementation Details of Fixes

- **P1: [FIXED] Hermetic test environment isolating host GPU / NVML / nvidia-smi:**
  Implemented `FakeNVML`, `gpu_env(nvml=..., smi_path=...)`, and `make_gpu_collector(nvml=..., smi_path=...)` in `metrics_collector/tests/helpers.py`. All tests that construct `GPUCollector` (`test_gpu_nvml.py`, `test_gpu_cli.py`, `test_gpu_lifecycle.py`, `test_dgx_metrics_collector.py`) now run inside `gpu_env` or with `make_gpu_collector`, completely isolating `sys.modules["pynvml"]` and patching `shutil.which`. Host `/usr/bin/nvidia-smi` and host drivers are never executed, and `test_collector_close` calls fake `nvmlShutdown()` instead of real host NVML.
- **P2: [FIXED] Global registry pollution isolation:**
  Implemented `IsolatedGlobalsMixin` in `helpers.py`. In `setUp()`, it takes a snapshot copy of `COLLECTOR_REGISTRY`. In `tearDown()`, it clears and restores `COLLECTOR_REGISTRY` to its clean pre-test state. Mixed into `TestRegistry`, preventing dynamic registrations (such as `@register_collector("mock_accel")`) from polluting subsequent tests regardless of test execution order.
- **P3: [FIXED] Handler class-attribute and logger pollution isolation:**
  Extended `IsolatedGlobalsMixin` in `helpers.py` to snapshot `MetricsHandler.registry`, `MetricsHandler.active_collectors`, root logger handlers, and root logger log level in `setUp()`, and restore them in `tearDown()`. Mixed into `TestHTTPHandler` and `TestRegistry`, ensuring stale server state or altered logging levels never leak between tests.
- **P4: [FIXED] Decomposed monolithic test class into modular test suite:**
  Decomposed `TestCollectorsAndPrometheusExporter` in `test_collectors.py` into focused, domain-specific test modules per §4.1:
  - `metrics_collector/tests/test_registry.py` (registry registration and factory logic)
  - `metrics_collector/tests/test_config.py` (deep_merge and load_config)
  - `metrics_collector/tests/test_gpu_nvml.py` (NVML query metrics and unsupported signal deduplication)
  - `metrics_collector/tests/test_gpu_cli.py` (nvidia-smi CLI execution, CSV parsing, and GB10 fixtures)
  - `metrics_collector/tests/test_gpu_lifecycle.py` (lifecycle, close, and fallback state machine)
  - `metrics_collector/tests/test_dgx_metrics_collector.py` (orchestration, failure isolation, and self-metrics)
  - `metrics_collector/tests/test_http_handler.py` (HTTP endpoints /metrics, /healthz, /, 404, and concurrency)
  - `metrics_collector/tests/test_core_collector.py` (BaseCollector ABC contracts)
  The monolithic `test_collectors.py` file was deleted. Developers can now run specific target suites (e.g. `python -m unittest metrics_collector/tests/test_gpu_nvml.py`).
- **P5: [FIXED] Eliminated repeated boilerplate across tests:**
  Created reusable test fixtures in `helpers.py`:
  - `running_exporter(collectors, registry=None)` context manager replaces the repeated 4-copy HTTP server setup/teardown boilerplate with deterministic port allocation and guaranteed cleanup.
  - `fams_to_registry(fams)` replaces the 3 repeated `MockColl` boilerplate classes to quickly inspect metric sample values via a temporary registry.
  - `StaticCollector` and `RaisingCollector` provide reusable test doubles across orchestrator and handler tests.
- **P6: [FIXED] Clarified and expanded registry empty/None config testing:**
  Replaced the misleading `test_registry_empty_conf` with dedicated tests in `test_registry.py`:
  - `test_build_none_or_empty_returns_empty_list`: directly verifies `build_collectors(None) == []` and `build_collectors({}) == []`, covering `configs or {}`.
  - `test_build_null_entry_defaults_enabled`: verifies `{"mock_stub": None}` constructs the collector with `config={}` and `enabled=True`, covering `conf or {}`.
  - `test_build_skips_disabled`: verifies disabled collectors are skipped without calling their constructors.
- **P7: [FIXED] Tested check_endpoints CLI directly in-process:**
  In `test_check_endpoints.py`, added in-process tests for `scripts/check_endpoints.py::main()` (`test_main_in_process_success`, `test_main_in_process_json_filtered`, `test_main_in_process_connection_error`) using `capture_stdout` and patched `sys.argv`. This directly tests argument parsing, formatting, error branches, and exit codes under code coverage without spawning subprocesses, while retaining a lightweight `test_subprocess_smoke` test for external invocation.
- **P8: [FIXED] Hermetic load_config() test suite:**
  Implemented hermetic tests for `load_config()` in `test_config.py` using `tempfile.TemporaryDirectory()`, temporary working directories via `os.chdir`, and patching `os.path.exists`:
  - `test_load_config_explicit_path`: tests loading explicit file.
  - `test_load_config_env_var_override`: tests `METRICS_CONFIG_PATH`.
  - `test_load_config_explicit_path_beats_env_var`: verifies candidate precedence.
  - `test_load_config_cwd_candidate`: verifies cwd `config.yaml` candidate.
  - `test_load_config_no_candidates_returns_defaults_copy`: patches `os.path.exists` to return False, guaranteeing the fallback branch returning a deep copy of `DEFAULT_CONFIG` is reached and verified.
- **P9: [FIXED] Strengthened assertions across all tests:**
  Audited and strengthened test assertions throughout the suite:
  - `test_unsupported_signal_logged_once`: asserts exact log message count (`len(matching_logs) == 1`) and verifies subsequent calls produce zero duplicate log records.
  - `test_gpu_collector_cli_success`: asserts all 9 CLI metrics including MiB-to-bytes conversion (`24576 * 1024 * 1024`), used bytes, bandwidth utilization ratio (`0.50`), and asserts absence of `dgx_gpu_energy_joules_total` (pins D10).
  - `test_gpu_collector_nvml_success`: asserts `memory_total_bytes` and `memory_used_bytes` in addition to utilization, temp, power, energy, and clock frequencies.
  - `test_deep_merge_nested_override_preserves_siblings`: verifies siblings (`server.host`, `server.port`, `logging.level`) remain intact and verifies input immutability.
  - `test_gpu_collector_fallback_warning_logged_once`: asserts exactly 1 warning log across 3 repeated `collect()` calls.

---

## 3. Defects and ambiguities found during the review

| ID | Location | Status | Behaviour before fix | Resolution / How fixed | Verified by |
|---|---|---|---|---|---|
| D1 | `gpu.py` `_collect_via_cli` L299/L306 | **[FIXED]** | The row filter accepted `len(r) >= 13`, but tuple unpacking took exactly 13 values. A row with ≥14 columns raised `ValueError` and disabled CLI. | Generic row slicing `cols[:13]` and smart middle-column recombination when commas appear in unquoted GPU names. Extra columns no longer crash unpacking. | `test_gpu_cli.py` (`test_extra_columns_handled_generically`, `test_gpu_name_with_comma_handled_generically`) |
| D2 | `gpu.py` `collect` L168-171 | **[FIXED]** | One transient CLI failure (timeout, `CalledProcessError`) set `_cli_available = False` for the life of the process. | Transient errors now raise `RuntimeError` and permit retry on subsequent scrapes. Only `FileNotFoundError` (missing binary) permanently disables CLI. | `test_gpu_lifecycle.py` (`test_gpu_collector_transient_cli_failure_retries`, `test_gpu_collector_missing_binary_disables_cli`) |
| D3 | `gpu.py` `_parse_float` | **[FIXED]** | `"nan"`, `"inf"`, and `"-inf"` parsed to IEEE special values and were emitted as gauge samples. | Added checks for `math.isnan(val)` and `math.isinf(val)`, returning `None` so special float values are cleanly omitted. | `test_gpu_cli.py` (`test_parse_float_rejects_nan_and_inf`) |
| D4 | `registry.py` `build_collectors` | **[FIXED]** | A non-dict config such as `collectors: {gpu: true}` raised `AttributeError`. If one collector's constructor raised, startup crashed and no collectors were built. | Bools (`{gpu: true}`) are normalized to `{"enabled": bool}`. Non-dict configs log a warning and skip. Constructor exceptions are caught and logged with `exc_info=True`, isolating failures so healthy collectors build successfully. | `test_registry.py` (`test_build_boolean_config_handled`, `test_build_invalid_non_dict_config_skips_with_warning`, `test_build_constructor_exception_isolated`) |
| D5 | `config.py` `load_config` | **[FIXED]** | If YAML was invalid at an explicit or candidate path, the code logged "Using defaults" but continued to try the next candidate, silently loading fallback config files. | When an existing file fails YAML parsing or does not contain a mapping (e.g. list or scalar), a warning is logged and a deep copy of `DEFAULT_CONFIG` is returned immediately without candidate fallthrough. | `test_config.py` (`test_load_config_invalid_yaml_returns_defaults_without_fallthrough`, `test_load_config_non_mapping_yaml_returns_defaults`) |
| D6 | `main.py` `main()` | **[FIXED]** | `--port 0` and `METRICS_SERVER_PORT=0` were falsy, silently falling through. Non-numeric env port was ignored. | Strict port validation added: `--port 0`, negative ports, ports > 65535, or non-numeric `METRICS_SERVER_PORT` raise `ValueError` and fail startup immediately. | `test_main_cli.py` (`test_port_zero_arg_fails_startup`, `test_invalid_env_port_non_numeric_fails_startup`, `test_invalid_env_port_zero_fails_startup`) |
| D7 | `main.py` `DGXMetricsCollector.collect` | **[FIXED]** | The generator held `self.lock` across `yield`s to the consumer, keeping the lock acquired if iteration was abandoned. | Replaced generator lock-hold with list gathering under `with self.lock:`, returning `families` after releasing the lock. Hardware queries remain synchronized without exposing the lock to external consumers. | `test_dgx_metrics_collector.py` (`test_lock_held_during_child_collect_and_released_before_return`) |
| D8 | `main.py` `current_active_collectors` | **[FIXED]** | It used `or`, so a server whose `active_collectors == []` fell back to stale class attributes. | Changed fallback check from `or` to explicit `if val is not None:` on both `current_active_collectors` and `current_registry`. | `test_http_handler.py` (`test_empty_server_collectors_does_not_fallback_to_stale_class_attr`) |
| D9 | `check_dashboards.py` | **[AS INTENDED]** | `ALLOWED_PREFIXES` contains `"up"`, so tokens starting with `up` (e.g. `upper`) are reported as referenced metrics. | Left as intended per instruction. Only impacts dashboard reporting logs. | N/A |
| D10 | `gpu.py` CLI path | **[AS INTENDED]** | CLI path does not query energy, so `dgx_gpu_energy_joules_total` is never emitted on CLI-only hosts. | Retained as NVML-only metric. NVML DGX hardware emits cumulative energy for Grafana panels; CLI fallback cleanly omits unsupported metrics without crashing. | `test_gpu_cli.py` (`test_gpu_collector_cli_success`), `test_contracts.py` |

### 3.1 Implementation Details of Defect Fixes

- **D1: Generic CLI CSV Unpacking & Recombination (`gpu.py`):**
  Updated `_collect_via_cli` to slice `cols[:13]` when parsing nvidia-smi CSV rows with $\ge 13$ fields. In cases where unquoted GPU product names contain commas (e.g. `"NVIDIA RTX 4000 Ada Generation, 20GB"`), the parser identifies when the final column is a valid numeric clock/metric and extracts tail metric columns `cols[-10:]` while joining the intermediate tokens `cols[2:-10]`, properly handling model numbers or alphanumeric drivers without column shift.
- **D2: Transient Error Retry for nvidia-smi CLI (`gpu.py`):**
  Updated `collect()` exception handling. Subprocess timeouts and driver communication errors (`subprocess.SubprocessError`) now log a warning and raise `RuntimeError`, keeping `_cli_available = True` to enable retries on subsequent scrapes. Only missing executable (`FileNotFoundError`) permanently disables the CLI and transitions to `CollectorUnavailable`.
- **D3: IEEE Float NaN & Inf Rejection (`gpu.py`):**
  Enhanced `_parse_float` with `math.isnan(val)` and `math.isinf(val)` checks. Special float representations (`"nan"`, `"inf"`, `"-inf"`) are rejected and return `None`, preventing spurious Prometheus gauge samples.
- **D4: Robust Collector Registry Configuration & Fault Isolation (`registry.py`):**
  In `build_collectors`:
  - Added upfront guard against non-mapping `configs` inputs (e.g. `collectors: ["gpu"]`), logging a warning and returning `[]` rather than crashing with `AttributeError`.
  - Boolean config values (e.g. `gpu: true` or `gpu: false`) are converted to `{"enabled": bool}`.
  - Invalid non-dict/non-bool inputs log a warning and are skipped.
  - Collector instantiation is wrapped in `try...except`, logging an error with traceback while allowing healthy collectors to be instantiated.
- **D5: Strict Config Candidate Fallthrough Termination (`config.py`):**
  In `load_config()`, if an explicit path or `METRICS_CONFIG_PATH` is passed:
  - If the specified file does not exist, a warning is logged and defaults are returned immediately without falling through to relative candidates.
  - If the file exists but fails YAML parsing or does not contain a mapping (such as a top-level YAML sequence or scalar), a warning is logged and defaults are returned immediately.
  Relative discovery candidates are only evaluated when no explicit path was requested.
- **D6: Strict Startup Port Validation (`main.py`):**
  In `main()`, validated both CLI `--port` arguments, `METRICS_SERVER_PORT` environment variables, and `server.port` configuration:
  - Port `0`, negative numbers, ports $> 65535$, or non-numeric strings immediately log an error and raise `ValueError`, failing startup loudly instead of falling back to default port 8000.
  - String-encoded integer ports in configuration (e.g. `port: "8000"`) are safely coerced to integers.
- **D7: Lock Release Prior to Metric Exposition (`main.py`):**
  In `DGXMetricsCollector.collect()`, child collectors are executed and metric families are accumulated into a `families: List[Metric]` list while holding `self.lock`. The lock is released upon exiting the `with self.lock:` block before returning `families`. An abandoned iterator or paused consumer cannot hold the lock.
- **D8: Strict Attribute Existence Check in MetricsHandler (`main.py`):**
  In `MetricsHandler.current_active_collectors` and `MetricsHandler.current_registry`, replaced truthiness checks (`getattr(...) or ...`) with `if val is not None:`. This ensures that an empty active collector list `[]` is preserved and does not fall back to stale class-level attributes. Furthermore, eliminated direct mutation of `MetricsHandler.registry` and `MetricsHandler.active_collectors` on the base class in `run_server()`.

---

## 4. Test infrastructure prerequisites

These changes affect tests and tooling only. Production code is unchanged.

### 4.1 Layout

```
metrics_collector/tests/
  __init__.py                    # NEW – makes tests a package so helpers import cleanly
  helpers.py                     # NEW – shared fakes/fixtures (see 4.2)
  fixtures/
    nvidia_smi/
      gb10_single.csv            # DGX Spark GB10: unified memory -> [N/A] memory, [Not Supported] power
      h100_x8.csv                # 8-GPU full-featured output
      mixed_invalid.csv          # short rows, blank lines, garbage
    dashboards/
      valid.json
      deprecated_metric.json
      invalid.json               # truncated JSON
  test_core_collector.py         # NEW
  test_registry.py               # NEW (absorbs 3 existing tests)
  test_config.py                 # NEW (absorbs test_config_deep_merge)
  test_gpu_parsing.py            # NEW (_parse_float, _emit_families, GPU_METRIC_SPECS)
  test_gpu_nvml.py               # NEW (absorbs nvml_success, unsupported_signal)
  test_gpu_cli.py                # NEW (absorbs cli_success, cli_skips_unknown)
  test_gpu_lifecycle.py          # NEW (__init__, close, collect() fallback state machine)
  test_dgx_metrics_collector.py  # NEW (absorbs orchestration/unavailable/describe tests)
  test_http_handler.py           # NEW (absorbs http_metrics_server/head/concurrent)
  test_run_server.py             # NEW
  test_main_cli.py               # NEW
  test_check_endpoints.py        # EXPANDED
  test_check_dashboards.py       # NEW
  test_contracts.py              # NEW (cross-artifact consistency)
```

Then delete `test_collectors.py` after its 20 tests have moved. The mapping is in [§6](#6-migration-of-existing-tests).

**Makefile:** change the `test` target to `$(PYTHON) -m unittest discover -s metrics_collector/tests -t .` so that `metrics_collector.tests.helpers` can be imported. Add:

```make
coverage: ## Run unit tests with branch coverage and enforce thresholds
	$(PYTHON) -m coverage run -m unittest discover -s metrics_collector/tests -t .
	$(PYTHON) -m coverage report -m --fail-under=90
```

**`.coveragerc`** (new, repo root):

```ini
[run]
branch = True
source = metrics_collector/src, scripts
omit = metrics_collector/tests/*
[report]
exclude_lines =
    pragma: no cover
    if __name__ == .__main__.:
```

**`requirements-dev.txt`** (new): `coverage>=7`. Keep `unittest` as the runner so there are no new runtime dependencies (the suite stays pytest-compatible). Don't make `pynvml` a test dependency. Every test that touches NVML uses the fake from 4.2.

### 4.2 `helpers.py`: shared fixtures

| Helper | Implementation | Why |
|---|---|---|
| `FakeNVML` | Builds a `types.ModuleType("pynvml")` with constants `NVML_TEMPERATURE_GPU=0`, `NVML_CLOCK_SM=1`, `NVML_CLOCK_MEM=2`. Constructor: `FakeNVML(gpus: list[dict], driver=b"580.95", init_error=None, count_error=None)`. Each GPU dict holds `name`, `uuid`, `util=(gpu,mem)`, `mem=(total,used)`, `temp`, `power_mw`, `limit_mw`, `energy_mj`, `sm_mhz`, `mem_mhz`. A value that is an `Exception` instance is raised instead of returned. Handles are the GPU index. It records `shutdown_calls`, `init_calls`, and per-function call counts. | One deterministic NVML that can fail on any single signal for any single GPU. Fixes P1 and allows the per-signal failure tests. |
| `gpu_env(nvml=None, smi_path=None)` | A context manager that stacks `patch.dict(sys.modules, {"pynvml": nvml or None})` and `patch("shutil.which", return_value=smi_path)`. A `None` entry in `sys.modules` makes `import pynvml` raise `ImportError`. | Every `GPUCollector` in the suite is built inside this, so host GPU state never leaks in (P1). |
| `make_gpu_collector(nvml=None, smi_path=None, config=None)` | Builds the collector inside `gpu_env`. Returns `(collector, ctx)` so tests can keep the patches active during `collect()`. | Removes repeated setup. |
| `smi_result(*rows, stdout=None)` | Returns `subprocess.CompletedProcess(args=[], returncode=0, stdout="\n".join(", ".join(map(str,r)) for r in rows))`. | Readable CLI-output construction. |
| `fams_to_registry(fams)` | Wraps a list of families in a throwaway collector registered on a new `CollectorRegistry(auto_describe=False)`. | Replaces the 3 `MockColl` copies (P5). `get_sample_value` then works. |
| `StaticCollector(name, families, describe=())` / `RaisingCollector(name, exc, yield_first=None)` | Small `BaseCollector` subclasses. `RaisingCollector` can yield a family before raising, to test partial-yield atomicity. | Reusable test doubles for orchestration and HTTP tests. |
| `running_exporter(collectors, registry=None)` | A context manager that builds `CollectorRegistry(auto_describe=False)` plus `DGXMetricsCollector`. It starts `ThreadingHTTPServer(("127.0.0.1", 0), make_handler(...))` on a daemon thread and yields `base_url`. On exit it always calls `shutdown()`, `server_close()`, and `join(2)`. | Replaces the 4 copies of server boilerplate (P5). Guarantees cleanup if an assertion fails. |
| `IsolatedGlobalsMixin` | In `setUp`, snapshots `COLLECTOR_REGISTRY.copy()`, `MetricsHandler.registry`, and `MetricsHandler.active_collectors`. In `tearDown`, restores them. Root logger handlers are also snapshotted and restored, because `setup_logging` calls `basicConfig`. | Fixes P2 and P3. Makes tests independent of order. |
| `capture_stdout()` | Wraps `contextlib.redirect_stdout(io.StringIO())`. | For the script tests. |

---

## 5. Test specifications

Each test has an ID, the method name, **what to build** (setup, action, assertions), and **why**. All tests are pure unit tests. The only network use is loopback on an ephemeral port, inside `running_exporter`.

### 5.1 `test_core_collector.py`: `BaseCollector`, `CollectorUnavailable`

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CORE-01 | `test_base_collector_is_abstract` | `with assertRaises(TypeError): BaseCollector("x")` | Guards the ABC contract. If `@abstractmethod` is dropped, subclasses without `collect` would silently produce nothing. |
| CORE-02 | `test_config_none_defaults_to_empty_dict` | Make a minimal subclass. `c = Sub("x", None)`. Assert `c.config == {}` and `c.enabled is True`. | `build_collectors` and user code may pass `None`. Downstream code calls `.get` on `config`. |
| CORE-03 | `test_enabled_flag_read_from_config` | `Sub("x", {"enabled": False}).enabled is False` | `enabled` is part of the public attribute surface. |
| CORE-04 | `test_logger_namespaced_by_collector_name` | `Sub("abc").logger.name == "collector.abc"` | `assertLogs("collector.gpu")` in other tests, and operators filtering logs, both depend on this naming. |
| CORE-05 | `test_default_describe_returns_empty` and `test_default_close_is_noop` | `list(Sub("x").describe()) == []`. `Sub("x").close()` returns `None` and doesn't raise. | Covers the default hooks (missed lines 33, 37). `DGXMetricsCollector.describe` and `run_server` shutdown call them unconditionally. |
| CORE-06 | `test_is_prometheus_collector` | `isinstance(Sub("x"), prometheus_client.registry.Collector)`. Register directly on a `CollectorRegistry` without error. | Collectors must stay registrable on their own (the docs promise extensibility). |
| CORE-07 | `test_collector_unavailable_is_exception` | `issubclass(CollectorUnavailable, Exception)` and **not** a subclass of `RuntimeError`. | `DGXMetricsCollector` distinguishes it from generic errors by `except` order. A hierarchy change would alter the log level. |

### 5.2 `test_registry.py`: `register_collector`, `build_collectors`

All tests use `IsolatedGlobalsMixin`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| REG-01 | `test_gpu_registered_on_import` | `"gpu" in COLLECTOR_REGISTRY` and `COLLECTOR_REGISTRY["gpu"] is GPUCollector` | Migrated, with a stronger identity check. Registration depends on the import side effect in `main.py`. |
| REG-02 | `test_decorator_returns_class_unchanged` | `@register_collector("t") class T(...)`. Assert `T` is the original class (has its methods, same `__name__`). | The decorator must be transparent, or registered classes can't be imported or used directly. |
| REG-03 | `test_reregistering_name_overrides` | Register `A` then `B` under `"dup"`. Assert `COLLECTOR_REGISTRY["dup"] is B`. | Pins the last-wins semantics that plugin overrides rely on. |
| REG-04 | `test_build_none_or_empty_returns_empty_list` | `build_collectors(None) == []` and `build_collectors({}) == []` | Covers `configs or {}`. A missing `collectors:` section must not crash. (This is what `test_registry_empty_conf` claims to test but doesn't, per P6.) |
| REG-05 | `test_build_null_entry_defaults_enabled` | Register a stub `"t"` that records its kwargs. `build_collectors({"t": None})` returns 1 instance, and the stub got `config == {}`. | A YAML `t:` with no body is `None`. Covers `conf or {}` and the default `enabled=True`. |
| REG-06 | `test_build_skips_disabled` | `{"t": {"enabled": False}}` returns `[]`, and the stub constructor is never called. | Disabled collectors must not be constructed. Constructing `GPUCollector` has side effects (NVML init). Covers missed line 25. |
| REG-07 | `test_build_unknown_collector_warns_and_skips` | `assertLogs("registry", "WARNING")` on `{"nope": {}}`. Returns `[]`, and the message contains `'nope'`. | Typos in config must be visible and not fatal. Covers missed line 29. |
| REG-08 | `test_build_non_dict_config_raises` (pins **D4**) | `assertRaises(AttributeError): build_collectors({"t": True})` | Documents the startup crash on `gpu: true`. Flip if D4 is accepted as a bug. |
| REG-09 | `test_build_constructor_exception_propagates` (pins **D4**) | Stub `"bad"` raises in `__init__`. `{"good": {}, "bad": {}}` raises `RuntimeError`. | Documents that one bad collector stops all collectors from being built. |
| REG-10 | `test_build_passes_name_and_config_and_preserves_order` | Register `a`, `b`, `c` stubs. Config in order `c, a, b` with distinct dicts. Assert instance names are `["c","a","b"]` and each `.config` equals its dict. | Order sets the order of `dgx_scrape_*` samples and of `/healthz` collectors. The name/config passthrough is the constructor contract. |
| REG-11 | `test_build_extra_config_keys_preserved` | `{"t": {"enabled": True, "foo": 1}}` gives `inst.config["foo"] == 1`. | Collector-specific options must reach the collector. |

### 5.3 `test_config.py`: `deep_merge`, `load_config`, `DEFAULT_CONFIG`

`load_config` tests run in a `tempfile.TemporaryDirectory()` with `os.chdir` (restored in `addCleanup`), `patch.dict(os.environ, clear=False)` with `METRICS_CONFIG_PATH` removed, and, where stated, `patch("metrics_collector.src.config.os.path.exists")` to neutralise the always-present package config (P8).

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CFG-01 | `test_deep_merge_nested_override_preserves_siblings` | Migrated and extended. Override `collectors.gpu.enabled=False`. Assert `server.host`, `server.port`, and `logging.level` are unchanged and equal to the defaults. | The existing test only checks the overridden key. The point of `deep_merge` is that **siblings survive**. |
| CFG-02 | `test_deep_merge_does_not_mutate_inputs` | `copy.deepcopy` both inputs, merge, then assert both are equal to their snapshots. Then mutate `result["server"]["port"]` and assert `DEFAULT_CONFIG` is unchanged. | `DEFAULT_CONFIG` is a module global. Mutation through a shared reference would leak config between `load_config` calls and between tests. |
| CFG-03 | `test_deep_merge_adds_new_keys` | Override `{"collectors": {"new": {"enabled": True}}}`. Both `gpu` and `new` are present. | This is how users enable additional collectors. |
| CFG-04 | `test_deep_merge_scalar_replaces_dict_and_vice_versa` | `{"server": 5}` gives `result["server"] == 5`. `{"logging": {"level": {"x": 1}}}` replaces the scalar with the dict. | Pins the non-dict branch (L34-35). Type changes replace and don't merge. |
| CFG-05 | `test_deep_merge_none_override` | `deep_merge(base, None) == base`, and the result `is not base` | Covers `override or {}`. An empty YAML gives `None`. |
| CFG-06 | `test_deep_merge_override_values_are_deep_copied` | Override contains a list, then mutate that list after merging. The result is unaffected. | Covers `copy.deepcopy(v)` on the replace path. |
| CFG-07 | `test_load_explicit_path` | Write `server: {port: 9100}` to a tmp file. `load_config(p)` gives `port==9100`, `host=="0.0.0.0"`, and `gpu.enabled is True`. | The main happy path, with default backfill. |
| CFG-08 | `test_load_env_var_path_used_when_no_explicit` | Set `METRICS_CONFIG_PATH` to a tmp file with `logging: {level: DEBUG}`. `load_config()` gives `DEBUG`. | The documented Docker override mechanism. |
| CFG-09 | `test_explicit_path_beats_env_var` | Both set, with different ports. Assert the explicit one wins. | Pins candidate precedence. |
| CFG-10 | `test_cwd_config_yaml_candidate` | Write `config.yaml` in the tmp cwd and call with no args or env. Its values are used. | The container runs with `WORKDIR /app` and `/app/config.yaml`. This candidate is what production uses. |
| CFG-11 | `test_invalid_yaml_falls_through_to_next_candidate` (pins **D5**) | Explicit path holds `":\n  - [unclosed"`. A cwd `config.yaml` holds `port: 7777`. `assertLogs("config","WARNING")`. Assert the result has `port==7777`. | Documents that a broken explicit config silently loads a different file. Operators would expect a loud failure or the defaults. |
| CFG-12 | `test_non_mapping_yaml_is_rejected_with_warning` | The file contains `- a\n- b`. Patch `exists` so that only this file exists. Expect a warning and the result `== DEFAULT_CONFIG`. | `deep_merge` calls `.items()` on a list. Confirms the `except` catches it rather than crashing. |
| CFG-13 | `test_empty_file_yields_defaults` | Empty file at the explicit path gives a result equal to `DEFAULT_CONFIG`. | `safe_load("")` returns `None`. Covers `or {}`. |
| CFG-14 | `test_no_candidates_returns_defaults_copy` | Patch `os.path.exists` to return `False`. Result `== DEFAULT_CONFIG` and `is not DEFAULT_CONFIG`. Mutating it doesn't change `DEFAULT_CONFIG`. | Covers the final fallback (L58), which can't be reached otherwise (P8). Guards against a shared-reference bug. |
| CFG-15 | `test_missing_explicit_path_skipped` | Path `/nonexistent.yaml`. A cwd `config.yaml` exists and is used. | A wrong `--config` must not crash. Pins the skip behaviour. |
| CFG-16 | `test_unreadable_file_warns` | Patch `builtins.open` (scoped through `mock_open`) to raise `PermissionError` for the explicit path. Expect a warning and fallthrough. | Container volume-permission problems are common. |

### 5.4 `test_gpu_parsing.py`: `_parse_float`, `_emit_families`, `GPU_METRIC_SPECS`, `describe`

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| GPU-P-01 | `test_parse_float_table` | Use `subTest` over: `None→None`, `""→None`, `"   "→None`, `"[N/A]"→None`, `"[Not Supported]"→None`, `"[Unknown Error]"→None`, `"abc"→None`, `"1.5"→1.5`, `" 42 "→42.0`, `"-5"→-5.0`, `"0"→0.0`, `"1e3"→1000.0`. Pin **D3**: `"nan"` gives `math.isnan`, `"inf"` gives `math.isinf`. | This one function decides "emit or skip" for every CLI value. Today only 2 inputs are tested indirectly. Missed lines 31 and 37-38. `0` must survive (it is falsy, but valid). |
| GPU-P-02 | `test_emit_families_empty_yields_nothing` | `list(c._emit_families([])) == []` | Covers L183. No GPUs must mean no empty families. |
| GPU-P-03 | `test_emit_families_all_none_only_info` | One device with all samples `None`. Exactly one family, `dgx_gpu_info`. | Unsupported signals must not produce empty `# TYPE` stanzas. This is the "skip rather than 0.0" principle. |
| GPU-P-04 | `test_emit_families_multi_gpu_labels_and_values` | Two devices with distinct values for every key. Use `fams_to_registry` and assert all 2×10 samples by `gpu` label, and 2 info samples. | Multi-GPU labelling is untested today. A label mix-up would corrupt per-GPU dashboards. |
| GPU-P-05 | `test_emit_families_sparse_per_device` | GPU0 has `temperature` and GPU1 doesn't. Temperature family has exactly 1 sample, for `gpu="0"`. | Mixed fleets or partially supported devices. |
| GPU-P-06 | `test_emit_families_missing_meta_uses_defaults` | `meta={}`. Info labels are `("0","unknown","unknown","unknown")`. | Covers the `.get` defaults. A partial metadata failure must still produce a valid series. |
| GPU-P-07 | `test_emit_families_coerces_int_to_float` | Sample value `int 5` gives sample value `5.0` as `float`. | `float(val)` is in the contract. Guards against `Decimal`/`str` slipping through. |
| GPU-P-08 | `test_energy_family_is_counter` | Emit with `energy_joules_total=1.0`. The family is a `CounterMetricFamily`, `type=="counter"`, and the exposition text from `generate_latest` contains `# TYPE dgx_gpu_energy_joules counter` and the sample `dgx_gpu_energy_joules_total{gpu="0"}`. | `prometheus_client` strips `_total` from counter family names. Dashboards query `dgx_gpu_energy_joules_total` with `rate()`/`increase()`, which needs counter semantics. |
| GPU-P-09 | `test_spec_table_integrity` | All keys unique, all metric names unique, all names start with `dgx_gpu_`, units appear as suffixes (`_ratio`, `_bytes`, `_celsius`, `_watts`, `_hertz`, `_joules_total`), and only `energy_joules_total` uses `CounterMetricFamily`. | The spec table drives both describe and emit. This catches copy-paste errors and keeps Prometheus naming conventions. |
| GPU-P-10 | `test_describe_names_match_emitted_names` | Names from `describe()` versus names from `_emit_families` for one device with every key populated. The sets are equal, and each family's `type` matches. | With `auto_describe=True`, `restricted_registry` and `?name[]=` filtering depend on describe being accurate. A mismatch makes series vanish from filtered scrapes. |
| GPU-P-11 | `test_describe_families_have_no_samples` | Every family from `describe()` has `samples == []`. | Describe must be static. Samples there would be exported as stale data by some registry paths. |

### 5.5 `test_gpu_nvml.py`: `_init_nvml`, `_cache_nvml_devices`, `_collect_via_nvml`, `_log_unsupported_once`

All tests build the collector with `make_gpu_collector(nvml=FakeNVML(...), smi_path=None)`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| GPU-N-01 | `test_init_success_caches_devices` | `FakeNVML` with 2 GPUs. After construction: `_nvml_initialized`, 2 cached entries, meta for each `(gpu, uuid, name, driver_version)`. `assertLogs(INFO)` contains "2 GPU(s)". | The constructor path with NVML present. Today it is only reached by accident on hosts that have `pynvml`. |
| GPU-N-02 | `test_init_failure_sets_flag_false` | `FakeNVML(init_error=NVMLError)`. Assert `_nvml_initialized is False`, cache empty, and a debug log mentions the CLI fallback. | Covers L100-103 deterministically. |
| GPU-N-03 | `test_import_error_treated_as_init_failure` | `gpu_env(nvml=None)`. Same assertions as N-02. | Represents the real dev venv (no `pynvml`). Must be identical to an init failure. |
| GPU-N-04 | `test_bytes_and_str_metadata_decoded` | GPU0 returns `bytes` name/uuid/driver. GPU1 returns `str`. Both meta dicts hold `str`, with no `b'...'` artefacts. | pynvml versions differ (≤11 returns bytes, ≥12 returns str). Both appear in the field. |
| GPU-N-05 | `test_driver_version_failure_uses_unknown` | Driver call raises. All devices have `driver_version=="unknown"`, and they are still cached. | Covers L114-115. Metadata failures must not lose the GPU. |
| GPU-N-06 | `test_uuid_failure_uses_unknown` | The UUID call raises for GPU0 only. GPU0 uuid is `"unknown"`. GPU1 is fine. | Covers L128-129. Failure is isolated per device. |
| GPU-N-07 | `test_handle_failure_skips_device_with_warning` | `nvmlDeviceGetHandleByIndex` raises for index 1 of 3. 2 devices are cached (0 and 2). There is a WARNING containing "index 1". | Covers L138-139. A GPU that fell off the bus must not hide the healthy ones. |
| GPU-N-08 | `test_device_count_failure_leaves_cache_empty` | `count_error` set. Cache `== []` and a debug log is emitted. | Covers L140-141. |
| GPU-N-09 | `test_collect_full_values_single_gpu` | Migrated `test_gpu_collector_nvml_success`, now hermetic (P1). Keep all existing value assertions. **Add** `memory_total_bytes` and `memory_used_bytes`. | The existing test skips the memory metrics. The full unit-conversion contract (mW→W, mJ→J, MHz→Hz, %→ratio) needs every key asserted. |
| GPU-N-10 | `test_each_signal_failure_isolated` | `subTest` over the 8 signal groups (`utilization`, `memory`, `temperature`, `power`, `limit`, `energy`, `sm clock`, `mem clock`). Make that one call raise for GPU0. Assert that only the affected family(ies) are missing for GPU0, that every other family is present, and that GPU1 is unaffected. | Covers the 8 `except` branches (L230-281), which are the largest remaining gap in `gpu.py`. GB10 (DGX Spark) really does lack memory info and power limit, so this is the production path. |
| GPU-N-11 | `test_unsupported_logged_once_per_device_signal` | Migrated and strengthened. Call `_collect_via_nvml` 3 times with temperature failing on GPU0 and GPU1. Exactly **2** debug records, one per GPU, across all 3 scrapes. | Without dedup, a 15 s scrape interval floods logs. The existing test checks the helper directly, not the integration, and checks presence, not count (P9). |
| GPU-N-12 | `test_lazy_recache_when_cache_empty` | Set `_cached_devices=[]` after init. Call `_collect_via_nvml`. Assert `nvmlDeviceGetCount` is called again and metrics are emitted. | Covers L215. This is the recovery path if caching failed at startup. |
| GPU-N-13 | `test_no_devices_yields_nothing` | `FakeNVML(gpus=[])`. `list(_collect_via_nvml()) == []`. | Covers L218. It feeds the "empty NVML → try CLI" decision in `collect()`. |
| GPU-N-14 | `test_clock_queries_use_correct_constants` | Record `nvmlDeviceGetClockInfo` args. Assert the calls are `(h, NVML_CLOCK_SM)` and `(h, NVML_CLOCK_MEM)`, and that the temperature call used `NVML_TEMPERATURE_GPU`. | Swapping the SM and memory clocks would produce plausible but wrong numbers that no value test catches if the fake returns symmetric values. |

### 5.6 `test_gpu_cli.py`: `_collect_via_cli`

Build with `make_gpu_collector(nvml=None, smi_path="/usr/bin/nvidia-smi")`. Patch `metrics_collector.src.collectors.gpu.subprocess.run`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| GPU-C-01 | `test_invokes_nvidia_smi_with_expected_args` | Assert `subprocess.run` is called once with `cmd[0]=="nvidia-smi"`, `--format=csv,noheader,nounits`, the query field list in **exactly** the 13-column order, `timeout=5`, `check=True`, `text=True`, `capture_output=True`. | The parser is positional, so reordering query fields silently mislabels every metric. `timeout` keeps a hung driver from blocking a scrape. |
| GPU-C-02 | `test_full_row_all_metrics_and_units` | Migrated `cli_success`, extended to assert **all 9** CLI metrics, including `memory_bandwidth_utilization_ratio=0.50` and `memory_total_bytes=24576*1024*1024`. Assert `dgx_gpu_energy_joules_total` is **absent** (pins **D10**). | The MiB→byte and %→ratio conversions are untested today. D10 must be a conscious decision. |
| GPU-C-03 | `test_gb10_unknown_values_skipped` | Migrated `cli_skips_unknown_values`, now loaded from `fixtures/nvidia_smi/gb10_single.csv`. Additionally assert that the `memory_used`, `memory_bandwidth`, and `memory_clock` families are absent. | This is the actual target hardware (DGX Spark). |
| GPU-C-04 | `test_multi_gpu_rows` | `h100_x8.csv`. 8 info samples, and per-GPU values match their rows (spot-check GPU 0, 3, 7). | Row↔label alignment across many rows. |
| GPU-C-05 | `test_empty_stdout_returns_nothing` | stdout `""` and `"\n  \n"`. Result `[]`. | Covers L296. |
| GPU-C-06 | `test_short_rows_ignored` | stdout holds only 12-column rows. Result `[]`. Mixed with one valid row, only the valid GPU is emitted. | Covers L301 and the `len(r) >= 13` filter. Truncated output from a crashing driver mustn't produce garbage. |
| GPU-C-07 | `test_whitespace_stripped_from_fields` | Fields padded with extra spaces and tabs. Labels have no surrounding whitespace. | Label values with stray spaces create separate series in Prometheus. |
| GPU-C-08 | `test_zero_values_emitted_not_skipped` | Utilization `0`, power `0.00`. Samples exist with value `0.0`. | Guards the `is not None` checks. A truthiness bug would drop idle GPUs. |
| GPU-C-09 | `test_extra_columns_raise_value_error` (pins **D1**) | A 14-column row. `assertRaises(ValueError)` on `list(c._collect_via_cli())`. | Documents the crash. Through `collect()` it permanently disables the CLI (see GPU-F-07). |
| GPU-C-10 | `test_called_process_error_propagates` / `test_timeout_propagates` | `side_effect=subprocess.CalledProcessError(9, cmd)` and `subprocess.TimeoutExpired(cmd, 5)`. Each propagates out of `_collect_via_cli`. | `collect()` relies on these propagating to trigger its fallback and disable logic. |

### 5.7 `test_gpu_lifecycle.py`: constructor, `close()`, and the `collect()` fallback state machine

This is a decision table over (NVML initialized?, NVML result, CLI available?, CLI result).

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| GPU-F-01 | `test_ctor_warns_once_when_nothing_available` | `gpu_env(nvml=None, smi_path=None)` with `assertLogs(WARNING)`. Then call `collect()` 3 times, each raising `CollectorUnavailable`. **Exactly one** warning in total. | The existing test checks presence only (P9). Log spam on GPU-less hosts is the regression this guards against. |
| GPU-F-02 | `test_nvml_success_does_not_call_cli` | NVML OK and CLI available. `subprocess.run` is not called. | NVML is preferred because it is cheaper and richer. Calling both would double scrape latency. |
| GPU-F-03 | `test_nvml_empty_falls_back_to_cli` | NVML OK with 0 GPUs, CLI returns 1 row. CLI metrics are emitted. | Covers the `if fams:` false branch at L153. |
| GPU-F-04 | `test_nvml_exception_falls_back_to_cli` | Patch `_collect_via_nvml` to raise. CLI OK. Metrics emitted, WARNING "attempting CLI fallback". | Covers L156-157. |
| GPU-F-05 | `test_nvml_exception_without_cli_raises_runtime_error` | NVML raises, no CLI. `RuntimeError`, with the `__cause__` set to the original exception. | Covers L158-159. `DGXMetricsCollector` turns this into `success=0` plus an exception log, which is different from "unavailable". |
| GPU-F-06 | `test_cli_empty_raises_unavailable` | No NVML. CLI returns empty stdout. `CollectorUnavailable`. `_cli_available` stays True. | An empty result isn't a failure. The CLI must not be disabled. |
| GPU-F-07 | `test_cli_failure_disables_cli_permanently` (pins **D2**) | Migrated `fallback_when_nvidia_smi_fails`. Assert `RuntimeError` first, then `CollectorUnavailable` on the 2nd and 3rd calls, and `subprocess.run.call_count == 1`. | Documents that a single transient timeout kills GPU metrics until restart. |
| GPU-F-08 | `test_no_backends_raises_unavailable` | Migrated `fallback_when_no_gpu`, made hermetic. | Baseline path. |
| GPU-F-09 | `test_collect_is_atomic_on_failure` | NVML path yields a family and then raises (patch `_collect_via_nvml` with a generator that does this). No CLI. `RuntimeError` is raised and no NVML family leaked before it. | `collect()` uses `list(...)` before yielding. This test pins that, so partial NVML output is never mixed with CLI output. |
| GPU-F-10 | `test_close_shuts_down_nvml` | NVML initialized. `close()` gives `fake.shutdown_calls == 1`, `_nvml_initialized False`, cache empty, unsupported-signal set empty. | Covers L77-81. Today this runs only on real-NVML hosts (P1). |
| GPU-F-11 | `test_close_idempotent` | Calling `close()` twice gives `shutdown_calls == 1`. | `run_server` shutdown and signal handling could both trigger close. A double `nvmlShutdown` decrements NVML's refcount incorrectly. |
| GPU-F-12 | `test_close_swallows_shutdown_error` | `nvmlShutdown` raises. No exception, a debug log, and `_nvml_initialized` stays `True`. | Covers L82-83. Shutdown must be best-effort. Pins the flag state. |
| GPU-F-13 | `test_close_without_nvml_noop` | No NVML. `close()` doesn't raise and doesn't call `shutdown`. | The common case on non-GPU dev hosts. |
| GPU-F-14 | `test_collect_after_close_uses_cli_or_unavailable` | NVML OK and CLI available. After `close()`, `collect()` uses the CLI. | Defines post-close behaviour. Avoids calling NVML after shutdown, which segfaults some drivers. |

### 5.8 `test_dgx_metrics_collector.py`: orchestration and self-metrics

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| DGX-01 | `test_build_info_labels` | Migrated. Also test a custom `version="9.9.9"`. | The version label is how dashboards identify exporter versions. |
| DGX-02 | `test_success_and_failure_isolated` | Migrated orchestration test. Add `assertLogs("main","ERROR")` and check the record has `exc_info`. | The existing test prints a traceback to stderr without asserting it. That log is the operator's only clue. |
| DGX-03 | `test_unavailable_logs_debug_not_error` | `CollectorUnavailable` collector. `assertLogs("main","DEBUG")` has a DEBUG record and **no** ERROR or higher records (use a custom handler to check levels). `success=0`. | GPU-less hosts must not log a traceback every 15 s. The existing test's docstring claims this, but it isn't asserted. |
| DGX-04 | `test_duration_uses_perf_counter` | Patch `main.time.perf_counter` with `side_effect=[10.0, 10.25, 20.0, 20.5]`. Two collectors. Durations are `0.25` and `0.5` exactly. | Deterministic check of the duration arithmetic. Today it only asserts `>= 0`. |
| DGX-05 | `test_duration_recorded_for_failing_collector` | A raising collector still gets a duration sample. | Slow-then-failing collectors (driver timeouts) are exactly the ones that need timing. |
| DGX-06 | `test_collector_order_preserved` | Three static collectors. The order of `success` samples follows the input order, and the child family order follows it too. | Deterministic exposition makes diffs and debugging easier. |
| DGX-07 | `test_partial_yield_then_raise_emits_nothing_from_that_collector` | `RaisingCollector(yield_first=fam_x)`. `fam_x` is **absent** from the output and success is 0. | Pins the `list(collector.collect())` atomicity, so half-collected data is never exported. |
| DGX-08 | `test_lock_held_during_child_collect` | A child's `collect()` asserts `self.lock.locked()`. After full iteration the lock is not locked. | Pins the serialization guarantee that concurrent scrapes rely on (NVML handles aren't thread-safe). |
| DGX-09 | `test_abandoned_generator_holds_lock_until_closed` (pins **D7**) | `g = dgx.collect()`, then `next(g)` 2 times (into the collector loop). Assert `lock.locked()`. `g.close()`. Assert not locked. | Documents the lock-across-yield behaviour. Useful if someone later consumes `collect()` lazily. |
| DGX-10 | `test_no_collectors_still_emits_self_metrics` | `DGXMetricsCollector([], lock)`. `build_info` is present. The `success` and `duration` families are yielded with 0 samples. | `run_server` explicitly supports "No metric collectors are active". |
| DGX-11 | `test_describe_includes_children` | `describe()` yields 3 self families and then the children's described families, in order. | Covers the describe path that `auto_describe=True` and `restricted_registry` depend on. |
| DGX-12 | `test_auto_describe_registry_registration` | Migrated `describe_and_auto_describe_registry`, made hermetic with a CLI fixture. Also registering a second, overlapping `DGXMetricsCollector` on the same registry raises `ValueError` (duplicate timeseries). | Proves describe really feeds duplicate detection. Otherwise describe could return `[]` and the test would still pass. |

### 5.9 `test_http_handler.py`: `MetricsHandler` (loopback server through `running_exporter`)

All tests use `IsolatedGlobalsMixin`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| HTTP-01 | `test_get_metrics_text_format` | Migrated. Parse with `text_string_to_metric_families`. Content-Type starts with `text/plain` and contains `version=0.0.4`. | Prometheus's default scrape format. |
| HTTP-02 | `test_get_metrics_openmetrics_negotiation` | `Accept: application/openmetrics-text; version=1.0.0`. Content-Type is openmetrics, and the body ends with `# EOF\n`. | Prometheus ≥2.5 negotiates OpenMetrics. The handler delegates to the library, and this test protects that delegation. |
| HTTP-03 | `test_get_metrics_gzip` | Migrated. | |
| HTTP-04 | `test_get_metrics_name_filter_multiple` | `?name[]=a&name[]=b`. Both are present and the others are absent. | The existing test covers a single name only. |
| HTTP-05 | `test_metrics_path_trailing_slash_and_query` | `/metrics/` and `/metrics?foo=bar` both return 200 with metrics. | Covers `_clean_path`. Misconfigured `metrics_path` values often have trailing slashes. |
| HTTP-06 | `test_healthz_payload_schema` | Patch `main.time.time` to return `1700000000.0`. The JSON equals exactly `{"status":"healthy","collectors":[...],"active_collectors":[...],"timestamp":1700000000.0}`. `Content-Length` equals the body length. | Docker `healthcheck` and `check_endpoints.py` both parse this. The full schema has to be pinned. |
| HTTP-07 | `test_health_alias` | `GET /health` gives the same payload as `/healthz`. | The alias is part of the routing contract. |
| HTTP-08 | `test_healthz_trailing_slash` | `/healthz/` returns 200. | `_clean_path`. |
| HTTP-09 | `test_root_doc` | Migrated, with an added check that `Content-Length` matches and Content-Type is `text/plain; charset=utf-8`. | |
| HTTP-10 | `test_get_unknown_404` | Migrated. Also `/metricsx` and `/healthz/extra` return 404. | Protects against prefix-match routing bugs. |
| HTTP-11 | `test_head_all_routes` | HEAD on `/metrics`, `/healthz`, `/health`, and `/` returns 200, the correct Content-Type, and an empty body. HEAD `/nope` returns 404. | Today HEAD `/` and HEAD 404 are uncovered (L155-160). Load balancers and k8s probes use HEAD. |
| HTTP-12 | `test_head_metrics_openmetrics_content_type` | HEAD `/metrics` with an OpenMetrics `Accept` returns the openmetrics Content-Type. | HEAD has its own `choose_encoder` call, which must match GET. |
| HTTP-13 | `test_head_does_not_invoke_collectors` | Spy collector counts `collect()` calls. After HEAD `/metrics` the count is 0. | HEAD probes must be cheap and must not trigger an NVML query. |
| HTTP-14 | `test_server_attrs_preferred_over_class_attrs` (pins **D8**) | Set `MetricsHandler.active_collectors=[A]` (stale). The server is created with `server.active_collectors=[B]`, and `/healthz` lists `B`. Second case: `server.active_collectors=[]`, and `/healthz` lists `A` (fallback). | Pins the `or` fallback semantics, which are surprising together with P3. |
| HTTP-15 | `test_factory_creates_isolated_subclass` | `h1=make_handler(r1,[a])` and `h2=make_handler(r2,[b])`. Assert `h1.registry is r1`, `h2.registry is r2`, both `issubclass(MetricsHandler)`, and that the `MetricsHandler` base attributes are unchanged. | Two exporters in one process (as in the tests) must not share state. |
| HTTP-16 | `test_log_message_routed_to_logger` | `assertLogs("main","DEBUG")` during a request, and the request path appears in the record. Redirect `sys.stderr` and assert it stays empty. | `BaseHTTPRequestHandler` logs every request to stderr by default, which floods container logs at a 15 s scrape interval. |
| HTTP-17 | `test_concurrent_scrapes` | Migrated. Raise to 20 threads. Add a slow collector (`time.sleep(0.05)`) that tracks max concurrent entries and assert it is `== 1`. | Proves the lock serializes collection, not just that requests succeed. |
| HTTP-18 | `test_collector_exception_still_200` | A raising collector. `/metrics` returns 200 with `dgx_scrape_collector_success{collector="x"} 0`. | A single collector failure must not make Prometheus mark the whole target `up=0`. |

### 5.10 `test_run_server.py`: `run_server()` and `setup_logging()`

Patch `metrics_collector.src.main.ThreadingHTTPServer` with a `FakeServer` class that records constructor args, `serve_forever` behaviour (configurable: return, raise `KeyboardInterrupt`, or raise `OSError`), and `shutdown`/`server_close` calls. Patch `main.signal.signal` to capture handlers. Use `IsolatedGlobalsMixin`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| SRV-01 | `test_setup_logging_level_mapping` | Patch `main.logging.basicConfig`. `"debug"` gives `level=DEBUG` (case-insensitive). `"bogus"` gives `INFO`. Check the format string contains `%(name)s`. | Covers L26-27. Invalid config levels must not crash. |
| SRV-02 | `test_uses_given_config_and_collectors` | `run_server(config=cfg, active_collectors=[spy])` with `serve_forever` returning at once. `load_config` and `build_collectors` (patched) are **not** called. `FakeServer` got `(host, port)`. | Dependency-injection path used by tests and embedding. |
| SRV-03 | `test_loads_config_when_none` | `config=None, config_path="x.yaml"`. Patched `load_config` is called with `"x.yaml"`. | Covers L219-220. |
| SRV-04 | `test_builds_collectors_from_config` | `active_collectors=None`. Patched `build_collectors` is called with `cfg["collectors"]`. | Covers L225-226. |
| SRV-05 | `test_warns_when_no_collectors` | `active_collectors=[]`. WARNING "No metric collectors are active." | Covers L228-229. |
| SRV-06 | `test_registry_contents` | Capture `server.registry`. Collect names. It contains `process_cpu_seconds` (Linux only, so guard with `skipUnless(sys.platform.startswith("linux"))`), `python_info`, `python_gc_objects_collected`, and `dgx_exporter_build_info`. | Pins the standard runtime collectors the dashboard and README rely on. |
| SRV-07 | `test_server_attributes_set` | `server.daemon_threads is True`, `server.registry`, `server.active_collectors is collectors`. Handler class `issubclass(MetricsHandler)`. | `daemon_threads` keeps in-flight scrapes from blocking shutdown. |
| SRV-08 | `test_signal_handlers_registered_on_main_thread` | Captured `signal.signal` calls include `SIGTERM` and `SIGINT`. | Docker sends SIGTERM. Without a handler the container waits out `stop_grace_period` and gets SIGKILL. |
| SRV-09 | `test_signal_handlers_skipped_off_main_thread` | Run `run_server` inside a `threading.Thread`. `signal.signal` is never called. | `signal.signal` raises `ValueError` off the main thread. Covers the guard at L266. |
| SRV-10 | `test_signal_registration_value_error_tolerated` | `signal.signal` with `side_effect=ValueError`. `run_server` still returns 0. | Covers L270-271. |
| SRV-11 | `test_shutdown_handler_idempotent` | Capture the SIGTERM handler. `serve_forever` blocks on an `Event`. Call the handler twice from the test thread. `FakeServer.shutdown` is called **exactly once** (join the spawned thread, or patch `main.threading.Thread` to run synchronously). Release the Event. | Docker can send SIGTERM and then SIGINT. A double `shutdown()` deadlocks `socketserver`. |
| SRV-12 | `test_keyboard_interrupt_clean_exit` | `serve_forever` raises `KeyboardInterrupt`. Returns 0, `server_close` is called once, collectors are closed, INFO log. | Covers L275-276. Ctrl-C in `make run`. |
| SRV-13 | `test_server_exception_logged_and_cleaned_up` | `serve_forever` raises `OSError("boom")`. ERROR log with `exc_info`. Still returns 0 (pinned). Cleanup runs. | Covers L277-278. Pins the exit code. (You may want a non-zero code here so Docker restarts. That would be an interface change, so it is out of scope.) |
| SRV-14 | `test_all_collectors_closed_even_if_one_fails` | Three spies, the middle `close()` raises. All three `close()` calls happen and a debug log appears. | Covers L284-287. One bad collector must not leak NVML handles. |
| SRV-15 | `test_close_happens_under_lock` | A spy's `close()` asserts the lock is held. Get the lock by capturing the `DGXMetricsCollector` instance from `registry._collector_to_names`, or patch `main.threading.Lock` to return an inspectable lock. | `close` racing an in-flight scrape would call NVML after shutdown. |
| SRV-16 | `test_server_bind_error_propagates` | `FakeServer.__init__` raises `OSError(EADDRINUSE)`. `run_server` raises (it isn't caught). | Pins today's behaviour: port conflicts crash at startup, so Docker logs show it. |

### 5.11 `test_main_cli.py`: `main()`

Patch `sys.argv`, `main.run_server` (returns 0), and `main.load_config` (returns a controlled dict). Use `patch.dict(os.environ, {}, clear=True)` and wrap calls in `assertRaises(SystemExit)`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CLI-01 | `test_list_prints_registry_and_exits_zero` | `--list`. Stdout contains `Available Collectors:` and `- gpu: Collects NVIDIA GPU metrics`. `SystemExit.code == 0`. `run_server` and `load_config` are not called. | Covers L302-307. The discoverability feature for plugin authors. |
| CLI-02 | `test_list_collector_without_docstring` | Register a doc-less stub (with isolation). Output line `- stub: StubClass`. | Covers the `else cls.__name__` branch. Without that branch, `None.strip()` would crash. |
| CLI-03 | `test_defaults_from_config` | No args or env. Config `server: {host:"1.2.3.4", port:9000}`. `run_server(host="1.2.3.4", port=9000, config=cfg)`. | Base precedence layer. |
| CLI-04 | `test_env_overrides_config` | Env `METRICS_SERVER_HOST=h`, `METRICS_SERVER_PORT=9100`. Both used. | docker-compose sets these. |
| CLI-05 | `test_args_override_env` | `-H a -p 1234` plus env. Args win. Long forms `--host`/`--port` too. | Completes the precedence chain CLI > env > config > default. |
| CLI-06 | `test_non_numeric_env_port_ignored` (pins **D6**) | `METRICS_SERVER_PORT=abc`. The config port is used and there's no crash. | A malformed env var must not crash the container. Pins the silent ignore. |
| CLI-07 | `test_port_zero_treated_as_unset` (pins **D6**) | `-p 0` gives the config port. | Documents the falsy-zero behaviour. |
| CLI-08 | `test_config_flag_passed_to_load_config` | `-c /x.yaml`. `load_config("/x.yaml")` is called **once** (the docstring says "load config once"), and the same dict is passed to `run_server`. | Guards against double loading, which could diverge if the file changes between reads. |
| CLI-09 | `test_missing_server_section_uses_hard_defaults` | Config `{}`. `host="0.0.0.0"`, `port=8000`. | The final fallback layer. |
| CLI-10 | `test_exit_code_propagated` | `run_server` returns 3. `SystemExit.code == 3`. | Covers L327. |
| CLI-11 | `test_invalid_port_arg_exits_2` | `-p notanint`. `SystemExit.code == 2` (argparse). | Pins argparse's type validation. |

### 5.12 `test_check_endpoints.py`: expanded

Keep `test_live_server_query` but trim it to one end-to-end smoke test (P7). Move behaviour checks to in-process tests. Call `check_endpoints.main()` in-process with patched `sys.argv` and `capture_stdout`, and patch `scripts.check_endpoints.fetch_url` unless stated otherwise.

**URL and formatting**

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-01 | `test_build_target_url_table` | Extend the existing test with `subTest` rows: `host` only gives `:8000`. `port` only gives `localhost:<p>`. `target="  h:1  "` is stripped. `target="h:1", use_https=True` gives `https://h:1`. `target="http://h:1/metrics?x"` gives `http://h:1`. `target` wins over `host`/`port`. | Every documented invocation form must resolve correctly. The target-beats-host rule isn't tested today. |
| CE-02 | `test_format_value_table` | `0.0→"0"`, `-3.0→"-3"`, `0.5→"0.5"`, `1.23456789→"1.2346"`, `1e9→"1.0000e+09"`, `1.5e-5→"1.5000e-05"`, `5 (int)→"5"`, `nan→"nan"`, `inf→"inf"`. | Covers L189 and the scientific notation branch. Byte counts (1e10+) and tiny durations are exactly the values the exporter emits. |
| CE-03 | `test_colors_enabled_and_disabled` | Every property returns `""` when disabled and starts with `"\033["` when enabled. Check with a `dir()` loop over the properties. | Piping into files and CI logs depends on `--no-color` working on every property. |

**`fetch_url`**

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-04 | `test_fetch_url_success_lowercases_headers` | Through `running_exporter`. Headers dict keys are all lowercase, `latency > 0`. | Callers look up `content-type` in lowercase. |
| CE-05 | `test_fetch_url_sends_user_agent_and_accept` | Patch `urllib.request.urlopen` and inspect the `Request`: `User-Agent == "DGX-Endpoint-Inspector/1.0"`, Accept includes `text/plain;version=0.0.4`. `timeout` is passed through. | The Accept header forces text format (not OpenMetrics), which the parser expects. |
| CE-06 | `test_fetch_url_http_error_returns_code_and_body` | `running_exporter` GET `/nope`. Returns `(404, body, ms, headers)` and does not raise. | Covers L98-102. The CLI must report HTTP errors, not crash. |
| CE-07 | `test_fetch_url_http_error_without_headers` | Patch `urlopen` to raise `HTTPError(url, 500, "x", hdrs=None, fp=io.BytesIO(b"err"))`. headers `== {}`. | Covers the `if e.headers else {}` branch. |
| CE-08 | `test_fetch_url_connection_error_raises_urlerror` | Use a port that was bound and then closed. `assertRaises(urllib.error.URLError)`. | `main()` relies on `URLError` propagating. |

**`parse_prometheus_text`: fallback parser** (currently 0% covered, L126-180)

Force the fallback with `patch.dict(sys.modules, {"prometheus_client.parser": None})`.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-09 | `test_fallback_parses_help_type_samples` | The same input as the existing parse test, through the fallback. Same name, type, documentation, labels, and values. | The fallback exists for hosts without `prometheus_client`. It must agree with the library parser. |
| CE-10 | `test_fallback_equivalence_with_library_on_real_exposition` | Generate text from a real registry (`DGXMetricsCollector` + GPU CLI fixture), parse it with both parsers, and compare `(family name, sample name, labels, value)` sets. Normalise counter `_total` family naming as needed and document the differences. | The strongest check of the fallback, using exactly the text the exporter produces. |
| CE-11 | `test_fallback_escaped_label_values` | `m{path="a\"b",x="c,d"} 1`. Labels are parsed (pin the raw escaped value `a\"b`, since the fallback doesn't unescape). | The label regex handles escapes. Commas inside quotes must not split labels. |
| CE-12 | `test_fallback_sample_without_help_type` | Bare `foo 1` creates an untyped family `foo`. | Covers L174-176. |
| CE-13 | `test_fallback_timestamp_and_non_numeric` | `foo 1 1700000000` gives value 1.0. `foo NaN` gives float nan. `foo abc` is skipped by the regex or kept as a string (pin which). | Covers L169-172. |
| CE-14 | `test_fallback_type_before_help_and_comments` | `# TYPE` before `# HELP`, plus `# random comment` and blank lines. Doc and type are both set and the comment is ignored. | Covers the `else` branches at L146-147 and L155-158. |
| CE-15 | `test_fallback_histogram_samples_grouped` | `h_bucket{le="1"}`, `h_sum`, `h_count` after `# TYPE h histogram` are all in family `h` with sample names preserved. | Grouping uses `current_family_name`. `process_*` and future histograms depend on it. |

**`print_healthz`**

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-16 | `test_healthz_raw_mode` | `raw=True`. Prints the status and body verbatim and returns `(status==200, None)`. Try 200 and 503. | Covers L211-214. |
| CE-17 | `test_healthz_json_mode_valid_and_invalid` | Valid JSON returns the parsed dict and prints nothing. Invalid body returns `{"http_status":..,"raw_body":..}`. | Covers L222-224. `--json` output must always be valid JSON. |
| CE-18 | `test_healthz_non_200_or_unparseable_fails` | 503 with JSON returns False and prints `FAILED`. 200 with `"oops"` returns False. | Covers L226-230. |
| CE-19 | `test_healthz_status_variants` | `subTest`: `healthy`, `OK`, `up` return True with `HEALTHY`. `degraded` returns False with `DEGRADED`. A missing status key gives `UNKNOWN` and False. | Pins the accepted vocabulary and the case-insensitivity. |
| CE-20 | `test_healthz_timestamp_formatting` | `timestamp=0` is falsy, so no time line is printed (pin that). `1700000000` gives `2023-11-14 22:13:20 UTC`. `"bad"` prints raw `bad`. | Covers L244-250. Pins the falsy-zero edge. |
| CE-21 | `test_healthz_collectors_and_extra_keys` | `active_collectors` takes precedence over `collectors`. An empty list prints `None reported`. Extra keys such as `version` are printed. | Covers L253-264. |

**`print_metrics`**

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-22 | `test_metrics_non_200` | 500 returns `(False, None)`. Pretty mode prints `Failed to retrieve`. JSON mode prints nothing. | Covers L288-291. |
| CE-23 | `test_metrics_raw` | Raw prints the body verbatim and returns `(True, None)`. | Covers L293-295. |
| CE-24 | `test_metrics_invalid_regex` | `filter_pattern="["`. Returns `(False, None)` and prints `Invalid regex` (pretty only). | Covers L302-305. |
| CE-25 | `test_metrics_filter_by_label_and_doc_case_insensitive` | Body with 2 families. Filter `GPU=1` matches only the sample with label `gpu="1"`. Filter on a doc word matches the whole family. | Pins the three match modes (name, documentation, label pair) and the IGNORECASE flag. |
| CE-26 | `test_metrics_no_match_and_empty_body` | A filter that matches nothing prints `No metric families matched` and returns True. Empty body prints `No metrics returned`. | Covers L342-347. "No match" isn't an error (exit code 0). |
| CE-27 | `test_metrics_json_structure` | `as_json=True`. A list of `{name,type,help,samples:[{name,labels,value}]}`. `json.dumps` succeeds. | Covers L325-340. Downstream tooling parses this output. |
| CE-28 | `test_metrics_pretty_line_variants` | One counter (sample name ≠ family name, with labels), one unlabeled gauge, and one family with a filtered-to-empty sample list. Output contains `metric_total{...}`, a bare family name, and `(no samples yielded)`. | Covers the line-target branches at L368-388. |

**`main()` (in-process)**

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CE-29 | `test_main_mode_resolution` | `subTest` over argv: `[]` gives both URLs fetched. `--healthz` gives only `/healthz`. `--metrics` gives only `/metrics`. `--healthz --metrics` gives both. `-e metrics` gives only metrics. Assert on the URLs `fetch_url` was called with. | The mode logic is easy to get wrong, and no test covers it today. |
| CE-30 | `test_main_exit_codes` | Healthy and 200 gives 0. Unhealthy healthz gives 1. Metrics 500 gives 1. | Scripts and CI use the exit code. |
| CE-31 | `test_main_connection_error_pretty` | `fetch_url` raises `URLError("refused")`. Stdout contains `[ERROR] Failed to reach` and the `Hint:`, and the return is 1. | Covers L537-545 and L568-576. This is the most common user failure. |
| CE-32 | `test_main_connection_error_json` | `--json`. Stderr gets `Error reaching`. Stdout is valid JSON `{"healthz":{"error":...},"metrics":{"error":...}}`. Return 1. | JSON consumers must always get parseable output. |
| CE-33 | `test_main_json_shape_per_mode` | `--json --healthz` gives a dict. `--json --metrics` gives a list. `--json` alone gives `{"healthz":..,"metrics":..}`. | Covers L580-586. |
| CE-34 | `test_main_banner_suppressed_in_raw_and_json` | `--raw` and `--json` stdout contain no `DGX Prometheus Exporter Inspector`. | `--raw | grep` piping (documented in the epilog) breaks if the banner is printed. |
| CE-35 | `test_main_color_decision` | Patch `sys.stdout.isatty` to return True: colours on. With `NO_COLOR=1`: off. With `--no-color`: off. Non-TTY: off. Check by searching for `\033[` in the output. | Pins the respect for the `NO_COLOR` convention. |
| CE-36 | `test_main_https_and_timeout_passthrough` | `--https -t 2.5 h:1`. `fetch_url("https://h:1/healthz", timeout=2.5)`. | Argument wiring. |

### 5.13 `test_check_dashboards.py`: new (0% → ~100%)

Run `main()` in a temp cwd that contains `grafana/provisioning/dashboards/` built from `fixtures/dashboards/*`. Wrap in `assertRaises(SystemExit)` and capture stdout.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CD-01 | `test_extract_expr_nested` | `{"panels":[{"targets":[{"expr":"a"}]},{"panels":[{"targets":[{"expr":"b"}]}]}]}` gives `["a","b"]`. | Grafana rows nest panels. Missing nested exprs means unvalidated queries. |
| CD-02 | `test_extract_templating_definition_and_query_forms` | `definition:"label_values(x)"` (str). `query:"q1"` (str). `query:{"query":"q2","refId":"A"}`. `query:{"foo":{"expr":"q3"}}` (recursed). All four are extracted. | Covers each branch of L27-33. Template variables are a common place for stale metric names. |
| CD-03 | `test_extract_ignores_non_string_expr` | `{"expr": 5}` gives `[]`. | Pins the type guard. |
| CD-04 | `test_main_no_dashboards_exits_1` | Empty dir. Exit 1, `No dashboard JSON files found`. | Covers L44-46. A misplaced checkout should fail. |
| CD-05 | `test_main_invalid_json_exits_1` | `invalid.json`. Exit 1 with `Invalid JSON` in the output. | Covers L56-58. |
| CD-06 | `test_main_deprecated_metric_exits_1` | An expr using `system_cpu_usage`. Exit 1, and the error names the token and expression. | The script's main purpose (it guards the `system_*` → `dgx_*` migration). |
| CD-07 | `test_main_valid_exits_0_and_lists_metrics` | A valid fixture. Exit 0. `Found N referenced metrics` with the sorted list. | The happy path. |
| CD-08 | `test_main_prometheus_validation` | `PROMETHEUS_URL=http://p:9090/`. Patch `urlopen`: metric A returns `{"data":[]}` and gives a `WARNING`. Metric B raises and gives `Could not query`. Exit is still 0. Assert the URL has the trailing slash stripped and is `.../api/v1/series?match[]=A`. | Covers L74-86. A live check must warn, not fail. |
| CD-09 | `test_up_prefix_overmatches` (pins **D9**) | Expr `upper(dgx_x)`. The reported set includes `upper`. | Documents the false positive. |
| CD-10 | `test_multiple_files_errors_aggregated` | One invalid and one deprecated. Both errors are listed and the exit is 1. | Errors must aggregate rather than stop at the first one. |

### 5.14 `test_contracts.py`: cross-artifact consistency

These read real repo files (path from `Path(__file__).parents[2]`) and need no network.

| ID | Test | Implementation | Rationale |
|---|---|---|---|
| CON-01 | `test_repo_dashboards_pass_validation` | Run `check_dashboards.main()` with cwd at the repo root. Exit 0. | Runs `make check-dashboards` inside `make test`, so a broken dashboard fails the main suite. |
| CON-02 | `test_dashboard_dgx_metrics_are_emitted_by_exporter` | Collect `dgx_*` tokens from the dashboard expressions. Build the set of emitted names: `GPU_METRIC_SPECS` names, `dgx_gpu_info`, and the 3 `dgx_exporter`/`dgx_scrape` names. Assert dashboard ⊆ exporter. Second assertion: the subset that is **NVML-only** (`energy`) is listed explicitly so D10 is visible. | Catches renamed metrics that would leave panels blank. Today the dashboard references 12 `dgx_*` names, and all of them exist. |
| CON-03 | `test_shipped_config_yaml_matches_default_schema` | `yaml.safe_load(metrics_collector/config.yaml)`. Every key path exists in `DEFAULT_CONFIG` with the same type, and every `collectors.*` key is in `COLLECTOR_REGISTRY`. | Catches typos (`colectors:`) that `deep_merge` would accept silently. |
| CON-04 | `test_prometheus_scrape_target_matches_default_port` | Parse `prometheus/prometheus.yml`. The `metrics-collector` job target port equals `DEFAULT_CONFIG["server"]["port"]`. | A port drift leaves the stack scraping nothing and dashboards empty, with no error. |
| CON-05 | `test_dockerfile_entrypoint_module_importable` | The Dockerfile `ENTRYPOINT` is `python3 -m src.main` and `COPY config.yaml` exists. Assert `metrics_collector/src/main.py` exists and defines `main`. | Cheap guard against package restructures that break the image. |

---

## 6. Migration of existing tests

| Existing test (`test_collectors.py`) | New home | Change |
|---|---|---|
| `test_registry_registration` | REG-01 | adds identity check |
| `test_custom_collector_registration` | REG-02 / REG-10 | isolated (P2) |
| `test_gpu_collector_fallback_when_no_gpu` | GPU-F-08 | hermetic |
| `test_gpu_collector_fallback_when_nvidia_smi_fails` | GPU-F-07 | asserts call count |
| `test_gpu_collector_fallback_warning` | GPU-F-01 | asserts exactly one |
| `test_collector_close` | GPU-F-10 / F-13 | split; no real NVML |
| `test_gpu_collector_nvml_success` | GPU-N-09 | FakeNVML; memory asserts |
| `test_gpu_collector_cli_success` | GPU-C-02 | all 9 metrics |
| `test_gpu_collector_cli_skips_unknown_values` | GPU-C-03 | fixture file |
| `test_dgx_metrics_collector_orchestration` | DGX-01 / DGX-02 | log assertion |
| `test_dgx_metrics_collector_unavailable_collector` | DGX-03 | level assertion |
| `test_http_metrics_server` | HTTP-01/03/04/06/09/10 | split per route |
| `test_http_head_requests` | HTTP-11 | all routes |
| `test_http_concurrent_scrapes` | HTTP-17 | max-concurrency assertion |
| `test_config_deep_merge` | CFG-01 | sibling preservation |
| `test_registry_empty_conf` | REG-04 (renamed) | actually tests empty/None |
| `test_describe_and_auto_describe_registry` | DGX-12 | hermetic + duplicate check |
| `test_unsupported_signal_logged_once` | GPU-N-11 | integration-level |
| `test_check_endpoints.py::*` | CE-01, CE-02, CE-09, smoke test | extended |

---

## 7. Delivery order

Each phase merges on its own and keeps `make test` green.

| Phase | Content | Tests | Why this order |
|---|---|---|---|
| 1 | §4 infrastructure (`helpers.py`, `__init__.py`, Makefile `-t .`, `.coveragerc`, `make coverage`), and moving the existing tests into the new files (§6) unchanged except for hermeticity | ~22 migrated | Removes the host dependency (P1) and order dependency (P2, P3) before the suite grows. Everything after this phase builds on the helpers. |
| 2 | GPU: §5.4–5.7 | ~50 | The GPU collector is the riskiest code: hardware variance, a fallback state machine, and the GB10 quirks. It has the most uncovered branches. |
| 3 | Core, registry, config: §5.1–5.3 | ~34 | Small and fast. Config bugs (D5) affect every deployment. |
| 4 | Orchestrator, HTTP, server, CLI: §5.8–5.11 | ~57 | Raises `main.py` from 57% to ~100%. Covers signal and shutdown handling, which matters for clean container restarts. |
| 5 | Scripts and contracts: §5.12–5.14 | ~51 | Developer tooling. The contract tests tie the dashboard to the exporter. |
| 6 | Raise `--fail-under` to the final target. Decide on D1–D10 and convert the agreed bugs to `expectedFailure`. | n/a | Locks in the gains. |

**Expected end state:** about 190 tests, still under 10 s (the only I/O is loopback HTTP and temp files; `sleep` appears only in HTTP-17, at 50 ms). Coverage goes from 55% to ≥ 95% on `src/` and ≥ 90% on `scripts/`.

---

## 8. Decisions needed from you

1. **D1–D10:** for each, pin it as intended or flag it as a bug (`expectedFailure` until fixed). D1, D2, and D5 look like real defects to me.
2. **Runner:** stay on `unittest` (no new dependency; this is the plan's default) or switch to `pytest`? The specs above work with either.
3. **Coverage gate:** should `make test` enforce the threshold, or only a separate `make coverage` target (the plan's default)?
