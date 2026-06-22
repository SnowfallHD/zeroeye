#!/usr/bin/env python3
"""Tests for tools/config_generator.py — config generation, recursive merge, and sensitive masking."""

import sys
from pathlib import Path

# Ensure tools/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config_generator import (
    generate_config,
    merge_config,
    mask_sensitive,
    to_yaml,
    to_json,
    to_toml,
    to_dotenv,
    to_k8s_configmap,
    DEFAULT_CONFIG,
    ENV_OVERRIDES,
    SENSITIVE_KEYS,
)


# ── generate_config() tests ──

def test_generate_config_development():
    """Development environment applies debug + log_level + jwt_expiry overrides."""
    cfg = generate_config("development")
    assert cfg["app"]["environment"] == "development"
    assert cfg["app"]["debug"] is True
    assert cfg["app"]["log_level"] == "debug"
    assert cfg["database"]["name"] == "tent_dev"
    assert cfg["auth"]["jwt_expiry_minutes"] == 1440
    # Unchanged defaults
    assert cfg["server"]["port"] == 8080


def test_generate_config_staging():
    """Staging environment applies info-level logging + larger DB pool."""
    cfg = generate_config("staging")
    assert cfg["app"]["environment"] == "staging"
    assert cfg["app"]["log_level"] == "info"
    assert cfg["app"]["debug"] is True
    assert cfg["database"]["name"] == "tent_staging"
    assert cfg["database"]["pool_max"] == 20
    assert cfg["monitoring"]["tracing_sample_rate"] == 0.5


def test_generate_config_production():
    """Production environment disables debug, enables MFA, sets pool sizes."""
    cfg = generate_config("production")
    assert cfg["app"]["environment"] == "production"
    assert cfg["app"]["debug"] is False
    assert cfg["app"]["log_level"] == "info"
    assert cfg["database"]["pool_max"] == 50
    assert cfg["database"]["pool_min"] == 10
    assert cfg["auth"]["mfa_required"] is True
    assert cfg["features"]["margin_trading"] is True


def test_generate_config_custom_overrides():
    """Custom overrides dict is merged on top of env overrides."""
    custom = {"server": {"port": 9999}, "app": {"debug": False}}
    cfg = generate_config("development", overrides=custom)
    assert cfg["server"]["port"] == 9999
    assert cfg["app"]["debug"] is False
    # Nested from env override still applied
    assert cfg["database"]["name"] == "tent_dev"


# ── merge_config() recursive nesting tests ──

def test_merge_preserves_nested_keys():
    """Recursive merge keeps sibling keys that are not in the override."""
    base = {"a": {"x": 1, "y": 2}, "b": 3}
    override = {"a": {"x": 99}}
    result = merge_config(base, override)
    assert result["a"]["x"] == 99       # Overridden
    assert result["a"]["y"] == 2        # Preserved
    assert result["b"] == 3             # Unchanged sibling


def test_merge_deeply_nested():
    """Deeply nested overrides are merged without replacing entire subtrees."""
    base = {"app": {"db": {"host": "localhost", "port": 5432}, "cache": True}}
    override = {"app": {"db": {"port": 9999}}}
    result = merge_config(base, override)
    assert result["app"]["db"]["host"] == "localhost"
    assert result["app"]["db"]["port"] == 9999
    assert result["app"]["cache"] is True


def test_merge_adds_new_top_level_keys():
    """New keys in override are added to result."""
    base = {"a": 1}
    override = {"b": 2}
    result = merge_config(base, override)
    assert result["a"] == 1
    assert result["b"] == 2


def test_merge_overwrites_scalar_with_scalar():
    """A scalar value is replaced, not merged."""
    base = {"x": 42}
    override = {"x": 99}
    result = merge_config(base, override)
    assert result["x"] == 99


# ── mask_sensitive() tests ──

def test_mask_sensitive_redacts_database_password():
    """Database password is redacted in nested config."""
    cfg = generate_config("production")
    cfg["database"]["password"] = "super-secret-db"
    masked = mask_sensitive(cfg)
    assert masked["database"]["password"] == "***REDACTED***"


def test_mask_sensitive_redacts_redis_password():
    """Redis password is redacted."""
    cfg = generate_config("staging")
    cfg["redis"]["password"] = "redis-pass-123"
    masked = mask_sensitive(cfg)
    assert masked["redis"]["password"] == "***REDACTED***"


def test_mask_sensitive_redacts_jwt_secret():
    """JWT secret is redacted — no duplicates left after fix."""
    cfg = generate_config("development")
    cfg["auth"]["jwt_secret"] = "my-jwt-secret-token"
    masked = mask_sensitive(cfg)
    assert masked["auth"]["jwt_secret"] == "***REDACTED***"


def test_mask_sensitive_leaves_non_sensitive_keys():
    """Non-sensitive keys are untouched."""
    cfg = generate_config("production")
    masked = mask_sensitive(cfg)
    assert masked["app"]["name"] == "tent-of-trials"
    assert masked["server"]["port"] == 8080
    assert masked["database"]["host"] == "localhost"  # host is not sensitive


def test_mask_sensitive_nested_redis():
    """Nested redis config has password redacted but host preserved."""
    cfg = {"redis": {"host": "redis.example.com", "port": 6379, "password": "p@ss!"}}
    masked = mask_sensitive(cfg)
    assert masked["redis"]["password"] == "***REDACTED***"
    assert masked["redis"]["host"] == "redis.example.com"


# ── SENSITIVE_KEYS deduplication ──

def test_sensitive_keys_no_duplicates():
    """SENSITIVE_KEYS contains no duplicate entries after fix."""
    assert len(SENSITIVE_KEYS) == len(set(SENSITIVE_KEYS)), \
        f"Duplicates found: {SENSITIVE_KEYS}"
    assert SENSITIVE_KEYS == ["database.password", "redis.password", "auth.jwt_secret"]


# ── Output format smoke tests ──

def test_output_formats_do_not_crash():
    """All five output formats produce non-empty strings."""
    cfg = generate_config("staging")
    for fn, name in [(to_yaml, "yaml"), (to_json, "json"), (to_toml, "toml"),
                      (to_dotenv, "dotenv"), (to_k8s_configmap, "k8s")]:
        out = fn(cfg)
        assert out and len(out) > 0, f"{name} output is empty"
        # Check it contains key strings
        assert "tent" in out.lower() or "tent-of-trials" in out, \
            f"{name} output missing expected app name"


if __name__ == "__main__":
    import traceback
    tests = [f for name, f in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for test_fn in tests:
        try:
            test_fn()
            print(f"  PASS  {test_fn.__name__}")
        except Exception:
            failed += 1
            print(f"  FAIL  {test_fn.__name__}")
            traceback.print_exc()
    print(f"\n{'ALL PASSED' if failed == 0 else f'{failed} FAILED'} ({len(tests)} tests)")
    sys.exit(failed)
