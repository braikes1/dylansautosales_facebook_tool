# Mercedes-Benz of Tampa — partial photo set from `/fb/scrape_url` (diagnosis only)

Written 2026-07-31 00:38 EDT (continuation of the 2026-07-30 evening session; filename keeps the
`2026-07-30` prefix as requested). Branch `main`, HEAD `9c67790`
("test: refresh dead regression_test.py Taverna sentinel, add Arrigo sentinel").
Working tree clean apart from `api/__pycache__/main.cpython-310.pyc` and untracked `CLAUDE.md`.

**No code changed. No dependencies added.** All measurement was done from throwaway scripts in the
session scratchpad, calling FireCrawl directly with the exact `_FC_SCHEMA` from `api/main.py:266`.

---

## Verdict

**(a) — with an important correction to how (a) is worded in the ticket.**

FireCrawl's static fetch **does** capture every photo. All 33 photo URLs are present in the initial
HTML response. The photos are lost *downstream* of the fetch — but **not** by a selector/pattern/dedup
bug in our code, because `scrape_url` has no image selector at all. `api/main.py:378-379` just reads
whatever `vehicle["images"]` FireCrawl's LLM extractor handed back and filters for `http`:

```python
raw_images = vehicle.get("images") or []
result["images"] = [u for u in raw_images if isinstance(u, str) and u.startswith("http")]
```

The loss happens in two places, both upstream of that line:

1. **Format selection (the big loss: 33 → 6).** `scrape_url` requests
   `"formats": ["markdown", "extract"]` (`api/main.py:313`). The full 33-photo gallery lives in a
   JSON blob inside a `<script>` tag in the HTML. FireCrawl's HTML→markdown conversion only emits
   `![](...)` nodes for real rendered `<img>`/`<a>` elements, so the `<script>`-embedded gallery is
   discarded. Only the handful of photos the carousel renders eagerly survive into markdown.
2. **LLM pick (the small loss: 6 → 4).** The extractor then selects 4 of the 6 dealer-CDN URLs that
   made it into the markdown. One of the 6 it discards is a legitimate MB-of-Tampa photo; the other
   is a stray `http://pictures.dealer.com/c/crownnissangreenville/...` URL from an unrelated dealer
   (site template leakage), which it correctly ignored.

It is explicitly **not (b)**. No XHR, no pagination, no infinite scroll, no "load more" endpoint is
involved in obtaining the URLs. There is no media/gallery XHR endpoint in the page at all — the only
`/media/`-shaped references are static JS bundle paths.

---

## Measured numbers

### VDP 1 — 2022 Mercedes-Benz GLE 350, VIN `4JGFB4KB8NA665249`

`https://www.mboftampabay.com/certified/Mercedes-Benz/2022-Mercedes-Benz-GLE-350-in-Tampa-14977dbeac1827da357610e246eeb398.htm`

| Stage | Photo count |
|---|---|
| Page's own counter (ground truth) | **33** (`<span>1 of 33 Photos</span>`) |
| `wisVehicle.images` array in raw HTML | **33** entries, 33 unique URLs |
| Unique `pictures.dealer.com` URLs anywhere in raw HTML | 69 (incl. other-vehicle / branding assets) |
| ...matching the per-vehicle photo path shape | 35 |
| Rendered `<img src="…pictures.dealer.com…">` tags in raw HTML | 14 tags, **5 unique** |
| `data-src="…pictures.dealer.com…"` (lazy attrs) | 1 |
| Unique `pictures.dealer.com` URLs surviving into **markdown** | **6** (one of which is a foreign dealer's) |
| **Images in FireCrawl's `extract` = what `/fb/scrape_url` returns** | **4** |
| **Photos missed** | **29 of 33** |

All 4 extracted URLs are a strict subset of `wisVehicle.images` (4/4 inside), so nothing hallucinated —
just 29 never offered to the extractor.

FireCrawl transport, for the record:

```
HTTP 200 · metadata.statusCode 200 · response body 945,097 bytes
markdown: 29,701 bytes   rawHtml: 862,328 bytes
```

### VDP 2 — 2023 Mercedes-Benz EQE 350+, VIN `4JGGM2BB8PA014371` (confirms it's not a one-off)

`https://www.mboftampabay.com/certified/Mercedes-Benz/2023-Mercedes-Benz-EQE-350+-in-Tampa-1fceb7e9ac1831ddf3fc5458ef0172b4.htm`

```
HTTP 200 · rawHtml 875,579 bytes · markdown 31,411 bytes
page's own counter                        : 33
wisVehicle.images in raw HTML             : 33 entries / 33 unique urls
unique pictures.dealer.com in rawHtml     : 69
unique pictures.dealer.com in markdown    : 6
rendered <img src> vehicle photos         : 6
EXTRACTED (what /fb/scrape_url returns)   : 4
```

Identical shape: **33 → 6 → 4**. Same 29-photo shortfall.

---

## Where the 33 photos actually live

Inside the initial HTML there is a `wisVehicle` payload whose `images` array holds all 33, as objects
(not bare strings), each carrying `uri` / `alt` / `title` / `id`:

```json
{"alt": "2022 Mercedes-Benz GLE 350 4MATIC SUV", "id": "0",
 "title": "2022 Mercedes-Benz GLE 350 4MATIC SUV",
 "uri": "https://pictures.dealer.com/m/mercedesbenzoftampa/0348/e1e9a444397e510e7817edab5f87b734x.jpg…"}
```

`id` runs `"0"`…`"32"` — a complete, ordered 33-photo set. The only VIN appearing anywhere in that
block is `4JGFB4KB8NA665249`, the vehicle we asked for, so the array is unambiguously this vehicle's
gallery and not a mixed pool.

There is also a sibling `media` array with 66 entries (the same 33 photos at two render sizes), and a
2-entry `images` array elsewhere in the page (hero/thumbnail).

## Does the gallery need interaction?

**For the URLs: no. For the DOM: yes — and that distinction is the whole finding.**

- The 33 URLs are **server-rendered into the initial HTML response**. Nothing needs to be clicked,
  scrolled, or fetched to obtain them.
- The *visible carousel* is lazy: only 5–6 `<img src>` vehicle photos exist as DOM elements on load;
  the rest are swapped in by JS as the user advances the carousel. Lazy-load signals in the raw HTML
  are thin and consistent with this (`data-src` ×30 across the page but only 1 pointing at a vehicle
  photo; no `swiper`/`slick`/`lightbox`/`data-carousel` markers; `loading="lazy"` ×0).

So a browser *would* show more photos after interaction than the DOM initially contains — but that is
a rendering detail, not a data-availability one. **A headless browser / interaction step is not
required to fix this.**

> Caveat, stated plainly: the literal "open it in Chrome and scroll" comparison was **not** performed —
> the Claude-in-Chrome extension is not connected in this session (`tabs_context_mcp` returned
> "Browser extension is not connected"). I substituted the page's own `1 of 33 Photos` counter as
> ground truth, plus the rendered-`<img>`-count vs. `wisVehicle.images`-count split above, which
> answers the same question the browser check was meant to answer. If you want the visual confirmation
> too, that needs the extension reconnected.

---

## Incidental findings (not the bug, but relevant)

- **Plain `requests` is blocked.** A direct `GET` of `mboftampabay.com` with a normal browser UA
  returns **HTTP 403** (408-byte body). FireCrawl gets through fine. Any fix that involves fetching
  the page ourselves rather than through FireCrawl will hit this wall.
- **Platform is Dealer.com** (Asbury-operated; `mboftampabay.com`, not `mercedesbenzoftampa.com` —
  that domain does not resolve). VDP URLs use an opaque hash, **no VIN in the path**, so
  `_extract_vin_from_url` (`api/main.py:258`) returns `None` and `scrape_url` takes the
  `vehicles[0]` branch. Harmless here (one vehicle per page), but it means the VIN-mismatch guard
  added in `6d244a7` is a no-op on this dealer — same known follow-up already noted in `docs/STATE.md`.
- **Same platform as the Taverna sentinel** in `regression_test.py`, which suggests this shortfall is
  a Dealer.com-wide issue, not Mercedes-of-Tampa-specific. Worth measuring Taverna's photo count
  before scoping a fix.
- `regression_test.py:179` prints "(39 expected for Holman Civic)" — Holman is DealerInspire, which
  evidently renders its gallery differently. That 39 is not a contradiction of these numbers.

---

## What a fix would have to address (not implemented)

Recorded for the next session; deliberately not acted on.

1. The gallery URLs are already in FireCrawl's response — they are simply not in the `markdown`
   format that `scrape_url` asks for. Getting at them means changing what formats are requested
   and/or reading the gallery payload directly rather than relying on the LLM to have seen it.
2. Whatever the approach, image collection should stop depending on an LLM's judgement over
   markdown-visible `<img>` tags — that step is where the 6 → 4 loss happens and it is
   non-deterministic.
3. The stray `crownnissangreenville` URL shows a foreign-dealer photo can reach the candidate pool;
   any new collection path needs a filter tied to this dealer/VIN.
