"""Unit tests for collector registry and registration mechanics (P2, P4, P6)."""

import unittest
from prometheus_client.core import GaugeMetricFamily

from metrics_collector.src.core.collector import BaseCollector
from metrics_collector.src.core.registry import (
    COLLECTOR_REGISTRY,
    build_collectors,
    register_collector,
)
from metrics_collector.src.collectors.gpu import GPUCollector
from metrics_collector.tests.helpers import IsolatedGlobalsMixin


class TestRegistry(IsolatedGlobalsMixin, unittest.TestCase):

    def test_gpu_registered_on_import(self):
        """Verify standard GPU collector is pre-registered in COLLECTOR_REGISTRY (REG-01)."""
        self.assertIn("gpu", COLLECTOR_REGISTRY)
        self.assertIs(COLLECTOR_REGISTRY["gpu"], GPUCollector)

    def test_custom_collector_registration(self):
        """
        Verify dynamic collector registration via @register_collector (REG-02).
        IsolatedGlobalsMixin ensures mock_accel is cleaned up and does not pollute
        subsequent tests (P2).
        """
        @register_collector("mock_accel")
        class MockAccelCollector(BaseCollector):
            def collect(self):
                yield GaugeMetricFamily("dgx_mock_accel_utilization_ratio", "Mock accelerator ratio", value=0.5)

        self.assertIn("mock_accel", COLLECTOR_REGISTRY)
        instances = build_collectors({"mock_accel": {"enabled": True}})
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].name, "mock_accel")

    def test_build_none_or_empty_returns_empty_list(self):
        """
        Verify build_collectors handles None and empty dict correctly (REG-04).
        Covers configs or {} properly (P6).
        """
        self.assertEqual(build_collectors(None), [])
        self.assertEqual(build_collectors({}), [])

    def test_build_null_entry_defaults_enabled(self):
        """
        Verify YAML collector entry with null/None body defaults to enabled=True (REG-05).
        Covers conf or {} (P6).
        """
        @register_collector("mock_stub")
        class MockStubCollector(BaseCollector):
            def __init__(self, name="mock_stub", config=None):
                super().__init__(name, config)
                self.received_config = self.config

            def collect(self):
                return []

        instances = build_collectors({"mock_stub": None})
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].name, "mock_stub")
        self.assertEqual(instances[0].received_config, {})

    def test_build_skips_disabled(self):
        """Verify build_collectors skips disabled collectors without constructing them (REG-06)."""
        constructed = []

        @register_collector("mock_disabled")
        class MockDisabledCollector(BaseCollector):
            def __init__(self, name="mock_disabled", config=None):
                super().__init__(name, config)
                constructed.append(name)

            def collect(self):
                return []

        instances = build_collectors({"mock_disabled": {"enabled": False}})
        self.assertEqual(instances, [])
        self.assertEqual(constructed, [])

    def test_build_unknown_collector_warns_and_skips(self):
        """Verify unknown collectors in config log a warning and are skipped."""
        with self.assertLogs("registry", level="WARNING") as cm:
            instances = build_collectors({"non_existent_collector": {"enabled": True}})
        self.assertEqual(instances, [])
        self.assertTrue(any("non_existent_collector" in m for m in cm.output))

    def test_build_passes_name_and_config_and_preserves_order(self):
        """Verify collector names, configs, and iteration order are preserved (REG-10)."""
        @register_collector("stub_a")
        class StubA(BaseCollector):
            def collect(self):
                return []

        @register_collector("stub_b")
        class StubB(BaseCollector):
            def collect(self):
                return []

        configs = {
            "stub_b": {"enabled": True, "custom_opt": 42},
            "stub_a": {"enabled": True, "custom_opt": 99},
        }
        instances = build_collectors(configs)
        self.assertEqual([i.name for i in instances], ["stub_b", "stub_a"])
        self.assertEqual(instances[0].config.get("custom_opt"), 42)
        self.assertEqual(instances[1].config.get("custom_opt"), 99)

    def test_build_boolean_config_handled(self):
        """Verify collectors: {name: true/false} boolean configs are handled cleanly (D4 / REG-08)."""
        @register_collector("stub_bool")
        class StubBool(BaseCollector):
            def collect(self):
                return []

        # True -> enabled
        instances_true = build_collectors({"stub_bool": True})
        self.assertEqual(len(instances_true), 1)
        self.assertTrue(instances_true[0].enabled)

        # False -> skipped
        instances_false = build_collectors({"stub_bool": False})
        self.assertEqual(len(instances_false), 0)

    def test_build_invalid_non_dict_config_skips_with_warning(self):
        """Verify non-dict, non-bool config values log warning and skip without crashing (D4)."""
        @register_collector("stub_non_dict")
        class StubNonDict(BaseCollector):
            def collect(self):
                return []

        with self.assertLogs("registry", level="WARNING") as cm:
            instances = build_collectors({"stub_non_dict": "invalid_scalar"})
        self.assertEqual(instances, [])
        self.assertTrue(any("Invalid configuration for collector 'stub_non_dict'" in m for m in cm.output))

    def test_build_constructor_exception_isolated(self):
        """Verify an exception in one collector's __init__ does not prevent other collectors from building (D4 / REG-09)."""
        @register_collector("faulty_coll")
        class FaultyColl(BaseCollector):
            def __init__(self, name="faulty_coll", config=None):
                super().__init__(name, config)
                raise RuntimeError("Hardware initialization crashed")

            def collect(self):
                return []

        @register_collector("healthy_coll")
        class HealthyColl(BaseCollector):
            def collect(self):
                return []

        with self.assertLogs("registry", level="ERROR") as cm:
            instances = build_collectors({"faulty_coll": {}, "healthy_coll": {}})

        # Healthy collector was built successfully
        self.assertEqual(len(instances), 1)
        self.assertEqual(instances[0].name, "healthy_coll")
        # Faulty collector logged error with traceback
        self.assertTrue(any("Failed to instantiate collector 'faulty_coll'" in m for m in cm.output))

    def test_build_non_mapping_collectors_section_returns_empty(self):
        """Verify non-mapping configs (e.g. collectors: ['gpu']) logs warning and returns [] without crashing (D4)."""
        with self.assertLogs("registry", level="WARNING") as cm:
            instances = build_collectors(["gpu"])
        self.assertEqual(instances, [])
        self.assertTrue(any("Invalid 'collectors' configuration section" in m for m in cm.output))

        with self.assertLogs("registry", level="WARNING"):
            instances_str = build_collectors("gpu")
        self.assertEqual(instances_str, [])


if __name__ == "__main__":
    unittest.main()
