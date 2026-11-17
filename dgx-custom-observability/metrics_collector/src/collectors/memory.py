from typing import Any, Dict, List
import psutil
from ..core.collector import BaseCollector
from ..core.metric import Metric
from ..core.registry import register_collector


@register_collector("memory")
class MemoryCollector(BaseCollector):
    """
    Collects host memory (RAM) and Swap utilization metrics.
    """

    def __init__(self, name: str = "memory", config: Dict[str, Any] = None):
        super().__init__(name, config)

    def collect(self) -> List[Metric]:
        metrics: List[Metric] = []

        try:
            vm = psutil.virtual_memory()

            metrics.extend([
                Metric(
                    name="system_memory_utilization_percent",
                    value=float(vm.percent),
                    description="Total virtual memory utilization percentage",
                    metric_type="gauge",
                    unit="percent",
                ),
                Metric(
                    name="system_memory_total_bytes",
                    value=float(vm.total),
                    description="Total physical RAM in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
                Metric(
                    name="system_memory_used_bytes",
                    value=float(vm.used),
                    description="Used physical RAM in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
                Metric(
                    name="system_memory_free_bytes",
                    value=float(vm.free),
                    description="Free physical RAM in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
                Metric(
                    name="system_memory_available_bytes",
                    value=float(vm.available),
                    description="Available physical RAM for allocation without swapping in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
            ])

            # Swap metrics
            swap = psutil.swap_memory()
            metrics.extend([
                Metric(
                    name="system_swap_utilization_percent",
                    value=float(swap.percent),
                    description="Total swap memory utilization percentage",
                    metric_type="gauge",
                    unit="percent",
                ),
                Metric(
                    name="system_swap_total_bytes",
                    value=float(swap.total),
                    description="Total swap memory in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
                Metric(
                    name="system_swap_used_bytes",
                    value=float(swap.used),
                    description="Used swap memory in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
                Metric(
                    name="system_swap_free_bytes",
                    value=float(swap.free),
                    description="Free swap memory in bytes",
                    metric_type="gauge",
                    unit="bytes",
                ),
            ])

        except Exception as e:
            self.logger.error("Failed to collect Memory metrics: %s", e, exc_info=True)

        return metrics
