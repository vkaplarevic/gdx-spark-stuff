"""Unit tests for configuration loading and merging (P4, P8, P9)."""

import copy
import os
import tempfile
import unittest
from unittest.mock import patch

import yaml

from metrics_collector.src.config import DEFAULT_CONFIG, deep_merge, load_config


class TestConfig(unittest.TestCase):

    def test_deep_merge_nested_override_preserves_siblings(self):
        """
        Verify deep_merge preserves defaults when overriding nested attributes (CFG-01).
        Fixes P9: checks that siblings (host, port, logging) survive untouched.
        """
        override = {
            "collectors": {
                "gpu": {
                    "enabled": False,
                }
            }
        }
        merged = deep_merge(DEFAULT_CONFIG, override)
        # Overridden field
        self.assertFalse(merged["collectors"]["gpu"]["enabled"])
        # Preserved siblings
        self.assertEqual(merged["server"]["host"], DEFAULT_CONFIG["server"]["host"])
        self.assertEqual(merged["server"]["port"], DEFAULT_CONFIG["server"]["port"])
        self.assertEqual(merged["logging"]["level"], DEFAULT_CONFIG["logging"]["level"])

    def test_deep_merge_does_not_mutate_inputs(self):
        """Verify deep_merge does not mutate input dictionaries (CFG-02)."""
        base_copy = copy.deepcopy(DEFAULT_CONFIG)
        override = {"server": {"port": 9999}}
        override_copy = copy.deepcopy(override)

        result = deep_merge(DEFAULT_CONFIG, override)
        self.assertEqual(DEFAULT_CONFIG, base_copy)
        self.assertEqual(override, override_copy)

        # Mutating result does not affect DEFAULT_CONFIG
        result["server"]["port"] = 1234
        self.assertEqual(DEFAULT_CONFIG["server"]["port"], base_copy["server"]["port"])

    def test_deep_merge_none_override(self):
        """Verify deep_merge with None override returns deep copy of base."""
        res = deep_merge(DEFAULT_CONFIG, None)
        self.assertEqual(res, DEFAULT_CONFIG)
        self.assertIsNot(res, DEFAULT_CONFIG)

    def test_load_config_explicit_path(self):
        """
        Verify load_config loads from an explicit file path (CFG-07).
        Fixes P8 by using an isolated temporary directory.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "custom.yaml")
            with open(cfg_path, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 9100}}, f)

            loaded = load_config(cfg_path)
            self.assertEqual(loaded["server"]["port"], 9100)
            self.assertEqual(loaded["server"]["host"], DEFAULT_CONFIG["server"]["host"])
            self.assertTrue(loaded["collectors"]["gpu"]["enabled"])

    def test_load_config_env_var_override(self):
        """Verify load_config uses METRICS_CONFIG_PATH when no explicit path is given (CFG-08)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "env_config.yaml")
            with open(cfg_path, "w", encoding="utf-8") as f:
                yaml.dump({"logging": {"level": "DEBUG"}}, f)

            with patch.dict(os.environ, {"METRICS_CONFIG_PATH": cfg_path}):
                loaded = load_config()
                self.assertEqual(loaded["logging"]["level"], "DEBUG")
                self.assertEqual(loaded["server"]["port"], DEFAULT_CONFIG["server"]["port"])

    def test_load_config_explicit_path_beats_env_var(self):
        """Verify explicit path has higher precedence than METRICS_CONFIG_PATH (CFG-09)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            p_explicit = os.path.join(tmpdir, "explicit.yaml")
            p_env = os.path.join(tmpdir, "env.yaml")
            with open(p_explicit, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 7001}}, f)
            with open(p_env, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 7002}}, f)

            with patch.dict(os.environ, {"METRICS_CONFIG_PATH": p_env}):
                loaded = load_config(p_explicit)
                self.assertEqual(loaded["server"]["port"], 7001)

    def test_load_config_cwd_candidate(self):
        """Verify config.yaml in cwd is loaded when no explicit path or env var is set (CFG-10)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cwd_cfg = os.path.join(tmpdir, "config.yaml")
            with open(cwd_cfg, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 8888}}, f)

            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with patch.dict(os.environ, {}, clear=True):
                    loaded = load_config()
                    self.assertEqual(loaded["server"]["port"], 8888)
            finally:
                os.chdir(orig_cwd)

    def test_load_config_no_candidates_returns_defaults_copy(self):
        """
        Verify that when no config candidates exist, a deep copy of DEFAULT_CONFIG is returned (CFG-14).
        Fixes P8: patches os.path.exists to guarantee the fallback branch is exercised hermetically.
        """
        with patch("metrics_collector.src.config.os.path.exists", return_value=False):
            loaded = load_config("/nonexistent/file.yaml")
            self.assertEqual(loaded, DEFAULT_CONFIG)
            self.assertIsNot(loaded, DEFAULT_CONFIG)

    def test_load_config_empty_file_yields_defaults(self):
        """Verify empty YAML file at explicit path returns default configuration."""
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_path = os.path.join(tmpdir, "empty.yaml")
            with open(empty_path, "w", encoding="utf-8") as f:
                f.write("")

            loaded = load_config(empty_path)
            self.assertEqual(loaded, DEFAULT_CONFIG)

    def test_load_config_invalid_yaml_returns_defaults_without_fallthrough(self):
        """
        Verify invalid YAML at candidate path stops fallthrough and immediately returns defaults (D5 / CFG-11).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            broken_path = os.path.join(tmpdir, "broken.yaml")
            with open(broken_path, "w", encoding="utf-8") as f:
                f.write(":\n  - [unclosed syntax")

            cwd_path = os.path.join(tmpdir, "config.yaml")
            with open(cwd_path, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 7777}}, f)

            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with self.assertLogs("config", level="WARNING") as cm:
                    loaded = load_config(broken_path)

                # Must return default 8000, NOT fall through to cwd config.yaml (7777)
                self.assertEqual(loaded["server"]["port"], DEFAULT_CONFIG["server"]["port"])
                self.assertTrue(any(f"Failed to load config from {broken_path}" in m for m in cm.output))
            finally:
                os.chdir(orig_cwd)

    def test_load_config_non_mapping_yaml_returns_defaults(self):
        """
        Verify top-level YAML list or scalar is rejected and returns defaults (D5 / CFG-12).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            list_path = os.path.join(tmpdir, "list.yaml")
            with open(list_path, "w", encoding="utf-8") as f:
                f.write("- item1\n- item2\n")

            with self.assertLogs("config", level="WARNING") as cm:
                loaded = load_config(list_path)

            self.assertEqual(loaded, DEFAULT_CONFIG)
            self.assertTrue(any("must contain a YAML mapping" in m for m in cm.output))

    def test_load_config_missing_explicit_path_returns_defaults_without_fallthrough(self):
        """
        Verify missing explicit path logs warning and returns defaults without loading cwd config.yaml (D5).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            cwd_cfg = os.path.join(tmpdir, "config.yaml")
            with open(cwd_cfg, "w", encoding="utf-8") as f:
                yaml.dump({"server": {"port": 7777}}, f)

            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                with self.assertLogs("config", level="WARNING") as cm:
                    loaded = load_config("/path/to/missing/explicit.yaml")
                self.assertEqual(loaded["server"]["port"], DEFAULT_CONFIG["server"]["port"])
                self.assertTrue(any("Specified config file '/path/to/missing/explicit.yaml' does not exist" in m for m in cm.output))
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()
