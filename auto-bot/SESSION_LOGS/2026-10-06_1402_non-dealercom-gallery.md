# Session log — 2026-10-06 14:02 — DealerOn gallery extraction (fix/non-dealercom-gallery)

## Task

`hustoncadillac.com` listings return incomplete photo sets (iPull bug report `ac12ca68`, "Works but didn't grab all the pics"). Find where the full gallery lives, add extraction for it modelled on `_extract_dealercom_gallery`, wired in only where the Dealer.com path doesn't apply. Platform-scoped addition only — do not alter the Dealer.com path or the generic fallback.

## Orient

- This change lives in the **MarketFill backend** repo, not iPull. The task was issued against iPull (whose `main` is at `5ffe3be`), but `_extract_dealercom_gallery` exists only here — iPull is the mobile client and has no gallery-extraction code at all. Confirmed with the user before writing anything; agreed plan was a new branch here for the code, with the iPull branch carrying the session log + `PROJECT_BRIEF.md` note.
- Branch `fix/non-dealercom-gallery` cut from this repo's `main` at `88e54c3`, in its own worktree (`C:/Users/NOBRAIKES/Desktop/marketfill-non-dealercom-gallery`). This repo's `main` checkout was left untouched.

## Diagnosis

The reported URL is still live (HTTP 200, 1.36 MB). Platform is **DealerOn** (46 `DealerOn` markers in the raw HTML; `wisVehicle` count 0, so definitively not Dealer.com — which is exactly why the existing extractor returns `[]` here).

**All 69 gallery photos are already present in the default, non-JS raw HTML** — but only as *root-relative* paths inside responsive `srcset` variants:

```
/inventoryphotos/19146/1gys9gklxtr452630/ip/1..48.jpg    48  interior/exterior
/inventoryphotos/19146/1gys9gklxtr452630/sp/1..21.jpg    21  studio
                 ^dealerId ^VIN (lowercased)  ^type ^index
```

69 unique paths, matching the gallery count observed in the iPull triage exactly. Two consequences:

1. FireCrawl's markdown/LLM extract only ever surfaces the handful rendered as absolute URLs.
2. The generic fallback in `scrape_url()` requires `u.startswith("http")`, so relative paths are discarded outright even if the extractor did return them.

Measured on the real page: the *entire* set of absolute image URLs anywhere in the document that survive `_is_likely_non_vehicle_image` is **7**, of which **6 are site chrome** (brand gradients, a YouTube play button, a skeleton-loader background) and exactly **1** is a real vehicle photo (`ip/1.jpg`, which appears absolute only because the page advertises it as `<link rel="image_src">`). So the practical before/after is **1 real photo → 69**.

**No FireCrawl option is needed.** The data is in the default fetch, and `hustoncadillac.com` is not in `_JS_RENDER_DOMAINS`, so nothing changes for any other site. The task's stop-condition on that did not trigger.

### The trap, and why the pattern is narrow

The page also carries a **similar-vehicles carousel** with 4 other VINs' photos. Those use a 5-segment form with an extra `/thumbs/` segment:

```
/inventoryphotos/19146/1gykncr45tz117357/ip/thumbs/1.jpg     <- other vehicle
/inventoryphotos/19146/1gys9gklxtr452630/ip/1.jpg            <- subject vehicle
```

Counted on the real page: subject VIN → 69 full-size + 1 thumb; the 4 other VINs → 0 full-size, 1 thumb each. The regex requires the numeric index **directly** after the type segment, so thumbnails (and therefore every other vehicle on the page) are excluded *structurally*, not by luck. A naive sweep of all `inventoryphotos` paths would have attached four other Escalades' pictures to this listing.

## Files changed and why

**`auto-bot/api/main.py`** — `+85 lines, 0 deletions` (purely additive; see Verify):
- `_DEALERON_PHOTO_RE` — matches `/inventoryphotos/{dealerId}/{vin}/{type}/{index}.{jpg|jpeg|png|webp}`, index directly after type (so `/thumbs/` cannot match).
- `_DEALERON_TYPE_ORDER` — `{"ip": 0, "sp": 1}`. Unlike Dealer.com's `wisVehicle` JSON array there is no canonical order to preserve, so a deterministic one is imposed: interior/exterior first (the page's own `rel="image_src"` is `ip/1`), then studio, then anything unrecognised, each numerically ascending.
- `_extract_dealeron_gallery(raw_html, page_url, target_vin)` — groups matches by the VIN in the path; prefers the group matching `target_vin` (case-insensitive); if a VIN was expected but isn't on the page, returns `[]` rather than guessing; if no VIN is known at all (platforms using opaque hash URLs), takes the largest group, mirroring how `_extract_dealercom_gallery` picks the longest competing `images` array. Resolves paths against the request URL's own scheme+host (the markup carries no host). Dedupes and orders.
- Call site: one `elif` plus a guarded call. The new extractor is only *invoked* when the Dealer.com blob is absent, so Dealer.com pages pay nothing and behave identically.

**`auto-bot/api/test_scrape_endpoints.py`** — a `_dealeron_html()` fixture helper (realistic `srcset` variants, optional thumbs and other-VIN similar vehicles) and a `TestScrapeUrlDealerOnGallery` class of 9 tests, in the same idiom as the existing `TestScrapeUrlGallery`: full 69-photo extraction, origin resolution, ordering (ip/2 before ip/10), thumbnail exclusion, other-vehicle exclusion, expected-VIN-absent falling back rather than guessing, no-VIN-in-URL taking the largest set, Dealer.com still winning when both sources are present, and a guard that pages with neither source still hit the untouched generic fallback.

Not committed: `auto-bot/api/__pycache__/main.cpython-310.pyc`. It's tracked in this repo but it's a build artifact that churns whenever tests run; this repo's `main` is already sitting with it dirty, so I left it that way rather than adding noise to the diff.

## Decisions

1. **VIN-filtering rather than a dealer-domain allowlist.** `_JS_RENDER_DOMAINS` is an allowlist because `waitFor` costs latency/money per scrape; this extractor costs nothing and is self-gating (it returns `[]` unless `inventoryphotos` paths are present), so keying on the markup shape rather than a hostname means every DealerOn dealer benefits without anyone having to add domains one at a time. The real risk here isn't firing on the wrong site, it's attaching the wrong *vehicle's* photos — hence the VIN grouping.
2. **Return `[]` when a VIN is expected but absent from the page**, rather than falling back to the largest group. On a VDP that has gone stale, the largest group could be some other car entirely; showing a customer the wrong vehicle's photos is worse than showing the two the LLM found.
3. **Largest-group fallback only when no VIN is available at all.** Chose this over returning `[]` because it mirrors existing precedent in this file (`_extract_dealercom_gallery` already picks the longest candidate array) and the subject vehicle's set dominates a VDP by a wide margin (69 vs 1 on the sampled page).
4. **Deterministic ip→sp ordering** (see above) — the alternative, source-order-of-appearance, is unstable because each path repeats across several `srcset` width variants.
5. **Purely additive call-site change** (`elif` + a guarded call) so the constraint "do not alter the Dealer.com path or the generic fallback" is provable by the diff rather than by my assurance: `git diff --stat` is `85 insertions(+)`, zero deletions.

## Problems hit

1. **Could not run the live scraper end-to-end.** There is no `.env` and no `FIRECRAWL_API_KEY` in this environment, and doing so would spend paid FireCrawl credits. Agreed with the user: verify offline now against real saved HTML, and flag the live end-to-end check as outstanding (see Needs review).
2. **Could not fetch a live Dealer.com page for the regression check.** `mboftampabay.com` (the Dealer.com dealer from `SESSION_LOGS/2026-07-30_0038_mercedes-tampa-diagnosis.md`) returns **403** to `curl` even with full browser headers — TLS-level bot fingerprinting, which is precisely why this pipeline uses FireCrawl. I did not attempt to defeat it. Proved the regression two other ways instead: structurally (0 deletions ⇒ the function is byte-identical) and behaviourally (ran *both* worktrees' copies of `_extract_dealercom_gallery` against the repo's own fixture shape and compared output).
3. The full suite has **2 failures + 14 errors** that are pre-existing and environmental (`psycopg2 ... role "authenticated" does not exist`; usage counters needing seeded DB rows). Proved pre-existing by running the identical suite in a throwaway worktree off unmodified `main` — byte-identical totals.

## Verify output

### Existing suite — baseline vs this branch

```
backend main (unmodified, throwaway worktree):  2 failed, 171 passed, 14 errors in 7.00s
this branch:                                   2 failed, 180 passed, 14 errors in 6.71s
```
Exactly +9 passed (the new tests); identical failures/errors. Gallery tests specifically:
```
$ python -m pytest api/test_scrape_endpoints.py -q -k "Gallery or DealerOn"
.................                                                        [100%]
17 passed, 39 deselected in 1.14s
```
(8 pre-existing Dealer.com + 9 new DealerOn.)

### Scope proof

```
$ git diff --stat auto-bot/api/main.py
 auto-bot/api/main.py | 85 ++++++++++++++++++++++++++++++++++++++++++++++++++++
 1 file changed, 85 insertions(+)
```
Zero deletions ⇒ `_extract_dealercom_gallery`, `_scan_json_literal`, the `_WIS_*` constants and the generic `llm-extract` fallback are untouched.

### Before / after on the real reported page

Harness loads the real helpers out of each worktree's `api/main.py` via `ast` (so none of FastAPI/stripe/supabase has to import) and runs them against the saved 1.36 MB page. No key, no network, no cost.

```
A. REPORTED URL (real page, 1363370 bytes)
   https://www.hustoncadillac.com/new-Lake+Wales-2026-Cadillac-Escalade-Platinum+Sport-1GYS9GKLXTR452630

BEFORE  Dealer.com extractor (backend main)      : 0 photos
BEFORE  generic llm-extract path, upper bound    : 7 photos
          - https://cdn.dealeron.com/assets/shared/images/service/block2_bg.png
          - https://cdn.dealeron.com/assets/shared/images/youtube-play-btn.png
          - https://cdn.dlron.us/static/brand-cadillac/homepage/backgrounds/bg-gradient-blue.png
          - https://cdn.dlron.us/static/brand-cadillac/homepage/backgrounds/bg-gradient-gold.png
          - https://cdn.dlron.us/static/brand-cadillac/homepage/backgrounds/bg-gradient-red.png
          - https://cdn.dlron.us/static/industry-automotive/backgrounds/skeleton-background-image.jpeg
          - https://www.hustoncadillac.com/inventoryphotos/19146/1gys9gklxtr452630/ip/1.jpg

AFTER   DealerOn extractor (this branch)         : 69 photos
        first : .../inventoryphotos/19146/1gys9gklxtr452630/ip/1.jpg
        last  : .../inventoryphotos/19146/1gys9gklxtr452630/sp/21.jpg
        by type segment: {"ip": 48, "sp": 21}
        order sane (ip/2 before ip/10)?  True
        only the subject VIN?            True
        any /thumbs/ leaked in?          False
        all absolute on request origin?  True

B. DEALER.COM REGRESSION (wisVehicle blob, repo's own fixture shape)
Dealer.com extractor on backend main   : 33 photos
Dealer.com extractor on this branch    : 33 photos
identical output?                      : True
DealerOn extractor on the same page    : 0 photos  (must be 0)

RESULT: PASS
```

Only 1 of the 7 "before" candidates is an actual vehicle photo; the other 6 are site chrome. Practical before/after is **1 real photo → 69**.

### Extracted URLs are genuinely fetchable

```
200 image/jpeg 40705b  ip/1.jpg
200 image/jpeg 44270b  ip/24.jpg
200 image/jpeg 71000b  ip/48.jpg
200 image/jpeg 59080b  sp/1.jpg
200 image/jpeg 74688b  sp/11.jpg
200 image/jpeg 90472b  sp/21.jpg
```
Out-of-range `ip/99.jpg` → 404, so the set is bounded by what's in the HTML; no index probing or guessing is involved.

## Needs review

1. **How reliable is this selector? Honest assessment: structurally sound, but single-page evidence.**
   - *Strong:* it keys on a path **shape** (`/inventoryphotos/{id}/{vin}/{type}/{n}.ext`), not a CSS class, element nesting, attribute name, or minified JS identifier — the things that break on a theme update. It is self-gating (no `inventoryphotos` paths ⇒ `[]` ⇒ untouched fallback), so a miss degrades to today's behaviour rather than to a wrong result. The VIN filter means even a mis-fire can't attach another vehicle's photos when the VIN is known.
   - *Weak:* **validated against exactly one dealer and one VDP.** I don't know whether `ip`/`sp` are universal DealerOn type segments or Huston-specific, whether other DealerOn dealers serve photos from their own origin vs a CDN host (Huston's `cdn.dealeron.com`/`cdn.dlron.us` carry only theme assets — a dealer whose inventory photos *are* CDN-hosted would produce wrong absolute URLs from my origin-resolution), or whether any DealerOn dealer paginates beyond what the initial HTML contains. Unknown type segments do get included (ordered last) rather than dropped, which is the safer default, but it's untested against a real page.
   - *Recommended follow-up:* run this against 2–3 more DealerOn dealers before treating it as general. The iPull triage's Group B domains (`performancemitsubishidelray.com`, `oceanmazda.com`, `tavernainfinitinorthmiami.com`) are candidates, though all three were serving soft-404 inventory pages at triage time, so fresh active URLs are needed.
2. **Live end-to-end run is outstanding** (agreed with the user). Everything above is offline against real saved HTML. FireCrawl's `rawHtml` for this domain should closely match the `curl` fetch (no `waitFor` applies), but it is a different fetcher and this hasn't been confirmed against the deployed backend. Worth one real scrape of the reported URL once deployed, checking the log line reports `images=69 (src=dealeron-inventoryphotos)`.
3. **`image_source` gained a third value** (`dealeron-inventoryphotos`) in the `[scrape_url]` log line. Nothing parses that field today, but noting it in case any dashboard or log query assumes only `wisVehicle`/`llm-extract`.

## Next task

Not specified. Remaining open from the iPull triage (`SESSION_LOGS/2026-10-04_2250_bug-triage.md` in that repo): bot/WAF-blocked dealers (`chryslerdodgejeepramofmargate.com`, 403), and the flat-404 sold-vehicle case that doesn't carry the `sold/expired` detail wording.
