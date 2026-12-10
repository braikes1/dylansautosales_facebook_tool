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
