-- 20260811_rename_free_tier_to_no_tier.sql
--
-- Renames the tier value meaning "no active paid subscription" from 'free' to
-- 'no_tier'. There is no free tier (docs/DESIGN_scrub-usage-limits.md §9.3),
-- so 'free' named an entitlement that does not exist.
--
-- Re-runnable: every statement is idempotent by construction. The UPDATEs match
-- nothing on a second pass, and SET DEFAULT is unconditional. That matters
-- operationally — this is meant to be re-applied as a sweep after the API
-- deploy, to catch anything the old code wrote in the interim.
--
-- Ordering is safe in either direction. Every tier gate is a positive allowlist
-- check (usage_config.tier_allowance returns None for any tier absent from the
-- config's `tiers` map), so 'free' and 'no_tier' both resolve to "no
-- entitlement". A row still saying 'free' is correctly blocked, not wrongly
-- granted; the rename is behaviourally inert.

BEGIN;

-- ── 1. Existing rows ────────────────────────────────────────────────────────

UPDATE users SET tier = 'no_tier' WHERE tier = 'free';

-- ── 2. The column default ───────────────────────────────────────────────────
--
-- This is the one that grep cannot find: the default lives in the schema, not
-- the repo. Migrating the rows without it would let the old string back in the
-- moment any INSERT omits `tier`. /auth/register passes it explicitly today, so
-- nothing currently reaches the default — which is exactly why it would rot
-- unnoticed until some future insert path or a manual admin row re-split the
-- data.

ALTER TABLE users ALTER COLUMN tier SET DEFAULT 'no_tier';

-- ── 3. Historical snapshots ─────────────────────────────────────────────────
--
-- usage_periods.tier_snapshot records the tier a billing period opened under.
-- Rewriting an audit column deserves a second look, but this is a rename of one
-- concept rather than a change of fact, and leaving it split would mean
-- querying period history under two vocabularies. Zero rows at time of writing,
-- so this is a no-op today and a guard for later.

UPDATE usage_periods SET tier_snapshot = 'no_tier' WHERE tier_snapshot = 'free';

-- Deliberately NOT adding a CHECK constraint barring 'free'. During the deploy
-- window the old webhook code can still write it on customer.subscription
-- .deleted; a CHECK would turn that harmless, still-blocked write into a
-- webhook 500 and a Stripe retry storm. The re-runnable sweep above is the
-- safer way to converge.

COMMIT;
