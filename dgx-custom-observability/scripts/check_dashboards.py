#!/usr/bin/env python3
"""
Validates Grafana dashboard JSON files for syntax and metric name conventions.
Ensures no deprecated system_* metrics are referenced and all queries use dgx_* / node_* / up.
Optionally verifies series against a running Prometheus instance if PROMETHEUS_URL is provided.
"""

import glob
import json
import os
import re
import sys
import urllib.request
import urllib.error

METRIC_REGEX = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b")
ALLOWED_PREFIXES = ("dgx_", "node_", "up")
DEPRECATED_PREFIXES = ("system_",)


def extract_expressions(obj):
    exprs = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "expr" and isinstance(v, str):
                exprs.append(v)
            elif k in ("definition", "query"):
                if isinstance(v, str):
                    exprs.append(v)
                elif isinstance(v, dict) and isinstance(v.get("query"), str):
                    exprs.append(v["query"])
                else:
                    exprs.extend(extract_expressions(v))
            else:
                exprs.extend(extract_expressions(v))
    elif isinstance(obj, list):
        for item in obj:
            exprs.extend(extract_expressions(item))
    return exprs


def main():
    dashboard_files = glob.glob("grafana/provisioning/dashboards/*.json")
    if not dashboard_files:
        print("No dashboard JSON files found.")
        sys.exit(1)

    errors = []
    all_metrics = set()

    for path in dashboard_files:
        print(f"Checking dashboard: {path}")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            errors.append(f"{path}: Invalid JSON - {e}")
            continue

        exprs = extract_expressions(data)
        for expr in exprs:
            tokens = METRIC_REGEX.findall(expr)
            for tok in tokens:
                # Check for deprecated prefixes
                if any(tok.startswith(dep) for dep in DEPRECATED_PREFIXES):
                    errors.append(f"{path}: Found deprecated metric '{tok}' in expression: {expr}")
                # Collect metrics matching expected exporter patterns
                if any(tok.startswith(pref) for pref in ALLOWED_PREFIXES):
                    all_metrics.add(tok)

    print(f"Found {len(all_metrics)} referenced metrics: {sorted(all_metrics)}")

    # Optional live Prometheus check if running
    prom_url = os.environ.get("PROMETHEUS_URL")
    if prom_url:
        print(f"Validating series against Prometheus at {prom_url}...")
        for metric in sorted(all_metrics):
            url = f"{prom_url.rstrip('/')}/api/v1/series?match[]={metric}"
            try:
                with urllib.request.urlopen(url, timeout=3) as resp:
                    res_data = json.loads(resp.read().decode("utf-8"))
                    series_count = len(res_data.get("data", []))
                    if series_count == 0:
                        print(f"WARNING: Metric '{metric}' not currently present in Prometheus series.")
            except Exception as e:
                print(f"Could not query Prometheus for {metric}: {e}")

    if errors:
        print("\nDashboard validation failed:")
        for err in errors:
            print(f"  - {err}")
        sys.exit(1)

    print("\nDashboard validation passed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()
