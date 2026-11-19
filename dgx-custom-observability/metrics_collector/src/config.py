import copy
import logging
import os
from typing import Any, Dict, Optional
import yaml

logger = logging.getLogger("config")

DEFAULT_CONFIG: Dict[str, Any] = {
    "server": {
        "host": "0.0.0.0",
        "port": 8000,
    },
    "logging": {
        "level": "INFO",
    },
    "collectors": {
        "gpu": {
            "enabled": True,
        },
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """
    Recursively merge override dictionary into base without mutating inputs.
    Preserves all nested default keys when partial overrides are specified.
    """
    result = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and k in result and isinstance(result[k], dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def load_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Load configuration from YAML file with recursive fallback to defaults."""
    candidates = [
        path,
        os.environ.get("METRICS_CONFIG_PATH"),
        "config.yaml",
        os.path.join("metrics_collector", "config.yaml"),
        os.path.join(os.path.dirname(__file__), "..", "config.yaml"),
    ]

    for candidate in filter(None, candidates):
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    user_conf = yaml.safe_load(f) or {}
                return deep_merge(DEFAULT_CONFIG, user_conf)
            except Exception as e:
                logger.warning("Failed to load config from %s (%s). Using defaults.", candidate, e)

    return copy.deepcopy(DEFAULT_CONFIG)
