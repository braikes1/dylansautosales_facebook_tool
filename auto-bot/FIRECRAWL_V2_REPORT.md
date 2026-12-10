# Firecrawl v1 → v2 migration report

Branch `fix/firecrawl-v2`, from tag `pre-firecrawl-v2` (= `88e54c3`, main). Not pushed. Render not touched.
Deadline: Firecrawl v1 scrape stops 2026-12-10 15:00 UTC (returns HTTP 410).
Guide followed: https://docs.firecrawl.dev/migrate-to-v2 (plus the v2 scrape API reference for defaults).

## Status: code migrated and verified. One decision is needed before deploy (see Risks, item 1).

## Where Firecrawl is used

The backend calls the Firecrawl **REST API directly with `requests.post`**. It does **not** use the
`firecrawl-py` SDK (nothing imports `firecrawl`). So the guide's SDK items (client class, method
renames, snake_case keyword options) have nothing to apply to.

| File:line (before) | Call | Options sent | How the result is read |
|---|---|---|---|
| `api/main.py:464` (`scrape_url`, the live `/fb/scrape_url` endpoint) | `POST /v1/scrape` | `formats: ["markdown","rawHtml","extract"]`, `extract: {schema: _FC_SCHEMA}`, `waitFor: 5000` only for toyotaofhollywood.com, HTTP timeout 60 s | `fc_resp.ok` (else 502); `data.extract.vehicles`; `data.rawHtml` for the Dealer.com gallery |
| `api/test_scrape.py:66` (standalone manual script, not a pytest test) | `POST /v1/scrape` | `formats: ["markdown","extract"]`, `extract: {schema}` | `fc_resp.ok`; `data.extract.vehicles` |

Searched and **not found** anywhere: `/v1/extract`, deep-research, llmstxt, crawl, map, search,
`FirecrawlApp`, `scrape_url(` SDK calls, `crawl_url`, `map_url`, `geolocation`, `parsePDF`,
`ignoreSitemap`, `allowBackwardLinks`, `maxDepth`. No code checks a `success` field.

- **Extract / deep-research / llmstxt calls left unchanged:** none exist in this repo.
- The `"extract"` *format* inside `/v1/scrape` is not the `/v1/extract` endpoint. The guide says it
  becomes a `{"type":"json"}` format in v2, so it was migrated.
- `render.yaml` only defines the static `website/` site. The API's Render service is configured in the
  Render dashboard, not in this repo. `FIRECRAWL_API_KEY` is set there.
- `extension/service_worker.js` calls our own `/fb/scrape_url`, not Firecrawl.
- **iPull-design-foundation (read-only check):** no Firecrawl calls. Only `lib/api/scrape.ts` (and
  its test) match on our backend's error text ("FireCrawl extract missing", "FireCrawl returned no
  vehicles", "FireCrawl error <code>"). Those messages were kept unchanged.

## Files changed and why

| File | Change | Guide item |
|---|---|---|
| `api/main.py` | `/v1/scrape` → `/v2/scrape` | base URL |
| `api/main.py` | `"extract"` format + top-level `extract` option → `{"type":"json","schema":_FC_SCHEMA}` inside `formats` | extract format → json format |
| `api/main.py` | read `data.json` instead of `data.extract` | result reading |
| `api/test_scrape.py` | same three changes (manual script would break at the cutoff otherwise) | same |
| `api/test_scrape_endpoints.py` | mocked Firecrawl reply uses `data.json`; request-shape test checks `/v2/scrape` and the json format object | keep tests matching the real request |
| `api/requirements.txt` | `firecrawl-py` → `firecrawl-py==4.60.0` | SDK pin (only dependency change) |

Kept as is: `waitFor: 5000` for Toyota of Hollywood, the `rawHtml` request and the wisVehicle parse,
the `fc_resp.ok` → 502 check, the HTTP timeout, all error messages.

**Pinned version:** `firecrawl-py==4.60.0` (latest on PyPI today). Nothing imports it, so the pin has
no runtime effect. It only stops Render from installing whatever is newest.

## Tests

`python -m pytest api/ -q` on `fix/firecrawl-v2`:

```
2 failed, 171 passed, 175 warnings, 14 errors in 7.54s
```

Same result on the untouched tag `pre-firecrawl-v2` (checked in a separate worktree):

```
2 failed, 171 passed, 175 warnings, 14 errors in 7.21s
```

- Both runs fail the same 2 tests in `test_usage_status.py` (`assert 0 == 58`,
  `'ok' == 'scrub_quota_exhausted'`). These failures were there before this change and are unrelated.
- Both runs error on the same 14 tests in `test_usage_concurrency.py`. They need a local Postgres
  (`role "authenticated" does not exist`). Also unrelated.
- `python -m pytest api/test_scrape_endpoints.py -q` → `47 passed`.

## Canary picture counts (real Firecrawl calls through the real `scrape_url()` handler)

- **v1**: current code on `main`, before any edit.
- **v2 (cached)**: migrated code exactly as committed. **Every v2 response came back
  `cacheState: hit`.** v2 reused the pages my v1 run had just fetched (same rawHtml sizes).
- **v2 (fresh)**: migrated code with `maxAge: 0` added **only in the test runner**, to force a
  fresh v2 fetch. This proves real v2 fetching, `waitFor` and the rawHtml parse.

| Canary | Source | v1 | v2 (cached) | v2 (fresh) |
|---|---|---|---|---|
| Toyota of Hollywood VIN 5YFB4MDE0TP497409 | URL not in tests/docs; guessed URL | 404 VIN mismatch | 404 | 404 |
| Toyota of Hollywood (docs URL, Camry …251034) | stale (sold) | 404 VIN mismatch | 404 | – |
| Toyota of Hollywood Camry …741453 (waitFor path) | fresh | 2 | 4 | 6 |
| Mercedes-Benz of Tampa GLE 350 (log URL, expected 33) | stale: page now shows a GLB 250 | 2 | 2 | – |
| Mercedes-Benz of Tampa EQE 350+ (log URL, expected 33) | stale: page now shows a GLB 250 | 2 | 2 | – |
| Mercedes-Benz of Tampa 2021 GLE 350 (wisVehicle) | fresh | **37** | **37** | **37** |
| Mercedes-Benz of Tampa 2020 C-Class (wisVehicle) | fresh | 1 | 1 | 1 |
| Taverna Chrysler (docs/test URL) | stale: shows a 2022 Pacifica | 2 | 2 | – |
| Taverna Chrysler 2022 Pacifica (wisVehicle) | fresh | **36** | **36** | **36** |
| Coral Springs Honda (docs URL) | stale (site replatformed) | 404 VIN mismatch | 404 | – |
| Coral Springs Honda 2024 HR-V | fresh | 10 | 10 | 11 |
| hustoncadillac.com (record only) | – | 404 no vehicles | 404 | – |
| infinitioftampa.com (record only) | – | 404 VIN mismatch | 404 | – |

- No canary went below its v1 baseline.
- The wisVehicle rawHtml counts are identical (37, 36, 1).
- The LLM-picked counts (Toyota, Coral Springs) vary from run to run, as earlier logs show. All of
  them went up or stayed the same.
- The "expect 33" Mercedes pages no longer show those cars, so 33 could not be reproduced on v1
  either. The fresh Mercedes page shows the same full-gallery behaviour (37 = full gallery).
- Toyota `waitFor`: sent on v2 (request keys `formats, maxAge, url, waitFor`) and returned the
  vehicle with 6 photos. It works the same as on v1.
- Every v1 and v2 response: `proxyUsed: basic`, `creditsUsed: 5`, top-level `success: true`.
- The full v1 baseline with the first 3 image URLs is in `FIRECRAWL_V2_BASELINE.md`. That file is
  deliberately not committed.

## Risks (flagged, NOT changed: the guide does not require these)

1. **Caching is on by default in v2. Decision needed before deploy.** v1 `maxAge` defaulted to 0
   (no cache). v2 defaults to 172800000 ms (2 days), and this was confirmed live: every v2 canary was a
   cache hit. Effects in production:
   - A sold car's page can still be served from cache for up to 2 days.
   - A price change can show the old price for up to 2 days.
   - The "VIN mismatch = probably sold" message would trigger less often.
   - A user who retries to get more photos gets the same cached result.
   - Cache hits still cost 5 credits, so the cache saves no money here.
   - To keep v1 behaviour, add `"maxAge": 0` to `fc_payload`. That is a one-line change, and the
     "v2 (fresh)" column shows it works.
2. **Proxy default.** v2 defaults `proxy` to `auto` (v1 used `basic`). We don't set `location`, so
   the guide requires no change. Every canary reported `proxyUsed: basic`. If a dealer site blocks
   basic, `auto` may retry with the enhanced proxy, which costs more credits.
3. **Timeout.** v2's server-side scrape timeout is 60 s by default (v1: 30 s). Our own HTTP timeout
   is also 60 s. On a very slow page our `requests.post` may now time out first. That raises an
   uncaught `ReadTimeout`, so the client gets a bare 500 instead of the 502 it got before. No canary
   came close (slowest: 33 s).
4. **Docs are stale.** `docs/ENDPOINT_CONTRACT.md` and `docs/STATE.md` still quote `/v1/scrape` and
   `data.extract`. They were left unedited to keep this change migration-only.
5. **v2 errors.** v2 error bodies now include `success:false` and `code`. We only read the status code
   plus the first 400 characters of the body, so nothing breaks. The text in the 502 detail looks a
   little different.

## Rollback

- **Fastest:** in the Render dashboard, open the API web service → Deploys → pick the deploy before
  this one → "Rollback to this deploy". Note: after 2026-12-10 15:00 UTC, a v1 deploy will get
  HTTP 410 from Firecrawl, so rollback only helps before then.
- **Code:** `git checkout main` (unchanged), or `git reset --hard pre-firecrawl-v2` on a branch, or
  `git revert <commit>` once merged. The tag `pre-firecrawl-v2` marks the last v1 commit (`88e54c3`).
