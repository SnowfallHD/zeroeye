-- Rollback for: Example add orders table
-- Created: 2024-01-01T00:00:00
-- Version: 20240101000000
-- This reverses the forward migration exactly.

BEGIN;

DROP TABLE IF EXISTS orders CASCADE;

COMMIT;
