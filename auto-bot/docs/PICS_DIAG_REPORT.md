# Pics pull diagnosis: missing pictures and "download failed"

Date: 2026-12-14. Read-only. Backend at `main` = `f500668`. Nothing was changed, committed, pushed or deployed.
This file is the only file written in the repo. The scratch scripts and raw Firecrawl responses are in the
session scratchpad, not in the repo.

## Short answer

- **Your suspicion is right, with one correction.** The picture list comes from Firecrawl's AI extractor
  (`src=llm-extract`) on all 5 pages I tested. It often returns only part of the gallery.
- **The extractor does not stop at a fixed length.** It returns a random-length run from the **start** of
  the gallery. On the same page with the same HTML it gave Greenacres 10 and then 24 of 24, and Toyota 18
  and then 5 of 33.
- **The missing pictures are always the later ones in the gallery.** They are the same kind of URL, size,
  host and HTML attribute as the pictures that came back. Every missing picture was in the text the
  extractor read, so lazy loading is not the cause on these pages.
- **The extractor also damages URLs now and then.** On one run it wrote `automationchevroletcoralgables.com`
  instead of `autonationchevroletcoralgables.com`, and that photo can never download. It also adds pictures
  that are not this car (generic Nissan stock images) and duplicates (a thumbnail of a photo it already had).
- **No pull failed in 10 runs.** I could not reproduce "download failed" for Braman or Greenacres from the
  server side. The likeliest explanations are listed under ranked causes, with how sure I am of each.
- **A fix for 2 of the 5 pages is already written and was never merged.** Commit `61b4fd5` on branch
  `fix/non-dealercom-gallery` adds a DealerOn gallery reader. On the saved pages here it returns AutoNation
  30/30 and Doral Kia 11/11 every time, and 0 (no effect) on the other three sites.

## 1. The path a Pics pull takes

Client (iPull, `Desktop/iPull-sandbox-view` and `iPull-design-foundation`):

1. `app/(tabs)/pull.tsx` `runPull()` calls `lib/api/scrape.ts` `scrapeUrl(url, token)`.
2. `scrapeUrl` sends `POST https://dylansautosales-facebook-tool.onrender.com/fb/scrape_url` with `{url}`
   only (no `vin`). It sets no client timeout of its own.
3. It maps the server's answer to a message: 401 means sign in again; 404 means "sold/expired" (if the detail
   text contains `sold/expired`) or "No vehicle found at that URL"; 502 means "The dealer site did not respond
   as expected"; anything else (including a bare 500) means "Something went wrong pulling that page"; a
   network error means "Can't reach the server".
4. Each photo is saved by `lib/media/download.ts` `downloadPhotoToCameraRoll()`: `File.downloadFileAsync`,
   then `MediaLibrary.saveToLibraryAsync`. If any fail, `components/PullBlock.tsx:85` shows
   "N photos couldn't be saved. Try again. If it keeps happening, the dealer's site may be blocking downloads."
5. "download failed" is not a message the app shows. It is one of the bug-form categories a tester picks
   (`BUG_ERROR_TYPES` in `api/main.py:1300`). So it can mean a failed pull **or** a failed photo save.

Server (`api/main.py`, `scrape_url`, line 438):

| Step | Line | What happens |
|---|---|---|
| Auth | 444 | `_require_jwt`; a bad token is a 401 |
| Request to Firecrawl | 447-469 | `POST /v2/scrape`, `formats: [markdown, rawHtml, {type: json, schema: _FC_SCHEMA}]`, `maxAge: 0`, `proxy: "basic"`. `waitFor: 5000` **only** for `toyotaofhollywood.com` (`_JS_RENDER_DOMAINS`, line 399) |
| HTTP call | 471-479 | `requests.post(..., timeout=60)`, with **no try/except**. A timeout becomes a bare 500, so iPull shows "Something went wrong pulling that page" |
| Firecrawl error | 481-485 | Non-2xx becomes a 502 |
| Bad response shape | 490-496 | No `data.json.vehicles` becomes a 502 and logs `[scrape_url] FireCrawl response structure unexpected` |
| No vehicles | 498-499 | 404 "FireCrawl returned no vehicles" |
| VIN match | 505-524 | VIN from the body or the URL; no match is a 404 "sold/expired"; no VIN at all takes `vehicles[0]` |
| **Picture list, choice 1** | 543-546 | `_extract_dealercom_gallery(rawHtml)` reads Dealer.com's `wisVehicle` JSON. Label `src=wisVehicle` |
| **Picture list, choice 2 (fallback)** | 547-553 | The AI extractor's `vehicle.images`, kept only if it starts with `http` and is not caught by `_is_likely_non_vehicle_image` (blocks `userway.org`, `.svg`, and theme/icon/logo/sprite/spinner/widget path segments). Label `src=llm-extract`. **No dedupe and no count limit on this path** |
| Log | 555-559 | `[scrape_url] url=… \| vehicle=… \| images=N (src=wisVehicle\|llm-extract) \| fields=…` |

Every place a `src=` label is set: `image_source = "wisVehicle"` (546) and `image_source = "llm-extract"`
(553). There are only these two on `main`. The unmerged branch `fix/non-dealercom-gallery` adds a third,
`dealeron-inventoryphotos`. Other log labels in the file (`[main] fields/images raw output`) belong to
`/fb/extract_html`, the Chrome extension's tab-scrape fallback, which iPull does not use.

## 2. What I ran

- A harness that imports `api.main` and calls the real `scrape_url()` handler in-process, with a locally
  signed JWT. Only `FIRECRAWL_API_KEY` was loaded from `api/.env`, and it was never printed. Other keys
  were dummies, so no OpenAI, Supabase or Stripe calls were possible. `requests.post` was wrapped (still
  calling the real one) only to keep a copy of Firecrawl's response for counting. Bytecode writing was off,
  so the tracked `.pyc` was not touched.
- Request options were exactly the app's: `maxAge: 0`, `proxy: "basic"`, plus `waitFor: 5000` on Toyota only.
- 2 runs per page (r1 and r2). Coconut Creek Mazda was skipped (see "What I could not check").
- **Real picture count:** the distinct photos of *this VIN* in the page's raw HTML. Several sizes of the
  same photo count as one. Gallery position is the order of first appearance in the HTML (DealerOn numbers
  its photos `ip/1…n`, which gives the same order).
- Every returned URL was then downloaded (status code and content type), with an iPhone user agent.
- Each page was also fetched directly from this PC, without Firecrawl, to check blocking and to recount.

**Firecrawl use: 10 scrape calls, 5 credits each, 50 credits total.** No other paid calls. Free calls: 5
direct page fetches, about 240 photo downloads (status check only), 16 user-agent checks.

## 3. Results

| Page (platform) | Run | Pictures returned | Real on page | Label | Seconds | HTTP / error | Returned URLs that download |
|---|---|---|---|---|---|---|---|
| Braman Maybach S 580 (Cars Commerce / DealerInspire) | r1 | 24 | 24 | llm-extract | 23.7 | 200 | 24/24 |
| | r2 | 25 (24 + 1 duplicate thumbnail) | 24 | llm-extract | 36.8 | 200 | 25/25 |
| AutoNation Chevy Coral Gables CT5 (DealerOn) | r1 | 30 | 30 | llm-extract | 44.6 | 200 | **29/30**, 1 URL has a typo'd domain |
| | r2 | 30 | 30 | llm-extract | 49.3 | 200 | 30/30 |
| Greenacres Nissan Rogue (Cars Commerce / DealerInspire) | r1 | **10** | 24 | llm-extract | 31.0 | 200 | 10/10 |
| | r2 | 26 (24 + 2 generic Nissan stock images) | 24 | llm-extract | 26.8 | 200 | 26/26 |
| Doral Kia K4 (DealerOn) | r1 | 11 | 11 | llm-extract | 15.2 | 200 | 11/11 |
| | r2 | 11 | 11 | llm-extract | 12.6 | 200 | 11/11 |
| Toyota of Hollywood Tacoma (canary; custom site, `waitFor`) | r1 | **18** | 33 | llm-extract | 28.8 | 200 | 18/18 |
| | r2 | **5** | 33 | llm-extract | 17.0 | 200 | 5/5 |
| Coconut Creek Mazda CX-90 | – | skipped: URL not found | – | – | – | – | – |

Every run: Firecrawl HTTP 200, dealer page status 200, `proxyUsed: basic`, no cache. Our own filter
(`startswith("http")` plus the non-vehicle filter) removed **0** URLs in all 10 runs.

Direct fetch from this PC with no Firecrawl (same real counts where it worked):

| Page | Direct HTTP | Real photos |
|---|---|---|
| Braman | **403** | – |
| AutoNation | 200 | 30 |
| Greenacres | **403** | – |
| Doral Kia | 200 | 11 |
| Toyota | 200 | 33 |

## 4. Which pictures go missing, and what they have in common

- **Greenacres r1, 10 of 24.** Returned: gallery positions 1-10 (position 1 as its "thumbnails/large" size).
  Missing: **positions 11-24, the last 14**. In r2 the same page gave all 24.
- **Toyota r1, 18 of 33.** Missing: **positions 19-33, the last 15** (including the one interior photo, #33).
- **Toyota r2, 5 of 33.** Returned 1-4 and 33. Missing: **positions 5-32**.
- The Firecrawl v2 report from 2026-12-10 ran this same Toyota page 10 times: 2, 33, 5, 3, 4, 5, 10, 5, 3, 2.
  With today's 18 and 5 that is 12 runs, only 1 complete, median 5. The page held the same 33 photos every time.

What the missing pictures share, checked one by one:

| Possible difference | Finding |
|---|---|
| Position in gallery | **Yes. Always the later part of the gallery.** The returned set is a run from the start |
| Different URL pattern or host | No. Same host and naming as the returned ones (`vehicle-images.carscommerce.inc/…/{VIN}/{hash}.webp`; `portphotos.setoyota.com/…/{VIN}/Exterior/{angle}/High\|Low_…Jpeg`) |
| Thumbnail vs full size | No. The missing ones are full size, like the returned ones |
| Lazy loaded / needs scroll or `waitFor` | No, on these pages. All 24 Greenacres photos and all 33 Toyota photos are in the pre-JS raw HTML **and in the markdown the extractor reads**. On Greenacres the returned and the missing photos sit in the same `<img data-src>` lazy attributes |
| A second gallery | No. One gallery per page. The extra "similar vehicles" images use other VINs and did not reach the result |
| Blocked by the site | No. All missing photos download with status 200 |
| Our filter or dedupe | No. 0 removed in 10 runs |

The other AI-extractor defects seen in these 10 runs (222 returned URLs):

- **A rewritten URL.** In AutoNation r1, photo 10 came back as `https://www.automationchevroletcoralgables.com/…`.
  That domain does not resolve, so the photo can never be saved. iPull would show "1 photo couldn't be saved…
  the dealer's site may be blocking downloads", which a tester would report as "download failed".
- **Pictures that are not this car.** Greenacres r2 added 2 generic `stock-images/nissan/…` renders.
- **Duplicates.** Braman r2 returned the same photo twice (full size plus `thumbnails/large`).
- **Junk glued onto URLs.** All AutoNation URLs end in `&width=800%20800w`, the `srcset` width marker
  pasted into the query. They still download today, but only because the server ignores it.

## 5. Possible causes, ranked by evidence

1. **The AI extractor returns only part of long galleries, and the amount changes every run. Strong evidence; main cause of "missing pictures".**
   The same HTML gave 10 then 24 (Greenacres), and 18, 5, and 2-33 over earlier runs (Toyota). It is always
   the start of the gallery. Every missing photo was in the input the extractor read. The same extractor also
   rewrote one URL, added another car's stock images and duplicated a photo. The Mazda report (10 of about 60)
   fits this pattern exactly, but I could not test that page.
2. **DealerOn galleries depend on the extractor even though a fixed reader exists and was never merged. Strong evidence; a process gap more than a code bug.**
   AutoNation and Doral Kia came back complete today (30/30, 11/11), but only because the extractor happened
   to list everything. The earlier DealerOn case (hustoncadillac.com, report `ac12ca68`) returned 1 of 69,
   because the photos were root-relative paths that our `startswith("http")` filter drops. That matches the
   AutoNation "only one picture" report. I could not reproduce the single picture today.
   `_extract_dealeron_gallery` from `61b4fd5` returns 30/30 and 11/11 on all 4 saved DealerOn responses,
   returns 0 on the other 3 sites, and its URLs download with status 200 at full size (216-330 KB vs the
   800-px variants).
3. **The site blocks or slows the scraper. Medium-to-weak evidence; a possible cause of "download failed" on Braman and Greenacres.**
   Both pages answer **403** to a plain request, so they have bot protection. Firecrawl's `basic` proxy got
   through in all 4 runs today. Since the v2 move, `proxy: "basic"` stops Firecrawl's automatic retry with
   its stronger proxy, so a block on a given day would be a 502 ("The dealer site did not respond as
   expected"). Not seen today, so not proven.
4. **Timeouts. Medium-to-weak evidence.** No run timed out. AutoNation took 44.6 s and 49.3 s against the
   60 s `requests` timeout, about 75-82% of it. Add Render's own time and the phone's network, and a slow day
   would raise `ReadTimeout`. That is uncaught, so it becomes a bare 500 ("Something went wrong pulling that
   page").
5. **Our own filtering or dedupe drops pictures. Ruled out for these runs** (0 removed out of 222). It did
   matter in the past for relative DealerOn paths (cause 2).
6. **Lazy loading or a missing `waitFor`. Ruled out for these 5 pages.** Every real photo was already in
   the fetched HTML and markdown. It could still apply to sites I did not test, such as the Mazda page.
7. **The photo download itself (CDN blocking, `.webp`). Weak evidence; not reproduced.** The photo hosts
   returned 200 to every user agent I tried, including Android and iOS app ones. On iOS,
   `expo-media-library` 18.2.1 treats `.webp` as an image and saves it normally. Braman and Greenacres are the
   two `.webp` sites, but nothing I can check here shows `.webp` saving fails. Needs a device test.

## 6. Proposed fix for the top cause

**Stop using the AI for the picture list where the page already lists the gallery. Read it straight from the
raw HTML Firecrawl already returns, the same way the Dealer.com `wisVehicle` fix works. Keep the AI list only
as the last fallback.**

In plain words:

1. **Merge the DealerOn reader** from `61b4fd5` (rebase it onto current `main`; it was cut before the v2
   change). Effort **S**: already written, with 9 tests.
2. **Add a Cars Commerce / DealerInspire reader** (Braman, Greenacres, likely the old Group B dealers). Take
   every `vehicle-images.carscommerce.inc/…/{VIN}/{hash}.webp` in page order, one per hash, full size only.
   Skip `thumbnails/` and `stock-images/`. Effort **S**.
3. **Add a Toyota `portphotos.setoyota.com/…/{VIN}/…` reader**, in page order. Effort **S**.
4. Each reader runs only when its pattern **and the requested VIN** are on the page. Otherwise the code falls
   through to today's behavior. Tag each with its own `src=` label so the logs show which path ran.

Overall effort: **M** (three small readers plus tests). The scratch counter I used for this report already
does steps 2 and 3. It got 24/24 and 33/33 on every saved response.

**Risk: low to medium.**
- Wrong-car photos: guarded by requiring the VIN in the photo path. That is the same guard the DealerOn
  reader uses.
- Dealer platform changes: the reader returns nothing and the AI fallback takes over, so it fails safe.
- No extra Firecrawl cost or options: the data is in the response we already pay for.
- Order: page order, not the AI's.

**How to prove it on these same pages:**
1. Offline and free: replay the 10 Firecrawl responses saved during this diagnosis as test fixtures.
   Expect Braman 24, AutoNation 30, Greenacres 24, Doral Kia 11 and Toyota 33, on **both** runs, with no
   duplicates and no stock images.
2. Check that every URL downloads (status 200, `image/*`).
3. Check that the Dealer.com canaries are unchanged (Taverna Pacifica 36, Mercedes Tampa GLE 37).
4. Live: 2 runs per page (about 50 credits), expecting the same counts with the new `src=` labels.
5. On a phone: pull Braman and Greenacres in iPull and save all photos. This also settles the `.webp` question.

**Does it change pages that work today? Yes, on the three platforms it covers.**
- More photos (the full gallery instead of a partial one).
- Page order instead of the AI's order.
- DealerOn photos switch from the `?…&width=800%20800w` 800-px URLs to clean full-size ones (bigger files).
- The stray stock images and duplicate thumbnails are gone.
- A page where the AI already returned everything gets the same photos, possibly in a different URL form.
- Dealer.com pages (`wisVehicle` runs first) and every other site are byte-for-byte unchanged.

Smaller follow-ups for causes 3 and 4. These are not part of the top fix.
- Catch `requests` timeouts and return a 502 instead of a bare 500 (effort S).
- Consider a Firecrawl `timeout` a little under our own 60 s.
- Make the proxy choice deliberate for sites that 403 (`auto` costs more credits).

## What I could not check

- **The Coconut Creek Mazda CX-90 page.** Its URL is not in this repo, the iPull checkouts, `Desktop/DOMO`,
  `Desktop/DAS Shit`, Obsidian or the local Claude session logs. Only "Toyota of Coconut Creek" appears.
  Skipped, as you asked.
- **The original failures on 2026-12-13 (Braman) and earlier.** I have no Render logs, so I cannot see the
  label, status or time of the tester's real request. I did not query the `bug_reports` table (production
  data, and not needed for this).
- **Which commit Render is running.** I assumed `main` (v2), because v1 stops working after 2026-12-10.
- **Saving photos on a phone.** No device or simulator here, so `.webp` saving and the phone's own network
  timeouts are untested.
- **Run-to-run spread.** 2 runs per page is too few to put a number on how often each page comes back short.
  The Toyota history (12 runs) is the best figure available.
- **No session log** was written to `SESSION_LOGS/` (as `CLAUDE.md` asks), because this job allowed only
  this one file.
