# Source: search without a make (SOURCE-ANY, branch `source-filters`)

**What changed:** `make` is optional on `GET /source/search`. Edits to `api/source.py`, `api/main.py`,
`api/test_source.py`, contract section 6 and STATE.md. No new dependency, no database change.

**Why:** search by filters alone, such as all cars under 20,000 miles priced 18,000 to 25,000.

**Verify output**
```
api/test_source.py    221 passed (25 new)
all api tests         1063 passed, 1 skipped, 2 failed, 14 errors
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on the commit before
this change. A second agent compared 1,782 requests with a make, old code against new: no difference.

**Decisions**
- Checked on 2026-12-29: Visor's spec has `make` as not required, and the price is per request type, so still $0.002.
- Visor's API Agreement (section 6.3(i)) forbids systematic sweeps of its inventory. No line names a search without a
  make; a user's own search, within 500 miles and 500 cars, is read as allowed. The contract says never to loop it.
- A location with no filters at all is accepted.
- The second agent found that a make of only the control characters `%1C` to `%1F` passed as not blank and was sent
  empty. That was so before this change. `NAME_PATTERN` now refuses control characters everywhere in a name, which
  also covers `/source/options`. The agent's comparison ran before this fix; the tests ran after it.

**Needs review**
- Never run against the real Visor API.
- A misspelled `make` parameter used to be a 422. It is now ignored, and the search is paid for with every make.

**Next task:** let the app leave the make empty, then try one real search ($0.002).
