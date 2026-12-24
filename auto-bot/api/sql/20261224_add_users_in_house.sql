-- 20261224_add_users_in_house.sql
--
-- Marks our own accounts. An in_house account passes every paid-plan check
-- without a subscription and can read GET /inhouse/contacts (api/inhouse.py).
--
-- ALREADY APPLIED in production as migration 20261224055736 add_users_in_house.
-- This file is the record of it; do not run it there again. IF NOT EXISTS is
-- the only difference from what ran, so a second run changes nothing.
--
-- Set it by hand in the database only. No endpoint writes it.

ALTER TABLE public.users ADD COLUMN IF NOT EXISTS in_house boolean NOT NULL DEFAULT false;
