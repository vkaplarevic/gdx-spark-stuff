import os
from typing import Any, Dict
import yaml

DEFAULT_CONFIG: Dict[str, Any] = {
    "output_path": "/output/custom_metrics.prom",
    "logging": {
        "level": "INFO",
    },
    "collectors": {
        "cpu": {
            "enabled": True,
            "per_cpu": True,
            "sample_interval_sec": 1.0,
        },
        "memory": {
            "enabled": True,
        },
        "gpu": {
            "enabled": True,
        },
    },
}


def load_config(path: str = None) -> Dict[str, Any]:
    """Load configuration from YAML file or return default configuration."""
    config_path = path or os.environ.get("METRICS_CONFIG_PATH", "config.yaml")

    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                user_conf = yaml.safe_load(f) or {}

            merged = DEFAULT_CONFIG.copy()
            for k, v in user_conf.items():
                if isinstance(v, dict) and k in merged and isinstance(merged[k], dict):
                    merged[k] = {**merged[k], **v}
                else:
                    merged[k] = v
            return merged
        except Exception as e:
            print(f"Warning: Failed to load config from {config_path} ({e}). Using defaults.")

    return DEFAULT_CONFIG
