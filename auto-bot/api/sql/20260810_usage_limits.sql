-- 20260810_usage_limits.sql
--
-- Scrub usage limiting: per-tier monthly allowance + non-expiring purchased
-- credits. See docs/DESIGN_scrub-usage-limits.md §3 (data model) and §5
-- (check/decrement logic).
--
-- Additive and re-runnable: every object is guarded, so applying this twice is
-- a no-op. It does not modify or drop anything that exists today.
--
-- Assumes `users.id` is uuid (the shape documented in CLAUDE.md). If the live
-- table uses a different key type, the two user_id columns below must match it.
--
-- No policy lives in here. Allowance size, period boundaries and whether
-- credits may be spent are all computed in Python and passed in as arguments —
-- the database only enforces atomicity.

BEGIN;

-- ── 1. users: subscription window + credit balance ──────────────────────────

ALTER TABLE users
  ADD COLUMN IF NOT EXISTS stripe_subscription_id text,
  ADD COLUMN IF NOT EXISTS current_period_start   timestamptz,
  ADD COLUMN IF NOT EXISTS current_period_end     timestamptz,
  ADD COLUMN IF NOT EXISTS billing_anchor_day     smallint,
  ADD COLUMN IF NOT EXISTS scrub_credits_balance  integer NOT NULL DEFAULT 0;

COMMENT ON COLUMN users.billing_anchor_day IS
  'Day-of-month the Stripe cycle renews (1-31). Fallback for computing the '
  'period window when the mirrored Stripe fields are missing or stale.';
COMMENT ON COLUMN users.scrub_credits_balance IS
  'Denormalized cache of the credit-sourced rows in usage_ledger. Non-expiring; '
  'never zeroed on cancellation.';

-- ADD CONSTRAINT has no IF NOT EXISTS, so guard on the duplicate.
DO $$ BEGIN
  ALTER TABLE users ADD CONSTRAINT users_billing_anchor_day_range
    CHECK (billing_anchor_day IS NULL OR billing_anchor_day BETWEEN 1 AND 31);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
  ALTER TABLE users ADD CONSTRAINT users_scrub_credits_balance_nonneg
    CHECK (scrub_credits_balance >= 0);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- ── 2. usage_periods: one row per user per feature per billing period ───────
--
-- Stores units *used*, not remaining, so changing a tier's allowance in config
-- takes effect immediately for the open period without a data migration.
-- Rollover is a lazy upsert on the unique constraint — no cron, no scheduled
-- reset; the row simply does not exist until the period's first consume.

CREATE TABLE IF NOT EXISTS usage_periods (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id            uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  feature            text NOT NULL,
  period_start       timestamptz NOT NULL,
  period_end         timestamptz NOT NULL,
  units_used         integer NOT NULL DEFAULT 0 CHECK (units_used >= 0),
  allowance_snapshot integer,
  tier_snapshot      text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  -- The concurrency guard: three in-flight scrubs racing across a period
  -- boundary create one row, not three.
  CONSTRAINT usage_periods_unique_window UNIQUE (user_id, feature, period_start)
);

CREATE INDEX IF NOT EXISTS usage_periods_lookup_idx
  ON usage_periods (user_id, feature, period_start DESC);

-- ── 3. usage_ledger: append-only audit of both balances ─────────────────────

CREATE TABLE IF NOT EXISTS usage_ledger (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  feature               text NOT NULL,
  source                text NOT NULL
                          CHECK (source IN ('allowance','credits','purchase','grant','adjustment')),
  units_delta           integer NOT NULL,   -- negative = consumed, positive = granted/refunded
  reason                text NOT NULL
                          CHECK (reason IN ('consume','refund_error','refund_no_watermark',
                                            'pack_purchase','manual')),
  credits_balance_after integer,            -- null for allowance-sourced rows
  pack_id               text,
  stripe_event_id       text,
  stripe_session_id     text,
  request_id            text,
  -- The decision returned to the caller, stored verbatim so an idempotent
  -- retry replays the original answer rather than re-deriving one against
  -- state that has since moved.
  decision              jsonb,
  created_at            timestamptz NOT NULL DEFAULT now()
);

-- Webhook idempotency: a Stripe retry of the same event is a no-op insert.
CREATE UNIQUE INDEX IF NOT EXISTS usage_ledger_stripe_event_uniq
  ON usage_ledger (stripe_event_id) WHERE stripe_event_id IS NOT NULL;

-- Client-retry idempotency. Scoped by reason (not just user_id + request_id)
-- because a refund necessarily reuses the request_id of the consume it
-- reverses; a bare unique pair would make refunding impossible.
CREATE UNIQUE INDEX IF NOT EXISTS usage_ledger_request_uniq
  ON usage_ledger (user_id, request_id, reason) WHERE request_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS usage_ledger_user_created_idx
  ON usage_ledger (user_id, created_at DESC);

-- ── 4. consume_units ────────────────────────────────────────────────────────
--
-- One round trip, one transaction. PostgREST cannot do a read-then-conditional
-- -write atomically, and the extension fires SCRUB_CONCURRENCY_LIMIT (3)
-- scrubs at once, so a naive select-then-update lets a user with one unit left
-- run three scrubs. The FOR UPDATE on the user row is what prevents that.

CREATE OR REPLACE FUNCTION consume_units(
  p_email         text,
  p_feature       text,
  p_units         integer,
  p_allowance     integer,
  p_period_start  timestamptz,
  p_period_end    timestamptz,
  p_allow_credits boolean,
  p_request_id    text
) RETURNS jsonb
LANGUAGE plpgsql
AS $fn$
DECLARE
  v_user        users%ROWTYPE;
  v_period      usage_periods%ROWTYPE;
  v_prior       jsonb;
  v_decision    jsonb;
  v_new_balance integer;
BEGIN
  IF p_units IS NULL OR p_units <= 0 THEN
    RAISE EXCEPTION 'consume_units: p_units must be positive, got %', p_units;
  END IF;

  -- 1. Serialize this user's concurrent scrubs. Every branch below runs while
  --    holding this lock; it is released on commit.
  SELECT * INTO v_user FROM users WHERE email = p_email FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('granted', false, 'block_reason', 'user_not_found');
  END IF;

  -- 2. Idempotent retry: replay the original decision, do not charge again.
  IF p_request_id IS NOT NULL THEN
    SELECT decision INTO v_prior
      FROM usage_ledger
     WHERE user_id = v_user.id
       AND request_id = p_request_id
       AND reason = 'consume'
     LIMIT 1;
    IF FOUND THEN
      RETURN COALESCE(v_prior, '{}'::jsonb) || jsonb_build_object('replayed', true);
    END IF;
  END IF;

  -- 3. Lazy period rollover. DO UPDATE (not DO NOTHING) so RETURNING yields the
  --    existing row on conflict.
  INSERT INTO usage_periods (user_id, feature, period_start, period_end,
                             allowance_snapshot, tier_snapshot)
  VALUES (v_user.id, p_feature, p_period_start, p_period_end,
          p_allowance, v_user.tier)
  ON CONFLICT (user_id, feature, period_start)
    DO UPDATE SET updated_at = now()
  RETURNING * INTO v_period;

  -- 4. Allowance first.
  IF v_period.units_used + p_units <= COALESCE(p_allowance, 0) THEN
    UPDATE usage_periods
       SET units_used = units_used + p_units,
           updated_at = now()
     WHERE id = v_period.id
    RETURNING * INTO v_period;

    v_decision := jsonb_build_object(
      'granted',             true,
      'source',              'allowance',
      'charged',             p_units,
      'allowance_limit',     COALESCE(p_allowance, 0),
      'allowance_used',      v_period.units_used,
      'allowance_remaining', GREATEST(COALESCE(p_allowance, 0) - v_period.units_used, 0),
      'credits_balance',     v_user.scrub_credits_balance,
      'period_start',        p_period_start,
      'period_end',          p_period_end
    );

    INSERT INTO usage_ledger (user_id, feature, source, units_delta, reason,
                              request_id, decision)
    VALUES (v_user.id, p_feature, 'allowance', -p_units, 'consume',
            p_request_id, v_decision);

    RETURN v_decision;
  END IF;

  -- 5. Then purchased credits, if this account state may spend them.
  IF p_allow_credits AND v_user.scrub_credits_balance >= p_units THEN
    UPDATE users
       SET scrub_credits_balance = scrub_credits_balance - p_units
     WHERE id = v_user.id
    RETURNING scrub_credits_balance INTO v_new_balance;

    v_decision := jsonb_build_object(
      'granted',             true,
      'source',              'credits',
      'charged',             p_units,
      'allowance_limit',     COALESCE(p_allowance, 0),
      'allowance_used',      v_period.units_used,
      'allowance_remaining', GREATEST(COALESCE(p_allowance, 0) - v_period.units_used, 0),
      'credits_balance',     v_new_balance,
      'period_start',        p_period_start,
      'period_end',          p_period_end
    );

    INSERT INTO usage_ledger (user_id, feature, source, units_delta, reason,
                              credits_balance_after, request_id, decision)
    VALUES (v_user.id, p_feature, 'credits', -p_units, 'consume',
            v_new_balance, p_request_id, v_decision);

    RETURN v_decision;
  END IF;

  -- 6. Both dry. No charge, no ledger row — the caller must not make the
  --    OpenAI call. (The period row from step 3 stays at units_used unchanged.)
  RETURN jsonb_build_object(
    'granted',             false,
    'block_reason',        'quota_exhausted',
    'source',              NULL,
    'charged',             0,
    'allowance_limit',     COALESCE(p_allowance, 0),
    'allowance_used',      v_period.units_used,
    'allowance_remaining', GREATEST(COALESCE(p_allowance, 0) - v_period.units_used, 0),
    'credits_balance',     v_user.scrub_credits_balance,
    'period_start',        p_period_start,
    'period_end',          p_period_end
  );
END;
$fn$;

-- ── 5. refund_units ─────────────────────────────────────────────────────────
--
-- Reverses one consume, keyed by request_id so it cannot double-refund.
-- Credits go back to the balance; allowance-sourced units come back off
-- units_used for the period they were charged against.

CREATE OR REPLACE FUNCTION refund_units(
  p_email      text,
  p_feature    text,
  p_request_id text,
  p_reason     text
) RETURNS jsonb
LANGUAGE plpgsql
AS $fn$
DECLARE
  v_user        users%ROWTYPE;
  v_orig        usage_ledger%ROWTYPE;
  v_units       integer;
  v_new_balance integer;
  v_already     boolean;
BEGIN
  IF p_reason NOT IN ('refund_error', 'refund_no_watermark', 'manual') THEN
    RAISE EXCEPTION 'refund_units: unsupported reason %', p_reason;
  END IF;

  SELECT * INTO v_user FROM users WHERE email = p_email FOR UPDATE;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('refunded', false, 'block_reason', 'user_not_found');
  END IF;

  SELECT * INTO v_orig
    FROM usage_ledger
   WHERE user_id = v_user.id
     AND request_id = p_request_id
     AND reason = 'consume'
   LIMIT 1;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('refunded', false, 'block_reason', 'no_matching_consume');
  END IF;

  SELECT EXISTS (
    SELECT 1 FROM usage_ledger
     WHERE user_id = v_user.id
       AND request_id = p_request_id
       AND reason IN ('refund_error', 'refund_no_watermark', 'manual')
  ) INTO v_already;
  IF v_already THEN
    RETURN jsonb_build_object('refunded', false, 'block_reason', 'already_refunded');
  END IF;

  v_units := -v_orig.units_delta;   -- consume stored a negative delta

  IF v_orig.source = 'credits' THEN
    UPDATE users
       SET scrub_credits_balance = scrub_credits_balance + v_units
     WHERE id = v_user.id
    RETURNING scrub_credits_balance INTO v_new_balance;

    INSERT INTO usage_ledger (user_id, feature, source, units_delta, reason,
                              credits_balance_after, request_id)
    VALUES (v_user.id, p_feature, 'credits', v_units, p_reason,
            v_new_balance, p_request_id);
  ELSE
    -- Give the allowance back on the period the charge actually landed on,
    -- which may no longer be the current one.
    UPDATE usage_periods
       SET units_used = GREATEST(units_used - v_units, 0),
           updated_at = now()
     WHERE user_id = v_user.id
       AND feature = v_orig.feature
       AND period_start = (
             SELECT period_start FROM usage_periods
              WHERE user_id = v_user.id AND feature = v_orig.feature
                AND created_at <= v_orig.created_at
              ORDER BY period_start DESC LIMIT 1
           );

    v_new_balance := v_user.scrub_credits_balance;

    INSERT INTO usage_ledger (user_id, feature, source, units_delta, reason,
                              request_id)
    VALUES (v_user.id, p_feature, 'allowance', v_units, p_reason, p_request_id);
  END IF;

  RETURN jsonb_build_object(
    'refunded',        true,
    'units',           v_units,
    'source',          v_orig.source,
    'credits_balance', v_new_balance
  );
END;
$fn$;

COMMIT;
