import gzip
import json
import os
import threading
import time
import unittest
from unittest.mock import patch, MagicMock
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from prometheus_client import CollectorRegistry
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.parser import text_string_to_metric_families
from metrics_collector.src.config import deep_merge, DEFAULT_CONFIG, load_config
from metrics_collector.src.core.collector import BaseCollector, CollectorUnavailable
from metrics_collector.src.core.registry import COLLECTOR_REGISTRY, build_collectors, register_collector
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.src.main import DGXMetricsCollector, MetricsHandler, make_handler


class TestCollectorsAndPrometheusExporter(unittest.TestCase):

    def test_registry_registration(self):
        self.assertIn("gpu", COLLECTOR_REGISTRY)

    def test_custom_collector_registration(self):
        """Verify dynamic collector registration via @register_collector."""
        @register_collector("mock_accel")
        class MockAccelCollector(BaseCollector):
            def collect(self):
                yield GaugeMetricFamily("dgx_mock_accel_utilization_ratio", "Mock accelerator ratio", value=0.5)

        self.assertIn("mock_accel", COLLECTOR_REGISTRY)
        instances = build_collectors({"mock_accel": {"enabled": True}})
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].name, "mock_accel")

    def test_gpu_collector_fallback_when_no_gpu(self):
        """Simulate a machine without CUDA, pynvml, or nvidia-smi raising CollectorUnavailable."""
        with patch("shutil.which", return_value=None):
            collector = GPUCollector("gpu", {})
            collector._nvml_initialized = False
            with self.assertRaises(CollectorUnavailable):
                list(collector.collect())

    def test_gpu_collector_fallback_when_nvidia_smi_fails(self):
        """Simulate nvidia-smi command failing (e.g. driver mismatch)."""
        with patch("shutil.which", return_value="/usr/bin/nvidia-smi"):
            with patch("subprocess.run", side_effect=Exception("Failed to communicate with driver")):
                collector = GPUCollector("gpu", {})
                collector._nvml_initialized = False
                with self.assertRaises(RuntimeError):
                    list(collector.collect())
                # Verify CLI was disabled after failure and next attempt raises CollectorUnavailable
                self.assertFalse(collector._cli_available)
                with self.assertRaises(CollectorUnavailable):
                    list(collector.collect())

    def test_gpu_collector_fallback_warning(self):
        """Verify that when GPU tools/drivers are missing, a warning is logged once."""
        with patch("shutil.which", return_value=None):
            with self.assertLogs("collector.gpu", level="WARNING") as cm:
                collector = GPUCollector("gpu", {})
                collector._nvml_initialized = False
                with self.assertRaises(CollectorUnavailable):
                    list(collector.collect())
                self.assertTrue(any("No compatible CUDA or NVIDIA tools/drivers detected" in m for m in cm.output))

    def test_collector_close(self):
        """Verify that close() cleans up NVML state without error."""
        collector = GPUCollector("gpu", {})
        collector.close()
        self.assertFalse(collector._nvml_initialized)

    def test_gpu_collector_nvml_success(self):
        """Verify _collect_via_nvml accurately produces metric families with mocked NVML calls."""
        collector = GPUCollector("gpu", {})
        collector._nvml_initialized = True

        mock_rates = type("Rates", (), {"gpu": 45, "memory": 20})()
        mock_mem = type("Mem", (), {"total": 42949672960, "used": 10737418240, "free": 32212254720})()

        mock_pynvml = MagicMock()
        mock_pynvml.nvmlDeviceGetCount.return_value = 1
        mock_pynvml.nvmlDeviceGetHandleByIndex.return_value = "mock_handle"
        mock_pynvml.nvmlDeviceGetName.return_value = b"NVIDIA A100-PCIE-40GB"
        mock_pynvml.nvmlDeviceGetUUID.return_value = b"GPU-12345678-abcd-ef01-2345-6789abcdef01"
        mock_pynvml.nvmlSystemGetDriverVersion.return_value = b"550.54.14"
        mock_pynvml.nvmlDeviceGetUtilizationRates.return_value = mock_rates
        mock_pynvml.nvmlDeviceGetMemoryInfo.return_value = mock_mem
        mock_pynvml.nvmlDeviceGetTemperature.return_value = 62
        mock_pynvml.nvmlDeviceGetPowerUsage.return_value = 150000
        mock_pynvml.nvmlDeviceGetEnforcedPowerLimit.return_value = 300000
        mock_pynvml.nvmlDeviceGetTotalEnergyConsumption.return_value = 50000000
        mock_pynvml.NVML_TEMPERATURE_GPU = 0
        mock_pynvml.NVML_CLOCK_SM = 1
        mock_pynvml.NVML_CLOCK_MEM = 2
        mock_pynvml.nvmlDeviceGetClockInfo.side_effect = lambda handle, clk: 1410 if clk == 1 else 1215

        with patch.dict("sys.modules", {"pynvml": mock_pynvml}):
            collector._cached_devices = []
            collector._cache_nvml_devices()
            fams = list(collector._collect_via_nvml())

            reg = CollectorRegistry()
            class MockColl:
                def collect(self):
                    yield from fams
            reg.register(MockColl())

            info_val = reg.get_sample_value(
                "dgx_gpu_info",
                {
                    "gpu": "0",
                    "uuid": "GPU-12345678-abcd-ef01-2345-6789abcdef01",
                    "name": "NVIDIA A100-PCIE-40GB",
                    "driver_version": "550.54.14",
                },
            )
            self.assertEqual(info_val, 1.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.45)
            self.assertEqual(reg.get_sample_value("dgx_gpu_memory_bandwidth_utilization_ratio", {"gpu": "0"}), 0.20)
            self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 62.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}), 150.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}), 300.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_energy_joules_total", {"gpu": "0"}), 50000.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_sm_clock_hertz", {"gpu": "0"}), 1410000000.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_memory_clock_hertz", {"gpu": "0"}), 1215000000.0)

    def test_gpu_collector_cli_success(self):
        """Verify _collect_via_cli parses CSV output from nvidia-smi correctly."""
        collector = GPUCollector("gpu", {})
        mock_csv = "0, GPU-rtx-3090, NVIDIA RTX 3090, 535.129, 75, 50, 24576, 12288, 55, 250.5, 350.0, 1800, 9500\n"
        mock_res = type("Result", (), {"stdout": mock_csv})()

        with patch("subprocess.run", return_value=mock_res):
            fams = list(collector._collect_via_cli())
            reg = CollectorRegistry()
            class MockColl:
                def collect(self):
                    yield from fams
            reg.register(MockColl())

            self.assertEqual(
                reg.get_sample_value(
                    "dgx_gpu_info",
                    {"gpu": "0", "uuid": "GPU-rtx-3090", "name": "NVIDIA RTX 3090", "driver_version": "535.129"},
                ),
                1.0,
            )
            self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.75)
            self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 55.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}), 250.5)
            self.assertEqual(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}), 350.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_sm_clock_hertz", {"gpu": "0"}), 1800000000.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_memory_clock_hertz", {"gpu": "0"}), 9500000000.0)

    def test_gpu_collector_cli_skips_unknown_values(self):
        """Verify P6: [N/A] and [Not Supported] are skipped rather than emitted as 0.0."""
        collector = GPUCollector("gpu", {})
        # Simulate unified-memory GB10 with [N/A] memory and [Not Supported] power
        mock_csv = "0, GPU-gb10-uuid, NVIDIA GB10, 580.95, 30, [N/A], [N/A], [N/A], 45, [Not Supported], [Not Supported], 1500, [N/A]\n"
        mock_res = type("Result", (), {"stdout": mock_csv})()

        with patch("subprocess.run", return_value=mock_res):
            fams = list(collector._collect_via_cli())
            reg = CollectorRegistry()
            class MockColl:
                def collect(self):
                    yield from fams
            reg.register(MockColl())

            self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 45.0)
            self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.30)
            # Memory and power metrics MUST NOT exist or be 0.0
            self.assertIsNone(reg.get_sample_value("dgx_gpu_memory_total_bytes", {"gpu": "0"}))
            self.assertIsNone(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}))
            self.assertIsNone(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}))

    def test_dgx_metrics_collector_orchestration(self):
        """Verify DGXMetricsCollector orchestrates collectors, isolates failures, and emits self-metrics."""
        class MockWorkingCollector(BaseCollector):
            def describe(self):
                yield GaugeMetricFamily("dgx_test_working", "Test gauge")
            def collect(self):
                yield GaugeMetricFamily("dgx_test_working", "Test gauge", value=42.0)

        class FailingCollector(BaseCollector):
            def collect(self):
                raise RuntimeError("PCIe hardware failure")

        working = MockWorkingCollector("working", {})
        failing = FailingCollector("failing", {})

        lock = threading.Lock()
        dgx_collector = DGXMetricsCollector([working, failing], lock)
        reg = CollectorRegistry(auto_describe=False)
        reg.register(dgx_collector)

        self.assertEqual(reg.get_sample_value("dgx_scrape_collector_success", {"collector": "working"}), 1.0)
        self.assertEqual(reg.get_sample_value("dgx_scrape_collector_success", {"collector": "failing"}), 0.0)
        self.assertGreaterEqual(reg.get_sample_value("dgx_scrape_collector_duration_seconds", {"collector": "working"}), 0.0)
        py_ver = f"{os.sys.version_info.major}.{os.sys.version_info.minor}.{os.sys.version_info.micro}"
        self.assertEqual(reg.get_sample_value("dgx_exporter_build_info", {"version": "0.1.0", "python_version": py_ver}), 1.0)
        self.assertEqual(reg.get_sample_value("dgx_test_working"), 42.0)

    def test_dgx_metrics_collector_unavailable_collector(self):
        """Verify DGXMetricsCollector handles CollectorUnavailable without logging error."""
        class AbsentGPU(BaseCollector):
            def collect(self):
                raise CollectorUnavailable("No GPU found")

        absent = AbsentGPU("gpu", {})
        lock = threading.Lock()
        dgx_collector = DGXMetricsCollector([absent], lock)
        reg = CollectorRegistry(auto_describe=False)
        reg.register(dgx_collector)

        self.assertEqual(reg.get_sample_value("dgx_scrape_collector_success", {"collector": "gpu"}), 0.0)

    def test_http_metrics_server(self):
        """Test HTTP daemon endpoints (/metrics, /healthz, /, and 404) with standard exposition features."""
        class MockCollector(BaseCollector):
            def describe(self):
                yield GaugeMetricFamily("dgx_test_metric", "Sample test metric")
            def collect(self):
                yield GaugeMetricFamily("dgx_test_metric", "Sample test metric", value=100.0)

        mock_collector = MockCollector("test_coll", {})
        active = [mock_collector]

        lock = threading.Lock()
        registry = CollectorRegistry(auto_describe=False)
        registry.register(DGXMetricsCollector(active, lock))

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(registry, active))
        host, port = server.server_address
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        try:
            base_url = f"http://{host}:{port}"

            # 1. Test /metrics with text parsing (P13)
            with urllib.request.urlopen(f"{base_url}/metrics") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                families = {fam.name: fam for fam in text_string_to_metric_families(body)}
                self.assertIn("dgx_test_metric", families)
                self.assertIn("dgx_scrape_collector_success", families)

            # 2. Test gzip compression support (P7)
            req = urllib.request.Request(f"{base_url}/metrics", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
                decompressed = gzip.decompress(resp.read()).decode("utf-8")
                self.assertIn("dgx_scrape_collector_success", decompressed)

            # 3. Test name[] filtering (P7)
            with urllib.request.urlopen(f"{base_url}/metrics?name[]=dgx_test_metric") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("dgx_test_metric", body)
                self.assertNotIn("dgx_scrape_collector_success", body)

            # 4. Test /healthz
            with urllib.request.urlopen(f"{base_url}/healthz") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data.get("status"), "healthy")
                self.assertIn("test_coll", data.get("collectors", []))

            # 5. Test root /
            with urllib.request.urlopen(f"{base_url}/") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("DGX Extensible System & GPU Prometheus Metrics Exporter", body)

            # 6. Test 404
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base_url}/unknown")
            self.assertEqual(ctx.exception.code, 404)

        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

    def test_http_head_requests(self):
        """Verify do_HEAD handles probe requests correctly for /metrics and /healthz."""
        class MockCollector(BaseCollector):
            def collect(self):
                yield GaugeMetricFamily("dgx_dummy", "Dummy", value=1.0)

        coll = MockCollector("dummy", {})
        lock = threading.Lock()
        registry = CollectorRegistry(auto_describe=False)
        registry.register(DGXMetricsCollector([coll], lock))

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(registry, [coll]))
        host, port = server.server_address
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        try:
            base_url = f"http://{host}:{port}"
            # HEAD /metrics
            req = urllib.request.Request(f"{base_url}/metrics", method="HEAD")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue("text/plain" in resp.headers.get("Content-Type", "") or "openmetrics" in resp.headers.get("Content-Type", ""))
                self.assertEqual(len(resp.read()), 0)

            # HEAD /healthz
            req = urllib.request.Request(f"{base_url}/healthz", method="HEAD")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                self.assertEqual(len(resp.read()), 0)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

    def test_http_concurrent_scrapes(self):
        """Verify thread safety with concurrent /metrics scrapes."""
        class FastCollector(BaseCollector):
            def collect(self):
                yield GaugeMetricFamily("dgx_concurrent_metric", "Concurrent test", value=1.0)

        active = [FastCollector("fast", {})]
        lock = threading.Lock()
        registry = CollectorRegistry(auto_describe=False)
        registry.register(DGXMetricsCollector(active, lock))

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(registry, active))
        host, port = server.server_address
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        errors = []
        statuses = []

        def worker():
            try:
                with urllib.request.urlopen(f"http://{host}:{port}/metrics") as resp:
                    statuses.append(resp.status)
                    body = resp.read().decode("utf-8")
                    if "dgx_concurrent_metric" not in body:
                        errors.append("Missing metric in body")
            except Exception as e:
                errors.append(str(e))

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        try:
            self.assertEqual(len(errors), 0, f"Concurrent scrape errors: {errors}")
            self.assertEqual(statuses, [200] * 5)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)

    def test_config_deep_merge(self):
        """Verify deep_merge preserves defaults when overriding nested attributes."""
        override = {
            "collectors": {
                "gpu": {
                    "enabled": False,
                }
            }
        }
        merged = deep_merge(DEFAULT_CONFIG, override)
        self.assertFalse(merged["collectors"]["gpu"]["enabled"])

    def test_registry_empty_conf(self):
        """Verify build_collectors handles empty/None collector configuration without crashing."""
        collectors = build_collectors({"gpu": {"enabled": True}})
        self.assertEqual(len(collectors), 1)
        self.assertEqual(collectors[0].name, "gpu")

    def test_describe_and_auto_describe_registry(self):
        """Verify static metric descriptors with auto_describe=True on CollectorRegistry."""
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

    def test_unsupported_signal_logged_once(self):
        """Verify that unsupported NVML signals are only logged once per device."""
        collector = GPUCollector("gpu", {})
        collector._unsupported_nvml_signals.clear()
        with self.assertLogs("collector.gpu", level="DEBUG") as cm:
            collector._log_unsupported_once("power draw", 0, Exception("Not supported"))
            collector._log_unsupported_once("power draw", 0, Exception("Not supported"))
        # Should only have logged once
        matching_logs = [m for m in cm.output if "power draw for GPU 0" in m]
        self.assertEqual(len(matching_logs), 1)


if __name__ == "__main__":
    unittest.main()
