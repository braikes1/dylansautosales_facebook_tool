# api/usage.py
#
# Metering primitives for the scrub allowance + credits system
# (docs/DESIGN_scrub-usage-limits.md §4–§6).
#
# This module owns period math, the two RPC wrappers, and the client-facing
# payload shapes. It deliberately does NOT own the request flow — main.py wires
# these together at the endpoint (§5.2). Metering another endpoint later means
# calling consume() with a different feature key, not editing this file.
#
# All period arithmetic happens here in Python and is passed into the database
# as explicit arguments; the SQL holds no policy.

import calendar
import math
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

# api/ has no __init__.py (see CLAUDE.md), so this module is imported two ways:
# as `api.usage` from the repo root (how the tests import the app) and as a
# flat `usage` when running `uvicorn main:app` from inside api/. Support both.
try:  # pragma: no cover - import shim
    from . import usage_config
except ImportError:  # pragma: no cover - import shim
    import usage_config  # type: ignore


UTC = timezone.utc


# ── timestamp helpers ────────────────────────────────────────────────────────

def _parse_ts(value: Any) -> Optional[datetime]:
    """Accept datetime or ISO-8601 string (including a trailing 'Z')."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        raw = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _clamp_day(year: int, month: int, day: int) -> int:
    """Stripe's own rule: an anchor past the end of a short month lands on its last day."""
    return min(day, calendar.monthrange(year, month)[1])


def _shift_months(dt: datetime, months: int, anchor_day: int) -> datetime:
    """
    Move dt by whole months, re-deriving the day from the ORIGINAL anchor each
    time. Anchor 31 therefore gives Jan 31 → Feb 28 → Mar 31, not the Feb 28 →
    Mar 28 drift you get from clamping cumulatively.
    """
    total = (dt.month - 1) + months
    year = dt.year + total // 12
    month = total % 12 + 1
    return dt.replace(year=year, month=month,
                      day=_clamp_day(year, month, anchor_day))


# ── billing period (§4) ──────────────────────────────────────────────────────

def resolve_period(user: Dict[str, Any],
                   now: Optional[datetime] = None) -> Tuple[datetime, datetime]:
    """
    The window the current scrub counts against.

    Authoritative source is the Stripe subscription window mirrored onto the
    user row. When that is missing or stale — a missed webhook, or Render
    asleep through the renewal — fall back to rolling the anchor day forward.
    A missed webhook then degrades to a slightly-wrong reset date rather than
    an infinite allowance or a permanently blocked user.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)

    start = _parse_ts(user.get("current_period_start"))
    end = _parse_ts(user.get("current_period_end"))

    if start and end and start <= now < end:
        return start, end

    # Fallback. Prefer an explicit anchor, else the day the last known window
    # opened, else the day the account was created.
    created = _parse_ts(user.get("created_at"))
    base = start or created or now

    anchor_day = user.get("billing_anchor_day")
    if not isinstance(anchor_day, int) or not (1 <= anchor_day <= 31):
        anchor_day = base.day

    return _window_from_anchor(base, anchor_day, now)


def _window_from_anchor(base: datetime, anchor_day: int,
                        now: datetime) -> Tuple[datetime, datetime]:
    """Roll month by month from base until the window contains now."""
    cursor = base.replace(day=_clamp_day(base.year, base.month, anchor_day))

    # base may sit after now (clock skew, or an anchor later in this month).
    while cursor > now:
        cursor = _shift_months(cursor, -1, anchor_day)

    for _ in range(1200):  # ~100 years; a dormant account cannot spin forever
        nxt = _shift_months(cursor, 1, anchor_day)
        if nxt > now:
            return cursor, nxt
        cursor = nxt

    raise RuntimeError(f"could not resolve a billing window from {base!r}")


def days_until(period_end: datetime, now: Optional[datetime] = None) -> int:
    """
    Whole days until the allowance resets, pre-computed server-side so two
    client codebases don't do date math. Rounded up, so any time still left in
    the period reads as at least 1 day rather than 0.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)
    seconds = (period_end.astimezone(UTC) - now).total_seconds()
    return max(0, math.ceil(seconds / 86400))


# ── RPC wrappers (§5.1) ──────────────────────────────────────────────────────

def consume(client, email: str, *, units: int, allowance: int,
            period_start: datetime, period_end: datetime,
            allow_credits: bool, request_id: Optional[str] = None,
            feature: str = "scrub") -> Dict[str, Any]:
    """
    Atomically spend units. One round trip; the row lock inside consume_units
    is what makes the extension's concurrent scrub fan-out safe.
    """
    resp = client.rpc("consume_units", {
        "p_email": email,
        "p_feature": feature,
        "p_units": units,
        "p_allowance": allowance,
        "p_period_start": _iso(period_start),
        "p_period_end": _iso(period_end),
        "p_allow_credits": allow_credits,
        "p_request_id": request_id,
    }).execute()
    return resp.data or {}


def refund(client, email: str, *, request_id: str, reason: str,
           feature: str = "scrub") -> Dict[str, Any]:
    """Reverse one consume. Keyed by request_id so it cannot double-refund."""
    resp = client.rpc("refund_units", {
        "p_email": email,
        "p_feature": feature,
        "p_request_id": request_id,
        "p_reason": reason,
    }).execute()
    return resp.data or {}


def grant(client, email: str, *, units: int, pack_id: Optional[str],
          stripe_event_id: Optional[str], stripe_session_id: Optional[str],
          feature: str = "scrub") -> Dict[str, Any]:
    """
    Credit a completed one-time purchase. Idempotent on stripe_event_id, so a
    Stripe retry is a no-op rather than a second grant.
    """
    resp = client.rpc("grant_units", {
        "p_email": email,
        "p_feature": feature,
        "p_units": units,
        "p_pack_id": pack_id,
        "p_stripe_event_id": stripe_event_id,
        "p_stripe_session_id": stripe_session_id,
    }).execute()
    return resp.data or {}


# ── enforcement (§2) ─────────────────────────────────────────────────────────

def should_block(decision: Dict[str, Any], *, email: str,
                 feature: str = "scrub") -> bool:
    """
    Whether the caller must refuse the request.

    In 'shadow' the full check runs and the shortfall is logged, but the scrub
    proceeds — that is how real usage accumulates against candidate limits
    before any customer sees a 402.
    """
    if decision.get("granted"):
        return False

    mode = usage_config.enforcement_mode()
    if mode == "enforce":
        return True

    print(
        f"[usage] WOULD BLOCK email={email} feature={feature} "
        f"mode={mode} reason={decision.get('block_reason')} "
        f"allowance={decision.get('allowance_used')}/{decision.get('allowance_limit')} "
        f"credits={decision.get('credits_balance')}",
        flush=True,
    )
    return False


# ── client payloads (§6) ─────────────────────────────────────────────────────

def build_usage_block(decision: Dict[str, Any]) -> Dict[str, Any]:
    """
    The additive `usage` object on a 200. allowance_remaining on every response
    is what lets a client stop a batch early instead of firing requests that
    will 402.
    """
    return {
        "charged": decision.get("charged", 0),
        "source": decision.get("source"),
        "allowance_remaining": decision.get("allowance_remaining"),
        "allowance_limit": decision.get("allowance_limit"),
        "credits_balance": decision.get("credits_balance"),
        "period_end": decision.get("period_end"),
    }


def synthesize_decision(*, allowance: Optional[int], units_used: int,
                        credits_balance: int, period_start: datetime,
                        period_end: datetime) -> Dict[str, Any]:
    """
    A read-only snapshot in the same shape consume_units returns, so
    GET /usage/status and the 402 body share one builder — and therefore one
    parser on each client.
    """
    limit = allowance or 0
    remaining = max(limit - units_used, 0)
    return {
        "granted": remaining > 0 or credits_balance > 0,
        "source": None,
        "charged": 0,
        "allowance_limit": limit,
        "allowance_used": units_used,
        "allowance_remaining": remaining,
        "credits_balance": credits_balance,
        "period_start": _iso(period_start),
        "period_end": _iso(period_end),
    }


def status_code(*, entitled: bool, allowance_remaining: int,
                credits_balance: int) -> str:
    """The `code` clients branch on. Never branch on the message string."""
    if not entitled:
        return "scrub_requires_subscription"
    if allowance_remaining <= 0 and credits_balance <= 0:
        return "scrub_quota_exhausted"
    return "ok"


def build_block_payload(decision: Dict[str, Any], *,
                        feature: str = "scrub",
                        code: str = "scrub_quota_exhausted",
                        now: Optional[datetime] = None) -> Dict[str, Any]:
    """
    The 402 body (§6.2), also served by GET /usage/status when healthy so both
    clients parse one shape. `code` is the branch key — clients must never
    branch on the message string. Prices come straight from config, so a price
    change needs no client release.
    """
    limit = decision.get("allowance_limit") or 0
    used = decision.get("allowance_used") or 0
    period_end = _parse_ts(decision.get("period_end"))

    allowance = {
        "limit": limit,
        "used": used,
        "remaining": decision.get("allowance_remaining", max(limit - used, 0)),
        "period_start": decision.get("period_start"),
        "period_end": decision.get("period_end"),
    }
    if period_end:
        allowance["resets_in_days"] = days_until(period_end, now)

    return {
        "code": code,
        "message": _block_message(code, limit, allowance["remaining"],
                                  decision.get("credits_balance", 0)),
        "feature": feature,
        "cost_per_scrub": usage_config.cost_per_unit(feature),
        "allowance": allowance,
        "credits": {"balance": decision.get("credits_balance", 0)},
        "packs": usage_config.credit_packs_public(),
        "purchase_endpoint": "/billing/create-credit-checkout",
    }


def _block_message(code: str, limit: int, remaining: int, credits: int) -> str:
    if code == "scrub_requires_subscription":
        return "An active subscription is required to scrub photos."
    if code == "scrub_disabled":
        return "Photo scrubbing is temporarily unavailable."
    if code == "ok":
        if remaining and credits:
            return f"{remaining} scrubs left this period, plus {credits} credits."
        if credits:
            return f"{credits} scrub credits remaining."
        return f"{remaining} of {limit} scrubs left this period."
    return f"You've used all {limit} scrubs in your current plan period."
