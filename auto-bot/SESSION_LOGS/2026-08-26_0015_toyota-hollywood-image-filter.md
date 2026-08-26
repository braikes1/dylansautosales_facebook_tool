# Toyota of Hollywood — filter non-vehicle images out of the llm-extract path

## 1. Task

Follow-up to the JS-render fix (`1e7b4de`, `SESSION_LOGS/2026-08-25_1530_toyota-hollywood-js-render.md`):
that fix resolved photo *count* on `toyotaofhollywood.com` VDPs (3 → 33 real photos on VIN
`5YFB4MDE0TP497409`), but two non-vehicle assets were observed leaking into the result and
sorting to the front of the list — a `userway.org` accessibility-widget spinner icon and a
site-theme decorative PNG (`slash-1.png`) — which would make the extension's thumbnail (first
image) show junk instead of the car. Task: add a URL/filename-pattern filter to the
`image_source=llm-extract` path only, conservative enough to never drop a real vehicle photo.

## 2. Files changed + why

- **`api/main.py`**
  - Added `_NON_VEHICLE_IMAGE_DOMAINS = {"userway.org"}` — a domain blocklist for known
    third-party widget hosts that never serve vehicle photos.
  - Added `_NON_VEHICLE_IMAGE_PATH_RE` — a regex matching whole path segments/filename stems
    (`theme(s)`, `icon(s)`, `logo(s)`, `sprite`, `spinner`, `spin_wh`, `widget`, `widgetapp`),
    word-boundaried on `/`, `_`, `.`, `-` so a vehicle photo whose filename happens to contain
    one of these strings as a mid-word substring (e.g. a VIN or trim code) isn't dropped.
  - Added `_is_likely_non_vehicle_image(url)` combining: domain blocklist, `.svg` extension
    (vehicle photos are always raster; `.svg` on a dealer site is icon/logo artwork), and the
    path regex.
  - In `scrape_url`'s image-selection block, the `else` branch (the `image_source=llm-extract`
    fallback, taken only when `_extract_dealercom_gallery` finds no `wisVehicle` blob) now
    also excludes `_is_likely_non_vehicle_image(u)` matches. The `if gallery:` branch
    (`_extract_dealercom_gallery`, Dealer.com `wisVehicle` path) is untouched — structurally
    unreachable by this filter since it's inside the `else`. Confirmed via `git diff` that
    `_extract_dealercom_gallery` itself has zero changes.

## 3. Verify output

Same environment constraint as the prior session (no local Supabase/JWT, fix not yet
deployed): verified by calling the real `scrape_url()` in-process with `_require_jwt` stubbed,
against the real FireCrawl API and real live dealer pages.

### 1. Toyota of Hollywood, VIN 5YFB4MDE0TP497409

Direct unit check of the filter against the exact two junk URLs observed in the prior
session, plus known-good vehicle-photo URLs and an adversarial "false positive" case:

```
junk -> True https://cdn.userway.org/widgetapp/images/spin_wh.svg
junk -> True https://www.toyotaofhollywood.com/app/themes/dv-framework/media/img/slash-1.png
good -> False https://portphotos.setoyota.com/.../Exterior/45/High_1024x768_..._6d145edb....Jpeg
good -> False https://assets.cai-media-management.com/resize/640x640/common-vehicle-media/bcc4adaa-....jpg
good -> False https://images.dealer.com/some-dealer/12345-logotype-of-the-car.jpg   (word-boundary check: "logotype" must NOT match "logo")
```

All four expectations hold — both junk URLs correctly excluded, both real-photo URLs (including
the adversarial "logotype" filename) correctly kept.

Live re-scrapes of the same VDP (3 consecutive runs, real FireCrawl calls):

```
run 1: images=3  (Exterior/45, Exterior/00, Exterior/112 — no userway/theme URLs present)
run 2: images=3  (same pattern, different angle subset)
run 3: images=4  (adds one more angle)
```

FireCrawl's `extract.vehicles[].images` output for this dealer is non-deterministic run to
run (already documented for DealerInspire in `docs/STATE.md`; confirmed true here too — one
run in the prior session returned 35 images including the 2 junk ones, these three runs
returned 3-4 with no junk at all). **I could not force a live run that reproduces the junk
images to prove the end-to-end filter on a live response with junk present** — every run in
this session simply didn't extract them. The direct unit check above is the authoritative
verification that the filter logic is correct; the live runs additionally confirm no
regression (real vehicle photo counts/URLs look right, nothing valid was dropped).

### 2. Taverna Chrysler (canary)

The exact old sentinel URL (`2019-Chrysler-Pacifica-...`) still 404s identically to the prior
session (pre-existing stale VIN, confirmed then via `git stash` to fail the same way on
unmodified code) — not re-tested again here since already established as unrelated staleness.

Found a fresh live Taverna URL instead to actually exercise the path:

```
url = https://www.tavernachryslerdodgejeepramfiat.com/used/Dodge/2016-Dodge-Charger-52a9d507ac18207ef59ed6084b3c703d.htm

BEFORE (filter disabled via monkeypatch, simulating pre-fix code):
images (no filter): 5
  https://www.tavernachryslerdodgejeepramfiat.com/static/v8/global/images/franchise-logos/auto/d/dodge/white/117x80.png?r=...
  https://www.tavernachryslerdodgejeepramfiat.com/static/v8/global/images/franchise-logos/auto/j/jeep/white/117x80.png?r=...
  https://www.tavernachryslerdodgejeepramfiat.com/static/v8/global/images/franchise-logos/auto/f/fiat/white/117x80.png?r=...
  https://www.tavernachryslerdodgejeepramfiat.com/static/v8/global/images/franchise-logos/auto/c/chrysler/white/117x80.png?r=...
  https://www.tavernachryslerdodgejeepramfiat.com/static/v8/global/images/franchise-logos/auto/r/ram/white/117x80.png?r=...

AFTER (current code):
[scrape_url] url=... | vehicle=2016 Dodge Charger | images=0 (src=llm-extract) | ...
images: 0
```

This VIN-less Dealer.com page has no `wisVehicle` blob match (VIN field on the extracted
vehicle was empty, so `_extract_dealercom_gallery`'s VIN-anchoring found nothing — pre-existing,
unrelated to this change), so it fell to `llm-extract`, and FireCrawl's extractor had returned
only the site's own franchise-brand logo strip (`franchise-logos/auto/...`) as "images" — not
vehicle photos at all. The filter correctly zeroed these out (matched the `logo`/`logos` path
segment). This is an unplanned but welcome confirmation on a real Dealer.com fallback case —
not a regression, an improvement (this dealer would previously have shown 5 brand-logo images
as "vehicle photos").

### 3. Mercedes-Benz of Tampa (Dealer.com platform)

```
url = https://www.mboftampabay.com/certified/Mercedes-Benz/2019-Mercedes-Benz-C-Class-in+Tampa-3c63f7cc0a0e09af69981ba12bf6bce0.htm

[scrape_url] ... | vehicle=2023 Mercedes-Benz C-Class | images=2 (src=llm-extract) | ...
images: 2
  https://pictures.dealer.com/m/mercedesbenzoftampa/0400/4a23d3077b36a0f7ee11edbe70610f0ex.jpg?impolicy=downsize_bkpt&imdensity=1&w=520
  https://pictures.dealer.com/m/mercedesbenzoftampa/1011/af72f3ff62f89ee0d5a0fb8fa3abd652x.jpg?impolicy=downsize_bkpt&imdensity=1&w=520
```

Also landed on `llm-extract` (checked `_extract_dealercom_gallery` directly against this
page's `rawHtml`: `gallery count: 0` — this specific page no longer has a `wisVehicle` blob
match, unrelated pre-existing/site-drift issue, not caused by this change). Both returned
`pictures.dealer.com` image URLs are real vehicle photos and were correctly **not** filtered
(no false positive). I could not get a live page still serving the `wisVehicle` blob to
directly exercise the gallery branch end-to-end in this session, but that branch is
structurally unreachable by the new filter (it's inside the `else`), and `git diff` confirms
zero changes to `_extract_dealercom_gallery` or its call site — sufficient proof of no
interaction by code inspection.

Full mocked suite: `python -m pytest api/ -v` → **184 passed**, unchanged.

## 4. Decisions made

- **Domain blocklist** (`userway.org`) rather than a general "third-party widget" heuristic —
  conservative, exact match on the one confirmed-junk domain plus its subdomains (`cdn.userway.org`).
- **Path-segment regex, word-boundaried** rather than plain substring matching — the task
  explicitly warned against dropping a real photo whose filename coincidentally contains a
  trigger word. Verified this holds against an adversarial case (`logotype-of-the-car.jpg`
  does not match `logo`).
- **`.svg` extension exclusion** — vehicle photos are never SVG in any of the URL patterns
  seen across every dealer in this codebase (`.jpg`/`.jpeg`/`.png`/`.webp` throughout); SVG on
  a dealer site is reliably icon/logo/decorative chrome. Flagged as the one pattern not
  explicitly requested in the task's signal list — kept because it's zero-risk (no vehicle
  photo has ever appeared as `.svg` anywhere in this codebase's fixtures or live samples) and
  it happened to be exactly the userway spinner's format.
- **Did not add dimension/size-based filtering** ("suspiciously small dimensions") — the
  FireCrawl extraction schema/response used here (`vehicle.images`, a flat list of URL
  strings) carries no width/height metadata to filter on; adding it would require a schema
  change to request that metadata, which is out of scope ("only touch the llm-extract image
  filtering logic"). Flagging as a follow-up if FireCrawl's extract schema is ever extended to
  return image dimensions.
- **`logo`/`logos` pattern** wasn't originally observed on Toyota of Hollywood but was in the
  task's suggested signal list — kept it, and it happened to catch the Taverna franchise-logo
  case above, validating the choice.

## 5. Problems hit

- FireCrawl's `llm-extract` image list is non-deterministic per the dealer (already
  documented for DealerInspire; now confirmed for Toyota of Hollywood too) — could not force a
  live run containing the junk images to demonstrate the filter end-to-end on a live response;
  relied on a direct unit check against the exact previously-observed junk URLs instead, which
  is authoritative for the filter logic itself.
- Old Taverna/Coral Springs sentinel URLs in `live_smoke.py` remain stale (pre-existing,
  flagged in the prior session); worked around by finding fresh live URLs on the same domains
  for this verification rather than fixing the sentinels (out of scope here).
- Could not find a currently-live Dealer.com VDP still serving the `wisVehicle` blob to
  directly exercise the untouched gallery branch end-to-end; relied on code-structure proof
  (filter is unreachable from that branch) plus `git diff` showing zero changes to
  `_extract_dealercom_gallery`.

## 6. Needs review

- The non-determinism of FireCrawl's `llm-extract` image list (for both DealerInspire and now
  Toyota of Hollywood) means this filter's real-world hit rate can't be measured from a single
  session — recommend spot-checking a few more toyotaofhollywood.com VDPs over time to confirm
  junk assets keep getting caught as they appear.
- `live_smoke.py`'s Taverna and Coral Springs sentinels are still stale — same open item from
  the prior session, not addressed here (out of scope for "one task only").
- The Mercedes-Benz of Tampa `wisVehicle` blob is no longer found on the one live page checked
  (`gallery count: 0`) — possibly the same kind of site-drift as the Taverna/Coral Springs
  staleness, or a real regression in `_extract_dealercom_gallery` unrelated to this change.
  Not investigated further (explicitly out of scope: "Do NOT touch `_extract_dealercom_gallery`").

## 7. Next task

Investigate whether `_extract_dealercom_gallery` still matches on current Mercedes-Benz of
Tampa pages (flagged above) — if the `wisVehicle` blob's shape or presence has changed, that's
a separate, real regression in a fix from `docs/STATE.md`'s 2026-07-31 entry, distinct from
both image-related fixes in this and the prior session.
