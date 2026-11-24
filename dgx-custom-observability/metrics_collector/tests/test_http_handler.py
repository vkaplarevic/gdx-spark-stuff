"""Unit tests for MetricsHandler HTTP exposition and endpoints (P3, P4, P5)."""

import gzip
import json
import threading
import unittest
import urllib.error
import urllib.request
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.parser import text_string_to_metric_families

from metrics_collector.tests.helpers import (
    IsolatedGlobalsMixin,
    StaticCollector,
    running_exporter,
)


class TestHTTPHandler(IsolatedGlobalsMixin, unittest.TestCase):

    def test_http_metrics_server_endpoints(self):
        """
        Verify HTTP daemon endpoints (/metrics, /healthz, /, and 404) with standard exposition (HTTP-01 to HTTP-10).
        Fixes P3: Uses IsolatedGlobalsMixin to protect against class attribute leaks.
        Fixes P5: Uses running_exporter helper to replace repeated server start/stop boilerplate.
        """
        fam = GaugeMetricFamily("dgx_test_metric", "Sample test metric", value=100.0)
        desc = GaugeMetricFamily("dgx_test_metric", "Sample test metric")
        mock_collector = StaticCollector("test_coll", families=[fam], describe=[desc])

        with running_exporter([mock_collector]) as base_url:
            # 1. Test /metrics with text parsing (HTTP-01)
            with urllib.request.urlopen(f"{base_url}/metrics") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                families = {fam.name: fam for fam in text_string_to_metric_families(body)}
                self.assertIn("dgx_test_metric", families)
                self.assertIn("dgx_scrape_collector_success", families)

            # 2. Test gzip compression support (HTTP-03)
            req = urllib.request.Request(f"{base_url}/metrics", headers={"Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
                decompressed = gzip.decompress(resp.read()).decode("utf-8")
                self.assertIn("dgx_scrape_collector_success", decompressed)

            # 3. Test name[] filtering (HTTP-04)
            with urllib.request.urlopen(f"{base_url}/metrics?name[]=dgx_test_metric") as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("dgx_test_metric", body)
                self.assertNotIn("dgx_scrape_collector_success", body)

            # 4. Test /healthz and /health alias (HTTP-06)
            for health_path in ("/healthz", "/health", "/healthz/"):
                with urllib.request.urlopen(f"{base_url}{health_path}") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                    raw = resp.read()
                    self.assertEqual(int(resp.headers.get("Content-Length", "0")), len(raw))
                    data = json.loads(raw.decode("utf-8"))
                    self.assertEqual(data.get("status"), "healthy")
                    self.assertIn("test_coll", data.get("collectors", []))

            # 5. Test root / doc (HTTP-09)
            with urllib.request.urlopen(f"{base_url}/") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "text/plain; charset=utf-8")
                raw = resp.read()
                self.assertEqual(int(resp.headers.get("Content-Length", "0")), len(raw))
                self.assertIn("DGX Extensible System & GPU Prometheus Metrics Exporter", raw.decode("utf-8"))

            # 6. Test 404 (HTTP-10)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base_url}/unknown")
            self.assertEqual(ctx.exception.code, 404)

    def test_http_head_requests(self):
        """
        Verify do_HEAD handles probe requests correctly for /metrics and /healthz (HTTP-11).
        Fixes P5: Uses running_exporter helper.
        """
        fam = GaugeMetricFamily("dgx_dummy", "Dummy", value=1.0)
        coll = StaticCollector("dummy", families=[fam])

        with running_exporter([coll]) as base_url:
            # HEAD /metrics
            req = urllib.request.Request(f"{base_url}/metrics", method="HEAD")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                content_type = resp.headers.get("Content-Type", "")
                self.assertIn("text/plain", content_type)
                self.assertIn("version=0.0.4", content_type)
                self.assertEqual(len(resp.read()), 0)

            # HEAD /healthz and /health
            for health_path in ("/healthz", "/health"):
                req = urllib.request.Request(f"{base_url}{health_path}", method="HEAD")
                with urllib.request.urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                    self.assertGreater(int(resp.headers.get("Content-Length", "0")), 0)
                    self.assertEqual(len(resp.read()), 0)

            # HEAD /
            req = urllib.request.Request(f"{base_url}/", method="HEAD")
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "text/plain; charset=utf-8")
                self.assertGreater(int(resp.headers.get("Content-Length", "0")), 0)
                self.assertEqual(len(resp.read()), 0)

            # HEAD /unknown -> 404
            req = urllib.request.Request(f"{base_url}/unknown", method="HEAD")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 404)

    def test_http_concurrent_scrapes(self):
        """
        Verify thread safety with concurrent /metrics scrapes (HTTP-17).
        Fixes P5: Uses running_exporter helper.
        """
        fam = GaugeMetricFamily("dgx_concurrent_metric", "Concurrent test", value=1.0)
        coll = StaticCollector("fast", families=[fam])

        with running_exporter([coll]) as base_url:
            errors = []
            statuses = []

            def worker():
                try:
                    with urllib.request.urlopen(f"{base_url}/metrics") as resp:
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

            self.assertEqual(len(errors), 0, f"Concurrent scrape errors: {errors}")
            self.assertEqual(statuses, [200] * 5)

    def test_empty_server_collectors_does_not_fallback_to_stale_class_attr(self):
        """
        Verify an empty server.active_collectors list does not fall back to stale class attributes (D8 / HTTP-14).
        """
        from unittest.mock import Mock
        from metrics_collector.src.main import MetricsHandler

        stale_coll = StaticCollector("stale", [])
        active_coll = StaticCollector("active", [])

        # Simulate stale class attribute pollution
        MetricsHandler.active_collectors = [stale_coll]

        handler = MetricsHandler.__new__(MetricsHandler)
        handler.server = Mock()

        # 1. Server has explicit collectors -> returns server collectors
        handler.server.active_collectors = [active_coll]
        self.assertEqual(handler.current_active_collectors, [active_coll])

        # 2. Server has empty list -> returns [] (does NOT fall back to [stale_coll])
        handler.server.active_collectors = []
        self.assertEqual(handler.current_active_collectors, [])

        # 3. Server attribute is None -> falls back to class attribute
        handler.server.active_collectors = None
        self.assertEqual(handler.current_active_collectors, [stale_coll])


if __name__ == "__main__":
    unittest.main()
