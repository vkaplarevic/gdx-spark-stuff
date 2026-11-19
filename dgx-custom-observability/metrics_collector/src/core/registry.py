from typing import Any, Dict, List, Type
import logging
from .collector import BaseCollector

logger = logging.getLogger("registry")

COLLECTOR_REGISTRY: Dict[str, Type[BaseCollector]] = {}


def register_collector(name: str):
    """Decorator to register a metric collector class."""
    def decorator(cls: Type[BaseCollector]):
        COLLECTOR_REGISTRY[name] = cls
        return cls
    return decorator


def build_collectors(configs: Dict[str, Any]) -> List[BaseCollector]:
    """Instantiate enabled collectors from configuration."""
    instances = []
    configs = configs or {}
    for name, conf in configs.items():
        conf = conf or {}
        if not conf.get("enabled", True):
            continue
        if name in COLLECTOR_REGISTRY:
            instances.append(COLLECTOR_REGISTRY[name](name=name, config=conf))
        else:
            logger.warning("Collector '%s' configured but no implementation found.", name)
    return instances
