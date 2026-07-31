# AutoBot — Project State as of July 30, 2026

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
- `/auth/verify` — JWT decode + return {email, tier}
- `/billing/create-checkout`, `/billing/portal`, `/billing/webhook` — Stripe subscription flow

## Website

- `website/account.html` — post-sign-in account view (hard auth redirect to `login.html` if no token).
  "Chrome Extension" card (`#extensionCard`) is visible only for `tier === 'standard'` and now links to the
  published Chrome Web Store listing (`#extensionBtn`, opens in a new tab). Previously a `href="#"` placeholder.
  Fixed in commit `e936664`; that commit sat unpushed for a while so the live site kept serving the old
  `href="#"` version even though local code was correct — pushed to `origin/main` on 2026-07-13. If a future
  "the code is right but it's not working live" report comes up, check `git log origin/main -1` vs local HEAD
  before assuming a code bug — `postbot-website` (Render static site) only redeploys off pushed commits.
- `website/success.html` — post-checkout landing page. Has its own `#extensionBtn` with the same unwired
  `href="#"` placeholder, but the button is **not** gated by auth state at all (renders regardless of token
  presence) — fixing it the same way would either leave it visible to signed-out visitors or require adding
  auth-gating logic to the page, which is out of scope for a button-only change. Left untouched; flagged here
  as a follow-up.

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
redesign) — re-run `python api/regression_test.py` periodically and re-harvest sentinel URLs
if it starts failing.

## Supabase

Custom `users` table (NOT Supabase Auth):
- id, email, password_hash, tier, stripe_customer_id, created_at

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
