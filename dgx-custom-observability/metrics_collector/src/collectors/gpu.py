import csv
import io
import logging
import math
import shutil
import subprocess
from typing import Any, Dict, Iterable, List, Optional, Tuple, Type
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily, Metric
from ..core.collector import BaseCollector, CollectorUnavailable
from ..core.registry import register_collector

logger = logging.getLogger("collector.gpu")

# Spec table for GPU metric families: (key, metric_name, documentation, family_class)
GPU_METRIC_SPECS: List[Tuple[str, str, str, Type[Metric]]] = [
    ("utilization_ratio", "dgx_gpu_utilization_ratio", "GPU compute core utilization ratio (0-1).", GaugeMetricFamily),
    ("memory_bandwidth_utilization_ratio", "dgx_gpu_memory_bandwidth_utilization_ratio", "GPU memory bandwidth utilization ratio (0-1).", GaugeMetricFamily),
    ("memory_total_bytes", "dgx_gpu_memory_total_bytes", "Total GPU memory in bytes.", GaugeMetricFamily),
    ("memory_used_bytes", "dgx_gpu_memory_used_bytes", "Used GPU memory in bytes.", GaugeMetricFamily),
    ("temperature_celsius", "dgx_gpu_temperature_celsius", "GPU die temperature in Celsius.", GaugeMetricFamily),
    ("power_usage_watts", "dgx_gpu_power_usage_watts", "GPU power draw in Watts.", GaugeMetricFamily),
    ("power_limit_watts", "dgx_gpu_power_limit_watts", "GPU enforced power limit in Watts.", GaugeMetricFamily),
    ("energy_joules_total", "dgx_gpu_energy_joules_total", "Total GPU energy consumption in Joules.", CounterMetricFamily),
    ("sm_clock_hertz", "dgx_gpu_sm_clock_hertz", "GPU Streaming Multiprocessor (SM) clock frequency in Hertz.", GaugeMetricFamily),
    ("memory_clock_hertz", "dgx_gpu_memory_clock_hertz", "GPU memory clock frequency in Hertz.", GaugeMetricFamily),
]


def _parse_float(v: Optional[str]) -> Optional[float]:
    """Parse string float, returning None if unknown/unsupported (e.g. [N/A], nan, inf)."""
    if v is None:
        return None
    val_str = v.strip()
    if not val_str or val_str.startswith("["):
        return None
    try:
        val = float(val_str)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except (ValueError, TypeError):
        return None


@register_collector("gpu")
class GPUCollector(BaseCollector):
    """
    Collects NVIDIA GPU metrics (utilization, VRAM, temperature, power, energy, clocks)
    using NVML (pynvml) with fallback to nvidia-smi CLI.
    Directly yields Prometheus Metric objects.
    If no compatible CUDA/NVIDIA driver or tools are found, it raises
    CollectorUnavailable and logs a warning once.
    """

    def __init__(self, name: str = "gpu", config: Dict[str, Any] = None):
        super().__init__(name, config)
        self._nvml_initialized = False
        self._has_logged_unavailable = False
        self._cached_devices: List[Tuple[int, Any, Dict[str, str]]] = []
        self._unsupported_nvml_signals: set = set()
        self._cli_available = shutil.which("nvidia-smi") is not None
        self._init_nvml()
        if not self._nvml_initialized and not self._cli_available:
            self.logger.warning("No compatible CUDA or NVIDIA tools/drivers detected; GPU metrics will be unavailable.")
            self._has_logged_unavailable = True

    def describe(self) -> Iterable[Metric]:
        yield GaugeMetricFamily(
            "dgx_gpu_info",
            "NVIDIA GPU device metadata and driver information.",
            labels=["gpu", "uuid", "name", "driver_version"],
        )
        for key, metric_name, doc, fam_cls in GPU_METRIC_SPECS:
            yield fam_cls(metric_name, doc, labels=["gpu"])

    def close(self) -> None:
        """Clean up NVML resources if initialized."""
        self._cached_devices = []
        self._unsupported_nvml_signals.clear()
        if self._nvml_initialized:
            try:
                import pynvml
                pynvml.nvmlShutdown()
                self._nvml_initialized = False
                self.logger.info("NVML shutdown successfully.")
            except Exception as e:
                self.logger.debug("Error during nvmlShutdown: %s", e)

    def _log_unsupported_once(self, signal_name: str, idx: int, exc: Exception) -> None:
        key = (idx, signal_name)
        if key not in self._unsupported_nvml_signals:
            self._unsupported_nvml_signals.add(key)
            self.logger.debug("Failed getting %s for GPU %d (skipping): %s", signal_name, idx, exc)

    def _init_nvml(self) -> bool:
        """Attempt to initialize pynvml library and cache device handles."""
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nvml_initialized = True
            self._cache_nvml_devices()
            self.logger.info("NVML initialized successfully with %d GPU(s).", len(self._cached_devices))
            return True
        except Exception as e:
            self.logger.debug("pynvml initialization failed (%s); will attempt nvidia-smi CLI fallback.", e)
            self._nvml_initialized = False
            return False

    def _cache_nvml_devices(self) -> None:
        """Cache GPU handles and device metadata to avoid repeated queries per scrape."""
        self._cached_devices = []
        try:
            import pynvml
            driver_ver = "unknown"
            try:
                raw_driver = pynvml.nvmlSystemGetDriverVersion()
                driver_ver = raw_driver.decode("utf-8") if isinstance(raw_driver, bytes) else str(raw_driver)
            except Exception as e:
                self.logger.debug("Failed getting driver version: %s", e)

            count = pynvml.nvmlDeviceGetCount()
            for i in range(count):
                try:
                    handle = pynvml.nvmlDeviceGetHandleByIndex(i)
                    raw_name = pynvml.nvmlDeviceGetName(handle)
                    gpu_name = raw_name.decode("utf-8") if isinstance(raw_name, bytes) else str(raw_name)

                    uuid_str = "unknown"
                    try:
                        raw_uuid = pynvml.nvmlDeviceGetUUID(handle)
                        uuid_str = raw_uuid.decode("utf-8") if isinstance(raw_uuid, bytes) else str(raw_uuid)
                    except Exception as e:
                        self.logger.debug("Failed getting UUID for GPU %d: %s", i, e)

                    meta = {
                        "gpu": str(i),
                        "uuid": uuid_str,
                        "name": gpu_name,
                        "driver_version": driver_ver,
                    }
                    self._cached_devices.append((i, handle, meta))
                except Exception as e:
                    self.logger.warning("Failed caching metadata for GPU index %d: %s", i, e)
        except Exception as e:
            self.logger.debug("Error while querying NVML devices for caching: %s", e)

    def collect(self) -> Iterable[Metric]:
        """
        Collect GPU metrics and yield Prometheus Metric objects.
        Raises CollectorUnavailable if no GPU, CUDA driver, or nvidia-smi is available.
        Raises RuntimeError if an active GPU collection method encounters a runtime failure.
        """
        # 1. Try NVML if initialized
        if self._nvml_initialized:
            try:
                fams = list(self._collect_via_nvml())
                if fams:
                    yield from fams
                    return
            except Exception as e:
                self.logger.warning("NVML collection failed: %s; attempting CLI fallback.", e)
                if not self._cli_available:
                    raise RuntimeError(f"NVML collection failed: {e}") from e

        # 2. Try nvidia-smi CLI if available
        if self._cli_available:
            try:
                fams = list(self._collect_via_cli())
                if fams:
                    yield from fams
                    return
            except FileNotFoundError as e:
                self.logger.warning("nvidia-smi binary not found (%s); disabling CLI.", e)
                self._cli_available = False
                raise CollectorUnavailable(f"nvidia-smi binary not found: {e}") from e
            except Exception as e:
                self.logger.warning("nvidia-smi CLI fallback failed (%s); will retry on next scrape.", e)
                raise RuntimeError(f"nvidia-smi collection failed: {e}") from e

        # 3. If no compatible tools or drivers respond, raise CollectorUnavailable
        if not self._has_logged_unavailable:
            self.logger.warning("No compatible CUDA or NVIDIA tools/drivers detected; GPU metrics will be unavailable.")
            self._has_logged_unavailable = True

        raise CollectorUnavailable("No compatible CUDA or NVIDIA tools/drivers detected")

    def _emit_families(self, devices_data: List[Tuple[Dict[str, str], Dict[str, Optional[float]]]]) -> Iterable[Metric]:
        """Build and yield dgx_gpu_info and all configured GPU metric families."""
        if not devices_data:
            return

        # Device info metric
        info_fam = GaugeMetricFamily(
            "dgx_gpu_info",
            "NVIDIA GPU device metadata and driver information.",
            labels=["gpu", "uuid", "name", "driver_version"],
        )
        for meta, _ in devices_data:
            info_fam.add_metric(
                [meta.get("gpu", "0"), meta.get("uuid", "unknown"), meta.get("name", "unknown"), meta.get("driver_version", "unknown")],
                1.0,
            )
        yield info_fam

        # Metrics defined in the spec table
        for key, metric_name, doc, fam_cls in GPU_METRIC_SPECS:
            fam = fam_cls(metric_name, doc, labels=["gpu"])
            has_metric = False
            for meta, samples in devices_data:
                val = samples.get(key)
                if val is not None:
                    fam.add_metric([meta.get("gpu", "0")], float(val))
                    has_metric = True
            if has_metric:
                yield fam

    def _collect_via_nvml(self) -> Iterable[Metric]:
        """Collect metrics directly using cached NVML Python bindings."""
        import pynvml

        if not self._cached_devices:
            self._cache_nvml_devices()

        if not self._cached_devices:
            return

        devices_data: List[Tuple[Dict[str, str], Dict[str, Optional[float]]]] = []

        for idx, handle, meta in self._cached_devices:
            samples: Dict[str, Optional[float]] = {}

            # Utilization
            try:
                rates = pynvml.nvmlDeviceGetUtilizationRates(handle)
                samples["utilization_ratio"] = float(rates.gpu) / 100.0
                samples["memory_bandwidth_utilization_ratio"] = float(rates.memory) / 100.0
            except Exception as e:
                self._log_unsupported_once("utilization", idx, e)

            # Memory total/used
            try:
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                samples["memory_total_bytes"] = float(mem_info.total)
                samples["memory_used_bytes"] = float(mem_info.used)
            except Exception as e:
                self._log_unsupported_once("memory info", idx, e)

            # Temperature
            try:
                temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
                samples["temperature_celsius"] = float(temp)
            except Exception as e:
                self._log_unsupported_once("temperature", idx, e)

            # Power usage
            try:
                power_mw = pynvml.nvmlDeviceGetPowerUsage(handle)
                samples["power_usage_watts"] = float(power_mw) / 1000.0
            except Exception as e:
                self._log_unsupported_once("power draw", idx, e)

            # Power limit
            try:
                limit_mw = pynvml.nvmlDeviceGetEnforcedPowerLimit(handle)
                samples["power_limit_watts"] = float(limit_mw) / 1000.0
            except Exception as e:
                self._log_unsupported_once("power limit", idx, e)

            # Energy consumption (mJ -> J)
            try:
                energy_mj = pynvml.nvmlDeviceGetTotalEnergyConsumption(handle)
                samples["energy_joules_total"] = float(energy_mj) / 1000.0
            except Exception as e:
                self._log_unsupported_once("total energy", idx, e)

            # SM Clock
            try:
                sm_clock_mhz = pynvml.nvmlDeviceGetClockInfo(handle, pynvml.NVML_CLOCK_SM)
                samples["sm_clock_hertz"] = float(sm_clock_mhz) * 1_000_000.0
            except Exception as e:
                self._log_unsupported_once("SM clock", idx, e)

            # Memory Clock
            try:
                mem_clock_mhz = pynvml.nvmlDeviceGetClockInfo(handle, pynvml.NVML_CLOCK_MEM)
                samples["memory_clock_hertz"] = float(mem_clock_mhz) * 1_000_000.0
            except Exception as e:
                self._log_unsupported_once("memory clock", idx, e)

            devices_data.append((meta, samples))

        yield from self._emit_families(devices_data)

    def _collect_via_cli(self) -> Iterable[Metric]:
        """Fallback to nvidia-smi CLI execution."""
        cmd = [
            "nvidia-smi",
            "--query-gpu=index,uuid,name,driver_version,utilization.gpu,utilization.memory,memory.total,memory.used,temperature.gpu,power.draw,power.limit,clocks.current.sm,clocks.current.memory",
            "--format=csv,noheader,nounits",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=5)
        if not res.stdout.strip():
            return

        reader = csv.reader(io.StringIO(res.stdout.strip()))
        rows = [r for r in reader if r and len(r) >= 13]
        if not rows:
            return

        devices_data: List[Tuple[Dict[str, str], Dict[str, Optional[float]]]] = []

        for row in rows:
            cols = [c.strip() for c in row]
            # Handle extra columns generically:
            # 1. If cols has > 13 columns and the last column is a valid clock/placeholder,
            #    the extra tokens are commas within the unquoted GPU product name.
            # 2. Otherwise, extra columns are trailing fields, so take the first 13 columns.
            if len(cols) > 13 and (_parse_float(cols[-1]) is not None or cols[-1].startswith("[")):
                idx_str = cols[0]
                uuid_str = cols[1]
                name_str = ", ".join(cols[2:-10])
                (
                    driver_ver_str,
                    gpu_util,
                    mem_util,
                    mem_total,
                    mem_used,
                    temp,
                    power_draw,
                    power_limit,
                    sm_clock,
                    mem_clock,
                ) = cols[-10:]
            else:
                (
                    idx_str,
                    uuid_str,
                    name_str,
                    driver_ver_str,
                    gpu_util,
                    mem_util,
                    mem_total,
                    mem_used,
                    temp,
                    power_draw,
                    power_limit,
                    sm_clock,
                    mem_clock,
                ) = cols[:13]

            meta = {
                "gpu": idx_str,
                "uuid": uuid_str,
                "name": name_str,
                "driver_version": driver_ver_str,
            }

            gpu_u = _parse_float(gpu_util)
            mem_u = _parse_float(mem_util)
            tot_mb = _parse_float(mem_total)
            used_mb = _parse_float(mem_used)
            t_c = _parse_float(temp)
            p_w = _parse_float(power_draw)
            p_lim = _parse_float(power_limit)
            sm_clk = _parse_float(sm_clock)
            mem_clk = _parse_float(mem_clock)

            samples: Dict[str, Optional[float]] = {
                "utilization_ratio": (gpu_u / 100.0) if gpu_u is not None else None,
                "memory_bandwidth_utilization_ratio": (mem_u / 100.0) if mem_u is not None else None,
                "memory_total_bytes": (tot_mb * 1024.0 * 1024.0) if tot_mb is not None else None,
                "memory_used_bytes": (used_mb * 1024.0 * 1024.0) if used_mb is not None else None,
                "temperature_celsius": t_c,
                "power_usage_watts": p_w,
                "power_limit_watts": p_lim,
                "sm_clock_hertz": (sm_clk * 1_000_000.0) if sm_clk is not None else None,
                "memory_clock_hertz": (mem_clk * 1_000_000.0) if mem_clk is not None else None,
            }

            devices_data.append((meta, samples))

        yield from self._emit_families(devices_data)
