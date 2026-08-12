# api/usage_config.py
#
# Single accessor for the usage-limit configuration
# (docs/DESIGN_scrub-usage-limits.md §2).
#
# Everything reads limits through get_config(). Swapping the JSON file for a
# Supabase `app_config` table later is a change inside _load() — no caller
# changes. The file is deliberate for now: the numbers aren't final, and a file
# gets reviewed in a PR and rolled back with a revert, which a production table
# row does not.

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

CONFIG_PATH = Path(__file__).parent / "config" / "usage_limits.json"

TTL_SECONDS = 60
VALID_MODES = ("off", "shadow", "enforce")

_lock = threading.Lock()
_cached: Optional[Dict[str, Any]] = None
_cached_at: float = 0.0


class UsageConfigError(RuntimeError):
    """Raised when the config file is missing, unparseable, or invalid."""


# ── validation ───────────────────────────────────────────────────────────────

def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise UsageConfigError(f"usage_limits.json: {msg}")


def _validate(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fail loudly at load time rather than mid-request. A typo'd allowance is a
    billing bug; better a 500 on the first call than silently metering wrong.
    """
    _require(isinstance(raw, dict), "top level must be an object")

    mode = raw.get("enforcement_mode")
    _require(mode in VALID_MODES,
             f"enforcement_mode must be one of {VALID_MODES}, got {mode!r}")

    features = raw.get("features")
    _require(isinstance(features, dict) and features, "features must be a non-empty object")

    for fname, feat in features.items():
        _require(isinstance(feat, dict), f"features.{fname} must be an object")

        cost = feat.get("cost_per_scrub")
        _require(isinstance(cost, int) and not isinstance(cost, bool) and cost > 0,
                 f"features.{fname}.cost_per_scrub must be a positive int, got {cost!r}")

        tiers = feat.get("tiers")
        _require(isinstance(tiers, dict) and tiers,
                 f"features.{fname}.tiers must be a non-empty object")
        # tier_allowance() resolves a tier by (tier or "").strip().lower(), so
        # normalize the keys the same way before checking reserved names —
        # otherwise a "  No_Tier " key slips past a bare `in` test.
        normalized = {str(t).strip().lower() for t in tiers}

        for tname, tier in tiers.items():
            allowance = (tier or {}).get("monthly_allowance")
            _require(isinstance(allowance, int) and not isinstance(allowance, bool)
                     and allowance >= 0,
                     f"features.{fname}.tiers.{tname}.monthly_allowance must be "
                     f"a non-negative int, got {allowance!r}")

        # There is no unsubscribed tier (§9.3). A key naming the
        # no-subscription state would mean an entitlement that product has said
        # does not exist, so reject it rather than silently honouring it.
        #
        # Both spellings are rejected: "no_tier" is the current value and
        # "free" is the legacy one it replaced. Keeping the legacy name barred
        # matters because the guard's whole job is to make the entitlement
        # undefinable — dropping the old string would quietly halve its
        # coverage, and tier_allowance() would happily honour a "free" key.
        for reserved in ("no_tier", "free"):
            _require(reserved not in normalized,
                     f"features.{fname}.tiers must not define a "
                     f"{reserved!r} tier — it means no active subscription "
                     f"and carries no allowance")

    packs = raw.get("credit_packs", [])
    _require(isinstance(packs, list), "credit_packs must be a list")
    seen = set()
    for i, pack in enumerate(packs):
        _require(isinstance(pack, dict), f"credit_packs[{i}] must be an object")
        for key in ("id", "units", "price_cents", "currency", "display_name", "stripe_price_id"):
            _require(key in pack, f"credit_packs[{i}] missing {key!r}")
        pid = pack["id"]
        _require(pid not in seen, f"duplicate credit pack id {pid!r}")
        seen.add(pid)
        _require(isinstance(pack["units"], int) and pack["units"] > 0,
                 f"credit_packs[{i}].units must be a positive int")
        _require(isinstance(pack["price_cents"], int) and pack["price_cents"] > 0,
                 f"credit_packs[{i}].price_cents must be a positive int")

    return raw


def _load() -> Dict[str, Any]:
    """The file→table seam. Everything else goes through get_config()."""
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise UsageConfigError(f"config file not found at {CONFIG_PATH}") from e
    except json.JSONDecodeError as e:
        raise UsageConfigError(f"config file is not valid JSON: {e}") from e
    return _validate(raw)


def get_config(force_reload: bool = False) -> Dict[str, Any]:
    """Cached config, refreshed every TTL_SECONDS."""
    global _cached, _cached_at
    with _lock:
        now = time.monotonic()
        if force_reload or _cached is None or (now - _cached_at) > TTL_SECONDS:
            _cached = _load()
            _cached_at = now
        return _cached


def reset_cache() -> None:
    """Drop the cache. For tests and for a future admin reload hook."""
    global _cached, _cached_at
    with _lock:
        _cached = None
        _cached_at = 0.0


# ── accessors ────────────────────────────────────────────────────────────────

def enforcement_mode() -> str:
    """
    'off' | 'shadow' | 'enforce'.

    USAGE_ENFORCEMENT_MODE overrides the file when set, so enforcement can be
    switched off during an incident without a redeploy. An unrecognised value
    is ignored in favour of the file rather than failing the request.
    """
    override = os.environ.get("USAGE_ENFORCEMENT_MODE", "").strip().lower()
    if override in VALID_MODES:
        return override
    return get_config()["enforcement_mode"]


def get_feature(feature: str = "scrub") -> Dict[str, Any]:
    features = get_config()["features"]
    if feature not in features:
        raise UsageConfigError(f"unknown feature {feature!r}")
    return features[feature]


def cost_per_unit(feature: str = "scrub") -> int:
    return get_feature(feature)["cost_per_scrub"]


def tier_allowance(tier: Optional[str], feature: str = "scrub") -> Optional[int]:
    """
    Monthly allowance for a tier, or None when the tier carries no entitlement
    at all.

    None and 0 mean different things and callers must not conflate them: None
    is "no active subscription, reject at the gate" (§9.3), 0 would be "entitled
    but out of allowance, may fall through to credits".
    """
    tiers = get_feature(feature).get("tiers", {})
    entry = tiers.get((tier or "").strip().lower())
    if entry is None:
        return None
    return entry["monthly_allowance"]


def credits_usable_without_subscription(feature: str = "scrub") -> bool:
    return bool(get_feature(feature).get("credits_usable_without_subscription", False))


def refund_on_hard_error(feature: str = "scrub") -> bool:
    return bool(get_feature(feature).get("refund_on_hard_error", True))


def refund_on_no_watermark(feature: str = "scrub") -> bool:
    return bool(get_feature(feature).get("refund_on_no_watermark", False))


# ── credit packs ─────────────────────────────────────────────────────────────

def _format_price(price_cents: int, currency: str) -> str:
    symbol = {"usd": "$", "cad": "$", "eur": "€", "gbp": "£"}.get(currency.lower(), "")
    body = f"{price_cents / 100:,.2f}"
    return f"{symbol}{body}" if symbol else f"{body} {currency.upper()}"


def credit_packs_public() -> List[Dict[str, Any]]:
    """
    Packs as sent to clients. stripe_price_id is deliberately withheld —
    clients send a pack_id and the server maps it. price_display is rendered
    here so the extension and a future Swift/Kotlin client cannot disagree on
    currency formatting.
    """
    packs = sorted(get_config().get("credit_packs", []),
                   key=lambda p: p.get("sort", 0))
    return [
        {
            "id": p["id"],
            "display_name": p["display_name"],
            "units": p["units"],
            "price_cents": p["price_cents"],
            "currency": p["currency"],
            "price_display": _format_price(p["price_cents"], p["currency"]),
        }
        for p in packs
    ]


def pack_by_id(pack_id: str) -> Optional[Dict[str, Any]]:
    """Full pack record including stripe_price_id. Server-side only."""
    for p in get_config().get("credit_packs", []):
        if p["id"] == pack_id:
            return p
    return None
