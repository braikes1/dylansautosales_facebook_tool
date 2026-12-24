# POST /auth/delete-account (branch `delete-account`)

**What changed:** new `api/account.py` and `api/test_delete_account.py`; the route and one import in `api/main.py`;
contract section 1; STATE.md. No other endpoint, no new dependency, no schema change.

**Why:** Apple requires account deletion in the iPull app.

**Verify output**
```
api/test_delete_account.py                           50 passed (py 3.10), 50 passed (production's pinned versions, py 3.13)
api/test_source*.py + test_scrape_endpoints.py       506 passed
api/test_usage_concurrency.py + test_scrub_metering  23 passed, 14 errors
all other api tests                                  2 failed, 123 passed, 1 skipped
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on `main`.

**Live schema (catalog reads only, 2026-12-23):** `bug_reports`, `usage_ledger` and `usage_periods` have a foreign key
to `users.id`, all `ON DELETE CASCADE`. No other public table, no view, no trigger. Supabase Auth and storage are empty.

**Decisions**
- Rows are deleted table by table, the `users` row last, so a half-finished delete can be retried.
- Subscriptions are found through our completed checkout sessions (`client_reference_id`), not by email.
- Every state that can still charge is canceled, not only `active`. At once, no refund.
- A Stripe error always stops the delete, even when the cause is a bad stored customer id.
- 5 attempts per user in 15 minutes, in memory like the Source limits.

**Problems hit:** a second agent reviewed twice. Round 1: a subscription was missed when the user had changed their
billing email and subscribed again. Round 2: passed. Its small notes were fixed and tested, not reviewed a third time.

**Needs review**
- Never run against real Stripe or a real delete. Try it once with a throwaway account in Stripe test mode.
- Tokens never expire. After deletion an old one can still open a checkout, and works again if the email is
  registered again. A checkout page opened before the deletion can probably still be paid.
- The existing webhook logs the email on `customer.subscription.deleted`, which a deletion can trigger.
- Bug reports are deleted with the user. Stripe keeps its own customer and payment records.

**Lesson:** "every subscription" depends on how they were created. Each checkout made a new Stripe customer and the
row kept only the last. Try writing yourself: a test that a user with two older customers has both canceled.

**Next task:** test with a throwaway account in Stripe test mode, then merge, deploy, and add the button in iPull.
