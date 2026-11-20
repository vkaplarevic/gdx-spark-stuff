"""Unit tests for GPU collector lifecycle and fallback state machine (P1, P4, P9)."""

import subprocess
import unittest
from unittest.mock import patch

from metrics_collector.src.core.collector import CollectorUnavailable
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.tests.helpers import (
    FakeNVML,
    gpu_env,
    make_gpu_collector,
)


class TestGPULifecycle(unittest.TestCase):

    def test_gpu_collector_fallback_warning_logged_once(self):
        """
        Verify that when GPU tools/drivers are missing, a warning is logged exactly once (GPU-F-01).
        Fixes P1: Runs hermetically without host GPU.
        Fixes P9: Asserts exactly 1 warning across multiple collect() calls.
        """
        with gpu_env(nvml=None, smi_path=None):
            with self.assertLogs("collector.gpu", level="WARNING") as cm:
                collector = GPUCollector("gpu", {})
                for _ in range(3):
                    with self.assertRaises(CollectorUnavailable):
                        list(collector.collect())

            matching_logs = [m for m in cm.output if "No compatible CUDA or NVIDIA tools/drivers detected" in m]
            self.assertEqual(len(matching_logs), 1)

    def test_gpu_collector_fallback_when_no_gpu(self):
        """
        Simulate a machine without CUDA, pynvml, or nvidia-smi raising CollectorUnavailable (GPU-F-08).
        Fixes P1: Hermetic environment.
        """
        with gpu_env(nvml=None, smi_path=None):
            with self.assertLogs("collector.gpu", level="WARNING") as cm:
                collector = GPUCollector("gpu", {})
                with self.assertRaises(CollectorUnavailable):
                    list(collector.collect())
            self.assertTrue(any("No compatible CUDA or NVIDIA tools/drivers detected" in m for m in cm.output))

    def test_gpu_collector_transient_cli_failure_retries(self):
        """
        Verify transient nvidia-smi failure raises RuntimeError but keeps CLI enabled for retry (D2 / GPU-F-07).
        """
        with gpu_env(nvml=None, smi_path="/usr/bin/nvidia-smi"):
            with patch("subprocess.run", side_effect=subprocess.SubprocessError("Driver communication timeout")) as mock_run:
                collector = GPUCollector("gpu", {})
                self.assertTrue(collector._cli_available)

                # First call raises RuntimeError and logs warning, but keeps CLI available
                with self.assertLogs("collector.gpu", level="WARNING") as cm:
                    with self.assertRaises(RuntimeError):
                        list(collector.collect())
                self.assertTrue(any("will retry on next scrape" in m for m in cm.output))
                self.assertTrue(collector._cli_available)
                self.assertEqual(mock_run.call_count, 1)

                # Subsequent call retries subprocess invocation instead of being permanently disabled
                with self.assertRaises(RuntimeError):
                    list(collector.collect())
                self.assertEqual(mock_run.call_count, 2)
                self.assertTrue(collector._cli_available)

    def test_gpu_collector_missing_binary_disables_cli(self):
        """
        Verify FileNotFoundError from missing nvidia-smi binary disables CLI permanently (D2).
        """
        with gpu_env(nvml=None, smi_path="/usr/bin/nvidia-smi"):
            with patch("subprocess.run", side_effect=FileNotFoundError("nvidia-smi not found")) as mock_run:
                collector = GPUCollector("gpu", {})
                self.assertTrue(collector._cli_available)

                with self.assertLogs("collector.gpu", level="WARNING") as cm:
                    with self.assertRaises(CollectorUnavailable):
                        list(collector.collect())
                self.assertTrue(any("nvidia-smi binary not found" in m for m in cm.output))
                self.assertFalse(collector._cli_available)

                # Subsequent calls raise CollectorUnavailable without calling subprocess
                with self.assertRaises(CollectorUnavailable):
                    list(collector.collect())
                self.assertEqual(mock_run.call_count, 1)

    def test_collector_close_with_nvml(self):
        """
        Verify close() cleans up NVML state and shuts down FakeNVML (GPU-F-10).
        Fixes P1: Hermetic FakeNVML eliminates calling real host nvmlShutdown().
        """
        fake_nvml = FakeNVML(gpus=[{"name": "Test"}])
        with make_gpu_collector(nvml=fake_nvml, smi_path=None) as collector:
            self.assertTrue(collector._nvml_initialized)
            collector.close()
            self.assertFalse(collector._nvml_initialized)
            self.assertEqual(fake_nvml.shutdown_calls, 1)
            self.assertEqual(collector._cached_devices, [])
            self.assertEqual(collector._unsupported_nvml_signals, set())

    def test_collector_close_without_nvml_noop(self):
        """
        Verify close() is safe and no-op when NVML was not initialized (GPU-F-13).
        Fixes P1: Hermetic environment.
        """
        with gpu_env(nvml=None, smi_path=None):
            with self.assertLogs("collector.gpu", level="WARNING"):
                collector = GPUCollector("gpu", {})
            self.assertFalse(collector._nvml_initialized)
            collector.close()  # Should not raise
            self.assertFalse(collector._nvml_initialized)


if __name__ == "__main__":
    unittest.main()
