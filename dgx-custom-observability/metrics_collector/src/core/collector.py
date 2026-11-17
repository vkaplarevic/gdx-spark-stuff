from abc import ABC, abstractmethod
from typing import Any, Dict, List
import logging
from .metric import Metric


class BaseCollector(ABC):
    """
    Abstract base class for all metric collectors.
    To add a new metric source (e.g. Disk, Network, Spark jobs):
      1. Inherit from BaseCollector
      2. Implement collect()
      3. Register in collectors/__init__.py or registry.
    """

    def __init__(self, name: str, config: Dict[str, Any] = None):
        self.name = name
        self.config = config or {}
        self.enabled = self.config.get("enabled", True)
        self.logger = logging.getLogger(f"collector.{name}")

    @abstractmethod
    def collect(self) -> List[Metric]:
        """Collect metrics and return a list of Metric objects."""
        raise NotImplementedError
