"""Unit tests for main CLI parsing and startup validation (D6 / CLI-01 to CLI-07)."""

import io
import os
import sys
import unittest
from unittest.mock import patch

from metrics_collector.src.main import main
from metrics_collector.tests.helpers import IsolatedGlobalsMixin


class TestMainCLI(IsolatedGlobalsMixin, unittest.TestCase):

    def test_list_collectors_exits_zero(self):
        """Verify --list prints available collectors and exits 0 (CLI-01)."""
        with patch.object(sys, "argv", ["main.py", "--list"]):
            with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
                with self.assertRaises(SystemExit) as cm:
                    main()
                self.assertEqual(cm.exception.code, 0)
                output = mock_stdout.getvalue()
                self.assertIn("Available Collectors:", output)
                self.assertIn("gpu", output)

    def test_port_zero_arg_fails_startup(self):
        """Verify --port 0 raises ValueError and fails startup (D6 / CLI-07)."""
        with patch.object(sys, "argv", ["main.py", "--port", "0"]):
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    main()
                self.assertIn("Invalid --port '0'", str(cm.exception))

    def test_invalid_env_port_non_numeric_fails_startup(self):
        """Verify non-numeric METRICS_SERVER_PORT raises ValueError and fails startup (D6 / CLI-06)."""
        with patch.object(sys, "argv", ["main.py"]):
            with patch.dict(os.environ, {"METRICS_SERVER_PORT": "invalid_port"}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    main()
                self.assertIn("must be an integer between 1 and 65535", str(cm.exception))

    def test_invalid_env_port_zero_fails_startup(self):
        """Verify METRICS_SERVER_PORT=0 raises ValueError and fails startup (D6 / CLI-06)."""
        with patch.object(sys, "argv", ["main.py"]):
            with patch.dict(os.environ, {"METRICS_SERVER_PORT": "0"}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    main()
                self.assertIn("port must be between 1 and 65535", str(cm.exception))

    def test_valid_env_port_passed_to_run_server(self):
        """Verify valid METRICS_SERVER_PORT is passed to run_server."""
        with patch.object(sys, "argv", ["main.py"]):
            with patch.dict(os.environ, {"METRICS_SERVER_PORT": "9100"}, clear=True):
                with patch("metrics_collector.src.main.run_server", return_value=0) as mock_run:
                    with self.assertRaises(SystemExit) as cm:
                        main()
                    self.assertEqual(cm.exception.code, 0)
                    mock_run.assert_called_once()
                    self.assertEqual(mock_run.call_args[1]["port"], 9100)

    def test_cli_port_beats_env_port(self):
        """Verify CLI --port overrides METRICS_SERVER_PORT (CLI-05)."""
        with patch.object(sys, "argv", ["main.py", "--port", "9200"]):
            with patch.dict(os.environ, {"METRICS_SERVER_PORT": "9100"}, clear=True):
                with patch("metrics_collector.src.main.run_server", return_value=0) as mock_run:
                    with self.assertRaises(SystemExit) as cm:
                        main()
                    self.assertEqual(cm.exception.code, 0)
                    mock_run.assert_called_once()
                    self.assertEqual(mock_run.call_args[1]["port"], 9200)

    def test_config_port_string_coerced(self):
        """Verify string port in server.port (e.g. '8080') is coerced to int."""
        with patch.object(sys, "argv", ["main.py"]):
            with patch.dict(os.environ, {}, clear=True):
                with patch("metrics_collector.src.main.load_config", return_value={"server": {"port": "8080"}}):
                    with patch("metrics_collector.src.main.run_server", return_value=0) as mock_run:
                        with self.assertRaises(SystemExit) as cm:
                            main()
                        self.assertEqual(cm.exception.code, 0)
                        self.assertEqual(mock_run.call_args[1]["port"], 8080)

    def test_invalid_config_port_fails_startup(self):
        """Verify non-numeric or invalid port in server.port configuration raises ValueError."""
        with patch.object(sys, "argv", ["main.py"]):
            with patch.dict(os.environ, {}, clear=True):
                with patch("metrics_collector.src.main.load_config", return_value={"server": {"port": "invalid_port"}}):
                    with self.assertRaises(ValueError) as cm:
                        main()
                    self.assertIn("must be an integer between 1 and 65535", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
