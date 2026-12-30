# api/source.py
#
# "Source": vehicle search over the Visor Public API (https://api.visor.vin/docs).
# main.py owns the endpoints and the sign-in / paid-plan gate; this module owns
# the Visor calls, the daily limits and the response shapes.
#
# Rules this file must keep:
#   - Nothing from Visor is written to a database, file, cache or log. The one
#     exception is make, model, trim and year NAMES, kept in memory for 24 hours
#     by source_options.py.
#   - One request here makes at most ONE paid Visor call, and never retries
#     (a retry can be billed twice).
#   - VISOR_API_KEY is never logged or returned. Only exception type names are
#     logged, because some `requests` errors quote the header value.
#   - No price is ever calculated here. A price after rebates is Visor's own
#     number, passed through only when Visor marks it "computed".
#   - MSRP is its own field, for new cars only. It never fills in asking_price.
#   - Colors are the names Visor has for that car. None when it has none, never
#     filled in from its color groups or anything else.
#   - Responses are built field by field. Never pass a Visor object through
#     whole: it carries estimated fees and lease payment / residual / money
#     factor figures that must not reach the app.

import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import requests
from fastapi import HTTPException

UTC = timezone.utc

# One value, not blank. No commas: Visor reads them as a list. Any make is asked
# for by leaving make out, never by a blank one, so an empty form field is
# refused instead of becoming a wider paid search.
NAME_PATTERN = r"^[^,\x00-\x1f]*[^,\s\x00-\x1f][^,\x00-\x1f]*$"
NAME_MAX_LENGTH = 60

VISOR_BASE = "https://api.visor.vin/v1"
VISOR_TIMEOUT_SECONDS = 20

# Visor charges per page, not per row, so a fuller page means fewer paid calls.
# The page cap keeps this a search, not an export.
PAGE_SIZE = 100  # Visor's maximum
MAX_PAGE = 5

SEARCH_FIELDS = ("id,vin,year,make,model,trim,price,msrp,miles,inventory_type,"
                 "exterior_color,interior_color,"
                 "dealer_name,city,state,distance_miles,last_checked_at")

# What the app may send, and what Visor calls it. Checked against
# https://api.visor.vin/v1/openapi.json on 2026-12-29. main.py refuses anything else.
SORTS = {
    "nearest": "distance",
    "price_low": "price",
    "price_high": "-price",
    "miles_low": "miles",
    "year_new": "-year",
    "discount": "discount",  # no minus: Visor puts the best discount first
    "recent": "days_on_market",  # no minus: Visor puts the newest listing first
}
DEFAULT_SORT = "nearest"
SORT_WITHOUT_LOCATION = "recent"  # Visor refuses to sort by distance from nowhere
CONDITIONS = {
    "new": "new",
    "used": "used,certified",  # Visor's "used" leaves certified cars out
    "certified": "certified",
}
DRIVETRAINS = ("AWD", "4WD", "FWD", "RWD")
COLORS = ("Black", "White", "Silver", "Gray", "Red", "Blue", "Green", "Yellow", "Orange",
          "Brown", "Tan", "Beige", "Gold", "Purple", "Burgundy")
# Visor states no maximum. These only stop nonsense from using up a search.
PRICE_LIMIT = 10_000_000
MILES_LIMIT = 10_000_000

DEFAULT_USER_DAILY_LIMIT = 50
DEFAULT_GLOBAL_DAILY_LIMIT = 500


# ── errors ───────────────────────────────────────────────────────────────────

def _error(status: int, code: str, message: str,
           headers: Optional[Dict[str, str]] = None, **extra: Any) -> HTTPException:
    """Clients branch on `code`, never on the message."""
    return HTTPException(status_code=status, headers=headers,
                         detail={"code": code, "message": message, **extra})


def _unavailable() -> HTTPException:
    return _error(502, "source_unavailable",
                  "Vehicle search is not available right now. Try again later.")


# ── flags for the app's Pics button ──────────────────────────────────────────

def pics_enabled() -> bool:
    return os.environ.get("SOURCE_PICS_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


# ── daily limits ─────────────────────────────────────────────────────────────

def daily_limit_error(now: datetime, code: str, message: str) -> HTTPException:
    """429 with the time the counts go back to zero: the next 00:00 UTC."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    wait = max(1, int((midnight - now).total_seconds()))
    return _error(429, code, message, headers={"Retry-After": str(wait)},
                  resets_at=midnight.strftime("%Y-%m-%dT%H:%M:%SZ"))


def _env_limit(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))  # 0 switches Source off
    except ValueError:
        print(f"[source] {name} is not a whole number, using {default}", flush=True)
        return default


class DailyLimiter:
    """
    Counts Visor calls per user and in total, for the current UTC day.

    In memory only. The counts go back to zero at 00:00 UTC, and also whenever
    the server process restarts (deploy, crash, Render sleep). Each server
    process keeps its own counts. The hard stop on spend is the monthly cap in
    the Visor dashboard, not this.
    """

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._now = now
        self._lock = threading.Lock()
        self._day = None
        self._total = 0
        self._by_user: Dict[str, int] = {}

    def take(self, user: str) -> None:
        """Count one call, or raise 429. A refused call is not counted."""
        user_limit = _env_limit("SOURCE_USER_DAILY_LIMIT", DEFAULT_USER_DAILY_LIMIT)
        global_limit = _env_limit("SOURCE_GLOBAL_DAILY_LIMIT", DEFAULT_GLOBAL_DAILY_LIMIT)
        with self._lock:
            now = self._now()
            if self._day != now.date():
                self._day = now.date()
                self._total = 0
                self._by_user = {}
            used = self._by_user.get(user, 0)
            if used >= user_limit:
                raise daily_limit_error(now, "source_user_limit",
                                        "You've used all your vehicle searches for today.")
            if self._total >= global_limit:
                raise daily_limit_error(now, "source_global_limit",
                                        "Vehicle search has reached its limit for today.")
            self._by_user[user] = used + 1
            self._total += 1

    def reset(self) -> None:
        """For tests."""
        with self._lock:
            self._day = None


limiter = DailyLimiter()


# ── the one Visor call ───────────────────────────────────────────────────────

def _api_key() -> str:
    key = os.environ.get("VISOR_API_KEY", "").strip()
    if not key or not all("!" <= c <= "~" for c in key):
        print("[source] VISOR_API_KEY is missing or malformed", flush=True)
        raise _error(503, "source_not_configured", "Vehicle search is not set up yet.")
    return key


def _visor_get(path: str, params: Dict[str, Any], count: Callable[[], None],
               not_billed: Callable[[], None] = lambda: None,
               timeout: float = VISOR_TIMEOUT_SECONDS) -> Dict[str, Any]:
    """
    One GET. `count` counts it against a daily limit before it is sent, or
    raises when the limit is used up. Calls that fail stay
    counted: a timed-out call may have been billed, and failures still use up
    Visor's account-wide rate limit. `not_billed` is told when Visor answered
    with an error, which it never bills.
    """
    key = _api_key()
    count()

    failure = ""
    try:
        resp = requests.get(
            VISOR_BASE + path,
            params=params,
            headers={"Authorization": f"Bearer {key}",
                     "Accept": "application/json",
                     "User-Agent": "das-source/1.0"},
            timeout=timeout,
            allow_redirects=False,  # a redirect would carry the key elsewhere
        )
        status = resp.status_code
        body = resp.json() if status == 200 else None
    except Exception as e:
        failure = type(e).__name__
    # Raised outside the except block so the original error, which can quote
    # request headers, is not attached to it.
    if failure:
        print(f"[source] Visor call failed: {failure}", flush=True)
        raise _unavailable()

    if status == 200:
        if isinstance(body, dict):
            return body
        print("[source] Visor answered 200 with an unexpected body", flush=True)
        raise _unavailable()

    not_billed()
    print(f"[source] Visor answered HTTP {status}", flush=True)
    if status == 400:
        raise _error(400, "source_bad_request",
                     "That search was not accepted. Check the ZIP and vehicle.")
    if status == 404:
        raise _error(404, "source_not_found", "That car is no longer listed.")
    if status == 429:
        raise _error(503, "source_busy", "Vehicle search is busy. Try again in a minute.",
                     headers={"Retry-After": "60"})
    raise _unavailable()  # 401/402/403 are our account's problem, not the user's


# ── small readers ────────────────────────────────────────────────────────────

def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> List[Dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _pick(obj: Dict[str, Any], *names: str) -> Dict[str, Any]:
    return {name: obj.get(name) for name in names}


def _utc_iso(value: Any) -> Optional[str]:
    """Visor sends UTC as 'YYYY-MM-DD HH:MM:SS.ffffff' with no offset."""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo:
        parsed = parsed.astimezone(UTC)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _web_url(value: Any) -> Optional[str]:
    if isinstance(value, str) and re.match(r"https?://", value, re.IGNORECASE):
        return value
    return None


def _msrp(inventory_type: Any, value: Any) -> Optional[float]:
    """
    Visor's MSRP, for a new car only. Visor also knows what a used or certified
    car cost when new; that is not sent. Zero counts as not known.
    """
    if inventory_type == "new" and isinstance(value, (int, float)) and value > 0:
        return value
    return None


# Text that says the color is not known, once case and punctuation are gone. Only
# the whole text counts: a real name may hold one of these words.
_NO_COLOR = {
    "", "n a", "na", "n a n a", "nan", "none", "null", "undefined", "missing",
    "unk", "unknown", "unknown unknown", "unknown color", "color unknown",
    "unspecified", "unspecified color", "unavailable", "unlisted",
    "not specified", "not available", "not listed", "not provided", "not applicable",
    "not stated", "not disclosed", "no color", "no data",
    "tba", "tbd", "to be determined",
    "call for color", "call dealer", "contact dealer", "see dealer",
}


def _color(value: Any) -> Optional[str]:
    """The color's name as Visor has it, such as "Dark Cosmos", or None."""
    if not isinstance(value, str) or re.sub(r"[\W_]+", " ", value).strip().lower() in _NO_COLOR:
        return None
    if re.search(r"[\ud800-\udfff]", value):  # half a character: cannot be sent as JSON
        return None
    return value.strip()


def _colors(obj: Dict[str, Any]) -> Dict[str, Optional[str]]:
    return {name: _color(obj.get(name)) for name in ("exterior_color", "interior_color")}


# ── search ───────────────────────────────────────────────────────────────────

def search(user: str, *, near: Optional[Dict[str, Any]], radius: int, page: int,
           make: Optional[str] = None, model: Optional[str] = None, trim: Optional[str] = None,
           year: Optional[int] = None, sort: str = DEFAULT_SORT,
           min_price: Optional[int] = None, max_price: Optional[int] = None,
           min_miles: Optional[int] = None, max_miles: Optional[int] = None,
           exterior_color: Optional[str] = None, interior_color: Optional[str] = None,
           condition: Optional[str] = None, drivetrain: Optional[str] = None) -> Dict[str, Any]:
    """
    One page of active listings. $0.002: no `include`, so no rebates here.
    No sort or filter here changes that price, and neither does leaving out make,
    which searches every make. main.py refuses a model without a make.
    `near` is Visor's search origin: postal_code, or latitude and longitude. None
    searches the whole country: no radius, and "nearest" becomes "recent".
    """
    if near is None and sort == "nearest":
        sort = SORT_WITHOUT_LOCATION
    params: Dict[str, Any] = {} if make is None else {"make": make.strip()}
    params.update({
        **({} if near is None else {**near, "radius": radius}),
        "sort": SORTS[sort],
        "limit": PAGE_SIZE,
        "offset": (page - 1) * PAGE_SIZE,
        "fields": SEARCH_FIELDS,
    })
    if model:
        params["model"] = model.strip()
    if trim:
        params["trim"] = trim.strip()
    if year is not None:
        params["year"] = year
    # Each of these leaves out cars whose value Visor does not know.
    filters = {
        "min_price": min_price,
        "max_price": max_price,
        "min_mileage": min_miles,
        "max_mileage": max_miles,
        "base_exterior_color": exterior_color,
        "base_interior_color": interior_color,
        "inventory_type": CONDITIONS[condition] if condition else None,
        "drivetrain": drivetrain,
    }
    params.update({name: value for name, value in filters.items() if value is not None})

    body = _visor_get("/listings", params, lambda: limiter.take(user))
    if not isinstance(body.get("data"), list):
        print("[source] Visor search answer has no data list", flush=True)
        raise _unavailable()

    pagination = _dict(body.get("pagination"))
    more = pagination.get("next_offset") is not None and page < MAX_PAGE
    return {
        "cars": [_search_row(row) for row in _dicts(body["data"])],
        "page": page,
        "page_size": PAGE_SIZE,
        "total": pagination.get("total"),
        "next_page": page + 1 if more else None,
        # Visor never matches a misspelled name; without this a typo reads as "no cars".
        "unmatched": [_pick(w, "param", "value")
                      for w in _dicts(_dict(body.get("meta")).get("warnings"))
                      if w.get("code") == "unmatched_filter_value"],
    }


def _search_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "listing_id": row.get("id"),
        **_pick(row, "vin", "year", "make", "model", "trim", "miles", "inventory_type"),
        **_colors(row),
        "asking_price": row.get("price"),
        "msrp": _msrp(row.get("inventory_type"), row.get("msrp")),
        **_pick(row, "dealer_name", "city", "state", "distance_miles"),
        "last_checked_at": _utc_iso(row.get("last_checked_at")),
    }


# ── one car ──────────────────────────────────────────────────────────────────

def car_detail(user: str, listing_id: str, zip_code: Optional[str] = None) -> Dict[str, Any]:
    """One car with its offers. $0.008: `incentives` is the only paid extra."""
    params = {"include": "incentives"}
    if zip_code:
        params["buyer_postal_code"] = zip_code

    data = _visor_get(f"/listings/{listing_id}", params, lambda: limiter.take(user)).get("data")
    if not isinstance(data, dict):
        print("[source] Visor detail answer has no data object", flush=True)
        raise _unavailable()

    build = _dict(_dict(data.get("vehicle")).get("build"))
    pricing = _dict(data.get("pricing"))
    lines = [line for line in _dicts(pricing.get("line_items")) if not _is_barred(line)]
    # None (not covered: used, sold, unread make, or listed in the last few
    # hours) is different from an empty list of offers.
    covered = isinstance(data.get("incentives"), dict)
    offers = _dict(data.get("incentives"))

    return {
        "listing_id": data.get("id"),
        "requested_listing_id": data.get("requested_listing_id"),
        **_pick(data, "vin", "status", "inventory_type", "miles", "stock_number"),
        **_pick(build, "year", "make", "model", "trim"),
        **_colors(build),
        "asking_price": data.get("price"),
        # This endpoint has no `msrp` of its own, only the build's. Its
        # base_msrp leaves out options, so it never stands in.
        "msrp": _msrp(data.get("inventory_type"), build.get("combined_msrp")),
        "last_checked_at": _utc_iso(data.get("last_checked_at")),
        "dealer_listing_url": _web_url(data.get("vdp_url")),
        "dealer": _pick(_dict(data.get("dealer")), "name", "city", "state", "postal_code", "phone"),
        "fee_disclosure": pricing.get("fee_disclosure"),
        "price_breakdown_reconciles": pricing.get("reconciles"),
        "dealer_fees": [_line(x) for x in lines if x.get("role") == "seller_fee"],
        "add_ons": [_line(x) for x in lines if x.get("role") in ("seller_add_on", "dealer_markup")],
        "dealer_listed_rebates": [_line(x) for x in lines if _is_listed_rebate(x)],
        "offers": {
            "status": offers.get("status") if covered else "not_covered",
            "checked_on": offers.get("checked_on"),
            "region": _pick(_dict(offers.get("region")), "code", "basis", "match", "rule")
                      if offers.get("region") else None,
            "asking_price_includes_rebates":
                offers.get("dealer_price_includes_rebates") or "unknown",
            "rebates": [_rebate(x) for x in _dicts(offers.get("cash"))],
            "finance": [_finance(x) for x in _dicts(offers.get("finance"))],
            "price_after_rebates": [_scenario(x) for x in _dicts(offers.get("scenarios"))
                                    if x.get("payment") in ("cash", "finance", "promo_apr")],
        },
    }


# Dealer-written labels: guessed fees, and lease or loan payment figures.
_BARRED_LINE_RE = re.compile(
    r"estimat|\best\b|\btypical|\bapprox"
    r"|/\s*mo\b|\bper\s+month|\bmonthly|\bresidual|\bmoney\s+factor",
    re.IGNORECASE)


def _is_barred(line: Dict[str, Any]) -> bool:
    text = f"{line.get('raw_label') or ''} {line.get('subtype') or ''}".replace("_", " ")
    return _BARRED_LINE_RE.search(text) is not None


def _is_listed_rebate(line: Dict[str, Any]) -> bool:
    role = line.get("role")
    if role == "manufacturer_incentive":
        return True
    # Money off that only some buyers get, such as a military or trade-in discount.
    if role == "conditional_applicability":
        return line.get("direction") == "subtract"
    return role == "dealer_discount" and line.get("eligibility") not in (None, "everyone")


def _line(line: Dict[str, Any]) -> Dict[str, Any]:
    # "not_in_totals" stays None: Visor warns that some dealers bake a
    # conditional discount into the price anyway.
    in_price = {"inside_displayed": True, "added_to_displayed": False}
    return {
        "label": line.get("raw_label"),
        "amount": line.get("amount_usd"),
        "type": line.get("role"),
        "applies_to": line.get("eligibility") or line.get("applicability"),
        "in_asking_price": in_price.get(line.get("placement")),
    }


def _rebate(offer: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **_pick(offer, "program_key", "program_numbers", "name", "source", "funder", "benefit"),
        "amounts": _pick(_dict(offer.get("amounts")), "cash", "finance", "promo_apr", "lease"),
        **_pick(offer, "amount_basis", "max_amount"),
        # Every condition Visor states.
        **_pick(offer, "eligibility", "audiences", "fits"),
        "requirements": _pick(
            _dict(offer.get("requirements")),
            "captive_lender_required", "lender", "vehicle", "from_dealer_stock", "proof",
            "timing", "household_members_eligible", "qualifying_vehicle", "take_delivery_by"),
        "stacking": _pick(_dict(offer.get("stacking")), "rule", "combines_with", "excludes"),
        "expires_on": offer.get("expires_on"),
        "terms_url": _web_url(offer.get("terms_url")),
    }


def _finance(offer: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **_pick(offer, "program_key", "name", "apr"),
        "term_months": offer.get("term_months") or None,  # Visor sends 0 for "not stated"
        **_pick(offer, "credit_tier", "lender", "audiences", "expires_on"),
        "terms_url": _web_url(offer.get("terms_url")),
    }


def _scenario(scenario: Dict[str, Any]) -> Dict[str, Any]:
    """
    Visor's own price after rebates, counted from the dealer total BEFORE the
    rebates the dealer already took off, so none is taken twice. In any other
    status the price may already hold the rebates, so no price and no rebate
    total is returned: there is nothing here a client could subtract.
    """
    computed = scenario.get("price_status") == "computed" and scenario.get("price") is not None
    rate = scenario.get("rate")
    return {
        "payment": scenario.get("payment"),
        "rate": {**_pick(rate, "program_key", "apr"),
                 "term_months": rate.get("term_months") or None} if isinstance(rate, dict) else None,
        "price": scenario["price"] if computed else None,
        "price_status": scenario.get("price_status"),
        "rebates_applied": (scenario.get("applied") or []) if computed else [],
        "rebates_total": scenario.get("rebates") if computed else None,
    }
