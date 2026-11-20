import contextlib
import io
import json
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from prometheus_client import CollectorRegistry
from prometheus_client.core import GaugeMetricFamily
from metrics_collector.src.core.collector import BaseCollector
from metrics_collector.src.main import DGXMetricsCollector, make_handler
from scripts.check_endpoints import (
    build_target_url,
    fetch_url,
    format_value,
    parse_prometheus_text,
    print_healthz,
    print_metrics,
    Colors,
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

    def test_live_server_query(self):
        """Start a local test exporter and run check_endpoints functions and CLI against it."""
        class MockCollector(BaseCollector):
            def describe(self):
                yield GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
            def collect(self):
                fam = GaugeMetricFamily("dgx_test_gauge", "Test gauge doc", labels=["dev"])
                fam.add_metric(["dev0"], 42.0)
                yield fam

        coll = MockCollector("mock", {})
        lock = threading.Lock()
        registry = CollectorRegistry(auto_describe=False)
        registry.register(DGXMetricsCollector([coll], lock))

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(registry, [coll]))
        host, port = server.server_address
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        try:
            base_url = f"http://{host}:{port}"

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

            # 5. Test CLI execution via subprocess
            res = subprocess.run(
                [sys.executable, "scripts/check_endpoints.py", "--host", host, "--port", str(port), "--no-color"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("HEALTH CHECK: /healthz", res.stdout)
            self.assertIn("HEALTHY", res.stdout)
            self.assertIn("PROMETHEUS METRICS: /metrics", res.stdout)
            self.assertIn("dgx_test_gauge", res.stdout)
            self.assertIn("dev0", res.stdout)
            self.assertIn("42", res.stdout)

            # 6. Test CLI with --metrics and -f filter
            res_filtered = subprocess.run(
                [
                    sys.executable,
                    "scripts/check_endpoints.py",
                    "--host",
                    host,
                    "--port",
                    str(port),
                    "--metrics",
                    "-f",
                    "dgx_test_gauge",
                    "--json",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res_filtered.returncode, 0)
            json_metrics = json.loads(res_filtered.stdout)
            self.assertTrue(any(m["name"] == "dgx_test_gauge" for m in json_metrics))

        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
