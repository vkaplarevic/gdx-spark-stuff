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
    if configs is None:
        return []
    if not isinstance(configs, dict):
        logger.warning(
            "Invalid 'collectors' configuration section: expected dict mapping, got %s. Skipping all collectors.",
            type(configs).__name__,
        )
        return []

    instances = []
    for name, conf in configs.items():
        if conf is None:
            conf = {}
        elif isinstance(conf, bool):
            conf = {"enabled": conf}
        elif not isinstance(conf, dict):
            logger.warning(
                "Invalid configuration for collector '%s': expected dict or bool, got %s. Skipping.",
                name,
                type(conf).__name__,
            )
            continue

        if not conf.get("enabled", True):
            continue

        if name in COLLECTOR_REGISTRY:
            try:
                instances.append(COLLECTOR_REGISTRY[name](name=name, config=conf))
            except Exception as e:
                logger.error("Failed to instantiate collector '%s': %s", name, e, exc_info=True)
        else:
            logger.warning("Collector '%s' configured but no implementation found.", name)
    return instances
