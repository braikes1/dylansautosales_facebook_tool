# Arrigo `/fb/scrape_url` Diagnosis — 2026-07-30 21:56 EDT

**Branch:** `main` · **HEAD:** `cd013b5` (docs: add mobile-client API contract)
**Scope:** Diagnosis only — no code changes, no new deps. Standalone diagnostic scripts
in scratchpad; the app was not modified.

## TL;DR — verdict

The premise "Arrigo VDPs return nothing from `/fb/scrape_url`" **does not reproduce on a
live Arrigo vehicle detail page.** A live Arrigo VDP works end-to-end: FireCrawl fetches it
(HTTP 200, correct vehicle title), the gallery photos are present in the raw HTML, and the
extract returns the right vehicle with **26 images** — actually *more* than the working
Taverna baseline (4 images).

The failure reproduces **only on stale / sold Arrigo VDP URLs.** Arrigo's DealerInspire
platform serves an expired vehicle URL as **HTTP 200 with a generic homepage-style shell**
(no vehicle, no VIN, only marketing-banner images) instead of a 404. FireCrawl succeeds, but
there is no vehicle on the page, so the extractor scrapes banner text and returns bogus
"vehicles" (e.g. 4× "Jeep Cherokee", 1 banner image each). `/fb/scrape_url` then either 404s
("no vehicles") or returns the wrong vehicle with no usable photos → user sees "nothing".

Against the three offered options:

- **(a) FireCrawl blocked / challenged — NO.** FireCrawl returns HTTP 200 for every Arrigo
  URL tested (live and stale); the underlying page fetch `metadata.statusCode` is 200. The
  `captcha`/`cloudflare` strings appear in the raw HTML of **both** Arrigo **and** the working
  Taverna site — they are script tags (Turnstile / reCAPTCHA-for-forms), not a bot wall.
- **(b) FireCrawl returns a shell, vehicle content absent — YES, but only for stale URLs.**
  The shell appears because the vehicle is *gone*, not because a live gallery is JS-gated. On
  a live VDP the gallery photos are in the HTML.
- **(c) HTML has the photos, extraction misses them — NO.** On a live VDP, extraction pulls
  26 photos correctly; on a stale VDP there are no real photos to miss.

So: this is a **stale-URL / expired-vehicle** problem (a variant of (b)), **not** a
FireCrawl block, a live-page JS-shell, or an extraction selector defect. The real bug is that
the tool is feeding FireCrawl expired vehicle URLs and the failure is being read as
"Arrigo is broken."

## How the failure was found

Both `requests` and `WebFetch` get **403** on Arrigo inventory pages (bot-blocked to naive
clients — irrelevant to FireCrawl, which is not blocked). Live VDP URLs were harvested via
FireCrawl on the inventory index. The very first Arrigo URL I tested (pulled from a stale
Google cache, VIN `3C4NJDBN1TT159541`) turned out to be sold — and it reproduced the reported
failure exactly. A freshly-harvested live URL from the same dealer did not.

## Raw capture — VERIFY numbers

Same FireCrawl call as the endpoint (`v1/scrape`, `formats:[markdown,extract]`), plus
`html`/`rawHtml` for raw-payload inspection. "photo-URL grep" = distinct
`https://…\.(jpe?g|png|webp)` URLs.

| Case | FC HTTP | page statusCode | resp bytes | rawHtml bytes | md photo-URLs | extract result | gallery photos? |
|---|---|---|---|---|---|---|---|
| **Arrigo — STALE/sold** (`…159541`) | 200 | 200 | 855,635 | 614,813 | 10 (all banners) | 4 veh, "Jeep Cherokee", VIN **absent** | **NO** — 0 vehicle photos; every image URL is a brand logo / hero banner / promo tile |
| **Arrigo — LIVE** (`…198610`) | 200 | 200 | 2,082,182 | 1,559,565 | 35 | 1 veh, "JEEP COMPASS", VIN **matches URL** | **YES** — 26 photos (`photos.netlook.com`, `vehicle-images.carscommerce.inc`) |
| **Taverna — LIVE** (Ram 1500) | 200 | 200 | 1,944,991 | 1,623,902 | 10 (`pictures.dealer.com`×13) | 1 veh, "Ram 1500", VIN present | **YES** — 4 photos (`pictures.dealer.com/t/tavernacdjrfllccllc/…`) |
| Taverna — sentinel from `regression_test.py` | 200 | **404** | 1,356,645 | 1,209,310 | 7 | 1 veh (hallucinated from URL slug) | error page |

Note the last row: the Taverna sentinel URL hard-coded in `api/regression_test.py`
(`…2025-Jeep-Wrangler-4xe-NP37834.htm`) is now a **404** ("Oops!" page). Also, the Taverna
domain in that file (`tavernacdjr.com`) has migrated to
`tavernachryslerdodgejeepramfiat.com` (Dealer.com / Cox). The regression sentinel is stale
and should be refreshed independently of this issue.

### Stale-Arrigo raw payload — every image URL is site chrome, none is a vehicle photo

```
di-shared-assets…/logos/{chrysler,dodge,jeep,ram}-…-logo.png     (brand logos)
di-uploads-pod5…/2026/03/1920x600-hero-five-year-2-.png          (hero banner)
di-uploads-pod5…/2026/07/104421-WB-ARWF_1920x600-Cherokee.jpg    (promo banner → source of bogus "Cherokee")
di-uploads-pod5…/2026/05/105028-WB-ARWP_600x400-Ram.jpg          (promo tile)
di-uploads-development…/bbb-logo.png, ada-logo2.png              (footer badges)
```
`VIN in rawHtml: False` · `'Cherokee' count: 59` (all from banner filenames/nav).
`metadata.title`: *"Jeep Ram Dealer Boca Raton, Jupiter, WPB FL | Arrigo CDJR of West Palm
Beach"* — the generic dealership title, i.e. not a VDP.

### Live-Arrigo extract (proof the pipeline works)

```
year 2026 · make JEEP · model COMPASS · trim LATITUDE · price $25,983
vin 3C4NJDBN2TT198610  (== URL VIN) · ext Bright White Clear-Coat · int Black
images (26): https://s3.amazonaws.com/photos.netlook.com/auto/US/pic/11992096/AT32285181-*.jpg
```

## The tell (how to distinguish live vs stale programmatically)

- **Live VDP:** `metadata.title` names the specific vehicle *and* the requested VIN appears in
  the raw HTML.
- **Stale/sold VDP:** `metadata.title` is the generic dealership title and the requested VIN
  is absent — even though FireCrawl and the page both return HTTP 200.

## Fix direction (out of scope — not implemented)

Not fixed per task constraints. When a fix is authorized, the target is **stale-URL
detection**, not the scraper selectors. Candidate guards, in `/fb/scrape_url` /
`api/main.py`:

1. If `body.vin` is provided and no extracted vehicle's `vin` matches it, treat as
   not-found (surface a clear "vehicle no longer listed" instead of silently returning
   `vehicles[0]`). The current fallback to `vehicles[0]` is what serves the wrong vehicle.
2. Optionally cross-check `metadata.title` / raw HTML for the requested VIN before trusting
   the extract.
3. Refresh the `regression_test.py` Taverna sentinel (domain + a live VDP) so regressions are
   actually caught; consider adding a live Arrigo VDP as a second sentinel.

## Artifacts (scratchpad, not committed)

- `fc_diag.py` — the diagnostic (FireCrawl call + raw-payload photo grep + bot-wall
  fingerprint scan)
- `harvest_vdp.py`, `taverna_links.py`, `find_arrigo_vdp.py` — live-URL harvesting
- `raw_ARRIGO.json`, `raw_TAVERNA.json` — full FireCrawl responses for the live captures
