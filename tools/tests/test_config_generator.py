"""Tests for config_generator.py — covers generate_config, merge_config, mask_sensitive."""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config_generator import (
    generate_config,
    merge_config,
    mask_sensitive,
    SENSITIVE_KEYS,
)


class TestGenerateConfig:
    """Tests for generate_config() across supported environments."""

    def test_development_defaults(self):
        config = generate_config("development")
        assert config["app"]["environment"] == "development"
        assert config["app"]["debug"] is True
        assert config["app"]["log_level"] == "debug"
        assert config["database"]["name"] == "tent_dev"
        assert config["market"]["rate_limit_per_second"] == 1000

    def test_staging_overrides(self):
        config = generate_config("staging")
        assert config["app"]["environment"] == "staging"
        assert config["app"]["debug"] is True
        assert config["app"]["log_level"] == "info"
        assert config["database"]["name"] == "tent_staging"
        assert config["database"]["pool_max"] == 20
        assert config["market"]["rate_limit_per_second"] == 100
        assert config["monitoring"]["tracing_sample_rate"] == 0.5

    def test_production_overrides(self):
        config = generate_config("production")
        assert config["app"]["environment"] == "production"
        assert config["app"]["debug"] is False
        assert config["app"]["log_level"] == "info"
        assert config["database"]["name"] == "tent_production"
        assert config["database"]["pool_max"] == 50
        assert config["database"]["pool_min"] == 10
        assert config["auth"]["mfa_required"] is True
        assert config["features"]["margin_trading"] is True


class TestMergeConfig:
    """Tests for recursive override merging."""

    def test_shallow_merge_replaces_scalar(self):
        base = {"a": 1, "b": 2}
        override = {"b": 99}
        merged = merge_config(base, override)
        assert merged["a"] == 1
        assert merged["b"] == 99

    def test_nested_merge_preserves_unmentioned(self):
        base = {"db": {"host": "localhost", "port": 5432, "name": "dev"}}
        override = {"db": {"port": 5433}}
        merged = merge_config(base, override)
        assert merged["db"]["host"] == "localhost"
        assert merged["db"]["port"] == 5433
        assert merged["db"]["name"] == "dev"

    def test_nested_merge_replaces_entire_subtree_when_non_dict_override(self):
        base = {"nested": {"a": 1, "b": 2}}
        override = {"nested": "flat"}
        merged = merge_config(base, override)
        assert merged["nested"] == "flat"

    def test_merge_adds_new_keys(self):
        base = {"a": 1}
        override = {"b": 2}
        merged = merge_config(base, override)
        assert merged["a"] == 1
        assert merged["b"] == 2


class TestMaskSensitive:
    """Tests for mask_sensitive() redacting database, Redis, and JWT secrets."""

    def test_masks_database_password(self):
        config = {"database": {"host": "db1", "password": "secret123"}}
        masked = mask_sensitive(config)
        assert masked["database"]["host"] == "db1"
        assert masked["database"]["password"] == "***REDACTED***"

    def test_masks_redis_password(self):
        config = {"redis": {"host": "r1", "password": "redissecret"}}
        masked = mask_sensitive(config)
        assert masked["redis"]["host"] == "r1"
        assert masked["redis"]["password"] == "***REDACTED***"

    def test_masks_jwt_secret(self):
        config = {"auth": {"jwt_secret": "super-secret-key", "jwt_expiry_minutes": 60}}
        masked = mask_sensitive(config)
        assert masked["auth"]["jwt_secret"] == "***REDACTED***"
        assert masked["auth"]["jwt_expiry_minutes"] == 60

    def test_leaves_non_sensitive_values_untouched(self):
        config = {"app": {"name": "test", "version": "1.0"}}
        masked = mask_sensitive(config)
        assert masked["app"]["name"] == "test"
        assert masked["app"]["version"] == "1.0"

    def test_sensitive_keys_list_no_duplicates(self):
        assert len(SENSITIVE_KEYS) == len(set(SENSITIVE_KEYS))
        assert SENSITIVE_KEYS.count("auth.jwt_secret") == 1
        assert SENSITIVE_KEYS.count("database.password") == 1
        assert SENSITIVE_KEYS.count("redis.password") == 1
