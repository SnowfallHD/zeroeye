"""
Tests for config_generator.py helpers.

Covers:
- generate_config() for development, staging, production environments
- merge_config() recursive override merging
- mask_sensitive() redaction of database, redis, and JWT secrets
- SENSITIVE_KEYS deduplication
- CLI output format behavior unchanged for YAML/JSON/TOML/dotenv/K8s
"""
import sys
import os
import json
import tempfile
import unittest
from pathlib import Path

# Add tools directory to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))

# Import the module under test
import config_generator as cg


class TestGenerateConfig(unittest.TestCase):
    """Tests for generate_config() across all environments."""

    def test_generate_config_development(self):
        """Development config should set environment to development, debug=True."""
        config = cg.generate_config("development")
        self.assertEqual(config["app"]["environment"], "development")
        self.assertTrue(config["app"]["debug"])
        self.assertEqual(config["app"]["log_level"], "debug")
        self.assertEqual(config["database"]["name"], "tent_dev")
        self.assertEqual(config["market"]["rate_limit_per_second"], 1000)
        self.assertEqual(config["auth"]["jwt_expiry_minutes"], 1440)

    def test_generate_config_staging(self):
        """Staging config should set environment to staging with correct DB pool."""
        config = cg.generate_config("staging")
        self.assertEqual(config["app"]["environment"], "staging")
        self.assertTrue(config["app"]["debug"])
        self.assertEqual(config["app"]["log_level"], "info")
        self.assertEqual(config["database"]["name"], "tent_staging")
        self.assertEqual(config["database"]["pool_max"], 20)
        self.assertEqual(config["market"]["rate_limit_per_second"], 100)
        self.assertEqual(config["monitoring"]["tracing_sample_rate"], 0.5)

    def test_generate_config_production(self):
        """Production config should set production mode, debug=False, mfa=True."""
        config = cg.generate_config("production")
        self.assertEqual(config["app"]["environment"], "production")
        self.assertFalse(config["app"]["debug"])
        self.assertEqual(config["app"]["log_level"], "info")
        self.assertEqual(config["database"]["name"], "tent_production")
        self.assertEqual(config["database"]["pool_max"], 50)
        self.assertEqual(config["database"]["pool_min"], 10)
        self.assertEqual(config["auth"]["mfa_required"], True)
        self.assertEqual(config["monitoring"]["tracing_sample_rate"], 0.01)
        self.assertFalse(config["monitoring"]["profiling_enabled"])
        self.assertTrue(config["features"]["margin_trading"])

    def test_generate_config_with_custom_overrides(self):
        """Custom overrides should be applied on top of environment config."""
        overrides = {
            "app": {"log_level": "warning"},
            "database": {"host": "custom-db.example.com"},
        }
        config = cg.generate_config("staging", overrides=overrides)
        self.assertEqual(config["app"]["log_level"], "warning")
        self.assertEqual(config["database"]["host"], "custom-db.example.com")
        # Unchanged values should remain from env
        self.assertEqual(config["database"]["name"], "tent_staging")

    def test_generate_config_unknown_env_falls_back_to_default(self):
        """Unknown environment should return default config without error."""
        config = cg.generate_config("unknown_xyz")
        self.assertEqual(config["app"]["environment"], "development")  # from DEFAULT_CONFIG


class TestMergeConfig(unittest.TestCase):
    """Tests for merge_config() recursive override merging."""

    def test_merge_simple_override(self):
        """Top-level values should be overridden."""
        base = {"a": 1, "b": 2}
        override = {"b": 99}
        result = cg.merge_config(base, override)
        self.assertEqual(result["a"], 1)
        self.assertEqual(result["b"], 99)

    def test_merge_new_key_added(self):
        """New keys in override should be added to result."""
        base = {"a": 1}
        override = {"b": 2}
        result = cg.merge_config(base, override)
        self.assertEqual(result["a"], 1)
        self.assertEqual(result["b"], 2)

    def test_merge_nested_preserved(self):
        """Nested values not in override should be preserved."""
        base = {
            "server": {"host": "0.0.0.0", "port": 8080, "timeout": 30}
        }
        override = {
            "server": {"port": 9090}
        }
        result = cg.merge_config(base, override)
        self.assertEqual(result["server"]["host"], "0.0.0.0")  # preserved
        self.assertEqual(result["server"]["port"], 9090)        # overridden
        self.assertEqual(result["server"]["timeout"], 30)       # preserved

    def test_merge_deeply_nested(self):
        """Deeply nested values should be preserved unless explicitly overridden."""
        base = {
            "a": {
                "b": {
                    "c": 1,
                    "d": 2,
                }
            }
        }
        override = {
            "a": {
                "b": {
                    "c": 99,
                }
            }
        }
        result = cg.merge_config(base, override)
        self.assertEqual(result["a"]["b"]["c"], 99)  # overridden
        self.assertEqual(result["a"]["b"]["d"], 2)   # preserved

    def test_merge_replaces_scalar_with_dict(self):
        """When override has a dict where base has a scalar, override wins."""
        base = {"key": "scalar_value"}
        override = {"key": {"nested": "value"}}
        result = cg.merge_config(base, override)
        self.assertEqual(result["key"], {"nested": "value"})

    def test_merge_replaces_dict_with_scalar(self):
        """When override has a scalar where base has a dict, override wins."""
        base = {"key": {"nested": "value"}}
        override = {"key": "scalar_value"}
        result = cg.merge_config(base, override)
        self.assertEqual(result["key"], "scalar_value")


class TestMaskSensitive(unittest.TestCase):
    """Tests for mask_sensitive() redacting secrets."""

    def test_mask_database_password(self):
        """Database password should be redacted."""
        config = cg.generate_config("production")
        masked = cg.mask_sensitive(config)
        self.assertEqual(masked["database"]["password"], "***REDACTED***")

    def test_mask_redis_password(self):
        """Redis password should be redacted."""
        config = cg.generate_config("production")
        masked = cg.mask_sensitive(config)
        self.assertEqual(masked["redis"]["password"], "***REDACTED***")

    def test_mask_jwt_secret(self):
        """JWT secret should be redacted."""
        config = cg.generate_config("production")
        masked = cg.mask_sensitive(config)
        self.assertEqual(masked["auth"]["jwt_secret"], "***REDACTED***")

    def test_mask_in_nested_config(self):
        """Sensitive values in nested configs should be redacted."""
        nested = {
            "app": {"name": "test"},
            "database": {"host": "db.example.com", "password": "secret123"},
            "redis": {"host": "redis.example.com", "password": "redis_secret"},
        }
        masked = cg.mask_sensitive(nested)
        self.assertEqual(masked["database"]["password"], "***REDACTED***")
        self.assertEqual(masked["redis"]["password"], "***REDACTED***")
        self.assertEqual(masked["database"]["host"], "db.example.com")  # not redacted

    def test_mask_leaves_non_sensitive_untouched(self):
        """Non-sensitive values should not be modified."""
        config = cg.generate_config("production")
        masked = cg.mask_sensitive(config)
        self.assertEqual(masked["app"]["name"], "tent-of-trials")
        self.assertEqual(masked["server"]["port"], 8080)
        self.assertEqual(masked["database"]["host"], "localhost")


class TestSensitiveKeysDeduplication(unittest.TestCase):
    """Tests ensuring SENSITIVE_KEYS has no duplicates after fix."""

    def test_no_duplicate_keys_in_sensitive_keys(self):
        """SENSITIVE_KEYS should not contain any duplicate entries."""
        self.assertEqual(len(cg.SENSITIVE_KEYS), len(set(cg.SENSITIVE_KEYS)),
                         f"SENSITIVE_KEYS contains duplicates: {cg.SENSITIVE_KEYS}")

    def test_all_required_keys_present(self):
        """Required sensitive keys should still be present after dedup."""
        required = ["database.password", "redis.password", "auth.jwt_secret"]
        for key in required:
            self.assertIn(key, cg.SENSITIVE_KEYS,
                          f"Required sensitive key '{key}' missing after dedup")

    def test_auth_jwt_secret_appears_exactly_once(self):
        """auth.jwt_secret should appear exactly once in SENSITIVE_KEYS."""
        count = cg.SENSITIVE_KEYS.count("auth.jwt_secret")
        self.assertEqual(count, 1, f"auth.jwt_secret appears {count} times (should be 1)")


class TestCLIOutputFormats(unittest.TestCase):
    """Tests for CLI output format behavior — ensures formats work unchanged."""

    def setUp(self):
        self.config = cg.generate_config("development")
        self.masked = cg.mask_sensitive(self.config)

    def test_yaml_output(self):
        """YAML output should be a non-empty string."""
        output = cg.to_yaml(self.masked)
        self.assertIsInstance(output, str)
        self.assertTrue(len(output) > 0)
        self.assertNotIn("ERROR", output)

    def test_json_output(self):
        """JSON output should parse back to a dict with expected keys."""
        output = cg.to_json(self.masked)
        self.assertIsInstance(output, str)
        parsed = json.loads(output)
        self.assertIn("app", parsed)
        self.assertIn("database", parsed)
        self.assertEqual(parsed["app"]["environment"], "development")

    def test_toml_output(self):
        """TOML output should be a non-empty string."""
        output = cg.to_toml(self.masked)
        self.assertIsInstance(output, str)
        self.assertTrue(len(output) > 0)
        self.assertNotIn("ERROR", output)

    def test_dotenv_output(self):
        """Dotenv output should contain expected environment variable patterns."""
        output = cg.to_dotenv(self.masked)
        self.assertIsInstance(output, str)
        self.assertIn("APP_NAME=tent-of-trials", output)
        self.assertIn("DATABASE_HOST=localhost", output)

    def test_k8s_configmap_output(self):
        """K8s ConfigMap output should have valid YAML structure."""
        output = cg.to_k8s_configmap(self.masked)
        self.assertIsInstance(output, str)
        self.assertIn("apiVersion: v1", output)
        self.assertIn("kind: ConfigMap", output)

    def test_masked_output_excludes_sensitive(self):
        """Masked format outputs should show REDACTED for secrets, not real values."""
        yaml_out = cg.to_yaml(self.masked)
        self.assertIn("***REDACTED***", yaml_out)
        self.assertNotIn("tent_app", yaml_out.split("password:")[1].split("\n")[0] if "password:" in yaml_out else "")
        json_out = cg.to_json(self.masked)
        self.assertIn("***REDACTED***", json_out)


if __name__ == "__main__":
    unittest.main()
