from abc import ABC, abstractmethod
from typing import Any, Dict, Iterable
import logging
from prometheus_client.core import Metric
from prometheus_client.registry import Collector


class CollectorUnavailable(Exception):
    """Raised by a collector when its backend is absent (e.g. no GPU or driver)."""
    pass


class BaseCollector(Collector, ABC):
    """
    Abstract base class for all Prometheus metric collectors.
    Implementations yield prometheus_client Metric objects
    (e.g., GaugeMetricFamily, CounterMetricFamily, InfoMetricFamily).
    """

    def __init__(self, name: str, config: Dict[str, Any] = None):
        self.name = name
        self.config = config or {}
        self.enabled = self.config.get("enabled", True)
        self.logger = logging.getLogger(f"collector.{name}")

    @abstractmethod
    def collect(self) -> Iterable[Metric]:
        """Collect telemetry and yield Prometheus MetricFamily objects."""
        raise NotImplementedError

    def describe(self) -> Iterable[Metric]:
        """Optionally describe static metric families."""
        return []

    def close(self) -> None:
        """Optional cleanup when stopping the collector daemon."""
        pass

