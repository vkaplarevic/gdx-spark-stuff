"""Unit tests for DiskUsageCollector (host Docker & Prometheus disk usage metrics)."""

import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from metrics_collector.src.collectors.disk_usage import (
    DEFAULT_CACHE_TTL_SECONDS,
    DiskUsageCollector,
    _display_path,
    _stat_disk_bytes,
    calculate_path_size_bytes,
)
from metrics_collector.src.core.collector import CollectorUnavailable
from metrics_collector.src.core.registry import COLLECTOR_REGISTRY, build_collectors
from metrics_collector.src.main import DGXMetricsCollector
from metrics_collector.tests.helpers import IsolatedGlobalsMixin


class TestDiskUsageCollector(IsolatedGlobalsMixin, unittest.TestCase):

    def test_registered_on_import(self):
        """Verify disk_usage collector is registered in COLLECTOR_REGISTRY."""
        self.assertIn("disk_usage", COLLECTOR_REGISTRY)
        self.assertIs(COLLECTOR_REGISTRY["disk_usage"], DiskUsageCollector)

    def test_describe_yields_expected_family(self):
        """Verify describe() returns dgx_disk_usage_bytes gauge family."""
        collector = DiskUsageCollector(config={"paths": {}})
        families = list(collector.describe())
        self.assertEqual(len(families), 1)
        self.assertEqual(families[0].name, "dgx_disk_usage_bytes")
        self.assertEqual(families[0].type, "gauge")

    def test_display_path_strips_host_prefix(self):
        """Verify /host/ container mount prefix is stripped for cleaner labels."""
        self.assertEqual(_display_path("/host/var/lib/docker"), "/var/lib/docker")
        self.assertEqual(_display_path("/host/var/lib/prometheus"), "/var/lib/prometheus")
        self.assertEqual(_display_path("/var/lib/docker"), "/var/lib/docker")
        self.assertEqual(_display_path("/data/custom"), "/data/custom")

    def test_calculate_path_size_bytes_nested_symlinks_and_hardlinks(self):
        """Verify directory walk sums nested files, skips symlinks, and deduplicates hardlinks."""
        with tempfile.TemporaryDirectory() as tmpdir:
            file_a = os.path.join(tmpdir, "a.bin")
            with open(file_a, "wb") as f:
                f.write(b"x" * 100)

            subdir = os.path.join(tmpdir, "sub")
            os.makedirs(subdir)
            file_b = os.path.join(subdir, "b.bin")
            with open(file_b, "wb") as f:
                f.write(b"y" * 250)

            # Hardlink to file_a should not be double-counted
            hardlink_a = os.path.join(subdir, "a_hardlink.bin")
            os.link(file_a, hardlink_a)

            # Symlink to file_b should be skipped
            symlink_b = os.path.join(tmpdir, "b_symlink.bin")
            os.symlink(file_b, symlink_b)

            # Symlink to parent dir should not cause infinite recursion
            loop_link = os.path.join(subdir, "loop")
            os.symlink(tmpdir, loop_link)

            expected_dir_bytes = (
                _stat_disk_bytes(os.lstat(tmpdir))
                + _stat_disk_bytes(os.lstat(subdir))
                + _stat_disk_bytes(os.lstat(file_a))
                + _stat_disk_bytes(os.lstat(file_b))
            )
            self.assertEqual(calculate_path_size_bytes(tmpdir), expected_dir_bytes)
            self.assertEqual(calculate_path_size_bytes(file_a), _stat_disk_bytes(os.lstat(file_a)))

    def test_sparse_file_uses_allocated_blocks_not_apparent_size(self):
        """Verify sparse files report actual allocated disk blocks rather than huge apparent st_size."""
        with tempfile.TemporaryDirectory() as tmpdir:
            sparse_file = os.path.join(tmpdir, "sparse.img")
            with open(sparse_file, "wb") as f:
                f.truncate(100 * 1024 * 1024)  # 100 MiB apparent size, 0 allocated blocks

            self.assertEqual(os.lstat(sparse_file).st_size, 100 * 1024 * 1024)
            self.assertEqual(calculate_path_size_bytes(sparse_file), 0)

    def test_cross_device_mount_point_is_skipped(self):
        """Verify subdirectories on a different filesystem (st_dev) are not traversed (like du -x)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root_stat = os.lstat(tmpdir)
            real_file = os.path.join(tmpdir, "real.bin")
            with open(real_file, "wb") as f:
                f.write(b"a" * 4096)
            real_stat = os.lstat(real_file)

            fake_mount_entry = MagicMock()
            fake_mount_entry.path = os.path.join(tmpdir, "merged")
            fake_mount_entry.is_symlink.return_value = False
            fake_mount_entry.is_dir.return_value = True
            fake_mount_entry.is_file.return_value = False
            fake_mount_stat = MagicMock()
            fake_mount_stat.st_dev = root_stat.st_dev + 999
            fake_mount_stat.st_blocks = 100000
            fake_mount_entry.stat.return_value = fake_mount_stat

            real_scandir = os.scandir

            class WrappedScandir:
                def __init__(self, path):
                    self._path = path
                    self._cm = real_scandir(path)

                def __enter__(self):
                    entries = list(self._cm.__enter__())
                    if self._path == tmpdir:
                        entries.append(fake_mount_entry)
                    return iter(entries)

                def __exit__(self, *args):
                    return self._cm.__exit__(*args)

            with patch("metrics_collector.src.collectors.disk_usage.os.scandir", side_effect=WrappedScandir):
                measured = calculate_path_size_bytes(tmpdir)

            expected = _stat_disk_bytes(root_stat) + _stat_disk_bytes(real_stat)
            self.assertEqual(measured, expected)

    def test_collect_docker_and_prometheus_with_candidate_fallback(self):
        """Verify collector resolves candidate lists and emits docker and prometheus metrics."""
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_dir = os.path.join(tmpdir, "docker")
            prometheus_dir = os.path.join(tmpdir, "prometheus")
            os.makedirs(docker_dir)
            os.makedirs(prometheus_dir)

            with open(os.path.join(docker_dir, "layer.tar"), "wb") as f:
                f.write(b"0" * 1024)
            with open(os.path.join(prometheus_dir, "wal.seg"), "wb") as f:
                f.write(b"1" * 512)

            collector = DiskUsageCollector(
                config={
                    "cache_ttl_seconds": 0,
                    "paths": {
                        "docker": [os.path.join(tmpdir, "missing_docker"), docker_dir],
                        "prometheus": prometheus_dir,
                    },
                }
            )
            families = list(collector.collect())
            self.assertEqual(len(families), 1)
            fam = families[0]
            self.assertEqual(fam.name, "dgx_disk_usage_bytes")

            samples_by_target = {s.labels["target"]: (s.labels["path"], s.value) for s in fam.samples}
            expected_docker = float(calculate_path_size_bytes(docker_dir))
            expected_prometheus = float(calculate_path_size_bytes(prometheus_dir))
            self.assertEqual(samples_by_target["docker"], (docker_dir, expected_docker))
            self.assertEqual(samples_by_target["prometheus"], (prometheus_dir, expected_prometheus))

    def test_partial_availability_emits_existing_target_and_logs_missing_once(self):
        """Verify missing target is omitted cleanly while existing targets are still emitted."""
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_dir = os.path.join(tmpdir, "docker")
            os.makedirs(docker_dir)
            with open(os.path.join(docker_dir, "data"), "wb") as f:
                f.write(b"a" * 200)

            collector = DiskUsageCollector(
                config={
                    "cache_ttl_seconds": 0,
                    "paths": {
                        "docker": [docker_dir],
                        "prometheus": [os.path.join(tmpdir, "nonexistent_prometheus")],
                    },
                }
            )
            with self.assertLogs("collector.disk_usage", level="WARNING") as cm:
                fams1 = list(collector.collect())
            self.assertEqual(len(cm.output), 1)
            self.assertIn("prometheus", cm.output[0])

            samples = fams1[0].samples
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0].labels["target"], "docker")
            self.assertEqual(samples[0].value, float(calculate_path_size_bytes(docker_dir)))

            # Second scrape should not spam the missing-target warning
            with self.assertNoLogs("collector.disk_usage", level="WARNING"):
                fams2 = list(collector.collect())
            self.assertEqual(len(fams2[0].samples), 1)

    def test_all_targets_missing_raises_collector_unavailable(self):
        """Verify CollectorUnavailable is raised when no configured paths exist."""
        collector = DiskUsageCollector(
            config={
                "paths": {
                    "docker": ["/nonexistent/path/docker"],
                    "prometheus": ["/nonexistent/path/prometheus"],
                }
            }
        )
        with self.assertLogs("collector.disk_usage", level="WARNING"):
            with self.assertRaises(CollectorUnavailable):
                list(collector.collect())

    def test_ttl_cache_and_close(self):
        """Verify TTL caching avoids repeated filesystem walks and refreshes after expiry or close."""
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_dir = os.path.join(tmpdir, "docker")
            os.makedirs(docker_dir)
            data_file = os.path.join(docker_dir, "blob")
            with open(data_file, "wb") as f:
                f.write(b"a" * 4096)
            size_1 = float(calculate_path_size_bytes(docker_dir))

            collector = DiskUsageCollector(
                config={
                    "cache_ttl_seconds": 60.0,
                    "paths": {"docker": [docker_dir]},
                }
            )

            with patch("metrics_collector.src.collectors.disk_usage.time.monotonic", return_value=1000.0):
                fams1 = list(collector.collect())
            self.assertEqual(fams1[0].samples[0].value, size_1)

            # Mutate file on disk; within TTL should still return cached size_1
            with open(data_file, "wb") as f:
                f.write(b"a" * 16384)
            size_2 = float(calculate_path_size_bytes(docker_dir))
            self.assertGreater(size_2, size_1)

            with patch("metrics_collector.src.collectors.disk_usage.time.monotonic", return_value=1030.0):
                fams2 = list(collector.collect())
            self.assertEqual(fams2[0].samples[0].value, size_1)

            # After TTL expires, should pick up size_2
            with patch("metrics_collector.src.collectors.disk_usage.time.monotonic", return_value=1061.0):
                fams3 = list(collector.collect())
            self.assertEqual(fams3[0].samples[0].value, size_2)

            # close() clears cache so next collect re-reads immediately
            with open(data_file, "wb") as f:
                f.write(b"a" * 32768)
            size_3 = float(calculate_path_size_bytes(docker_dir))
            self.assertGreater(size_3, size_2)
            collector.close()
            with patch("metrics_collector.src.collectors.disk_usage.time.monotonic", return_value=1062.0):
                fams4 = list(collector.collect())
            self.assertEqual(fams4[0].samples[0].value, size_3)

    def test_invalid_cache_ttl_falls_back_to_default(self):
        """Verify invalid cache_ttl_seconds logs warning and uses default."""
        with self.assertLogs("collector.disk_usage", level="WARNING"):
            collector = DiskUsageCollector(config={"cache_ttl_seconds": "not_a_number"})
        self.assertEqual(collector._cache_ttl_seconds, DEFAULT_CACHE_TTL_SECONDS)

    def test_build_collectors_and_orchestrator_integration(self):
        """Verify DiskUsageCollector integrates cleanly with build_collectors and DGXMetricsCollector."""
        with tempfile.TemporaryDirectory() as tmpdir:
            docker_dir = os.path.join(tmpdir, "docker")
            os.makedirs(docker_dir)
            with open(os.path.join(docker_dir, "img"), "wb") as f:
                f.write(b"z" * 50)

            collectors = build_collectors(
                {
                    "disk_usage": {
                        "enabled": True,
                        "cache_ttl_seconds": 0,
                        "paths": {"docker": [docker_dir]},
                    }
                }
            )
            self.assertEqual(len(collectors), 1)
            self.assertEqual(collectors[0].name, "disk_usage")

            orchestrator = DGXMetricsCollector(collectors, threading.Lock())
            families = {f.name: f for f in orchestrator.collect()}
            self.assertIn("dgx_disk_usage_bytes", families)
            self.assertIn("dgx_scrape_collector_success", families)

            success_samples = {
                s.labels["collector"]: s.value for s in families["dgx_scrape_collector_success"].samples
            }
            self.assertEqual(success_samples["disk_usage"], 1.0)


if __name__ == "__main__":
    unittest.main()
