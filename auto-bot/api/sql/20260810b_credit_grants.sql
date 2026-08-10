-- 20260810b_credit_grants.sql
--
-- Applies AFTER 20260810_usage_limits.sql (which is already live). That file
-- must not be edited now that it has been applied; this adds the one function
-- the credit-pack purchase flow needs.
--
-- grant_units credits a completed one-time Stripe purchase to a user's
-- non-expiring balance. See docs/DESIGN_scrub-usage-limits.md §7.
--
-- Re-runnable: CREATE OR REPLACE only, no schema changes. The ledger's
-- existing source/reason CHECK constraints already permit 'purchase' /
-- 'pack_purchase', and usage_ledger_stripe_event_uniq already exists.

BEGIN;

CREATE OR REPLACE FUNCTION grant_units(
  p_email             text,
  p_feature           text,
  p_units             integer,
  p_pack_id           text,
  p_stripe_event_id   text,
  p_stripe_session_id text
) RETURNS jsonb
LANGUAGE plpgsql
AS $fn$
DECLARE
  v_user        users%ROWTYPE;
  v_new_balance integer;
BEGIN
  IF p_units IS NULL OR p_units <= 0 THEN
    RAISE EXCEPTION 'grant_units: p_units must be positive, got %', p_units;
  END IF;

  SELECT * INTO v_user FROM users WHERE email = p_email FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('granted', false, 'block_reason', 'user_not_found');
  END IF;

  -- Stripe retries aggressively, and Render cold starts make a timed-out
  -- delivery a when-not-if. Replaying an event must be a no-op, not a second
  -- grant.
  IF p_stripe_event_id IS NOT NULL AND EXISTS (
       SELECT 1 FROM usage_ledger WHERE stripe_event_id = p_stripe_event_id
     ) THEN
    RETURN jsonb_build_object(
      'granted', false,
      'block_reason', 'already_granted',
      'credits_balance', v_user.scrub_credits_balance
    );
  END IF;

  UPDATE users
     SET scrub_credits_balance = scrub_credits_balance + p_units
   WHERE id = v_user.id
  RETURNING scrub_credits_balance INTO v_new_balance;

  INSERT INTO usage_ledger (user_id, feature, source, units_delta, reason,
                            credits_balance_after, pack_id,
                            stripe_event_id, stripe_session_id)
  VALUES (v_user.id, p_feature, 'purchase', p_units, 'pack_purchase',
          v_new_balance, p_pack_id, p_stripe_event_id, p_stripe_session_id);

  RETURN jsonb_build_object(
    'granted', true,
    'units', p_units,
    'credits_balance', v_new_balance,
    'pack_id', p_pack_id
  );

EXCEPTION
  -- Belt and braces behind the row lock: if two deliveries of one event ever
  -- raced past the EXISTS check, the unique index is the real guard. Raising
  -- here would make Stripe retry forever, so absorb it. The subtransaction
  -- rolls the balance update back with the failed insert.
  WHEN unique_violation THEN
    RETURN jsonb_build_object('granted', false, 'block_reason', 'already_granted');
END;
$fn$;

COMMIT;
