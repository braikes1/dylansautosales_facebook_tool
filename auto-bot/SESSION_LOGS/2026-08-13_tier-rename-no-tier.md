# Tier value rename `free` → `no_tier` (2026-08-13)

## Why

There is no free tier (`docs/DESIGN_scrub-usage-limits.md` §9.3). The DB value `"free"` named an
entitlement that does not exist, which is the kind of naming that eventually gets honoured by
accident. Renamed to `"no_tier"` across backend, DB, and user-facing copy.

## Commits

1. `4ae1516` — harden `usage_config` guard to bar both `"no_tier"` and `"free"`, with a test per
   spelling plus a case/space-insensitivity test.
2. `40cee30` — rename the tier value in the backend (`api/main.py` + tests).
3. `2f44e83` — user-facing copy (`account.html` → "No active subscription", `.plan-badge.no-tier`;
   `privacy.html` → "(none or standard)").
4. `f3a01ca` — migration `api/sql/20260811_rename_free_tier_to_no_tier.sql`.
5. (this one) — docs: `STATE.md`, `ENDPOINT_CONTRACT.md`, `DESIGN_scrub-usage-limits.md`, `CLAUDE.md`.

## Deploy state — COMPLETE

Sequence actually executed, in order:

1. Pushed `999479f..0490455` to `origin/main`.
2. Auto-deploy turned out to be **deliberately disabled on both Render services** — deploys are manual.
   Owner manually deployed `dylansautosales-facebook-tool` (API) and `postbot-website`.
3. Verified the API is running the new code before touching the DB. `/health` is a static
   `{"status":"ok"}` and carries no version, so the probe used was **`GET /openapi.json`**: FastAPI
   publishes endpoint docstrings as OpenAPI descriptions, and commit `40cee30` changed the
   `/auth/register` docstring to say `tier='no_tier'`. The live schema returned `no_tier` —
   definitive, and non-invasive (no test user created in production). **Reuse this probe** for
   "is the deployed API actually the new code" questions.
4. Applied the migration, then re-ran it as the sweep. Sweep swept 0 users and 0 periods — clean
   no-op, which also confirms the deployed API is not writing `'free'`.

Final production state: 11 users `no_tier`, 4 `standard`, `users.tier` default `'no_tier'::text`,
`usage_periods` empty.

## `postbot-website` is serving ~7-week-old content — OPEN BUG

Unrelated to this rename, found while verifying the deploy. The static site does **not** have the
`target="_blank"` fix from `e936664` (pushed 2026-07-13), and still shows "free or standard" on
privacy.html. The 2026-08-13 manual deploy refreshed `last-modified` to that day but still produced
pre-July-13 content, and a cache-busted request returned `cf-cache-status: MISS`, so this is not CDN
staleness. Most likely `postbot-website` builds from a branch or pinned commit other than `main`;
worth checking the service's branch setting and its `rootDir` (`render.yaml` sets
`staticPublishPath: website`, but the repo keeps the site at `auto-bot/website/`, and the repo root
contains only `auto-bot/`).

Consequence for this rename: **commit 3's copy change is committed and pushed but not live.** The
backend, the DB, and the guard are all live and correct — the stale copy is cosmetic only and has no
effect on tier enforcement, which is entirely server-side.

## Flagged, deliberately left out of scope

- **Pre-existing JWT test-isolation bug.** Running `pytest api/test_usage.py api/test_auth.py`
  together fails 3 tests in `test_auth.py`
  (`test_register_success_returns_jwt`, `test_login_valid_credentials_returns_jwt`,
  `test_verify_valid_token_returns_live_tier_from_db`). `test_auth.py` passes alone (12/12);
  `test_usage.py` leaks a `JWT_SECRET` value into the shared module state that `test_auth.py` then
  decodes against. **Confirmed pre-existing** — reproduced at `0a99737`, the commit before any tier
  work, via a scratch worktree. Not caused by and not touched by this rename. Fix is presumably an
  autouse fixture restoring `_JWT_SECRET`, or a `monkeypatch.setenv` in place of direct assignment.
- **`ENDPOINT_CONTRACT.md` line references are broadly stale** (e.g. `_require_jwt` cited at
  `api/main.py:575-583`, actually at `812`). Only the refs for blocks rewritten in commit 5 were
  corrected. The rest is pre-existing drift and wants its own pass.

## Verification done

- `pytest api/test_usage.py api/test_auth.py api/test_billing.py` → 67 passed, 3 failed; all 3
  failures are the pre-existing isolation bug above, and all 3 pass when `test_auth.py` runs alone.
- Live DB state read directly (read-only `SELECT`) to confirm the migration had not been applied.
