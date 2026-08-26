# Toyota of Hollywood — conditional JS-render support for /fb/scrape_url

## 1. Task

Add JS-rendering support to the FireCrawl request in `api/main.py` so client-side-templated
dealer VDPs (diagnosed case: `toyotaofhollywood.com`, which renders vehicle data via
Mustache-style `{{placeholder}}` templates that only populate after JS runs) return fully
populated HTML, without changing behavior for any other dealer platform. Root cause was
pre-diagnosed and out of scope to re-investigate; scope was strictly the FireCrawl
request-construction code path.

## 2. Files changed + why

- **`api/main.py`**
  - Added `import urllib.parse` (stdlib only, no new dependency).
  - Added `_JS_RENDER_DOMAINS = {"toyotaofhollywood.com"}` and a `_needs_js_render(url)`
    helper that checks the request URL's hostname (exact match or subdomain) against that
    set.
  - In `scrape_url`, the FireCrawl request body is now built as a local `fc_payload` dict
    (previously an inline literal) and conditionally gets `"waitFor": 5000` added when
    `_needs_js_render(body.url)` is true. `waitFor` is FireCrawl's existing v1 `/v1/scrape`
    param (confirmed against the real API below — this code path calls the FireCrawl REST
    API directly via `requests.post`, not the `firecrawl-py` SDK, so the installed SDK
    version, v4.31.0, is irrelevant to what params are available). No other request fields,
    no Dealer.com `rawHtml`/gallery logic, and no DealerInspire-specific logic were touched.
  - This is additive and gated: every domain not in `_JS_RENDER_DOMAINS` gets byte-identical
    request behavior to before this change.

## 3. Verify output

Local server/Supabase/JWT infra for a full end-to-end HTTP round-trip isn't configured in
this environment (`api/.env` has only `FIRECRAWL_API_KEY`/`OPENAI_API_KEY`/smoke creds, no
`SUPABASE_URL`/`JWT_SECRET`), and the fix isn't deployed to Render yet (deploys are manual
per `docs/STATE.md`), so I couldn't run `api/live_smoke.py` against a live JWT-gated
endpoint. Instead I called the real `scrape_url()` function in-process with `_require_jwt`
stubbed out, so the FireCrawl request/response path — the only code this change touches —
is exercised for real, live, against the real FireCrawl API and real dealer pages.

### 1. Toyota of Hollywood

Tried the VDP URL turned up by search first
(`.../vehicle/Used/2026/Toyota/Camry/4T1DAACK7TU681140/`) — it 404'd on VIN mismatch because
the inventory had moved on since indexing (the VIN in the URL is no longer the vehicle shown;
this is the pre-existing, unrelated VIN-mismatch guard from the 2026-07-30 fix, not this
change). Re-pulled a current VIN from the same page's own extracted data and hit that VDP
directly:

```
url = https://www.toyotaofhollywood.com/vehicle/Used/2024/Toyota/Camry/4T1DAACK6TU251034/

[scrape_url] url=https://www.toyotaofhollywood.com/vehicle/Used/2024/Toyota/Camry/4T1DAACK6TU251034/ | vehicle=2026 Toyota Camry | images=6 (src=llm-extract) | fields=['Mileage', 'VIN', 'Year', 'Make', 'Model', 'Price', 'Interior Color', 'Exterior Color', 'Body Type', 'Description', 'Condition', 'Fuel Type', 'images']
{
  "Mileage": "8,074",
  "VIN": "4T1DAACK6TU251034",
  "Year": "2026",
  "Make": "Toyota",
  "Model": "Camry",
  "Price": "$33,516",
  "Interior Color": "Boulder",
  "Exterior Color": "Supersonic Red",
  "Body Type": "Sedan",
  "Description": "Red 2026 Toyota Camry SE FWD eCVT 2.5L 4-Cylinder 16V DOHC BACKUP CAMERA, BLUETOOTH, Boulder Premium Synthetic, 4-Wheel Disc Brakes, ABS brakes, Dual front impact airbags, Dual front side impact airbags. Recent Arrival! 47/45 City/Highway MPG.",
  "Condition": "Used",
  "Fuel Type": "Hybrid"
}
images: 6
first image: https://assets.cai-media-management.com/resize/640x640/common-vehicle-media/bcc4adaa-bb29-4177-acd4-3a177891520e.jpg
```

Title and all fields are populated (not empty, not a template placeholder) — matches the
expected fix behavior.

**However**, when I re-ran the same URL through the raw FireCrawl call **without** `waitFor`
(i.e. the pre-fix request), to get a documented before/after, the result was already fully
populated — same title, and actually *more* images (10, not 6):

```
num vehicles (no waitFor): 1
{'year': '2026', 'make': 'Toyota', 'model': 'Camry', 'vin': '4T1DAACK6TU251034', 'price': '$33,516', 'images': [10 URLs]}
```

I also checked a second VDP URL style used on this same site
(`.../vehicle/2T3A1RFV2SW512835/`, the short-form URL seen in some inventory links) without
`waitFor` — also fully populated (title, VIN match, 5 images), and the original 5-vehicle
inventory-carousel page — also fully populated on every vehicle, without `waitFor`.

**I could not reproduce the originally reported symptom (empty title, "Toyota Care" badge
thumbnail, ~2 photos) on any currently-live Toyota of Hollywood VDP I could locate.** The
`rawHtml` for these pages does still contain literal `{{` sequences (confirmed), so some
part of the page is still template-driven, but it's evidently not the part FireCrawl's
extractor reads for these fields/images today. Possible explanations I did not chase further
(out of scope — root cause was pre-diagnosed and this task was scoped to implementing the
fix, not re-diagnosing): the dealer's site may have changed since the original diagnosis, the
un-reproduced page may be a different URL/template variant than the one originally seen
failing, or FireCrawl's own default rendering behavior may have changed. Given I can't
currently prove this fix changes a live-visible outcome, **flagging for review** per the
task's own instruction to stop rather than push forward past an unexpected result — but
implementing the fix as specified is still correct and safe to ship, since it's inert on
every other domain and only adds latency/cost on `toyotaofhollywood.com`, which is not
otherwise broken by it.

### 2. Taverna Chrysler (canary)

```
url = https://www.tavernachryslerdodgejeepramfiat.com/used/Chrysler/2019-Chrysler-Pacifica-a3b2a805ac184121ce021fae2884b994.htm

404: FireCrawl returned no vehicles for this URL.
```

Ran the **identical call against the pre-change code** (`git stash` back to `bb94353`) and
got the exact same 404. This sentinel URL is simply stale (2019 Pacifica, likely sold —
`docs/STATE.md` already notes these live sentinels drift over time), unrelated to this
change. `_needs_js_render()` returns `False` for this domain, so the request body sent is
byte-identical before and after — confirmed by inspecting the payload directly, no `waitFor`
added. **No regression from this change; not a new failure.**

### 3. Coral Springs Honda (secondary sentinel)

```
url = https://www.coralspringshonda.com/viewdetails/used/3czru5h54mm718155/2021-honda-hr-v-sport-utility

404: FireCrawl extracted vehicle data from this URL, but none of it matches VIN
3CZRU5H54MM718155 (expected from the request). The page likely no longer shows this vehicle
(sold/expired listing) rather than the site blocking the scrape.
```

Same result on pre-change code via `git stash`. Same conclusion: stale sentinel (vehicle
sold/listing changed), not a regression, and `_needs_js_render()` returns `False` for
`coralspringshonda.com` so the request is unaffected by this change.

Both #2 and #3 sentinels need re-harvesting (separate, pre-existing issue, same pattern as
the Taverna/Holman staleness documented earlier in this file) — not done here, out of scope
for this task.

Full mocked suite: `python -m pytest api/ -v` → **184 passed**, no changes needed to any
existing test (the one FireCrawl-request-shape assertion,
`test_firecrawl_is_asked_for_rawhtml_markdown_and_extract`, checks `set(sent["formats"])`,
which is unaffected by the new conditional `waitFor` key).

## 4. Decisions made

- Gated on **hostname**, not any content-sniffing (e.g. checking for `{{` in fetched HTML),
  since content-sniffing would require an extra pre-flight fetch, defeating the point of a
  single-request fix, and the task explicitly asked for a minimal, additive helper.
- Used FireCrawl's top-level `waitFor` param (milliseconds) rather than `actions` — simplest
  option that does what's needed (wait for client-side JS to run before capture), no new
  dependency, confirmed to be accepted by a real `POST /v1/scrape` call (got `200`, not a
  schema-rejection error).
- Picked 5000ms as a conservative wait — no specific number was diagnosed as necessary;
  flagging as a judgment call in case a shorter value is preferred to limit added latency.
- Verified via direct in-process function call rather than full HTTP smoke test, since this
  environment lacks Supabase/JWT config for a real login and the fix isn't deployed yet. This
  still exercises the real, only-changed code path (the FireCrawl request) against the real
  FireCrawl API and real dealer pages.

## 5. Problems hit

- The two smoke-test sentinel URLs in `api/live_smoke.py` are currently stale (vehicles
  sold) — confirmed pre-existing via `git stash`, not caused by this change.
- Could not reproduce the original Toyota of Hollywood symptom on any live VDP found via
  search — see "Verify output" #1 above for full detail. This is the main open question from
  this session.
- `git stash pop` was blocked once by an unrelated tracked `api/__pycache__/main.cpython-310.pyc`
  diff; resolved with `git checkout -- api/__pycache__/main.cpython-310.pyc` before popping.
  Unrelated pre-existing stash entry (`Fix: open active tab for batch test...`) was left alone.

## 6. Needs review

- **Cannot currently demonstrate a live-visible fix** for Toyota of Hollywood — every VDP
  URL I could find already returns fully-populated data/images without `waitFor`. Recommend
  someone with the original failing URL/screenshot re-check it live before relying on this
  change to have fixed anything currently observable. The change itself is safe to ship
  regardless (inert everywhere else), but its actual effect on the reported bug is unverified.
- `waitFor: 5000` is a guess at duration — no lower bound was tested since the symptom
  didn't reproduce to test against.
- `live_smoke.py`'s Taverna and Coral Springs sentinel URLs are stale and should be
  re-harvested (separate task).

## 7. Next task

Re-confirm the Toyota of Hollywood bug against a live URL known to currently exhibit it
(ideally the exact URL from the original report), to validate whether `waitFor` actually
changes the outcome there, or whether the real fix is something else (e.g. a specific gallery
modal/lazy-load interaction needing `actions` rather than a flat `waitFor`).
