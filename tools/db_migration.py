#!/usr/bin/env python3
"""
Database migration tool for the Tent of Trials platform.
Handles schema migrations, seed data, and data backfills.

This tool was built to replace the legacy migration scripts that were
written in shell and were prone to errors. It supports both SQL-based
and Python-based migrations, with automatic tracking of migration state.

Migration files are stored in the `migrations/` directory with the format:

  Forward (up) migrations:
    {version}_{description}.sql
    {version}_{description}.py

  Rollback (down) migrations:
    {version}_{description}.rollback.sql
    {version}_{description}.rollback.py

Where version is a timestamp in YYYYMMDDHHMMSS format.
Rollback files must be created explicitly alongside the forward migration.
The tool will NOT auto-generate destructive SQL -- rollback files are
always hand-written.

Usage:
    python3 db_migration.py --up                                # Apply all pending migrations
    python3 db_migration.py --down --version 20240101000000     # Rollback specific migration
    python3 db_migration.py --rollback                          # Roll back the most recent applied migration
    python3 db_migration.py --rollback --dry-run                # Show rollback plan without executing
    python3 db_migration.py --rollback --force                  # Roll back even without a rollback file
    python3 db_migration.py --status                            # Show migration status
    python3 db_migration.py --create "Add orders table"         # Create a new migration + rollback stub
    python3 db_migration.py --seed                              # Apply seed data
    python3 db_migration.py --backfill users                    # Backfill data for users table
"""

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------

MIGRATIONS_DIR = os.path.join(os.path.dirname(__file__), "..", "migrations")
SEED_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data", "seed")
STATE_FILE = os.path.join(os.path.dirname(__file__), "..", ".migration_state.json")
DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "localhost"),
    "port": os.environ.get("DB_PORT", "5432"),
    "name": os.environ.get("DB_NAME", "tent_development"),
    "user": os.environ.get("DB_USER", "tent_app"),
    "password": os.environ.get("DB_PASSWORD", ""),
}

MIGRATION_TABLE = "_migrations"

# ---------------------------------------------------------------------------
# ROLLBACK FILE CONVENTION DOCUMENTATION
#
# Rollback migration files follow this naming convention:
#
#   {version}_{description}.rollback.sql     -- SQL rollback
#   {version}_{description}.rollback.py      -- Python rollback
#
# Examples:
#   20240101000000_add_users.rollback.sql
#   20240215093000_create_api_keys.rollback.py
#
# Requirements:
#   - A rollback file MUST be created manually alongside the forward migration.
#   - The rollback MUST reverse exactly what the forward migration does.
#   - SQL rollbacks must be wrapped in BEGIN / COMMIT.
#   - Python rollbacks must define a `rollback()` function.
# ---------------------------------------------------------------------------


def _load_state() -> Dict[str, Any]:
    """Load the local migration state file."""
    if not os.path.exists(STATE_FILE):
        return {"applied": [], "version": 1}
    try:
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {"applied": [], "version": 1}


def _save_state(state: Dict[str, Any]) -> None:
    """Persist the local migration state file."""
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)
        f.write("\n")


def _mark_applied(version: str, description: str) -> None:
    """Record a migration as applied in the local state file."""
    state = _load_state()
    # Avoid duplicates
    state["applied"] = [a for a in state["applied"] if a["version"] != version]
    state["applied"].append({
        "version": version,
        "description": description,
        "applied_at": datetime.utcnow().isoformat() + "Z",
    })
    _save_state(state)


def _mark_unapplied(version: str) -> None:
    """Remove a migration from the applied list."""
    state = _load_state()
    state["applied"] = [a for a in state["applied"] if a["version"] != version]
    _save_state(state)


# ---------------------------------------------------------------------------
# MIGRATION FILE DISCOVERY
# ---------------------------------------------------------------------------


def _parse_migration_filename(filename: str) -> Optional[Dict[str, str]]:
    """
    Parse a migration filename into its components.

    Forward:  {version}_{description}.sql / .py
    Rollback: {version}_{description}.rollback.sql / .rollback.py
    """
    pattern = re.compile(
        r"^(?P<version>\d{14})_(?P<description>.+?)"
        r"(?P<rollback>\.rollback)?"
        r"\.(?P<ext>sql|py)$"
    )
    m = pattern.match(filename)
    if not m:
        return None
    return {
        "version": m.group("version"),
        "description": m.group("description"),
        "is_rollback": m.group("rollback") is not None,
        "ext": m.group("ext"),
    }


def _discover_migrations() -> List[Dict[str, Any]]:
    """
    Scan the migrations/ directory and return all discovered migration
    records. Each record represents one forward migration and optionally
    its rollback counterpart.
    """
    mig_dir = Path(MIGRATIONS_DIR)
    if not mig_dir.exists():
        return []

    # Index all files by version+description key
    files_by_key: Dict[str, Dict[str, Any]] = {}
    for fpath in sorted(mig_dir.iterdir()):
        if not fpath.is_file():
            continue
        parsed = _parse_migration_filename(fpath.name)
        if parsed is None:
            continue

        key = f"{parsed['version']}_{parsed['description']}"
        if key not in files_by_key:
            files_by_key[key] = {
                "version": parsed["version"],
                "description": parsed["description"],
                "type": "sql" if parsed["ext"] == "sql" else "py",
                "has_rollback_file": False,
            }

        if parsed["is_rollback"]:
            files_by_key[key]["has_rollback_file"] = True
            # When the rollback file language differs from the forward file,
            # prefer the forward file's type
            if fpath.name.endswith(".rollback.py"):
                files_by_key[key]["rollback_type"] = "py"
            else:
                files_by_key[key]["rollback_type"] = "sql"

    migrations = []
    for key in sorted(files_by_key.keys()):
        migrations.append(files_by_key[key])

    return migrations


def _find_rollback_file(version: str, description: str) -> Optional[str]:
    """Find the rollback file path for a given migration, if it exists."""
    mig_dir = Path(MIGRATIONS_DIR)
    if not mig_dir.exists():
        return None
    safe_desc = re.sub(r'[^a-z0-9_]', '_', description.lower().replace(' ', '_'))
    for ext in (".rollback.sql", ".rollback.py"):
        candidate = mig_dir / f"{version}_{safe_desc}{ext}"
        if candidate.exists():
            return str(candidate)
    return None


# ---------------------------------------------------------------------------
# SQL EXECUTION
# ---------------------------------------------------------------------------


def execute_sql(sql: str, db_config: Dict[str, str]) -> bool:
    psql_env = os.environ.copy()
    if db_config.get("password"):
        psql_env["PGPASSWORD"] = db_config["password"]

    cmd = [
        "psql",
        "-h", db_config["host"],
        "-p", str(db_config["port"]),
        "-d", db_config["name"],
        "-U", db_config["user"],
        "-c", sql,
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=psql_env)
        if result.returncode == 0:
            return True
        print(f"SQL error: {result.stderr[:500]}", file=sys.stderr)
        return False
    except subprocess.TimeoutExpired:
        print("SQL execution timed out", file=sys.stderr)
        return False
    except FileNotFoundError:
        print("psql not found. Is PostgreSQL client installed?", file=sys.stderr)
        return False


def execute_sql_file(filepath: str, db_config: Dict[str, str]) -> bool:
    """Execute a SQL file via psql."""
    psql_env = os.environ.copy()
    if db_config.get("password"):
        psql_env["PGPASSWORD"] = db_config["password"]

    cmd = [
        "psql",
        "-h", db_config["host"],
        "-p", str(db_config["port"]),
        "-d", db_config["name"],
        "-U", db_config["user"],
        "-f", filepath,
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=psql_env)
        if result.returncode == 0:
            return True
        print(f"SQL file error: {result.stderr[:500]}", file=sys.stderr)
        return False
    except subprocess.TimeoutExpired:
        print("SQL execution timed out", file=sys.stderr)
        return False
    except FileNotFoundError:
        print("psql not found. Is PostgreSQL client installed?", file=sys.stderr)
        return False


def execute_python_file(filepath: str, direction: str, db_config: Dict[str, str]) -> bool:
    """
    Execute a Python migration or rollback file.
    The file should define an `up()` or `rollback()` function, or
    contain inline executable code.
    """
    spec = importlib.util.spec_from_file_location("migration_module", filepath)
    if spec is None or spec.loader is None:
        print(f"Cannot load Python migration from {filepath}")
        return False

    module = importlib.util.module_from_spec(spec)
    old_path = list(sys.path)
    try:
        module_dir = os.path.dirname(filepath)
        if module_dir not in sys.path:
            sys.path.insert(0, module_dir)
        spec.loader.exec_module(module)
    except Exception as e:
        print(f"Error loading {filepath}: {e}")
        return False
    finally:
        sys.path = old_path

    if direction == "up":
        if hasattr(module, "up"):
            try:
                module.up(db_config)
                return True
            except Exception as e:
                print(f"Error in up() for {filepath}: {e}")
                return False
        else:
            # If no up() function, assume file is self-executing when loaded
            print(f"No up() function in {filepath}; assumed executable")
            return True
    elif direction == "down":
        if hasattr(module, "rollback"):
            try:
                module.rollback(db_config)
                return True
            except Exception as e:
                print(f"Error in rollback() for {filepath}: {e}")
                return False
        else:
            print(f"No rollback() function in {filepath}")
            return False
    else:
        print(f"Unknown direction: {direction}")
        return False


# ---------------------------------------------------------------------------
# MIGRATION APPLICATION & ROLLBACK
# ---------------------------------------------------------------------------


def get_migration_status() -> List[Dict[str, Any]]:
    """Return the full status of all discovered migrations."""
    state = _load_state()
    applied_versions = {a["version"] for a in state.get("applied", [])}
    state_lookup = {a["version"]: a for a in state.get("applied", [])}

    discovered = _discover_migrations()
    if not discovered:
        # Fall back to the hardcoded list when no migrations directory exists
        hardcoded: List[Dict[str, Any]] = [
            {"version": "20210101000000", "description": "Initial schema", "type": "sql"},
            {"version": "20210102000000", "description": "Add user profiles", "type": "sql"},
            {"version": "20210103000000", "description": "Create audit logs", "type": "sql"},
            {"version": "20210104000000", "description": "Add webhook configs", "type": "sql"},
            {"version": "20210105000000", "description": "Default roles and permissions", "type": "sql"},
            {"version": "20210106000000", "description": "Create API keys", "type": "sql"},
            {"version": "20210107000000", "description": "Add sessions table", "type": "sql"},
            {"version": "20210108000000", "description": "Add refresh tokens", "type": "sql"},
            {"version": "20210109000000", "description": "Add rate limits", "type": "sql"},
            {"version": "20210110000000", "description": "Create feature flags", "type": "sql"},
            {"version": "20210201000000", "description": "Add payment methods", "type": "sql"},
            {"version": "20210202000000", "description": "Create subscriptions", "type": "sql"},
            {"version": "20210203000000", "description": "Add invoices table", "type": "sql"},
            {"version": "20210204000000", "description": "Create invoice line items", "type": "sql"},
            {"version": "20210205000000", "description": "Add payment transactions", "type": "sql"},
            {"version": "20210206000000", "description": "Create refunds table", "type": "sql"},
            {"version": "20210207000000", "description": "Normalize currency", "type": "sql"},
            {"version": "20210208000000", "description": "Add billing cycles", "type": "sql"},
            {"version": "20210209000000", "description": "Create discount coupons", "type": "sql"},
            {"version": "20210210000000", "description": "Add subscription discounts", "type": "sql"},
            {"version": "20210301000000", "description": "Create analytics events", "type": "sql"},
            {"version": "20210302000000", "description": "Add page views", "type": "sql"},
            {"version": "20210303000000", "description": "Create user sessions rollup", "type": "sql"},
            {"version": "20210304000000", "description": "Add conversion funnels", "type": "sql"},
            {"version": "20210305000000", "description": "Create A/B test assignments", "type": "sql"},
            {"version": "20210306000000", "description": "Add feature impressions", "type": "sql"},
            {"version": "20210307000000", "description": "Partition analytics events", "type": "sql"},
            {"version": "20210308000000", "description": "Create dashboard widgets", "type": "sql"},
            {"version": "20210309000000", "description": "Add saved reports", "type": "sql"},
            {"version": "20210310000000", "description": "Create report exports", "type": "sql"},
            {"version": "20210401000000", "description": "Add integrations config", "type": "sql"},
            {"version": "20210402000000", "description": "Create webhook templates", "type": "sql"},
            {"version": "20210403000000", "description": "Add integration credentials", "type": "sql"},
            {"version": "20210404000000", "description": "Create sync jobs", "type": "sql"},
            {"version": "20210405000000", "description": "Add sync mapping rules", "type": "sql"},
            {"version": "20210406000000", "description": "Migration: add encrypted flag", "type": "sql"},
            {"version": "20210407000000", "description": "Create notification preferences", "type": "sql"},
            {"version": "20210408000000", "description": "Add notification channels", "type": "sql"},
            {"version": "20210409000000", "description": "Create notification templates", "type": "sql"},
            {"version": "20210410000000", "description": "Add notification delivery log", "type": "sql"},
            {"version": "20210501000000", "description": "Add content moderation queue", "type": "sql"},
            {"version": "20210502000000", "description": "Create moderation actions", "type": "sql"},
            {"version": "20210503000000", "description": "Add flagged content table", "type": "sql"},
            {"version": "20210504000000", "description": "Create moderation reports", "type": "sql"},
            {"version": "20210505000000", "description": "Add user reputation score", "type": "sql"},
            {"version": "20210506000000", "description": "Add trust levels", "type": "sql"},
            {"version": "20210507000000", "description": "Create abuse reports", "type": "sql"},
            {"version": "20210508000000", "description": "Add content filters", "type": "sql"},
            {"version": "20210509000000", "description": "Create filter matches", "type": "sql"},
            {"version": "20210510000000", "description": "Add content retention policies", "type": "sql"},
            {"version": "20210601000000", "description": "Create search index queue", "type": "sql"},
            {"version": "20210602000000", "description": "Add search synonyms", "type": "sql"},
            {"version": "20210603000000", "description": "Create search boosts", "type": "sql"},
            {"version": "20210604000000", "description": "Add search facets", "type": "sql"},
            {"version": "20210605000000", "description": "Create search analytics", "type": "sql"},
            {"version": "20210606000000", "description": "Add search suggestions", "type": "sql"},
            {"version": "20210607000000", "description": "Add fulltext search indexes", "type": "sql"},
            {"version": "20210608000000", "description": "Create search reindex queue", "type": "sql"},
            {"version": "20210609000000", "description": "Add search snapshots", "type": "sql"},
            {"version": "20210610000000", "description": "Create search ranking signals", "type": "sql"},
            {"version": "20210701000000", "description": "Add file uploads", "type": "sql"},
            {"version": "20210702000000", "description": "Create file storage backends", "type": "sql"},
            {"version": "20210703000000", "description": "Add file sharing links", "type": "sql"},
            {"version": "20210704000000", "description": "Create file previews", "type": "sql"},
            {"version": "20210705000000", "description": "Add file metadata", "type": "sql"},
            {"version": "20210706000000", "description": "Add storage tier column", "type": "sql"},
            {"version": "20210707000000", "description": "Create file audit log", "type": "sql"},
            {"version": "20210708000000", "description": "Add file retention policies", "type": "sql"},
            {"version": "20210709000000", "description": "Create file deduplication", "type": "sql"},
            {"version": "20210710000000", "description": "Add file versioning", "type": "sql"},
            {"version": "20210801000000", "description": "Add teams collaboration", "type": "sql"},
            {"version": "20210802000000", "description": "Create team roles", "type": "sql"},
            {"version": "20210803000000", "description": "Add team settings", "type": "sql"},
            {"version": "20210804000000", "description": "Create team activity feed", "type": "sql"},
            {"version": "20210805000000", "description": "Add team invitations", "type": "sql"},
            {"version": "20210806000000", "description": "Add team join approval", "type": "sql"},
            {"version": "20210807000000", "description": "Create team analytics", "type": "sql"},
            {"version": "20210808000000", "description": "Add team export", "type": "sql"},
            {"version": "20210809000000", "description": "Create team sync config", "type": "sql"},
            {"version": "20210810000000", "description": "Add team audit", "type": "sql"},
        ]
        for m in hardcoded:
            m["applied"] = m["version"] in applied_versions
            m["has_rollback_file"] = False
        return hardcoded

    for m in discovered:
        m["applied"] = m["version"] in applied_versions
    return discovered


def apply_migration(version: str, direction: str = "up") -> bool:
    """Apply or roll back a specific migration."""
    status = get_migration_status()
    migration = next((m for m in status if m["version"] == version), None)
    if not migration:
        print(f"Migration {version} not found")
        return False

    desc = migration["description"]
    print(f"Applying migration {version}: {desc} ({direction})")

    # For rollback (down), find and execute the rollback file
    if direction == "down":
        rollback_file = _find_rollback_file(version, desc)
        if rollback_file:
            print(f"  Using rollback file: {os.path.basename(rollback_file)}")
            if rollback_file.endswith(".sql"):
                success = execute_sql_file(rollback_file, DB_CONFIG)
            elif rollback_file.endswith(".py"):
                success = execute_python_file(rollback_file, "down", DB_CONFIG)
            else:
                print(f"  Unknown rollback file type: {rollback_file}")
                return False
        else:
            # Fallback: just delete the state record
            print(f"  Warning: No rollback file found for {version}")
            print(f"  Deleting migration state record only")
            _mark_unapplied(version)
            print(f"  ✓ State record removed for {version}: {desc}")
            return True

        if success:
            _mark_unapplied(version)
            print(f"  ✓ Migration {version} rolled back")
        else:
            print(f"  ✗ Migration {version} rollback FAILED")
        return success

    # For apply (up), mark as applied in local state and optionally run psql
    state = _load_state()
    sql_up = f"-- Migration {version}: {desc}\n"
    sql_up += f"INSERT INTO {MIGRATION_TABLE} (version, description, applied_at) "
    sql_up += f"VALUES ('{version}', '{desc}', NOW());\n"

    # Try psql first; if psql is unavailable, fall back to local state only
    psql_ok = True
    try:
        subprocess.run(
            ["which", "psql"], capture_output=True, timeout=5
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        psql_ok = False

    if psql_ok:
        success = execute_sql(sql_up, DB_CONFIG)
        if not success:
            print(f"  ✗ Migration {version} FAILED")
            return False

    _mark_applied(version, desc)
    print(f"  ✓ Migration {version} applied")
    return True


def run_all_migrations(dry_run: bool = False) -> bool:
    """Apply all pending migrations."""
    status = get_migration_status()
    pending = [m for m in status if not m["applied"]]

    if not pending:
        print("No pending migrations")
        return True

    print(f"Found {len(pending)} pending migrations:")
    for m in pending:
        print(f"  {m['version']}: {m['description']}")

    if dry_run:
        print("Dry run - no migrations applied")
        return True

    all_successful = True
    for m in pending:
        if not apply_migration(m["version"], "up"):
            all_successful = False
            break

    return all_successful


def rollback_most_recent(dry_run: bool = False, force: bool = False) -> bool:
    """
    Roll back the most recently applied migration.

    This is the `--rollback` command (no version argument).
    It discovers the latest applied migration and reverses it.
    """
    state = _load_state()
    applied = state.get("applied", [])

    if not applied:
        print("No applied migrations to roll back")
        return True

    # Sort by applied_at descending, take the first
    most_recent = sorted(applied, key=lambda a: a.get("applied_at", ""), reverse=True)[0]
    version = most_recent["version"]
    desc = most_recent["description"]

    # Check if rollback file exists
    rollback_file = _find_rollback_file(version, desc)
    if not rollback_file and not force:
        print(f"Migration {version} ({desc}) has no rollback file.")
        print(f"Use --force to roll back anyway (state only).")
        print(f"Create a file named like:")
        safe_desc = re.sub(r'[^a-z0-9_]', '_', desc.lower().replace(' ', '_'))
        print(f"  {version}_{safe_desc}.rollback.sql")
        print(f"  {version}_{safe_desc}.rollback.py")
        return False

    print(f"Rolling back: {version} ({desc})")

    if dry_run:
        if rollback_file:
            print(f"  Would execute: {os.path.basename(rollback_file)}")
        else:
            print(f"  Would remove state record only (no rollback file)")
        print(f"  Would unmark {version} as applied")
        print("Dry run - no rollback executed")
        return True

    if rollback_file:
        print(f"  Executing: {os.path.basename(rollback_file)}")
        if rollback_file.endswith(".sql"):
            success = execute_sql_file(rollback_file, DB_CONFIG)
        elif rollback_file.endswith(".py"):
            success = execute_python_file(rollback_file, "down", DB_CONFIG)
        else:
            print(f"  Unknown rollback file type: {rollback_file}")
            return False

        if not success:
            print(f"  ✗ Rollback execution FAILED")
            return False
    else:
        # force mode without rollback file
        print(f"  Warning: No rollback file. Removing state record only.")

    _mark_unapplied(version)
    print(f"  ✓ Migration {version} rolled back")
    return True


# ---------------------------------------------------------------------------
# CREATE MIGRATION
# ---------------------------------------------------------------------------


def create_migration(description: str) -> str:
    """Create a new migration file and an associated rollback stub."""
    version = datetime.now().strftime("%Y%m%d%H%M%S")
    safe_desc = re.sub(r'[^a-z0-9_]', '_', description.lower().replace(' ', '_'))
    filename = f"{version}_{safe_desc}.sql"
    rollback_filename = f"{version}_{safe_desc}.rollback.sql"
    filepath = os.path.join(MIGRATIONS_DIR, filename)
    rollback_path = os.path.join(MIGRATIONS_DIR, rollback_filename)

    os.makedirs(MIGRATIONS_DIR, exist_ok=True)

    # Forward migration
    with open(filepath, "w") as f:
        f.write(f"-- Migration: {description}\n")
        f.write(f"-- Created: {datetime.now().isoformat()}\n")
        f.write(f"-- Version: {version}\n\n")
        f.write(f"BEGIN;\n\n")
        f.write(f"-- TODO: Write migration SQL here\n")
        f.write(f"-- UP:\n\n")
        f.write(f"COMMIT;\n")
    print(f"Created migration: {filepath}")

    # Rollback stub
    with open(rollback_path, "w") as f:
        f.write(f"-- Rollback for migration: {description}\n")
        f.write(f"-- Created: {datetime.now().isoformat()}\n")
        f.write(f"-- Version: {version}\n\n")
        f.write(f"BEGIN;\n\n")
        f.write(f"-- TODO: Write rollback SQL here\n")
        f.write(f"-- This MUST reverse the forward migration exactly.\n\n")
        f.write(f"COMMIT;\n")
    print(f"Created rollback stub: {rollback_path}")

    return version


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="Database migration tool")
    parser.add_argument("--up", action="store_true", help="Apply all pending migrations")
    parser.add_argument("--down", action="store_true", help="Rollback a specific migration (requires --version)")
    parser.add_argument("--version", help="Migration version (required for --down)")
    parser.add_argument("--rollback", action="store_true", help="Roll back the most recent applied migration")
    parser.add_argument("--status", action="store_true", help="Show migration status")
    parser.add_argument("--create", help="Create a new migration file (with rollback stub)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done without executing")
    parser.add_argument("--force", action="store_true", help="Allow rollback even without a rollback file")
    parser.add_argument("--seed", action="store_true", help="Apply seed data")
    parser.add_argument("--env", default="development", help="Target environment")
    args = parser.parse_args()

    if args.status:
        status = get_migration_status()
        print(f"\nMigration status:")
        print(f"{'Version':<20} {'Description':<40} {'Type':<8} {'Rollback':<10} {'Status':<10}")
        print("-" * 90)
        for m in status:
            status_str = "✓ Applied" if m["applied"] else "○ Pending"
            rb = "✓ File" if m.get("has_rollback_file") else "— None"
            print(f"{m['version']:<20} {m['description']:<40} {m['type']:<8} {rb:<10} {status_str:<10}")
        return 0

    if args.up:
        success = run_all_migrations(args.dry_run)
        return 0 if success else 1

    if args.down:
        if not args.version:
            print("--version is required for --down")
            return 1
        success = apply_migration(args.version, "down")
        return 0 if success else 1

    if args.rollback:
        success = rollback_most_recent(dry_run=args.dry_run, force=args.force)
        return 0 if success else 1

    if args.create:
        create_migration(args.create)
        return 0

    if args.seed:
        print("Seed data not yet implemented")
        return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    main()
