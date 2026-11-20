"""Unit tests for BaseCollector abstract base class and CollectorUnavailable exception."""

import unittest
from prometheus_client import CollectorRegistry
from prometheus_client.registry import Collector

from metrics_collector.src.core.collector import BaseCollector, CollectorUnavailable


class TestCoreCollector(unittest.TestCase):

    def test_base_collector_is_abstract(self):
        """Verify BaseCollector cannot be instantiated without implementing collect() (CORE-01)."""
        with self.assertRaises(TypeError):
            BaseCollector("test")

    def test_config_none_defaults_to_empty_dict(self):
        """Verify passing config=None defaults to empty dict and enabled=True (CORE-02)."""
        class ConcreteCollector(BaseCollector):
            def collect(self):
                return []

        c = ConcreteCollector("test", None)
        self.assertEqual(c.config, {})
        self.assertTrue(c.enabled)

    def test_enabled_flag_read_from_config(self):
        """Verify collector enabled attribute is properly read from config (CORE-03)."""
        class ConcreteCollector(BaseCollector):
            def collect(self):
                return []

        c_disabled = ConcreteCollector("test", {"enabled": False})
        self.assertFalse(c_disabled.enabled)

        c_enabled = ConcreteCollector("test", {"enabled": True})
        self.assertTrue(c_enabled.enabled)

    def test_logger_namespaced_by_collector_name(self):
        """Verify collector logger name is collector.<name> (CORE-04)."""
        class ConcreteCollector(BaseCollector):
            def collect(self):
                return []

        c = ConcreteCollector("gpu_custom")
        self.assertEqual(c.logger.name, "collector.gpu_custom")

    def test_default_describe_and_close_hooks(self):
        """Verify default describe() returns empty iterable and close() is a no-op (CORE-05)."""
        class ConcreteCollector(BaseCollector):
            def collect(self):
                return []

        c = ConcreteCollector("test")
        self.assertEqual(list(c.describe()), [])
        self.assertIsNone(c.close())

    def test_is_prometheus_collector(self):
        """Verify BaseCollector implements the prometheus_client Collector protocol and can register on a registry (CORE-06)."""
        class ConcreteCollector(BaseCollector):
            def collect(self):
                return []

        c = ConcreteCollector("test")
        self.assertTrue(callable(getattr(c, "collect", None)))
        self.assertTrue(callable(getattr(c, "describe", None)))
        reg = CollectorRegistry(auto_describe=False)
        reg.register(c)

    def test_collector_unavailable_is_exception(self):
        """Verify CollectorUnavailable inherits from Exception and not RuntimeError (CORE-07)."""
        self.assertTrue(issubclass(CollectorUnavailable, Exception))
        self.assertFalse(issubclass(CollectorUnavailable, RuntimeError))


if __name__ == "__main__":
    unittest.main()
