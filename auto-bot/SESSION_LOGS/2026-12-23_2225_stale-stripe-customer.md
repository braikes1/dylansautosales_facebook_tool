# STALE-STRIPE: a Stripe customer that no longer exists (branch `fix/stale-stripe-customer`)

**What changed:** `is_missing_customer` and a catch in `_live_subscriptions` (`api/account.py`); a catch in
`/billing/portal` (`api/main.py`); tests in `test_billing.py` and `test_delete_account.py`; contract and STATE.md.
No schema, data or dependency change.

**Why:** `/billing/portal` returned 500 in production for a stored `stripe_customer_id` Stripe does not know. The
same id blocked account deletion with 502 for good.

**Verify output**
```
py -3.10 -m pytest -q api (stripe 15.3.0)
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
2 failed, 725 passed, 1 skipped, 1063 warnings, 14 errors in 17.88s

main before the change:
2 failed, 702 passed, 1 skipped, 1017 warnings, 14 errors in 16.82s

production's pinned versions (py 3.13, fastapi 0.168.1, stripe 17.1.0),
test_billing.py + test_webhook_signed.py + test_delete_account.py:
100 passed in 2.68s
```
The 2 failures and 14 errors (`test_usage_concurrency.py`, local Postgres `initdb` fails) are the same on `main`.

Second agent: **PASS** on all five requirements. It ran both endpoints on stripe 15.3.0 and 17.1.0, in both import
modes, with only the HTTP answer faked. 24 mutations, 23 caught; the survivor (dropping the `isinstance` check) does
not change behavior, because both callers already catch only `InvalidRequestError`. The key warning in STATE.md was
added after its review, from its finding.

**Decisions**
- Missing means `InvalidRequestError` with code `resource_missing` and param `customer`. The message text is not used.
- In the delete, only the subscription lookup is forgiving. The same error from the checkout list or a cancel is still 502.
- The stored id is not cleared (no data changes), so each portal click logs it again.

**Problems hit:** running `test_auth.py` after the Stripe tests fails 3 tests, on `main` too: the files set different
dummy `JWT_SECRET`s and the first one imported wins. The normal order is fine. Not changed.

**Needs review**
- Why was the customer missing? Read the full message in the production error. If it says a similar object exists in
  test mode or live mode, the cause is a key and customer from different modes, not a deleted customer.
- With a valid key for the wrong mode or account, every customer looks missing, and a delete would remove a paying
  user without canceling. Before this change that was a 502.
- Never run against real Stripe: the error shape (`code`, `param`) is assumed by the fakes.

**Lesson:** `resource_missing` alone is not enough: Stripe also uses it for a missing price, subscription or portal
configuration, so `param` decides. Try writing yourself: a test that a missing portal `configuration` is still a 500,
then compare it with `test_every_other_stripe_error_is_still_500`.

**Next task:** check the key mode in Render and the production error text, then merge and deploy.
