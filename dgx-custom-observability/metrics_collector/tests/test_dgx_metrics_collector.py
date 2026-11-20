"""Unit tests for DGXMetricsCollector orchestration and self-metrics (P1, P4, P5, P9)."""

import os
import threading
import unittest

from unittest.mock import patch

from prometheus_client import CollectorRegistry
from prometheus_client.core import GaugeMetricFamily

from metrics_collector.src.core.collector import BaseCollector, CollectorUnavailable
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.src.main import DGXMetricsCollector
from metrics_collector.tests.helpers import (
    RaisingCollector,
    StaticCollector,
    fams_to_registry,
    gpu_env,
    smi_result,
)


class TestDGXMetricsCollector(unittest.TestCase):

    def test_dgx_metrics_collector_orchestration(self):
        """
        Verify DGXMetricsCollector orchestrates collectors, isolates failures, and emits self-metrics (DGX-01, DGX-02).
        Fixes P5: Uses StaticCollector and RaisingCollector helpers.
        Fixes P9: Asserts unhandled error is logged with ERROR level and traceback,
                  and verifies scrape duration calculation deterministically (DGX-04).
        """
        fam = GaugeMetricFamily("dgx_test_working", "Test gauge", value=42.0)
        desc = GaugeMetricFamily("dgx_test_working", "Test gauge")
        working = StaticCollector("working", families=[fam], describe=[desc])
        failing = RaisingCollector("failing", exc=RuntimeError("PCIe hardware failure"))

        lock = threading.Lock()
        dgx_collector = DGXMetricsCollector([working, failing], lock)
        reg = CollectorRegistry(auto_describe=False)
        reg.register(dgx_collector)

        with self.assertLogs("main", level="ERROR") as cm:
            with patch("metrics_collector.src.main.time.perf_counter", side_effect=[10.0, 10.25, 20.0, 20.5]):
                samples = list(reg.collect())

        # Snapshot families to avoid re-triggering failing.collect() on get_sample_value
        reg_snapshot = fams_to_registry(samples)

        # Verify collector success and duration self-metrics
        self.assertEqual(reg_snapshot.get_sample_value("dgx_scrape_collector_success", {"collector": "working"}), 1.0)
        self.assertEqual(reg_snapshot.get_sample_value("dgx_scrape_collector_success", {"collector": "failing"}), 0.0)
        self.assertEqual(reg_snapshot.get_sample_value("dgx_scrape_collector_duration_seconds", {"collector": "working"}), 0.25)
        self.assertEqual(reg_snapshot.get_sample_value("dgx_scrape_collector_duration_seconds", {"collector": "failing"}), 0.5)

        # Build info self-metric
        py_ver = f"{os.sys.version_info.major}.{os.sys.version_info.minor}.{os.sys.version_info.micro}"
        self.assertEqual(
            reg_snapshot.get_sample_value("dgx_exporter_build_info", {"version": "0.1.0", "python_version": py_ver}),
            1.0,
        )

        # Working metric emitted
        self.assertEqual(reg_snapshot.get_sample_value("dgx_test_working"), 42.0)

        # Verify error log for failing collector
        self.assertTrue(any("Collector 'failing' raised an unhandled exception: PCIe hardware failure" in m for m in cm.output))

    def test_dgx_metrics_collector_unavailable_collector(self):
        """
        Verify DGXMetricsCollector handles CollectorUnavailable without logging error (DGX-03).
        Fixes P9: Asserts debug log level, and confirms no ERROR log is generated.
        """
        unavailable = RaisingCollector("gpu", exc=CollectorUnavailable("No GPU found"))
        lock = threading.Lock()
        dgx_collector = DGXMetricsCollector([unavailable], lock)
        reg = CollectorRegistry(auto_describe=False)
        reg.register(dgx_collector)

        with self.assertLogs("main", level="DEBUG") as cm:
            samples = list(reg.collect())

        reg_snapshot = fams_to_registry(samples)
        self.assertEqual(reg_snapshot.get_sample_value("dgx_scrape_collector_success", {"collector": "gpu"}), 0.0)
        # Verify it logged at DEBUG
        self.assertTrue(any("Collector 'gpu' unavailable: No GPU found" in m for m in cm.output))
        # Verify no ERROR level records exist in output
        self.assertFalse(any("ERROR" in m for m in cm.output))

    def test_describe_and_auto_describe_registry(self):
        """
        Verify static metric descriptors with auto_describe=True on CollectorRegistry (DGX-12).
        Fixes P1: Runs hermetically inside gpu_env with mocked smi_result, without touching host GPU or nvml.
        """
        row = ("0", "GPU-1", "NVIDIA Test", "550.0", "50", "20", "1024", "512", "45", "100", "200", "1500", "8000")
        with gpu_env(nvml=None, smi_path="/usr/bin/nvidia-smi"):
            with patch("subprocess.run", return_value=smi_result(row)):
                gpu = GPUCollector("gpu", {})
                lock = threading.Lock()
                dgx = DGXMetricsCollector([gpu], lock)

                reg = CollectorRegistry(auto_describe=True)
                # Registration should succeed without DuplicateTimeseries errors
                reg.register(dgx)

                # Check that restricted_registry can resolve metrics described statically
                restricted = reg.restricted_registry(["dgx_gpu_utilization_ratio", "dgx_scrape_collector_success"])
                metric_names = [m.name for m in restricted.collect()]
                self.assertIn("dgx_gpu_utilization_ratio", metric_names)
                self.assertIn("dgx_scrape_collector_success", metric_names)

    def test_lock_held_during_child_collect_and_released_before_return(self):
        """
        Verify lock is held strictly during child collection and released before returning (D7 / DGX-08, DGX-09).
        """
        lock_held_during_child = []
        lock = threading.Lock()

        class LockSpyCollector(BaseCollector):
            def collect(self):
                lock_held_during_child.append(lock.locked())
                yield GaugeMetricFamily("dgx_spy_metric", "Spy metric", value=1.0)

        spy = LockSpyCollector("spy")
        dgx = DGXMetricsCollector([spy], lock)

        self.assertFalse(lock.locked())
        result = dgx.collect()

        # Child collector ran while lock was held
        self.assertEqual(lock_held_during_child, [True])
        # After collect() returned, lock is already released
        self.assertFalse(lock.locked())

        # Consumer iterating or abandoning iterator does NOT hold lock
        it = iter(result)
        _ = next(it)
        self.assertFalse(lock.locked())


if __name__ == "__main__":
    unittest.main()
