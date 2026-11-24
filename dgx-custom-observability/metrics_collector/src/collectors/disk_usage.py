import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union
from prometheus_client.core import GaugeMetricFamily, Metric
from ..core.collector import BaseCollector, CollectorUnavailable
from ..core.registry import register_collector

logger = logging.getLogger("collector.disk_usage")

DEFAULT_PATHS: Dict[str, List[str]] = {
    "docker": ["/host/var/lib/docker", "/var/lib/docker"],
    "prometheus": ["/host/var/lib/prometheus", "/var/lib/prometheus"],
}

DEFAULT_CACHE_TTL_SECONDS = 60.0


def _normalize_candidates(raw: Union[str, Sequence[str]]) -> List[str]:
    """Normalize a single path string or sequence of candidate paths into a list."""
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, (list, tuple)):
        return [str(p) for p in raw if isinstance(p, str) and p.strip()]
    return []


def _display_path(resolved_path: str) -> str:
    """Strip container /host mount prefix for cleaner host-relative Prometheus labels."""
    if resolved_path.startswith("/host/"):
        return resolved_path[len("/host"):]
    return resolved_path


def _stat_disk_bytes(st: os.stat_result) -> int:
    """Return actual allocated disk bytes (512-byte blocks, matching `du`), falling back to st_size."""
    blocks = getattr(st, "st_blocks", None)
    if blocks is not None:
        return int(blocks) * 512
    return int(st.st_size)


def calculate_path_size_bytes(root_path: str) -> int:
    """
    Calculate actual on-disk size in bytes of a file or directory tree, matching `du -x`.
    Uses allocated disk blocks (`st_blocks * 512`) so sparse files do not inflate totals,
    stays on the same filesystem (`st_dev == root_dev`) to avoid crossing into container
    overlay/tmpfs/proc mounts, skips symlinks, deduplicates hardlinks by `(st_dev, st_ino)`,
    and tolerates transient PermissionError/FileNotFoundError entries during traversal.
    """
    root_stat = os.lstat(root_path)
    root_dev = root_stat.st_dev
    if not os.path.isdir(root_path):
        return _stat_disk_bytes(root_stat)

    total_bytes = _stat_disk_bytes(root_stat)
    seen_inodes: Set[Tuple[int, int]] = set()
    stack: List[str] = [root_path]

    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if st.st_dev != root_dev:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            total_bytes += _stat_disk_bytes(st)
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            if st.st_nlink > 1:
                                inode_key = (st.st_dev, st.st_ino)
                                if inode_key in seen_inodes:
                                    continue
                                seen_inodes.add(inode_key)
                            total_bytes += _stat_disk_bytes(st)
                    except (PermissionError, FileNotFoundError, OSError) as exc:
                        logger.debug("Skipping inaccessible entry '%s': %s", entry.path, exc)
                        continue
        except (PermissionError, FileNotFoundError, OSError) as exc:
            if current_dir == root_path:
                raise exc
            continue

    return total_bytes


@register_collector("disk_usage")
class DiskUsageCollector(BaseCollector):
    """
    Collects host disk usage in bytes for configured directories (e.g., Docker and Prometheus).
    Supports fallback candidate paths (container /host mounts with native host fallback)
    and TTL caching to avoid expensive filesystem walks on every Prometheus scrape.
    """

    def __init__(self, name: str = "disk_usage", config: Optional[Dict[str, Any]] = None):
        super().__init__(name, config)
        raw_paths = self.config.get("paths")
        if isinstance(raw_paths, dict) and raw_paths:
            self._targets: Dict[str, List[str]] = {
                str(target): _normalize_candidates(candidates)
                for target, candidates in raw_paths.items()
            }
        else:
            self._targets = {k: list(v) for k, v in DEFAULT_PATHS.items()}

        raw_ttl = self.config.get("cache_ttl_seconds", DEFAULT_CACHE_TTL_SECONDS)
        try:
            self._cache_ttl_seconds = max(0.0, float(raw_ttl))
        except (TypeError, ValueError):
            self.logger.warning(
                "Invalid cache_ttl_seconds '%s'; falling back to %.1fs.",
                raw_ttl,
                DEFAULT_CACHE_TTL_SECONDS,
            )
            self._cache_ttl_seconds = DEFAULT_CACHE_TTL_SECONDS

        self._cache: Optional[Tuple[float, List[Tuple[str, str, float]]]] = None
        self._has_logged_unavailable = False
        self._logged_missing_targets: Set[str] = set()

    def describe(self) -> Iterable[Metric]:
        yield GaugeMetricFamily(
            "dgx_disk_usage_bytes",
            "Total size in bytes of monitored host directories (e.g. Docker, Prometheus).",
            labels=["target", "path"],
        )

    def close(self) -> None:
        """Clear cached disk usage measurements."""
        self._cache = None
        self._logged_missing_targets.clear()

    def _resolve_target_path(self, candidates: List[str]) -> Optional[str]:
        """Return the first existing path from candidate list, or None."""
        for candidate in candidates:
            if os.path.exists(candidate):
                return candidate
        return None

    def _measure_all(self) -> List[Tuple[str, str, float]]:
        """Measure disk usage for all configured targets."""
        results: List[Tuple[str, str, float]] = []

        for target, candidates in self._targets.items():
            resolved = self._resolve_target_path(candidates)
            if resolved is None:
                if target not in self._logged_missing_targets:
                    self._logged_missing_targets.add(target)
                    self.logger.warning(
                        "Disk usage target '%s' not found at any configured path: %s",
                        target,
                        candidates,
                    )
                continue

            try:
                size_bytes = calculate_path_size_bytes(resolved)
                self._logged_missing_targets.discard(target)
                results.append((target, _display_path(resolved), float(size_bytes)))
            except (PermissionError, FileNotFoundError, OSError) as exc:
                self.logger.warning(
                    "Failed measuring disk usage for target '%s' at '%s': %s",
                    target,
                    resolved,
                    exc,
                )

        return results

    def collect(self) -> Iterable[Metric]:
        """
        Collect disk usage metrics and yield Prometheus GaugeMetricFamily.
        Raises CollectorUnavailable if no configured target paths are accessible.
        """
        now = time.monotonic()
        if (
            self._cache is not None
            and self._cache_ttl_seconds > 0
            and (now - self._cache[0]) < self._cache_ttl_seconds
        ):
            samples = self._cache[1]
        else:
            samples = self._measure_all()
            if not samples:
                self._cache = None
                if not self._has_logged_unavailable:
                    self.logger.warning(
                        "No configured disk usage target paths are accessible; disk_usage metrics unavailable."
                    )
                    self._has_logged_unavailable = True
                raise CollectorUnavailable("No configured disk usage target paths are accessible")
            self._has_logged_unavailable = False
            self._cache = (now, samples)

        usage_fam = GaugeMetricFamily(
            "dgx_disk_usage_bytes",
            "Total size in bytes of monitored host directories (e.g. Docker, Prometheus).",
            labels=["target", "path"],
        )
        for target, path_label, size_bytes in samples:
            usage_fam.add_metric([target, path_label], size_bytes)
        yield usage_fam
