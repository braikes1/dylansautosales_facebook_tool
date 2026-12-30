# AutoBot — Project State as of August 13, 2026

Note: task instructions in this repo have referenced a `PROJECT_BRIEF.md` file, but no such file exists
anywhere in the repo (checked full tree). This file (`docs/STATE.md`) is the actual running log per
`CLAUDE.md`; update it going forward instead of a `PROJECT_BRIEF.md`.

## What is live on main / Render

- `/health` — basic health check
- `/fb/extract_html` — GPT-4o field + image extraction (core scraper)
- `/fb/scrape_url` — FireCrawl-based structured extraction (primary detail-enrichment path)
- `/fb/scrub_image` — Standard-tier watermark removal (gpt-4o detection + gpt-image-1.5 edit), JWT + tier gated
- `/auth/register` — bcrypt hash + Supabase insert + JWT response
- `/auth/login` — bcrypt verify + JWT response
- `/auth/verify` — JWT decode + return {email, tier, in_house}
- `/billing/create-checkout`, `/billing/portal`, `/billing/webhook` — Stripe subscription flow

## Source: search text fixes (SOURCE-SMART, 2026-12-29): branch `source-smart`, not merged or deployed

- `/source/suggest` always matches makes, from a list in `api/source_options.py` when Visor's names are not loaded.
  The cause was our own daily limit on name loading (30 calls, 21 per restart), which a few restarts in one day use up.
  **Models still stop matching** for the rest of that UTC day.
- `/source/search` works without a location (whole country, newest first, no radius), and `trim` works without a `make`.
  `model` still needs one. Same $0.002, one call. Visor's spec, prices and API Agreement checked on 2026-12-29.
- `/source/search` and `/source/cars/{listing_id}` send `exterior_color` and `interior_color`, null when not known. No
  extra Visor cost. The app does not read them yet.

Not yet run against the real Visor API.

## Source: MSRP (SOURCE-MSRP, 2026-12-29): branch `source-msrp`, not merged or deployed

`/source/search` and `/source/cars/{listing_id}` send `msrp` for new cars, null for used and certified. No extra
Visor cost. The app does not read it yet.

## Source: sort and filters (SOURCE-API, 2026-12-29): branch `source-filters`, not merged or deployed

`GET /source/search` also takes `sort`, `min_price`, `max_price`, `min_miles`, `max_miles`, `exterior_color`,
`interior_color`, `condition` and `drivetrain`. All optional; without them the request to Visor is unchanged. Still one
$0.002 call. Values and what each filter leaves out: `docs/ENDPOINT_CONTRACT.md` section 6. Names checked against
Visor's OpenAPI spec on 2026-12-29. Not yet run against the real Visor API.

SOURCE-ANY (2026-12-29, same branch): `make` is optional, so filters alone work. Blank is still a 422, and so is a
`model` without a `make`. (SOURCE-SMART later allowed `trim` alone, and no location.) Same $0.002, and with a make the request to Visor is unchanged.

## Logins expire after 30 days (LOGIN-EXPIRY, 2026-12-28): branch `login-expiry`, not merged or deployed

New tokens carry `exp`, 30 days after sign-in, and are not renewed. Tokens from before have none: they work until
midnight Eastern at the start of January 11, 2027 (`_NO_EXPIRY_CUTOFF` in `api/main.py`), then get 401.
Extension 1.0.1 goes back to the login view on any 401. The Web Store still has 1.0.0, which has no login at all.
Extension tests: `node --test tests/extension_401.test.js`.

## State tax rules data (TAX-50-RULES, 2026-12-26): branch `tax-50-rules`, not merged

`api/data/state_tax_rules.json` holds car tax rules for the 50 states and DC, in effect January 1, 2027. Nothing in the
app reads it yet. `null` means no official source answered: show it as unknown, never as zero or "not taxed".
`docs/TAX_RULES_REVIEW.md` lists the nulls, the checker's disputes and the weak answers. `docs/TAX_RATE_FILES_REPORT.md`
lists the official local rate files. The file has no local rates in it. Many rules change on July 1, so it needs a re-check.

## Bug report screenshots (BUG-SHOT-SERVER, 2026-12-24) — branch `bug-shot-server`, not merged or deployed

`POST /bugs` takes an optional `screenshot` (base64 JPEG, 3 MB). It goes to the private bucket `bug-screenshots`
and its path to `bug_reports.screenshot_path`. Column and bucket are live in production (migration
`bug_reports_screenshot`; record in `api/sql/20261224_bug_reports_screenshot.sql`). A bad picture or a failed upload
never loses the report. Deleting an account deletes its pictures. Code in `api/screenshots.py`; shape in
`docs/ENDPOINT_CONTRACT.md` section 5. No new env var. To see a picture, open the bucket in the Supabase dashboard.
Tested with fakes only, never against the real bucket.

## In-house accounts (IN-HOUSE-SERVER, 2026-12-24) — branch `in-house-server`, not merged or deployed

`users.in_house` (boolean, default false) is live in production (migration `add_users_in_house`; record in
`api/sql/20261224_add_users_in_house.sql`). Set it by hand in the database; no endpoint writes it. An in-house
account passes every paid-plan check. Limits still apply: Source's daily limits, and the `standard` scrub allowance
if its tier has none. `/auth/verify` returns `in_house`. `GET /inhouse/contacts` returns the contacts to in-house
accounts only (`docs/ENDPOINT_CONTRACT.md` section 7). Code in `api/inhouse.py`.
**On Render, add a secret file `inhouse_contacts.json`** (`{"insurance": [...], "wholesale": [...]}`), read from
`/etc/secrets/` or from `INHOUSE_CONTACTS_FILE`. Never commit it. The extension and website still check only
`tier === "standard"`, so an in-house account with no plan is still shut out there.

## Missing Stripe customers (STALE-STRIPE, 2026-12-23) — branch `fix/stale-stripe-customer`, not merged or deployed

A `users.stripe_customer_id` that Stripe does not know (`resource_missing` on `customer`) made `/billing/portal`
return 500 and blocked `/auth/delete-account` with 502. The portal now returns the same 400 as having no
subscription, and the delete counts that customer as having no subscriptions. Other Stripe errors are unchanged.
The stored id is not cleared. Both log it: search Render's logs for `does not exist`.
**A valid Stripe key for the wrong mode or account makes every customer look missing**, and a delete would then
remove the account without canceling its subscription. Check the key in Render before deploying.

## `POST /auth/delete-account` (2026-12-23) — branch `delete-account`, not merged or deployed

Password check, then cancel the user's Stripe subscriptions, then delete their rows. Code in `api/account.py`;
shape and errors in `docs/ENDPOINT_CONTRACT.md` section 1. **A new table that holds user data must be added to
`USER_TABLES`** (a test fails if `api/sql/` adds one with a foreign key to `users`). No schema change, no new env
var. Each deletion reads all completed Stripe checkouts, one call per 100: fine now, slow at many thousands.
Tested with fakes only, never against the real database or Stripe.

## Source: form lists, autofill and city search (2026-12-22) — branch `source-options`, not merged or deployed

`GET /source/options`, `/source/suggest`, `/source/cities`, and `/source/search` by `city` and `state`. Paid
plans only. Code in `api/source_options.py` and `api/places.py`; shapes and rules in `docs/ENDPOINT_CONTRACT.md`
section 6. **`VISOR_API_KEY` needs the `usage.read` permission**, or the lists stay off (502). Optional
`SOURCE_OPTIONS_DAILY_LIMIT` (50, at most 55). Make, model, trim and year names are kept in memory for 24 hours.
City points: `api/data/us_places.tsv`, rebuilt by `api/data/build_us_places.py`. Not yet run against the real
Visor API.

## Source: vehicle search over Visor (2026-12-22) — on `main`

`GET /source/search` ($0.002 a call) and `GET /source/cars/{listing_id}` ($0.008 a call), paid plans only.
Code in `api/source.py`; shapes, limits and client rules in `docs/ENDPOINT_CONTRACT.md` section 6.
Needs `VISOR_API_KEY` on Render; optional `SOURCE_USER_DAILY_LIMIT` (50), `SOURCE_GLOBAL_DAILY_LIMIT` (500),
`SOURCE_PICS_ENABLED` (off). Daily counts are in memory: they reset at 00:00 UTC and on every restart, so
also set the monthly spend cap in the Visor dashboard. Not yet run against the real Visor API.

## Stripe webhook works on stripe 17 (SELL-6, 2026-12-21) — branch `fix/stripe-webhook`, not yet deployed

Production installed stripe 17.1.0 (requirements were unpinned). Its event objects are not dicts, so
`obj.get(...)` raised AttributeError and `/billing/webhook` 500'd on `checkout.session.completed`: paying
customers never became `standard`. `billing_webhook` now converts the verified event to plain dicts
once (`_to_plain`), and does the same to `Subscription.retrieve` results; `invoice.paid` reads the
subscription id from `invoice.subscription` or (API 2025-03-31.basil+) `parent.subscription_details.subscription`
(`_invoice_subscription_id`). An empty `STRIPE_WEBHOOK_SECRET` now refuses every webhook with 503
(stripe 15.x accepts events HMAC'd with an empty key). `api/requirements.txt` is now fully pinned to the
production versions; `fastapi==0.168.1` needs Python ≥3.11. Tests: `api/test_webhook_signed.py`
(real signed events through the real `construct_event`). Past-due/refunded handling unchanged — follow-up.

## Pulls are paid-only (SELL-1, 2026-12-21) — branch `fix/paywall-pulls`, not yet deployed

`/fb/scrape_url` and `/fb/extract_html` used to check only that the JWT was valid, so any free
`/auth/register` account (tier `no_tier`) could spend FireCrawl credits and OpenAI tokens. Both now call
`_require_paid_pull` in `api/main.py`, which re-reads the LIVE tier from Supabase (not the token claim)
and admits only tiers with a `usage_config.tier_allowance` (today `standard`, `pro`), before any paid
call. Refusal = 403 `Pulling vehicles requires an active subscription.`; a failed tier lookup = 503
(fails closed). No metering on pulls. Tests: `TestPullPaywall` in `api/test_scrape_endpoints.py`.

## `/fb/scrape_url` moved to Firecrawl v2 (2026-12-10) — branch `fix/firecrawl-v2`, not yet deployed

Firecrawl v1 scrape stops 2026-12-10 15:00 UTC. `scrape_url` now calls
`POST https://api.firecrawl.dev/v2/scrape` with
`formats: ["markdown", "rawHtml", {"type": "json", "schema": _FC_SCHEMA}]`, `maxAge: 0`,
`proxy: "basic"` (+ `waitFor: 5000` for toyotaofhollywood.com, unchanged) and reads `data.json`
(was `data.extract`).
- `maxAge: 0`: v2 otherwise serves a cached copy up to 2 days old (sold cars, old prices).
- `proxy: "basic"`: v2 defaults to `auto`.
- Still REST via `requests.post`; `firecrawl-py` stays in requirements, unused and unpinned.
- Earlier sections below that mention `/v1/scrape`, `"extract"` or `data.extract` describe the v1 call
  as it was then.
- Rollback tag: `pre-firecrawl-v2` (`88e54c3`). Details, canary counts and risks:
  `FIRECRAWL_V2_REPORT.md`.

## Website

- `website/account.html` — post-sign-in account view (hard auth redirect to `login.html` if no token).
  "Chrome Extension" card (`#extensionCard`) is visible only for `tier === 'standard'` and now links to the
  published Chrome Web Store listing (`#extensionBtn`, opens in a new tab). Previously a `href="#"` placeholder.
  Fixed in commit `e936664` and pushed to `origin/main` on 2026-07-13 — but **as of 2026-08-13 that fix is
  still not live**: `postbot-website` serves an `#extensionBtn` with no `target="_blank"`, and privacy.html
  still reads "free or standard". Auto-deploy is deliberately disabled on both Render services (deploys are
  manual). A manual deploy on 2026-08-13 refreshed the site's `last-modified` to that day yet still produced
  pre-July-13 content, so `postbot-website` appears to build from a branch or pinned commit other than `main`.
  **Open bug — the marketing/account site is serving ~7-week-old copy.** When something looks right locally but
  wrong live, check the deployed content directly (not just `git log origin/main`), since a green manual deploy
  is not evidence the right commit shipped.
- `website/success.html` — post-checkout landing page. Has its own `#extensionBtn` with the same unwired
  `href="#"` placeholder, but the button is **not** gated by auth state at all (renders regardless of token
  presence) — fixing it the same way would either leave it visible to signed-out visitors or require adding
  auth-gating logic to the page, which is out of scope for a button-only change. Left untouched; flagged here
  as a follow-up.

## `/fb/scrape_url` — llm-extract image path filters out non-vehicle assets (2026-08-26)

Follow-up to the JS-render fix above: on `toyotaofhollywood.com`, two non-vehicle images (a
`userway.org` accessibility-widget spinner icon and a site-theme decorative PNG) were leaking
into the `image_source=llm-extract` result and sorting to the front of the list, which would
show a junk thumbnail instead of the car — the "generic badge thumbnail" part of the original
report. See `SESSION_LOGS/2026-08-26_0015_toyota-hollywood-image-filter.md`.

Fix: `api/main.py` adds `_is_likely_non_vehicle_image(url)` — a domain blocklist
(`userway.org`), a `.svg`-extension check, and a word-boundaried path-segment regex
(`theme(s)`, `icon(s)`, `logo(s)`, `sprite`, `spinner`, `widget`) — applied only in the
`image_source=llm-extract` fallback branch of `scrape_url`. The Dealer.com `wisVehicle`
gallery branch (`_extract_dealercom_gallery`) is structurally unreachable by this filter and
has zero code changes.

Verified directly against the two known-junk URLs (both correctly excluded) and against an
adversarial "false positive" filename (`logotype-of-the-car.jpg`, correctly kept — the regex
requires a whole path segment, not a substring match). Unexpected bonus: live-tested against a
Taverna Chrysler (Dealer.com) VDP whose `wisVehicle` blob didn't match (unrelated, pre-existing
VIN gap), the filter also correctly zeroed out 5 franchise-brand-logo images that were
previously returned as "vehicle photos" on the `llm-extract` fallback.

**Not fully provable end-to-end live**: FireCrawl's `llm-extract` image list is
non-deterministic per page (same behavior already documented for DealerInspire) — no live run
in this session reproduced the original junk images to test the filter against a live
response containing them. The direct unit check against the exact previously-observed junk
URLs is the authoritative verification.

**New open item found while verifying, not caused by this change**: `mboftampabay.com`
(Mercedes-Benz of Tampa), the dealer used to verify the original `wisVehicle` gallery fix on
2026-07-31, no longer returns a `wisVehicle` blob match on the one live page checked
(`_extract_dealercom_gallery` → 0). Possibly the same kind of site-drift as the Taverna/Coral
Springs sentinel staleness noted below, or a real regression — not investigated further here
(out of scope: `_extract_dealercom_gallery` was explicitly not to be touched this session).

## `/fb/scrape_url` — VIN-mismatch now errors explicitly (2026-07-30)

Diagnosed a report of Arrigo CDJR detail pages "returning nothing" — see
`SESSION_LOGS/2026-07-30_2156_arrigo-diagnosis.md`. Root cause was **not** a FireCrawl block
or a JS-rendered shell on live pages: it was stale/sold Arrigo VDP URLs. Arrigo's
DealerInspire platform serves an expired listing as HTTP 200 with a generic homepage shell
(no VIN, no real gallery photos, just marketing banners), and the LLM extractor scraped that
banner text into a bogus "vehicle". `/fb/scrape_url` then silently returned `vehicles[0]` —
the wrong, hallucinated vehicle — with no error, whichever VIN was expected.

Fixed in `api/main.py` (`scrape_url`) — see
`SESSION_LOGS/2026-07-30_2213_vin-mismatch-explicit.md`: the endpoint now parses a VIN out of
the request URL itself (`_extract_vin_from_url`) when the client doesn't supply one (the
extension currently never does — `service_worker.js` posts only `{url}`), and returns an
explicit `404` naming the expected VIN when no extracted vehicle matches it, instead of
silently falling back to `vehicles[0]`. URLs with no parseable VIN (e.g. Dealer.com's
opaque-hash VDP URLs, used by Taverna) are unaffected — existing `vehicles[0]` behavior is
preserved for that case, since it's not itself an error.

Known follow-ups:
- The extension itself still never sends `body.vin`; the new error path is currently reached
  only via URL-parsed VIN, which is a no-op on VIN-less URL platforms (Dealer.com).

### `regression_test.py` sentinels refreshed (2026-07-30, addendum)

The Taverna sentinel URL was stale (404, dead domain `tavernacdjr.com`). Replaced with a live
used-vehicle VDP on the current domain (`tavernachryslerdodgejeepramfiat.com`) — used, not
new, because new-vehicle pages on that platform show MPG instead of an odometer reading and
FireCrawl's extractor non-deterministically returned an empty Mileage field for them. Added a
second sentinel, a live Arrigo VDP, so DealerInspire-platform coverage isn't lost now that
Taverna is on Dealer.com. Holman remains the canary, unchanged. All three pass consistently;
see `SESSION_LOGS/2026-07-30_2213_vin-mismatch-explicit.md` addendum for verify output. Note:
these are live third-party dealer URLs and can go stale again (vehicle sold, site
redesign) — re-harvest sentinel URLs if they start failing. **Superseded 2026-08-14**: the
sentinel URLs now live in `api/live_smoke.py` and `regression_test.py` is deleted; see the
test-rewrite section at the end of this file.

## `/fb/scrape_url` now returns the full photo gallery on Dealer.com VDPs (2026-07-31)

**Fixed.** Diagnosis: `SESSION_LOGS/2026-07-30_0038_mercedes-tampa-diagnosis.md`.
Fix: `SESSION_LOGS/2026-07-31_0057_dealercom-photo-fix.md`.

Mercedes-Benz of Tampa (`mboftampabay.com`, Dealer.com) VDPs returned only 4 of 33 photos. All 33
are server-rendered into the initial HTML as a `wisVehicle.images` JSON array inside a `<script>`
tag, but `scrape_url` requested only `formats: ["markdown", "extract"]` and FireCrawl's
HTML→markdown conversion drops `<script>` contents — so just 6 URLs reached the LLM extractor, which
picked 4. Not lazy-load or pagination; no headless browser needed.

`scrape_url` now also requests `rawHtml` and parses the blob directly
(`_extract_dealercom_gallery` + `_scan_json_literal` in `api/main.py`, stdlib `json`/`re` only, no new
deps). Falls back to the previous LLM-extracted list verbatim on any page without the blob. The log
line reports which source was used: `images=N (src=wisVehicle|llm-extract)`.

- Verified 4 → **33** on both MB Tampa VDPs; deterministic across 3 consecutive runs (byte-identical
  URL lists). The LLM path it replaces was not — Arrigo returns 10/11/26 photos run-to-run.
- Blob format verified consistent across **four** VDPs / three dealer groups (MB Tampa ×2, Taverna,
  Courtesy Cars) before implementing: always `"wisVehicle":{"images":[…]}`, entries
  `{alt,id,provider,title,uri}`, count matching the page's own `1 of N Photos` counter.
- Do **not** pin the image host (Taverna uses `images.dealer.com`, others `pictures.dealer.com`) or
  filter by dealer slug (Courtesy Cars legitimately serves `mercedesbenzoftampa`-slug photos).
- The `crownnissangreenville` template stray **cannot** reach the blob — checked all four; it lives
  outside it. No slug/domain filter was added on purpose.

Known follow-ups:
- **The Holman canary URL is stale**: it 404s through the real endpoint (URL VIN
  `2HGFE2F26TH600118`, page now serves `2HGFE2F51TH607925`) while `regression_test.py` reports PASS,
  because the harness takes `vehicles[0]` and has no VIN check. Confirmed pre-existing at `9c67790`,
  unrelated to this fix. Re-harvest the URL; consider porting the VIN-match into the harness.
- ~~`regression_test.py` duplicates `scrape_url`'s logic and does **not** exercise this fix; harness and
  endpoint now disagree on both VIN handling and photo sourcing.~~ **Resolved 2026-08-14** — the harness is
  deleted and `api/test_scrape_endpoints.py` covers both the VIN match/mismatch and the wisVehicle gallery
  through the real endpoint.
- DealerInspire photo counts are still LLM-sourced and unstable (10–26 on one unchanged Arrigo page).
- `rawHtml` raises the FireCrawl response to ~860 KB–1.5 MB per VDP (from ~30 KB); no timeouts seen at
  the existing 60 s budget.

## Scrub concurrency capped at 3 in-flight requests (2026-07-31)

`extension/panel.js` (`onScrubToggle`) used an unbounded `Promise.all` firing one
`POST /fb/scrub_image` per photo with no ceiling — flagged in-code as audit finding P-02
(billed-per-image usage risk on vehicles with many photos). Replaced with a fixed-size worker
pool (`runWithConcurrencyLimit`, new `SCRUB_CONCURRENCY_LIMIT = 3` constant): at most 3 scrub
requests run at once, dispatch order follows the input photo order, and one photo failing no
longer risks affecting the rest of the batch (each iteration already caught its own errors, so
this was already true, but the pool preserves it explicitly). `{scrubbed: false}` passthrough,
the scrub request itself, response handling, and tier gating are all unchanged. See
`SESSION_LOGS/2026-07-31_0142_scrub-concurrency-cap.md`.

Verified against the exact shipped pooling logic via a Node harness (mocked `/fb/scrub_image`
calls, real function under test) — peak-3 concurrency and full-batch completion despite a
mid-batch failure both confirmed. **Not yet verified against a live Chrome side panel + Network
tab** (no live Standard-tier session available in this environment) — flagged as a follow-up in
the session log.

## Tier value renamed `free` → `no_tier` (2026-08-13)

There is no free tier (`docs/DESIGN_scrub-usage-limits.md` §9.3), so `"free"` named an entitlement
that does not exist. The value meaning *no active paid subscription* is now `"no_tier"` across the
backend, the DB, and user-facing copy.

- **Backend** — `api/main.py` writes `"no_tier"` at `/auth/register`, on
  `customer.subscription.deleted`, and as the row-lookup-miss fallback in the scrub gate and
  `/usage/status`. Tests updated to match.
- **Config guard** — `api/usage_config.py` rejects a `tiers` key named *either* `no_tier` or `free`,
  compared after `.strip().lower()` normalization so `"  No_Tier "` cannot slip past. Both spellings
  stay barred deliberately: `tier_allowance()` resolves tiers by normalized key, so a `"free"` key
  would otherwise be honoured as a real allowance. One test per spelling, plus a case/space test.
- **Copy** — `website/account.html` shows "No active subscription" (CSS class `.plan-badge.no-tier`);
  `website/privacy.html` describes the tier as "(none or standard)".
- **Migration** — `api/sql/20260811_rename_free_tier_to_no_tier.sql`. Re-runnable by construction.
  It does three things: updates existing `users.tier` rows, **resets the column default**
  (`ALTER TABLE users ALTER COLUMN tier SET DEFAULT 'no_tier'` — the default lives in the schema, not
  the repo, so grep cannot find it; leaving it would let `'free'` back in on any INSERT that omits
  `tier`), and rewrites `usage_periods.tier_snapshot`.
  It deliberately does **not** add a CHECK constraint barring `'free'`: during the deploy window the
  old webhook code can still write it, and a CHECK would turn a harmless, still-blocked write into a
  webhook 500 and a Stripe retry storm.

**Ordering — deploy the API first, then run the migration**, then re-run the migration as a sweep to
catch anything the old code wrote in the interim. The rename is behaviourally inert in either order
(every tier gate is a positive allowlist — `tier_allowance()` returns `None` for any tier absent from
the config, so `'free'` and `'no_tier'` both resolve to "no entitlement" and are correctly *blocked*,
never wrongly granted), but sweeping after the deploy is what makes the data converge.

Status: **done and live (2026-08-13).** Pushed (`0490455`), API manually deployed, migration applied,
sweep re-run clean. Production now reads 11 users at `tier='no_tier'`, 4 at `'standard'`, column
default `'no_tier'::text`; `usage_periods` is empty so the `tier_snapshot` rewrite was a no-op.
The re-run swept 0 rows, which also confirms the deployed API is not writing `'free'`.
See `SESSION_LOGS/2026-08-13_tier-rename-no-tier.md`.

## Supabase

Custom `users` table (NOT Supabase Auth):
- id, email, password_hash, tier, stripe_customer_id, created_at
- `tier` is `'standard'` or `'no_tier'` (was `'free'` — see the rename section above). Column default
  is set by the rename migration; until that migration runs, the live default is still `'free'`.

## Render env vars required (web service)

- OPENAI_API_KEY
- SUPABASE_URL
- SUPABASE_SERVICE_KEY
- JWT_SECRET

## Stripe

Sandbox mode. Price ID: `price_1TlzXPRvbsBXVbcqerMgexrZ`

## Next features (in order)

1. `feature/stripe-billing` — checkout + webhook, flip tier on payment
2. `feature/auth-gate` — login screen in extension, JWT stored, validated before scrape
3. Tier check in scraper — paid=full, unpaid=blocked
4. Distribution — WordPress landing page, Chrome Web Store submission

## Scrape-endpoint tests rewritten (2026-08-14)

`api/regression_test.py` is **deleted**. It never called `api/main.py` — it re-declared `_FC_SCHEMA`,
`_FC_KEY_MAP` and `_strip_body_type_suffix` and ran its own copy of `scrape_url` against FireCrawl, so it
could not observe a regression in the endpoint. The two open follow-ups above say as much: it reported PASS
on the Holman URL that 404s through the real endpoint (its copy took `vehicles[0]` and had no VIN check),
and it never exercised the Dealer.com gallery fix. It also had no assertions and always exited 0, and it
matched pytest's `*_test.py` collection pattern, so a bare `pytest api/` fired real billed FireCrawl calls.

Replaced by two files with clearly separate jobs:

- **`api/test_scrape_endpoints.py`** — 47 tests, in-process, free, ~1.3s. Drives the real app through
  `TestClient` with only FireCrawl (`api.main.requests`) and OpenAI (`api.main.client`) mocked, following the
  convention already used by `test_scrub_metering.py`. Covers, as the endpoint's own code: JWT gating on both
  scrape endpoints (and that a rejected request never reaches the paid API), VIN-from-URL matching, the
  VIN-mismatch 404, client-VIN precedence, the no-VIN `vehicles[0]` fallback, FireCrawl 502/404 paths, the
  full Title-Case field contract, body-type suffix stripping, the Fuel Type default, wisVehicle gallery
  extraction incl. proximity-window and dedupe behavior, `/fb/extract_html`'s JSON-from-prose parsing, its
  degrade-don't-500 failure path, and the image-selection caps. Brings `pytest api/` from 137 to 184 tests.
- **`api/live_smoke.py`** — the live checks, run **manually**, costs one FireCrawl scrape per run. Health, a
  real login + `/auth/verify` against the real user table, the auth gate (free), and one billed dealer scrape.
  Exits non-zero on failure. Named to match neither pytest collection pattern so it cannot be picked up by an
  automated run. Needs `SMOKE_EMAIL`/`SMOKE_PASSWORD`; honors `SMOKE_API_BASE`.

The in-process suite was verified by mutation, not just by passing: 15 deliberate breaks in `main.py` (drop
the VIN-mismatch 404, drop the suffix strip, stop requesting `rawHtml`, remove either auth gate, drop the Fuel
Type default, drop the URL filter, turn the graceful LLM-failure path into a 500, widen the proximity window,
raise the 60/8 caps, drop the gallery dedupe, soften the no-vehicles 404, match VINs on a prefix) were each
caught by a named failing test. Two of the fifteen initially survived and exposed real gaps in the tests — no
near-miss VIN fixture, and a stray-gallery fixture placed where the proximity guard rejects it regardless of
window size — both since covered.

Known follow-ups:
- ~~The Holman canary URL is still stale (not re-harvested here)~~ **Resolved 2026-08-14** — see the
  "Holman canary replaced" section below. `holmanhonda.com` turned out to be gone entirely, not just stale.
- `api/test_scrape.py` is a leftover of the same kind — duplicated scraper logic, real FireCrawl calls under
  `__main__`. It defines no tests so pytest collects nothing from it; left in place, but it has no remaining
  purpose that `live_smoke.py` doesn't serve.

## `/fb/scrape_url` — conditional JS-render for client-side-templated VDPs (2026-08-25)

Toyota of Hollywood (`toyotaofhollywood.com`) was diagnosed as rendering VDPs via
Mustache-style client-side templates — raw HTML has unpopulated `{{placeholder}}` markers
until JS runs, so FireCrawl's default pre-JS fetch previously (per the report) returned empty
titles and ~2 static template-asset photos instead of the real gallery. This is a different
root cause from the Dealer.com `wisVehicle` blob case and the DealerInspire bot-detection
redirect case — neither of those code paths was touched.

Fix: `api/main.py` now builds the FireCrawl request body conditionally. A new
`_needs_js_render(url)` helper (hostname match against `_JS_RENDER_DOMAINS = {"toyotaofhollywood.com"}`)
adds `"waitFor": 5000` to the `/v1/scrape` request only for that domain; every other domain's
request is byte-identical to before. `scrape_url` calls the FireCrawl REST API directly via
`requests.post` (not the `firecrawl-py` SDK), so `waitFor` support was confirmed against the
live v1 API, not inferred from the installed SDK version. See
`SESSION_LOGS/2026-08-25_1530_toyota-hollywood-js-render.md`.

**Open question — could not reproduce the reported symptom live.** Every current
`toyotaofhollywood.com` VDP tried (three different URLs/templates) already returned fully
populated titles and a full photo gallery **even without** `waitFor`. The fix is safe to ship
(inert on every other domain, and doesn't break the Toyota domain either), but its actual
effect on the originally reported bug is unverified — the site may have changed since
diagnosis, or the failing page may be a URL/template variant not found in this session.
Needs a re-check against a URL known to currently exhibit the bug.

Also confirmed (via `git stash` back to the pre-fix commit) that the Taverna and Coral
Springs Honda `live_smoke.py` sentinels are currently 404ing on both old and new code —
stale sentinel URLs (sold vehicles), not a regression from this change. Both need
re-harvesting, same pattern as the earlier Holman staleness below.

## Holman canary replaced with Coral Springs Honda (2026-08-14)

`holmanhonda.com` no longer resolves/serves — the dealer's site is gone, not just carrying a stale VIN as
previously recorded. Nothing on that domain to re-harvest. Replaced the `holman` target in `api/live_smoke.py`
with `coralsprings`, a live DealerInspire-platform VDP (same VIN-in-URL-slug shape Holman had, so DealerInspire
coverage isn't lost):

```
https://www.coralspringshonda.com/viewdetails/used/3czru5h54mm718155/2021-honda-hr-v-sport-utility
```

2021 Honda HR-V EX, VIN `3CZRU5H54MM718155` (in the URL slug), used listing with a real odometer reading.
Note: the bare page 406s to an unidentified/no-UA client (e.g. plain `curl`) but returns 200 to a normal
browser UA; FireCrawl fetches with a real UA and is unaffected. Verified live via `api/live_smoke.py
--target coralsprings` — see the verification run recorded alongside this entry.

## bug_reports table + POST /bugs (2026-09-08) — table live, endpoint not yet deployed

New `bug_reports` table (`api/sql/20260907_bug_reports.sql`) applied live to the Supabase project via
MCP (`bug_reports` confirmed present with RLS on, correct columns, FK to `users`) and `POST /bugs`
added in `api/main.py` (same `_require_jwt`/`{detail}` pattern as `/billing/*`). Mocked tests
(`api/test_bugs.py`) pass. **Not yet on Render** — this repo is ahead of `origin/main` and hasn't been
pushed, so `/bugs` isn't in the list above yet; add it once deployed. Live end-to-end verification
(real JWT → 200 → row visible) was not completed against a running server in this session — see
`SESSION_LOGS/2026-09-08_0424_bug-reports-endpoint.md` for what was verified (schema/RLS via direct
Supabase MCP insert/read/delete) versus what's still open (local `/auth/login` 500, deploy).

## Follow-up needed: both live_smoke.py sentinels are stale (2026-09-08)

Pushed the 7 pending commits to `origin/main` (`efda45c..1c363f2`) and confirmed the Render deploy
went live. Ran `api/live_smoke.py --target taverna` and `--target coralsprings` against the deployed
service post-deploy — both failed, same result before and after the deploy, so neither is a
deploy regression:

- **Taverna Chrysler** (`tavernachryslerdodgejeepramfiat.com`, 2019 Pacifica): the listing URL now
  returns **HTTP 410 Gone** when fetched directly — the page itself is dead, not just missing the
  vehicle. `/fb/scrape_url` still returns 200 with a near-empty stub (Year/Make/Model/Fuel Type
  only, 0 images) because FireCrawl scrapes *something* off the dead URL, but there's no real
  listing left to extract from.
- **Coral Springs Honda** (`coralspringshonda.com`, 2021 HR-V, VIN `3CZRU5H54MM718155`): confirmed
  live by fetching the page directly — that VIN is no longer in inventory (sold). Current listings
  are 2022/2024 HR-Vs only. `/fb/scrape_url` correctly 404s with
  `"FireCrawl extracted vehicle data from this URL, but none of it matches VIN ... (expected from
  the request)."`

Both need replacement sentinel URLs, same pattern as the Holman → Coral Springs replacement above.
Not done in this session — re-harvesting live VDP URLs is a separate task. Coral Springs itself was
only harvested 2026-08-14, so canary vehicles on these platforms are going stale faster than
expected; worth a shorter recheck cadence once replaced.
