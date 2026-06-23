import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "config_generator.py"
spec = importlib.util.spec_from_file_location("config_generator", MODULE_PATH)
config_generator = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(config_generator)


class ConfigGeneratorTests(unittest.TestCase):
    def test_generate_config_applies_development_overrides(self):
        config = config_generator.generate_config("development")

        self.assertEqual(config["app"]["environment"], "development")
        self.assertTrue(config["app"]["debug"])
        self.assertEqual(config["app"]["log_level"], "debug")
        self.assertEqual(config["database"]["name"], "tent_dev")
        self.assertEqual(config["database"]["host"], "localhost")
        self.assertEqual(config["market"]["rate_limit_per_second"], 1000)
        self.assertEqual(config["auth"]["jwt_expiry_minutes"], 1440)

    def test_generate_config_applies_staging_overrides(self):
        config = config_generator.generate_config("staging")

        self.assertEqual(config["app"]["environment"], "staging")
        self.assertTrue(config["app"]["debug"])
        self.assertEqual(config["app"]["log_level"], "info")
        self.assertEqual(config["database"]["name"], "tent_staging")
        self.assertEqual(config["database"]["pool_min"], 2)
        self.assertEqual(config["database"]["pool_max"], 20)
        self.assertEqual(config["monitoring"]["tracing_sample_rate"], 0.5)

    def test_generate_config_applies_production_overrides(self):
        config = config_generator.generate_config("production")

        self.assertEqual(config["app"]["environment"], "production")
        self.assertFalse(config["app"]["debug"])
        self.assertEqual(config["database"]["name"], "tent_production")
        self.assertEqual(config["database"]["pool_min"], 10)
        self.assertEqual(config["database"]["pool_max"], 50)
        self.assertTrue(config["auth"]["mfa_required"])
        self.assertTrue(config["features"]["margin_trading"])
        self.assertTrue(config["features"]["web_socket"])

    def test_merge_config_preserves_nested_values_unless_replaced(self):
        base = {
            "database": {
                "host": "localhost",
                "port": 5432,
                "pool": {"min": 2, "max": 10},
            },
            "features": {"streaming": True},
        }
        override = {
            "database": {"pool": {"max": 25}},
            "features": {"streaming": False},
        }

        merged = config_generator.merge_config(base, override)

        self.assertEqual(
            merged,
            {
                "database": {
                    "host": "localhost",
                    "port": 5432,
                    "pool": {"min": 2, "max": 25},
                },
                "features": {"streaming": False},
            },
        )

    def test_generate_config_accepts_recursive_custom_overrides(self):
        config = config_generator.generate_config(
            "production",
            {
                "database": {"host": "db.internal"},
                "monitoring": {"tracing_endpoint": "https://otel.example.test"},
            },
        )

        self.assertEqual(config["database"]["host"], "db.internal")
        self.assertEqual(config["database"]["name"], "tent_production")
        self.assertEqual(config["database"]["pool_max"], 50)
        self.assertEqual(
            config["monitoring"]["tracing_endpoint"],
            "https://otel.example.test",
        )
        self.assertEqual(config["monitoring"]["tracing_sample_rate"], 0.01)

    def test_mask_sensitive_redacts_nested_database_redis_and_jwt_secrets(self):
        config = {
            "database": {"password": "db-secret", "user": "tent_app"},
            "redis": {"password": "redis-secret", "db": 0},
            "auth": {"jwt_secret": "jwt-secret", "jwt_expiry_minutes": 60},
            "nested": {"database": {"password": "not-a-sensitive-path"}},
        }

        masked = config_generator.mask_sensitive(config)

        self.assertEqual(masked["database"]["password"], "***REDACTED***")
        self.assertEqual(masked["database"]["user"], "tent_app")
        self.assertEqual(masked["redis"]["password"], "***REDACTED***")
        self.assertEqual(masked["redis"]["db"], 0)
        self.assertEqual(masked["auth"]["jwt_secret"], "***REDACTED***")
        self.assertEqual(masked["auth"]["jwt_expiry_minutes"], 60)
        self.assertEqual(
            masked["nested"]["database"]["password"],
            "not-a-sensitive-path",
        )

    def test_sensitive_key_list_contains_unique_paths_without_changing_behavior(self):
        self.assertEqual(
            config_generator.SENSITIVE_KEYS,
            [
                "database.password",
                "redis.password",
                "auth.jwt_secret",
            ],
        )
        self.assertEqual(
            len(config_generator.SENSITIVE_KEYS),
            len(set(config_generator.SENSITIVE_KEYS)),
        )


if __name__ == "__main__":
    unittest.main()
