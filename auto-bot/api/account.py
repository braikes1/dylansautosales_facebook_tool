# api/account.py
#
# Account deletion (POST /auth/delete-account): check the password, cancel the
# user's Stripe subscriptions, then delete their rows and bug screenshots.
#
# Never log a password, an email or a third-party error message here: Stripe
# and Postgres errors can quote the email. Log ids and exception types only.

import math
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional

import bcrypt
import stripe
from fastapi import HTTPException

# Loaded two ways, like main.py.
try:  # pragma: no cover - import shim
    from . import screenshots
except ImportError:  # pragma: no cover - import shim
    import screenshots  # type: ignore

# Every table with a foreign key to users.id, read from the live database on
# 2026-12-23. All three cascade there, but the rows are deleted by name so this
# does not depend on it. A new table with user data must be added here;
# test_delete_account.py fails if a file in api/sql/ adds one that is not.
USER_TABLES = ("bug_reports", "usage_ledger", "usage_periods")

# Subscriptions in these states are over: nothing to cancel, no more charges.
# Every other state (active, trialing, past_due, unpaid, paused, incomplete)
# can still charge the card.
ENDED_STATUSES = ("canceled", "incomplete_expired")

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60


class AttemptLimiter:
    """
    At most MAX_ATTEMPTS tries per user in any WINDOW_SECONDS.

    In memory, like the limits in source.py: a restart clears it and each
    server process keeps its own counts.
    """

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self._lock = threading.Lock()
        self._tries: Dict[str, Deque[float]] = {}

    def take(self, user: str) -> None:
        """Count one try, or raise 429. A refused try is not counted."""
        with self._lock:
            now = self._now()
            # Newest try last, so a user whose last try is old has no live ones.
            for key in [k for k, t in self._tries.items() if t[-1] <= now - WINDOW_SECONDS]:
                del self._tries[key]
            tries = self._tries.setdefault(user, deque())
            while tries and tries[0] <= now - WINDOW_SECONDS:
                tries.popleft()
            if len(tries) >= MAX_ATTEMPTS:
                wait = math.ceil(tries[0] + WINDOW_SECONDS - now)
                raise HTTPException(status_code=429,
                                    detail="Too many attempts. Try again later.",
                                    headers={"Retry-After": str(wait)})
            tries.append(now)

    def reset(self) -> None:
        """For tests."""
        with self._lock:
            self._tries.clear()


limiter = AttemptLimiter()


def _password_matches(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:  # bcrypt 5 raises above 72 bytes instead of cutting
        return False


def _stripe_customers(email: str, stored_customer_id: Optional[str]) -> List[str]:
    """
    Every Stripe customer that belongs to this account.

    Each checkout makes a new customer and users.stripe_customer_id only keeps
    the last one. The others come from our checkout sessions, which carry the
    account in client_reference_id. Not looked up by email: a customer can
    change their billing email, which would hide theirs or match someone else.

    Reads all completed checkouts, one Stripe call per 100.
    """
    sessions = stripe.checkout.Session.list(status="complete", limit=100)
    ours = [s.customer for s in sessions.auto_paging_iter()
            if getattr(s, "client_reference_id", None) == email]
    return list(dict.fromkeys(c for c in [stored_customer_id, *ours] if c))


def is_missing_customer(error: Exception) -> bool:
    """
    True only if Stripe says the customer itself does not exist.

    `param` matters: a missing subscription or price is resource_missing too.
    """
    return (isinstance(error, stripe.InvalidRequestError)
            and error.code == "resource_missing" and error.param == "customer")


def _live_subscriptions(customer_id: str) -> List[str]:
    if not customer_id:  # Stripe would list every customer's subscriptions
        raise ValueError("no customer id")
    try:
        subs = stripe.Subscription.list(customer=customer_id, status="all", limit=100)
        return [s.id for s in subs.auto_paging_iter() if s.status not in ENDED_STATUSES]
    except stripe.InvalidRequestError as e:
        if not is_missing_customer(e):
            raise
        print(f"[account] stripe customer {customer_id} does not exist, "
              "counted as no subscriptions", flush=True)
        return []


def _cancel_subscriptions(user: dict, email: str) -> None:
    """Cancel all of them now, or raise 502."""
    try:
        # Find them all before canceling any, so a failed lookup changes nothing.
        customers = _stripe_customers(email, user.get("stripe_customer_id"))
        live = [sub_id for c in customers for sub_id in _live_subscriptions(c)]
        for sub_id in live:
            if stripe.Subscription.cancel(sub_id).status not in ENDED_STATUSES:
                raise RuntimeError("not canceled")
            print(f"[account] canceled {sub_id} for user {user['id']}", flush=True)
    except Exception as e:
        print(f"[account] cancel failed for user {user['id']}, nothing deleted: "
              f"{type(e).__name__}", flush=True)
        raise HTTPException(
            status_code=502,
            detail="Could not cancel your subscription, so your account was not deleted. "
                   "Try again in a moment.")


def _delete_rows(supabase, user_id: str) -> None:
    """
    The user row goes last. These are separate requests, not one transaction,
    so if one fails the user can still sign in and try again.
    """
    try:
        for table in USER_TABLES:
            supabase.table(table).delete().eq("user_id", user_id).execute()
        screenshots.delete_all(supabase, user_id)
        supabase.table("users").delete().eq("id", user_id).execute()
    except Exception as e:
        print(f"[account] delete failed for user {user_id}: {type(e).__name__}", flush=True)
        raise HTTPException(status_code=503,
                            detail="Could not finish deleting your account. Try again in a moment.")


def _delete_late_screenshots(supabase, user_id: str) -> None:
    """
    A bug report sent during the delete can add a picture after the first pass.
    With the users row gone a later report is not saved, and POST /bugs removes
    its picture. Never raises: the account is already deleted, so the user could
    not retry.
    """
    try:
        screenshots.delete_all(supabase, user_id)
    except Exception as e:
        print(f"[account] last screenshot check failed for user {user_id}: "
              f"{type(e).__name__}", flush=True)


def delete_account(supabase, email: str, password: str) -> None:
    """`email` must come from a verified JWT. Raises HTTPException on any failure."""
    if not email:
        raise HTTPException(status_code=401, detail="User not found.")
    limiter.take(email)

    try:
        result = (supabase.table("users").select("id, password_hash, stripe_customer_id")
                  .eq("email", email).execute())
    except Exception as e:
        print(f"[account] user lookup failed: {type(e).__name__}", flush=True)
        raise HTTPException(status_code=503,
                            detail="Could not check your account. Try again in a moment.")
    if not result.data:
        raise HTTPException(status_code=401, detail="User not found.")
    user = result.data[0]

    if not _password_matches(password, user["password_hash"]):
        raise HTTPException(status_code=403, detail="Wrong password.")

    _cancel_subscriptions(user, email)
    _delete_rows(supabase, user["id"])
    _delete_late_screenshots(supabase, user["id"])
    print(f"[account] deleted user {user['id']}", flush=True)
