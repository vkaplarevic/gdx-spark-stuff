#!/usr/bin/env python3
"""
DGX Exporter Endpoint Inspector
Accesses and pretty-prints /healthz and /metrics endpoints from the Prometheus metrics exporter.
Runs by default against localhost:8000, but supports any remote host or custom URL.
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# Terminal color styling
class Colors:
    def __init__(self, enabled: bool = True):
        self.enabled = enabled

    @property
    def RESET(self) -> str: return "\033[0m" if self.enabled else ""
    @property
    def BOLD(self) -> str: return "\033[1m" if self.enabled else ""
    @property
    def DIM(self) -> str: return "\033[2m" if self.enabled else ""
    @property
    def ITALIC(self) -> str: return "\033[3m" if self.enabled else ""
    @property
    def RED(self) -> str: return "\033[31m" if self.enabled else ""
    @property
    def GREEN(self) -> str: return "\033[32m" if self.enabled else ""
    @property
    def YELLOW(self) -> str: return "\033[33m" if self.enabled else ""
    @property
    def BLUE(self) -> str: return "\033[34m" if self.enabled else ""
    @property
    def MAGENTA(self) -> str: return "\033[35m" if self.enabled else ""
    @property
    def CYAN(self) -> str: return "\033[36m" if self.enabled else ""
    @property
    def WHITE(self) -> str: return "\033[37m" if self.enabled else ""
    @property
    def BG_GREEN(self) -> str: return "\033[42m\033[30m" if self.enabled else ""
    @property
    def BG_RED(self) -> str: return "\033[41m\033[37m" if self.enabled else ""
    @property
    def BG_YELLOW(self) -> str: return "\033[43m\033[30m" if self.enabled else ""


def build_target_url(
    target: Optional[str] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
    use_https: bool = False,
) -> str:
    """Resolve base URL from user parameters."""
    if target:
        url = target.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            scheme = "https://" if use_https else "http://"
            url = f"{scheme}{url}"
        parsed = urllib.parse.urlsplit(url)
        netloc = parsed.netloc or parsed.path
        scheme = parsed.scheme or ("https" if use_https else "http")
        base = f"{scheme}://{netloc}"
        return base.rstrip("/")

    scheme = "https" if use_https else "http"
    target_host = host or "localhost"
    target_port = port or 8000
    return f"{scheme}://{target_host}:{target_port}"


def fetch_url(url: str, timeout: float = 5.0) -> Tuple[int, str, float, Dict[str, str]]:
    """
    Fetch HTTP URL, returning (status_code, body_text, latency_ms, headers).
    Raises urllib.error.URLError on network/connectivity errors.
    """
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "DGX-Endpoint-Inspector/1.0",
            "Accept": "application/json, text/plain;version=0.0.4, */*",
        },
    )
    start_time = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            body = resp.read().decode("utf-8", errors="replace")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, body, elapsed_ms, headers
    except urllib.error.HTTPError as e:
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        body = e.read().decode("utf-8", errors="replace")
        headers = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
        return e.code, body, elapsed_ms, headers


# Simple lightweight metric representation if prometheus_client is absent
class SimpleSample:
    def __init__(self, name: str, labels: Dict[str, str], value: float):
        self.name = name
        self.labels = labels
        self.value = value


class SimpleMetricFamily:
    def __init__(self, name: str, documentation: str, type_name: str):
        self.name = name
        self.documentation = documentation
        self.type = type_name
        self.samples: List[SimpleSample] = []


def parse_prometheus_text(text: str) -> List[Any]:
    """Parse Prometheus text exposition format into MetricFamily objects."""
    try:
        from prometheus_client.parser import text_string_to_metric_families
        return list(text_string_to_metric_families(text))
    except ImportError:
        pass

    # Built-in fallback parser if prometheus_client is not installed
    families: Dict[str, SimpleMetricFamily] = {}
    sample_regex = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([^\s]+)(?:\s+(\d+))?$")
    label_regex = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"((?:\\.|[^"\\])*)"')

    current_family_name = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# HELP "):
            parts = line[7:].split(" ", 1)
            name = parts[0]
            doc = parts[1] if len(parts) > 1 else ""
            if name not in families:
                families[name] = SimpleMetricFamily(name, doc, "untyped")
            else:
                families[name].documentation = doc
            current_family_name = name
        elif line.startswith("# TYPE "):
            parts = line[7:].split(" ", 1)
            name = parts[0]
            mtype = parts[1] if len(parts) > 1 else "untyped"
            if name not in families:
                families[name] = SimpleMetricFamily(name, "", mtype)
            else:
                families[name].type = mtype
            current_family_name = name
        elif line.startswith("#"):
            continue
        else:
            m = sample_regex.match(line)
            if not m:
                continue
            s_name, labels_str, val_str = m.group(1), m.group(2), m.group(3)
            labels = {}
            if labels_str:
                for match in label_regex.finditer(labels_str):
                    labels[match.group(1)] = match.group(2)
            try:
                val = float(val_str)
            except ValueError:
                val = val_str

            base_name = current_family_name or s_name
            if base_name not in families:
                families[base_name] = SimpleMetricFamily(base_name, "", "untyped")

            families[base_name].samples.append(SimpleSample(s_name, labels, val))

    return list(families.values())


def format_value(v: Any) -> str:
    """Format numeric values cleanly."""
    if isinstance(v, float):
        if v.is_integer():
            return f"{int(v)}"
        if abs(v) >= 1e9 or (0 < abs(v) < 1e-4):
            return f"{v:.4e}"
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v)


def print_healthz(
    url: str,
    status_code: int,
    body: str,
    latency_ms: float,
    colors: Colors,
    raw: bool = False,
    as_json: bool = False,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Print formatted healthz section. Returns (is_healthy, json_payload)."""
    c = colors

    if not (raw or as_json):
        print(f"\n{c.BOLD}{c.CYAN}--- [HEALTH CHECK: /healthz] ---{c.RESET}")
        print(f"{c.DIM}Target URL:{c.RESET} {url}")
        print(f"{c.DIM}Latency:{c.RESET}    {latency_ms:.2f} ms")

    if raw:
        print(f"{c.DIM}HTTP Status:{c.RESET} {status_code}")
        print(body)
        return status_code == 200, None

    parsed_data = None
    try:
        parsed_data = json.loads(body)
    except Exception:
        pass

    if as_json:
        result = parsed_data or {"http_status": status_code, "raw_body": body}
        return status_code == 200, result

    if status_code != 200 or not parsed_data:
        badge = f"{c.BG_RED} FAILED {c.RESET}"
        print(f"{c.BOLD}Status:       {badge} (HTTP {status_code})")
        print(f"{c.RED}Response:     {body.strip()}{c.RESET}")
        return False, None

    status_str = parsed_data.get("status", "unknown").lower()
    if status_str in ("healthy", "ok", "up"):
        status_badge = f"{c.BG_GREEN}{c.WHITE} HEALTHY {c.RESET}"
        is_healthy = True
    else:
        status_badge = f"{c.BG_YELLOW}{c.WHITE} {status_str.upper()} {c.RESET}"
        is_healthy = False

    print(f"{c.BOLD}Health Status:{c.RESET} {status_badge} {c.DIM}(HTTP {status_code}){c.RESET}")

    # Timestamp
    ts = parsed_data.get("timestamp")
    if ts:
        try:
            dt = datetime.datetime.fromtimestamp(float(ts), tz=datetime.timezone.utc)
            dt_str = dt.strftime("%Y-%m-%d %H:%M:%S UTC")
            print(f"{c.BOLD}Server Time:{c.RESET}   {dt_str} {c.DIM}(epoch: {ts}){c.RESET}")
        except Exception:
            print(f"{c.BOLD}Server Time:{c.RESET}   {ts}")

    # Active Collectors
    collectors = parsed_data.get("active_collectors") or parsed_data.get("collectors") or []
    if collectors:
        collector_badges = [f"{c.GREEN}{col}{c.RESET}" for col in collectors]
        print(f"{c.BOLD}Collectors ({len(collectors)}):{c.RESET} {', '.join(collector_badges)}")
    else:
        print(f"{c.BOLD}Collectors:{c.RESET}    {c.YELLOW}None reported{c.RESET}")

    # Any other keys
    extra_keys = {k: v for k, v in parsed_data.items() if k not in ("status", "timestamp", "collectors", "active_collectors")}
    if extra_keys:
        for k, v in extra_keys.items():
            print(f"{c.BOLD}{k}:{c.RESET} {v}")

    return is_healthy, parsed_data


def print_metrics(
    url: str,
    status_code: int,
    body: str,
    latency_ms: float,
    colors: Colors,
    filter_pattern: Optional[str] = None,
    raw: bool = False,
    as_json: bool = False,
) -> Tuple[bool, Optional[List[Dict[str, Any]]]]:
    """Print formatted metrics section. Returns (is_ok, json_payload)."""
    c = colors

    if not (raw or as_json):
        print(f"\n{c.BOLD}{c.CYAN}--- [PROMETHEUS METRICS: /metrics] ---{c.RESET}")
        print(f"{c.DIM}Target URL:{c.RESET} {url}")
        print(f"{c.DIM}Latency:{c.RESET}    {latency_ms:.2f} ms")
        print(f"{c.DIM}HTTP Status:{c.RESET} {status_code} ({len(body.encode('utf-8')):,} bytes)")

    if status_code != 200:
        if not as_json:
            print(f"{c.RED}Failed to retrieve metrics (HTTP {status_code}):\n{body}{c.RESET}")
        return False, None

    if raw:
        print(body)
        return True, None

    families = parse_prometheus_text(body)
    filter_regex = None
    if filter_pattern:
        try:
            filter_regex = re.compile(filter_pattern, re.IGNORECASE)
        except re.error as e:
            if not as_json:
                print(f"{c.RED}Invalid regex pattern '{filter_pattern}': {e}{c.RESET}")
            return False, None

    matched_families = []
    total_samples = 0

    for fam in families:
        if filter_regex:
            fam_match = filter_regex.search(fam.name) or (fam.documentation and filter_regex.search(fam.documentation))
            sample_matches = [
                s for s in fam.samples
                if fam_match or filter_regex.search(s.name) or any(filter_regex.search(f"{k}={v}") for k, v in s.labels.items())
            ]
            if not fam_match and not sample_matches:
                continue
            fam.samples = sample_matches

        matched_families.append(fam)
        total_samples += len(fam.samples)

    if as_json:
        export_data = []
        for fam in matched_families:
            export_data.append({
                "name": fam.name,
                "type": getattr(fam, "type", "untyped"),
                "help": getattr(fam, "documentation", ""),
                "samples": [
                    {
                        "name": s.name,
                        "labels": s.labels,
                        "value": s.value,
                    }
                    for s in fam.samples
                ],
            })
        return True, export_data

    if not matched_families:
        if filter_pattern:
            print(f"\n{c.YELLOW}No metric families matched filter: '{filter_pattern}' (total families parsed: {len(families)}){c.RESET}")
        else:
            print(f"\n{c.YELLOW}No metrics returned by exporter.{c.RESET}")
        return True, None

    print(f"\n{c.BOLD}Discovered {len(matched_families)} metric families ({total_samples} samples):{c.RESET}\n")

    for fam in matched_families:
        mtype = getattr(fam, "type", "untyped").upper()
        doc = getattr(fam, "documentation", "").strip()

        type_color = {
            "GAUGE": c.BLUE,
            "COUNTER": c.MAGENTA,
            "SUMMARY": c.CYAN,
            "HISTOGRAM": c.YELLOW,
            "INFO": c.GREEN,
        }.get(mtype, c.WHITE)

        print(f"  {c.BOLD}{fam.name}{c.RESET}  {type_color}[{mtype}]{c.RESET}")
        if doc:
            print(f"    {c.DIM}{doc}{c.RESET}")

        if not fam.samples:
            print(f"    {c.DIM}(no samples yielded){c.RESET}")
            continue

        for s in fam.samples:
            if s.labels:
                lbls_formatted = ", ".join(f'{c.CYAN}{k}{c.RESET}="{c.YELLOW}{v}{c.RESET}"' for k, v in s.labels.items())
                lbls_str = f"{{{lbls_formatted}}}"
            else:
                lbls_str = ""

            val_str = f"{c.BOLD}{c.GREEN}{format_value(s.value)}{c.RESET}"

            prefix = f"{s.name}" if s.name != fam.name else ""
            if prefix and lbls_str:
                line_target = f"{prefix}{lbls_str}"
            elif prefix:
                line_target = prefix
            elif lbls_str:
                line_target = lbls_str
            else:
                line_target = fam.name

            print(f"    • {line_target} = {val_str}")
        print()

    return True, None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect and pretty-print DGX Prometheus Exporter /healthz and /metrics endpoints.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Query default localhost:8000 (both /healthz and /metrics)
  python scripts/check_endpoints.py

  # Query remote exporter
  python scripts/check_endpoints.py --host 10.0.0.50 --port 8000
  python scripts/check_endpoints.py http://remote-node:8000

  # Query only health check
  python scripts/check_endpoints.py --healthz

  # Query only metrics matching DGX or GPU
  python scripts/check_endpoints.py --metrics -f dgx_gpu

  # Output raw response for piping
  python scripts/check_endpoints.py --metrics --raw | grep utilization
        """,
    )

    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target base URL or host[:port] (e.g., localhost:8000 or http://remote:8000)",
    )
    parser.add_argument(
        "--host",
        "-H",
        default=None,
        help="Hostname or IP address (default: localhost)",
    )
    parser.add_argument(
        "--port",
        "-p",
        type=int,
        default=None,
        help="Port number (default: 8000)",
    )
    parser.add_argument(
        "--https",
        action="store_true",
        help="Use HTTPS instead of HTTP",
    )
    parser.add_argument(
        "--endpoint",
        "-e",
        choices=["all", "healthz", "metrics"],
        default="all",
        help="Which endpoint(s) to query (default: all)",
    )
    parser.add_argument(
        "--healthz",
        action="store_true",
        help="Shortcut to query only /healthz endpoint",
    )
    parser.add_argument(
        "--metrics",
        action="store_true",
        help="Shortcut to query only /metrics endpoint",
    )
    parser.add_argument(
        "--filter",
        "-f",
        default=None,
        help="Filter metrics by substring or regex pattern (e.g., 'dgx_gpu' or 'utilization')",
    )
    parser.add_argument(
        "--timeout",
        "-t",
        type=float,
        default=5.0,
        help="HTTP request timeout in seconds (default: 5.0)",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Print raw unformatted response",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output parsed response as JSON",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI terminal colors",
    )

    args = parser.parse_args()

    # Determine colors
    use_colors = not args.no_color and sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    colors = Colors(enabled=use_colors)

    base_url = build_target_url(
        target=args.target,
        host=args.host,
        port=args.port,
        use_https=args.https,
    )

    # Determine endpoint mode
    mode = args.endpoint
    if args.healthz and not args.metrics:
        mode = "healthz"
    elif args.metrics and not args.healthz:
        mode = "metrics"

    if not args.raw and not args.json:
        print(f"{colors.BOLD}{colors.WHITE}======================================================================{colors.RESET}")
        print(f"  {colors.BOLD}DGX Prometheus Exporter Inspector{colors.RESET}")
        print(f"  Target: {colors.CYAN}{base_url}{colors.RESET}")
        print(f"{colors.BOLD}{colors.WHITE}======================================================================{colors.RESET}")

    overall_ok = True
    json_output: Dict[str, Any] = {}

    # 1. Query /healthz
    if mode in ("all", "healthz"):
        healthz_url = f"{base_url}/healthz"
        try:
            status_code, body, latency_ms, _ = fetch_url(healthz_url, timeout=args.timeout)
            ok, hz_json = print_healthz(
                url=healthz_url,
                status_code=status_code,
                body=body,
                latency_ms=latency_ms,
                colors=colors,
                raw=args.raw,
                as_json=args.json,
            )
            if not ok:
                overall_ok = False
            if args.json:
                json_output["healthz"] = hz_json
        except urllib.error.URLError as e:
            overall_ok = False
            reason = getattr(e, "reason", str(e))
            if not args.raw and not args.json:
                print(f"\n{colors.RED}{colors.BOLD}[ERROR] Failed to reach {healthz_url}:{colors.RESET}")
                print(f"  {colors.RED}Reason: {reason}{colors.RESET}")
                print(f"  {colors.DIM}Hint: Ensure the exporter is running (`make run` or `python -m metrics_collector.src.main`){colors.RESET}")
            else:
                sys.stderr.write(f"Error reaching {healthz_url}: {reason}\n")
            if args.json:
                json_output["healthz"] = {"error": str(reason)}

    # 2. Query /metrics
    if mode in ("all", "metrics"):
        metrics_url = f"{base_url}/metrics"
        try:
            status_code, body, latency_ms, _ = fetch_url(metrics_url, timeout=args.timeout)
            ok, m_json = print_metrics(
                url=metrics_url,
                status_code=status_code,
                body=body,
                latency_ms=latency_ms,
                colors=colors,
                filter_pattern=args.filter,
                raw=args.raw,
                as_json=args.json,
            )
            if not ok:
                overall_ok = False
            if args.json:
                json_output["metrics"] = m_json
        except urllib.error.URLError as e:
            overall_ok = False
            reason = getattr(e, "reason", str(e))
            if not args.raw and not args.json:
                print(f"\n{colors.RED}{colors.BOLD}[ERROR] Failed to reach {metrics_url}:{colors.RESET}")
                print(f"  {colors.RED}Reason: {reason}{colors.RESET}")
                print(f"  {colors.DIM}Hint: Ensure the exporter is running (`make run` or `python -m metrics_collector.src.main`){colors.RESET}")
            else:
                sys.stderr.write(f"Error reaching {metrics_url}: {reason}\n")
            if args.json:
                json_output["metrics"] = {"error": str(reason)}

    if args.json:
        if mode == "healthz":
            print(json.dumps(json_output.get("healthz", {}), indent=2))
        elif mode == "metrics":
            print(json.dumps(json_output.get("metrics", []), indent=2))
        else:
            print(json.dumps(json_output, indent=2))

    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
