# 2026-12-10 02:18 UTC — Firecrawl v1 → v2 migration

**What changed:** `/fb/scrape_url` (and the manual `test_scrape.py` script) now call `/v2/scrape`. They
send the extraction schema as a `{"type":"json"}` format and read `data.json`. Mocked tests were
updated to match, and `firecrawl-py` is pinned to 4.60.0 (it is unused).

**Why:** Firecrawl v1 scrape returns 410 from 2026-12-10 15:00 UTC.

**Verify output:** see `FIRECRAWL_V2_REPORT.md`, which has the tests (same 2 failed / 14 errors as
before the change, all unrelated) and the canary count table (no drops; wisVehicle 37/36/1
identical).

**Decisions:**
- The old "extract" format inside scrape counted as part of the migration (the guide maps it to
  json).
- Stale canary URLs: fresh live pages on the same dealer sites were added for the comparison.
- The VIN 5YFB4MDE0TP497409 URL was not found; a guessed URL returned a VIN mismatch.

**Problems hit:** all v2 canaries were served from Firecrawl's cache (v2 caches for 2 days by
default). A second run with `maxAge: 0`, added only in the test runner, proved fresh v2 fetching
works.

**Needs review:**
- Whether to add `"maxAge": 0` before deploy.
- The proxy `auto` default.
- 60 s timeout parity.
- Stale docs.

**Lesson:** a v2 "pass" can be a cache hit of the v1 page, so check `metadata.cacheState` before
trusting a before/after comparison. Small thing to try writing yourself: the one-line `"maxAge": 0`
in `fc_payload`, plus a test assertion for it.

**Next task:** decide on maxAge, then merge and deploy before 15:00 UTC, then run `api/live_smoke.py`.

## Follow-up (same night, approved by Bryan)

- Added `maxAge: 0` and `proxy: "basic"` to the request, with 6 tests. They fail without the lines
  and pass with them.
- `firecrawl-py` was already in requirements before this job (unpinned), so the pin was removed and
  the line is back to the original.
- Updated `docs/STATE.md` and `docs/ENDPOINT_CONTRACT.md` to describe the v2 call.
- Toyota old-vs-new runs:
  - Camry and the Tacoma URL Bryan pasted (live, VIN matched).
  - Same 33 photos in the page HTML on both versions, so `waitFor` works.
  - The app's photo count swings 2–33 because the AI picker varies.
  - Tacoma medians over 5 rounds: 4 old vs 5 new. One round was 33 old vs 10 new; flagged in the
    report.
- Tests: `2 failed, 177 passed, 14 errors` (the same 2 failures and 14 errors as before; +6 new
  tests).
- Lesson: v1 also returned cache hits when a recent copy existed, so "v1 never cached" was not true
  in practice.
