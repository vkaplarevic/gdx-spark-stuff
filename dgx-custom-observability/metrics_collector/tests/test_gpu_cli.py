"""Unit tests for GPU collector nvidia-smi CLI execution path (P1, P4, P5, P9)."""

from pathlib import Path
import unittest
from unittest.mock import patch

from metrics_collector.tests.helpers import (
    fams_to_registry,
    gpu_env,
    make_gpu_collector,
    smi_result,
)


class TestGPUCLI(unittest.TestCase):

    def test_gpu_collector_cli_success(self):
        """
        Verify _collect_via_cli parses CSV output from nvidia-smi correctly (GPU-C-02).
        Fixes P1: Hermetic environment with patched smi_path.
        Fixes P5: Uses fams_to_registry helper instead of MockColl boilerplate.
        Fixes P9: Asserts all 9 metrics including conversions (MiB->byte, %->ratio)
                  and verifies energy_joules_total is absent (pins D10).
        """
        row = (
            "0",
            "GPU-rtx-3090",
            "NVIDIA RTX 3090",
            "535.129",
            "75",     # utilization.gpu %
            "50",     # utilization.memory %
            "24576",  # memory.total MiB
            "12288",  # memory.used MiB
            "55",     # temperature.gpu
            "250.5",  # power.draw
            "350.0",  # power.limit
            "1800",   # clocks.sm
            "9500",   # clocks.memory
        )
        mock_res = smi_result(row)

        with make_gpu_collector(nvml=None, smi_path="/usr/bin/nvidia-smi") as collector:
            with patch("subprocess.run", return_value=mock_res) as mock_run:
                fams = list(collector._collect_via_cli())

        # Verify exact CLI invocation arguments and query fields (GPU-C-01)
        mock_run.assert_called_once()
        invoked_cmd = mock_run.call_args[0][0]
        self.assertEqual(invoked_cmd[0], "nvidia-smi")
        self.assertEqual(
            invoked_cmd[1],
            "--query-gpu=index,uuid,name,driver_version,utilization.gpu,utilization.memory,memory.total,memory.used,temperature.gpu,power.draw,power.limit,clocks.current.sm,clocks.current.memory",
        )
        self.assertEqual(invoked_cmd[2], "--format=csv,noheader,nounits")

        reg = fams_to_registry(fams)

        # 1. Info metric
        self.assertEqual(
            reg.get_sample_value(
                "dgx_gpu_info",
                {"gpu": "0", "uuid": "GPU-rtx-3090", "name": "NVIDIA RTX 3090", "driver_version": "535.129"},
            ),
            1.0,
        )

        # 2. Utilization (% -> ratio)
        self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.75)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_bandwidth_utilization_ratio", {"gpu": "0"}), 0.50)

        # 3. Memory (MiB -> bytes)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_total_bytes", {"gpu": "0"}), 24576 * 1024 * 1024.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_used_bytes", {"gpu": "0"}), 12288 * 1024 * 1024.0)

        # 4. Temperature and power
        self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 55.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}), 250.5)
        self.assertEqual(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}), 350.0)

        # 5. Clocks (MHz -> Hz)
        self.assertEqual(reg.get_sample_value("dgx_gpu_sm_clock_hertz", {"gpu": "0"}), 1800000000.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_memory_clock_hertz", {"gpu": "0"}), 9500000000.0)

        # 6. Verify CLI does not emit energy (pins D10)
        self.assertIsNone(reg.get_sample_value("dgx_gpu_energy_joules_total", {"gpu": "0"}))

    def test_gpu_collector_cli_skips_unknown_values(self):
        """
        Verify [N/A] and [Not Supported] are skipped rather than emitted as 0.0 (GPU-C-03).
        Simulates DGX Spark GB10 with unified memory using fixture file gb10_single.csv.
        """
        fixture_path = Path(__file__).parent / "fixtures" / "nvidia_smi" / "gb10_single.csv"
        csv_content = fixture_path.read_text(encoding="utf-8")
        mock_res = smi_result(stdout=csv_content)

        with make_gpu_collector(nvml=None, smi_path="/usr/bin/nvidia-smi") as collector:
            with patch("subprocess.run", return_value=mock_res) as mock_run:
                fams = list(collector._collect_via_cli())

        # Verify exact CLI invocation arguments and query fields (GPU-C-01)
        mock_run.assert_called_once()
        invoked_cmd = mock_run.call_args[0][0]
        self.assertEqual(invoked_cmd[0], "nvidia-smi")
        self.assertEqual(
            invoked_cmd[1],
            "--query-gpu=index,uuid,name,driver_version,utilization.gpu,utilization.memory,memory.total,memory.used,temperature.gpu,power.draw,power.limit,clocks.current.sm,clocks.current.memory",
        )
        self.assertEqual(invoked_cmd[2], "--format=csv,noheader,nounits")

        reg = fams_to_registry(fams)

        self.assertEqual(reg.get_sample_value("dgx_gpu_temperature_celsius", {"gpu": "0"}), 45.0)
        self.assertEqual(reg.get_sample_value("dgx_gpu_utilization_ratio", {"gpu": "0"}), 0.30)
        self.assertEqual(reg.get_sample_value("dgx_gpu_sm_clock_hertz", {"gpu": "0"}), 1500000000.0)

        # Memory and power metrics MUST NOT exist or be 0.0 on GB10
        self.assertIsNone(reg.get_sample_value("dgx_gpu_memory_total_bytes", {"gpu": "0"}))
        self.assertIsNone(reg.get_sample_value("dgx_gpu_memory_used_bytes", {"gpu": "0"}))
        self.assertIsNone(reg.get_sample_value("dgx_gpu_memory_bandwidth_utilization_ratio", {"gpu": "0"}))
        self.assertIsNone(reg.get_sample_value("dgx_gpu_power_usage_watts", {"gpu": "0"}))
        self.assertIsNone(reg.get_sample_value("dgx_gpu_power_limit_watts", {"gpu": "0"}))
        self.assertIsNone(reg.get_sample_value("dgx_gpu_memory_clock_hertz", {"gpu": "0"}))


if __name__ == "__main__":
    unittest.main()
