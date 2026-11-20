"""Unit tests for check_endpoints script functions and CLI (P5, P7)."""

import contextlib
import io
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.error import URLError

from prometheus_client.core import GaugeMetricFamily

from metrics_collector.tests.helpers import (
    StaticCollector,
    capture_stdout,
    running_exporter,
)
from scripts.check_endpoints import (
    Colors,
    build_target_url,
    fetch_url,
    format_value,
    main as check_endpoints_main,
    parse_prometheus_text,
    print_healthz,
    print_metrics,
)


class TestCheckEndpointsScript(unittest.TestCase):

    def test_build_target_url(self):
        # Default
        self.assertEqual(build_target_url(), "http://localhost:8000")
        # Custom host / port
        self.assertEqual(build_target_url(host="10.0.0.1", port=9090), "http://10.0.0.1:9090")
        self.assertEqual(build_target_url(host="10.0.0.1", port=9090, use_https=True), "https://10.0.0.1:9090")
        # Target string
        self.assertEqual(build_target_url(target="192.168.1.5:8000"), "http://192.168.1.5:8000")
        self.assertEqual(build_target_url(target="https://remote.example.com/metrics"), "https://remote.example.com")
        self.assertEqual(build_target_url(target="http://remote.example.com:8080/"), "http://remote.example.com:8080")

    def test_format_value(self):
        self.assertEqual(format_value(1.0), "1")
        self.assertEqual(format_value(42.5), "42.5")
        self.assertEqual(format_value("test"), "test")

    def test_parse_prometheus_text(self):
        raw_text = (
            "# HELP test_metric Test documentation\n"
            "# TYPE test_metric gauge\n"
            'test_metric{gpu="0",arch="hopper"} 0.75\n'
            'test_metric{gpu="1",arch="hopper"} 0.90\n'
        )
        families = parse_prometheus_text(raw_text)
        self.assertEqual(len(families), 1)
        self.assertEqual(families[0].name, "test_metric")
        self.assertEqual(families[0].type, "gauge")
        self.assertEqual(len(families[0].samples), 2)
        self.assertEqual(families[0].samples[0].labels["gpu"], "0")
        self.assertEqual(families[0].samples[0].value, 0.75)

    def test_endpoints_inspection_functions(self):
        """
        Verify fetch_url, print_healthz, and print_metrics with running_exporter.
        Fixes P5: Replaces repeated server start/stop boilerplate with running_exporter helper.
        """
        fam = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
        fam.add_metric(["dev0"], 42.0)
        desc = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
        coll = StaticCollector("mock", families=[fam], describe=[desc])

        with running_exporter([coll]) as base_url:
            # 1. Test fetch_url /healthz
            status, body, latency, _ = fetch_url(f"{base_url}/healthz")
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["status"], "healthy")
            self.assertIn("mock", data["collectors"])

            # 2. Test print_healthz
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                ok, _ = print_healthz(f"{base_url}/healthz", status, body, latency, Colors(enabled=False))
            self.assertTrue(ok)
            self.assertIn("HEALTHY", buf.getvalue())

            # 3. Test fetch_url /metrics
            status, body, latency, _ = fetch_url(f"{base_url}/metrics")
            self.assertEqual(status, 200)
            self.assertIn("dgx_test_gauge", body)

            # 4. Test print_metrics with filter
            buf_m = io.StringIO()
            with contextlib.redirect_stdout(buf_m):
                ok, _ = print_metrics(
                    f"{base_url}/metrics",
                    status,
                    body,
                    latency,
                    Colors(enabled=False),
                    filter_pattern="dgx_test_gauge",
                )
            self.assertTrue(ok)
            self.assertIn("dgx_test_gauge", buf_m.getvalue())

    def test_main_in_process_success(self):
        """
        Verify check_endpoints main() executes in-process and returns exit code 0 (CE-29, CE-30).
        Fixes P7: Tests argument parsing and main() logic directly in-process under code coverage.
        """
        fam = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
        fam.add_metric(["dev0"], 42.0)
        coll = StaticCollector("mock", families=[fam])

        with running_exporter([coll]) as base_url:
            host, port = base_url.replace("http://", "").split(":")
            argv = ["check_endpoints.py", "--host", host, "--port", port, "--no-color"]
            with patch.object(sys, "argv", argv), capture_stdout() as out:
                ret = check_endpoints_main()

            self.assertEqual(ret, 0)
            out_str = out.getvalue()
            self.assertIn("HEALTH CHECK: /healthz", out_str)
            self.assertIn("HEALTHY", out_str)
            self.assertIn("PROMETHEUS METRICS: /metrics", out_str)
            self.assertIn("dgx_test_gauge", out_str)

    def test_main_in_process_json_filtered(self):
        """
        Verify check_endpoints main() with --json and filter in-process (CE-33).
        Fixes P7: Verifies JSON structure and exit code under in-process execution.
        """
        fam = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
        fam.add_metric(["dev0"], 42.0)
        coll = StaticCollector("mock", families=[fam])

        with running_exporter([coll]) as base_url:
            host, port = base_url.replace("http://", "").split(":")
            argv = [
                "check_endpoints.py",
                "--host",
                host,
                "--port",
                port,
                "--metrics",
                "-f",
                "dgx_test_gauge",
                "--json",
            ]
            with patch.object(sys, "argv", argv), capture_stdout() as out:
                ret = check_endpoints_main()

            self.assertEqual(ret, 0)
            json_metrics = json.loads(out.getvalue())
            self.assertTrue(any(m["name"] == "dgx_test_gauge" for m in json_metrics))

    def test_main_in_process_connection_error(self):
        """
        Verify check_endpoints main() handles connection failures cleanly (CE-31).
        Fixes P7: Covers error handling branches in-process.
        """
        argv = ["check_endpoints.py", "--host", "127.0.0.1", "--port", "1", "--no-color", "-t", "0.5"]
        with patch.object(sys, "argv", argv), capture_stdout() as out:
            ret = check_endpoints_main()

        self.assertEqual(ret, 1)
        out_str = out.getvalue()
        self.assertIn("[ERROR] Failed to reach", out_str)
        self.assertIn("Hint:", out_str)

    def test_subprocess_smoke(self):
        """Lightweight subprocess smoke test verifying check_endpoints as standalone CLI."""
        fam = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
        fam.add_metric(["dev0"], 42.0)
        coll = StaticCollector("mock", families=[fam])

        with running_exporter([coll]) as base_url:
            host, port = base_url.replace("http://", "").split(":")
            res = subprocess.run(
                [sys.executable, "scripts/check_endpoints.py", "--host", host, "--port", port, "--no-color"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("HEALTHY", res.stdout)
            self.assertIn("dgx_test_gauge", res.stdout)


if __name__ == "__main__":
    unittest.main()
