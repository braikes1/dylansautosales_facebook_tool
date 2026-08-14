# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Auto Bot (extension name "MarketFill") is a Chrome side-panel extension + FastAPI backend that scrapes
vehicle listings from dealership inventory sites and pre-fills Facebook Marketplace vehicle listing forms.

- `extension/` — unpacked Chrome MV3 extension (side panel + content script + service worker). No build step;
  load it directly via `chrome://extensions` → Developer mode → Load unpacked.
- `api/` — FastAPI server deployed to Render (`https://dylansautosales-facebook-tool.onrender.com`, service name
  `postbot-website` in `render.yaml` is actually the static `website/` site — the API itself is a separate Render
  web service, not defined in this repo's `render.yaml`).
- `website/` — static marketing/account site (Stripe checkout landing pages), deployed as a Render static site.
- `docs/STATE.md` — running log of what's live in production and what's next. Check/update this when you ship
  a feature or change what endpoints exist.

## Running the API locally

```bash
cd api
pip install -r requirements.txt
export OPENAI_API_KEY="sk-..."      # required
uvicorn main:app --reload            # http://127.0.0.1:8000
```

Required env vars for full functionality: `OPENAI_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `JWT_SECRET`,
`STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `FIRECRAWL_API_KEY`. The app will start without them, but the
corresponding endpoints will fail (Supabase client is `None` if URL/key are unset).

## Tests

Tests live in `api/` but **must be run from the repo root**, not from inside `api/`, because they import via
`from api.main import app` (relies on rootdir-based import, not an installed package — there is no
`api/__init__.py` or `conftest.py`).

```bash
python -m pytest api/ -v                            # everything mocked — free, ~40s, run constantly
python -m pytest api/test_scrape_endpoints.py -v    # /fb/scrape_url + /fb/extract_html
python -m pytest api/test_auth.py -v                # auth endpoints (register/login/verify)
python -m pytest api/test_billing.py -v             # Stripe checkout/webhook/portal
```

Every `test_*.py` sets dummy env vars (`os.environ.setdefault(...)`) before importing the app, so they run
without real credentials. The established pattern throughout is: run the real app via `TestClient(app)` and
mock only the paid third parties at the module attribute — `patch("api.main.supabase", ...)`,
`patch("api.main.client", ...)` for OpenAI, `patch("api.main.requests", ...)` for FireCrawl,
`patch("api.main.stripe...")`. **Follow it rather than reimplementing endpoint logic in a test** — that is what
the deleted `regression_test.py` did, and it reported PASS while the endpoint it claimed to cover was
returning 404 (see `docs/STATE.md`).

`api/live_smoke.py` is the one thing that talks to the outside world. It is **not** collected by pytest (its
name matches neither `test_*.py` nor `*_test.py`, deliberately) and it **costs real money** — one FireCrawl
scrape per run. Run it by hand after a deploy or to re-validate the sentinel dealer URLs, never on every change:

```bash
python api/live_smoke.py --list             # show sentinel targets
python api/live_smoke.py                    # health + real login + 1 billed dealer scrape
```

It needs `SMOKE_EMAIL` / `SMOKE_PASSWORD` (a real `tier=standard` account) in `api/.env` or the environment,
and honors `SMOKE_API_BASE` to point at something other than production.

`test_scrape.py` is a leftover standalone script in the same mold as the old `regression_test.py` — it
duplicates scraper logic and hits FireCrawl from `__main__`. It defines no tests, so pytest collects nothing
from it; prefer `test_scrape_endpoints.py` and `live_smoke.py`.

## Building the desktop app

`autobot.spec` is a PyInstaller spec that bundles `api/` + `extension/` behind a `launcher.py` entry point (not
currently present at repo root — recreate it if rebuilding the desktop distributable). Build with
`pyinstaller autobot.spec`.

## Architecture

### Data flow: dealer page → Facebook listing

1. **Card scraping** (`extension/panel.js`, `scrapeVehiclesOnPage`, injected via `chrome.scripting.executeScript`
   into the active dealer tab): finds individual vehicle cards on an inventory/listing page and extracts a
   lightweight summary (title, price, mileage, VIN, image, detail-page URL) for each.
   - **Card detection is two-tier**: primary strategy (`findRepeatingCards`) looks for a DOM group of 5+
     sibling elements sharing tag+class where ≥70% individually contain a price and a VIN/stock#— this is the
     real per-vehicle card grid. Falls back to keyword-scoring individual elements (price/VIN/mileage keyword
     hits) only when no repeating group is found. The primary approach exists specifically to avoid picking a
     parent wrapper that spans multiple vehicles.
   - **VIN-anchoring**: once a VIN is found in a card's text, both the detail-page link (`findLinkNearVin`) and
     the thumbnail image (`findImageNearVin`) are looked up by walking DOM ancestors *up from the VIN text
     node* rather than just taking `card.querySelector(...)` — this prevents grabbing a sibling vehicle's link/
     photo when the "card" element is actually a coarser wrapper containing several vehicles.
   - Titles are normalized to `Year Make Model` only (`cleanVehicleTitle`), stripping trim/drivetrain/body-style
     marketing suffixes.

2. **Detail enrichment** (user clicks a card → `openDetailFor` in `panel.js` → `FETCH_DETAIL_VIA_API` message →
   `service_worker.js`): the service worker tries two paths in order:
   - **Primary**: `POST /fb/scrape_url` — server-side fetch via FireCrawl with a structured extraction schema
     (`_FC_SCHEMA` in `api/main.py`), matched to the clicked vehicle by VIN when multiple vehicles are on one
     page.
   - **Fallback** (if FireCrawl/scrape_url fails): open the detail URL in a hidden background tab, extract
     `outerHTML` + image candidates via an injected content function, then `POST /fb/extract_html`, which uses
     two separate GPT-4o-mini calls (one for structured fields, one to pick real vehicle photos out of noisy
     `<img>` candidates, discarding logos/icons).
   - `api/ai_scraper.py` (`scrape_vehicle`) is a similar but standalone requests+BeautifulSoup+LLM scraper —
     not wired into `main.py`'s endpoints; kept for reference/manual use.

3. **Sending to Facebook** (`sendToFacebookFromDetail` in `panel.js` → `FB_OPEN_MARKETPLACE` message →
   `service_worker.js` opens `facebook.com/marketplace/create/vehicle` and stores the listing in memory
   (`latestListing`) → `extension/facebook_fill.js` content script, injected only on that FB URL, fetches it via
   `FB_GET_VEHICLE_DATA` and fills the composer). Facebook's inputs are React-controlled, so
   `facebook_fill.js` sets values through the native property setter (`setNativeValue`) and dispatches synthetic
   `input`/`change`/`KeyboardEvent`s rather than just assigning `.value` — direct assignment is swallowed by
   React's controlled-input reconciliation.

### Auth + billing (in `api/main.py`)

- Custom user table in Supabase (**not** Supabase Auth) — `users(id, email, password_hash, tier,
  stripe_customer_id, created_at)`. Passwords are bcrypt-hashed; sessions are stateless JWTs
  (`{email, tier}` signed with `JWT_SECRET`), no server-side session store or refresh tokens.
- `extension/panel.js` gates the entire scraper UI behind login: on side-panel load it checks
  `chrome.storage.local` for a saved token, calls `/auth/verify`, and only calls `init()` (the scraper UI) if
  `tier === "standard"`. Users without an active subscription (`tier === "no_tier"`) see a "no subscription"
  view instead.
- Stripe is subscription-mode Checkout; tier flips happen only via the `/billing/webhook` handler
  (`checkout.session.completed` → tier=standard, `customer.subscription.deleted` → tier=no_tier), keyed by
  `stripe_customer_id`, not polled from the extension.

### Extraction result shape

Both scraping endpoints (`/fb/extract_html`, `/fb/scrape_url`) return the same Title-Case field dict (`Mileage`,
`VIN`, `Year`, `Make`, `Model`, `Price`, `Interior Color`, `Exterior Color`, `Body Type`, `Description`, plus
`images`) so `panel.js` and `facebook_fill.js` don't need to branch on which path produced the data.

## Known in-progress direction

See `docs/STATE.md` for the current live endpoint list and near-term roadmap (billing → auth-gate → tier
enforcement → distribution); update it when endpoints or the roadmap change.
