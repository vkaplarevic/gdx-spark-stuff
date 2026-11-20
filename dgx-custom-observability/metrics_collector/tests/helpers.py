"""Shared test fixtures, fakes, and isolation helpers for metrics_collector tests."""

import contextlib
import io
import logging
import subprocess
import sys
import threading
import types
from http.server import ThreadingHTTPServer
from typing import Any, Dict, Iterable, List, Optional, Tuple
from unittest.mock import patch

from prometheus_client import CollectorRegistry
from prometheus_client.core import Metric

from metrics_collector.src.core.collector import BaseCollector
from metrics_collector.src.core.registry import COLLECTOR_REGISTRY
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.src.main import DGXMetricsCollector, MetricsHandler, make_handler


class FakeNVML(types.ModuleType):
    """
    Deterministic NVML fake module providing constants and mock implementations
    for pynvml functions.
    """

    NVML_TEMPERATURE_GPU = 0
    NVML_CLOCK_SM = 1
    NVML_CLOCK_MEM = 2

    def __init__(
        self,
        gpus: Optional[List[Dict[str, Any]]] = None,
        driver: Any = b"580.95",
        init_error: Optional[Exception] = None,
        count_error: Optional[Exception] = None,
        shutdown_error: Optional[Exception] = None,
    ):
        super().__init__("pynvml")
        self.gpus = gpus or []
        self.driver = driver
        self.init_error = init_error
        self.count_error = count_error
        self.shutdown_error = shutdown_error

        self.init_calls = 0
        self.shutdown_calls = 0
        self.clock_calls: List[Tuple[int, int]] = []
        self.func_call_counts: Dict[str, int] = {}

    def _track(self, name: str):
        self.func_call_counts[name] = self.func_call_counts.get(name, 0) + 1

    def nvmlInit(self) -> None:
        self._track("nvmlInit")
        self.init_calls += 1
        if self.init_error:
            raise self.init_error

    def nvmlShutdown(self) -> None:
        self._track("nvmlShutdown")
        self.shutdown_calls += 1
        if self.shutdown_error:
            raise self.shutdown_error

    def nvmlSystemGetDriverVersion(self) -> Any:
        self._track("nvmlSystemGetDriverVersion")
        if isinstance(self.driver, Exception):
            raise self.driver
        return self.driver

    def nvmlDeviceGetCount(self) -> int:
        self._track("nvmlDeviceGetCount")
        if self.count_error:
            raise self.count_error
        return len(self.gpus)

    def nvmlDeviceGetHandleByIndex(self, index: int) -> int:
        self._track("nvmlDeviceGetHandleByIndex")
        if index < 0 or index >= len(self.gpus):
            raise IndexError(f"Device index {index} out of range")
        gpu = self.gpus[index]
        if "handle_error" in gpu and isinstance(gpu["handle_error"], Exception):
            raise gpu["handle_error"]
        return index

    def nvmlDeviceGetName(self, handle: int) -> Any:
        self._track("nvmlDeviceGetName")
        val = self.gpus[handle].get("name", "NVIDIA Test GPU")
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetUUID(self, handle: int) -> Any:
        self._track("nvmlDeviceGetUUID")
        val = self.gpus[handle].get("uuid", f"GPU-TEST-UUID-{handle}")
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetUtilizationRates(self, handle: int) -> Any:
        self._track("nvmlDeviceGetUtilizationRates")
        val = self.gpus[handle].get("util", (0, 0))
        if isinstance(val, Exception):
            raise val
        gpu_util, mem_util = val
        return type("Rates", (), {"gpu": gpu_util, "memory": mem_util})()

    def nvmlDeviceGetMemoryInfo(self, handle: int) -> Any:
        self._track("nvmlDeviceGetMemoryInfo")
        val = self.gpus[handle].get("mem", (0, 0))
        if isinstance(val, Exception):
            raise val
        total, used = val
        return type("Mem", (), {"total": total, "used": used, "free": total - used})()

    def nvmlDeviceGetTemperature(self, handle: int, sensor_type: int) -> Any:
        self._track("nvmlDeviceGetTemperature")
        val = self.gpus[handle].get("temp", 0)
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetPowerUsage(self, handle: int) -> Any:
        self._track("nvmlDeviceGetPowerUsage")
        val = self.gpus[handle].get("power_mw", 0)
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetEnforcedPowerLimit(self, handle: int) -> Any:
        self._track("nvmlDeviceGetEnforcedPowerLimit")
        val = self.gpus[handle].get("limit_mw", 0)
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetTotalEnergyConsumption(self, handle: int) -> Any:
        self._track("nvmlDeviceGetTotalEnergyConsumption")
        val = self.gpus[handle].get("energy_mj", 0)
        if isinstance(val, Exception):
            raise val
        return val

    def nvmlDeviceGetClockInfo(self, handle: int, clock_type: int) -> Any:
        self._track("nvmlDeviceGetClockInfo")
        self.clock_calls.append((handle, clock_type))
        if clock_type == self.NVML_CLOCK_SM:
            val = self.gpus[handle].get("sm_mhz", 0)
        elif clock_type == self.NVML_CLOCK_MEM:
            val = self.gpus[handle].get("mem_mhz", 0)
        else:
            val = 0
        if isinstance(val, Exception):
            raise val
        return val


@contextlib.contextmanager
def gpu_env(nvml: Optional[Any] = None, smi_path: Optional[str] = None):
    """
    Hermetic execution environment context manager that isolates host NVML and nvidia-smi.
    A None entry in sys.modules['pynvml'] forces 'import pynvml' to raise ImportError.
    """
    modules_patch = patch.dict(sys.modules, {"pynvml": nvml or None})
    which_patch = patch("shutil.which", return_value=smi_path)
    with modules_patch, which_patch:
        yield


@contextlib.contextmanager
def make_gpu_collector(
    nvml: Optional[Any] = None,
    smi_path: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
):
    """
    Builds a GPUCollector inside gpu_env.
    Yields the collector instance while keeping the patches active.
    """
    with gpu_env(nvml=nvml, smi_path=smi_path):
        collector = GPUCollector("gpu", config or {})
        yield collector


def smi_result(*rows: Any, stdout: Optional[str] = None) -> subprocess.CompletedProcess:
    """Build a mock CompletedProcess representing nvidia-smi CLI execution."""
    if stdout is None:
        stdout = "\n".join(", ".join(map(str, r)) for r in rows)
        if stdout:
            stdout += "\n"
    return subprocess.CompletedProcess(args=["nvidia-smi"], returncode=0, stdout=stdout, stderr="")


def fams_to_registry(fams: Iterable[Metric]) -> CollectorRegistry:
    """
    Wraps an iterable of metric families in a throwaway collector registered
    on a new CollectorRegistry(auto_describe=False).
    """
    families_list = list(fams)
    reg = CollectorRegistry(auto_describe=False)

    class _HolderCollector(BaseCollector):
        def __init__(self):
            super().__init__("holder", {})

        def collect(self):
            yield from families_list

    reg.register(_HolderCollector())
    return reg


class StaticCollector(BaseCollector):
    """Test collector that yields predetermined families and descriptors."""

    def __init__(
        self,
        name: str = "static",
        families: Optional[Iterable[Metric]] = None,
        describe: Optional[Iterable[Metric]] = None,
    ):
        super().__init__(name, {})
        self.families = list(families or [])
        self.describe_families = list(describe or [])
        self.collect_count = 0

    def describe(self) -> Iterable[Metric]:
        yield from self.describe_families

    def collect(self) -> Iterable[Metric]:
        self.collect_count += 1
        yield from self.families


class RaisingCollector(BaseCollector):
    """Test collector that can optionally yield a family before raising an exception."""

    def __init__(
        self,
        name: str = "raising",
        exc: Optional[Exception] = None,
        yield_first: Optional[Metric] = None,
    ):
        super().__init__(name, {})
        self.exc = exc or RuntimeError("Collector failed")
        self.yield_first = yield_first
        self.collect_count = 0

    def collect(self) -> Iterable[Metric]:
        self.collect_count += 1
        if self.yield_first is not None:
            yield self.yield_first
        raise self.exc


@contextlib.contextmanager
def running_exporter(collectors: List[BaseCollector], registry: Optional[CollectorRegistry] = None):
    """
    Starts an ephemeral ThreadingHTTPServer on 127.0.0.1:0 serving Prometheus metrics.
    Yields base_url and reliably shuts down and cleans up resources on exit.
    """
    if registry is None:
        registry = CollectorRegistry(auto_describe=False)
        lock = threading.Lock()
        registry.register(DGXMetricsCollector(collectors, lock))

    handler_cls = make_handler(registry, collectors)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server.daemon_threads = True
    host, port = server.server_address
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    base_url = f"http://{host}:{port}"
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


class IsolatedGlobalsMixin:
    """
    Test mixin that snapshots and restores module globals and class attributes
    to prevent test pollution (fixes P2, P3).
    """

    def setUp(self):
        super().setUp()
        self._orig_collector_registry = COLLECTOR_REGISTRY.copy()
        self._had_metrics_handler_registry = hasattr(MetricsHandler, "registry")
        self._orig_metrics_handler_registry = getattr(MetricsHandler, "registry", None)
        self._orig_metrics_handler_active_collectors = getattr(MetricsHandler, "active_collectors", None)
        root_logger = logging.getLogger()
        self._orig_root_handlers = root_logger.handlers[:]
        self._orig_root_level = root_logger.level

    def tearDown(self):
        COLLECTOR_REGISTRY.clear()
        COLLECTOR_REGISTRY.update(self._orig_collector_registry)
        if self._had_metrics_handler_registry:
            MetricsHandler.registry = self._orig_metrics_handler_registry
        elif hasattr(MetricsHandler, "registry"):
            delattr(MetricsHandler, "registry")
        MetricsHandler.active_collectors = self._orig_metrics_handler_active_collectors
        root_logger = logging.getLogger()
        root_logger.handlers = self._orig_root_handlers
        root_logger.setLevel(self._orig_root_level)
        super().tearDown()


@contextlib.contextmanager
def capture_stdout():
    """Context manager capturing stdout into a StringIO buffer."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf
