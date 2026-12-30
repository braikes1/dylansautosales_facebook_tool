# AutoBot API — Endpoint Contract for a Mobile Client

Read-only audit as of 2026-07-16, against `api/main.py` on `main` (fb8c14c). Scope: the four
capabilities a mobile client needs — **login**, **scrape a dealer URL for its photo gallery**,
**scrub selected images**, **read subscription tier**. No code in this repo was changed to produce
this document.

Base URL (production): `https://dylansautosales-facebook-tool.onrender.com`

All request/response bodies are JSON (`Content-Type: application/json`) except where noted.
FastAPI's default behavior applies except where the code overrides it:
- A malformed body that fails Pydantic validation returns **422** with
  `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}` — this is FastAPI's built-in
  behavior, not something `main.py` defines explicitly, but every `POST` endpoint below is
  subject to it since they all declare a Pydantic body model.
- An unhandled exception (e.g. a missing required env var read via `os.environ[...]`, not
  `os.environ.get(...)`) returns a bare **500** with no JSON body — no custom exception handler
  is registered anywhere in `main.py`.

---

## Auth header format

Every protected endpoint uses the same convention, checked via `_require_jwt()`
(`api/main.py:575-583`) or, for `/auth/verify`, equivalent inline logic (`api/main.py:553-560`):

```
Authorization: Bearer <jwt>
```

The JWT is HS256-signed with `JWT_SECRET`, payload `{"email": ..., "tier": ...}`
(`_issue_jwt`, `api/main.py:493-495`). Missing header, missing `Bearer ` prefix, bad signature,
or expiry all collapse to the same **401** shape:

```json
{"detail": "Missing or malformed Authorization header."}
```
or
```json
{"detail": "Invalid or expired token."}
```

Note: the `tier` embedded in the JWT is a **snapshot from login time**. Endpoints that gate on
tier (only `/fb/scrub_image`) deliberately re-read the live value from Supabase rather than
trusting the token's `tier` claim — see that endpoint's section below.

---

## 1. `POST /auth/login`

```python
@app.post("/auth/login")
def auth_login(body: AuthBody):
    """
    Authenticate an existing user.
    - Looks up user by email in Supabase
    - Verifies password with bcrypt
    - Returns a signed JWT on success, 401 on failure
    """
    result = supabase.table("users").select("email, password_hash, tier").eq("email", body.email).execute()
    if not result.data:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    user = result.data[0]
    if not bcrypt.checkpw(body.password.encode("utf-8"), user["password_hash"].encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token = _issue_jwt(user["email"], user["tier"])
    return {"token": token}
```
(`api/main.py:526-543`)

- **Auth header**: none required (this endpoint issues the token).
- **Request body** (`AuthBody`, `api/main.py:488-490`):
  ```json
  {"email": "string", "password": "string"}
  ```
  Both fields are plain `str` — no `EmailStr` format validation, no password length/complexity
  check server-side.
- **Success (200)**:
  ```json
  {"token": "eyJhbGciOi..."}
  ```
  Decoded payload: `{"email": "<user's email>", "tier": "no_tier" | "standard"}`.
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | `{"detail": "Invalid email or password."}` | email not found, or password mismatch (same message for both — no user-enumeration leak) |
  | 422 | FastAPI validation shape | `email`/`password` missing or wrong type |

### `POST /auth/register` (adjacent — not asked for, but needed to obtain the first account)

```python
@app.post("/auth/register")
def auth_register(body: AuthBody):
    existing = supabase.table("users").select("email").eq("email", body.email).execute()
    if existing.data:
        raise HTTPException(status_code=400, detail="An account with that email already exists.")

    password_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    supabase.table("users").insert({
        "email": body.email,
        "password_hash": password_hash,
        "tier": "no_tier",
    }).execute()

    token = _issue_jwt(body.email, "no_tier")
    return {"token": token}
```
(`api/main.py:735-760`)

- Same request shape as login. Success (200): `{"token": "..."}`, tier always `"no_tier"` at creation.
- Error: **400** `{"detail": "An account with that email already exists."}` if the email is taken.

### `POST /auth/delete-account` (permanent, cannot be undone)

Logic in `api/account.py`. Deletes the signed-in user, all their rows and their bug screenshots.

- **Auth header**: `Authorization: Bearer <jwt>`, required. The account comes from the JWT only.
- **Request body**: `{"password": "..."}`, the account's current password.
- **Success (200)**: `{"deleted": true}`. The old JWT now gets 401 from `/auth/verify`. Sign the user out
  and clear local data.
- **Order**: check the password, cancel every Stripe subscription that can still charge the user (at once,
  no refund), delete `bug_reports`, `usage_ledger` and `usage_periods` rows, then the user's bug screenshots,
  then the `users` row. Unused scrub credits are lost: say so before the user confirms.
- **Which subscriptions**: all of them on every Stripe customer that this account's checkouts created, and on
  the customer stored in `users`. One made by hand in the Stripe dashboard on any other customer is not found.
  A customer that Stripe says does not exist counts as having none.
- **Limit**: 5 attempts per user in 15 minutes, right or wrong password. Kept in memory, so a server restart
  clears it.
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | same bodies as `/auth/verify` | no JWT, bad JWT, or the account no longer exists |
  | 403 | `{"detail": "Wrong password."}` | nothing changed. Do **not** sign the user out |
  | 422 | FastAPI validation shape | `password` missing or not a string. It repeats what was sent, so do not log it |
  | 429 | `{"detail": "Too many attempts. Try again later."}` | see Limit; `Retry-After` header in seconds |
  | 502 | `{"detail": "Could not cancel your subscription, so your account was not deleted. Try again in a moment."}` | Stripe failed. This request deleted no rows. If the user had several subscriptions, some may already be canceled. If it never goes away, check the Stripe key |
  | 503 | `{"detail": "Could not check your account. Try again in a moment."}` | database unreachable, nothing changed |
  | 503 | `{"detail": "Could not finish deleting your account. Try again in a moment."}` | subscriptions are canceled and some rows may be gone. The `users` row goes last, so the user can sign in and retry |

  Every 502 and 503 is safe to retry. On a retry, or after a timeout, 401 `User not found.` means the
  account is already deleted. Send one request at a time.
- **Not deleted**: Stripe keeps its own customer and payment records.

---

## 2. Read subscription tier — `GET /auth/verify`

```python
@app.get("/auth/verify")
def auth_verify(authorization: Optional[str] = Header(default=None)):
    """
    Verify a JWT from the Authorization: Bearer <token> header.
    - Returns { email, tier, in_house } if valid
    - Returns 401 if missing, invalid, or expired
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or malformed Authorization header.")

    token = authorization.split(" ", 1)[1]
    try:
        payload = pyjwt.decode(token, _JWT_SECRET, algorithms=["HS256"])
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")

    email = payload.get("email")
    result = supabase.table("users").select("email, tier, in_house").eq("email", email).execute()
    if not result.data:
        raise HTTPException(status_code=401, detail="User not found.")

    user = result.data[0]
    return {"email": user["email"], "tier": user["tier"],
            "in_house": inhouse.is_in_house(user)}
```
(`api/main.py:783-805`)

- **Auth header**: `Authorization: Bearer <jwt>`, required.
- **Request body**: none (GET).
- **Success (200)**:
  ```json
  {"email": "user@example.com", "tier": "no_tier", "in_house": false}
  ```
  or `"tier": "standard"`. `in_house` is always `true` or `false`. An `in_house` account has paid access
  whatever its `tier` says, so a client must allow `tier` paid **or** `in_house`. This is a **live** Supabase read, not the JWT's embedded claim — confirmed
  by `api/test_auth.py::TestVerify::test_verify_valid_token_returns_live_tier_from_db`, which asserts
  a token baked with `tier=no_tier` still returns `tier=standard` when the DB row has been upgraded.
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | `{"detail": "Missing or malformed Authorization header."}` | no header / no `Bearer ` prefix |
  | 401 | `{"detail": "Invalid or expired token."}` | bad signature, wrong secret, expired |
  | 401 | `{"detail": "User not found."}` | JWT valid but the email no longer exists in Supabase (deleted account) |

---

## 3. Scrape a dealer URL for its photo gallery — `POST /fb/scrape_url`

```python
@app.post("/fb/scrape_url")
def scrape_url(body: ScrapeUrlPayload, authorization: Optional[str] = Header(default=None)):
    """
    Scrape a single vehicle detail page URL via FireCrawl and return the same
    result-dict shape as /fb/extract_html so the extension needs zero changes.
    """
    _require_jwt(authorization)
    fc_api_key = os.environ["FIRECRAWL_API_KEY"]

    # Firecrawl v2 (since 2026-12-10). maxAge 0 = never serve a cached page;
    # proxy "basic" = v1's default. waitFor 5000 is added only for
    # toyotaofhollywood.com (see _needs_js_render).
    fc_payload = {
        "url": body.url,
        "formats": ["markdown", "rawHtml", {"type": "json", "schema": _FC_SCHEMA}],
        "maxAge": 0,
        "proxy": "basic",
    }
    fc_resp = requests.post(
        "https://api.firecrawl.dev/v2/scrape",
        headers={"Authorization": f"Bearer {fc_api_key}", "Content-Type": "application/json"},
        json=fc_payload,
        timeout=60,
    )

    if not fc_resp.ok:
        raise HTTPException(status_code=502, detail=f"FireCrawl error {fc_resp.status_code}: {fc_resp.text[:400]}")

    fc_data = fc_resp.json()
    try:
        extract = fc_data["data"]["json"]   # v1 was data.extract
        vehicles = extract["vehicles"]
    except (KeyError, TypeError) as e:
        raise HTTPException(status_code=502, detail=f"FireCrawl extract missing: {e}")

    if not vehicles:
        raise HTTPException(status_code=404, detail="FireCrawl returned no vehicles for this URL.")

    vehicle = None
    if body.vin:
        for v in vehicles:
            if str(v.get("vin", "")).strip().upper() == body.vin.strip().upper():
                vehicle = v
                break
    if vehicle is None:
        vehicle = vehicles[0]

    result: dict = {}
    for fc_key, out_key in _FC_KEY_MAP.items():
        val = vehicle.get(fc_key) or ""
        result[out_key] = str(val).strip() if val else ""

    if not result["Fuel Type"]:
        result["Fuel Type"] = "Gasoline"
    if result.get("Model"):
        result["Model"] = _strip_body_type_suffix(result["Model"])

    raw_images = vehicle.get("images") or []
    result["images"] = [u for u in raw_images if isinstance(u, str) and u.startswith("http")]

    return result
```
(`api/main.py:222-361`, `_FC_KEY_MAP` at `240-253`, `_FC_SCHEMA` at `255-282`)

- **Auth header**: `Authorization: Bearer <jwt>`, required (any tier — no tier gate on this route).
- **Request body** (`ScrapeUrlPayload`, `api/main.py:222-224`):
  ```json
  {"url": "https://dealer.example.com/inventory/2023-honda-civic-vin123", "vin": "1HGCM82633A004352 (optional)"}
  ```
  `url` **must be a single vehicle detail page**, not a listing/inventory page — see GAPS below.
- **Success (200)** — Title-Case field dict, identical shape to `/fb/extract_html`:
  ```json
  {
    "Mileage": "54,233 miles",
    "VIN": "1HGCM82633A004352",
    "Year": "2023",
    "Make": "Honda",
    "Model": "Civic",
    "Price": "$24,175",
    "Interior Color": "Black",
    "Exterior Color": "Sonic Grey Pearl",
    "Body Type": "Sedan",
    "Description": "...",
    "Condition": "Used",
    "Fuel Type": "Gasoline",
    "images": ["https://.../1.jpg", "https://.../2.jpg"]
  }
  ```
  `images` is the field relevant to "photo gallery" — a flat array of `http(s)` string URLs, sourced
  directly from FireCrawl's structured `json.vehicles[].images` (v1: `extract.vehicles[].images`), filtered only to strings that
  start with `http` (`api/main.py:353`). No count cap, no dedup, no curation step (unlike
  `/fb/extract_html`'s GPT vision image-picking pass, see below).
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | standard JWT error shapes | missing/invalid token |
  | 502 | `{"detail": "FireCrawl error <code>: <first 400 chars of FireCrawl's response>"}` | FireCrawl HTTP call itself failed |
  | 502 | `{"detail": "FireCrawl extract missing: <KeyError text>"}` | FireCrawl responded 200 but `data.json.vehicles` wasn't in the expected shape |
  | 404 | `{"detail": "FireCrawl returned no vehicles for this URL."}` | FireCrawl found no vehicle schema match on the page |
  | 500 | no JSON body (bare) | `FIRECRAWL_API_KEY` env var unset — `os.environ["FIRECRAWL_API_KEY"]` raises `KeyError`, uncaught |
  | 422 | FastAPI validation shape | `url` missing |

### `POST /fb/extract_html` (fallback path — relevant to the gallery capability, see GAPS)

```python
@app.post("/fb/extract_html")
def extract_html(body: HtmlPayload, authorization: Optional[str] = Header(default=None)):
    _require_jwt(authorization)
    soup = BeautifulSoup(body.html, "html.parser")
    text = soup.get_text(separator="\n")[:20000]
    # ... LLM field extraction (gpt-4o-mini), wrapped in try/except that
    # writes the error into result["Description"] instead of raising ...
    # ... LLM image selection (gpt-4o-mini) over body.images candidates,
    # wrapped in try/except that falls back to empty list ...
    result["images"] = images_out
    return result
```
(`api/main.py:122-219`; body model `HtmlPayload`/`ImageCandidate` at `68-78`)

- **Auth header**: `Authorization: Bearer <jwt>`, required.
- **Request body**:
  ```json
  {
    "url": "https://dealer.example.com/inventory/...",
    "html": "<full page outerHTML as a string>",
    "images": [{"src": "https://...", "alt": "optional", "width": 800, "height": 600}]
  }
  ```
  Critically: this endpoint does **not fetch the URL itself**. `html` and `images` must already be
  extracted by the caller (in the extension, via a content script injected into the live dealer tab —
  `chrome.scripting.executeScript`, see `extension/service_worker.js:170-200`). `url` is accepted in
  the body but is **not read anywhere in the handler** — it's unused.
- **Success (200)**: same Title-Case field shape as `/fb/scrape_url`, but only the ten `FIELDS`
  keys (`Mileage, VIN, Year, Make, Model, Price, Interior Color, Exterior Color, Body Type,
  Description`) plus `images` — no `Condition` or `Fuel Type` keys (those are FireCrawl-only).
  `images` here is GPT-4o-mini-curated (asked to exclude logos/icons/badges) with a fallback to the
  8 largest-by-area raw candidates if the LLM call fails or returns nothing (`api/main.py:207-215`).
- **Errors**: only the standard 401 JWT shapes and 422 validation — every LLM failure path is
  swallowed internally and still returns 200 (see code comments above). There is no scenario in the
  code as written where this endpoint returns a 4xx/5xx other than auth/validation failures.

---

## 4. Scrub selected images — `POST /fb/scrub_image`

```python
@app.post("/fb/scrub_image")
def scrub_image(body: ScrubPayload, authorization: Optional[str] = Header(default=None)):
    """
    Standard-tier only. Detects dealer watermarks/branding on a vehicle photo
    (gpt-4o vision, high detail) and, if present, returns a cleaned version
    (gpt-image-1.5 edit on the ACTUAL image bytes, so the car is preserved).

    Returns { scrubbed_url, scrubbed }. `scrubbed_url` is a data: URL because
    gpt-image models return base64, not a hosted URL. Falls back to the original
    URL on ANY error so the listing flow never breaks.
    """
    payload = _require_jwt(authorization)

    email = payload.get("email")
    row = (supabase.table("users")
           .select("tier, in_house, current_period_start, current_period_end, "
                   "billing_anchor_day, scrub_credits_balance, created_at")
           .eq("email", email).execute())
    user = row.data[0] if row.data else {}

    # A tier with no configured allowance carries no entitlement at all.
    # In-house accounts get the standard plan's allowance.
    allowance = inhouse.plan_allowance(user)
    if allowance is None:
        raise HTTPException(status_code=403,
                            detail="Scrub requires an active subscription.")

    import base64, io
    url = body.image_url
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        img_bytes = r.content
        mime = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        img_b64 = base64.b64encode(img_bytes).decode()

        vision_resp = client.chat.completions.create(
            model="gpt-4o",
            messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{img_b64}", "detail": "high"}},
                {"type": "text", "text": ("Does this vehicle photo contain any dealer watermarks, "
                                          "logos, overlay text, dealership name, phone numbers, or "
                                          "branding? Answer ONLY with YES or NO.")},
            ]}],
            max_tokens=5,
        )
        answer = (vision_resp.choices[0].message.content or "").strip().upper()

        if "YES" not in answer:
            return {"scrubbed_url": url, "scrubbed": False}

        ext = (mime.split("/")[-1] or "jpeg").replace("jpg", "jpeg")
        img_file = io.BytesIO(img_bytes)
        img_file.name = f"photo.{ext}"

        edit_kwargs = dict(model=_SCRUB_EDIT_MODEL, image=img_file, prompt=_SCRUB_PROMPT, quality="medium")
        try:
            edit_resp = client.images.edit(input_fidelity="high", **edit_kwargs)
        except Exception as fidelity_err:
            img_file.seek(0)
            edit_resp = client.images.edit(**edit_kwargs)

        d0 = edit_resp.data[0]
        b64 = getattr(d0, "b64_json", None)
        scrubbed_url = f"data:image/png;base64,{b64}" if b64 else getattr(d0, "url", url)
        return {"scrubbed_url": scrubbed_url, "scrubbed": bool(b64) or scrubbed_url != url}

    except Exception as e:
        return {"scrubbed_url": url, "scrubbed": False}
```
(`api/main.py:368-481`; model constant `_SCRUB_EDIT_MODEL = "gpt-image-1.5"` at `377`)

- **Auth header**: `Authorization: Bearer <jwt>`, required, **and** tier must be `"standard"`
  (re-read live from Supabase by email on every call — not from the JWT's `tier` claim, so a
  mid-session downgrade takes effect immediately).
- **Request body** (`ScrubPayload`, `api/main.py:368-369`):
  ```json
  {"image_url": "https://dealer.example.com/photos/1.jpg"}
  ```
  **Exactly one image per call.** No array/batch field exists on this model.
- **Success (200)** — always 200 once past the tier gate; there is no error status for a failed scrub:
  ```json
  {"scrubbed_url": "data:image/png;base64,iVBORw0KG...", "scrubbed": true}
  ```
  or, when no watermark is detected **or any internal step throws**:
  ```json
  {"scrubbed_url": "https://dealer.example.com/photos/1.jpg", "scrubbed": false}
  ```
  **These two "nothing changed" cases are indistinguishable from the response alone** — "no
  watermark found" and "image fetch/vision/edit call failed" both produce
  `{"scrubbed_url": <original url unchanged>, "scrubbed": false}` with status 200. The only
  observability is a server-side `print(f"[scrub] error: {e}")` log line (`api/main.py:479`), not
  exposed to the caller.
- **Output image format**: when scrubbing actually occurs, `scrubbed_url` is a **base64 data URI**
  (`data:image/png;base64,...`), not a hosted URL — because `client.images.edit()` (gpt-image-1.5)
  returns base64 image bytes, not a URL. There is no re-upload/CDN step; the raw base64 PNG is
  returned inline in the JSON response. A mobile client must decode this data URI to display or
  persist the image — it cannot just drop the URL into an `<img src>`/native image loader that
  expects a fetchable network URL for the *scrubbed* case, though it can for the unscrubbed
  passthrough case.
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | standard JWT error shapes | missing/invalid token |
  | 403 | `{"detail": "Scrub requires an active subscription."}` | the live tier from Supabase has no allowance configured in `usage_limits.json` — covers `"no_tier"`, any unknown value, and a row-lookup miss (which defaults to `"no_tier"`). Never for an `in_house` account, which gets the `standard` allowance if its tier has none |
  | 422 | FastAPI validation shape | `image_url` missing |

---

## 5. File a bug report — `POST /bugs`

Added 2026-12-10 (iPull job 074). Written from `api/main.py:1296-1373` and `api/test_bugs.py`.
Before this, `/bugs` (added in 88e54c3) was not documented here.

- **Auth header**: `Authorization: Bearer <jwt>`, required, checked by `_require_jwt()`
  (`api/main.py:879-887`). The user is looked up by the JWT's `email`; `user_id` comes **only**
  from that row. A `user_id` in the body is ignored (Pydantic drops unknown fields), so a report
  can only be filed under the caller's own account. There is no read endpoint for bug reports.
- **Request body** (`BugReportBody`, `api/main.py:1306-1340`):
  ```json
  {
    "description": "string",
    "category": "string",
    "app_version": "string | null",
    "page": "string | null",
    "site_url": "string | null",
    "error_type": "string | null",
    "device": "string | null",
    "screenshot": "base64 JPEG | null"
  }
  ```
  | Field | Required | Rule (a violation returns 422) |
  |---|---|---|
  | `description` | yes | any string, `""` allowed, no length cap |
  | `category` | yes | any string (the iPull app sends `download_failing` or `other`) |
  | `app_version` | no | any string or null |
  | `page` | no | null, or at most 200 characters (the app sends a route path, query cut off) |
  | `site_url` | no | null, or matches `^https?://` (case-insensitive) and at most 2048 characters |
  | `error_type` | no | null, or one of `download_failed`, `pictures_missing`, `no_pictures`, `other` |
  | `device` | no | null, or at most 200 characters (the app sends `"<platform> <os version>"`) |
  | `screenshot` | no | never a 422, see Screenshot |

  These are the same rules as the CHECK constraints in `api/sql/20261210_bug_reports_context.sql`.
- **What is inserted** into `bug_reports`: always `user_id`, `description`, `category`,
  `app_version` (null when not sent). Each of `page`, `site_url`, `error_type`, `device` is
  included **only when it is not null**, so an old-style body inserts exactly the old 4 keys.
  `status` defaults to `'open'` and `created_at` to `now()` in the database.
- **Screenshot** (`api/screenshots.py`): plain base64 of a JPEG, at most 3 MB (3,145,728 bytes) decoded. No
  `data:image/jpeg;base64,` prefix and no line breaks. It is saved in the private bucket `bug-screenshots` as
  `<user_id>/<random id>.jpg`, and that path goes in `screenshot_path`. The API never returns a link to it.
  When a screenshot was sent, the answer also has `"screenshot_saved": true` or `false`. `false` means the
  picture was refused or the upload failed, and **the report itself was saved**: do not send it again.
  With no `screenshot`, or null, the answer has no `screenshot_saved`.
- **Success (200)**: the inserted row as Supabase returns it:
  ```json
  {"bug_report": {"id": "uuid", "user_id": "uuid", "description": "...", "category": "other",
                  "app_version": "1.0.0", "created_at": "...", "status": "open",
                  "page": "/pull", "site_url": "https://...", "error_type": "no_pictures",
                  "device": "ios 18.2"}}
  ```
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | `{"detail": "Missing or malformed Authorization header."}` | no header / no `Bearer ` prefix |
  | 401 | `{"detail": "Invalid or expired token."}` | bad signature, wrong secret, expired |
  | 404 | `{"detail": "User not found."}` | JWT valid but the email has no `users` row (note: 404 here, not 401 as in `/auth/verify`) |
  | 422 | FastAPI validation shape | `description`/`category` missing, a wrong type, or a field above breaking its rule. It can repeat what was sent, screenshot included, so do not log it |
- **Deploy order**: apply `api/sql/20261210_bug_reports_context.sql` **before** deploying a
  backend with these fields. Otherwise a body that sends any of the 4 new fields makes the insert
  fail with a bare 500 (unknown column). A backend from before this change ignores the 4 fields.
- **Untrusted input**: all body text is stored as data through the Supabase client only. It is
  never logged and never sent to OpenAI or any LLM prompt.

---

## 6. Source: vehicle search — `GET /source/search`, `/source/cars/{listing_id}`, `/source/options`, `/source/suggest`, `/source/cities`

Search and one-car detail over the Visor API, and names for the search form. Logic: `api/source.py`,
`api/source_options.py`, `api/places.py`; tests: `api/test_source.py`, `api/test_source_options.py`.
All need `Authorization: Bearer <jwt>` and a live paid plan or `in_house` (`_require_paid_pull`, same 401/403/503
as the pull endpoints). Nothing from Visor is stored, except make, model, trim and year names, kept in
memory for 24 hours. Responses are sent with `Cache-Control: no-store`.

### `GET /source/search` (one Visor call, $0.002)

| Query | Required | Rule |
| - | - | - |
| `make` | no | one value, no commas, up to 60 characters. Leave it out to search every make; blank is a 422 |
| `zip` | no | 5 digits. Leave out `zip`, `city` and `state` to search the whole country; blank is a 422 |
| `city`, `state` | no | city up to 60 characters; 2-letter state. One without the other is a 422, and so is sending them with `zip` |
| `model` | no | needs `make`, or it is a 422. Same rule as `make`; leave out rather than sending blank. Hybrids can be separate models |
| `trim` | no | works without `make`. Same rule as `make`; leave out rather than sending blank |
| `year` | no | 1900 to 2100 |
| `radius` | no | miles, 1 to 500, default 50. Ignored without a location |
| `page` | no | 1 to 5, default 1; 100 cars a page |
| `sort` | no | one value from the sort table below, default `nearest`, or `recent` without a location |
| `min_price`, `max_price` | no | whole dollars, 0 to 10,000,000. Compared with `asking_price` |
| `min_miles`, `max_miles` | no | whole miles, 0 to 10,000,000 |
| `exterior_color`, `interior_color` | no | one of `Black`, `White`, `Silver`, `Gray`, `Red`, `Blue`, `Green`, `Yellow`, `Orange`, `Brown`, `Tan`, `Beige`, `Gold`, `Purple`, `Burgundy` |
| `condition` | no | `new`, `used` (includes certified) or `certified` |
| `drivetrain` | no | `AWD`, `4WD`, `FWD` or `RWD` |

The new values are case-sensitive, one per parameter. For "any", leave the parameter out; blank is a 422. A
minimum above its maximum is a 422. Bad values cost nothing. **Names must be exact:** a name not in this table, such as
`max_mileage` or `inventory_type`, is ignored, and the search runs, and is paid for, without it. If a parameter is
sent twice, the last one is used.

| `sort` | Order | Sent to Visor |
| - | - | - |
| `nearest` | nearest first. Without a location it is the same as `recent` | `distance` |
| `price_low` | price, low to high | `price` |
| `price_high` | price, high to low | `-price` |
| `miles_low` | lowest miles first | `miles` |
| `year_new` | newest model year first | `-year` |
| `discount` | biggest discount off MSRP first | `discount` |
| `recent` | newest listing first, by days on the market | `days_on_market` |

- **Load more:** send the same query again with `page` set to `next_page`. The server remembers nothing, so
  leaving out a sort or filter changes the list. When the user changes one, start again at page 1.
- **Cost:** no sort or filter changes the $0.002 price, and neither does leaving out `make` or the location.
- **Nationwide:** leave out `zip`, `city` and `state`, for example `?make=Ford&model=F-150`. Newest listing first,
  `radius` ignored, `distance_miles` null on every car. Every other sort and filter works the same. Still 100 cars a
  page, 500 at most. **A misspelled `zip` is ignored too**, so `?Zip=33331` searches the whole country.
- **Trim without a make:** `?trim=Laramie` finds that trim in every make and model. Visor ignores case, spaces and
  punctuation, but it needs the whole name: `Laramie` does not find `Laramie Longhorn`. For listings Visor calls
  "legacy-source" the name must be exact. Common trims such as `SE` or `Limited` match many makes. `/source/suggest` does not recognize trims.
- **Any make:** leave `make` out, for example `?zip=33331&max_miles=20000&min_price=18000&max_price=25000`. `year`
  works without it, and so does a location alone. A misspelled name is ignored, so `Make=toyota`, or `Model=Camry` with
  no make, searches every make. These lists are long, so the 500-car limit matters more: narrow the filters or the radius.
- **Only search when a user asks.** Visor's terms forbid systematic sweeps that copy its multi-state or
  cross-category inventory (API Agreement 2026-12-26, section 6.3(i)). A user's own nationwide search is not a sweep;
  Visor's docs say "scheduled national or multi-state sweeps" need a signed order form. Never run searches on a
  schedule, and never loop them over makes, trims, places or prices.
- **Filters drop cars with unknown values.** `min_price` or `max_price` drops cars with no price, `min_miles` or
  `max_miles` cars with no mileage, and color, condition and drivetrain filters cars where that is unknown.
- **Sorts drop nothing, but the end of a long list is out of reach.** Cars with no price, miles or discount come last
  in those sorts, in both directions. Pages stop at 500 cars, so in a bigger search those cars never show.
- `discount` compares MSRP with the price including dealer fees. Visor does not limit it to new cars, so used cars
  may be mixed in. Send `condition=new` with it to compare new cars only.
- Visor files tan cars for sale under Beige and burgundy ones under Red. So `Tan` should find the same cars as
  `Beige`, and `Burgundy` the same as `Red`. Better to offer only "Beige / Tan" and "Red / Burgundy".

A city is searched from its center point (US Census Gazetteer; seven cities whose official center is far from
town, such as San Francisco, use their downtown ZIP's center). A city we don't have is a 422 with
`detail.code` `source_city_not_found`; it costs nothing. New York City's boroughs and townships such as
Edison, NJ are not in the Census places file: ask for a ZIP. After a city search there is no buyer ZIP,
so `/source/cars/{listing_id}` returns rebates for a buyer near the dealer unless you ask for one.

Active listings. Without `sort` and `condition`: nearest first (newest listing first without a location), new and used together (see `inventory_type`:
`new`, `used`, `certified`).

```json
{
  "has_pics": true, "pics_enabled": false,
  "cars": [{
    "listing_id": "d39712b4...", "vin": "4T1DAACK2TU371283",
    "year": 2026, "make": "Toyota", "model": "Camry", "trim": "SE",
    "miles": 0, "inventory_type": "new",
    "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
    "asking_price": 34919, "msrp": 35500,
    "dealer_name": "...", "city": "Davie", "state": "FL", "distance_miles": 4.2,
    "last_checked_at": "2026-12-22T01:10:36Z"
  }],
  "page": 1, "page_size": 100, "total": 120, "next_page": 2,
  "unmatched": []
}
```

- `next_page` is null on the last page and on page 5. Each page is a new paid call.
- `unmatched`: names Visor does not know, such as `[{"param": "model", "value": "Camri"}]`. Visor never
  matches a misspelled name, so show "check the spelling" rather than "no cars".
- Drop repeats by `listing_id` when joining pages: inventory can shift between calls.

### `GET /source/cars/{listing_id}` (one Visor call, $0.008)

Optional `zip`: the buyer's home ZIP. Most makes' rebates follow it; without it, rebates are for a
buyer near the dealer.

```json
{
  "has_pics": true, "pics_enabled": false,
  "car": {
    "listing_id": "...", "requested_listing_id": null, "vin": "...",
    "status": "active", "inventory_type": "new", "miles": 5, "stock_number": "264856",
    "year": 2026, "make": "Toyota", "model": "Camry", "trim": "SE",
    "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
    "asking_price": 34000, "msrp": 35750, "last_checked_at": "2026-12-22T01:10:36Z",
    "dealer_listing_url": "https://...",
    "dealer": {"name": "...", "city": "...", "state": "FL", "postal_code": "33331", "phone": "..."},
    "fee_disclosure": "itemized", "price_breakdown_reconciles": true,
    "dealer_fees": [{"label": "Doc fee", "amount": 899, "type": "seller_fee",
                     "applies_to": "everyone", "in_asking_price": false}],
    "add_ons": [], "dealer_listed_rebates": [],
    "offers": {
      "status": "ok", "checked_on": "2026-12-22",
      "region": {"code": "SE", "basis": "buyer_postal_code", "match": "exact", "rule": "buyer_residence"},
      "asking_price_includes_rebates": "yes",
      "rebates": [{
        "program_key": "...", "program_numbers": [], "name": "...", "source": "manufacturer",
        "funder": "manufacturer", "benefit": "rebate",
        "amounts": {"cash": 1000, "finance": 1000, "promo_apr": 0, "lease": 0},
        "amount_basis": "fixed", "max_amount": 1000,
        "eligibility": "everyone", "audiences": ["everyone"], "fits": "model",
        "requirements": {"captive_lender_required": true, "lender": "...", "vehicle": [],
          "from_dealer_stock": true, "proof": [], "timing": [], "household_members_eligible": null,
          "qualifying_vehicle": null, "take_delivery_by": "2027-01-04"},
        "stacking": {"rule": "only_where_listed", "combines_with": [], "excludes": []},
        "expires_on": "2027-01-04", "terms_url": "https://..."
      }],
      "finance": [{"program_key": "...", "name": "...", "apr": 0.9, "term_months": 48,
        "credit_tier": "very_well_qualified", "lender": "...", "audiences": ["everyone"],
        "expires_on": "2027-01-04", "terms_url": "https://..."}],
      "price_after_rebates": [{"payment": "cash", "rate": null, "price": 35194,
        "price_status": "computed", "rebates_applied": ["..."], "rebates_total": 1000}]
    }
  }
}
```

Rules for clients:
- **Never subtract a rebate from `asking_price`.** The price may already include it. The only price
  after rebates to show is `price_after_rebates[].price`. It is Visor's own figure, before tax and
  registration, and it can be higher than `asking_price` because it includes dealer fees. When it is null,
  show no price.
- `asking_price_includes_rebates`: `yes`, `no` or `unknown`.
- `price_after_rebates[].payment`: `cash`, `finance` (standard rate, maker's lender) or `promo_apr`.
- `rebates[].eligibility` of `conditional` means only some buyers qualify. `benefit` can also be
  `price_plan` or `perk`, which are not money off.
- `in_asking_price`: true, false, or null for unknown.
- `fee_disclosure`: `itemized`, `included` (in the price, amount not shown), `added` (on top of the price,
  amount not shown), `no_dealer_fees`, `not_disclosed`, or null. **An empty `dealer_fees` does not mean no
  fees**; only `no_dealer_fees` does.
- `dealer_listed_rebates` are the dealer's own lines, including money off only some buyers get
  (`applies_to`). They can repeat a program in `offers.rebates`; do not add the two together.
- `price_breakdown_reconciles` false: the dealer's lines do not add up, and the asking price may already
  include a discount only some buyers get.
- `add_ons[].type` is `seller_add_on` or `dealer_markup`.
- `offers.status`: `ok`, `rollover_pending` (new month's offers not out yet), `unavailable`, or
  `not_covered` (used or sold car, a make Visor does not read, or a car listed in the last few hours).
- `status` can be `missing` or `sold`. If `requested_listing_id` is not null, Visor answered with the
  same car's newer listing.
- Show `last_checked_at` with the price (Visor's terms require a freshness date).
- Estimated dealer fees and lease payments, residuals and money factors are never returned.

### `msrp` (search and car detail)

Visor's MSRP for a **new** car, in dollars, beside `asking_price`. Both endpoints always send the key.

- Null for `used` and `certified` cars, when `inventory_type` is anything but `new`, and when Visor has no figure.
- It is not a price the dealer asks. Never show it as one, and never use it when `asking_price` is null.
  The server does not subtract one from the other.
- **The two endpoints can differ for the same car**, and one can be null when the other is not. Visor has two figures:
  - search sends its `msrp`: the best figure it knows for the window sticker total, taken from the car's sticker,
    the dealer's listing or Visor's catalog;
  - car detail has no such field, so it sends `vehicle.build.combined_msrp`: base MSRP plus installed options.
    Visor does not say whether this includes the destination charge, so it may be below the window sticker.
- Cost: none. Checked in Visor's spec (`/v1/openapi.json`) on 2026-12-29: extra `fields` do not change what a
  search costs, and `combined_msrp` is part of every car detail answer, so neither billing class changes.

### `exterior_color`, `interior_color` (search and car detail)

The car's colors as Visor has them. Often the maker's name, such as `Dark Cosmos`, but Visor does not promise that, so
show them as plain text. Both endpoints always send both keys.

- **Null means not known.** Show "not listed" or nothing. Nothing is ever filled in: not from Visor's color groups, the
  other color, or the color searched for. Text that only says the color
  is not known, such as `Unknown`, `N/A` or `Contact Dealer`, is also sent as null.
- **These are not the values the filters take.** `?exterior_color=Blue` searches Visor's color groups and can return
  `Dark Cosmos`. Sending `exterior_color=Dark Cosmos` is a 422. A car found by a color filter can still have a null name.
- Search reads the listing's `exterior_color` and `interior_color`; car detail reads the same names in `vehicle.build`.
- Cost: none. Checked in Visor's spec (`/v1/openapi.json`) on 2026-12-29: "extra fields do not change request pricing"
  for search, and both colors are part of every car detail answer, so neither billing class changes.

### `GET /source/options` (names for the form; does not use up searches)

| Query | Returns |
| - | - |
| none | `makes` |
| `make` | `models` of that make |
| `make`, `model` | `trims` of that model |
| add `year` | the same list, for that model year only |

```json
{
  "year": null, "make": "Toyota", "model": null,
  "years": [2027, 2026, 2025],
  "makes": null, "models": ["RAV4", "Camry"], "trims": null,
  "truncated": false, "unmatched": []
}
```

- Names are Visor's own spelling, most listed first. Only names with cars for sale now are listed. Send
  them back to `/source/search` as they are.
- `make` and `model` in the answer are corrected: `f150` comes back as `F-150`.
- `years`: newest first, for the make and model asked for. Null when you send `year`; keep the list you have.
- `truncated`: Visor returns at most 100 names. Let people type a name that is not listed. If you ask for
  the models or trims of a name that was cut off, the list is empty, `truncated` is true and `unmatched` is empty.
- `unmatched`: same shape as search, and `param` can be `year`. The list is then empty.
- `model` without `make` is a 422.
- Ask when a field is opened or changed, not while someone types.

### `GET /source/suggest?q=` (typed text to make and model; never waits for Visor)

`q`: up to 60 characters. Fewer than 2 letters or digits gives an empty list.

```json
{"suggestions": [{"make": "Toyota", "model": "Camry"}, {"make": "Toyota", "model": null}], "ready": true}
```

- Up to 10, best first. `model` null means the make alone. `toyota cam`, `camry` and `chevy silv` work. It
  does not correct misspellings.
- Years and `new`, `used`, `certified` are skipped (`used 2022 camry`). When the whole text has no match, it answers for the longest start that
  does: `toyota camry se` gives the Camry, `toyota zzz` gives Toyota. So the text may say more than the answer.
- **Makes always match**, even before Visor's names are loaded or when loading fails: the server has its own list of
  about 60 (`KNOWN_MAKES`). Until the names are loaded, `ford`, `ford mustang` and `mustang ford` all give Ford with
  `model` null, and `mustang` alone gives nothing. Once loaded, Visor's spelling is used, and a make Visor does not list
  (no cars for sale) comes after the models, unless Visor's own list was cut short. A make's full name anywhere in the
  text counts: `black ford` gives Ford, and `jetta ford` gives the Jetta, then Ford.
- It covers the models of the 20 most listed makes, plus any make whose full model list (no `year`) someone
  opened in the last 24 hours. Other makes come back with `model` null, and so does a make Visor failed to
  answer for 3 times that day.
- `ready` false: names are still loading (about a minute after a restart, and once a day), or loading had to stop
  (daily limit, or Visor is failing). Show what there is, and do not say "no match".
- Each request checks the plan, so wait about 250 ms after the last key before asking.

### `GET /source/cities?q=[&state=]` (typed text to city and state; never calls Visor)

```json
{"cities": [{"city": "Springfield", "state": "IL"}]}
```

- Up to 10, larger cities first (by land area; the file has no population), with towns of exactly that name
  near the top. `springfield il`, `springfield, il` and `springfield illinois` work. Same 250 ms advice.
- Send `city` and `state` back to `/source/search` as they are. It takes the 2-letter state only.

### Pics button flags (search and car detail only)

- `has_pics`: the plan includes Pics. **Always true today**: Source and Pics share one plan check, so a
  user without Pics gets 403 here instead of `false`. It becomes useful if a plan with Source but not Pics exists.
- `pics_enabled`: `SOURCE_PICS_ENABLED` is `1`, `true`, `yes` or `on`. Default off.

### Limits

Bad input (422) is checked before sign-in (401). Neither costs anything.

Every search or car request sent to Visor counts as 1, even if it fails. Refused requests do not count.

| Env var | Default | |
| - | - | - |
| `VISOR_API_KEY` | none | required; without it search and car detail return 503. `/source/options` also needs the key to have the `usage.read` permission |
| `SOURCE_USER_DAILY_LIMIT` | 50 | per user; 0 switches Source off |
| `SOURCE_GLOBAL_DAILY_LIMIT` | 500 | all users; 0 switches Source off |
| `SOURCE_OPTIONS_DAILY_LIMIT` | 50 | facet calls for all users ($0.15). Cannot go above 55 ($0.165); 20 or less stops `/source/suggest` from loading names; 0 switches the lists off |
| `SOURCE_PICS_ENABLED` | off | see above |

**What resets the counts:** 00:00 UTC every day, and every server restart (deploy, crash, Render sleep).
They live in memory, and each server process counts on its own. This is about searches and car details; the
facet limit is different (below). For a hard limit on spend, set the
monthly spend cap in the Visor dashboard.

**The facet limit** (calls at $0.003 each) resets at 00:00 UTC only. It counts every new list anyone asks for,
and one person can use at most 20. A restart does not reset it: before the first paid call, and every 5 calls, the
server reads today's facet count from Visor's `/v1/usage` (free) and takes the higher number. If that report
can't be read, no facet call is made and `/source/options` returns 502.

Loading the names for `/source/suggest` takes 21 calls ($0.063), once a day. A restart loads them again, but the
loading always leaves 20 calls for people. So at the default of 50 it can use 30 a day: the second start in one UTC day
loads only some models, and the third loads nothing until 00:00 UTC. The log then says `name loading stopped: 429
source_options_limit`. That is this limit, not Visor's. Makes still match; models do not.
A `SOURCE_OPTIONS_DAILY_LIMIT` of 20 or less gives the same line on every start.

Two servers running at once, as in a deploy, can go up to 11 calls over between them. That is still under $0.20.

**What this limit cannot promise:** Visor says its usage report is "eventually consistent" and gives no delay. A
restart before the report catches up cannot see the latest calls, so each such restart could add up to $0.165.
The monthly spend cap in the Visor dashboard is the hard stop.

### Errors

`detail` is `{"code", "message"}`, except the sign-in and plan errors above (plain text) and other 422s (bad input, FastAPI's own list).

| Status | `code` | Meaning |
| - | - | - |
| 400 | `source_bad_request` | Visor refused the search |
| 404 | `source_not_found` | car no longer listed |
| 429 | `source_user_limit`, `source_global_limit` | daily limit; also `resets_at` and `Retry-After` |
| 422 | `source_city_not_found` | not a city we know in that state |
| 429 | `source_options_limit` | no more new make/model/trim lists today (all users, or 20 for this user); also `resets_at` and `Retry-After`. Let people type |
| 502 | `source_unavailable` | Visor failed, timed out, or refused our account |
| 503 | `source_not_configured` | no usable `VISOR_API_KEY` |
| 503 | `source_busy` | Visor's own rate limit (`Retry-After: 60`), or too many people loading lists at once (`Retry-After: 5`) |

---

## 7. In-house contacts — `GET /inhouse/contacts`

Insurance and wholesale contacts for our own accounts (`users.in_house`). Logic: `api/inhouse.py`; tests:
`api/test_inhouse.py`. Sent with `Cache-Control: no-store`. A client must not log or store the answer.

- **Auth header**: `Authorization: Bearer <jwt>`, required. `in_house` is read live from the database.
- **Success (200)**: `{"insurance": [...], "wholesale": [...]}`. Both lists are always there. Entries are
  passed on exactly as they are in the file. No file on the server means two empty lists.
- **Errors**:
  | Status | Body | Cause |
  |---|---|---|
  | 401 | same bodies as `/auth/verify` | no JWT or bad JWT |
  | 403 | `{"detail": "This account cannot see contacts."}` | not an in-house account, paid or not |
  | 503 | `{"detail": "Contacts are not available right now."}` | the file is there but cannot be read or has the wrong shape |
  | 503 | `{"detail": "Could not check your account. Try again in a moment."}` | database unreachable |

---

# GAPS

### 1. Login — endpoint exists, serves the mobile need as-is.
`POST /auth/login` (`api/main.py:526-543`) takes `{email, password}` and returns `{token}`. No
extension-specific state, no cookies, no session store — a pure stateless JWT exchange. A mobile
client can call it exactly as documented above with zero changes. `POST /auth/register` is
available the same way for account creation.

### 2. Scrape a dealer URL for its photo gallery — partially exists; depends entirely on what "a dealer URL" means.

- If the mobile client already has a **single vehicle detail page URL** (e.g. a specific listing the
  user picked), `POST /fb/scrape_url` (`api/main.py:285-361`) works today, unmodified, and returns
  the full photo gallery as a plain array of `http(s)` strings in `result["images"]`
  (`api/main.py:352-353`). This is the clean path for mobile.
- If the mobile client instead has an **inventory/listing page URL** with many vehicle cards and
  needs to first identify *which* vehicle/card to scrape — that card-detection step
  (`findRepeatingCards`, keyword-scoring fallback, VIN-anchored link/image lookup — all in
  `extension/panel.js:419-` per `CLAUDE.md`) is **pure client-side DOM code**, executed today via
  `chrome.scripting.executeScript` injected into a live Chrome tab rendering the dealer's page. There
  is no server endpoint that takes a listing-page URL and returns a list of cards/vehicles+galleries.
  Building that for mobile means either (a) standing up a server-side headless-browser/HTML-fetch
  equivalent of `findRepeatingCards` — real work, not a config tweak, since the current logic depends
  on live DOM traversal (sibling grouping by tag+class, ancestor-walk from VIN text nodes) that
  assumes a rendered document, not raw HTML from a bare fetch — or (b) making the mobile client shell
  out to something that renders the page first (FireCrawl already renders JS for `/fb/scrape_url`, so
  this is plausible, but nobody has schema'd a "return N vehicles per listing page" contract; the
  current `_FC_SCHEMA` at `api/main.py:255-282` already models `vehicles` as an array — it may just be
  unexercised for listing pages).
- **Verdict: build something.** `/fb/scrape_url` covers the single-detail-page case; the
  multi-card listing-page case has no backend equivalent today.

### 3. Scrub selected images — endpoint exists and is NOT extension-coupled, but is single-image only (no batch).

- `POST /fb/scrub_image` (`api/main.py:388-481`) takes one arbitrary `image_url` string per call —
  it does not read from `latestListing` or any other extension in-memory state the way the
  Facebook-fill flow does (per `CLAUDE.md`'s description of `sendToFacebookFromDetail`). Any
  fetchable `http(s)` image URL works, regardless of origin. **This part is not coupled to the
  extension's flow** and a mobile client can call it directly.
- However, **it does not accept an array of image URLs** — `ScrubPayload` (`api/main.py:368-369`)
  is `{"image_url": str}`, singular. The extension itself works around this by fanning out one
  `fetch()` call per photo from the client (`extension/panel.js:365-368`), and there's a standing
  TODO in that exact code (`extension/panel.js:356-359`) flagging that this fan-out has no usage
  cap and is billed per image (gpt-4o vision call + gpt-image-1.5 edit call, per photo) — the
  comment explicitly says not to build metering there yet. A mobile client inherits the same
  constraint: N images means N sequential authenticated HTTP round trips, each independently
  tier-gated and independently billed, with no batch/bulk variant to reduce that.
- **Output format** (see endpoint doc above): a scrubbed photo comes back as an inline
  **base64 PNG data URI** (`data:image/png;base64,...`), not a re-hosted URL — there is no CDN
  upload step. An unscrubbed (no watermark detected, or internal failure) photo comes back as the
  **original URL unchanged**, and those two "unscrubbed" cases (clean photo vs. processing error)
  are **not distinguishable from the response** — both return `{"scrubbed_url": <original>,
  "scrubbed": false}` with HTTP 200. A mobile client that wants to surface "scrub failed, retry?"
  to the user cannot do so from this response alone; it would only ever see either a data URI or
  a silently-unchanged URL.
- **Verdict: serves the need as-is for one image at a time; a true batch/bulk scrub endpoint
  would need to be built if the mobile UX calls for "select 8 photos, scrub all."** Not fixing this
  here — flagging it per the task's constraints.

### 4. Read subscription tier — endpoint exists, serves the mobile need as-is.
`GET /auth/verify` (`api/main.py:546-568`) takes the Bearer JWT and returns `{email, tier, in_house}` read
live from Supabase (confirmed by `api/test_auth.py`'s explicit stale-JWT-vs-live-DB test). No
extension-specific behavior — a mobile client calls it exactly as documented above.

---

## Other observations noted but intentionally left alone (per task constraints)

- `/fb/scrape_url` 500s with no JSON body if `FIRECRAWL_API_KEY` is unset, because it's read via
  `os.environ["FIRECRAWL_API_KEY"]` (bracket access, raises `KeyError`) rather than `.get()` with a
  fallback like every other env var in this file. Not touched — flagged only.
- `AuthBody.email` is a plain `str`, not Pydantic's `EmailStr` — no format validation happens before
  hitting Supabase. Not touched — flagged only.
- `/fb/extract_html`'s `HtmlPayload.url` field is accepted but never read in the handler body. Not
  touched — flagged only.
