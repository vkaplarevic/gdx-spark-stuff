from dataclasses import dataclass, field
from datetime import datetime, timezone
import time
from typing import Any, Dict, List, Optional


@dataclass
class Metric:
    """Represents a single collected telemetry metric."""
    name: str
    value: float
    description: str = ""
    metric_type: str = "gauge"  # "gauge", "counter", "info"
    unit: str = ""
    labels: Dict[str, str] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        """Convert metric to JSON-serializable dictionary."""
        return {
            "name": self.name,
            "value": self.value,
            "description": self.description,
            "type": self.metric_type,
            "unit": self.unit,
            "labels": self.labels,
            "timestamp": datetime.fromtimestamp(self.timestamp, tz=timezone.utc).isoformat(),
        }


@dataclass
class MetricBatch:
    """A collection of metrics from one collection cycle."""
    timestamp: float = field(default_factory=time.time)
    metrics: List[Metric] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def add(self, metric: Metric) -> None:
        self.metrics.append(metric)

    def extend(self, metrics: List[Metric]) -> None:
        self.metrics.extend(metrics)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": datetime.fromtimestamp(self.timestamp, tz=timezone.utc).isoformat(),
            "metadata": self.metadata,
            "metrics": [m.to_dict() for m in self.metrics],
        }
