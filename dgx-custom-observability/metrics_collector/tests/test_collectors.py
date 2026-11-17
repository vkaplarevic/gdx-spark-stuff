import os
import unittest
from unittest.mock import patch
import tempfile
from metrics_collector.src.core.metric import Metric
from metrics_collector.src.core.registry import COLLECTOR_REGISTRY
from metrics_collector.src.collectors.cpu import CPUCollector
from metrics_collector.src.collectors.memory import MemoryCollector
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.src.prometheus_writer import format_prometheus, write_prometheus_file


class TestCollectorsAndPrometheusWriter(unittest.TestCase):

    def test_registry_registration(self):
        self.assertIn("cpu", COLLECTOR_REGISTRY)
        self.assertIn("memory", COLLECTOR_REGISTRY)
        self.assertIn("gpu", COLLECTOR_REGISTRY)

    def test_cpu_collector(self):
        collector = CPUCollector("cpu", {"per_cpu": True, "sample_interval_sec": 0.1})
        metrics = collector.collect()
        self.assertTrue(len(metrics) > 0)
        metric_names = [m.name for m in metrics]
        self.assertIn("system_cpu_utilization_percent", metric_names)
        self.assertIn("system_cpu_count", metric_names)

    def test_memory_collector(self):
        collector = MemoryCollector("memory", {})
        metrics = collector.collect()
        self.assertTrue(len(metrics) > 0)
        metric_names = [m.name for m in metrics]
        self.assertIn("system_memory_utilization_percent", metric_names)
        self.assertIn("system_memory_total_bytes", metric_names)

    def test_gpu_collector(self):
        collector = GPUCollector("gpu", {})
        metrics = collector.collect()
        self.assertIsInstance(metrics, list)

    def test_gpu_collector_fallback_when_no_gpu(self):
        """Simulate a machine without CUDA, pynvml, or nvidia-smi."""
        with patch("shutil.which", return_value=None):
            collector = GPUCollector("gpu", {})
            collector._nvml_initialized = False
            metrics = collector.collect()
            self.assertEqual(metrics, [])

    def test_gpu_collector_fallback_when_nvidia_smi_fails(self):
        """Simulate nvidia-smi command failing (e.g. driver mismatch)."""
        with patch("shutil.which", return_value="/usr/bin/nvidia-smi"):
            with patch("subprocess.run", side_effect=Exception("Failed to communicate with driver")):
                collector = GPUCollector("gpu", {})
                collector._nvml_initialized = False
                metrics = collector.collect()
                self.assertEqual(metrics, [])

    def test_prometheus_exposition_format_grouping(self):
        metrics = [
            Metric(name="gpu_util", value=25.0, description="GPU Util", labels={"gpu": "0"}),
            Metric(name="cpu_util", value=50.0, description="CPU Util"),
            Metric(name="gpu_util", value=30.0, description="GPU Util", labels={"gpu": "1"}),
        ]
        text = format_prometheus(metrics)
        lines = text.strip().splitlines()

        gpu_indices = [i for i, line in enumerate(lines) if "gpu_util{" in line]
        self.assertEqual(len(gpu_indices), 2)
        self.assertEqual(gpu_indices[1], gpu_indices[0] + 1, "Prometheus samples of same metric must be grouped consecutively!")

        help_gpu = [line for line in lines if line.startswith("# HELP gpu_util")]
        self.assertEqual(len(help_gpu), 1)

    def test_prometheus_special_floats(self):
        metrics = [
            Metric(name="nan_metric", value=float("nan")),
            Metric(name="inf_metric", value=float("inf")),
            Metric(name="neginf_metric", value=float("-inf")),
        ]
        text = format_prometheus(metrics)
        self.assertIn("nan_metric NaN", text)
        self.assertIn("inf_metric +Inf", text)
        self.assertIn("neginf_metric -Inf", text)

    def test_write_prometheus_file_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            prom_path = os.path.join(tmpdir, "test.prom")
            metrics = [Metric(name="test_gauge", value=42.0, description="Test gauge", labels={"role": "dgx"})]
            write_prometheus_file(metrics, output_path=prom_path)

            self.assertTrue(os.path.exists(prom_path))
            file_mode = oct(os.stat(prom_path).st_mode & 0o777)
            self.assertEqual(file_mode, "0o644", "Prometheus textfile must have 0644 permissions")


if __name__ == "__main__":
    unittest.main()
