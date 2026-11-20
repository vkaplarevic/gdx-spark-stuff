import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer
from typing import Any, Dict, Iterable, List, Optional
from prometheus_client import CollectorRegistry, GCCollector, PlatformCollector, ProcessCollector
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.exposition import MetricsHandler as PromMetricsHandler, choose_encoder
from .config import load_config
from .core.collector import BaseCollector, CollectorUnavailable
from .core.registry import COLLECTOR_REGISTRY, build_collectors

# Import collectors so decorators register them
from . import collectors  # noqa: F401

logger = logging.getLogger("main")


def setup_logging(level_name: str = "INFO") -> None:
    numeric_level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


class DGXMetricsCollector:
    """
    Root Prometheus collector orchestrating active telemetry collectors
    (GPU and custom accelerators) and emitting exporter health/performance metrics.
    """

    def __init__(
        self,
        active_collectors: List[BaseCollector],
        lock: threading.Lock,
        version: str = "0.1.0",
    ):
        self.active_collectors = active_collectors
        self.lock = lock
        self.version = version

    def describe(self) -> Iterable[Metric]:
        yield GaugeMetricFamily(
            "dgx_exporter_build_info",
            "A metric with a constant '1' value labeled by exporter version and python version.",
            labels=["version", "python_version"],
        )
        yield GaugeMetricFamily(
            "dgx_scrape_collector_success",
            "Whether a collector succeeded (1=success, 0=failure/unavailable).",
            labels=["collector"],
        )
        yield GaugeMetricFamily(
            "dgx_scrape_collector_duration_seconds",
            "Duration of a collector scrape in seconds.",
            labels=["collector"],
        )
        for collector in self.active_collectors:
            if hasattr(collector, "describe"):
                yield from collector.describe()

    def collect(self) -> Iterable[Metric]:
        families: List[Metric] = []

        # Exporter build info
        build_info = GaugeMetricFamily(
            "dgx_exporter_build_info",
            "A metric with a constant '1' value labeled by exporter version and python version.",
            labels=["version", "python_version"],
        )
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        build_info.add_metric([self.version, py_ver], 1.0)
        families.append(build_info)

        success = GaugeMetricFamily(
            "dgx_scrape_collector_success",
            "Whether a collector succeeded (1=success, 0=failure/unavailable).",
            labels=["collector"],
        )
        duration = GaugeMetricFamily(
            "dgx_scrape_collector_duration_seconds",
            "Duration of a collector scrape in seconds.",
            labels=["collector"],
        )

        with self.lock:
            for collector in self.active_collectors:
                start = time.perf_counter()
                try:
                    families.extend(list(collector.collect()))
                    ok = 1.0
                except CollectorUnavailable as e:
                    logger.debug("Collector '%s' unavailable: %s", collector.name, e)
                    ok = 0.0
                except Exception as e:
                    logger.exception("Collector '%s' raised an unhandled exception: %s", collector.name, e)
                    ok = 0.0

                success.add_metric([collector.name], ok)
                duration.add_metric([collector.name], time.perf_counter() - start)

            families.append(success)
            families.append(duration)

        return families


class MetricsHandler(PromMetricsHandler):
    """
    HTTP request handler subclassing prometheus_client's MetricsHandler
    to provide standard exposition features (content negotiation, gzip, ?name[]= filtering)
    while adding /healthz and / endpoints.
    """
    active_collectors: List[BaseCollector] = []

    @property
    def current_registry(self) -> Optional[CollectorRegistry]:
        val = getattr(self.server, "registry", None)
        if val is not None:
            return val
        return getattr(self, "registry", None)

    @property
    def current_active_collectors(self) -> List[BaseCollector]:
        val = getattr(self.server, "active_collectors", None)
        if val is not None:
            return val
        return getattr(self, "active_collectors", [])

    @classmethod
    def factory(cls, registry: CollectorRegistry, active_collectors: Optional[List[BaseCollector]] = None) -> type:
        return type(
            cls.__name__,
            (cls,),
            {
                "registry": registry,
                "active_collectors": active_collectors or [],
            },
        )

    def _clean_path(self) -> str:
        parsed = urllib.parse.urlsplit(self.path).path
        return parsed.rstrip("/") or "/"

    def do_HEAD(self) -> None:
        """Handle HEAD requests for health checks and probe verifications."""
        path = self._clean_path()
        if path == "/metrics":
            _, content_type = choose_encoder(self.headers.get("Accept"))
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
        elif path in ("/healthz", "/health"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
        elif path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
        else:
            self.send_error(404)

    def do_GET(self) -> None:
        path = self._clean_path()
        if path == "/metrics":
            # Delegate to prometheus_client's handler for negotiation, gzip, name[] filtering
            return super().do_GET()
        if path in ("/healthz", "/health"):
            return self._handle_health()
        if path == "/":
            return self._handle_root()
        self.send_error(404)

    def _handle_health(self) -> None:
        collectors_list = self.current_active_collectors
        collector_names = [c.name for c in collectors_list]
        health_data = {
            "status": "healthy",
            "collectors": collector_names,
            "active_collectors": collector_names,
            "timestamp": time.time(),
        }
        payload = json.dumps(health_data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _handle_root(self) -> None:
        doc = (
            "DGX Extensible System & GPU Prometheus Metrics Exporter\n\n"
            "Endpoints:\n"
            "  GET  /metrics  - Prometheus exposition format metrics\n"
            "  HEAD /metrics  - Probe headers\n"
            "  GET  /healthz  - Health check endpoint\n"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(doc)))
        self.end_headers()
        self.wfile.write(doc)

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("%s - - [%s] %s", self.client_address[0], self.log_date_time_string(), format % args)


def make_handler(registry: CollectorRegistry, active_collectors: List[BaseCollector]) -> type:
    return MetricsHandler.factory(registry, active_collectors)


def run_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    config: Optional[Dict[str, Any]] = None,
    config_path: Optional[str] = None,
    active_collectors: Optional[List[BaseCollector]] = None,
) -> int:
    """Run Prometheus metrics exporter daemon over HTTP."""
    if config is None:
        config = load_config(config_path)

    log_level = config.get("logging", {}).get("level", "INFO")
    setup_logging(log_level)

    if active_collectors is None:
        active_collectors = build_collectors(config.get("collectors", {}))

    if not active_collectors:
        logger.warning("No metric collectors are active.")

    collection_lock = threading.Lock()
    registry = CollectorRegistry(auto_describe=False)

    # Register standard runtime collectors (process, platform, python GC)
    ProcessCollector(registry=registry)
    PlatformCollector(registry=registry)
    GCCollector(registry=registry)

    # Register DGX orchestrator collector
    registry.register(DGXMetricsCollector(active_collectors, collection_lock))

    handler_cls = make_handler(registry, active_collectors)

    server_address = (host, port)
    server = ThreadingHTTPServer(server_address, handler_cls)
    server.daemon_threads = True
    server.registry = registry
    server.active_collectors = active_collectors

    logger.info("Serving DGX Prometheus metrics at http://%s:%d/metrics", host, port)
    logger.info("Health check endpoint available at http://%s:%d/healthz", host, port)
    logger.info("Active collectors: [%s]", ", ".join(c.name for c in active_collectors))

    shutdown_started = threading.Event()

    def shutdown_signal_handler(signum, frame):
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        sig_name = signal.Signals(signum).name if hasattr(signal, "Signals") else str(signum)
        logger.info("Received signal %s (%d), initiating graceful shutdown...", sig_name, signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGTERM, shutdown_signal_handler)
            signal.signal(signal.SIGINT, shutdown_signal_handler)
        except (ValueError, AttributeError):
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt received, stopping server...")
    except Exception as e:
        logger.error("HTTP server encountered an error: %s", e, exc_info=True)
    finally:
        server.server_close()
        logger.info("Closing active collectors...")
        with collection_lock:
            for collector in active_collectors:
                try:
                    collector.close()
                except Exception as e:
                    logger.debug("Error closing collector %s: %s", collector.name, e)
        logger.info("DGX Metrics Collector shut down successfully.")

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="DGX Extensible System & GPU Prometheus Metrics Collector")
    parser.add_argument("--host", "-H", type=str, default=None, help="Host address to bind HTTP server to")
    parser.add_argument("--port", "-p", type=int, default=None, help="Port to bind HTTP server to")
    parser.add_argument("--config", "-c", type=str, default=None, help="Path to YAML configuration file")
    parser.add_argument("--list", action="store_true", help="List available collectors and exit")

    args = parser.parse_args()

    if args.list:
        print("Available Collectors:")
        for name, cls in COLLECTOR_REGISTRY.items():
            doc = cls.__doc__.strip().splitlines()[0] if cls.__doc__ else cls.__name__
            print(f"  - {name}: {doc}")
        sys.exit(0)

    # HTTP daemon server mode: load config once
    config = load_config(args.config)
    server_cfg = config.get("server", {})

    host = (
        args.host
        or os.environ.get("METRICS_SERVER_HOST")
        or server_cfg.get("host", "0.0.0.0")
    )

    port_env = os.environ.get("METRICS_SERVER_PORT")
    if args.port is not None:
        port = args.port
        if port <= 0 or port > 65535:
            logger.error("Invalid --port '%s': port must be between 1 and 65535.", port)
            raise ValueError(f"Invalid --port '{port}': port must be between 1 and 65535.")
    elif port_env is not None and port_env != "":
        try:
            port = int(port_env)
        except ValueError:
            logger.error("Invalid METRICS_SERVER_PORT '%s': must be an integer between 1 and 65535.", port_env)
            raise ValueError(f"Invalid METRICS_SERVER_PORT '{port_env}': must be an integer between 1 and 65535.")
        if port <= 0 or port > 65535:
            logger.error("Invalid METRICS_SERVER_PORT '%s': port must be between 1 and 65535.", port_env)
            raise ValueError(f"Invalid METRICS_SERVER_PORT '{port_env}': port must be between 1 and 65535.")
    else:
        raw_port = server_cfg.get("port", 8000)
        try:
            port = int(raw_port)
        except (ValueError, TypeError):
            logger.error("Invalid server.port '%s' in configuration: must be an integer between 1 and 65535.", raw_port)
            raise ValueError(f"Invalid server.port '{raw_port}' in configuration: must be an integer between 1 and 65535.")
        if port <= 0 or port > 65535:
            logger.error("Invalid server.port '%s' in configuration: must be between 1 and 65535.", raw_port)
            raise ValueError(f"Invalid server.port '{raw_port}' in configuration: must be between 1 and 65535.")

    exit_code = run_server(host=host, port=int(port), config=config)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
