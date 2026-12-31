-- The additive change does not require a parent-table rebuild.
ALTER TABLE customer ADD COLUMN preferred_language TEXT NOT NULL DEFAULT 'ka';
