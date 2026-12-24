# IN-HOUSE-SERVER: accounts with paid access and private contacts (branch `in-house-server`)

**What changed:** new `api/inhouse.py` (plan check, contacts file), `GET /inhouse/contacts`, `in_house` in
`/auth/verify`, and the three paid-plan checks in `api/main.py` (scrub, pulls and Source, `/usage/status`).
Migration record `api/sql/20261224_add_users_in_house.sql`, not run. Tests in `api/test_inhouse.py`. Contract and
STATE.md. `.gitignore` now covers `inhouse_contacts*.json`. No new dependency.

**Why:** our own accounts need full access without a Stripe subscription, and a contact list only they can read.

**Verify output**
```
py 3.10 (stripe 15.3.0)
api/test_inhouse.py:            51 passed in 2.99s
api/test_usage_concurrency.py:  14 errors in 3.97s
everything else:                2 failed, 725 passed, 1 skipped, 1063 warnings in 16.27s
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted

production's pinned versions (py 3.13, fastapi 0.168.1, stripe 17.1.0)
api/test_inhouse.py:            51 passed in 3.20s
everything else, without test_usage_concurrency.py: 2 failed (the same two), 726 passed, 1072 warnings in 14.97s

main before the change (py 3.10): 2 failed, 725 passed, 1 skipped, 1063 warnings, 14 errors in 16.02s
```
The 2 failures and 14 errors (local Postgres `initdb` fails) are the same on `main`.

Second agent: **PASS**, twice. First pass: every requirement, 22 mutations, 20 caught; the 2 survivors expose no
contact. It found that NaN, half characters and deep nesting in the file gave 500 instead of 503, and three stale doc
spots. All fixed, then it passed the fixes (5 of 5 mutations caught).

**Decisions**
- An in-house account with no plan gets the `standard` scrub allowance (100 a month). One on `pro` keeps 500.
- `/usage/status` counts in-house as entitled, so it agrees with what scrubbing really allows.
- A broken contacts file is 503, not empty lists, so a typo is noticed. A missing file is empty lists, as asked.
- The migration file adds `IF NOT EXISTS` to the statement that ran. Read from production, read-only.
- Production's `users` table has row security on and no policies, so public database keys cannot write `in_house`.

**Problems hit:** a test case with 100,000 brackets became its own pytest name, too long for Windows. Cases have
short names now.

**Needs review**
- The extension and website check only `tier === "standard"`, so an in-house account with no plan is still shut out
  there. The app must allow `in_house` too.
- The monthly scrub limit is in `shadow` mode: it logs and blocks nobody, paying or in-house. Not changed.
- The migration file was not run against a real Postgres here (`initdb` fails on this computer).
- Lists nested about 963 to 986 levels deep in the contacts file still give 500. Nothing leaks. Accepted.

**Lesson:** an error object can carry the data you are hiding: `JSONDecodeError` keeps the whole file in `.doc`, so
only the type name is logged. Try writing yourself: a test that `/inhouse/contacts` logs only the type name when the
database lookup fails. The second agent found that no test covers it.

**Next task:** merge, add the secret file `inhouse_contacts.json` on Render, deploy, then set `in_house` by hand on
our accounts.
