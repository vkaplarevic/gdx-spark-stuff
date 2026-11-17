import argparse
import logging
import sys
import time
from .config import load_config
from .core.metric import MetricBatch
from .core.registry import COLLECTOR_REGISTRY, build_collectors
from .prometheus_writer import write_prometheus_file

# Import collectors so decorators register them
from . import collectors  # noqa: F401


def setup_logging(level_name: str = "INFO") -> None:
    numeric_level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def run_collection(config_path: str = None, override_output: str = None) -> int:
    config = load_config(config_path)

    log_level = config.get("logging", {}).get("level", "INFO")
    setup_logging(log_level)
    logger = logging.getLogger("main")

    output_path = override_output or config.get("output_path", "/output/custom_metrics.prom")

    active_collectors = build_collectors(config.get("collectors", {}))
    if not active_collectors:
        logger.warning("No metric collectors are active.")
        return 1

    batch = MetricBatch(timestamp=time.time())
    batch.metadata = {
        "active_collectors": [c.name for c in active_collectors],
    }

    # Execute all active collectors
    for collector in active_collectors:
        try:
            metrics = collector.collect()
            batch.extend(metrics)
        except Exception as e:
            logger.error("Collector '%s' raised an unhandled exception: %s", collector.name, e, exc_info=True)

    # Write directly to Prometheus exposition file
    try:
        write_prometheus_file(batch.metrics, output_path=output_path)
        logger.info(
            "Collection cycle completed: %d metrics collected from [%s] -> %s",
            len(batch.metrics),
            ", ".join(c.name for c in active_collectors),
            output_path,
        )
    except Exception as e:
        logger.error("Failed writing Prometheus metrics: %s", e, exc_info=True)
        return 1

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="DGX Extensible System & GPU Prometheus Metrics Collector")
    parser.add_argument("--config", "-c", type=str, default=None, help="Path to YAML configuration file")
    parser.add_argument("--output", "-o", type=str, default=None, help="Override Prometheus .prom output file path")
    parser.add_argument("--list", action="store_true", help="List available collectors and exit")

    args = parser.parse_args()

    if args.list:
        print("Available Collectors:")
        for name, cls in COLLECTOR_REGISTRY.items():
            doc = cls.__doc__.strip().splitlines()[0] if cls.__doc__ else cls.__name__
            print(f"  - {name}: {doc}")
        sys.exit(0)

    exit_code = run_collection(config_path=args.config, override_output=args.output)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
