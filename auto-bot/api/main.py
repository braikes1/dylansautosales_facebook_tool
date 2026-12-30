# api/main.py
from fastapi import FastAPI, HTTPException, Header, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, field_validator
from bs4 import BeautifulSoup
from fastapi.middleware.cors import CORSMiddleware
from openai import OpenAI
import os
import re
import json
import requests
import urllib.parse
from typing import Any, List, Literal, Optional, Tuple

import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt as pyjwt
from supabase import create_client, Client
import stripe

# api/ has no __init__.py (see CLAUDE.md), so this module loads two ways: as
# `api.main` from the repo root (how the tests import it) and as a flat `main`
# under `uvicorn main:app` from inside api/. Support both.
try:  # pragma: no cover - import shim
    from . import account, inhouse, places, screenshots, source, source_options, usage, usage_config
except ImportError:  # pragma: no cover - import shim
    import account, inhouse, places, screenshots, source, source_options, usage, usage_config  # type: ignore

app = FastAPI()


# ========= Supabase client =========
_SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
_SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
_JWT_SECRET = os.environ.get("JWT_SECRET", "")
_JWT_LIFETIME = timedelta(days=30)
# Tokens issued before LOGIN-EXPIRY have no "exp". They work until this moment
# (midnight Eastern, start of January 11, 2027), then get 401.
_NO_EXPIRY_CUTOFF = datetime(2027, 1, 11, 5, tzinfo=timezone.utc)

supabase: Client = create_client(_SUPABASE_URL, _SUPABASE_SERVICE_KEY) if _SUPABASE_URL and _SUPABASE_SERVICE_KEY else None  # type: ignore

# ========= Stripe client =========
_STRIPE_SECRET_KEY     = os.environ.get("STRIPE_SECRET_KEY", "")
_STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
_STRIPE_PRICE_STANDARD = os.environ.get("STRIPE_PRICE_STANDARD", "price_1TlzXPRvbsBXVbcqerMgexrZ")
_WEBSITE_BASE          = "https://postbot-website.onrender.com"

stripe.api_key = _STRIPE_SECRET_KEY


@app.get("/health")
def health():
    """Simple health check so the extension can verify the server is running."""
    return {"status": "ok"}

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ========= OpenAI client =========
client = OpenAI(
    api_key=os.environ.get("OPENAI_API_KEY", "")
)

FIELDS = [
    "Mileage",
    "VIN",
    "Year",
    "Make",
    "Model",
    "Price",
    "Interior Color",
    "Exterior Color",
    "Body Type",
    "Description",
]


class ImageCandidate(BaseModel):
    src: str
    alt: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None


class HtmlPayload(BaseModel):
    url: str
    html: str
    images: Optional[List[ImageCandidate]] = None


def extract_json_object(raw: str, label: str = "") -> dict:
    cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip()

    start = cleaned.find("{")
    if start == -1:
        print(f"[main] {label} raw output: {raw!r}", flush=True)
        raise ValueError(f"No JSON object found in model output: {raw!r}")

    depth = 0
    in_string = False
    escape_next = False
    end = -1
    for i, ch in enumerate(cleaned[start:], start=start):
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break

    if end == -1:
        print(f"[main] {label} raw output: {raw!r}", flush=True)
        raise ValueError(f"No closing brace found in model output: {raw!r}")

    json_str = cleaned[start : end + 1]
    print(f"[main] {label} raw output: {raw!r}", flush=True)
    return json.loads(json_str)


@app.post("/fb/extract_html")
def extract_html(body: HtmlPayload, authorization: Optional[str] = Header(default=None)):
    _require_paid_pull(authorization)
    soup = BeautifulSoup(body.html, "html.parser")
    text = soup.get_text(separator="\n")[:20000]

    # ---------- 1) Fields via LLM ----------
    base_fields = {k: "" for k in FIELDS}
    fields_prompt = (
        "You are a data extractor for vehicle listings.\n"
        "From the text below, extract ONLY these fields and return ONLY valid JSON.\n"
        "Do NOT include any explanation, only a JSON object.\n"
        f"{json.dumps(base_fields, indent=2)}\n\n"
        "Rules:\n"
        "- Mileage: extract as shown (e.g. '54,233 miles'). Leave empty for new cars.\n"
        "- VIN: full 17-character VIN only.\n"
        "- Year/Make/Model: from the listing title or specs.\n"
        "- Price: formatted with currency symbol (e.g. '$44,175').\n"
        "- Exterior Color / Interior Color: use the full human-readable color name "
        "(e.g. 'Selenite Grey Metallic', not a short code like 'Ack' or 'Lic'). "
        "If you only see an abbreviation or code with no full name nearby, leave the field empty.\n"
        "- Body Type: use standard terms like Sedan, SUV, Truck, Van, Coupe, etc.\n"
        "- Description: write 2-3 sentences in a natural, sales-friendly tone "
        "highlighting the vehicle's key features, trim level, and standout qualities. "
        "Do NOT copy spec sheet text verbatim. Do NOT mention price or mileage.\n"
        "- If a value is not present in the text, leave it as an empty string.\n\n"
        f"TEXT:\n{text}"
    )

    result = {k: "" for k in FIELDS}
    try:
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": fields_prompt}],
        )
        raw = resp.choices[0].message.content
        data = extract_json_object(raw, label="fields")
        for k in FIELDS:
            result[k] = data.get(k, "") or ""
    except Exception as e:
        result["Description"] = f"(AI field extraction failed: {e})"

    # ---------- 2) Images via LLM ----------
    images_out: List[str] = []

    if body.images:
        candidates = [
            {
                "src": c.src,
                "alt": c.alt or "",
                "width": c.width or 0,
                "height": c.height or 0,
            }
            for c in body.images
            if c.src
        ]
        slim = candidates[:60]

        if slim:
            img_prompt = (
                "You are selecting vehicle photos from a dealership listing.\n"
                "You will be given a JSON array of candidate <img> elements.\n"
                "Each item includes a URL and metadata.\n\n"
                "Goal:\n"
                "- Keep images that are clearly the car itself (exterior/interior photos\n"
                "  in the main gallery or carousel).\n"
                "- Exclude logos, icons, badges, tiny thumbnails, social icons, brand\n"
                "  logos, profile pictures, 'no image' placeholders, dealer logos.\n\n"
                "Return ONLY valid JSON in this form:\n"
                '{\n  "images": ["url1", "url2", "..."]\n}\n\n'
                "Here are the candidates:\n"
                f"{json.dumps(slim, indent=2)}"
            )

            try:
                img_resp = client.chat.completions.create(
                    model="gpt-4o-mini",
                    messages=[{"role": "user", "content": img_prompt}],
                )
                raw_img = img_resp.choices[0].message.content
                img_obj = extract_json_object(raw_img, label="images")
                images_out = [u for u in img_obj.get("images", []) if isinstance(u, str)]
            except Exception:
                images_out = []

        if not images_out and candidates:
            candidates_sorted = sorted(
                candidates,
                key=lambda c: (c.get("width") or 0) * (c.get("height") or 0),
                reverse=True,
            )
            images_out = [
                c["src"] for c in candidates_sorted[:8] if c.get("src")
            ]

    result["images"] = images_out

    return result


class ScrapeUrlPayload(BaseModel):
    url: str
    vin: Optional[str] = None


# FireCrawl key → result dict Title-Case key mapping
_BODY_TYPE_SUFFIXES = re.compile(
    r"\s+\b(Sedan|Hatchback|Coupe|Convertible|Wagon|SUV|Truck|Van|Minivan)\b.*$",
    re.IGNORECASE,
)


def _strip_body_type_suffix(model: str) -> str:
    """Strip trailing body-type words from a FireCrawl model string.
    E.g. 'Civic Sedan' -> 'Civic', 'HR-V SUV' -> 'HR-V'."""
    return _BODY_TYPE_SUFFIXES.sub("", model).strip()


_FC_KEY_MAP = {
    "mileage":        "Mileage",
    "vin":            "VIN",
    "year":           "Year",
    "make":           "Make",
    "model":          "Model",
    "price":          "Price",
    "interior_color": "Interior Color",
    "exterior_color": "Exterior Color",
    "body_type":      "Body Type",
    "description":    "Description",
    "condition":      "Condition",
    "fuel_type":      "Fuel Type",
}

_VIN_IN_URL_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)


def _extract_vin_from_url(url: str) -> Optional[str]:
    """Pull a 17-char VIN out of a dealer VDP URL slug, if one is present.
    Not every dealer platform embeds a real VIN in the URL (e.g. Dealer.com
    uses an opaque hash id instead), so this can legitimately return None."""
    m = _VIN_IN_URL_RE.search(url)
    return m.group(0).upper() if m else None


# Dealer.com VDPs embed the complete photo gallery as JSON inside a <script>
# tag ("wisVehicle":{"images":[...]}). FireCrawl's markdown conversion drops
# <script> contents, so the LLM extractor only ever sees the handful of photos
# the carousel renders eagerly — 4 of 33 on the pages that prompted this. Read
# the blob straight out of rawHtml instead when it's present.
# See SESSION_LOGS/2026-07-30_0038_mercedes-tampa-diagnosis.md.
_WIS_VEHICLE_RE = re.compile(r'"wisVehicle"')
_WIS_IMAGES_RE = re.compile(r'"images"\s*:\s*')
# How far after "wisVehicle" its "images" key may sit. Observed at exactly 14
# chars on all four dealers sampled ('"wisVehicle":{"images":'); the window is
# slack for markup differences. Kept tight so the two same-length "images"
# arrays elsewhere in the document can't be picked up by mistake.
_WIS_IMAGES_WINDOW = 6000


def _scan_json_literal(text: str, start: int) -> Optional[str]:
    """Return the balanced JSON array/object literal beginning at `start`.
    String-aware, so brackets inside string values don't corrupt the depth
    count. Returns None if `start` isn't a literal or the literal is unclosed."""
    if start >= len(text) or text[start] not in "[{":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _extract_dealercom_gallery(raw_html: str) -> List[str]:
    """Pull the full photo list out of a Dealer.com VDP's embedded wisVehicle
    JSON. Returns [] for any page without that blob (i.e. every non-Dealer.com
    site), so callers fall back to the LLM-extracted images."""
    if not raw_html:
        return []

    wis_positions = [m.start() for m in _WIS_VEHICLE_RE.finditer(raw_html)]
    if not wis_positions:
        return []

    best: list = []
    for m in _WIS_IMAGES_RE.finditer(raw_html):
        if not any(0 < m.start() - w < _WIS_IMAGES_WINDOW for w in wis_positions):
            continue
        literal = _scan_json_literal(raw_html, m.end())
        if not literal:
            continue
        try:
            parsed = json.loads(literal)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, list) and len(parsed) > len(best):
            best = parsed

    urls: List[str] = []
    seen = set()
    for entry in best:
        # Observed shape on all four dealers sampled is
        # {"alt","id","provider","title","uri"}; a bare string is accepted too
        # in case a dealer serves the simpler form.
        uri = entry.get("uri") if isinstance(entry, dict) else entry
        if not isinstance(uri, str) or not uri.startswith("http"):
            continue
        if uri not in seen:
            seen.add(uri)
            urls.append(uri)
    return urls


# DealerOn VDPs (e.g. hustoncadillac.com) don't embed a gallery JSON blob at
# all — they reference every photo in the raw HTML as a *root-relative* path
# inside responsive srcset attributes:
#     /inventoryphotos/{dealerId}/{vin}/{ip|sp}/{n}.jpg
# FireCrawl's markdown/LLM extract only surfaces the handful the carousel
# renders eagerly, and the generic fallback in scrape_url() discards the rest
# outright because it requires startswith("http"). All 69 of 69 photos were
# present in the default (non-JS) rawHtml on the page that prompted this, so
# this needs no FireCrawl waitFor/option change — nothing changes for any
# other site. See SESSION_LOGS/2026-10-06_1402_non-dealercom-gallery.md.
#
# The index must sit directly after the type segment: similar-vehicle carousels
# on the same page use a 5-segment .../{ip|sp}/thumbs/{n}.jpg form, which this
# deliberately does not match (we want the subject vehicle's full-size set, not
# other vehicles' thumbnails).
#
# The same single pass also reads the gallery's own photo count
# (data-image-count="30" on the hero carousel counter), which is what the
# "fewer photos than the page shows" warning compares against.
#
# Pages mix root-relative paths with absolute URLs on the dealer's own host, so
# `base` captures the host when there is one and the reader checks it. A path
# with neither a host nor a delimiter in front of it sits deeper inside some
# other URL (https://other.test/x/inventoryphotos/...) and does not match. The
# photo number is capped at 4 digits: int() raises on absurdly long ones.
_DEALERON_SCAN_RE = re.compile(
    r"(?:(?P<base>(?:https?:)?//[^\s\"'<>\\/]{1,255})|(?<![^\s\"'(,;=]))"
    r"(?P<photo>/inventoryphotos/\d+/(?P<vin>[A-Za-z0-9]+)/(?P<type>[A-Za-z]+)/(?P<num>\d{1,4})"
    r"\.(?:jpg|jpeg|png|webp))"
    r'|data-image-count="(?P<count>\d{1,4})"',
    re.IGNORECASE,
)
# Carousel order on the pages sampled: interior/exterior ("ip") first — ip/1 is
# also what the page advertises as <link rel="image_src"> — then studio ("sp"),
# then anything unrecognised. Unlike Dealer.com's wisVehicle blob there is no
# explicit canonical array to preserve, so impose a deterministic order. On the
# pages checked (2026-12-15) this numeric order is also the page's own order.
_DEALERON_TYPE_ORDER = {"ip": 0, "sp": 1}


def _extract_dealeron_gallery(
    raw_html: str, page_url: str, target_vin: Optional[str]
) -> Tuple[List[str], Optional[int]]:
    """Pull the full photo list out of a DealerOn VDP's inventoryphotos paths,
    root-relative ones resolved against the page's own origin. Returns
    ([], None) for any page without them (i.e. every non-DealerOn site), so
    callers try the next reader. The second value is the photo count the page
    itself declares, or None when it declares none.

    Only photos filed under `target_vin` are returned. Without a VIN there is
    no way to tell this car's photos from another car's on the same page, so
    the result is empty rather than a guess."""
    wanted = (target_vin or "").strip().upper()
    if not raw_html or not wanted:
        return [], None

    parsed_url = urllib.parse.urlparse(page_url or "")
    if not parsed_url.scheme or not parsed_url.hostname:
        return [], None
    origin = f"{parsed_url.scheme}://{parsed_url.netloc}"

    # Keep only this VIN's photos: a VDP also carries a few similar-vehicle
    # photos, and mixing those in would attach another car's pictures to this
    # listing. One entry per (type, number): the same photo is repeated across
    # srcset widths and may differ in case.
    chosen: dict = {}
    declared: Optional[int] = None
    for m in _DEALERON_SCAN_RE.finditer(raw_html):
        if m.group("count") is not None:
            declared = max(declared or 0, int(m.group("count")))
            continue
        if m.group("vin").upper() != wanted:
            continue
        type_seg = m.group("type").lower()
        key = (_DEALERON_TYPE_ORDER.get(type_seg, len(_DEALERON_TYPE_ORDER)), type_seg, int(m.group("num")))
        if key in chosen:
            continue
        base = m.group("base") or origin
        if base.startswith("//"):
            base = "https:" + base
        url = base + m.group("photo")
        # Checked before it is stored, so a copy on the wrong host can't take
        # the place of a good copy of the same photo further down the page.
        if _is_wellformed_photo_url(url, parsed_url.hostname, ignore_www=True):
            chosen[key] = url

    return [url for _, url in sorted(chosen.items())], declared


# ---------------------------------------------------------------------------
# Shared by the HTML photo readers below
# ---------------------------------------------------------------------------

# Characters a URL may legally contain (RFC 3986). A space, quote, angle
# bracket or backslash means the string was cut out of the markup wrongly.
_URL_CHARS_RE = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
_BAD_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _without_www(host: str) -> str:
    """`host` in lower case, minus one leading "www."."""
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def _is_wellformed_photo_url(url: str, expected_host: str, ignore_www: bool = False) -> bool:
    """True only for a clean https URL on exactly `expected_host` (no other
    host, no user:password@, no odd port, no stray characters). Every photo a
    reader returns goes through this, so a mangled or re-hosted URL is dropped
    rather than handed to the app, where it would fail to download.

    `ignore_www` treats www.example.com and example.com as the same host, for
    a dealer's own site: the page link may lack the www. its photos have. Any
    other subdomain is still a different host."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        return False
    if not _URL_CHARS_RE.fullmatch(url) or _BAD_PERCENT_RE.search(url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host, wanted_host = parts.hostname or "", (expected_host or "").lower()
    if ignore_www:
        host, wanted_host = _without_www(host), _without_www(wanted_host)
    return (
        parts.scheme == "https"
        and host == wanted_host
        and parts.username is None
        and parts.password is None
        and port in (None, 443)
        and parts.path.startswith("/")
    )


# File names lazy-loading scripts give the picture they show until the real one
# loads (blank.gif, spinner.svg...).
_PLACEHOLDER_NAME_RE = re.compile(
    r"blank|placeholder|spacer|spinner|loading|loader|lazy|transparent|pixel|1x1", re.IGNORECASE)


def _is_placeholder_name(url: str) -> bool:
    return bool(_PLACEHOLDER_NAME_RE.search(url.split("?", 1)[0].rsplit("/", 1)[-1]))


def _read_slotted_gallery(
    raw_html: str, scan_re: "re.Pattern", photo_re: "re.Pattern",
    host: str, target_vin: Optional[str],
) -> Tuple[List[str], Optional[int]]:
    """One pass over the HTML for a platform whose photos carry the VIN in an
    absolute URL on a single photo host (Cars Commerce, Southeast Toyota).

    `scan_re` is an alternation with one named group per branch:
      tag  – the start of a tag that can carry a src (forgets the previous
             tag's image and slide number)
      attr – the URL in a src / data-src attribute
      url  – a bare photo-host URL anywhere else (srcset, JSON, meta tags)
      slot – the number of a gallery slide
    `photo_re` must match a photo of some VIN from the start of a URL and
    define the groups vin, key (same picture at any size -> same key) and,
    optionally, thumb (set when this copy is a thumbnail).

    Returns (photos of target_vin in page order, one per key, full size when
    the page has it; how many gallery slides show this car). A slide counts
    unless its image is clearly some other picture: a stock image, another
    host. A slide with an unreadable image, with a lazy-load placeholder, or
    with this car's VIN in a URL form photo_re doesn't know, still counts, so a
    shortfall shows up in the warning instead of hiding.
    """
    wanted = (target_vin or "").strip().upper()
    if not raw_html or not wanted:
        # No VIN means no way to tell this car's photos from the similar-
        # vehicle carousel's: leave the page to the next reader / fallback.
        return [], None

    photos: dict = {}            # key -> [url, is_thumb]; dict keeps page order
    slots: set = set()
    other_slots: dict = {}       # slide number -> URL of the other picture it shows
    current = None               # the open tag's image: "own" / "other" / None
    other_url = ""               # that image's URL when current is "other"
    slot = None                  # the open tag's slide number, if already seen
    for m in scan_re.finditer(raw_html):
        kind = m.lastgroup
        if kind == "tag":
            current = slot = None
            continue
        if kind == "slot":
            slot = int(m.group("slot"))
            slots.add(slot)
            if current == "other":
                other_slots[slot] = other_url
            continue
        url = m.group(kind)
        if kind == "attr":
            # The slide number may come before or after the image in the tag,
            # and a tag may hold a placeholder src next to the real data-src.
            if wanted in url.upper():
                current = "own"
                other_slots.pop(slot, None)
            elif current == "other" and _is_placeholder_name(url): continue  # blank src after the data-src
            elif current != "own" and url.lower().startswith(("https:", "http:", "//")):
                current, other_url = "other", url   # stock image, OEM banner, another car...
                if slot is not None:
                    other_slots[slot] = url
        pm = photo_re.match(url)
        if pm and pm.group("vin").upper() == wanted:
            clean = pm.group(0)
            if not _is_wellformed_photo_url(clean, host):
                continue
            is_thumb = bool(pm.groupdict().get("thumb"))
            key = pm.group("key").lower()
            seen = photos.get(key)
            if seen is None:
                photos[key] = [clean, is_thumb]
            elif seen[1] and not is_thumb:
                seen[0], seen[1] = clean, False   # upgrade to full size, keep position

    # The same other picture on several slides may be a blank one standing in for
    # this car's photos, whatever its name, so those slides count after all. A
    # picture on one slide, or a /stock-images/ one, does not.
    repeats: dict = {}
    for url in other_slots.values():
        repeats[url] = repeats.get(url, 0) + 1
    not_this_car = sum(
        n for url, n in repeats.items()
        if n == 1 or "/stock-images/" in url.lower()
    )
    page_shows = len(slots) - not_this_car if slots else None
    return [u for u, _ in photos.values()], page_shows


# Cars Commerce (DealerInspire) VDPs, e.g. bramanmiami.com, greenacresnissan.com.
# Every gallery photo is in the pre-JS HTML as
#   https://vehicle-images.carscommerce.inc/{xxxx}-{dealerId}/{VIN}/{hash}.webp
# (plus a thumbnails/{size}/ copy of some). Generic make/model renders live
# under /stock-images/ with no VIN, so the VIN match keeps them out. Slides are
# numbered data-testid="vehicle-image-N"; the count includes stock slides.
# See docs/PICS_DIAG_REPORT.md.
_CC_HOST = "vehicle-images.carscommerce.inc"
_CC_PHOTO_RE = re.compile(
    r"https://vehicle-images\.carscommerce\.inc/[A-Za-z0-9-]{1,40}/(?P<vin>[A-HJ-NPR-Z0-9]{17})/"
    r"(?P<thumb>thumbnails/[A-Za-z0-9_-]{1,20}/)?(?P<key>[0-9a-f]{32})\.(?:webp|jpe?g|png)(?=$|[?#])",
    re.IGNORECASE,
)
_CC_SCAN_RE = re.compile(
    r"(?P<tag><(?:img|source|script|iframe|video|audio|embed|input)\b)"
    r'|\b(?:data-src|src)\s*=\s*"(?P<attr>[^"<>]{1,2048})"'
    r"|(?P<url>https://vehicle-images\.carscommerce\.inc/[^\s\"'<>\\,()]{1,400})"
    r'|data-testid="vehicle-image-(?P<slot>\d{1,4})"',
    re.IGNORECASE,
)


def _extract_carscommerce_gallery(
    raw_html: str, page_url: str, target_vin: Optional[str]
) -> Tuple[List[str], Optional[int]]:
    return _read_slotted_gallery(raw_html, _CC_SCAN_RE, _CC_PHOTO_RE, _CC_HOST, target_vin)


# Southeast Toyota dealer VDPs, e.g. toyotaofhollywood.com (already rendered with
# waitFor via _JS_RENDER_DOMAINS). Photos:
#   https://portphotos.setoyota.com/portphoto/Processed/{id}/{VIN}/Exterior/{angle}/{High|Low}_….Jpeg
#   https://portphotos.setoyota.com/portphoto/Processed/{id}/{VIN}/Interior/INT_Interior_….Jpeg
# High and Low are different camera heights, not sizes, so both are kept. The
# slider (id="vdp-slider-img-N") also carries OEM marketing slides on other
# hosts; those are neither returned nor counted. Each slide is wrapped in its own
# <a data-src="...">, so here <a> starts a new image too: without it the next
# slide's picture is credited to the slide before it.
_SET_HOST = "portphotos.setoyota.com"
_SET_PHOTO_RE = re.compile(
    r"https://portphotos\.setoyota\.com/portphoto/(?:[A-Za-z0-9_-]{1,40}/){1,6}?"
    r"(?P<vin>[A-HJ-NPR-Z0-9]{17})/(?P<key>(?:[A-Za-z0-9_-]{1,40}/){0,4}[A-Za-z0-9_.-]{1,200}\.jpe?g)(?=$|[?#])",
    re.IGNORECASE,
)
_SET_SCAN_RE = re.compile(
    r"(?P<tag><(?:a|img|source|script|iframe|video|audio|embed|input)\b)"
    r'|\b(?:data-src|src)\s*=\s*"(?P<attr>[^"<>]{1,2048})"'
    r"|(?P<url>https://portphotos\.setoyota\.com/[^\s\"'<>\\,()]{1,400})"
    r'|id="vdp-slider-img-(?P<slot>\d{1,4})"',
    re.IGNORECASE,
)


def _extract_setoyota_gallery(
    raw_html: str, page_url: str, target_vin: Optional[str]
) -> Tuple[List[str], Optional[int]]:
    return _read_slotted_gallery(raw_html, _SET_SCAN_RE, _SET_PHOTO_RE, _SET_HOST, target_vin)


# Tried in this order when the Dealer.com blob is absent: (name, reader, may the
# VIN come from the AI result when the request and page URL have none). How a
# winner is picked, and when the AI list is used instead: _pick_gallery.
_HTML_PHOTO_READERS = (
    ("dealeron-inventoryphotos", _extract_dealeron_gallery, True),
    ("cars-commerce", _extract_carscommerce_gallery, False),
    ("setoyota-portphotos", _extract_setoyota_gallery, False),
)


def _url_for_log(url: str) -> str:
    """The page URL without its query string, which can carry tokens or emails."""
    return url.split("?", 1)[0]


def _ai_photo_list(vehicle: dict) -> List[str]:
    """The AI extractor's photo list, minus relative URLs, site artwork and
    repeats. A repeat is the same URL again, or the thumbnail and the full-size
    copy of one Cars Commerce photo: the full size is kept, in the first one's
    place.

    These URLs are NOT validated (existing behavior): unlike the HTML readers'
    output they are not checked for host, VIN or stray characters, so one may
    be mistyped by the model or show a different car."""
    raw_images = vehicle.get("images")
    out: dict = {}              # photo -> its URL; dict keeps the list's order
    for u in raw_images if isinstance(raw_images, list) else []:
        try:
            if not isinstance(u, str) or not u.startswith("http") or _is_likely_non_vehicle_image(u):
                continue
        except ValueError:      # urlparse rejects e.g. "http://[x"
            continue
        cc = _CC_PHOTO_RE.match(u)
        key = (cc.group("vin").upper(), cc.group("key").lower()) if cc else u
        if key not in out or (cc and not cc.group("thumb")):
            out[key] = u
    return list(out.values())


def _pick_gallery(
    raw_html: str, page_url: str, target_vin: Optional[str], vehicle: dict
) -> Tuple[List[str], str, Optional[int], List[str]]:
    """Choose the photo list for a page without the Dealer.com blob. Returns
    (photos, source name, the count the page declares, what each reader found).

    Every reader runs and the one with the most photos is taken (the earlier one
    on a tie). A declared count can't end the search: a stray photo on another
    platform's page may come with a count of its own.

    That reader loses to the AI list only if it has under half of the expected
    count (the declared one, else the AI list's length) and the AI list is
    longer. Only AI photos with this car's VIN in the URL are counted or
    returned then: a missing photo is better than a stock image, a banner or
    another car on the listing. No photos from any reader: the whole AI list."""
    ai_photos = _ai_photo_list(vehicle)
    ai_vin = str(vehicle.get("vin") or "").strip().upper()
    if not _VIN_IN_URL_RE.fullmatch(ai_vin):
        ai_vin = ""             # "N/A", a stock number...

    tried: List[str] = []
    best: Tuple[List[str], str, Optional[int]] = ([], "", None)
    for name, reader, ai_vin_ok in _HTML_PHOTO_READERS:
        vin = target_vin or (ai_vin if ai_vin_ok else "")
        if not vin:
            tried.append(f"{name}:no-vin")
            continue
        try:
            photos, declared = reader(raw_html, page_url, vin)
        except Exception as e:
            # Photos are never worth failing the whole pull for. Only the type
            # is logged: the message may quote page content.
            tried.append(f"{name}:error")
            print(
                f"[gallery] WARNING reader={name} raised {type(e).__name__}; skipping it "
                f"(AI list has {len(ai_photos)}) | url={_url_for_log(page_url)}",
                flush=True,
            )
            continue
        # 0 is not a count of this car's gallery: no slide could be matched.
        declared = declared or None
        under_half = declared is not None and len(photos) * 2 < declared
        tried.append(f"{name}:{len(photos)}" + ("(under-half)" if photos and under_half else ""))
        if under_half:
            # (Zero photos with no declared count is just another platform's
            # page, so that case is not worth a warning.)
            print(
                f"[gallery] WARNING reader={name} found {len(photos)} photos, under half of "
                f"the {declared} the page shows (AI list has {len(ai_photos)}) "
                f"| url={_url_for_log(page_url)}",
                flush=True,
            )
        if len(photos) > len(best[0]):
            best = (photos, name, declared)

    photos, name, declared = best
    if not photos:
        return ai_photos, "llm-extract", None, tried
    if len(photos) * 2 >= (declared or len(ai_photos)):
        return best + (tried,)

    # Under half: the AI list is now a candidate to replace this car's photos.
    vin = target_vin or ai_vin
    own_ai = [u for u in ai_photos if vin in u.upper()]
    if len(own_ai) < len(ai_photos):
        print(
            f"[gallery] WARNING reader={name} found {len(photos)} photos; ignoring "
            f"{len(ai_photos) - len(own_ai)} of the {len(ai_photos)} AI photos, whose URLs "
            f"do not have this car's VIN | url={_url_for_log(page_url)}",
            flush=True,
        )
    if declared is None:
        if len(photos) * 2 >= len(own_ai):
            return best + (tried,)
        print(
            f"[gallery] WARNING reader={name} found {len(photos)} photos, under half of "
            f"the {len(own_ai)} in the AI list (AI list has {len(own_ai)}) "
            f"| url={_url_for_log(page_url)}",
            flush=True,
        )
    if len(own_ai) <= len(photos):
        return best + (tried,)
    return own_ai, "llm-extract", None, tried


_FC_SCHEMA = {
    "type": "object",
    "properties": {
        "vehicles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "year":           {"type": "string"},
                    "make":           {"type": "string"},
                    "model":          {"type": "string"},
                    "trim":           {"type": "string"},
                    "price":          {"type": "string"},
                    "mileage":        {"type": "string"},
                    "vin":            {"type": "string"},
                    "exterior_color": {"type": "string"},
                    "interior_color": {"type": "string"},
                    "description":    {"type": "string"},
                    "images":         {"type": "array", "items": {"type": "string"}},
                    "condition":      {"type": "string"},
                    "body_type":      {"type": "string"},
                    "fuel_type":      {"type": "string"},
                },
                "required": ["year", "make", "model", "price", "vin"],
            },
        }
    },
}


# Dealer platforms known to render VDPs client-side (Mustache-style templates:
# raw HTML has unpopulated {{placeholders}} until JS runs), so FireCrawl's
# default pre-JS fetch never sees real vehicle data or gallery photos. Kept as
# a minimal domain allowlist rather than a general default — waitFor adds
# latency/cost to every scrape on the matched domain, and most dealer sites
# (Dealer.com, DealerInspire, etc.) already work without it.
_JS_RENDER_DOMAINS = {"toyotaofhollywood.com"}


def _needs_js_render(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in _JS_RENDER_DOMAINS or any(host.endswith("." + d) for d in _JS_RENDER_DOMAINS)


# Third-party widget/theme domains that never serve vehicle photos, seen leaking
# into the llm-extract image path (e.g. an accessibility-widget spinner icon).
# Applies only to that path — the Dealer.com wisVehicle blob
# (_extract_dealercom_gallery) has its own separate, already-correct sourcing.
_NON_VEHICLE_IMAGE_DOMAINS = {"userway.org"}

# Path-segment patterns for site-chrome/decorative assets (theme graphics, icons,
# logos, spinners) rather than photos. Matched on whole path segments / filename
# stems (word-boundaried) so a vehicle photo whose filename happens to contain one
# of these as a substring (e.g. a VIN or trim code) isn't accidentally dropped.
_NON_VEHICLE_IMAGE_PATH_RE = re.compile(
    r"(?:^|[/_.-])(theme|themes|icon|icons|logo|logos|sprite|spinner|spin_wh|widget|widgetapp)(?:[/_.-]|$)",
    re.IGNORECASE,
)


def _is_likely_non_vehicle_image(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in _NON_VEHICLE_IMAGE_DOMAINS or any(
        host.endswith("." + d) for d in _NON_VEHICLE_IMAGE_DOMAINS
    ):
        return True
    path = parsed.path.lower()
    if path.endswith(".svg"):
        # Vehicle photos are always raster (jpg/png/webp); .svg on a dealer site
        # is icon/logo/decorative artwork.
        return True
    return bool(_NON_VEHICLE_IMAGE_PATH_RE.search(path))


@app.post("/fb/scrape_url")
def scrape_url(body: ScrapeUrlPayload, authorization: Optional[str] = Header(default=None)):
    """
    Scrape a single vehicle detail page URL via FireCrawl and return the same
    result-dict shape as /fb/extract_html so the extension needs zero changes.
    """
    _require_paid_pull(authorization)
    fc_api_key = os.environ["FIRECRAWL_API_KEY"]

    fc_payload = {
        # rawHtml is requested so the Dealer.com gallery blob is available
        # to _extract_dealercom_gallery below; markdown/json are
        # unchanged and still drive every non-photo field.
        # Firecrawl v2: v1's "extract" format + top-level "extract" option
        # became a {"type": "json", "schema": ...} entry in formats.
        "url": body.url,
        "formats": ["markdown", "rawHtml", {"type": "json", "schema": _FC_SCHEMA}],
        # v2 defaults differ from v1; pin both back to v1 behavior.
        # maxAge 0: always fetch the live page (v2 default serves a cached copy
        # up to 2 days old, which can show sold cars and old prices).
        "maxAge": 0,
        # proxy basic: v1's default. v2 defaults to "auto", which may retry
        # with the enhanced proxy at a higher credit cost.
        "proxy": "basic",
    }
    if _needs_js_render(body.url):
        # This dealer's VDPs are Mustache-templated client-side; the raw HTML
        # FireCrawl fetches pre-JS still has unpopulated {{placeholders}}.
        # waitFor tells FireCrawl to wait for the page's JS to run before
        # capturing content. Slower/costlier per scrape, so gated to only
        # the domains diagnosed as needing it.
        fc_payload["waitFor"] = 5000

    fc_resp = requests.post(
        "https://api.firecrawl.dev/v2/scrape",
        headers={
            "Authorization": f"Bearer {fc_api_key}",
            "Content-Type": "application/json",
        },
        json=fc_payload,
        timeout=60,
    )

    if not fc_resp.ok:
        raise HTTPException(
            status_code=502,
            detail=f"FireCrawl error {fc_resp.status_code}: {fc_resp.text[:400]}",
        )

    fc_data = fc_resp.json()

    # Navigate to vehicles array — use bracket access per spec
    try:
        # Firecrawl v2 returns the structured result under data.json (v1: data.extract).
        extract = fc_data["data"]["json"]
        vehicles = extract["vehicles"]
    except (KeyError, TypeError) as e:
        print(f"[scrape_url] FireCrawl response structure unexpected: {fc_data}", flush=True)
        raise HTTPException(status_code=502, detail=f"FireCrawl extract missing: {e}")

    if not vehicles:
        raise HTTPException(status_code=404, detail="FireCrawl returned no vehicles for this URL.")

    # Pick vehicle: match by VIN — client-supplied if given, else parsed from the
    # request URL. If no VIN is available from either source, take the first
    # extracted vehicle (existing behavior — many dealer platforms don't embed a
    # VIN in the URL at all, so this is not itself an error).
    target_vin = (body.vin or "").strip().upper() or _extract_vin_from_url(body.url)

    vehicle = None
    if target_vin:
        for v in vehicles:
            if str(v.get("vin", "")).strip().upper() == target_vin:
                vehicle = v
                break
        if vehicle is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"FireCrawl extracted vehicle data from this URL, but none of it matches "
                    f"VIN {target_vin} (expected from the request). The page likely no longer "
                    f"shows this vehicle (sold/expired listing) rather than the site blocking "
                    f"the scrape."
                ),
            )
    else:
        vehicle = vehicles[0]

    # Map FireCrawl lowercase keys → Title-Case result dict
    result: dict = {}
    for fc_key, out_key in _FC_KEY_MAP.items():
        val = vehicle.get(fc_key) or ""
        result[out_key] = str(val).strip() if val else ""

    # Default Fuel Type to Gasoline if blank
    if not result["Fuel Type"]:
        result["Fuel Type"] = "Gasoline"

    # Strip body-type suffix from Model (e.g. "Civic Sedan" -> "Civic")
    if result.get("Model"):
        result["Model"] = _strip_body_type_suffix(result["Model"])

    # Images — prefer the complete gallery embedded in the page (Dealer.com)
    # over the LLM's markdown-visible subset, which is missing most of it.
    # Everything else falls back to the extractor's list unchanged.
    raw_html = fc_data["data"].get("rawHtml") or ""
    gallery = _extract_dealercom_gallery(raw_html)
    page_shows: Optional[int] = None
    tried: List[str] = []
    if gallery:
        result["images"] = gallery
        image_source = "wisVehicle"
    else:
        # Platform-scoped HTML readers, only when the Dealer.com blob isn't
        # there (so Dealer.com pages pay nothing for this and behave exactly
        # as before). See docs/PICS_DIAG_REPORT.md for why the AI list is last.
        result["images"], image_source, page_shows, tried = _pick_gallery(
            raw_html, body.url, target_vin, vehicle
        )

    print(
        f"[gallery] reader={image_source} photos={len(result['images'])} "
        f"page_shows={page_shows if page_shows is not None else 'unknown'} "
        f"tried={','.join(tried) or '-'} | url={_url_for_log(body.url)}",
        flush=True,
    )
    if page_shows is not None and len(result["images"]) < page_shows <= len(result["images"]) * 2:
        # (Under half was already reported by _pick_gallery.)
        print(
            f"[gallery] WARNING reader={image_source} found {len(result['images'])} photos "
            f"but the page shows {page_shows} | url={_url_for_log(body.url)}",
            flush=True,
        )

    print(
        f"[scrape_url] url={body.url} | vehicle={result.get('Year')} {result.get('Make')} {result.get('Model')} "
        f"| images={len(result['images'])} (src={image_source}) | fields={list(result.keys())}",
        flush=True,
    )

    return result


# =========================================================================
# IMAGE SCRUBBING  (Standard tier)
# =========================================================================

class ScrubPayload(BaseModel):
    image_url: str
    # Optional client-supplied idempotency key. When a client sends one, a
    # retry of the same photo replays the original metering decision instead of
    # charging twice. Absent, the server mints one per request — enough to
    # refund this attempt, but not to deduplicate across retries.
    request_id: Optional[str] = None


# Edit-capable image model. Verified 2026-07-07 against OpenAI's live docs:
# the images.edit endpoint's `model` enum accepts gpt-image-1.5 / gpt-image-1 /
# gpt-image-1-mini / chatgpt-image-latest. dall-e-2/3 were removed 2026-05-12.
# gpt-image-2 exists but is NOT in the edit endpoint's accepted-model enum, so
# it is deliberately not used here (would risk a hard error on images.edit).
_SCRUB_EDIT_MODEL = "gpt-image-1.5"

_SCRUB_PROMPT = (
    "Remove all dealer watermarks, logos, overlay text, dealership names, phone "
    "numbers, badges, and branding from this vehicle photo. Preserve the exact "
    "vehicle, its angle, body color, trim, wheels, and the background unchanged. "
    "Do not alter, restyle, or regenerate the car itself — only remove the "
    "overlaid branding."
)


@app.post("/fb/scrub_image")
def scrub_image(body: ScrubPayload, authorization: Optional[str] = Header(default=None)):
    """
    Paid tiers (any tier with a configured allowance) and in-house accounts
    only. Detects dealer watermarks/branding on a vehicle photo (gpt-4o vision, high detail) and, if
    present, returns a cleaned version (gpt-image-1.5 edit on the ACTUAL image
    bytes, so the car is preserved). Metered per §5.2.

    Returns { scrubbed_url, scrubbed, status, usage }. `scrubbed_url` is a data:
    URL because gpt-image models return base64, not a hosted URL. Falls back to
    the original URL on ANY error so the listing flow never breaks.

    `status` is "scrubbed" | "no_watermark" | "error". `scrubbed` alone could
    not tell a clean photo apart from a failed one, which the meter has to
    distinguish (a clean photo still paid for the vision call; a failure did
    not) and which clients need in order to offer a retry.
    """
    payload = _require_jwt(authorization)

    # Tier gate — re-read the LIVE tier from Supabase (not the JWT's embedded
    # `tier` claim, which can be stale after a mid-session downgrade), the same
    # pattern /auth/verify uses.
    email = payload.get("email")
    row = (supabase.table("users")
           .select("tier, in_house, current_period_start, current_period_end, "
                   "billing_anchor_day, scrub_credits_balance, created_at")
           .eq("email", email).execute())
    user = row.data[0] if row.data else {}

    # A tier with no configured allowance carries no entitlement at all: that
    # covers "no_tier" (the value meaning no active subscription) and any
    # unknown value. Driving the gate from config instead of a hardcoded "standard" is
    # what lets Pro work the day it launches, and keeps the fail-closed
    # behaviour for everything else. In-house accounts get the standard plan's
    # allowance, so the monthly limit still applies to them.
    allowance = inhouse.plan_allowance(user)
    if allowance is None:
        raise HTTPException(status_code=403,
                            detail="Scrub requires an active subscription.")

    # ── Metering (docs/DESIGN_scrub-usage-limits.md §5.2) ────────────────────
    # Everything here happens BEFORE the first OpenAI call, so a blocked
    # request costs nothing.
    request_id = body.request_id or str(uuid.uuid4())
    decision: Optional[dict] = None
    charged = False

    if usage_config.enforcement_mode() != "off":
        try:
            period_start, period_end = usage.resolve_period(user)
            decision = usage.consume(
                supabase, email,
                units=usage_config.cost_per_unit(),
                allowance=allowance,
                period_start=period_start,
                period_end=period_end,
                # Anyone reaching this line is past the tier gate and therefore
                # holds an active paid subscription (or is in-house), which is the
                # condition under which purchased credits are spendable (§9.1).
                allow_credits=True,
                request_id=request_id,
            )
            if usage.should_block(decision, email=email):
                raise HTTPException(status_code=402,
                                    detail=usage.build_block_payload(decision))
            charged = bool(decision.get("granted"))
        except HTTPException:
            raise
        except Exception as meter_err:
            # Fail OPEN. The meter is not worth an outage: if the migration
            # isn't applied yet, or Supabase is briefly unreachable, scrubbing
            # keeps working unmetered and the failure is loud in the logs.
            print(f"[usage] meter unavailable, allowing scrub unmetered: {meter_err}",
                  flush=True)
            decision = None
            charged = False

    refunded = False

    def _refund(reason: str) -> None:
        """Give the unit back. Never let a refund failure surface to the client."""
        nonlocal charged, refunded
        if not charged:
            return
        try:
            usage.refund(supabase, email, request_id=request_id, reason=reason)
            charged = False
            refunded = True
            print(f"[usage] refunded {request_id} ({reason}) for {email}", flush=True)
        except Exception as refund_err:
            # The charge stands if the reversal failed. Loud, because it means
            # a user was billed for work that didn't happen.
            print(f"[usage] REFUND FAILED {request_id} ({reason}) for {email}: "
                  f"{refund_err}", flush=True)

    def _respond(scrubbed_url: str, scrubbed: bool, status: str) -> dict:
        out = {"scrubbed_url": scrubbed_url, "scrubbed": scrubbed, "status": status}
        if decision:
            block = usage.build_usage_block(decision)
            if refunded:
                # Report the post-refund position, not the charge we just undid.
                returned = decision.get("charged") or 0
                block["charged"] = 0
                block["refunded"] = True
                if decision.get("source") == "allowance" and \
                        isinstance(block.get("allowance_remaining"), int):
                    block["allowance_remaining"] += returned
                elif decision.get("source") == "credits" and \
                        isinstance(block.get("credits_balance"), int):
                    block["credits_balance"] += returned
            out["usage"] = block
        return out

    import base64
    import io

    url = body.image_url
    try:
        # Fetch the source image bytes.
        r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        img_bytes = r.content
        mime = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        img_b64 = base64.b64encode(img_bytes).decode()

        # Step 1 — DETECTION (gpt-4o vision, detail="high"). A missed watermark
        # means a branded photo reaching Marketplace, so bias toward catching it.
        vision_resp = client.chat.completions.create(
            model="gpt-4o",
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{img_b64}", "detail": "high"}},
                    {"type": "text",
                     "text": ("Does this vehicle photo contain any dealer watermarks, "
                              "logos, overlay text, dealership name, phone numbers, or "
                              "branding? Answer ONLY with YES or NO.")},
                ],
            }],
            max_tokens=5,
        )
        answer = (vision_resp.choices[0].message.content or "").strip().upper()
        print(f"[scrub] watermark detected: {answer} for {url}", flush=True)

        if "YES" not in answer:
            # No branding found — nothing to remove, return the original
            # untouched. The vision call still ran and was billed by OpenAI, so
            # by default this keeps the charge (§9.2); the config flag exists
            # in case that is later judged too punitive.
            if usage_config.refund_on_no_watermark():
                _refund("refund_no_watermark")
            return _respond(url, False, "no_watermark")

        # Step 2 — REMOVAL (gpt-image-1.5 edit, quality="medium"). Pass the real
        # image bytes so the vehicle/angle/color/trim/background are preserved.
        # `size` is intentionally omitted (API default) — forcing 1024x1024 would
        # square/distort landscape car photos; "auto" is unconfirmed for edit.
        ext = (mime.split("/")[-1] or "jpeg").replace("jpg", "jpeg")
        img_file = io.BytesIO(img_bytes)
        img_file.name = f"photo.{ext}"

        edit_kwargs = dict(
            model=_SCRUB_EDIT_MODEL,
            image=img_file,
            prompt=_SCRUB_PROMPT,
            quality="medium",
        )
        # input_fidelity="high" strongly preserves the original subject. It isn't
        # documented as settable on gpt-image-1.5 specifically, so if the API
        # rejects it, retry once without it rather than let a param error turn
        # every scrub into a silent no-op.
        try:
            edit_resp = client.images.edit(input_fidelity="high", **edit_kwargs)
        except Exception as fidelity_err:
            print(f"[scrub] input_fidelity unsupported ({fidelity_err}); retrying without", flush=True)
            img_file.seek(0)
            edit_resp = client.images.edit(**edit_kwargs)

        d0 = edit_resp.data[0]
        b64 = getattr(d0, "b64_json", None)
        # gpt-image returns base64; surface it as a data URL the panel can render.
        scrubbed_url = f"data:image/png;base64,{b64}" if b64 else getattr(d0, "url", url)
        scrubbed = bool(b64) or scrubbed_url != url
        return _respond(scrubbed_url, scrubbed, "scrubbed" if scrubbed else "no_watermark")

    except Exception as e:
        print(f"[scrub] error: {e}", flush=True)
        # The work didn't happen, so don't charge for it.
        if usage_config.refund_on_hard_error():
            _refund("refund_error")
        # Always fall back gracefully — never break the listing flow.
        return _respond(url, False, "error")


# =========================================================================
# AUTH ENDPOINTS
# =========================================================================

class AuthBody(BaseModel):
    email: str
    password: str


def _issue_jwt(email: str, tier: str) -> str:
    """Sign a JWT containing email and tier using JWT_SECRET. Expires after _JWT_LIFETIME."""
    expires = datetime.now(timezone.utc) + _JWT_LIFETIME
    return pyjwt.encode({"email": email, "tier": tier, "exp": expires}, _JWT_SECRET, algorithm="HS256")


@app.post("/auth/register")
def auth_register(body: AuthBody):
    """
    Register a new user.
    - Hashes password with bcrypt
    - Inserts into Supabase 'users' table (email, password_hash, tier='no_tier')
    - Returns a signed JWT on success
    - Returns 400 if the email is already registered
    """
    # Check for existing user
    existing = supabase.table("users").select("email").eq("email", body.email).execute()
    if existing.data:
        raise HTTPException(status_code=400, detail="An account with that email already exists.")

    # Hash password — never store plaintext
    password_hash = bcrypt.hashpw(body.password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    # Insert new user
    supabase.table("users").insert({
        "email": body.email,
        "password_hash": password_hash,
        "tier": "no_tier",
    }).execute()

    token = _issue_jwt(body.email, "no_tier")
    return {"token": token}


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


@app.get("/auth/verify")
def auth_verify(authorization: Optional[str] = Header(default=None)):
    """
    Verify a JWT from the Authorization: Bearer <token> header.
    - Returns { email, tier, in_house } if valid
    - Returns 401 if missing, invalid, or expired
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")
    result = supabase.table("users").select("email, tier, in_house").eq("email", email).execute()
    if not result.data:
        raise HTTPException(status_code=401, detail="User not found.")

    user = result.data[0]
    return {"email": user["email"], "tier": user["tier"],
            "in_house": inhouse.is_in_house(user)}


class DeleteAccountBody(BaseModel):
    password: str


@app.post("/auth/delete-account")
def auth_delete_account(body: DeleteAccountBody,
                        authorization: Optional[str] = Header(default=None)):
    """
    Permanently delete the signed-in user (logic and rules in api/account.py).
    - Requires valid JWT; the account comes only from the JWT, never the body
    - Wrong password → 403, nothing changes
    - Cancels every live Stripe subscription first; if one fails → 502, nothing deleted
    - Then deletes the user's rows and bug screenshots, the users row last
    """
    payload = _require_jwt(authorization)
    account.delete_account(supabase, payload.get("email"), body.password)
    return {"deleted": True}


# =========================================================================
# BILLING ENDPOINTS
# =========================================================================

def _require_jwt(authorization: Optional[str]) -> dict:
    """Decode and validate a Bearer JWT. Returns payload dict or raises 401."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing or malformed Authorization header.")
    token = authorization.split(" ", 1)[1]
    try:
        payload = pyjwt.decode(token, _JWT_SECRET, algorithms=["HS256"])
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    if "exp" not in payload and datetime.now(timezone.utc) >= _NO_EXPIRY_CUTOFF:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    return payload


def _require_paid_pull(authorization: Optional[str]) -> dict:
    """
    Gate for the vehicle-pull endpoints (/fb/scrape_url, /fb/extract_html),
    which spend FireCrawl credits and OpenAI tokens on every call.

    Same rule as /fb/scrub_image: re-read the LIVE tier from Supabase (the
    JWT's `tier` claim goes stale after a downgrade) and allow only a tier
    with a configured allowance in usage_config, or an in-house account. Runs
    before any paid call.
    Fails CLOSED: if the user row can't be read, nobody gets through.
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")
    try:
        row = supabase.table("users").select("tier, in_house").eq("email", email).execute()
    except Exception as e:
        print(f"[auth] tier lookup failed, refusing pull: {e}", flush=True)
        raise HTTPException(status_code=503,
                            detail="Could not check your subscription. Try again in a moment.")
    user = row.data[0] if row.data else {}
    if inhouse.plan_allowance(user) is None:
        raise HTTPException(status_code=403,
                            detail="Pulling vehicles requires an active subscription.")
    return payload


@app.post("/billing/create-checkout")
def billing_create_checkout(authorization: Optional[str] = Header(default=None)):
    """
    Create a Stripe Checkout Session (subscription mode) for the Standard plan.
    - Requires valid JWT in Authorization: Bearer header
    - Sets customer_email and client_reference_id to the user's email
    - Returns { checkout_url }
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")

    session = stripe.checkout.Session.create(
        mode="subscription",
        payment_method_types=["card"],
        line_items=[{"price": _STRIPE_PRICE_STANDARD, "quantity": 1}],
        customer_email=email,
        client_reference_id=email,
        success_url=f"{_WEBSITE_BASE}/success.html?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{_WEBSITE_BASE}/cancel.html",
    )
    return {"checkout_url": session.url}


@app.get("/usage/status")
def usage_status(authorization: Optional[str] = Header(default=None)):
    """
    Current allowance/credit position for the signed-in user (§6.3).

    Returns the same body shape as the 402 block, with `code: "ok"` when
    healthy, so both clients parse one shape with one component. Deliberately
    does NOT 403 an unsubscribed user — it returns
    `code: "scrub_requires_subscription"` along with any retained credit
    balance, which is what lets the UI explain why a paid-for balance is
    currently unreachable.
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")

    row = (supabase.table("users")
           .select("id, tier, in_house, current_period_start, current_period_end, "
                   "billing_anchor_day, scrub_credits_balance, created_at")
           .eq("email", email).execute())
    if not row.data:
        raise HTTPException(status_code=404, detail="User not found.")
    user = row.data[0]

    tier = user.get("tier") or "no_tier"
    allowance = inhouse.plan_allowance(user)
    credits = user.get("scrub_credits_balance") or 0
    period_start, period_end = usage.resolve_period(user)

    units_used = _units_used_this_period(user.get("id"), period_start)

    decision = usage.synthesize_decision(
        allowance=allowance,
        units_used=units_used,
        credits_balance=credits,
        period_start=period_start,
        period_end=period_end,
    )
    code = usage.status_code(
        entitled=allowance is not None,
        allowance_remaining=decision["allowance_remaining"],
        credits_balance=credits,
    )
    body = usage.build_block_payload(decision, code=code)
    body["tier"] = tier
    body["enforcement_mode"] = usage_config.enforcement_mode()
    return body


def _units_used_this_period(user_id, period_start) -> int:
    """
    Units already spent in the open window.

    Reads the latest period row and compares its start to the resolved window
    rather than filtering on an exact timestamp, because a string-equality
    match on timestamptz is brittle across serialization formats. A window
    with no row yet simply has nothing spent in it.
    """
    if not user_id:
        return 0
    try:
        result = (supabase.table("usage_periods")
                  .select("period_start, units_used")
                  .eq("user_id", user_id).eq("feature", "scrub")
                  .order("period_start", desc=True).limit(1).execute())
        if not result.data:
            return 0
        latest = result.data[0]
        latest_start = usage._parse_ts(latest.get("period_start"))
        if latest_start and latest_start == period_start:
            return latest.get("units_used") or 0
        return 0
    except Exception as e:
        print(f"[usage] could not read usage_periods: {e}", flush=True)
        return 0


class CreditCheckoutBody(BaseModel):
    pack_id: str


@app.post("/billing/create-credit-checkout")
def billing_create_credit_checkout(body: CreditCheckoutBody,
                                   authorization: Optional[str] = Header(default=None)):
    """
    One-time Stripe Checkout for a credit pack (§6.3).

    Clients send a pack_id; the server maps it to a Stripe price, so no client
    hardcodes prices and changing one needs no client release. The unit count
    is stamped into session metadata at purchase time, so a later config change
    cannot retroactively alter what a completed purchase granted.
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")

    pack = usage_config.pack_by_id(body.pack_id)
    if not pack:
        raise HTTPException(status_code=400, detail="Unknown credit pack.")

    price_id = pack.get("stripe_price_id") or ""
    if "PLACEHOLDER" in price_id.upper():
        # The config still carries placeholder prices. Fail with something
        # legible instead of letting Stripe reject an invented price id.
        raise HTTPException(
            status_code=503,
            detail="Credit packs are not purchasable yet (Stripe prices not configured).")

    session = stripe.checkout.Session.create(
        mode="payment",
        payment_method_types=["card"],
        line_items=[{"price": price_id, "quantity": 1}],
        customer_email=email,
        client_reference_id=email,
        metadata={
            "kind": "credit_pack",
            "pack_id": pack["id"],
            "units": str(pack["units"]),
        },
        success_url=f"{_WEBSITE_BASE}/success.html?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{_WEBSITE_BASE}/cancel.html",
    )
    return {"checkout_url": session.url}


def _grant_credit_pack(obj, event_id: Optional[str], label: str) -> None:
    """
    Credit a paid one-time pack purchase. Never raises: the webhook must return
    200 or Stripe retries, and grant_units is idempotent on the event id so a
    retry is harmless anyway.
    """
    try:
        meta = obj.get("metadata") or {}
        email = obj.get("client_reference_id")
        if not email:
            print(f"[billing] {label}: credit pack with no client_reference_id", flush=True)
            return

        # Delayed payment methods complete the session before the money
        # arrives; the grant waits for checkout.session.async_payment_succeeded.
        status = obj.get("payment_status")
        if status and status != "paid":
            print(f"[billing] {label}: {email} payment_status={status}, deferring grant",
                  flush=True)
            return

        units = 0
        try:
            units = int(meta.get("units") or 0)
        except (TypeError, ValueError):
            units = 0
        if units <= 0:
            # Metadata is the source of truth; fall back to config only if the
            # session predates the stamping or was created out of band.
            pack = usage_config.pack_by_id(meta.get("pack_id") or "")
            units = pack["units"] if pack else 0
        if units <= 0:
            print(f"[billing] {label}: cannot determine units for {email}, "
                  f"metadata={meta}", flush=True)
            return

        result = usage.grant(
            supabase, email,
            units=units,
            pack_id=meta.get("pack_id"),
            stripe_event_id=event_id,
            stripe_session_id=obj.get("id"),
        )
        print(f"[billing] {label}: credit grant for {email} units={units} → {result}",
              flush=True)
    except Exception as e:
        print(f"[billing] {label}: credit grant FAILED: {e}", flush=True)


def _unix_to_iso(value) -> Optional[str]:
    """Stripe sends epoch seconds; the users table stores timestamptz."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()


def _subscription_window(sub) -> dict:
    """
    Pull the billing window off a Stripe Subscription.

    Recent API versions moved current_period_start/end onto the subscription
    items, so fall back there before giving up — a missing window is what
    forces resolve_period() onto its anchor-day fallback.
    """
    def _get(obj, key):
        try:
            val = obj.get(key)
        except AttributeError:
            val = getattr(obj, key, None)
        return val

    start = _get(sub, "current_period_start")
    end = _get(sub, "current_period_end")

    if start is None or end is None:
        items = _get(sub, "items") or {}
        data = (_get(items, "data") or []) if items else []
        if data:
            start = start if start is not None else _get(data[0], "current_period_start")
            end = end if end is not None else _get(data[0], "current_period_end")

    anchor = _get(sub, "billing_cycle_anchor") or start

    fields = {"stripe_subscription_id": _get(sub, "id")}
    if _unix_to_iso(start):
        fields["current_period_start"] = _unix_to_iso(start)
    if _unix_to_iso(end):
        fields["current_period_end"] = _unix_to_iso(end)
    if _unix_to_iso(anchor):
        fields["billing_anchor_day"] = datetime.fromtimestamp(
            anchor, tz=timezone.utc).day
    return fields


def _email_for_customer(customer_id: str) -> Optional[str]:
    if not customer_id:
        return None
    result = (supabase.table("users").select("email")
              .eq("stripe_customer_id", customer_id).execute())
    return result.data[0]["email"] if result.data else None


def _mirror_period(email: str, sub, label: str) -> None:
    """
    Mirror a subscription's window onto the user row. Never raises: a webhook
    that 500s gets retried by Stripe, and a failed mirror is recoverable
    (resolve_period falls back to the anchor day) whereas a retry storm is not.
    """
    try:
        fields = _subscription_window(sub)
        if not email or not fields:
            return
        supabase.table("users").update(fields).eq("email", email).execute()
        print(f"[billing] {label}: mirrored window for {email} → "
              f"{fields.get('current_period_start')}..{fields.get('current_period_end')}",
              flush=True)
    except Exception as e:
        print(f"[billing] {label}: failed to mirror window for {email}: {e}", flush=True)


def _to_plain(obj):
    """StripeObject → plain nested dict; plain dicts pass through unchanged."""
    to_dict = getattr(obj, "to_dict", None)
    return to_dict() if callable(to_dict) and not isinstance(obj, dict) else obj


def _invoice_subscription_id(invoice: dict) -> Optional[str]:
    """
    Older API versions put the id at invoice.subscription; 2025-03-31.basil and
    later moved it to invoice.parent.subscription_details.subscription.
    """
    sub = invoice.get("subscription")
    if not sub:
        details = (invoice.get("parent") or {}).get("subscription_details") or {}
        sub = details.get("subscription")
    if isinstance(sub, dict):
        sub = sub.get("id")
    return sub or None


@app.post("/billing/webhook")
async def billing_webhook(request: Request,
                          stripe_signature: Optional[str] = Header(default=None)):
    """
    Stripe webhook receiver.
    - Verifies Stripe signature using STRIPE_WEBHOOK_SECRET
    - checkout.session.completed (mode='subscription') → set user tier='standard',
      store stripe_customer_id
    - checkout.session.completed (mode='payment') → one-time purchase; must NOT
      grant a subscription tier
    - customer.subscription.deleted → find user by stripe_customer_id, set tier='no_tier'
    - Always returns 200 to prevent Stripe retry storms
    """
    body = await request.body()

    # An empty secret makes the HMAC forgeable by anyone (older stripe-python
    # accepts it). Refuse outright; non-2xx means Stripe retries once fixed.
    if not _STRIPE_WEBHOOK_SECRET:
        print("[billing] webhook refused: STRIPE_WEBHOOK_SECRET is not set", flush=True)
        raise HTTPException(status_code=503, detail="Webhook not configured.")

    try:
        event = stripe.Webhook.construct_event(
            body, stripe_signature, _STRIPE_WEBHOOK_SECRET
        )
    except stripe.error.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Invalid Stripe signature.")

    # stripe-python 15+ objects are not dicts (.get raises AttributeError). Convert
    # once, recursively, so everything below works on plain dicts.
    event = _to_plain(event)

    event_type = event["type"]
    obj = event["data"]["object"]

    if event_type == "checkout.session.completed":
        # Branch on session mode BEFORE touching tier. A one-time purchase
        # (mode='payment', e.g. a scrub credit pack) fires this same event, and
        # must never confer a subscription tier. Anything that is not an
        # explicit mode='subscription' fails closed: log, change nothing.
        mode = obj.get("mode")
        email = obj.get("client_reference_id")
        customer_id = obj.get("customer")

        if mode == "subscription":
            if email:
                supabase.table("users").update({
                    "tier": "standard",
                    "stripe_customer_id": customer_id,
                }).eq("email", email).execute()
                print(f"[billing] checkout.session.completed mode=subscription: {email} tier=standard, customer={customer_id}", flush=True)

                # Seed the billing window so the first scrub meters against the
                # real Stripe cycle rather than the anchor-day fallback.
                sub_id = obj.get("subscription")
                if sub_id:
                    try:
                        sub = _to_plain(stripe.Subscription.retrieve(sub_id))
                        _mirror_period(email, sub, "checkout.session.completed")
                    except Exception as e:
                        print(f"[billing] could not retrieve subscription {sub_id}: {e}",
                              flush=True)
            else:
                print(f"[billing] checkout.session.completed mode=subscription with no client_reference_id, customer={customer_id} — no tier change", flush=True)
        elif mode == "payment":
            # One-time purchase — still no tier change, ever.
            print(f"[billing] checkout.session.completed mode=payment: {email} — one-time purchase, no tier change", flush=True)
            if (obj.get("metadata") or {}).get("kind") == "credit_pack":
                _grant_credit_pack(obj, event.get("id"),
                                   "checkout.session.completed")
        else:
            print(f"[billing] checkout.session.completed unhandled mode={mode!r}: {email} — no tier change", flush=True)

    elif event_type == "checkout.session.async_payment_succeeded":
        # Delayed payment methods land here once the money actually clears.
        # Same grant path; grant_units' event-id idempotency keeps a double
        # delivery harmless.
        if (obj.get("metadata") or {}).get("kind") == "credit_pack":
            _grant_credit_pack(obj, event.get("id"),
                               "checkout.session.async_payment_succeeded")

    elif event_type == "invoice.paid":
        # The renewal event, and the primary way the window advances. Without
        # it a user stays pinned to a stale period until the anchor-day
        # fallback rolls them forward.
        customer_id = obj.get("customer")
        sub_id = _invoice_subscription_id(obj)
        email = _email_for_customer(customer_id)
        if email and sub_id:
            try:
                sub = _to_plain(stripe.Subscription.retrieve(sub_id))
                _mirror_period(email, sub, "invoice.paid")
            except Exception as e:
                print(f"[billing] invoice.paid: could not retrieve {sub_id}: {e}",
                      flush=True)

    elif event_type == "customer.subscription.updated":
        # Plan changes and prorations move the anchor; the event object IS the
        # subscription, so no extra retrieve is needed.
        email = _email_for_customer(obj.get("customer"))
        if email:
            _mirror_period(email, obj, "customer.subscription.updated")

    elif event_type == "customer.subscription.deleted":
        # Tier only. scrub_credits_balance is deliberately NOT cleared: credits
        # were paid for and are non-expiring (§9.1). They simply become
        # unreachable while unsubscribed, because the tier gate rejects the
        # request before the meter runs — and are spendable again on re-subscribe.
        customer_id = obj["customer"]
        if customer_id:
            result = supabase.table("users").select("email").eq(
                "stripe_customer_id", customer_id
            ).execute()
            if result.data:
                email = result.data[0]["email"]
                supabase.table("users").update({"tier": "no_tier"}).eq(
                    "email", email
                ).execute()
                print(f"[billing] subscription.deleted: {email} → tier=no_tier", flush=True)

    return {"received": True}


@app.post("/billing/portal")
def billing_portal(authorization: Optional[str] = Header(default=None)):
    """
    Create a Stripe Customer Portal session so users can manage/cancel.
    - Requires valid JWT
    - Looks up the user's stripe_customer_id in Supabase
    - No stored customer, or Stripe says it does not exist → 400
    - Returns { portal_url }
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")

    result = supabase.table("users").select("stripe_customer_id").eq("email", email).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="User not found.")

    no_subscription = HTTPException(status_code=400, detail="No active subscription found for this account.")
    customer_id = result.data[0].get("stripe_customer_id")
    if not customer_id:
        raise no_subscription

    try:
        portal_session = stripe.billing_portal.Session.create(
            customer=customer_id,
            return_url=f"{_WEBSITE_BASE}/account.html",
        )
    except stripe.InvalidRequestError as e:
        if not account.is_missing_customer(e):
            raise
        print(f"[billing] portal: stripe customer {customer_id} does not exist", flush=True)
        raise no_subscription
    return {"portal_url": portal_session.url}


# =========================================================================
# BUG REPORTS
# =========================================================================

# Same rules as the CHECK constraints in api/sql/20261210_bug_reports_context.sql.
BUG_ERROR_TYPES = ("download_failed", "pictures_missing", "no_pictures", "other")
_BUG_SITE_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_BUG_SITE_URL_MAX = 2048
_BUG_SHORT_MAX = 200  # page, device


class BugReportBody(BaseModel):
    description: str
    category: str
    app_version: Optional[str] = None
    # Optional context (iPull job 074). Untrusted user input: stored as data only,
    # never logged and never sent to an LLM.
    page: Optional[str] = None
    site_url: Optional[str] = None
    error_type: Optional[str] = None
    device: Optional[str] = None
    # Base64 JPEG. Any type is let in: a bad picture must not lose the report.
    screenshot: Any = Field(default=None, repr=False)

    @field_validator("site_url")
    @classmethod
    def _check_site_url(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if not _BUG_SITE_URL_RE.match(v):
            raise ValueError("site_url must start with http:// or https://")
        if len(v) > _BUG_SITE_URL_MAX:
            raise ValueError(f"site_url must be at most {_BUG_SITE_URL_MAX} characters")
        return v

    @field_validator("error_type")
    @classmethod
    def _check_error_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in BUG_ERROR_TYPES:
            raise ValueError("error_type must be one of: " + ", ".join(BUG_ERROR_TYPES))
        return v

    @field_validator("page", "device")
    @classmethod
    def _check_short(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) > _BUG_SHORT_MAX:
            raise ValueError(f"must be at most {_BUG_SHORT_MAX} characters")
        return v


@app.post("/bugs")
def submit_bug_report(body: BugReportBody, authorization: Optional[str] = Header(default=None)):
    """
    File a bug report for the signed-in user.
    - Requires valid JWT
    - user_id comes only from the JWT's user, never from the body
    - Inserts into Supabase 'bug_reports' (status defaults to 'open')
    - page, site_url, error_type and device are inserted only when sent
    - screenshot goes to a private bucket (api/screenshots.py). If it is bad or the
      upload fails, the report is still saved. screenshot_saved is returned only
      when a screenshot was sent
    """
    payload = _require_jwt(authorization)
    email = payload.get("email")

    result = supabase.table("users").select("id").eq("email", email).execute()
    if not result.data:
        raise HTTPException(status_code=404, detail="User not found.")
    user_id = result.data[0]["id"]

    row = {
        "user_id": user_id,
        "description": body.description,
        "category": body.category,
        "app_version": body.app_version,
    }
    for key in ("page", "site_url", "error_type", "device"):
        value = getattr(body, key)
        if value is not None:
            row[key] = value

    if body.screenshot is None:
        inserted = supabase.table("bug_reports").insert(row).execute()
        return {"bug_report": inserted.data[0]}

    path = screenshots.save(supabase, user_id, body.screenshot)
    if path:
        row["screenshot_path"] = path
    try:
        inserted = supabase.table("bug_reports").insert(row).execute()
    except Exception:
        if path:
            screenshots.discard(supabase, path)
        raise
    return {"bug_report": inserted.data[0], "screenshot_saved": path is not None}


# =========================================================================
# SOURCE (vehicle search over the Visor API; logic and rules in api/source.py)
# =========================================================================

_SOURCE_NAME_RE = source.NAME_PATTERN
_SOURCE_ZIP_RE = r"^[0-9]{5}$"
_SOURCE_STATE_RE = r"^[A-Za-z]{2}$"
_SourceSort = Literal[tuple(source.SORTS)]
_SourceCondition = Literal[tuple(source.CONDITIONS)]
_SourceDrivetrain = Literal[source.DRIVETRAINS]
_SourceColor = Literal[source.COLORS]


def _source_pics_flags() -> dict:
    """
    Call only after _require_paid_pull. That gate IS the Pics plan check, so
    anyone past it has Pics. If a plan is ever sold with Source but without
    Pics, split the gate and compute has_pics here.
    """
    return {"has_pics": True, "pics_enabled": source.pics_enabled()}


def _source_near(zip: Optional[str], city: Optional[str], state: Optional[str]) -> Optional[dict]:
    """Visor's search origin, from a ZIP or a city. Visor has no city parameter. None: nationwide."""
    if zip:
        return {"postal_code": zip}
    if not city:
        return None
    place = places.find(city, state)
    if place is None:
        raise HTTPException(status_code=422, detail={
            "code": "source_city_not_found",
            "message": "We don't know that city. Check the spelling or use a ZIP code."})
    return {"latitude": place.latitude, "longitude": place.longitude}


def _source_check_location(zip: Optional[str], city: Optional[str], state: Optional[str]) -> None:
    """A ZIP, a city and state, or nothing. Same 422 shape as FastAPI's own checks."""
    def refuse(field: str, kind: str, message: str):
        raise RequestValidationError([
            {"type": kind, "loc": ("query", field), "msg": message, "input": None}])
    if zip and (city or state):
        refuse("zip", "value_error", "Send zip, or city and state, not both")
    if city and not state:
        refuse("state", "missing", "Field required")
    if state and not city:
        refuse("city", "missing", "Field required")


def _source_check_range(name: str, low: Optional[int], high: Optional[int]) -> None:
    """min_<name> may not be above max_<name>. Same 422 shape as FastAPI's own checks."""
    if low is not None and high is not None and low > high:
        raise RequestValidationError([
            {"type": "value_error", "loc": ("query", f"min_{name}"),
             "msg": f"min_{name} cannot be more than max_{name}", "input": low}])


@app.get("/source/search")
def source_search(
    response: Response,
    make: Optional[str] = Query(default=None, max_length=60, pattern=_SOURCE_NAME_RE),
    zip: Optional[str] = Query(default=None, pattern=_SOURCE_ZIP_RE),
    city: Optional[str] = Query(default=None, min_length=1, max_length=60),
    state: Optional[str] = Query(default=None, pattern=_SOURCE_STATE_RE),
    model: Optional[str] = Query(default=None, max_length=60, pattern=_SOURCE_NAME_RE),
    trim: Optional[str] = Query(default=None, max_length=60, pattern=_SOURCE_NAME_RE),
    year: Optional[int] = Query(default=None, ge=1900, le=2100),
    radius: int = Query(default=50, ge=1, le=500),
    page: int = Query(default=1, ge=1, le=source.MAX_PAGE),
    sort: _SourceSort = Query(default=source.DEFAULT_SORT),
    min_price: Optional[int] = Query(default=None, ge=0, le=source.PRICE_LIMIT),
    max_price: Optional[int] = Query(default=None, ge=0, le=source.PRICE_LIMIT),
    min_miles: Optional[int] = Query(default=None, ge=0, le=source.MILES_LIMIT),
    max_miles: Optional[int] = Query(default=None, ge=0, le=source.MILES_LIMIT),
    exterior_color: Optional[_SourceColor] = Query(default=None),
    interior_color: Optional[_SourceColor] = Query(default=None),
    condition: Optional[_SourceCondition] = Query(default=None),
    drivetrain: Optional[_SourceDrivetrain] = Query(default=None),
    authorization: Optional[str] = Header(default=None),
):
    """
    One page of cars for sale around a ZIP or a city and state, nearest first
    unless `sort` says otherwise. Without a location, the whole country, newest
    listing first, and `radius` is ignored. Without `make`, every make. Paid plans
    only. One paid Visor call. Never fetches rebates. The next page needs the same
    query with the next `page`.
    """
    if model and not make:
        raise RequestValidationError([
            {"type": "missing", "loc": ("query", "make"), "msg": "Field required", "input": None}])
    _source_check_location(zip, city, state)
    _source_check_range("price", min_price, max_price)
    _source_check_range("miles", min_miles, max_miles)
    payload = _require_paid_pull(authorization)
    result = source.search(payload["email"], make=make, near=_source_near(zip, city, state),
                           radius=radius, page=page, model=model, trim=trim, year=year,
                           sort=sort, min_price=min_price, max_price=max_price,
                           min_miles=min_miles, max_miles=max_miles,
                           exterior_color=exterior_color, interior_color=interior_color,
                           condition=condition, drivetrain=drivetrain)
    response.headers["Cache-Control"] = "no-store"
    return {**_source_pics_flags(), **result}


@app.get("/source/cars/{listing_id}")
def source_car(
    response: Response,
    listing_id: str = Path(pattern=r"^[A-Za-z0-9_-]{1,64}$"),
    zip: Optional[str] = Query(default=None, pattern=_SOURCE_ZIP_RE),
    authorization: Optional[str] = Header(default=None),
):
    """
    One car with fees, add-ons, rebates and finance offers. Paid plans only.
    `zip` is the buyer's home ZIP; most rebates depend on it. One paid Visor call.
    """
    payload = _require_paid_pull(authorization)
    car = source.car_detail(payload["email"], listing_id, zip_code=zip)
    response.headers["Cache-Control"] = "no-store"
    return {**_source_pics_flags(), "car": car}


@app.get("/source/options")
def source_form_options(
    response: Response,
    year: Optional[int] = Query(default=None, ge=1900, le=2100),
    make: Optional[str] = Query(default=None, max_length=60, pattern=_SOURCE_NAME_RE),
    model: Optional[str] = Query(default=None, max_length=60, pattern=_SOURCE_NAME_RE),
    authorization: Optional[str] = Header(default=None),
):
    """
    Names for the search form: makes, the models of a make, or the trims of a
    model. Paid plans only. Does not use up the user's searches.
    """
    if model and not make:
        raise RequestValidationError([
            {"type": "missing", "loc": ("query", "make"), "msg": "Field required", "input": None}])
    payload = _require_paid_pull(authorization)
    result = source_options.options(payload["email"], year=year, make=make, model=model)
    source_options.prepare_suggestions()
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/source/suggest")
def source_suggest(
    response: Response,
    q: str = Query(max_length=60),
    authorization: Optional[str] = Header(default=None),
):
    """Typed text to make and model. Paid plans only. Never waits for Visor."""
    _require_paid_pull(authorization)
    response.headers["Cache-Control"] = "no-store"
    return source_options.suggest(q)


@app.get("/source/cities")
def source_cities(
    response: Response,
    q: str = Query(max_length=60),
    state: Optional[str] = Query(default=None, pattern=_SOURCE_STATE_RE),
    authorization: Optional[str] = Header(default=None),
):
    """Typed text to city and state. Paid plans only. Never calls Visor."""
    _require_paid_pull(authorization)
    response.headers["Cache-Control"] = "no-store"
    return {"cities": places.suggest(q, state)}


# =========================================================================
# IN-HOUSE (our own accounts; rules in api/inhouse.py)
# =========================================================================

@app.get("/inhouse/contacts")
def inhouse_contacts(response: Response, authorization: Optional[str] = Header(default=None)):
    """
    Insurance and wholesale contacts, for in-house accounts only.
    - Requires valid JWT; in_house is read live from Supabase, never the token
    - Any other account → 403, paid or not
    - Returns { insurance: [...], wholesale: [...] }, never logged
    """
    payload = _require_jwt(authorization)
    try:
        row = supabase.table("users").select("in_house").eq("email", payload.get("email")).execute()
    except Exception as e:
        print(f"[inhouse] account lookup failed: {type(e).__name__}", flush=True)
        raise HTTPException(status_code=503,
                            detail="Could not check your account. Try again in a moment.")
    if not (row.data and inhouse.is_in_house(row.data[0])):
        raise HTTPException(status_code=403, detail="This account cannot see contacts.")
    response.headers["Cache-Control"] = "no-store"
    return inhouse.contacts()
