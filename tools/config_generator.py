#!/usr/bin/env python3
"""
Config generator – reusable helpers for environment config generation,
recursive merging, and sensitive value masking.
"""

import os
import json
from typing import Any, Dict, List, Set

# ── Sensitive keys ──────────────────────────────────────────────────────
# Keys whose values should be masked in logs / diagnostics.
# Sorted and deduplicated to avoid repeated entries.
SENSITIVE_KEYS: List[str] = sorted({
    'api.key',
    'auth.jwt_secret',
    'db.password',
})


# ── Public helpers ──────────────────────────────────────────────────────

def generate_config(template: Dict[str, Any], env: Dict[str, str]) -> Dict[str, Any]:
    """
    Generate a configuration dict by substituting environment variables
    into a template.  Template values of the form ``${VAR_NAME}`` are
    replaced with the corresponding value from *env* (or left unchanged
    if the variable is not set).
    """
    result: Dict[str, Any] = {}
    for key, value in template.items():
        if isinstance(value, str) and value.startswith('${') and value.endswith('}'):
            var_name = value[2:-1]
            result[key] = env.get(var_name, value)
        elif isinstance(value, dict):
            result[key] = generate_config(value, env)
        else:
            result[key] = value
    return result


def merge_config(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """
    Recursively merge two configuration dictionaries.  The *override*
    values take precedence over the *base* values.  Nested dictionaries
    are merged recursively.
    """
    merged = base.copy()
    for key, value in override.items():
        if (key in merged
                and isinstance(merged[key], dict)
                and isinstance(value, dict)):
            merged[key] = merge_config(merged[key], value)
        else:
            merged[key] = value
    return merged


def mask_sensitive(config: Dict[str, Any], keys: Set[str] = None) -> Dict[str, Any]:
    """
    Return a shallow copy of *config* where any value whose key (dot-separated
    path) appears in *keys* is replaced with ``'****'``.  If *keys* is None,
    the module‐level `SENSITIVE_KEYS` is used.
    """
    if keys is None:
        keys = set(SENSITIVE_KEYS)
    masked: Dict[str, Any] = {}
    for key, value in config.items():
        if key in keys:
            masked[key] = '****'
        elif isinstance(value, dict):
            # Recurse with the full key path for nested children
            nested_keys = {k[len(key)+1:] for k in keys if k.startswith(key + '.')}
            masked[key] = mask_sensitive(value, nested_keys)
        else:
            masked[key] = value
    return masked


def validate_config(config: Dict[str, Any], required_keys: List[str] = None) -> List[str]:
    """
    Validate a configuration dictionary.  Returns a list of error messages
    (empty if valid).  Optionally checks that all *required_keys* are present
    and not empty / ``None``.
    """
    errors: List[str] = []
    if not isinstance(config, dict):
        errors.append('Configuration must be a dictionary')
        return errors

    if required_keys:
        for key in required_keys:
            if key not in config:
                errors.append(f'Missing required key: {key}')
            elif config[key] is None or config[key] == '':
                errors.append(f'Required key "{key}" is empty or None')
    return errors
