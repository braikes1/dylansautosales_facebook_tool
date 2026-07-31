# VIN-Mismatch Explicit Error — `/fb/scrape_url` — 2026-07-30 22:13 EDT

**Branch:** `main` · **HEAD at start:** `cd013b5` (docs: add mobile-client API contract)
**Follow-up to:** `SESSION_LOGS/2026-07-30_2156_arrigo-diagnosis.md`

## Problem

The diagnosis found that Arrigo VDP "failures" were actually stale/sold-vehicle URLs:
FireCrawl returns HTTP 200 with a generic dealership-homepage shell, and the LLM extractor
scrapes marketing-banner text into bogus "vehicles". `/fb/scrape_url`'s vehicle-selection
logic then **silently fell back to `vehicles[0]`** whenever the target VIN wasn't found among
the extracted vehicles — so the caller got the wrong vehicle (e.g. a hallucinated "Jeep
Cherokee") with no indication anything was wrong, instead of a clear "this listing is gone"
signal.

A second, pre-existing gap: the fallback logic only ever matched on **client-supplied**
`body.vin` — and the extension never sends that field (`service_worker.js:129` posts only
`{ url: detailUrl }`). So in production the VIN-match branch was dead code; every call fell
straight to `vehicles[0]`, matched or not.

## Fix

Scoped to the VIN-match/fallback block in `POST /fb/scrape_url` (`api/main.py`) — no other
route, extraction logic, or FireCrawl call was touched.

1. Added `_extract_vin_from_url(url)` — parses a 17-char VIN-shaped token
   (`\b[A-HJ-NPR-Z0-9]{17}\b`, case-insensitive) out of the request URL. Returns `None` when
   no such token exists, which is expected and legitimate for dealer platforms that use an
   opaque hash/id in the URL instead of a real VIN (e.g. Dealer.com — see Safety check below).
2. `target_vin` = `body.vin` if the client supplied one, else the URL-parsed VIN.
3. **If `target_vin` is set** (from either source) but no extracted vehicle's `vin` matches
   it → raise `HTTPException(404)` with a message naming the expected VIN and pointing at
   "sold/expired listing" as the likely cause, instead of silently returning `vehicles[0]`.
4. **If no `target_vin` could be determined at all** (neither client-supplied nor
   URL-parseable) → unchanged existing behavior, `vehicles[0]` is returned. This is the
   legitimate no-VIN case (e.g. Dealer.com URLs) and was explicitly left alone per task
   constraints.

## Safety check — does VIN-from-URL parsing risk misfiring on VIN-less URLs?

Verified against every URL type seen in the diagnosis and regression suite:

| URL | Parsed VIN |
|---|---|
| Arrigo (DealerInspire) — VIN in slug | `3C4NJDBN1TT159541` / `3C4NJDBN2TT198610` — correct |
| Holman Honda (DealerInspire) — VIN in slug | `2HGFE2F26TH600118` — correct |
| Taverna (Dealer.com), old domain — opaque hash, no VIN | `None` — correctly not parsed |
| Taverna (Dealer.com), current domain — opaque hash, no VIN | `None` — correctly not parsed |

The Dealer.com hash (`9440ca5dac1824b1018118babab94306`, 32 hex chars) does **not** false-positive
match the 17-char VIN regex: `\b` requires a word/non-word transition, and since the hash is
one uninterrupted run of word characters, no interior 17-char slice is boundary-delimited.
Confirmed empirically (see Verify output below) — the Dealer.com URL parses to `None` and the
endpoint falls through to the existing (unchanged) `vehicles[0]` behavior, not the new error
path. No dealer platform in scope was found where this change could turn a legitimate no-VIN
case into a false error.

## VERIFY

Ran the real `scrape_url()` handler in-process (imported from `api.main`, real FireCrawl call,
same `FIRECRAWL_API_KEY` from `api/.env`), against both URLs from the diagnosis report.

**Case 1 — Arrigo, stale/sold URL** (`…3c4njdbn1tt159541/`) — expected: explicit error, not a
Jeep Cherokee.

```
HTTPException status_code=404
  detail: FireCrawl extracted vehicle data from this URL, but none of it matches VIN
  3C4NJDBN1TT159541 (expected from the request). The page likely no longer shows this
  vehicle (sold/expired listing) rather than the site blocking the scrape.
```

✅ No vehicle data returned, no "Jeep Cherokee" — explicit, client-renderable error instead.

**Case 2 — Arrigo, live URL** (`…3c4njdbn2tt198610/`) — expected: 26 photos, unchanged.

```
SUCCESS (200)
  Year/Make/Model : 2026 JEEP COMPASS
  VIN             : 3C4NJDBN2TT198610
  images count    : 26
```

✅ Matches the diagnosis report's live capture exactly (same VIN, same 26 images).

Note: a first run of Case 2 returned only 3 images (FireCrawl's LLM extraction is
non-deterministic run-to-run on this page — confirmed by immediately re-running the exact
same call twice more, unchanged code, getting 26 both times). This is pre-existing FireCrawl
variance in the untouched extraction path, not something introduced by this fix; flagged here
only for the record, not treated as a regression.

**Regression suite:** `python -m pytest api/test_auth.py api/test_billing.py -q` →
`26 passed`.

## Scope confirmation

```
$ git diff --stat -- api/main.py
 api/main.py | 32 +++++++++++++++++++++++++++++---
```

Diff touches only: the new `_VIN_IN_URL_RE` / `_extract_vin_from_url` helper, and the
VIN-match/fallback block inside `scrape_url()`. No changes to the FireCrawl request, the
`_FC_SCHEMA`, field mapping, image handling, or any other endpoint.

## Not done (out of scope)

- `regression_test.py`'s stale Taverna sentinel (from the diagnosis report) was not touched —
  a separate, previously-flagged issue.
- No client-side (extension) changes — `service_worker.js` still doesn't send `body.vin`;
  this fix relies entirely on URL-parsed VIN for the current extension flow, which is
  sufficient for DealerInspire-style platforms (VIN in URL) but produces no signal (silent
  `vehicles[0]`, unchanged) on Dealer.com-style platforms (opaque hash in URL). Not treated as
  a gap to close here — task scope was the silent-fallback behavior, not universal VIN
  coverage.

---

## Addendum — 2026-07-30 22:31 EDT: fixed the stale `regression_test.py` sentinel

**Task:** `regression_test.py`'s Taverna sentinel URL 404s (flagged as a known follow-up
above and in the diagnosis report) — domain migrated DealerInspire → Dealer.com. Replace with
a current live Taverna URL, and add a live DealerInspire-platform sentinel (Arrigo) so that
platform's coverage isn't lost in the migration.

**Constraint:** only `api/regression_test.py` and its `DEALERS` sentinel list — no other test
or code changes.

### Changes

- Replaced the dead Taverna URL (`tavernacdjr.com/…/2025-Jeep-Wrangler-4xe-NP37834.htm`, 404)
  with a **used** Chrysler Pacifica VDP on the current domain
  (`tavernachryslerdodgejeepramfiat.com/used/Chrysler/2019-Chrysler-Pacifica-…`). A **new**-vehicle
  URL on this platform was tried first (`…/new/Ram/2026-Ram-1500-…`) and worked, but its
  Mileage field flaked between runs — the page shows MPG instead of an odometer reading for
  new stock, and FireCrawl's extractor sometimes returned `""` for that field instead of
  `"N/A"`, non-deterministically failing the checklist's `Mileage` check. The used listing has
  a real odometer reading (`"70,123 miles"`), which is deterministic and doesn't depend on
  extractor phrasing — a more reliable sentinel.
- Added a second sentinel: a live Arrigo CDJR of West Palm Beach VDP (the same DealerInspire
  platform Holman is on, and the live URL already confirmed working in the diagnosis report),
  so DealerInspire-platform coverage isn't lost by moving Taverna off that platform.
- Holman was left untouched (still the canary, still DealerInspire, VIN-in-URL — unaffected).

### VERIFY

```
$ python api/regression_test.py

TESTING: Holman Honda (canary)                          -> [PASS] PASS
TESTING: Taverna Chrysler (sentinel, Dealer.com)         -> [PASS] PASS
TESTING: Arrigo CDJR of West Palm Beach (sentinel, DealerInspire) -> [PASS] PASS

OVERALL: [PASS] BOTH DEALERS PASS
```

Taverna result:
```json
{
  "Mileage": "70,123 miles",
  "VIN": "2C4RC1BG0KR588960",
  "Year": "2019",
  "Make": "Chrysler",
  "Model": "Pacifica",
  "Price": "Not specified",
  "Interior Color": "Toffee/Cognac/Alloy",
  "Exterior Color": "Bright White Clearcoat",
  "Body Type": "Minivan/Van",
  "Condition": "Used",
  "Fuel Type": "Gasoline"
}
images count: 1
```

Arrigo result:
```json
{
  "Mileage": "N/A",
  "VIN": "3C4NJDBN2TT198610",
  "Year": "2026",
  "Make": "Jeep",
  "Model": "Compass",
  "Price": "$25,983",
  "Interior Color": "Black",
  "Exterior Color": "Bright White Clear-Coat",
  "Body Type": "Sport Utility",
  "Condition": "New",
  "Fuel Type": "Gasoline"
}
images count: 26
```

Re-ran the full script an additional time back-to-back: both new sentinels (Taverna, Arrigo)
passed again consistently. The Holman canary itself flaked once on a later re-run (its
`Description` field came back short/generic on one call) — pre-existing FireCrawl LLM
extraction non-determinism already documented in the parent session log, unrelated to this
change, and out of scope (Holman's URL/config wasn't touched).

### Scope confirmation

```
$ git diff --stat -- api/regression_test.py
 api/regression_test.py | 17 +++++++++++++----
```
Diff touches only the module docstring's dealer-list summary line and the `DEALERS` list
entries (Taverna URL/name/expect_make + comment, new Arrigo entry). No changes to `scrape()`,
`_FC_SCHEMA`, `CHECKLIST`, or any other logic in the file.
