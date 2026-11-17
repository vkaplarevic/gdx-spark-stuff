import logging
import math
import os
import re
import tempfile
from typing import Dict, List
from .core.metric import Metric

logger = logging.getLogger("prometheus_writer")


def sanitize_metric_name(name: str) -> str:
    """Ensure metric name complies with Prometheus specification: [a-zA-Z_:][a-zA-Z0-9_:]*"""
    cleaned = re.sub(r"[^a-zA-Z0-9_:]", "_", name)
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def sanitize_label_key(key: str) -> str:
    """Ensure label key complies with Prometheus specification: [a-zA-Z_][a-zA-Z0-9_]*"""
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", key)
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned


def escape_label_value(val: str) -> str:
    """Escape label values according to Prometheus text format."""
    return str(val).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def format_prometheus(metrics: List[Metric]) -> str:
    """
    Format a list of Metric objects into strictly valid Prometheus exposition text.
    Metrics are grouped by metric family so that all sample lines for a metric
    immediately follow their # HELP and # TYPE declarations.
    """
    families: Dict[str, List[Metric]] = {}
    descriptions: Dict[str, str] = {}
    types: Dict[str, str] = {}

    for m in metrics:
        safe_name = sanitize_metric_name(m.name)
        if safe_name not in families:
            families[safe_name] = []
            if m.description:
                descriptions[safe_name] = m.description.replace("\\", "\\\\").replace("\n", " ")
            types[safe_name] = m.metric_type or "gauge"
        families[safe_name].append(m)

    lines: List[str] = []

    for name in sorted(families.keys()):
        if name in descriptions:
            lines.append(f"# HELP {name} {descriptions[name]}")
        mtype = types.get(name, "gauge")
        lines.append(f"# TYPE {name} {mtype}")

        for m in families[name]:
            if m.labels:
                label_pairs = [
                    f'{sanitize_label_key(k)}="{escape_label_value(v)}"'
                    for k, v in sorted(m.labels.items())
                ]
                label_str = "{" + ",".join(label_pairs) + "}"
            else:
                label_str = ""

            val = m.value
            if isinstance(val, bool):
                val_str = "1" if val else "0"
            elif isinstance(val, (int, float)):
                if math.isnan(val):
                    val_str = "NaN"
                elif math.isinf(val):
                    val_str = "+Inf" if val > 0 else "-Inf"
                else:
                    val_str = f"{val:g}"
            else:
                try:
                    fval = float(val)
                    if math.isnan(fval):
                        val_str = "NaN"
                    elif math.isinf(fval):
                        val_str = "+Inf" if fval > 0 else "-Inf"
                    else:
                        val_str = f"{fval:g}"
                except (ValueError, TypeError):
                    val_str = "0"

            lines.append(f"{name}{label_str} {val_str}")

    return "\n".join(lines) + "\n"


def write_prometheus_file(metrics: List[Metric], output_path: str = "/output/custom_metrics.prom") -> None:
    """
    Atomically writes Prometheus exposition text to the destination file
    with world-readable (0644) permissions so unprivileged scrapers (e.g. node-exporter)
    can always read the file.
    """
    content = format_prometheus(metrics)
    target_dir = os.path.dirname(output_path)
    if target_dir:
        os.makedirs(target_dir, mode=0o755, exist_ok=True)

    tmp_fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix="prom_", suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            f.write(content)

        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, output_path)
        logger.info("Successfully exported %d metrics to %s", len(metrics), output_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
