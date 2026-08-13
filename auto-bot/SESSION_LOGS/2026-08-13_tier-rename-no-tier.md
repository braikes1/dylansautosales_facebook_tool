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

## Deploy state — READ BEFORE ASSUMING THIS IS DONE

At the end of this session:

- All five commits are **local only — `main` is ahead of `origin/main` and nothing is pushed.**
- The migration has **not** been applied. Live DB verified: 11 users `tier='free'`, 4 `'standard'`,
  column default still `'free'::text`, `usage_periods` empty.

Correct order when resuming: **push (deploys the API via Render) → run the migration → re-run the
migration as a sweep.** The rename is behaviourally inert in either order — every tier gate is a
positive allowlist, so a row still saying `'free'` is correctly blocked, never wrongly granted — but
sweeping after the deploy is what converges the data.

Note `STATE.md` already records a prior instance of exactly this failure mode: commit `e936664` sat
unpushed and the live site kept serving stale code. Check `git log origin/main -1` vs local HEAD
before diagnosing "the code is right but it's not working live".

**Pushing `main` also ships three unrelated panel commits** (`0a99737`, `f95fad2`, `dc2f2a5` —
photo-selection UI work). That is a side effect of the branch state, not of this rename.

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
