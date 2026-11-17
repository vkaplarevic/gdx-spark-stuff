import csv
import io
import logging
import shutil
import subprocess
from typing import Any, Dict, List
from ..core.collector import BaseCollector
from ..core.metric import Metric
from ..core.registry import register_collector

logger = logging.getLogger("collector.gpu")


@register_collector("gpu")
class GPUCollector(BaseCollector):
    """
    Collects NVIDIA GPU metrics (utilization, VRAM, temperature, power)
    using NVML (pynvml) with fallback to nvidia-smi CLI.
    If no compatible CUDA/NVIDIA driver or tools are found, it gracefully
    skips GPU metrics without crashing or spamming errors, allowing CPU
    and memory metrics to run uninterrupted.
    """

    def __init__(self, name: str = "gpu", config: Dict[str, Any] = None):
        super().__init__(name, config)
        self._nvml_initialized = False
        self._has_logged_unavailable = False
        self._init_nvml()

    def _init_nvml(self) -> bool:
        """Attempt to initialize pynvml library."""
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nvml_initialized = True
            self.logger.info("NVML initialized successfully.")
            return True
        except Exception as e:
            self.logger.debug("pynvml initialization failed (%s); will attempt nvidia-smi CLI fallback.", e)
            self._nvml_initialized = False
            return False

    def collect(self) -> List[Metric]:
        """
        Collect GPU metrics.
        Returns a list of Metric objects, or an empty list if no compatible
        GPU, CUDA driver, or nvidia-smi tools are available.
        """
        try:
            # 1. Try NVML if initialized
            if self._nvml_initialized:
                try:
                    metrics = self._collect_via_nvml()
                    if metrics:
                        return metrics
                except Exception as e:
                    self.logger.debug("NVML collection attempt failed (%s); trying CLI fallback.", e)

            # 2. Try nvidia-smi CLI
            if shutil.which("nvidia-smi"):
                try:
                    metrics = self._collect_via_cli()
                    if metrics:
                        return metrics
                except Exception as e:
                    self.logger.debug("nvidia-smi CLI collection attempt failed: %s", e)

            # 3. If no compatible tools or drivers respond, skip GPU metrics gracefully
            if not self._has_logged_unavailable:
                self.logger.info("No compatible CUDA or NVIDIA tools/drivers detected. Continuing with CPU and memory metrics only.")
                self._has_logged_unavailable = True

            return []

        except Exception as e:
            if not self._has_logged_unavailable:
                self.logger.info("GPU metrics unavailable (%s). Continuing with CPU and memory metrics only.", e)
                self._has_logged_unavailable = True
            return []

    def _collect_via_nvml(self) -> List[Metric]:
        """Collect metrics directly using NVML Python bindings."""
        import pynvml

        metrics: List[Metric] = []
        device_count = pynvml.nvmlDeviceGetCount()
        if device_count == 0:
            return []

        metrics.append(
            Metric(
                name="system_gpu_count",
                value=float(device_count),
                description="Total number of NVIDIA GPUs detected",
                metric_type="gauge",
            )
        )

        for i in range(device_count):
            handle = pynvml.nvmlDeviceGetHandleByIndex(i)
            raw_name = pynvml.nvmlDeviceGetName(handle)
            gpu_name = raw_name.decode("utf-8") if isinstance(raw_name, bytes) else str(raw_name)
            labels = {"gpu": str(i), "gpu_name": gpu_name}

            # GPU Compute & Memory Utilization
            try:
                rates = pynvml.nvmlDeviceGetUtilizationRates(handle)
                metrics.append(
                    Metric(
                        name="system_gpu_utilization_percent",
                        value=float(rates.gpu),
                        description="GPU compute core utilization percentage",
                        metric_type="gauge",
                        unit="percent",
                        labels=labels,
                    )
                )
                metrics.append(
                    Metric(
                        name="system_gpu_memory_utilization_percent",
                        value=float(rates.memory),
                        description="GPU memory I/O utilization percentage",
                        metric_type="gauge",
                        unit="percent",
                        labels=labels,
                    )
                )
            except Exception as e:
                self.logger.debug("Failed getting utilization for GPU %d: %s", i, e)

            # VRAM Usage
            try:
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                used_pct = (mem_info.used / mem_info.total * 100.0) if mem_info.total > 0 else 0.0

                metrics.extend([
                    Metric(
                        name="system_gpu_vram_used_bytes",
                        value=float(mem_info.used),
                        description="VRAM memory used in bytes",
                        metric_type="gauge",
                        unit="bytes",
                        labels=labels,
                    ),
                    Metric(
                        name="system_gpu_vram_free_bytes",
                        value=float(mem_info.free),
                        description="VRAM memory free in bytes",
                        metric_type="gauge",
                        unit="bytes",
                        labels=labels,
                    ),
                    Metric(
                        name="system_gpu_vram_total_bytes",
                        value=float(mem_info.total),
                        description="Total VRAM memory in bytes",
                        metric_type="gauge",
                        unit="bytes",
                        labels=labels,
                    ),
                    Metric(
                        name="system_gpu_vram_utilization_percent",
                        value=float(used_pct),
                        description="VRAM memory capacity utilization percentage",
                        metric_type="gauge",
                        unit="percent",
                        labels=labels,
                    ),
                ])
            except Exception as e:
                self.logger.debug("Failed getting memory info for GPU %d: %s", i, e)

            # Temperature
            try:
                temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
                metrics.append(
                    Metric(
                        name="system_gpu_temperature_celsius",
                        value=float(temp),
                        description="GPU die temperature in Celsius",
                        metric_type="gauge",
                        unit="celsius",
                        labels=labels,
                    )
                )
            except Exception as e:
                self.logger.debug("Failed getting temperature for GPU %d: %s", i, e)

            # Power Draw
            try:
                power_mw = pynvml.nvmlDeviceGetPowerUsage(handle)
                metrics.append(
                    Metric(
                        name="system_gpu_power_draw_watts",
                        value=float(power_mw) / 1000.0,
                        description="GPU power consumption in Watts",
                        metric_type="gauge",
                        unit="watts",
                        labels=labels,
                    )
                )
            except Exception as e:
                self.logger.debug("Failed getting power draw for GPU %d: %s", i, e)

        return metrics

    def _collect_via_cli(self) -> List[Metric]:
        """Fallback to nvidia-smi CLI execution."""
        cmd = [
            "nvidia-smi",
            "--query-gpu=index,name,utilization.gpu,utilization.memory,memory.total,memory.used,memory.free,temperature.gpu,power.draw",
            "--format=csv,noheader,nounits",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=5)
        if not res.stdout.strip():
            return []

        reader = csv.reader(io.StringIO(res.stdout.strip()))
        metrics: List[Metric] = []
        count = 0

        for row in reader:
            if not row or len(row) < 9:
                continue
            count += 1
            idx_str, name, gpu_util, mem_util, mem_total, mem_used, mem_free, temp, power = [c.strip() for c in row]
            labels = {"gpu": idx_str, "gpu_name": name}

            def safe_float(v: str) -> float:
                try:
                    return float(v)
                except (ValueError, TypeError):
                    return 0.0

            gpu_u = safe_float(gpu_util)
            mem_u = safe_float(mem_util)
            tot_mb = safe_float(mem_total)
            used_mb = safe_float(mem_used)
            free_mb = safe_float(mem_free)
            t_c = safe_float(temp)
            p_w = safe_float(power)

            tot_bytes = tot_mb * 1024 * 1024
            used_bytes = used_mb * 1024 * 1024
            free_bytes = free_mb * 1024 * 1024
            vram_pct = (used_bytes / tot_bytes * 100.0) if tot_bytes > 0 else 0.0

            metrics.extend([
                Metric(
                    name="system_gpu_utilization_percent",
                    value=gpu_u,
                    description="GPU compute core utilization percentage",
                    metric_type="gauge",
                    unit="percent",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_memory_utilization_percent",
                    value=mem_u,
                    description="GPU memory I/O utilization percentage",
                    metric_type="gauge",
                    unit="percent",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_vram_used_bytes",
                    value=used_bytes,
                    description="VRAM memory used in bytes",
                    metric_type="gauge",
                    unit="bytes",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_vram_free_bytes",
                    value=free_bytes,
                    description="VRAM memory free in bytes",
                    metric_type="gauge",
                    unit="bytes",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_vram_total_bytes",
                    value=tot_bytes,
                    description="Total VRAM memory in bytes",
                    metric_type="gauge",
                    unit="bytes",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_vram_utilization_percent",
                    value=vram_pct,
                    description="VRAM memory capacity utilization percentage",
                    metric_type="gauge",
                    unit="percent",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_temperature_celsius",
                    value=t_c,
                    description="GPU die temperature in Celsius",
                    metric_type="gauge",
                    unit="celsius",
                    labels=labels,
                ),
                Metric(
                    name="system_gpu_power_draw_watts",
                    value=p_w,
                    description="GPU power consumption in Watts",
                    metric_type="gauge",
                    unit="watts",
                    labels=labels,
                ),
            ])

        if count > 0:
            metrics.insert(
                0,
                Metric(
                    name="system_gpu_count",
                    value=float(count),
                    description="Total number of NVIDIA GPUs detected",
                    metric_type="gauge",
                ),
            )

        return metrics
