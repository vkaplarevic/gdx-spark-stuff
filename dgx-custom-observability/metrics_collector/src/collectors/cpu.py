import os
from typing import Any, Dict, List
import psutil
from ..core.collector import BaseCollector
from ..core.metric import Metric
from ..core.registry import register_collector


@register_collector("cpu")
class CPUCollector(BaseCollector):
    """
    Collects host CPU utilization, per-core metrics, and load averages.
    """

    def __init__(self, name: str = "cpu", config: Dict[str, Any] = None):
        super().__init__(name, config)
        self.collect_per_cpu = self.config.get("per_cpu", True)
        self.sample_interval = self.config.get("sample_interval_sec", 1.0)
        # Prime psutil cpu_percent non-blocking initial call
        psutil.cpu_percent(interval=None)

    def collect(self) -> List[Metric]:
        metrics: List[Metric] = []

        try:
            # Overall CPU utilization (%)
            overall_percent = psutil.cpu_percent(interval=self.sample_interval)
            metrics.append(
                Metric(
                    name="system_cpu_utilization_percent",
                    value=float(overall_percent),
                    description="Total CPU utilization percentage across all cores",
                    metric_type="gauge",
                    unit="percent",
                    labels={"mode": "all"},
                )
            )

            # Per-core utilization (%)
            if self.collect_per_cpu:
                per_cpu = psutil.cpu_percent(interval=None, percpu=True)
                for cpu_idx, core_pct in enumerate(per_cpu):
                    metrics.append(
                        Metric(
                            name="system_cpu_core_utilization_percent",
                            value=float(core_pct),
                            description=f"CPU utilization percentage for core {cpu_idx}",
                            metric_type="gauge",
                            unit="percent",
                            labels={"core": str(cpu_idx)},
                        )
                    )

            # Load averages
            if hasattr(os, "getloadavg"):
                try:
                    load1, load5, load15 = os.getloadavg()
                    metrics.extend([
                        Metric(
                            name="system_load_average",
                            value=float(load1),
                            description="System load average over 1 minute",
                            metric_type="gauge",
                            labels={"window": "1m"},
                        ),
                        Metric(
                            name="system_load_average",
                            value=float(load5),
                            description="System load average over 5 minutes",
                            metric_type="gauge",
                            labels={"window": "5m"},
                        ),
                        Metric(
                            name="system_load_average",
                            value=float(load15),
                            description="System load average over 15 minutes",
                            metric_type="gauge",
                            labels={"window": "15m"},
                        ),
                    ])
                except OSError as e:
                    self.logger.debug("Could not read load average: %s", e)

            # Core count info
            logical_cores = psutil.cpu_count(logical=True) or 1
            physical_cores = psutil.cpu_count(logical=False) or logical_cores
            metrics.extend([
                Metric(
                    name="system_cpu_count",
                    value=float(logical_cores),
                    description="Total logical CPU cores available",
                    metric_type="gauge",
                    labels={"type": "logical"},
                ),
                Metric(
                    name="system_cpu_count",
                    value=float(physical_cores),
                    description="Total physical CPU cores available",
                    metric_type="gauge",
                    labels={"type": "physical"},
                ),
            ])

        except Exception as e:
            self.logger.error("Failed to collect CPU metrics: %s", e, exc_info=True)

        return metrics
