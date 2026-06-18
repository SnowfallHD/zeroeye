#!/usr/bin/env python3
"""
Unit tests for tools/config_generator.py
"""

import unittest
import sys
import os

# Ensure the tools directory is on the path so we can import config_generator
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tools.config_generator import (
    generate_config,
    merge_config,
    mask_sensitive,
    validate_config,
    SENSITIVE_KEYS,
)


class TestGenerateConfig(unittest.TestCase):

    def test_substitution(self):
        template = {'host': '${DB_HOST}', 'port': 5432}
        env = {'DB_HOST': 'localhost'}
        result = generate_config(template, env)
        self.assertEqual(result, {'host': 'localhost', 'port': 5432})

    def test_missing_env_var_leaves_placeholder(self):
        template = {'key': '${MISSING_VAR}'}
        result = generate_config(template, {})
        self.assertEqual(result, {'key': '${MISSING_VAR}'})

    def test_nested_template(self):
        template = {'database': {'host': '${DB_HOST}', 'port': 3306}}
        env = {'DB_HOST': '10.0.0.1'}
        result = generate_config(template, env)
        self.assertEqual(result, {'database': {'host': '10.0.0.1', 'port': 3306}})

    def test_non_string_value_unchanged(self):
        template = {'max_connections': 100, 'debug': True}
        result = generate_config(template, {})
        self.assertEqual(result, template)


class TestMergeConfig(unittest.TestCase):

    def test_override_top_level(self):
        base = {'a': 1, 'b': 2}
        override = {'b': 3}
        merged = merge_config(base, override)
        self.assertEqual(merged, {'a': 1, 'b': 3})

    def test_recursive_merge(self):
        base = {'db': {'host': 'old', 'port': 5432}}
        override = {'db': {'host': 'new'}}
        merged = merge_config(base, override)
        self.assertEqual(merged, {'db': {'host': 'new', 'port': 5432}})

    def test_new_key_added(self):
        base = {'a': 1}
        override = {'b': 2}
        merged = merge_config(base, override)
        self.assertEqual(merged, {'a': 1, 'b': 2})

    def test_empty_override(self):
        base = {'a': 1}
        merged = merge_config(base, {})
        self.assertEqual(merged, {'a': 1})


class TestMaskSensitive(unittest.TestCase):

    def test_mask_simple_key(self):
        config = {'auth.jwt_secret': 'secret123', 'name': 'public'}
        masked = mask_sensitive(config)
        self.assertEqual(masked['auth.jwt_secret'], '****')
        self.assertEqual(masked['name'], 'public')

    def test_mask_nested_key(self):
        config = {'auth': {'jwt_secret': 'secret', 'public': 'info'}}
        masked = mask_sensitive(config)
        self.assertEqual(masked['auth']['jwt_secret'], '****')
        self.assertEqual(masked['auth']['public'], 'info')

    def test_no_keys_masked_when_not_present(self):
        config = {'safe': 'value'}
        masked = mask_sensitive(config)
        self.assertEqual(masked, config)

    def test_custom_keys_set(self):
        config = {'my_key': 'secret'}
        masked = mask_sensitive(config, keys={'my_key'})
        self.assertEqual(masked['my_key'], '****')


class TestValidateConfig(unittest.TestCase):

    def test_valid_config(self):
        config = {'host': 'localhost', 'port': 8080}
        errors = validate_config(config, required_keys=['host'])
        self.assertEqual(errors, [])

    def test_missing_required_key(self):
        config = {'port': 8080}
        errors = validate_config(config, required_keys=['host'])
        self.assertIn('Missing required key: host', errors)

    def test_empty_required_value(self):
        config = {'host': '', 'port': 8080}
        errors = validate_config(config, required_keys=['host'])
        self.assertIn('Required key "host" is empty or None', errors)

    def test_config_not_dict(self):
        errors = validate_config('not a dict', required_keys=[])
        self.assertIn('Configuration must be a dictionary', errors)

    def test_no_required_keys(self):
        config = {'anything': 1}
        errors = validate_config(config)
        self.assertEqual(errors, [])


class TestSensitiveKeysDeduplicated(unittest.TestCase):

    def test_no_duplicates_in_sensitive_keys(self):
        self.assertEqual(len(SENSITIVE_KEYS), len(set(SENSITIVE_KEYS)))


if __name__ == '__main__':
    unittest.main()
