# Dealer.com full-gallery photo fix for `/fb/scrape_url`

2026-07-31 00:57 EDT. Branch `main`, started from HEAD `9c67790`
("test: refresh dead regression_test.py Taverna sentinel, add Arrigo sentinel").
Follow-on from `SESSION_LOGS/2026-07-30_0038_mercedes-tampa-diagnosis.md`.

**Result: MB of Tampa VDPs go from 4 photos to all 33.** No new dependencies (stdlib `json`/`re`
only, both already imported). Changes confined to photo sourcing in `scrape_url`.

---

## Format survey first (the "flag and stop" gate)

The task said to stop rather than guess if `wisVehicle.images` varies across dealers in a way one
sample can't settle. I sampled **four** Dealer.com VDPs across **three independent dealer groups**
before writing any code:

| Dealer | Page counter | `wisVehicle.images` | Entry keys | URI host |
|---|---|---|---|---|
| MB of Tampa — GLE 350 | 33 | 33 entries | `alt,id,provider,title,uri` | `pictures.dealer.com` |
| MB of Tampa — EQE 350+ | 33 | 33 entries | `alt,id,provider,title,uri` | `pictures.dealer.com` |
| Taverna Chrysler — Pacifica | 1 | 1 entry | `alt,id,provider,title,uri` | `images.dealer.com` |
| Courtesy Cars — AMG C 43 | 36 | 36 entries | `alt,id,provider,title,uri` | `pictures.dealer.com` |

The format does **not** vary. In all four: `"wisVehicle":{"images":[…]}` with the `"images"` key
exactly **14 characters** after `"wisVehicle"`, entries are objects with a `uri` holding an absolute
`https://` URL, `provider` is `ACTUAL_PHOTO`, and the entry count matches the page's own
`1 of N Photos` counter exactly. No guessing was required, so I proceeded.

Two things the survey changed about the implementation:

- **Do not pin the CDN host.** Taverna serves `images.dealer.com`, the others `pictures.dealer.com`.
  Hardcoding either would silently drop photos.
- **Do not filter by dealer slug.** Courtesy Cars (a different site) legitimately serves photos under
  the `mercedesbenzoftampa` slug — same Asbury group. A slug check would have discarded all 36.

There are two other same-length `"images"` arrays elsewhere in each document (keyed
`id,provider,tags,thumbnail,uri` and `src,thumbnail`). The parser anchors on `wisVehicle` proximity
specifically so those can't be picked up by accident.

## Off-domain leak check — it cannot reach the blob

Asked to filter `crownnissangreenville`-style template strays "if it can appear in the blob too —
check". **Checked: it cannot.** In MB Tampa's rawHtml the stray appears exactly **once**, outside the
gallery blob (it's a site-template asset). Taverna's page contains it **zero** times. Inside all four
blobs: no foreign dealer slug, no `http://` (the stray is insecure-scheme; every blob URI is `https`),
every URI on a `*.dealer.com` image host.

So I did **not** add a speculative slug/domain filter — it would be dead code that risks dropping
legitimate photos (see Courtesy Cars above). The blob is per-vehicle server data, not a template
scrape pool. What the parser does enforce: `http`-prefixed strings only, plus order-preserving dedupe.
The old LLM path is what exposed the stray, and that path is now bypassed on Dealer.com.

---

## What changed — `api/main.py` only

`git diff --stat`: `1 file changed, 101 insertions(+), 5 deletions(-)`

1. **`"formats": ["markdown", "extract"]` → `["markdown", "rawHtml", "extract"]`** so the gallery blob
   is in the response at all. `markdown`/`extract` are untouched and still drive every non-photo field.
2. **New `_scan_json_literal(text, start)`** — string-aware balanced-bracket scanner returning the JSON
   literal at an offset. String-aware so brackets inside `alt`/`title` values can't corrupt the depth
   count. (A plain `\[[^\]]*\]` regex would break on any entry containing `]`.)
3. **New `_extract_dealercom_gallery(raw_html)`** — finds `"wisVehicle"` positions, takes `"images"`
   keys within 6000 chars after one, scans + `json.loads` the array, pulls `uri` from each object
   (bare strings accepted defensively), keeps `http*` only, dedupes preserving order. Returns `[]` on
   any page without the blob.
4. **Photo sourcing in `scrape_url`** — use the gallery when non-empty, else the previous
   LLM-extracted list verbatim. Log line now carries `(src=wisVehicle|llm-extract)`.

Untouched, as required: VIN-match logic, `_extract_vin_from_url`, `_FC_KEY_MAP` field mapping,
`_strip_body_type_suffix`, `_FC_SCHEMA`, and every other route.

---

## VERIFY — output

### 1. Target VDPs, through the real `api.main.scrape_url`

Called the actual endpoint function (not `regression_test.py`'s duplicated copy), with a minted JWT.

```
==============================================================================
MB Tampa GLE 350   (Dealer.com)
[scrape_url] ... | vehicle=2022 Mercedes-Benz GLE 350 | images=33 (src=wisVehicle) | ...
  vehicle : 2022 Mercedes-Benz GLE 350 | VIN 4JGFB4KB8NA665249
  price   :  | mileage: 39,827 miles | ext: Black
  images  : before=4  after=33  expected>=33   [PASS]
  unique  : 33
  first   : https://pictures.dealer.com/m/mercedesbenzoftampa/0348/e1e9a444397e510e7817edab5f87b734x.jpg
  last    : https://pictures.dealer.com/m/mercedesbenzoftampa/0367/b87b9e980cb23683db3c4eaad4e4d94ex.jpg
  non-http entries: 0
  hosts   : ['pictures.dealer.com']
==============================================================================
MB Tampa EQE 350+  (Dealer.com)
[scrape_url] ... | vehicle=2023 Mercedes-Benz EQE 350+ | images=33 (src=wisVehicle) | ...
  vehicle : 2023 Mercedes-Benz EQE 350+ | VIN 4JGGM2BB8PA014371
  price   : Contact for Price | mileage: 35,310 miles | ext: Obsidian Black
  images  : before=4  after=33  expected>=33   [PASS]
  unique  : 33
  first   : https://pictures.dealer.com/m/mercedesbenzoftampa/0758/0016f3f3eeec237b15577929051b9f0fx.jpg
  last    : https://pictures.dealer.com/m/mercedesbenzoftampa/0099/25c20afa6186abdf66b2145b535f05dax.jpg
  non-http entries: 0
  hosts   : ['pictures.dealer.com']
==============================================================================
Taverna Pacifica   (Dealer.com)
[scrape_url] ... | vehicle=2019 Chrysler Pacifica | images=1 (src=wisVehicle) | ...
  vehicle : 2019 Chrysler Pacifica | VIN 2C4RC1BG0KR588960
  price   : Call for Price | mileage: 70,123 miles | ext: Bright White Clearcoat
  images  : before=1  after=1  expected>=1   [PASS]
  unique  : 1
  first   : https://images.dealer.com/autodata/us/color/2019/USC90CRV091E0/PW7.jpg
  non-http entries: 0
  hosts   : ['images.dealer.com']
==============================================================================
Holman Civic       (DealerInspire)
  ERROR: HTTPException: 404: FireCrawl extracted vehicle data from this URL, but none of it
  matches VIN 2HGFE2F26TH600118 (expected from the request). ...
==============================================================================
Arrigo Compass     (DealerInspire)
[scrape_url] ... | vehicle=2026 JEEP COMPASS | images=26 (src=llm-extract) | ...
  vehicle : 2026 JEEP COMPASS | VIN 3C4NJDBN2TT198610
  price   : $25,983 | mileage: Not provided | ext: Bright White Clear-Coat
  images  : before=26  after=26  expected>=26   [PASS]
  unique  : 26
  hosts   : ['s3.amazonaws.com']
```

**Taverna: 1 → 1, not lower.** Its page genuinely has one photo (`1 of 1 Photos`), and it's a
manufacturer color-swatch image (`images.dealer.com/autodata/.../PW7.jpg`), not a real shoot. Now
sourced from the blob (`src=wisVehicle`) rather than the LLM, so it's authoritative rather than lucky.

**Arrigo: `src=llm-extract`** — confirms the fallback fires correctly on non-Dealer.com pages.

### 2. The Holman 404 is pre-existing at HEAD, not caused by this change

Ran the same URL through an unmodified copy of `main.py` extracted via `git show HEAD:./api/main.py`:

```
=== OLD CODE (HEAD 9c67790), Holman sentinel ===
  HTTPException: 404: FireCrawl extracted vehicle data from this URL, but none of it matches
  VIN 2HGFE2F26TH600118 (expected from the request). The page likely no longer shows this
  vehicle (sold/expired listing) rather than the site blocking the scrape.
```

Byte-identical failure before my change. The sentinel URL claims VIN `2HGFE2F26TH600118` but the page
now serves `2HGFE2F51TH607925` — the stale-listing guard from `6d244a7` doing its job. See follow-ups.

### 3. Full `regression_test.py` — all three sentinels pass

First run after the change reported `[FAIL] Price: ''` on Taverna. That is **not** related to this
change: `regression_test.py` imports only `os, sys, json, re, requests, dotenv` — it never imports
`main.py` and carries its own copy of the scrape logic, still on `["markdown","extract"]`. It is the
known non-deterministic-extractor flake already documented in `docs/STATE.md` for this platform (the
Pacifica page shows no price, so the LLM invents a different placeholder each call). Three consecutive
re-runs, all green:

```
--- run 1 ---
TESTING: Holman Honda (canary)                              images count: 1   [PASS] Price: '$29,188'
TESTING: Taverna Chrysler (sentinel, Dealer.com)            images count: 1   [PASS] Price: 'Not Specified'
TESTING: Arrigo CDJR of West Palm Beach (sentinel)          images count: 11  [PASS] Price: '$25,983'
OVERALL: [PASS] BOTH DEALERS PASS
--- run 2 ---
TESTING: Holman Honda (canary)                              images count: 1   [PASS] Price: '$29,188'
TESTING: Taverna Chrysler (sentinel, Dealer.com)            images count: 1   [PASS] Price: 'Not Specified'
TESTING: Arrigo CDJR of West Palm Beach (sentinel)          images count: 10  [PASS] Price: '$25,983'
OVERALL: [PASS] BOTH DEALERS PASS
--- run 3 ---
TESTING: Holman Honda (canary)                              images count: 1   [PASS] Price: '$29,188'
TESTING: Taverna Chrysler (sentinel, Dealer.com)            images count: 1   [PASS] Price: 'Contact Dealer'
TESTING: Arrigo CDJR of West Palm Beach (sentinel)          images count: 26  [PASS] Price: '$25,983'
OVERALL: [PASS] BOTH DEALERS PASS
```

Observed Taverna Price values across five runs: `''`, `'Not Specified'`, `'Not Specified'`,
`'Contact Dealer'`, `'Call for Price'`. Pure extractor non-determinism.

### 4. New path is deterministic (the old one is not)

```
=== determinism: MB Tampa GLE 350, 3 consecutive calls ===
  run 1: images=33  VIN=4JGFB4KB8NA665249  Mileage='39,827 miles'  Ext='Black'
  run 2: images=33  VIN=4JGFB4KB8NA665249  Mileage='39,827 miles'  Ext='Black'
  run 3: images=33  VIN=4JGFB4KB8NA665249  Mileage='39,827 miles'  Ext='Black'
  identical URL lists across runs: True
```

Contrast the Arrigo LLM path above: **26 → 11 → 10 → 26 photos** across runs on an unchanged page.

### 5. Mocked unit tests

```
26 passed, 23 warnings in 2.36s      (api/test_auth.py, api/test_billing.py)
```

---

## Follow-ups (not addressed here — out of the stated scope)

1. **The Holman canary URL is stale.** It 404s through the real endpoint (wrong VIN) while
   `regression_test.py` reports PASS, because the test harness takes `vehicles[0]` and has no VIN
   check. The harness is therefore blind to the exact failure mode `6d244a7` was written to catch.
   Re-harvest the Holman URL, and consider porting the VIN-match into the harness.
2. **DealerInspire photo counts remain LLM-sourced and unstable** (10–26 on the same Arrigo page).
   This fix only makes Dealer.com deterministic. DealerInspire needs its own embedded-payload path.
3. **`regression_test.py` duplicates `scrape_url`'s logic** and so does not exercise this fix at all.
   Left alone per scope, but the drift is now load-bearing — the harness and the endpoint disagree
   about both VIN handling and photo sourcing.
4. **rawHtml increases the FireCrawl response size** (~860 KB–1.5 MB per VDP vs ~30 KB markdown).
   No timeout issues in ~15 live calls at the existing 60 s budget, but it's a real bandwidth cost.
5. `regression_test.py:179` still prints the stale hint "(39 expected for Holman Civic)".
