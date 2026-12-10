# Firecrawl v1 → v2 migration report

Branch `fix/firecrawl-v2`, from tag `pre-firecrawl-v2` (= `88e54c3`, main). Not pushed. Render not touched.
Deadline: Firecrawl v1 scrape stops 2026-12-10 15:00 UTC (returns HTTP 410).
Guide followed: https://docs.firecrawl.dev/migrate-to-v2 (plus the v2 scrape API reference for defaults).

## Status

- Code is migrated and verified.
- `maxAge: 0` and `proxy: "basic"` are set (approved by Bryan on 2026-12-10).
- No canary shows a steady drop. One single Tacoma round did; see the Toyota section.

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
  Render dashboard (manual deploys, per `docs/STATE.md`).
- `extension/service_worker.js` calls our own `/fb/scrape_url`, not Firecrawl.
- **iPull-design-foundation (read-only check):** no Firecrawl calls. Only `lib/api/scrape.ts` (and
  its test) match on our backend's error text. Those messages were kept unchanged.

## Files changed and why

| File | Change | Reason |
|---|---|---|
| `api/main.py` | `/v1/scrape` → `/v2/scrape` | guide: base URL |
| `api/main.py` | `"extract"` format + `extract` option → `{"type":"json","schema":_FC_SCHEMA}` in `formats` | guide: extract format → json format |
| `api/main.py` | read `data.json` instead of `data.extract` | guide: result reading |
| `api/main.py` | `"maxAge": 0` | keep v1's no-cache behaviour (v2 default is a 2-day cache) |
| `api/main.py` | `"proxy": "basic"` | keep v1's proxy and cost (v2 default is `auto`) |
| `api/test_scrape.py` | URL, json format, `data.json` (manual script would break at the cutoff otherwise) | guide |
| `api/test_scrape_endpoints.py` | mocks use `data.json`; request-shape test checks `/v2/scrape` and the json format; **new tests** `test_firecrawl_cache_is_off` and `test_firecrawl_proxy_is_basic` (each run on a VIN URL, a Dealer.com URL and the Toyota waitFor URL) | tests must fail if either setting is removed |
| `docs/STATE.md` | new section describing the v2 call | doc update |
| `docs/ENDPOINT_CONTRACT.md` | code sample and error table now show the v2 call and `data.json` | doc update |

The new tests were checked both ways:
- With the two lines removed from `main.py`: `6 failed`.
- With the two lines put back: `6 passed`.

Kept as is: `waitFor: 5000` for Toyota of Hollywood, the `rawHtml` request and the wisVehicle parse,
the `fc_resp.ok` → 502 check, the HTTP timeout, all error messages.

**requirements.txt:** `firecrawl-py` **was already in it before this job (unpinned)**. So it is back
to the original line, `firecrawl-py`, and is byte-identical to the tag. This job makes no dependency
change. (The first commit had pinned it to `==4.60.0`; this commit undoes that.)

## Tests

`python -m pytest api/ -q` on `fix/firecrawl-v2`:

```
2 failed, 177 passed, 187 warnings, 14 errors in 6.86s
```

- 177 passed = the earlier 171 + the 6 new maxAge/proxy test cases.
- The same 2 tests fail as on the untouched tag. Both are in `test_usage_status.py`
  (`assert 0 == 58`, `'ok' == 'scrub_quota_exhausted'`) and are unrelated.
- The same 14 tests error as on the tag. All are in `test_usage_concurrency.py`, which needs a local
  Postgres (`role "authenticated" does not exist`).
- The tag itself gives `2 failed, 171 passed, 14 errors`.
- `python -m pytest api/test_scrape_endpoints.py -q` → `53 passed`.

## Canary picture counts (real Firecrawl calls through the real `scrape_url()` handler)

- **v1**: tag code, before any edit.
- **v2 (cached)**: the first commit. It had no `maxAge`, so every response was a cache hit of my v1
  run's page.
- **v2 (fresh)**: v2 with `maxAge: 0`, which is now what the committed code sends.

| Canary | Source | v1 | v2 (cached) | v2 (fresh) |
|---|---|---|---|---|
| Toyota of Hollywood VIN 5YFB4MDE0TP497409 | URL not in tests/docs; guessed URL | 404 VIN mismatch | 404 | 404 |
| Toyota of Hollywood (docs URL, Camry …251034) | stale (sold) | 404 VIN mismatch | 404 | – |
| Toyota of Hollywood Camry …741453 (waitFor) | fresh | 2 | 4 | 6 |
| **Toyota of Hollywood Tacoma …062071 (waitFor, URL from Bryan)** | live | see below | – | see below |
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

- The Dealer.com rawHtml (wisVehicle) counts are identical on v1 and v2 (37, 36, 1).
- The full v1 baseline with the first 3 image URLs is in `FIRECRAWL_V2_BASELINE.md`. That file is
  deliberately not committed.

## Toyota of Hollywood: why the counts move, and the old-vs-new image lists

**How Toyota photos are picked:**
- Toyota of Hollywood is not Dealer.com, so there is no wisVehicle blob.
- The photos the app returns are whatever Firecrawl's AI extractor chooses to list in
  `vehicles[].images` (the "llm-extract" path).
- That choice changes from run to run, even on the identical page.
- The page itself is the same on v1 and v2: in every run, old and new, the rendered `rawHtml`
  held the **same 33 photo URLs** (16 angles × High/Low + 1 interior, all containing the VIN).

### Camry 4T1DAACK0TU741453: 2 (v1) → 4 (v2 cached) → 6 (v2 fresh)

The "v2 cached" run used the exact HTML my v1 run had fetched. The count still changed (2 → 4), so
the change comes from the AI picker, not from fetching or `waitFor`.

Back-to-back re-run, old code (tag, `/v1/scrape`) vs new code (`/v2/scrape`, `maxAge 0`), two rounds:

| Round | Old | New |
|---|---|---|
| 1 | 3 | 3 |
| 2 | 5 | 3 |

URLs that appeared in one list and not the other (path after `…/4T1DAACK0TU741453/`):
- Round 1, old only:
  - `Exterior/67/High_1024x768_…_InBb53iGZEWYOX6J52tQqA.Jpeg`
  - `Exterior/90/Low_1024x768_…_XKnF4D57sEq-33JmBEwHaA.Jpeg`
- Round 1, new only:
  - `Interior/INT_Interior_…_NIDxVIlFskC80HWDKcj-Bg.Jpeg`
  - `Exterior/90/High_1024x768_…_cVg1hu1NnUS01m1jGeaKnA.Jpeg`
- Across both rounds, old only:
  - `Exterior/67/High_…_InBb53…`
  - `Exterior/67/Low_…_ocgZet…`
- Across both rounds, new only:
  - `Interior/INT_Interior_…_NIDxVI…`

**Are they real vehicle photos? Yes, every one.** All 6 distinct URLs returned across the 4 runs:
- are `portphotos.setoyota.com` photos with this car's VIN in the path;
- appear in the page's own HTML;
- answer HTTP 200 `image/jpeg`.

No junk, logos or other cars' photos.

### Tacoma 3TYLB5JN8ST062071 (the URL from Bryan): live, not sold

- The page is live. Every run matched the VIN `3TYLB5JN8ST062071` (no 404).
- The rendered page held the same 33 photo URLs in all 10 runs, old and new.
- So `waitFor` renders the full 33-photo gallery on v2 exactly as on v1. **waitFor was tested on a
  many-photo page.**

Five back-to-back rounds (old = tag `/v1/scrape`, new = `/v2/scrape` with `maxAge 0`):

| Round | Old | New |
|---|---|---|
| 1 | 2 | 5 |
| 2 | **33** | 10 |
| 3 | 5 | 5 |
| 4 | 3 | 3 |
| 5 | 4 | 2 |
| median | 4 | 5 |

Round 1 lists:
- Old only: `Interior/INT_Interior_3TYLB5JN8ST062071__jG_E7xBaUiullTC9QbtfQ.Jpeg`
- New only: `Exterior/67/High_…_1maYti…`, `Exterior/67/Low_…_gj-aiG…`, `Exterior/90/High_…_3wfq2_…`,
  `Exterior/90/Low_…_-1tBaz…`
- Old's extractor also listed 2 Tacoma stock renders from `media.dealeralchemist.com`
  (`C464111_202_Front.png`, `…_Side.png`). They sat on a second, non-matching vehicle entry, not
  the VIN-matched one, so they never reached the app's result. (The existing non-vehicle filter
  would not have caught them: `_is_likely_non_vehicle_image` returns `False` for both.)

Round 2 lists:
- Old returned all 33. New returned 10, all of which are inside old's 33.
- Old only (23 URLs): `Exterior/00`, `112`, `135`, `157`, `180`, `202`, `22`, `225`, `247`, `270`
  and `292` (High + Low each), plus `Interior/INT_Interior_…__jG_E7x…`.
- New only: none.

Across all 10 runs:
- The 33 distinct URLs the app returned are exactly the page's 33 photos.
- All are this truck's VIN photos, and all answer 200 `image/jpeg`.
- No URL from a new run was missing from the old runs' combined set.

**Reading this:**
- Round 2 is the only round where new is below old (33 vs 10). That one old run listed every photo.
- The other 4 old runs gave 2–5, and over 5 rounds the medians are 4 (old) vs 5 (new).
- The same page HTML went into every run.
- So I read round 2 as the AI picker's run-to-run spread, not a v2 regression. Your rule was "any
  canary below its baseline: stop", and round 2 is below on its own, so I am flagging it plainly
  rather than skipping it.

**Pre-existing, not fixed (no bug fixes in this job):**
- On Toyota of Hollywood the app usually returns 2–10 of the 33 photos, even though all 33 are in
  `rawHtml`. This is the same problem the Dealer.com wisVehicle fix solved for Dealer.com sites, and
  it exists on v1 too.

## Other observation: v1 was also reading Firecrawl's cache

- In the Toyota re-runs, the **old** code (`/v1/scrape`, no `maxAge` sent) came back
  `cacheState: hit` whenever a recent copy existed.
- My very first v1 run of each page was `miss`, because no copy existed yet.
- So in practice v1 was not always fetching fresh, despite the v1 docs saying `maxAge` defaults to 0.
- With `maxAge: 0`, every v2 run came back with no cache state, which means a live fetch.
- So the new code is at least as fresh as v1 was.

## Remaining risks

1. **Timeout.** v2's server-side scrape timeout is 60 s by default (v1: 30 s), and our own HTTP
   timeout is also 60 s. On a very slow page, `requests.post` may now time out first. That raises an
   uncaught `ReadTimeout`, so the client gets a bare 500 instead of a 502. Slowest run seen: 33 s.
   Not changed.
2. **v2 error text.** v2 error bodies include `success:false` and `code`. We only read the status
   code plus the first 400 characters, so nothing breaks; the 502 detail text looks a little different.
3. **Credits.** Every scrape cost 5 credits on both v1 and v2, cached or not. `proxy: "basic"` stops
   v2 from quietly using the costlier enhanced proxy.
4. **Stale canaries.** The canary URLs in `api/live_smoke.py` and `docs/STATE.md` point at sold cars
   or a replatformed site. They were not edited (out of scope).

## Rollback

- **Fastest:** in the Render dashboard, open the API web service → Deploys → pick the deploy before
  this one → "Rollback to this deploy". After 2026-12-10 15:00 UTC, a v1 deploy gets HTTP 410 from
  Firecrawl, so this only helps before then.
- **Code:** `main` is unchanged. The tag `pre-firecrawl-v2` (`88e54c3`) marks the last v1 commit.
  Once merged, use `git revert <commit>`.
