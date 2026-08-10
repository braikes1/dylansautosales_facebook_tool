# Design — Scrub usage limiting (monthly allowance + purchased credits)

Status: **product decisions settled (§9); implementation in progress.**
Date: 2026-08-07, decisions settled 2026-08-10. Against `api/main.py` @ `aa698d7`.

## Goal

Meter `POST /fb/scrub_image` (the only endpoint that spends real per-call money: one `gpt-4o`
vision call + one `gpt-image-1.5` edit call per photo).

1. Per-tier **monthly allowance**, resetting on each user's own Stripe billing-cycle date.
2. Separate **non-expiring purchased credit balance**, topped up via one-time Stripe Checkout.
3. All numbers (tier limits, pack sizes/prices, per-scrub cost) **config-driven with placeholders**.
4. Allowance consumed first, then credits; a clear machine-readable block response when both are dry.
5. One contract serving both the Chrome extension and the iPull app.

---

## 1. Unit model

Everything is denominated in **units**, not "scrubs". A scrub costs `cost_per_scrub` units
(placeholder `1`). Allowances are granted in units; credit packs grant units.

Why: it makes "a scrub costs 2, a future bulk-scrub costs 5" a config edit rather than a schema
change, and it satisfies the "per-scrub cost lives in config" requirement without a second currency.

Two balances, checked in this order:

| Balance | Resets | Stored |
|---|---|---|
| **Allowance** | every billing period | `usage_periods.units_used` counted against a config allowance |
| **Credits** | never | `users.scrub_credits_balance` (running int), audited by `usage_ledger` |

Allowance is stored as *used*, not *remaining*, so changing a tier's allowance in config takes
effect immediately for the current period without a data migration.

---

## 2. Config

**Recommendation: file first, table later.** Ship `api/config/usage_limits.json`, read through one
accessor (`api/usage_config.py::get_config()`, cached, TTL ~60s). Swapping to a Supabase
`app_config` table later is a change inside that one function — no caller changes. Rationale: the
numbers aren't finalized, and a file gets reviewed in a PR and rolled back with a revert, which a
production table row does not.

```jsonc
{
  "version": 1,
  "enforcement_mode": "shadow",        // "off" | "shadow" | "enforce" — SETTLED: ships as "shadow"
  "features": {
    "scrub": {
      "cost_per_scrub": 1,             // PLACEHOLDER — real number TBD
      "refund_on_hard_error": true,    // image fetch / OpenAI call threw → give the unit back
      "refund_on_no_watermark": false, // SETTLED (§9.2) — the vision call ran, so it is charged
      "credits_usable_without_subscription": false, // SETTLED (§9.1/§9.3) — see note below
      "tiers": {
        // SETTLED (§9.3): there is no free tier. A user without an active paid
        // subscription has no entitlement at all and never reaches the meter.
        "standard": { "monthly_allowance": 100 },   // PLACEHOLDER — real number TBD
        "pro":      { "monthly_allowance": 500 }    // PLACEHOLDER — tier not launched
      }
    }
  },
  "credit_packs": [
    // stripe_price_id must be a real one-time (not recurring) Price in the same Stripe account.
    { "id": "pack_small",  "units": 50,  "price_cents": 900,   "currency": "usd",
      "display_name": "50 scrubs",  "stripe_price_id": "price_PLACEHOLDER_SMALL",  "sort": 1 },
    { "id": "pack_medium", "units": 200, "price_cents": 2900,  "currency": "usd",
      "display_name": "200 scrubs", "stripe_price_id": "price_PLACEHOLDER_MEDIUM", "sort": 2 },
    { "id": "pack_large",  "units": 600, "price_cents": 7900,  "currency": "usd",
      "display_name": "600 scrubs", "stripe_price_id": "price_PLACEHOLDER_LARGE",  "sort": 3 }
  ]
}
```

`enforcement_mode` matters more than it looks: `"shadow"` runs the full check, logs
`[usage] WOULD BLOCK email=… allowance=0 credits=0`, and lets the scrub through. That lets real
usage data accumulate against candidate limits before any customer gets a 402 — the right way to
pick numbers that "aren't finalized yet".

Unknown or absent tier (including `"free"`, which now means *no active subscription* rather than
a real entitlement) → **no access**: the existing tier gate rejects the request before the meter is
consulted. There is no zero-allowance path to fall through to. Log the unknown tier string.

---

## 3. Data model

### 3.1 `users` — new columns (all nullable / defaulted, additive)

| Column | Type | Notes |
|---|---|---|
| `stripe_subscription_id` | text | needed to read period fields; not stored today |
| `current_period_start` | timestamptz | mirrored from Stripe |
| `current_period_end` | timestamptz | mirrored from Stripe; the reset boundary |
| `billing_anchor_day` | smallint (1–31) | fallback when Stripe fields are missing/stale |
| `scrub_credits_balance` | integer NOT NULL DEFAULT 0 | fast-path balance; `>= 0` CHECK constraint |

### 3.2 `usage_periods` — one row per user per feature per billing period

| Column | Type | Notes |
|---|---|---|
| `id` | uuid pk | |
| `user_id` | uuid fk → users | |
| `feature` | text | `'scrub'` — room for future metered features |
| `period_start` / `period_end` | timestamptz | the window this row counts |
| `units_used` | integer NOT NULL DEFAULT 0 | |
| `allowance_snapshot` | integer | allowance in force when the row was created — for support/"why was I cut off" |
| `tier_snapshot` | text | same reason |
| `created_at` / `updated_at` | timestamptz | |

**UNIQUE (user_id, feature, period_start)** — this is the concurrency guard. Rollover is a
lazy upsert on this constraint, so three in-flight scrubs racing across a period boundary create
one row, not three.

Never updated retroactively; old rows are the usage history. No cron job, no scheduled reset —
the period row simply doesn't exist until the first scrub of that period.

### 3.3 `usage_ledger` — append-only, covers both balances

| Column | Type | Notes |
|---|---|---|
| `id` | uuid pk | |
| `user_id` | uuid fk | |
| `feature` | text | `'scrub'` |
| `source` | text | `'allowance'` \| `'credits'` \| `'purchase'` \| `'grant'` \| `'adjustment'` |
| `units_delta` | integer | negative = consumed, positive = granted/refunded |
| `reason` | text | `'consume'` \| `'refund_error'` \| `'refund_no_watermark'` \| `'pack_purchase'` \| `'manual'` |
| `credits_balance_after` | integer | null for allowance-sourced rows |
| `pack_id` | text | for purchases |
| `stripe_event_id` | text | **UNIQUE where not null** — webhook idempotency |
| `stripe_session_id` | text | |
| `request_id` | text | **UNIQUE (user_id, request_id, reason) where not null** — client-retry idempotency; see note |
| `decision` | jsonb | the payload returned to the caller, stored verbatim — see §5.1 |
| `created_at` | timestamptz | |

**Why the unique index includes `reason`.** A refund reverses a consume and reuses that consume's
`request_id` — that reuse is exactly what makes a refund un-repeatable. A bare
`UNIQUE (user_id, request_id)` would therefore make refunding impossible: the refund row could
never be inserted. Including `reason` keeps one row per (request, outcome), so a consume and its
later refund coexist while a second identical consume or a second identical refund is still
rejected.

The ledger is the audit truth; `users.scrub_credits_balance` is a denormalized cache of
`sum(units_delta) where source in ('credits','purchase','grant','adjustment')`. A reconciliation
query comparing the two is the drift check — worth running before the first support escalation.

---

## 4. Billing-period boundaries

The reset date must be the user's actual Stripe cycle, not a calendar month.

**Authoritative source:** Stripe's `current_period_start` / `current_period_end` on the
subscription, mirrored into `users` on these webhook events (all currently unhandled):

- `checkout.session.completed` (mode=subscription) — retrieve the subscription, store id + period.
- `invoice.paid` — the renewal event; advances the window. This is the primary refresh.
- `customer.subscription.updated` — plan changes / proration move the anchor.

**Fallback (webhook missed, or Render was asleep):** if `now >= current_period_end` or the fields
are null, compute the window in Python from `billing_anchor_day`:
roll forward month by month from the last known start until `period_end > now`, clamping the day
to the month's length (anchor 31 → Feb 28/29 — Stripe's own rule). Anchor day is seeded from the
subscription's `billing_cycle_anchor`, or from `users.created_at` for users with no subscription.

This means a missed webhook degrades to a slightly-wrong reset date, not to an infinite allowance
or a permanently-blocked user. Do a lazy Stripe re-fetch (`stripe.Subscription.retrieve`) at most
once per period when the fallback path fires, to self-heal.

Everything above is computed **in Python** and passed into the DB function as explicit
`period_start` / `period_end` arguments. The database holds no policy.

---

## 5. Check / decrement logic

### 5.1 The atomic operation

Supabase's PostgREST client cannot do a read-then-conditional-write atomically, and the extension
fires **3 concurrent scrubs** (`SCRUB_CONCURRENCY_LIMIT`, `extension/panel.js`) — a naive
select-then-update lets a user with 1 unit left run 3 scrubs. So the consume step must be a single
Postgres function called via `supabase.rpc(...)`:

```
consume_units(
  p_email text, p_feature text, p_units int,
  p_allowance int, p_period_start timestamptz, p_period_end timestamptz,
  p_allow_credits boolean, p_request_id text
) returns jsonb
```

Inside one transaction:

1. `SELECT … FROM users WHERE email = p_email FOR UPDATE` (serializes this user's concurrent scrubs).
2. If a `reason='consume'` row for `p_request_id` already exists for this user → return that row's
   stored `decision` verbatim, plus `replayed: true` (idempotent retry, no double charge).
3. Upsert the `usage_periods` row on `(user_id, feature, period_start)`.
4. If `units_used + p_units <= p_allowance` → increment `units_used`, insert ledger row
   (`source='allowance'`), return `{granted: true, source: 'allowance', …}`.
5. Else if `p_allow_credits AND scrub_credits_balance >= p_units` → decrement balance, insert
   ledger row (`source='credits'`), return `{granted: true, source: 'credits', …}`.
6. Else → **no charge and no ledger row**, return `{granted: false, block_reason:
   'quota_exhausted', …}` with both remaining counts. (Step 3's period row does get created, at
   `units_used` unchanged; the point is that nothing is *spent*.)

Returns `{granted, source, charged, allowance_limit, allowance_used, allowance_remaining,
credits_balance, period_start, period_end}`. One round trip, atomic, and the caller gets
everything the 402 body needs without a second query.

**Why the decision is stored, not recomputed.** Step 2 has to answer a retry with the *same*
answer the first call gave, but the counts it would recompute have moved on since. So each
granted consume writes its returned payload into `usage_ledger.decision`, and a replay returns
that jsonb as-is. Only granted calls are replayable — a blocked call writes no ledger row, so a
retry is re-evaluated against current state, which is the wanted behavior when the user has since
bought credits.

A matching `refund_units(email, feature, request_id, reason)` reverses a specific ledger entry
(credits back to the balance, or `units_used - N` on the period the charge actually landed on),
keyed by `request_id` so it can't double-refund.

### 5.2 Request flow for `POST /fb/scrub_image`

```
1. _require_jwt              → email                        (unchanged)
2. Load user row: tier, subscription/period fields, credits (one read, replaces today's tier-only read)
3. Tier gate                 → 403 if tier not in allowed set    (unchanged behavior)
4. cfg = get_config(); policy = cfg.scrub.tiers[tier]
5. period_start, period_end  = resolve_period(user)          (§4)
6. If enforcement_mode == "off": skip to 8
   decision = rpc consume_units(..., units=cfg.cost_per_scrub, ...)
7. If not decision.granted:
      - "shadow" → log "[usage] WOULD BLOCK …", continue
      - "enforce" → return 402 with the block contract (§6). No OpenAI call is made.
8. Perform the existing scrub (fetch bytes → vision detect → edit)
9. Outcome accounting:
      hard error        → refund if cfg.refund_on_hard_error
      no watermark      → refund if cfg.refund_on_no_watermark
      scrubbed          → keep the charge
10. Return 200, now carrying a `usage` block (§6.1)
```

Step 7 sits **before** any OpenAI call — the whole point is that a blocked request costs nothing.

### 5.3 Modularity

New code lives in three new files; `api/main.py` gains roughly a dependency call and a `usage`
key in the response, not a hundred lines:

| File | Contents |
|---|---|
| `api/config/usage_limits.json` | the placeholder config above |
| `api/usage_config.py` | `get_config()`, cached loader + validation; the file→table seam |
| `api/usage.py` | `resolve_period()`, `consume()`, `refund()`, `build_block_payload()`, `build_usage_block()` |
| `api/sql/2026xx_usage_limits.sql` | migration: columns, two tables, the two functions |

Metering any future endpoint = call `usage.consume(feature="…")` with a new config key.

---

## 6. The client contract (extension + iPull, one shape)

### 6.1 Success — 200, additive `usage` block

```json
{
  "scrubbed_url": "data:image/png;base64,…",
  "scrubbed": true,
  "status": "scrubbed",
  "usage": {
    "charged": 1,
    "source": "allowance",
    "allowance_remaining": 42,
    "allowance_limit": 100,
    "credits_balance": 0,
    "period_end": "2026-08-23T14:05:00Z"
  }
}
```

Purely additive — today's extension reads only `scrubbed` / `scrubbed_url` and keeps working.
`allowance_remaining` on every response is what lets a client **stop a batch early**: with 12
photos and 5 units left, the extension can cancel the remaining queue after the 5th response
instead of firing 7 requests that will 402.

`status` (`"scrubbed" | "no_watermark" | "error"`) also closes the gap flagged in
`docs/ENDPOINT_CONTRACT.md` §4, where "clean photo" and "processing failed" are indistinguishable.
Cheap to add here and iPull needs it to show a retry affordance.

### 6.2 Blocked — HTTP **402 Payment Required**

Wrapped in `detail` to stay consistent with every other error in this API
(`HTTPException(status_code=402, detail={…})`):

```json
{
  "detail": {
    "code": "scrub_quota_exhausted",
    "message": "You've used all 100 scrubs in your current plan period.",
    "feature": "scrub",
    "cost_per_scrub": 1,
    "allowance": { "limit": 100, "used": 100, "remaining": 0,
                   "period_start": "2026-07-23T14:05:00Z",
                   "period_end": "2026-08-23T14:05:00Z",
                   "resets_in_days": 16 },
    "credits": { "balance": 0 },
    "packs": [
      { "id": "pack_small",  "display_name": "50 scrubs",  "units": 50,
        "price_cents": 900,  "currency": "usd", "price_display": "$9.00" },
      { "id": "pack_medium", "display_name": "200 scrubs", "units": 200,
        "price_cents": 2900, "currency": "usd", "price_display": "$29.00" }
    ],
    "purchase_endpoint": "/billing/create-credit-checkout"
  }
}
```

Contract rules that make it work for both clients:

- **`code` is the branch key**, never the message string. `scrub_quota_exhausted`,
  `scrub_requires_subscription` (the existing 403, re-expressed in this shape), `scrub_disabled`.
- **No client hardcodes prices or pack names.** `packs` is projected straight from config, so
  changing a price is a config edit, and both clients update with zero releases. `stripe_price_id`
  is deliberately **not** exposed — clients send `pack_id`, the server maps it.
- `price_display` is pre-formatted server-side so the extension and a Swift/Kotlin client can't
  disagree on currency rendering; `price_cents` + `currency` are there for clients that'd rather
  format natively.
- `resets_in_days` is pre-computed — no date math in two client codebases.
- Clients must tolerate unknown fields (both are JSON-parsing clients; this is a doc note).

### 6.3 New endpoints

**`GET /usage/status`** — returns the §6.2 body shape unconditionally (with `remaining > 0` when
healthy) plus `packs`. Both clients call it on load to render "42 scrubs left this month" and to
pre-warn before a 12-photo batch. Same shape as the block payload means one parser, one UI
component, two call sites.

**`POST /billing/create-credit-checkout`** `{ "pack_id": "pack_medium" }` → `{ "checkout_url": … }`.
Stripe Checkout in **`mode="payment"`** (one-time), `client_reference_id = email`,
and `metadata: { kind: "credit_pack", pack_id, units }` — the units are stamped into metadata at
purchase time so a later config price/size change can't retroactively alter what a completed
purchase granted.

---

## 7. Webhook changes — including one existing bug

**`/billing/webhook` currently branches on `checkout.session.completed` and unconditionally sets
`tier = "standard"` (`api/main.py:753-761`).** A one-time credit-pack purchase fires that exact
event. As written today, buying a $9 credit pack would upgrade a free user to Standard permanently
without a subscription. This must be fixed *as part of* this work, not after:

```
if event == "checkout.session.completed":
    if obj["mode"] == "subscription":  → existing tier=standard path
                                         + store subscription_id, period fields, anchor day
    elif obj["mode"] == "payment" and obj["metadata"]["kind"] == "credit_pack":
                                       → grant units, idempotent on event.id
```

New handlers: `invoice.paid` (advance period window), `customer.subscription.updated` (re-anchor),
and `checkout.session.async_payment_succeeded` (delayed payment methods — same grant path).

Credit grant is a `grant_units(user_id, units, stripe_event_id, …)` RPC that inserts the ledger row
first; the `UNIQUE(stripe_event_id)` constraint makes a Stripe retry a no-op rather than a double
grant. Stripe retries aggressively and Render free-tier cold starts cause timeouts, so this is a
when-not-if.

Also: `customer.subscription.deleted` sets tier=free today. It must **not** zero credits — they're
purchased and non-expiring, and they survive to be spent if the user re-subscribes (§9.1). While
the subscription is gone the balance is simply unreachable, because the tier gate rejects the
request before the meter runs (§9.3).

---

## 8. Client-side changes implied (not in this doc's scope to build)

- `extension/panel.js` `onScrubToggle`: read `usage.allowance_remaining` from each response and
  abort the remaining queue when it hits 0; render the 402 `detail` (message + packs) as an
  upsell instead of the current silent `console.warn`. Today a 402 is swallowed by the
  `catch` and the photo just stays unscrubbed with no explanation.
- Pre-flight `GET /usage/status` before a batch: "This will use 12 of your 42 remaining scrubs."
- iPull: same two calls, same parser.

---

## 9. Settled product decisions

Decided 2026-08-10. These are no longer open; the sections above reflect them.

1. **Purchased credits are non-expiring and survive tier changes.** A user moving between paid
   tiers (Standard ↔ Pro) keeps their balance untouched, and `customer.subscription.deleted`
   must never zero it.

   *Interaction with §9.3, worth stating explicitly:* since all access requires an active paid
   subscription, credits are **retained but unreachable while unsubscribed** — the tier gate
   rejects the request before the meter is consulted, so there is no path on which a subscription-less
   user spends a credit. Hence `credits_usable_without_subscription: false`. "Non-expiring" here
   means the balance is never cleared or decayed, not that it is spendable in every account state.
   Re-subscribing restores access to the full retained balance.

2. **A `{scrubbed: false}` result still consumes a unit.** The vision call ran and was billed by
   OpenAI regardless of whether a watermark was found, so the user is charged.
   `refund_on_no_watermark: false`. Hard errors (image fetch failed, OpenAI threw) still refund —
   that's `refund_on_hard_error: true` and is a separate case.

3. **There is no free tier.** Both scrape and scrub require an active paid subscription. `"free"`
   persists only as the DB value meaning *no active subscription*; it carries no allowance and no
   entitlement, and there is no zero-allowance path to design around. Unknown/absent tier → 403 at
   the existing gate, before any metering.

4. **No allowance rollover.** Unused monthly allowance expires at period end and resets to zero.
   Purchased credits remain the only non-expiring bucket, by design.

### Still open (technical, not product)

- **Config file vs table.** Still recommending the file (`api/config/usage_limits.json`) behind
  the `get_config()` accessor. Moving to an `app_config` table later is a change inside that one
  function. Flag it if limits need to change without a Render redeploy.
- **The real numbers.** `cost_per_scrub`, per-tier `monthly_allowance`, and credit pack
  sizes/prices remain placeholders pending actual figures. `enforcement_mode: "shadow"` exists
  precisely so these can be picked from observed usage rather than guessed.

## 10. Suggested build order

Revised 2026-08-10: the webhook fix moves to step 1 and ships on its own, ahead of any new
feature work, because it is a live production bug (§7) independent of this design.

1. **Webhook `mode` branch fix** — standalone commit. Buying anything one-time currently grants
   a subscription tier. Must land before a credit pack is sellable, and doesn't depend on the
   rest of this work.
2. Migration + config file + `usage.py`, shipping with `enforcement_mode: "shadow"`.
3. Period mirroring onto `users` (`invoice.paid`, `customer.subscription.updated`).
4. `GET /usage/status` + `create-credit-checkout` + grant path.
5. Collect a couple of weeks of real usage under `"shadow"`, pick the real numbers.
6. Client UI for the 402 shape, then flip to `"enforce"`.

Tests: extend the mocked pattern in `api/test_billing.py` — period math around month-end anchors
(31st → February), concurrent-consume against the last unit, webhook idempotency on a replayed
`event.id`, and allowance→credit fallthrough ordering.
