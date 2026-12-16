# 2026-12-15 00:46 — Pics: read gallery photos from the page HTML, not the AI extractor

Branch `fix/pics-html-readers`, cut from `main` @ `f500668`. Not pushed. Not deployed.
Firecrawl credits used this session: **50** (10 live scrape calls × 5 credits). No other paid calls.

## 1. Task

Stop using Firecrawl's AI extractor (`src=llm-extract`) for the picture list when the page HTML
already lists the photos. Read them from the `rawHtml` Firecrawl already returns, like the Dealer.com
`wisVehicle` fix does. Order of readers: DealerOn, then Cars Commerce, then Southeast Toyota. The AI list
is the last fallback. Page order, no duplicates, no stock images of other cars, only well-formed URLs.
Add a log line per pull and a warning when a reader finds fewer photos than the page shows.
Dealer.com and all other sites unchanged. Background: `docs/PICS_DIAG_REPORT.md`.

## Orient

- Started on `main`, last commit `f500668` (Document POST /bugs in ENDPOINT_CONTRACT.md).
- `git --no-pager branch -a --contains 61b4fd5` → only `fix/non-dealercom-gallery`. **Not on main.**
- The 10 Firecrawl responses saved during the 2026-12-14 diagnosis were on disk at
  `C:\Users\NOBRAIKES\AppData\Local\Temp\claude\s\916430365843\scratchpad\data\r{1,2}_{0..4}_fc.json`
  (about 14 MB). They are **not** in the repo (third-party HTML, 14 MB), and that temp folder can be
  cleared by a reboot.
- `git switch -c fix/pics-html-readers main`, then `git cherry-pick 61b4fd5` → applied cleanly as
  `96dbef5` (DealerOn reader + its 9 tests + its 2026-10-06 session log).

## 2. Files changed and why

| File | Change | Why |
|---|---|---|
| `api/main.py` | `_extract_dealeron_gallery` (from the cherry-pick): same single pass now also reads `data-image-count`; dedupes per (type, number) instead of per raw path string; every URL goes through `_is_wellformed_photo_url`; returns `(photos, declared_count)` | warning needs the page's count; "remove duplicates"; "well-formed URLs" |
| `api/main.py` | New `_is_wellformed_photo_url(url, expected_host)` | https only, exact expected host, no `user@`, port 443 or none, RFC 3986 characters only, valid `%XX` |
| `api/main.py` | New `_read_slotted_gallery` (one regex pass) used by new `_extract_carscommerce_gallery` and `_extract_setoyota_gallery` | the two new platforms share one shape: VIN in an absolute URL on one photo host, numbered gallery slides |
| `api/main.py` | `_HTML_PHOTO_READERS` tuple and the image block in `scrape_url` | Dealer.com first (unchanged), then the three readers in order, then the untouched AI fallback; new `[gallery]` log line and `[gallery] WARNING` line |
| `api/main.py` | `from typing import … Tuple` | return type annotations |
| `api/test_scrape_endpoints.py` | 17 new tests (DealerOn ×4, Cars Commerce ×9, Toyota ×2, log line ×2) + `_cc_html` / `_set_html` fixtures modelled on the real pages | cover counts, page order, thumbnails, stock images, other VINs, malformed URLs, no-VIN fallback, reader order, warning, log line, Dealer.com priority |
| `docs/PICS_DIAG_REPORT.md` | added to git (written 2026-12-14, unchanged) | code comments point at it |
| `SESSION_LOGS/2026-12-15_0046_pics-html-readers.md` | this log | CLAUDE.md |

Not touched: Firecrawl request (`fc_payload`, `maxAge`, `proxy`, `waitFor`, timeout, schema),
`_extract_dealercom_gallery` (byte-identical), `_is_likely_non_vehicle_image`, the AI fallback filter,
the existing `[scrape_url] … (src=…)` log line (only new `src` values appear), `.env`, deploy settings.
No new dependencies.

New `src=` labels: `dealeron-inventoryphotos` (from the cherry-pick), `cars-commerce`, `setoyota-portphotos`.

## 3. Verify output

### Baseline before my edits (main + cherry-pick), full suite

```
2 failed, 198 passed, 227 warnings, 14 errors in 7.15s
```
(the 2 failures are `test_usage_status.py`, the 14 errors are `test_usage_concurrency.py` needing a local
Postgres — both pre-existing, documented in FIRECRAWL_V2_REPORT.md and earlier VERIFY logs)

### Step 1 + 2 — offline replay of the 10 saved responses through the real `scrape_url()` (no network)

`replay.py` swaps `api.main.requests` for a stub returning the saved JSON, calls `main.scrape_url()`,
then checks, independently of main.py's own code: count, duplicates (same picture at any size), stock/other-car
images, well-formed (RFC 3986 chars, https, host = page host or the platform photo host, URL or its path
present verbatim in the page HTML, no `%20`/spaces), and page order (first appearance in the HTML).

```
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   31.2ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.bramanmiami.com/inventory/used-2022-mercedes-be
      log: [scrape_url] url=https://www.bramanmiami.com/inventory/used-2022-mercedes-benz-s-class-maybach-s-580-4matic�-4d-sedan-w1k6x7gb3na111896/ | vehicle=2022 Mercedes-Benz S-Cl
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   34.2ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30 | url=https://www.autonationchevroletcoralgables.com/used-South+Miami-
      log: [scrape_url] url=https://www.autonationchevroletcoralgables.com/used-South+Miami-2021-Cadillac-CT5-Luxury-1G6DW5RK9M0129915 | vehicle=2021 Cadillac CT5 | images=30 (src=d
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  107.7ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.greenacresnissan.com/inventory/new-2026-nissan-
      log: [scrape_url] url=https://www.greenacresnissan.com/inventory/new-2026-nissan-rogue-sv-fwd-crossover-5n1bt3ba2tc892841/ | vehicle=2026 Nissan Rogue SV | images=24 (src=cars
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   14.9ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11 | url=https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0SE10
      log: [scrape_url] url=https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0SE102438 | vehicle=2025 Kia K4 | images=11 (src=dealeron-inventoryphotos) 
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  131.9ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33 | url=https://www.toyotaofhollywood.c
      log: [scrape_url] url=https://www.toyotaofhollywood.com/vehicle/New/2025/Toyota/Tacoma/3TYLB5JN8ST062071/ | vehicle=2025 Toyota Tacoma | images=33 (src=setoyota-portphotos) 
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   32.0ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.bramanmiami.com/inventory/used-2022-mercedes-be
      log: [scrape_url] url=https://www.bramanmiami.com/inventory/used-2022-mercedes-benz-s-class-maybach-s-580-4matic�-4d-sedan-w1k6x7gb3na111896/ | vehicle=2022 Mercedes-Benz Mayb
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   31.9ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30 | url=https://www.autonationchevroletcoralgables.com/used-South+Miami-
      log: [scrape_url] url=https://www.autonationchevroletcoralgables.com/used-South+Miami-2021-Cadillac-CT5-Luxury-1G6DW5RK9M0129915 | vehicle=2021 Cadillac CT5 | images=30 (src=d
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   64.8ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.greenacresnissan.com/inventory/new-2026-nissan-
      log: [scrape_url] url=https://www.greenacresnissan.com/inventory/new-2026-nissan-rogue-sv-fwd-crossover-5n1bt3ba2tc892841/ | vehicle=2026 Nissan Rogue | images=24 (src=cars-co
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   15.0ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11 | url=https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0SE10
      log: [scrape_url] url=https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0SE102438 | vehicle=2025 Kia K4 | images=11 (src=dealeron-inventoryphotos) 
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  129.8ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33 | url=https://www.toyotaofhollywood.c
      log: [scrape_url] url=https://www.toyotaofhollywood.com/vehicle/New/2025/Toyota/Tacoma/3TYLB5JN8ST062071/ | vehicle=2025 Toyota Tacoma | images=33 (src=setoyota-portphotos) 
ALL PASS
```
(The `�` is the `®` in the Braman URL printed to a cp1252 console. The URL itself is unchanged.)
For comparison, the same 10 responses gave 24, 30, 10, 11, 18 / 25, 30, 26, 11, 5 through the AI extractor.

### Scrape test file

```
79 passed, 1 warning in 1.56s
```
(62 before + 17 new.) Mutation check: with the Cars Commerce and Toyota readers switched off in memory,
8 of the 13 new reader/log tests fail and the 5 that test fallback and Dealer.com priority still pass:

```
FAILED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_full_gallery_in_page_order
FAILED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_thumbnail_copy_is_replaced_by_full_size_in_place
FAILED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_stock_images_and_other_cars_are_excluded
FAILED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_warns_when_a_slide_has_no_readable_photo
FAILED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_malformed_and_non_https_copies_are_rejected
FAILED api/test_scrape_endpoints.py::TestScrapeUrlSetoyotaGallery::test_full_gallery_high_and_low_kept_oem_slides_dropped
FAILED api/test_scrape_endpoints.py::TestScrapeUrlSetoyotaGallery::test_other_vehicles_photos_are_excluded
FAILED api/test_scrape_endpoints.py::TestScrapeUrlGalleryLogLine::test_llm_fallback_logs_every_reader_tried
8 failed, 5 passed, 66 deselected, 1 warning in 0.19s
```

### Step 3 — Dealer.com tests, untouched `main` vs this branch

```
== main (f500668):
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_wisvehicle_blob_supplies_the_full_gallery
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_pages_without_the_blob_fall_back_to_llm_images
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_missing_rawhtml_entirely_falls_back_to_llm_images
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_non_http_llm_image_entries_are_dropped
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_gallery_host_is_not_pinned
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_duplicate_gallery_uris_are_collapsed_in_order
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_a_longer_images_array_before_wisvehicle_is_ignored
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_a_longer_images_array_beyond_the_window_after_wisvehicle_is_ignored
8 passed, 45 deselected in 1.27s
== fix/pics-html-readers:
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_wisvehicle_blob_supplies_the_full_gallery
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_pages_without_the_blob_fall_back_to_llm_images
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_missing_rawhtml_entirely_falls_back_to_llm_images
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_non_http_llm_image_entries_are_dropped
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_gallery_host_is_not_pinned
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_duplicate_gallery_uris_are_collapsed_in_order
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_a_longer_images_array_before_wisvehicle_is_ignored
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGallery::test_a_longer_images_array_beyond_the_window_after_wisvehicle_is_ignored
PASSED api/test_scrape_endpoints.py::TestScrapeUrlDealerOnGallery::test_dealercom_blob_still_wins_when_both_are_present
PASSED api/test_scrape_endpoints.py::TestScrapeUrlCarsCommerceGallery::test_dealercom_blob_still_wins
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGalleryLogLine::test_llm_fallback_logs_every_reader_tried
PASSED api/test_scrape_endpoints.py::TestScrapeUrlGalleryLogLine::test_dealercom_logs_without_running_the_new_readers
12 passed, 67 deselected in 1.21s
worktree removed
== diff of _extract_dealercom_gallery main..working tree:
IDENTICAL
```
(`main` was run in a temporary detached worktree in the session scratchpad, removed afterwards.)
The live Dealer.com canaries (Taverna 36, Mercedes Tampa 37, `api/live_smoke.py`) were **not** run:
they are extra Firecrawl calls beyond the 10 approved.

### Step 4 — full backend suite after the change

```
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_three_concurrent_scrubs_against_one_unit_grant_exactly_one
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_naive_implementation_overgrants_proving_the_test_detects_it
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_allowance_exhausts_then_credits_take_over
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_credits_not_touched_when_not_allowed
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_same_request_id_replays_instead_of_double_charging
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_concurrent_retries_of_one_request_id_charge_once
ERROR api/test_usage_concurrency.py::TestGrant::test_purchase_adds_credits_and_writes_a_ledger_row
ERROR api/test_usage_concurrency.py::TestGrant::test_replayed_stripe_event_does_not_double_grant
ERROR api/test_usage_concurrency.py::TestGrant::test_three_concurrent_deliveries_of_one_event_grant_once
ERROR api/test_usage_concurrency.py::TestGrant::test_granted_credits_are_immediately_spendable
ERROR api/test_usage_concurrency.py::TestGrant::test_unknown_user_is_not_granted
ERROR api/test_usage_concurrency.py::TestGrant::test_non_positive_units_raise
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_allowance_and_is_not_repeatable
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_credits_to_balance
2 failed, 215 passed, 261 warnings, 14 errors in 7.21s
```
Baseline 2 failed / 198 passed / 14 errors → 2 failed / 215 passed / 14 errors: +17 passes (the new
tests), the same pre-existing 2 failures and 14 errors, **zero new failures**.

### Step 5 — live, 2 runs per page, real `scrape_url()` (10 Firecrawl calls, 50 credits)

Firecrawl request unchanged (`maxAge 0`, `proxy basic`, `waitFor 5000` on Toyota only).

```
l1 {'i': 0, 'secs': 18.5, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'cars-commerce', 'n_images': 24}
l1 {'i': 1, 'secs': 25.2, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'dealeron-inventoryphotos', 'n_images': 30}
l1 {'i': 2, 'secs': 18.6, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'cars-commerce', 'n_images': 24}
l1 {'i': 3, 'secs': 13.0, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'dealeron-inventoryphotos', 'n_images': 11}
l1 {'i': 4, 'secs': 15.6, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'setoyota-portphotos', 'n_images': 33}
l2 {'i': 0, 'secs': 18.1, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'cars-commerce', 'n_images': 24}
l2 {'i': 1, 'secs': 16.8, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'dealeron-inventoryphotos', 'n_images': 30}
l2 {'i': 2, 'secs': 23.9, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'cars-commerce', 'n_images': 24}
l2 {'i': 3, 'secs': 11.1, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'dealeron-inventoryphotos', 'n_images': 11}
l2 {'i': 4, 'secs': 12.4, 'endpoint_status': 200, 'detail': '', 'firecrawl_http': 200, 'page_status': 200, 'proxy': 'basic', 'credits': 5, 'src': 'setoyota-portphotos', 'n_images': 33}
```

Checked against each live page's own HTML, then every URL downloaded (iPhone user agent):

```
l1 0 real 24 returned 24 unique 24 dupes 0 sizes {'full': 24} unknown(stock/other) 0 not_verbatim 0 missing 0
l1 1 real 30 returned 30 unique 30 dupes 0 sizes {'full': 30} unknown(stock/other) 0 not_verbatim 0 missing 0
l1 2 real 24 returned 24 unique 24 dupes 0 sizes {'full': 24} unknown(stock/other) 0 not_verbatim 0 missing 0
l1 3 real 11 returned 11 unique 11 dupes 0 sizes {'full': 11} unknown(stock/other) 0 not_verbatim 0 missing 0
l1 4 real 33 returned 33 unique 33 dupes 0 sizes {'full': 33} unknown(stock/other) 0 not_verbatim 0 missing 0
   l1 0 [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.bramanmiami.com/inventory/u
   l1 1 [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30 | url=https://www.autonationchevroletcoralgables.c
   l1 2 [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.greenacresnissan.com/invent
   l1 3 [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11 | url=https://www.doralkia.com/new-Miami-2025-Kia-
   l1 4 [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33 | url=https://www
l2 0 real 24 returned 24 unique 24 dupes 0 sizes {'full': 24} unknown(stock/other) 0 not_verbatim 0 missing 0
l2 1 real 30 returned 30 unique 30 dupes 0 sizes {'full': 30} unknown(stock/other) 0 not_verbatim 0 missing 0
l2 2 real 24 returned 24 unique 24 dupes 0 sizes {'full': 24} unknown(stock/other) 0 not_verbatim 0 missing 0
l2 3 real 11 returned 11 unique 11 dupes 0 sizes {'full': 11} unknown(stock/other) 0 not_verbatim 0 missing 0
l2 4 real 33 returned 33 unique 33 dupes 0 sizes {'full': 33} unknown(stock/other) 0 not_verbatim 0 missing 0
   l2 0 [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.bramanmiami.com/inventory/u
   l2 1 [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30 | url=https://www.autonationchevroletcoralgables.c
   l2 2 [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24 | url=https://www.greenacresnissan.com/invent
   l2 3 [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11 | url=https://www.doralkia.com/new-Miami-2025-Kia-
   l2 4 [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33 | url=https://www
0 https://www.bramanmiami.com/inventory/used-2022-mercedes-ben -> {(200, 'image/webp'): 24}
1 https://www.autonationchevroletcoralgables.com/used-South+Mi -> {(200, 'image/jpeg'): 30}
2 https://www.greenacresnissan.com/inventory/new-2026-nissan-r -> {(200, 'image/webp'): 24}
3 https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0 -> {(200, 'image/jpeg'): 11}
4 https://www.toyotaofhollywood.com/vehicle/New/2025/Toyota/Ta -> {(200, 'image/jpeg'): 33}
0 https://www.bramanmiami.com/inventory/used-2022-mercedes-ben -> {(200, 'image/webp'): 24}
1 https://www.autonationchevroletcoralgables.com/used-South+Mi -> {(200, 'image/jpeg'): 30}
2 https://www.greenacresnissan.com/inventory/new-2026-nissan-r -> {(200, 'image/webp'): 24}
3 https://www.doralkia.com/new-Miami-2025-Kia-K4-LXS-3KPFT4DE0 -> {(200, 'image/jpeg'): 11}
4 https://www.toyotaofhollywood.com/vehicle/New/2025/Toyota/Ta -> {(200, 'image/jpeg'): 33}
```
All 244 returned URLs: HTTP 200, `image/*`. The warning never fired (correct: every reader found what
the page shows). Mazda page skipped (no URL).

Firecrawl settings untouched, checked on the diff:
```
Firecrawl-related lines changed:
+# this needs no FireCrawl waitFor/option change — nothing changes for any
+# waitFor via _JS_RENDER_DOMAINS). Photos:
```
(both are comment lines.)

## 4. Decisions

1. **URL validation applies to reader output only, not to the AI fallback.** The task asks both for
   "every returned URL well-formed" and "all other sites exactly as before". Validating the AI list too
   would change other sites (e.g. drop `http://` photos they get today). So the AI fallback is
   byte-identical, and it can still return a damaged URL (like the `automation…` typo from the
   diagnosis) on sites with no reader. Flagged under needs review.
2. **"The page shows" = gallery slides minus slides that clearly show something else.**
   DealerOn declares the car's own count (`data-image-count`). Cars Commerce and Toyota declare only the
   whole slider, and that includes stock slides (Greenacres 26 = 24 + 2 Nissan stock images; Toyota 58 =
   33 + 25 OEM marketing slides). Comparing against the raw total would warn on every pull of those pages.
   So a slide is subtracted only when its image is positively another picture (stock path or another
   host). A placeholder or unreadable slide still counts, so a real lazy-load shortfall still warns.
   Read in the same single regex pass.
3. **The new readers require a VIN** (from the request or URL). Without one they return nothing and the
   page goes to the next reader / AI fallback as before. The DealerOn reader keeps its tested no-VIN rule
   (largest photo set).
4. **DealerOn order stays numeric (ip 1..n, then sp).** On all 10 saved pages this equals page order
   (`page_order=True` above), and the existing tests pin it.
5. **Toyota High and Low are both kept.** Same 1024×768 size, different camera heights: different photos.
   This matches the 33 the page shows.
6. **A thumbnail-only first appearance is upgraded in place** to the full-size URL when the page has
   one, so photo 1 stays first (Cars Commerce lists photo 1 first as an `og:image` thumbnail).
7. **New `[gallery]` log line kept separate** from the existing `[scrape_url] … (src=…)` line, so
   anything reading that line is unaffected. It also lists every reader tried with its count.
8. **Dealer.com pages skip the new readers entirely** (`tried=-`), so they cost no extra parsing.
9. Each new reader is one `finditer` over the HTML (O(n)). Measured 15–132 ms per pull on 1–2.4 MB pages.
10. `docs/PICS_DIAG_REPORT.md` is committed with this change because the new code comments point to it.

## 5. Problems

- **My first mutation check was invalid.** It imported `api.main` before the test file set its dummy
  `JWT_SECRET`, so every request was a 401 and all 13 tests "failed" for the wrong reason
  (`KeyError: 'images'`). Re-ran with the test env set first; the valid result is above.
- **The repo's post-commit hook ran on the cherry-pick commit.** `.git/hooks/post-commit` +
  `.verify.conf` start a headless Claude verifier on every commit. It re-ran the test suite (rewriting the
  tracked `api/__pycache__/main.cpython-310.pyc`, which was already modified before this session) and
  wrote `SESSION_LOGS/2026-12-15_0035_96dbef5_VERIFY.md` (verdict BLOCKED: no `ACCEPTANCE.md`). Neither
  file is committed here. The hook will run again on this commit.
- The page-declared slider totals include stock slides (decision 2).

## 6. Needs review

- **Platforms, not single dealers.** The Cars Commerce reader applies to every Cars Commerce /
  DealerInspire VDP and the Toyota reader to every page carrying `portphotos.setoyota.com` photos of the
  VIN (all Southeast Toyota dealers not on Dealer.com). Verified live on 2 + 2 + 1 dealers only.
  If a platform changes its markup, the reader returns 0 and the AI fallback takes over as today (fail safe).
- **A reader that finds only a few photos still wins over the AI list** (as the task specifies: the AI
  list is used only when every reader returns zero). Checked by hand: a Cars Commerce page whose slides
  are all placeholders and whose only photo is the `og:image` thumbnail returns 1 photo, with
  `[gallery] WARNING … found 1 photos but the page shows 3`. On the pages tested the whole gallery is
  in the HTML, so this did not happen. If a site ever moves its gallery to JavaScript-only, users
  would get 1 photo where the AI list might have given several. The warning is the signal to watch.
  Possible later rule (your call): fall back to the AI list when a reader finds fewer than half of what
  the page shows.
- **The AI fallback is unchanged** and can still return partial lists or damaged URLs on other platforms
  (decision 1). Coconut Creek Mazda (10 of ~60) is still untested: send its URL.
- **Bigger results.** Pages on these platforms now return full galleries (e.g. Toyota 33 instead of
  2–18) and DealerOn returns full-size originals (about 216–330 KB each instead of 800-px copies).
  More photos per pull also means more photos a user could choose to scrub (scrub is metered per photo).
- **Dealer.com live canaries not re-run** (not in the approved 10 calls). Code path is byte-identical and
  its tests pass identically on main and this branch.
- The 10 saved Firecrawl responses live only in a temp folder. If you want them as permanent test fixtures,
  they would need trimming (14 MB of third-party HTML) first.
- Merging: this branch contains the cherry-pick (`96dbef5`) of `61b4fd5`. `fix/non-dealercom-gallery`
  is untouched and can be deleted after merge.

**"Download failed" (not fixed here, notes only):** in 10 live pulls nothing failed and all 244 photo
URLs downloaded. On the three covered platforms the photo URLs now come straight from the page and are
validated, so the one confirmed path from the diagnosis (the AI rewriting a host to `automation…`, which
iPull reports as "couldn't be saved") can no longer happen there. It can still happen on other sites.
Pull times today were 11–25 s (the diagnosis saw up to 49 s against the 60 s timeout).

## Lesson

The non-obvious risk was the warning. "Fewer photos than the page shows" sounds like one comparison, but
two of the three platforms count stock images in their gallery total. A warning built on that total would
fire on every Greenacres and Toyota pull, and a warning that always fires teaches everyone to ignore the
one time it matters. Check what a page's own number actually counts before alerting on it.

**Try writing yourself:** a test in `TestScrapeUrlCarsCommerceGallery` for a page whose gallery slides
are all placeholders and whose only photo is the `og:image` thumbnail. `_cc_html(0, placeholder_slides=3)`
builds it. Assert what really happens today (checked by hand): 1 photo comes back (the thumbnail) and
the log says `[gallery] WARNING reader=cars-commerce found 1 photos but the page shows 3`. Writing it
pins down the risk in "Needs review" below, so a later change to it is deliberate.

## 7. Next task

1. Review and merge `fix/pics-html-readers` into `main`, then a manual Render deploy. After it, run
   `api/live_smoke.py` (billed) to confirm Dealer.com canaries.
2. Send the Coconut Creek Mazda CX-90 URL so its platform can be checked (it may need its own reader).
3. "Download failed": a device test saving Braman/Greenacres `.webp` photos in iPull, and catching
   `requests` timeouts as 502 instead of a bare 500 (separate task).

---

# Follow-up (2026-12-15) — under-half fallback rule, and tests that survive a reboot

Same branch. No live Firecrawl calls (0 credits).

## What changed

| File | Change | Why |
|---|---|---|
| `api/main.py` | In the reader loop of `scrape_url`: if a reader finds fewer than half of the photos the page shows (the same `page_shows` count the warning uses), log `[gallery] WARNING reader=X found N photos, under half of the M the page shows; treating it as failed` and go on as if it had found none. Exactly half or more keeps the reader. `tried=` marks it `X:N(under-half)`. | Task 1. Closes the risk listed in "Needs review" above: a Cars Commerce page with only the `og:image` thumbnail in its HTML now uses the AI list instead of returning 1 thumbnail. |
| `api/test_scrape_endpoints.py` | 6 tests, `TestScrapeUrlUnderHalfFallback`: 1 of 24 falls back, 11 of 24 falls back, 12 of 24 keeps the reader (with the normal shortfall warning), 24 of 24 keeps it with no warning, 0 of 24 falls back, thumbnail-only Cars Commerce page (1 of 24) falls back | Task 1 |

## Decisions

- **"Treated as failed" works exactly like "found zero"**: the next reader is tried, then the AI list. On
  a real page only one platform's reader matches, so in practice that means the AI list.
- **Applies only when the page declares a count.** With no declared count there is nothing to compare
  against, so any photos found keep the reader, as before.
- **Task 2: nothing copied into the repo.** None of the new tests read the Temp folder. They build their
  HTML in code (`_cc_html`, `_set_html`, `_dealeron_html`). Proved by renaming the whole Temp scratchpad
  folder away and running them (output below).
- **The offline replay of the 10 real pages does still need the Temp files.** They are about 14 MB, over the
  5 MB limit, so they were not copied. After a reboot the unit tests keep working; the replay would need
  the pages fetched again (50 credits) or trimmed fixtures.

## Verify output

Offline replay of the 10 saved responses through `scrape_url()` with the new rule (no network):

```
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   31.1ms
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   33.3ms
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  105.5ms
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   15.4ms
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  131.3ms
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   31.0ms
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   32.7ms
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   63.9ms
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   15.2ms
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  131.3ms
ALL PASS
```

Reader tests with the Temp folder renamed away (`scratchpad` → `scratchpad_hidden`, restored afterwards):

```
### TEMP FOLDER HIDDEN: gone
PASSED TestScrapeUrlUnderHalfFallback::test_1_of_24_falls_back_to_llm_images
PASSED TestScrapeUrlUnderHalfFallback::test_11_of_24_falls_back
PASSED TestScrapeUrlUnderHalfFallback::test_12_of_24_keeps_the_reader
PASSED TestScrapeUrlUnderHalfFallback::test_24_of_24_keeps_the_reader_without_a_warning
PASSED TestScrapeUrlUnderHalfFallback::test_0_of_24_falls_back
PASSED TestScrapeUrlUnderHalfFallback::test_thumbnail_only_cars_commerce_page_falls_back
(+ the 26 other DealerOn / Cars Commerce / Toyota / log-line tests, all PASSED)
32 passed, 53 deselected in 1.33s
```

Full backend suite, also with the Temp folder hidden:

```
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py  (the same 14 as before, needs a local Postgres)
2 failed, 221 passed, 273 warnings, 14 errors in 7.15s
```
Before this follow-up: 2 failed, 215 passed, 14 errors. Now +6 passes (the new tests), zero new failures.

## Superseded by this follow-up

- "Needs review: a reader that finds only a few photos still wins over the AI list" → fixed by the rule above.
- "Try writing yourself" above described today's 1-photo result for the thumbnail-only page; that page now
  falls back. **New exercise instead:** a test that a page with 10 photos and **no** declared count keeps
  the reader even though nothing can be compared. Hint: `_dealeron_html(10, 0)` has no `data-image-count`,
  and the `[gallery]` line should say `page_shows=unknown`.

---

# Follow-up 2 (2026-12-16): fixes for the review of 2da9fe3

Same branch. No live calls, no Firecrawl changes, no new dependencies, not pushed.
Input: `2026-12-15_pics-html-readers_REVIEW.md` and `2026-12-15_2357_2da9fe3_VERIFY.md`.

## What changed (`api/main.py` gallery code and `api/test_scrape_endpoints.py` only)

| Item | Change |
|---|---|
| 1. Weak reader rule (M1, M3, VERIFY 1 and 3) | New `_pick_gallery`. Expected count = the page's declared count, else the AI list's length. Under half: the AI list is used only if it is longer, else the reader's photos stay. Zero photos: AI list. Always a `[gallery] WARNING` with reader and counts. |
| 1, continued (M1 cause) | A declared count of 0 is treated as no count. A slide whose image URL contains this car's VIN counts as this car's even in an unknown folder. One picture on more than half of the slides is a placeholder, so those slides count. |
| 1, comment | `_ai_photo_list` says the AI list's URLs are not validated (existing behavior). |
| 2. DealerOn VIN (M2) | VIN from the request or page URL, else from the AI result (only if it is a real 17-character VIN). None: reader skipped, logged as `no-vin`. "Largest photo set" is gone. |
| 3. No crashes (L4) | Photo number capped at 4 digits. Each reader is wrapped: any error logs a WARNING with the error type only, then the next reader or the AI list is used. |
| 4. DealerOn host check (L3) | The host in front of the path is now read and goes through `_is_wellformed_photo_url`. A wrong-host photo is dropped, not rebuilt on the dealer's host. |
| 5. Logging (L5) | `[gallery]` lines log the page URL up to the `?`. The `[scrape_url]` line is unchanged. |
| VERIFY 2 (= L8) | A stock slide whose ID comes before its `src` is no longer counted. |
| L1 | Follows from item 1: the page declares photos and the reader finds none, so it now warns. |

Two existing tests pinned behavior the task reversed, so they were rewritten:
`test_url_without_a_vin_takes_the_largest_photo_set` and `test_11_of_24_falls_back`.
`test_0_of_24_falls_back` now also expects the warning.

## Skipped, with reasons

| Item | Reason |
|---|---|
| L2 `http://` page link turns DealerOn off | Low. Falls back to the AI list, and an existing test pins it. |
| L4, second half: `1.jpgx.bak` read as `1.jpg` | Low. Not a crash. |
| L6 spaces, `//`, escaped slashes lose a photo (Cars Commerce, Toyota) | Low. No bad URL gets through. |
| L7 Toyota `Thumbs/` copy could be kept | Low. Not seen on the saved pages. |
| L9 `docs/STATE.md` not updated (also in VERIFY) | Low, and outside "only main.py gallery code and its tests". Do it when this ships. |
| L9 session link in the 96dbef5 commit message | Low. Needs a history rewrite. |
| L9 wrong reason given for the 14 errors | Low, but corrected here: Postgres starts; the error is `role "authenticated" does not exist`. |
| VERIFY: no `ACCEPTANCE.md`, so every commit is BLOCKED | Not gallery code. |
| VERIFY: 2 failures in `test_usage_status.py` | Not gallery code. In the agreed baseline. |
| VERIFY: can the extension download from the photo hosts | Needs a live check. |

## Decisions

- **A weak reader does not stop the search.** The remaining readers still run; the best weak result is then compared with the AI list.
- **Zero photos and no declared count gives no warning.** That is simply another platform's page. Warning there would print on nearly every non-covered site.
- **The AI's VIN is used for DealerOn only**, as asked. Cars Commerce and Toyota still need a VIN from the request or URL.
- **The AI list is now read even when a reader wins**, so one broken AI URL (`http://[x`) could have failed a good pull. Such a URL is now skipped.

## Problems hit

- My first placeholder rule ("same picture on 2 or more slides") made every Toyota pull log a false "page shows 35", because one marketing picture is used on two slides there. The photos were still right, so `ALL PASS` did not show it; the printed log lines did. Now it takes more than half of the slides, with a test.
- `sed -i` in Git Bash changed the test file's line endings. Restored.

## Needs review

1. **A small complete gallery can lose to a longer AI list when the page declares no count.** Checked: 5 of 5 correct photos, AI list of 11, the AI's 11 are used, and those can include other cars. This is the rule as written.
2. **Another widget's count can still do the same if the AI list is longer.** Checked: 20 of 20 correct, widget says 50, AI list of 25, the AI's 25 are used. With an AI list of 20 or fewer the 20 are kept.
3. **The DealerOn reader is slower**: about 110 ms instead of 33 ms on the AutoNation page, 0.36 s at most on 5 MB of hostile input (was 0.13 s). Still one pass, and time did not blow up on any shape.
4. Dealer.com live canaries were not run.

## Verify output

"REAL PAGES, EDITED" are the saved Braman and Greenacres pages, changed in memory. `stripped` = every full-size copy of
this car's photos and all slides removed. `moved` = photos moved to an unknown folder.

```
### REPLAY
exit 0
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   59.6ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  116.7ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  214.8ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   53.2ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  187.6ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.7ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  109.2ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  117.8ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   53.0ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  193.8ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
ALL PASS
### FULL SUITE
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_three_concurrent_scrubs_against_one_unit_grant_exactly_one
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_naive_implementation_overgrants_proving_the_test_detects_it
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_allowance_exhausts_then_credits_take_over
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_credits_not_touched_when_not_allowed
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_same_request_id_replays_instead_of_double_charging
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_concurrent_retries_of_one_request_id_charge_once
ERROR api/test_usage_concurrency.py::TestGrant::test_purchase_adds_credits_and_writes_a_ledger_row
ERROR api/test_usage_concurrency.py::TestGrant::test_replayed_stripe_event_does_not_double_grant
ERROR api/test_usage_concurrency.py::TestGrant::test_three_concurrent_deliveries_of_one_event_grant_once
ERROR api/test_usage_concurrency.py::TestGrant::test_granted_credits_are_immediately_spendable
ERROR api/test_usage_concurrency.py::TestGrant::test_unknown_user_is_not_granted
ERROR api/test_usage_concurrency.py::TestGrant::test_non_positive_units_raise
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_allowance_and_is_not_repeatable
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_credits_to_balance
2 failed, 257 passed, 345 warnings, 14 errors in 7.25s
### SCRAPE FILE
121 passed, 1 warning in 1.71s
### SAME TESTS, OLD main.py (2da9fe3)
36 failed, 85 passed, 1 warning in 3.49s
### DEALER.COM GALLERY SECTION, main vs branch
83 lines 39762a39387ea0d2 39762a39387ea0d2 IDENTICAL
### REMAINING WEAK SPOTS
RESULT 1 real slide + 23 placeholders on another host, AI 25 -> 25 llm-extract page_shows None
RESULT complete 5-photo gallery, no declared count, AI 11 -> 11 llm-extract page_shows None
RESULT 20 of 20 photos, other widget says 50, AI 25 -> 25 llm-extract page_shows None
### REAL PAGES, EDITED: new code
r1 Braman stripped: images=24 ai=24
r1 Braman moved: images=24 ai=24
r2 Braman stripped: images=25 ai=25
r2 Braman moved: images=25 ai=25
r1 Greenacres stripped: images=10 ai=10
r1 Greenacres moved: images=10 ai=10
r2 Greenacres stripped: images=26 ai=26
r2 Greenacres moved: images=26 ai=26
### REAL PAGES, EDITED: old code (2da9fe3)
r1 Braman stripped: images=1 ai=24
r1 Braman moved: images=1 ai=24
r2 Braman stripped: images=1 ai=25
r2 Braman moved: images=1 ai=25
r1 Greenacres stripped: images=1 ai=10
r1 Greenacres moved: images=1 ai=10
r2 Greenacres stripped: images=1 ai=26
r2 Greenacres moved: images=1 ai=26
```

Before this follow-up: 2 failed, 221 passed, 14 errors. Now 2 failed, 257 passed, 14 errors: the same 2 failures and
14 errors by name, 36 more passing tests. Run with bytecode writing off, so the tracked `.pyc` was not touched.

## Lesson

A check can pass while the thing around it is wrong. The replay said `ALL PASS` with my bad placeholder rule because it
only checks photos, and the fault was in the count that decides when to distrust them. Read the log lines too.

**Try writing yourself:** add a check to `replay.py` that fails if any `[gallery] WARNING` is printed for the 10 saved
pages. It would have caught this in one run.

## Next task

Decide on "Needs review" 1, then merge, update `docs/STATE.md`, deploy, and run `api/live_smoke.py` (billed).

---

# Follow-up 3 (2026-12-16): fixes for the second review (of e46468c)

Same branch. No live calls, no Firecrawl changes, no new dependencies, not pushed.
Input: `2026-12-16_pics-html-readers_REVIEW2.md`.

## What changed (`api/main.py` gallery code and `api/test_scrape_endpoints.py` only)

| Item | Change | Why |
|---|---|---|
| 1. www (M2) | The DealerOn host check drops one leading `www.` from both sides before comparing. Photo URLs stay as the page wrote them. Cars Commerce and Toyota host checks are still exact. | A link pasted without `www.` lost every photo but one |
| 2. Wrong car (M1) | Once a reader has found a photo and the AI list could replace it, only AI photos with this car's VIN in the URL are counted or returned. Filtered list not longer: the reader's photos stay. Reader found zero: unchanged, whole AI list. Logs `[gallery] WARNING ... ignoring N of the M AI photos`. | A longer AI list of another car, stock images or banners replaced correct photos |
| 3. Toyota slides (L2, L1, part of L3) | `<a>` starts a new slide image in the Toyota reader. Placeholder rule is now "the same other picture on 2 or more slides". **Kept**: all 12 saved Cars Commerce and Toyota responses give the same photos and the same `page_shows`. | Missed warning when half or fewer slides are placeholders; false warning when a marketing slide comes first |

## Tests

- 23 new test cases. All 23 fail on e46468c and pass now. The other 120 in the file pass on both.
- **10 existing cases had their made-up AI URLs changed** to contain this car's VIN (`_ai_list`). Without it the new
  rule ignores them, as intended. What they check is unchanged.
- **1 existing test removed**: `test_marketing_picture_used_on_two_slides_is_not_counted`. It pinned my wrong claim that
  the real Toyota page repeats a marketing picture. `test_marketing_slide_before_the_photos_gives_no_false_warning` replaces it.
- The made-up Toyota page now wraps each slide in `<a data-src>`, as the real page does.

## Decisions

- **"Under half" without a declared count now compares with the filtered AI list.** 5 photos found, AI list of 8 for this
  car plus 6 others: the 5 stay, because 5 is at least half of 8. That is the rule as written ("only count").
- **The filter warning prints only when the AI list could have replaced the reader's photos**, not on every pull with a
  stock image in the AI list. None of the 20 saved responses prints it.
- **`<a>` was added for Toyota only.** The placeholder rule is shared, so it also applies to Cars Commerce.

## Problems hit

- My Follow-up 2 note "one marketing picture is used on two slides" was wrong. The reader was crediting the next slide's
  picture to the slide before it, and I tuned a rule around that bug instead of looking at the HTML.

## Needs review

1. **If a platform drops the VIN from its photo URLs, a lone thumbnail wins over a good AI list again.** The cost the
   reviewer named. The `ignoring N of the M AI photos` warning is how it would show up in the logs.
2. **A stock or marketing picture really used on two slides now gives a false shortfall warning**, and if those slides
   outnumber the car's photos, the AI list is considered (this car's photos only). Not seen on any saved page.
3. A placeholder on exactly one slide is still not counted. It cannot be told apart from a marketing slide.
4. Not fixed, not asked for: a lone stock slide and a video slide still give a false warning (rest of L3), and L4
   (`docs/STATE.md`, `[scrape_url]` printing the query, the session link in 96dbef5).
5. Dealer.com live canaries were not run.

## Verify output

The 20 saved results the reviewer used are in the same data folder: `r1`, `r2`, `l1`, `l2`, 5 pages each. The 20-replay is
`replay.py` with only its tag list changed. `no-www` = the saved DealerOn pages asked for without `www.`.
`counts removed` = the declared count and slide numbers taken out. `stripped` / `moved` = as in Follow-up 2.

```
### REPLAY 10
exit 0
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   55.5ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  116.9ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  181.1ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.9ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  191.2ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.4ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  107.0ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  113.8ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   52.3ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  188.5ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
ALL PASS
### REPLAY 20
exit 0
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.1ms
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  117.0ms
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  182.3ms
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   51.9ms
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  187.2ms
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.5ms
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  107.2ms
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  113.4ms
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   52.0ms
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  187.2ms
PASS l1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   58.3ms
PASS l1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  114.8ms
PASS l1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  176.6ms
PASS l1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   49.2ms
PASS l1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  188.6ms
PASS l2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   54.4ms
PASS l2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   73.6ms
PASS l2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  181.0ms
PASS l2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   49.4ms
PASS l2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  187.3ms
ALL PASS
WARNING lines: 0
### ITEM 3 GATE: 12 responses, e46468c vs new
r1 Braman     old photos/page_shows 24 24 | new 24 24 | same list: True
r1 Greenacres old photos/page_shows 24 24 | new 24 24 | same list: True
r1 Toyota     old photos/page_shows 33 33 | new 33 33 | same list: True
r2 Braman     old photos/page_shows 24 24 | new 24 24 | same list: True
r2 Greenacres old photos/page_shows 24 24 | new 24 24 | same list: True
r2 Toyota     old photos/page_shows 33 33 | new 33 33 | same list: True
l1 Braman     old photos/page_shows 24 24 | new 24 24 | same list: True
l1 Greenacres old photos/page_shows 24 24 | new 24 24 | same list: True
l1 Toyota     old photos/page_shows 33 33 | new 33 33 | same list: True
l2 Braman     old photos/page_shows 24 24 | new 24 24 | same list: True
l2 Greenacres old photos/page_shows 24 24 | new 24 24 | same list: True
l2 Toyota     old photos/page_shows 33 33 | new 33 33 | same list: True
ALL 12 SAME
### FULL SUITE
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_three_concurrent_scrubs_against_one_unit_grant_exactly_one
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_naive_implementation_overgrants_proving_the_test_detects_it
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_allowance_exhausts_then_credits_take_over
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_credits_not_touched_when_not_allowed
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_same_request_id_replays_instead_of_double_charging
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_concurrent_retries_of_one_request_id_charge_once
ERROR api/test_usage_concurrency.py::TestGrant::test_purchase_adds_credits_and_writes_a_ledger_row
ERROR api/test_usage_concurrency.py::TestGrant::test_replayed_stripe_event_does_not_double_grant
ERROR api/test_usage_concurrency.py::TestGrant::test_three_concurrent_deliveries_of_one_event_grant_once
ERROR api/test_usage_concurrency.py::TestGrant::test_granted_credits_are_immediately_spendable
ERROR api/test_usage_concurrency.py::TestGrant::test_unknown_user_is_not_granted
ERROR api/test_usage_concurrency.py::TestGrant::test_non_positive_units_raise
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_allowance_and_is_not_repeatable
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_credits_to_balance
2 failed, 279 passed, 389 warnings, 14 errors in 7.45s
### SCRAPE FILE, new code
143 passed, 1 warning in 1.74s
### SAME TESTS, OLD main.py (e46468c)
FAILED TestScrapeUrlDealerOnGallery::test_www_and_no_www_are_the_same_host[holmanhonda.com-www.holmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_www_and_no_www_are_the_same_host[www.holmanhonda.com-holmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_www_and_no_www_are_the_same_host[HolmanHonda.com-WWW.holmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[www.evil.test]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[evil.test]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[photos.holmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[www.www.holmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[wwwholmanhonda.com]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[www.holmanhonda.com.evil.test]
FAILED TestScrapeUrlDealerOnGallery::test_truly_different_host_is_still_dropped_without_www[www2.holmanhonda.com]
FAILED TestScrapeUrlSetoyotaGallery::test_marketing_slide_before_the_photos_gives_no_false_warning
FAILED TestScrapeUrlSetoyotaGallery::test_placeholder_on_under_half_of_the_slides_warns
FAILED TestScrapeUrlUnderHalfFallback::test_placeholder_on_half_or_fewer_of_the_slides_still_counts[2]
FAILED TestScrapeUrlUnderHalfFallback::test_placeholder_on_half_or_fewer_of_the_slides_still_counts[11]
FAILED TestScrapeUrlUnderHalfFallback::test_placeholder_on_half_or_fewer_of_the_slides_still_counts[12]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_5_of_5_correct_photos_beat_11_of_another_car[another-car]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_5_of_5_correct_photos_beat_11_of_another_car[5-right-6-wrong]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_5_of_5_correct_photos_beat_11_of_another_car[stock-images]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_more_ai_photos_of_this_car_are_used_without_the_other_cars
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_a_declared_count_uses_the_same_filter[5-5]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_a_declared_count_uses_the_same_filter[6-6]
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_another_widgets_count_cannot_bring_in_another_car
FAILED TestScrapeUrlOnlyThisCarsAiPhotos::test_the_ai_results_vin_is_used_when_the_url_has_none
23 failed, 120 passed, 1 warning in 2.39s
### DEALER.COM, main vs branch
main lines 13 to 360 (function at 323) a44bb95f82b70ed9a2cfa5fd21ae4866b06992b969f75fa4990f007a78f0f444
branch lines 13 to 360 (function at 323) a44bb95f82b70ed9a2cfa5fd21ae4866b06992b969f75fa4990f007a78f0f444
### REAL PAGES, EDITED: e46468c
no-www r1 AutoNation AI full: 30 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www r1 Doral Kia  AI full: 11 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www r2 AutoNation AI full: 30 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www r2 Doral Kia  AI full: 11 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www l1 AutoNation AI full: 30 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www l1 Doral Kia  AI full: 11 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www l2 AutoNation AI full: 30 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
no-www l2 Doral Kia  AI full: 11 llm-extract | AI 5: 5 llm-extract | AI 0: 1 dealeron-inventoryphotos
counts removed r1 [24, 30, 24, 11, 33]
counts removed r2 [24, 30, 24, 11, 33]
counts removed l1 [24, 30, 24, 11, 33]
counts removed l2 [24, 30, 24, 11, 33]
### REAL PAGES, EDITED: new code
no-www r1 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www r1 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www r2 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www r2 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www l1 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www l1 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www l2 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www l2 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
counts removed r1 [24, 30, 24, 11, 33]
counts removed r2 [24, 30, 24, 11, 33]
counts removed l1 [24, 30, 24, 11, 33]
counts removed l2 [24, 30, 24, 11, 33]
r1 Braman     stripped images=24 src=llm-extract raw_ai=24 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r1 Braman     moved    images=24 src=llm-extract raw_ai=24 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r1 Greenacres stripped images=10 src=llm-extract raw_ai=10 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r1 Greenacres moved    images=10 src=llm-extract raw_ai=10 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r2 Braman     stripped images=25 src=llm-extract raw_ai=25 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r2 Braman     moved    images=25 src=llm-extract raw_ai=25 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r2 Greenacres stripped images=24 src=llm-extract raw_ai=26 all_this_car=True tried=cars-commerce:1(under-half) warnings=2
r2 Greenacres moved    images=24 src=llm-extract raw_ai=26 all_this_car=True tried=cars-commerce:1(under-half) warnings=2
speed <a only       5 MB    256 ms
speed <a only      10 MB    507 ms
speed <a data-src   5 MB    103 ms
speed <a data-src  10 MB    205 ms
speed <<<<          5 MB    437 ms
speed <<<<         10 MB    884 ms
speed slides        5 MB    114 ms
speed slides       10 MB    229 ms
```

Before this follow-up: 2 failed, 257 passed, 14 errors. Now 2 failed, 279 passed, 14 errors: the same 2 failures and 14
errors by name, 22 more passes (23 new, 1 removed). Bytecode writing was off, so the tracked `.pyc` was not touched.

## Lesson

When a rule needs an odd exception to fit real data, check the data first. "More than half of the slides" existed only
because I trusted a wrong count. One look at the Toyota HTML showed the `<a data-src>` that caused it.

**Try writing yourself:** a test that a reader with zero photos still returns the whole AI list, even when none of its
URLs contain the VIN. Hint: use `_ai_list(5, OTHER_VIN)` with a page that has no photos, and expect all 5 back.

## Next task

Merge, update `docs/STATE.md`, deploy, then run `api/live_smoke.py` (billed) and watch the logs for `ignoring`.

---

# Follow-up 4 (2026-12-16): fixes for the third review (of b31a72b)

Same branch. No live calls, no Firecrawl changes, no new dependencies, not pushed.
Input: `2026-12-16_pics-html-readers_REVIEW3.md`.

## What changed (`api/main.py` gallery code and `api/test_scrape_endpoints.py` only)

| Item | Change |
|---|---|
| 1. Stray photo (F1) | A reader ends the search early only if its page declares a count and it found at least half of it. Otherwise all readers run and the one with the most photos is compared with the AI list. The half rule, the VIN filter and the zero-photo fallback are unchanged. |
| 2. Same stock picture twice (F3) | A repeated picture counts as a placeholder only if its file name says so (blank, placeholder, spinner, loading, 1x1...) or it fills more than half of the slides. A `/stock-images/` picture never does. |
| 2. No photo twice | `_ai_photo_list` drops a repeated URL, and the thumbnail copy of a Cars Commerce photo that is also there in full size. Order is kept. |
| 3. Lone thumbnail (F2) | Behavior unchanged, now documented by a test. |
| 4. Layout findings | F4 fixed with one line. F5 left. See below. |

## Decisions

- **The fix described in the review was not enough, so item 1 goes further.** It kept "half of the AI list" as a reason to
  stop early. On all 4 saved Toyota pages one stray photo still gave 1 instead of 33 when the AI list was empty or had 2
  banners. Without a declared count there is no proof that a reader found the whole gallery, so it no longer stops the search.
- **Repeats are matched on more than the URL.** The AI list of the saved Braman pages r2 and l2 really holds one photo as a
  thumbnail and again in full size, at two URLs. Other repeats are matched on the exact URL only, because `photo?id=1`
  and `photo?id=2` are different photos.
- **Exact repeats are now also dropped in the plain AI fallback**, so this reaches sites without a reader.

## Item 4: the two layout findings, both reproduced

| Finding | e46468c | b31a72b | Now |
|---|---|---|---|
| F4: 24 photos + 2 stock slides with the real picture in `data-src` and a blank `src` after it | shows 24 | shows 26, false warning | shows 24 |
| F5: Toyota, 10 photos + 10 marketing slides, number on the `<a>`, picture only inside it | shows 11, false warning | shows 20, false warning | **shows 20, false warning** |

- **F5 is not fixed.** It needs the slide number carried from one tag to the next, and then an unrelated picture after a
  slide could be credited to it. Photos are right, and the saved pages put the number on the `<img>`.

## Tests

- 19 new cases. 17 fail on b31a72b and pass now. The 2 lone-thumbnail cases pass on both, as asked.
- `test_marketing_picture_used_on_two_slides_is_not_counted` is back, now also checking the photos.
- **1 existing test changed:** `test_dealeron_reader_runs_before_cars_commerce` had 3 DealerOn photos with no declared count
  beating a full 24-photo gallery, which is the F1 bug. Its page now declares 3. The assertions are the same.

## Needs review

1. **A placeholder with an ordinary name on half or fewer of the slides is missed again**, as in e46468c. A page cannot tell
   it from a stock picture used twice. No saved page has one.
2. A marketing picture (not `/stock-images/`) on more than half of the slides still counts as a placeholder.
3. Pages without a declared count now run all three readers. Worst case, three passes over 5 MB of hostile input: 1.2 s.
4. If a full gallery and a stray photo are on one page and the stray one's slide declares a count first, that reader can
   still win. Not seen. The saved pages each match one reader.
5. Still open: F6 (VIN only in the query), F7, F8, the `[scrape_url]` query string, `docs/STATE.md`.

## Problems hit

- The tracked `.pyc` changed during this work. The automatic VERIFY run after the b31a72b commit rewrote it (its time is
  6 seconds after that commit's log entry), not these tests. Not committed.

## Verify output

`RANDOM PAGES`: made-up pages through `_pick_gallery` on b31a72b and the new code. Pages of one platform must give the same
photos; mixed pages must never lose photos, repeat one, or return another car's.

```
### REPLAY 10
exit 0
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   59.1ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  124.3ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  202.2ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   53.5ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  200.7ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   58.8ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  116.5ms
      log: [gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30 tried=dealeron-inventoryphotos:30
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  122.1ms
      log: [gallery] reader=cars-commerce photos=24 page_shows=24 tried=dealeron-inventoryphotos:0,cars-commerce:24
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   54.8ms
      log: [gallery] reader=dealeron-inventoryphotos photos=11 page_shows=11 tried=dealeron-inventoryphotos:11
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  204.7ms
      log: [gallery] reader=setoyota-portphotos photos=33 page_shows=33 tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33
ALL PASS
### REPLAY 20
exit 0
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   59.3ms
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  123.3ms
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  193.1ms
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   55.5ms
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  200.8ms
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   59.0ms
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  114.0ms
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  120.7ms
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   56.5ms
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  200.6ms
PASS l1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   61.7ms
PASS l1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  122.8ms
PASS l1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  184.5ms
PASS l1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   51.3ms
PASS l1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  200.6ms
PASS l2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   57.1ms
PASS l2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True   78.3ms
PASS l2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  187.7ms
PASS l2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True   54.0ms
PASS l2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  198.9ms
ALL PASS
WARNING lines: 0
photos, page counts and log lines identical to e46468c on all 20
### STRAY PHOTO ON THE SAVED TOYOTA PAGES: b31a72b
  Toyota r1 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota r1 + 1 stray DealerOn photo          real AI: 33 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota r2 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota r2 + 1 stray DealerOn photo          real AI: 33 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota l1 + 1 stray Cars Commerce thumbnail real AI: 1 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota l1 + 1 stray DealerOn photo          real AI: 1 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota l2 + 1 stray Cars Commerce thumbnail real AI: 1 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
  Toyota l2 + 1 stray DealerOn photo          real AI: 1 | AI empty: 1 | AI 2 banners: 1 | AI 25 stock: 1
### STRAY PHOTO ON THE SAVED TOYOTA PAGES: new code
  Toyota r1 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota r1 + 1 stray DealerOn photo          real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota r2 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota r2 + 1 stray DealerOn photo          real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota l1 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota l1 + 1 stray DealerOn photo          real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota l2 + 1 stray Cars Commerce thumbnail real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
  Toyota l2 + 1 stray DealerOn photo          real AI: 33 | AI empty: 33 | AI 2 banners: 33 | AI 25 stock: 33
### FULL SUITE
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_three_concurrent_scrubs_against_one_unit_grant_exactly_one
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_naive_implementation_overgrants_proving_the_test_detects_it
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_allowance_exhausts_then_credits_take_over
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_credits_not_touched_when_not_allowed
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_same_request_id_replays_instead_of_double_charging
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_concurrent_retries_of_one_request_id_charge_once
ERROR api/test_usage_concurrency.py::TestGrant::test_purchase_adds_credits_and_writes_a_ledger_row
ERROR api/test_usage_concurrency.py::TestGrant::test_replayed_stripe_event_does_not_double_grant
ERROR api/test_usage_concurrency.py::TestGrant::test_three_concurrent_deliveries_of_one_event_grant_once
ERROR api/test_usage_concurrency.py::TestGrant::test_granted_credits_are_immediately_spendable
ERROR api/test_usage_concurrency.py::TestGrant::test_unknown_user_is_not_granted
ERROR api/test_usage_concurrency.py::TestGrant::test_non_positive_units_raise
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_allowance_and_is_not_repeatable
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_credits_to_balance
2 failed, 298 passed, 427 warnings, 14 errors in 7.87s
same 2 failures and 14 errors by name as before
### SCRAPE FILE, new code
162 passed, 1 warning in 1.98s
### SAME TESTS, OLD main.py (b31a72b)
FAILED TestScrapeUrlCarsCommerceGallery::test_same_stock_picture_on_several_slides_is_not_counted[24-2]
FAILED TestScrapeUrlCarsCommerceGallery::test_same_stock_picture_on_several_slides_is_not_counted[1-3]
FAILED TestScrapeUrlCarsCommerceGallery::test_blank_src_after_the_stock_picture_is_ignored
FAILED TestScrapeUrlSetoyotaGallery::test_marketing_picture_used_on_two_slides_is_not_counted
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[0-dealeron]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[0-cars-commerce]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[2-dealeron]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[2-cars-commerce]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[4-dealeron]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[4-cars-commerce]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[25-dealeron]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_toyota_page_still_returns_its_full_gallery[25-cars-commerce]
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_the_fuller_reader_wins_when_neither_declares_a_count
FAILED TestScrapeUrlStrayPhotoFromAnotherPlatform::test_a_stray_slide_that_declares_one_photo_does_not_end_the_search
FAILED TestScrapeUrlNoPhotoTwice::test_two_sizes_in_the_ai_list_do_not_replace_a_full_gallery
FAILED TestScrapeUrlNoPhotoTwice::test_ai_list_repeats_are_dropped_in_order
FAILED TestScrapeUrlNoPhotoTwice::test_the_plain_ai_fallback_drops_exact_repeats_only
17 failed, 145 passed, 1 warning in 2.47s
### DEALER.COM, main vs branch
main lines 13 to 360 (function at 323) a44bb95f82b70ed9a2cfa5fd21ae4866b06992b969f75fa4990f007a78f0f444
branch lines 13 to 360 (function at 323) a44bb95f82b70ed9a2cfa5fd21ae4866b06992b969f75fa4990f007a78f0f444
### LAYOUT FINDINGS: b31a72b
  F4 24 own + 2: data-src=stock, then src=blank.gif              photos=24 page_shows=26 WARNING
  F4 24 own + 2: src=blank.gif, then data-src=stock              photos=24 page_shows=24 
  F4 24 own + 2: data-src=stock, then src=b.png                  photos=24 page_shows=26 WARNING
  F4 24 own + 2: src=b.png, then data-src=stock                  photos=24 page_shows=24 
  F5 Toyota 10 own + 10 marketing, number and data-src on <a>    photos=10 page_shows=10 
  F5 Toyota 10 own + 10 marketing, number on <a>, image only inside it photos=10 page_shows=20 WARNING
  F3 5 own + 3 marketing x2, AI = the 5 in two sizes             photos=10 page_shows=unknown WARNING
  F3 24 own + one stock picture on 2 slides                      photos=24 page_shows=26 WARNING
### LAYOUT FINDINGS: new code
  F4 24 own + 2: data-src=stock, then src=blank.gif              photos=24 page_shows=24 
  F4 24 own + 2: src=blank.gif, then data-src=stock              photos=24 page_shows=24 
  F4 24 own + 2: data-src=stock, then src=b.png                  photos=24 page_shows=24 
  F4 24 own + 2: src=b.png, then data-src=stock                  photos=24 page_shows=24 
  F5 Toyota 10 own + 10 marketing, number and data-src on <a>    photos=10 page_shows=10 
  F5 Toyota 10 own + 10 marketing, number on <a>, image only inside it photos=10 page_shows=20 WARNING
  F3 5 own + 3 marketing x2, AI = the 5 in two sizes             photos=5 page_shows=5 
  F3 24 own + one stock picture on 2 slides                      photos=24 page_shows=24 
### REAL PAGES, EDITED
no-www r1 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www r1 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www r2 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www r2 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www l1 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www l1 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
no-www l2 AutoNation AI full: 30 dealeron-inventoryphotos | AI 5: 30 dealeron-inventoryphotos | AI 0: 30 dealeron-inventoryphotos
no-www l2 Doral Kia  AI full: 11 dealeron-inventoryphotos | AI 5: 11 dealeron-inventoryphotos | AI 0: 11 dealeron-inventoryphotos
counts removed r1 [24, 30, 24, 11, 33]
counts removed r2 [24, 30, 24, 11, 33]
counts removed l1 [24, 30, 24, 11, 33]
counts removed l2 [24, 30, 24, 11, 33]
r1 Braman     stripped images=24 src=llm-extract raw_ai=24 all_this_car=True tried=cars-commerce:1 warnings=1
r1 Braman     moved    images=24 src=llm-extract raw_ai=24 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r1 Greenacres stripped images=10 src=llm-extract raw_ai=10 all_this_car=True tried=cars-commerce:1 warnings=1
r1 Greenacres moved    images=10 src=llm-extract raw_ai=10 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r2 Braman     stripped images=24 src=llm-extract raw_ai=25 all_this_car=True tried=cars-commerce:1 warnings=1
r2 Braman     moved    images=24 src=llm-extract raw_ai=25 all_this_car=True tried=cars-commerce:1(under-half) warnings=1
r2 Greenacres stripped images=24 src=llm-extract raw_ai=26 all_this_car=True tried=cars-commerce:1 warnings=2
r2 Greenacres moved    images=24 src=llm-extract raw_ai=26 all_this_car=True tried=cars-commerce:1(under-half) warnings=2
speed <a only       5 MB    283 ms
speed <a only      10 MB    538 ms
speed <a data-src   5 MB    109 ms
speed <a data-src  10 MB    222 ms
speed <<<<          5 MB    467 ms
speed <<<<         10 MB    934 ms
speed slides        5 MB    121 ms
speed slides       10 MB    244 ms
### RANDOM PAGES
single-platform pages 6000, results different from b31a72b: 0
mixed-platform pages 6000: more photos than b31a72b 776 | fewer 0 | repeated, wrong-car or changed-fallback results 0
speed, all 3 readers, <             5 MB 1197 ms
speed, all 3 readers, <            10 MB 2264 ms
speed, all 3 readers, blank names   5 MB 299 ms
speed, all 3 readers, blank names  10 MB 602 ms
speed, all 3 readers, cc slides     5 MB 513 ms
speed, all 3 readers, cc slides    10 MB 1042 ms
```

Before this follow-up: 2 failed, 279 passed, 14 errors. Now 2 failed, 298 passed, 14 errors: the same ones by name, 19 more passes.

## Lesson

"At least half of the AI list" looked like a check that a reader had found the gallery. With an empty AI list it checks
nothing: half of 0 is 0. When a rule compares with a number that can be missing, try it with 0, 1 and 2.

**Try writing yourself:** a test that one stray photo plus a full Cars Commerce gallery still returns 24 when the stray
photo is Toyota's (the last reader). Hint: `_set_photo("Exterior/1/High")` in an `<img>`, then `_cc_html(24)`.

## Next task

Merge, update `docs/STATE.md`, deploy, then run `api/live_smoke.py` (billed) and watch the logs for `ignoring`.

---

# Follow-up 5 (2026-12-16): the two fixes from the fourth review

Same branch. No live calls, no Firecrawl changes, no new dependencies, not pushed.
Input: `2026-12-16_pics-html-readers_REVIEW4.md`.

## What changed and why

| Fix | Change in `api/main.py` | Why |
|---|---|---|
| 1. Blank pictures with ordinary names | Deleted line 590, `or not (_is_placeholder_name(url) or n * 2 > len(slots))`. A repeated picture now counts unless it is under `/stock-images/`. | A blank picture like `img01.png` hid a shortfall, so the AI list was never considered and photos were lost. |
| 2. Stray photo with its own count | Removed the early return in the reader loop. All readers run and the fullest wins. The keep-the-reader check is now `len(photos) * 2 >= (declared or len(ai_photos))`. | A stray photo declaring 1 or 2 beat a full gallery. |

The comment above the count and the `_pick_gallery` docstring described the old rules, so both were updated.

## The two old tests

- `test_marketing_picture_used_on_two_slides_is_not_counted` is now `..._is_counted_but_never_returned`. The page now
  shows 35, not 33, and warns. It asserts that exact count and warning, and that all 33 photos still come back even with
  a 40-photo AI list. So the accepted cost is a false warning only.
- `test_dealeron_reader_runs_before_cars_commerce` asserted that 3 declared DealerOn photos beat 24. It now asserts that
  DealerOn wins a 3-to-3 tie (the order still matters) and that 24 beat the 3.

## New tests (8 cases)

- Fix 1: 20 of 33 photo slides blanked with `img01.png`, AI list of 18, returns those 18.
- Fix 2: stray DealerOn photo declaring 1 or 2 on Toyota, Braman and Greenacres layouts (6 cases), and a stray numbered
  Cars Commerce slide on Toyota. The full gallery comes back with no warning.
- All 10 new or changed cases fail on 6de0725 and pass now.

## Decisions

- Tests build their pages in code, as before. The saved pages are not in the repo, so the same checks were also run on
  them from a throwaway script (output below).

## Needs review

1. **Fix 1 gets photos back only if the AI list has them.** With 20 of 33 blanked: r1 returns 18, but r2, l1 and l2
   return 13, because their AI lists have 5, 0 and 0 photos of this car. All of them now log a warning.
2. **A marketing picture used twice now gives a false shortfall warning** (accepted in the review).
3. **A later reader can now log a false warning on a full gallery.** Example: 3 of 3 DealerOn photos plus one other
   picture on two numbered Cars Commerce slides logs `cars-commerce found 0 photos, under half of the 2`. Photos are
   right. Not changed, since it was not asked for.
4. **Pages that used to end early now run all readers:** about 200 to 400 ms more on a 5 MB page.
5. **The hostile all-`<` 5 MB page takes about 1.16 s**, over the 1 s target. It took the same on 6de0725.
6. Still open from the review: findings 3 to 6, and the older items (`docs/STATE.md`, query string in `[scrape_url]`).

## Verify output

Replay `log:` lines are left out; the PASS lines are complete.

```
### REPLAY 10
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   81.1ms
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  288.0ms
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  271.8ms
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  129.2ms
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  188.5ms
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   79.8ms
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  267.4ms
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  164.2ms
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  130.1ms
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  190.5ms
ALL PASS
### REPLAY 20
PASS r1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   83.8ms
PASS r1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  291.5ms
PASS r1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  274.0ms
PASS r1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  131.9ms
PASS r1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  192.4ms
PASS r2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   80.7ms
PASS r2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  267.6ms
PASS r2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  166.1ms
PASS r2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  130.8ms
PASS r2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  190.7ms
PASS l1 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   86.4ms
PASS l1 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  289.7ms
PASS l1 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  256.8ms
PASS l1 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  123.4ms
PASS l1 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  194.3ms
PASS l2 Braman      photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True   80.1ms
PASS l2 AutoNation  photos=30 expect=30 dupes=0 stock/other-car=0 malformed=0 page_order=True  186.5ms
PASS l2 Greenacres  photos=24 expect=24 dupes=0 stock/other-car=0 malformed=0 page_order=True  264.2ms
PASS l2 Doral Kia   photos=11 expect=11 dupes=0 stock/other-car=0 malformed=0 page_order=True  125.2ms
PASS l2 Toyota      photos=33 expect=33 dupes=0 stock/other-car=0 malformed=0 page_order=True  191.4ms
ALL PASS

### STRAY PHOTO WITH ITS OWN COUNT
PASS r1 Toyota     + dealeron count=1      before photos=33 src=setoyota-portphotos warnings=0
PASS r1 Toyota     + dealeron count=1      after  photos=33 src=setoyota-portphotos warnings=0
PASS r1 Toyota     + dealeron count=2      before photos=33 src=setoyota-portphotos warnings=0
PASS r1 Toyota     + dealeron count=2      after  photos=33 src=setoyota-portphotos warnings=0
PASS r1 Toyota     + cars-commerce slide 1 before photos=33 src=setoyota-portphotos warnings=0
PASS r1 Toyota     + cars-commerce slide 1 after  photos=33 src=setoyota-portphotos warnings=0
PASS r1 Braman     + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS r1 Braman     + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS r1 Braman     + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS r1 Braman     + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS r1 Greenacres + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS r1 Greenacres + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS r1 Greenacres + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS r1 Greenacres + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS r2 Toyota     + dealeron count=1      before photos=33 src=setoyota-portphotos warnings=0
PASS r2 Toyota     + dealeron count=1      after  photos=33 src=setoyota-portphotos warnings=0
PASS r2 Toyota     + dealeron count=2      before photos=33 src=setoyota-portphotos warnings=0
PASS r2 Toyota     + dealeron count=2      after  photos=33 src=setoyota-portphotos warnings=0
PASS r2 Toyota     + cars-commerce slide 1 before photos=33 src=setoyota-portphotos warnings=0
PASS r2 Toyota     + cars-commerce slide 1 after  photos=33 src=setoyota-portphotos warnings=0
PASS r2 Braman     + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS r2 Braman     + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS r2 Braman     + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS r2 Braman     + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS r2 Greenacres + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS r2 Greenacres + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS r2 Greenacres + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS r2 Greenacres + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS l1 Toyota     + dealeron count=1      before photos=33 src=setoyota-portphotos warnings=0
PASS l1 Toyota     + dealeron count=1      after  photos=33 src=setoyota-portphotos warnings=0
PASS l1 Toyota     + dealeron count=2      before photos=33 src=setoyota-portphotos warnings=0
PASS l1 Toyota     + dealeron count=2      after  photos=33 src=setoyota-portphotos warnings=0
PASS l1 Toyota     + cars-commerce slide 1 before photos=33 src=setoyota-portphotos warnings=0
PASS l1 Toyota     + cars-commerce slide 1 after  photos=33 src=setoyota-portphotos warnings=0
PASS l1 Braman     + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS l1 Braman     + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS l1 Braman     + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS l1 Braman     + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS l1 Greenacres + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS l1 Greenacres + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS l1 Greenacres + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS l1 Greenacres + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS l2 Toyota     + dealeron count=1      before photos=33 src=setoyota-portphotos warnings=0
PASS l2 Toyota     + dealeron count=1      after  photos=33 src=setoyota-portphotos warnings=0
PASS l2 Toyota     + dealeron count=2      before photos=33 src=setoyota-portphotos warnings=0
PASS l2 Toyota     + dealeron count=2      after  photos=33 src=setoyota-portphotos warnings=0
PASS l2 Toyota     + cars-commerce slide 1 before photos=33 src=setoyota-portphotos warnings=0
PASS l2 Toyota     + cars-commerce slide 1 after  photos=33 src=setoyota-portphotos warnings=0
PASS l2 Braman     + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS l2 Braman     + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS l2 Braman     + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS l2 Braman     + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
PASS l2 Greenacres + dealeron count=1      before photos=24 src=cars-commerce warnings=0
PASS l2 Greenacres + dealeron count=1      after  photos=24 src=cars-commerce warnings=0
PASS l2 Greenacres + dealeron count=2      before photos=24 src=cars-commerce warnings=0
PASS l2 Greenacres + dealeron count=2      after  photos=24 src=cars-commerce warnings=0
### TOYOTA, PHOTOS BLANKED WITH AN ORDINARY NAME (img01.png), REAL AI LIST
r1 blanked=20 of 33: photos=18 src=llm-extract warnings=1 | AI photos of this car=18
r1 blanked=25 of 33: photos=18 src=llm-extract warnings=1 | AI photos of this car=18
r2 blanked=20 of 33: photos=13 src=setoyota-portphotos warnings=1 | AI photos of this car=5
r2 blanked=25 of 33: photos=8 src=setoyota-portphotos warnings=1 | AI photos of this car=5
l1 blanked=20 of 33: photos=13 src=setoyota-portphotos warnings=2 | AI photos of this car=0
l1 blanked=25 of 33: photos=8 src=setoyota-portphotos warnings=2 | AI photos of this car=0
l2 blanked=20 of 33: photos=13 src=setoyota-portphotos warnings=2 | AI photos of this car=0
l2 blanked=25 of 33: photos=8 src=setoyota-portphotos warnings=2 | AI photos of this car=0

### SUITE, branch
FAILED api/test_usage_status.py::TestUsageStatus::test_healthy_subscriber_reports_ok_and_remaining
FAILED api/test_usage_status.py::TestUsageStatus::test_exhausted_allowance_reports_quota_exhausted
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_three_concurrent_scrubs_against_one_unit_grant_exactly_one
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_naive_implementation_overgrants_proving_the_test_detects_it
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_allowance_exhausts_then_credits_take_over
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_credits_not_touched_when_not_allowed
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_same_request_id_replays_instead_of_double_charging
ERROR api/test_usage_concurrency.py::TestConcurrentConsume::test_concurrent_retries_of_one_request_id_charge_once
ERROR api/test_usage_concurrency.py::TestGrant::test_purchase_adds_credits_and_writes_a_ledger_row
ERROR api/test_usage_concurrency.py::TestGrant::test_replayed_stripe_event_does_not_double_grant
ERROR api/test_usage_concurrency.py::TestGrant::test_three_concurrent_deliveries_of_one_event_grant_once
ERROR api/test_usage_concurrency.py::TestGrant::test_granted_credits_are_immediately_spendable
ERROR api/test_usage_concurrency.py::TestGrant::test_unknown_user_is_not_granted
ERROR api/test_usage_concurrency.py::TestGrant::test_non_positive_units_raise
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_allowance_and_is_not_repeatable
ERROR api/test_usage_concurrency.py::TestRefund::test_refund_returns_credits_to_balance
2 failed, 306 passed, 443 warnings, 14 errors in 7.63s
### SUITE, main
2 failed, 189 passed, 209 warnings, 14 errors in 7.24s
failing names, branch vs main: identical

### DEALER.COM definitions, main vs branch
identical  _WIS_IMAGES_RE  sha256=71b7ee07453189db
identical  _WIS_IMAGES_WINDOW  sha256=93a8b7e337f3c7bb
identical  _WIS_VEHICLE_RE  sha256=01ec91c3b9255d73
identical  _extract_dealercom_gallery  sha256=f715f56776784e4c
identical  extract_json_object  sha256=a7c03eab4079a9c0

### TIMING, best of 3
5 MB page                                 now   6de0725
real Braman repeated                    678ms     467ms
real AutoNation repeated                649ms     263ms
real Greenacres repeated                675ms     470ms
real Doral Kia repeated                 665ms     268ms
real Toyota repeated                    690ms     689ms
Greenacres, slide numbers removed       678ms     678ms
all three platforms mixed               496ms     498ms
same, with a declared count of 1        494ms     259ms
hostile: only <                        1153ms    1154ms
hostile: only <a                        833ms     835ms
hostile: only <a data-src               742ms     743ms
```

## Lesson

A shortcut that trusts one page's own count (`declared`) is only as good as the proof that the count belongs to the
reader's gallery. The same count was used both to stop the search and to judge the winner; only the second is safe.

**Try writing yourself:** a test that 24 Cars Commerce photos beat 1 stray Toyota photo that sits on slide
`vdp-slider-img-1`. Hint: `_set_photo("Exterior/1/High")` in an `<img>`, then `_cc_html(24)`.

## Next task

Merge, update `docs/STATE.md`, deploy, then run `api/live_smoke.py` (billed) and watch the logs for `ignoring`.
