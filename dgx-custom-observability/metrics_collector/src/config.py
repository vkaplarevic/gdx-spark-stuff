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
        "disk_usage": {
            "enabled": True,
            "cache_ttl_seconds": 60.0,
            "paths": {
                "docker": ["/host/var/lib/docker", "/var/lib/docker"],
                "prometheus": ["/host/var/lib/prometheus", "/var/lib/prometheus"],
            },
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
    """Load configuration from YAML file with fallback to defaults."""
    explicit_candidate = path or os.environ.get("METRICS_CONFIG_PATH")
    if explicit_candidate:
        if os.path.exists(explicit_candidate):
            try:
                with open(explicit_candidate, "r", encoding="utf-8") as f:
                    user_conf = yaml.safe_load(f)
                if user_conf is None:
                    user_conf = {}
                elif not isinstance(user_conf, dict):
                    logger.warning(
                        "Config file %s must contain a YAML mapping, got %s. Using defaults.",
                        explicit_candidate,
                        type(user_conf).__name__,
                    )
                    return copy.deepcopy(DEFAULT_CONFIG)
                return deep_merge(DEFAULT_CONFIG, user_conf)
            except Exception as e:
                logger.warning("Failed to load config from %s (%s). Using defaults.", explicit_candidate, e)
                return copy.deepcopy(DEFAULT_CONFIG)
        else:
            logger.warning("Specified config file '%s' does not exist. Using defaults.", explicit_candidate)
            return copy.deepcopy(DEFAULT_CONFIG)

    # Relative default discovery candidates when no explicit path was requested
    discovery_candidates = [
        "config.yaml",
        os.path.join("metrics_collector", "config.yaml"),
        os.path.join(os.path.dirname(__file__), "..", "config.yaml"),
    ]

    for candidate in discovery_candidates:
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    user_conf = yaml.safe_load(f)
                if user_conf is None:
                    user_conf = {}
                elif not isinstance(user_conf, dict):
                    logger.warning(
                        "Config file %s must contain a YAML mapping, got %s. Using defaults.",
                        candidate,
                        type(user_conf).__name__,
                    )
                    return copy.deepcopy(DEFAULT_CONFIG)
                return deep_merge(DEFAULT_CONFIG, user_conf)
            except Exception as e:
                logger.warning("Failed to load config from %s (%s). Using defaults.", candidate, e)
                return copy.deepcopy(DEFAULT_CONFIG)

    return copy.deepcopy(DEFAULT_CONFIG)
