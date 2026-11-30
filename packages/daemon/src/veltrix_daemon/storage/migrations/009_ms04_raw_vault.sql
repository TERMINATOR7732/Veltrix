-- Migration: 009_ms04_raw_vault.sql
-- Subsystem: Ingestion Raw Artifact Vault Column
-- Milestone: A4 / MS-04

ALTER TABLE billing_imports ADD COLUMN raw_object_key TEXT;
