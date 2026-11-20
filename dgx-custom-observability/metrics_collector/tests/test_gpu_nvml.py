"""Unit tests for GPU collector NVML path (P1, P4, P5, P9)."""

import unittest

from metrics_collector.tests.helpers import (
    FakeNVML,
    fams_to_registry,
    gpu_env,
    make_gpu_collector,
)


class TestGPUNVML(unittest.TestCase):

    def test_gpu_collector_nvml_success(self):
        """
        Verify _collect_via_nvml accurately produces metric families with FakeNVML (GPU-N-09).
        Fixes P1: Runs hermetically without host GPU dependencies.
        Fixes P5: Uses fams_to_registry helper instead of duplicate MockColl boilerplate.
        Fixes P9: Strengthens assertions to verify memory_total_bytes and memory_used_bytes.
        """
        fake_nvml = FakeNVML(
            gpus=[
                {
                    "name": b"NVIDIA A100-PCIE-40GB",
                    "uuid": b"GPU-12345678-abcd-ef01-2345-6789abcdef01",
                    "util": (45, 20),
                    "mem": (42949672960, 10737418240),
                    "temp": 62,
                    "power_mw": 150000,
                    "limit_mw": 300000,
                    "energy_mj": 50000000,
                    "sm_mhz": 1410,
                    "mem_mhz": 1215,
                }
            ],
            driver=b"550.54.14",
        )

        with make_gpu_collector(nvml=fake_nvml, smi_path=None) as collector:
            self.assertTrue(collector._nvml_initialized)
            fams = list(collector._collect_via_nvml())

        reg = fams_to_registry(fams)

        # 1. Info metric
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

        # 2. Utilization & memory metrics (strengthened per P9)
        self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.45)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_bandwidth_utilization_ratio", {"gpu": "0"}), 0.20)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_total_bytes", {"gpu": "0"}), 42949672960.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_used_bytes", {"gpu": "0"}), 10737418240.0)

        # 3. Environment metrics
        self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 62.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}), 150.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}), 300.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_energy_joules_total", {"gpu": "0"}), 50000.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_sm_clock_hertz", {"gpu": "0"}), 1410000000.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_clock_hertz", {"gpu": "0"}), 1215000000.0)

    def test_unsupported_signal_logged_once(self):
        """
        Verify unsupported NVML signals are logged once per device-signal pair (GPU-N-11).
        Fixes P1: Fully hermetic without host GPU or real pynvml.
        Fixes P9: Asserts exact log count (exactly 1) rather than simple substring presence.
        """
        fake_nvml = FakeNVML(gpus=[{"name": "Test"}])
        with make_gpu_collector(nvml=fake_nvml, smi_path=None) as collector:
            collector._unsupported_nvml_signals.clear()
            with self.assertLogs("collector.gpu", level="DEBUG") as cm:
                collector._log_unsupported_once("power draw", 0, Exception("Not supported"))
                # Second invocation for the same signal and device should be silenced
                collector._log_unsupported_once("power draw", 0, Exception("Not supported"))

            matching_logs = [m for m in cm.output if "power draw for GPU 0" in m]
            self.assertEqual(len(matching_logs), 1)
            self.assertIn("Not supported", matching_logs[0])


if __name__ == "__main__":
    unittest.main()
