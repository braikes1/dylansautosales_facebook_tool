# api/test_delete_account.py
# POST /auth/delete-account, with a fake database and a fake Stripe. Nothing
# here can reach the real ones: every Stripe call the code makes is replaced,
# and any other one fails the test.
# Run from repo root: python -m pytest api/test_delete_account.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import bcrypt
import jwt as pyjwt
import pytest
import requests
import stripe
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api import account, main

EMAIL = "pat@test.com"
OTHER = "sam@test.com"
PASSWORD = "correct horse 1"
HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
GONE = {"bug_reports": ["other"], "usage_ledger": ["other"], "usage_periods": ["other"]}


class FakeDB:
    """
    In-memory tables. It does NOT cascade: deleting the users row while other
    rows still point at it fails, so a forgotten table fails the tests.
    """

    def __init__(self, log):
        self.log = log
        self.fail_on = None  # (action, table)
        self.tables = {
            "users": [
                {"id": "u1", "email": EMAIL, "password_hash": HASH, "stripe_customer_id": "cus_new"},
                {"id": "u2", "email": OTHER, "password_hash": HASH, "stripe_customer_id": "cus_sam"},
            ],
            **{t: [{"id": "mine1", "user_id": "u1"}, {"id": "mine2", "user_id": "u1"},
                   {"id": "other", "user_id": "u2"}] for t in GONE},
        }
        self.pictures = ["u1/a.jpg", "u1/b.jpg", "u2/c.jpg"]
        self.storage = SimpleNamespace(from_=lambda name: FakeBucket(self, name))

    def table(self, name):
        return FakeQuery(self, name)

    def left(self):
        return {t: [r["id"] for r in self.tables[t]] for t in GONE}

    def users(self):
        return [u["id"] for u in self.tables["users"]]


class FakeBucket:
    def __init__(self, db, name):
        assert name == "bug-screenshots"
        self.db = db

    def _maybe_fail(self, action):
        if self.db.fail_on == (action, "pictures"):
            raise RuntimeError(f"storage is down for {EMAIL}")

    def list(self, folder, _options):
        self._maybe_fail("list")
        return [{"name": p.split("/")[1]} for p in self.db.pictures if p.startswith(folder + "/")]

    def remove(self, paths):
        self._maybe_fail("remove")
        self.db.log.append(("delete", "pictures"))
        self.db.pictures = [p for p in self.db.pictures if p not in paths]
        return [{"name": p} for p in paths]


class FakeQuery:
    def __init__(self, db, name):
        self.db, self.name, self.action, self.where = db, name, None, None

    def select(self, _cols):
        self.action = "select"
        return self

    def delete(self):
        self.action = "delete"
        return self

    def eq(self, col, value):
        self.where = (col, value)
        return self

    def execute(self):
        db, name = self.db, self.name
        assert self.action and self.where, "a query with no filter would touch every row"
        if db.fail_on == (self.action, name):
            raise RuntimeError(f"Key (email)=({EMAIL}) hash {HASH}")
        col, value = self.where
        hits = [r for r in db.tables[name] if r[col] == value]
        if self.action == "delete":
            if name == "users":
                ids = {r["id"] for r in hits}
                left = [t for t in GONE for r in db.tables[t] if r["user_id"] in ids]
                assert not left, f"users row deleted while rows were left in {left}"
            db.log.append(("delete", name))
            db.tables[name] = [r for r in db.tables[name] if r not in hits]
        return SimpleNamespace(data=deepcopy(hits))


class FakeStripe:
    """Real stripe-python objects (production's are not dicts), no network."""

    def __init__(self, log):
        self.log = log
        self.subs = {}      # sub id -> [customer id, status]
        self.sessions = []  # completed checkouts: (customer id, client_reference_id)
        self.fail = set()   # call names, customer ids or sub ids that raise
        self.errors = {}    # the same names -> the exact error to raise
        self.cancel_result = "canceled"

    def add(self, sub_id, customer, status="active", account_email=EMAIL):
        self.subs[sub_id] = [customer, status]
        self.sessions.append((customer, account_email))

    def _maybe_fail(self, what):
        if what in self.errors:
            raise self.errors[what]
        if what in self.fail:
            raise stripe.StripeError(f"stripe is down for {EMAIL}")

    @staticmethod
    def _list(rows):
        """`data` is only the first page (one row); the rest needs auto_paging_iter()."""
        every = stripe.ListObject.construct_from(
            {"object": "list", "data": rows, "has_more": False, "url": "/v1/x"}, "sk_test_fakekey")
        return SimpleNamespace(data=every.data[:1], auto_paging_iter=lambda: iter(every.data))

    def list_sessions(self, *, status, limit):
        self._maybe_fail("sessions")
        assert status == "complete"
        return self._list([{"id": f"cs_{i}", "object": "checkout.session", "customer": c,
                            "client_reference_id": ref} for i, (c, ref) in enumerate(self.sessions)])

    def list_subs(self, *, customer, status, limit):
        self._maybe_fail(customer)
        assert customer, "with no customer, Stripe lists everyone's subscriptions"
        assert status == "all", "Stripe's default leaves some states out"
        return self._list([{"id": s, "object": "subscription", "status": st}
                           for s, (c, st) in self.subs.items() if c == customer])

    def cancel(self, sub_id):
        self._maybe_fail(sub_id)
        self.log.append(("cancel", sub_id))
        self.subs[sub_id][1] = self.cancel_result
        return stripe.Subscription.construct_from(
            {"id": sub_id, "object": "subscription", "status": self.cancel_result}, "sk_test_fakekey")

    def live(self):
        return [s for s, (_, st) in self.subs.items() if st not in account.ENDED_STATUSES]


@pytest.fixture
def world(monkeypatch):
    log = []
    db, pay = FakeDB(log), FakeStripe(log)
    monkeypatch.setattr(main, "supabase", db)
    # Stripe calls that are not faked below would go out through requests.
    monkeypatch.setattr(requests.Session, "request",
                        lambda *a, **k: pytest.fail("real network call"))
    monkeypatch.setattr(stripe.Subscription, "list", pay.list_subs)
    monkeypatch.setattr(stripe.Subscription, "cancel", pay.cancel)
    monkeypatch.setattr(stripe.checkout.Session, "list", pay.list_sessions)
    account.limiter.reset()
    yield SimpleNamespace(db=db, pay=pay, log=log)
    account.limiter.reset()


def _token(email=EMAIL):
    return pyjwt.encode({"email": email, "tier": "standard", "exp": 4102444800}, main._JWT_SECRET, algorithm="HS256")


def _post(password=PASSWORD, email=EMAIL, **kwargs):
    kwargs.setdefault("headers", {"Authorization": f"Bearer {_token(email)}"})
    kwargs.setdefault("json", {"password": password})
    return TestClient(main.app).post("/auth/delete-account", **kwargs)


def _assert_untouched(world):
    assert world.log == []
    assert world.db.users() == ["u1", "u2"]
    assert all(rows == ["mine1", "mine2", "other"] for rows in world.db.left().values())
    assert world.db.pictures == ["u1/a.jpg", "u1/b.jpg", "u2/c.jpg"]


# ── success ──────────────────────────────────────────────────────────────────

def test_deletes_every_row_of_this_user_and_nobody_else(world):
    resp = _post()
    assert (resp.status_code, resp.json()) == (200, {"deleted": True})
    assert world.db.users() == ["u2"]
    assert world.db.left() == GONE
    assert world.db.pictures == ["u2/c.jpg"]


def test_cancels_every_subscription_before_the_first_delete(world):
    world.pay.add("sub_a", "cus_new")
    world.pay.add("sub_b", "cus_new", "past_due")
    assert _post().status_code == 200
    assert world.log == [("cancel", "sub_a"), ("cancel", "sub_b"),
                         ("delete", "bug_reports"), ("delete", "usage_ledger"),
                         ("delete", "usage_periods"), ("delete", "pictures"), ("delete", "users")]


@pytest.mark.parametrize("status", ["active", "trialing", "past_due", "unpaid", "paused", "incomplete"])
def test_cancels_every_state_that_can_still_charge(world, status):
    world.pay.add("sub_a", "cus_new", status)
    assert _post().status_code == 200
    assert ("cancel", "sub_a") in world.log


@pytest.mark.parametrize("status", ["canceled", "incomplete_expired"])
def test_ended_subscriptions_are_not_canceled_again(world, status):
    world.pay.add("sub_a", "cus_new", status)
    world.pay.fail.add("sub_a")
    assert _post().status_code == 200


def test_finds_subscriptions_on_older_stripe_customers(world):
    """Each checkout makes a new customer; the row only knows the last one."""
    world.pay.add("sub_sam", "cus_sam", account_email=OTHER)
    world.pay.add("sub_old", "cus_old")
    world.pay.add("sub_older", "cus_older")
    world.pay.add("sub_new", "cus_new")
    assert _post().status_code == 200
    assert world.pay.live() == ["sub_sam"], "all of Pat's, none of Sam's"


def test_finds_a_subscription_when_the_row_has_no_customer(world):
    world.db.tables["users"][0]["stripe_customer_id"] = None
    world.pay.add("sub_a", "cus_a")
    assert _post().status_code == 200
    assert world.pay.live() == []


def test_finds_a_subscription_that_has_no_checkout(world):
    """Made by hand in the Stripe dashboard on the customer we have on file."""
    world.pay.subs["sub_a"] = ["cus_new", "active"]
    assert _post().status_code == 200
    assert world.pay.live() == []


def test_a_checkout_with_no_customer_or_account_is_skipped(world):
    """Credit packs have no customer; a payment link has no client_reference_id."""
    world.pay.sessions += [(None, EMAIL), ("cus_link", None)]
    world.pay.subs["sub_link"] = ["cus_link", "active"]
    assert _post().status_code == 200
    assert world.pay.live() == ["sub_link"]


# ── refusals: nothing changes ────────────────────────────────────────────────

@pytest.mark.parametrize("password", ["wrong", "", PASSWORD + " ", "x" * 200])
def test_wrong_password_is_403_and_changes_nothing(world, password):
    world.pay.add("sub_a", "cus_new")
    resp = _post(password)
    assert (resp.status_code, resp.json()) == (403, {"detail": "Wrong password."})
    _assert_untouched(world)


@pytest.mark.parametrize("headers", [
    {}, {"Authorization": _token()}, {"Authorization": "Bearer nope"},
    {"Authorization": "Bearer " + pyjwt.encode({"email": EMAIL}, "x" * 40, algorithm="HS256")},
    {"Authorization": "Bearer " + pyjwt.encode({"tier": "standard", "exp": 4102444800}, main._JWT_SECRET, algorithm="HS256")},
])
def test_not_signed_in_is_401(world, headers):
    assert _post(headers=headers).status_code == 401
    _assert_untouched(world)


def test_account_that_no_longer_exists_is_401(world):
    assert _post().status_code == 200
    assert _post().status_code == 401


@pytest.mark.parametrize("body", [{}, {"password": None}, {"password": 5}])
def test_bad_body_is_422(world, body):
    assert _post(json=body).status_code == 422
    _assert_untouched(world)


def test_the_body_cannot_name_another_account(world):
    assert _post(json={"password": PASSWORD, "email": OTHER, "user_id": "u2"}).status_code == 200
    assert world.db.users() == ["u2"]


# ── failures ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("broken", ["sessions", "cus_new", "cus_old", "sub_a", "sub_b"])
def test_any_stripe_failure_deletes_nothing(world, broken):
    world.pay.add("sub_a", "cus_new")
    world.pay.add("sub_b", "cus_old")
    world.pay.fail.add(broken)
    resp = _post()
    assert resp.status_code == 502
    if not broken.startswith("sub_"):
        assert world.log == [], "a failed lookup must not leave some canceled"
    assert not [step for step in world.log if step[0] == "delete"]
    assert world.db.users() == ["u1", "u2"]

    world.pay.fail.clear()  # Stripe is back: the same request finishes the job
    assert _post().status_code == 200
    assert world.pay.live() == []
    assert world.db.users() == ["u2"]


def _invalid(param="customer", code="resource_missing"):
    return stripe.InvalidRequestError(f"No such customer: 'cus_x' ({EMAIL})", param, code=code)


@pytest.mark.parametrize("missing", [["cus_new"], ["cus_old"], ["cus_new", "cus_old"]])
def test_a_customer_stripe_does_not_know_has_no_subscriptions(world, missing, capfd):
    """The others found for this user are still canceled."""
    subs = {"cus_new": "sub_new", "cus_old": "sub_old", "cus_older": "sub_older"}
    for customer, sub in subs.items():
        world.pay.add(sub, customer)
    world.pay.errors = {c: _invalid() for c in missing}
    assert _post().status_code == 200
    canceled = {what for step, what in world.log if step == "cancel"}
    assert canceled == {s for c, s in subs.items() if c not in missing}
    assert world.db.users() == ["u2"]
    assert world.db.left() == GONE
    out = "".join(capfd.readouterr())
    assert all(c in out for c in missing)
    assert EMAIL not in out


def test_a_customer_that_goes_missing_between_pages_has_no_subscriptions(world, monkeypatch):
    def pages():
        raise _invalid()
        yield
    monkeypatch.setattr(stripe.Subscription, "list",
                        lambda **k: SimpleNamespace(auto_paging_iter=pages))
    assert _post().status_code == 200


@pytest.mark.parametrize("where,error", [
    ("cus_new", _invalid(param="subscription")),
    ("cus_new", _invalid(param=None)),
    ("cus_new", _invalid(code="parameter_invalid_empty")),
    ("cus_new", _invalid(code=None)),
    ("cus_new", stripe.AuthenticationError("bad key", code="resource_missing")),
    ("cus_new", stripe.PermissionError("no access")),
    ("cus_new", stripe.RateLimitError("slow down")),
    ("cus_new", stripe.APIConnectionError("no network")),
    ("sessions", _invalid()),
    ("sub_a", _invalid()),
    ("sub_a", _invalid(param="id")),
])
def test_every_other_stripe_error_still_deletes_nothing(world, where, error):
    """Next to a missing customer, too: that must not hide a real failure."""
    world.pay.add("sub_gone", "cus_gone")
    world.pay.add("sub_a", "cus_new")
    world.pay.errors = {"cus_gone": _invalid(), where: error}
    assert _post().status_code == 502
    _assert_untouched(world)


def test_never_asks_stripe_for_subscriptions_without_a_customer(world):
    for empty in (None, ""):
        with pytest.raises(ValueError):
            account._live_subscriptions(empty)


def test_a_cancel_may_end_as_expired(world):
    world.pay.add("sub_a", "cus_new", "incomplete")
    world.pay.cancel_result = "incomplete_expired"
    assert _post().status_code == 200


def test_a_cancel_that_does_not_cancel_is_a_failure(world):
    world.pay.add("sub_a", "cus_new")
    world.pay.cancel_result = "active"
    assert _post().status_code == 502
    assert world.db.users() == ["u1", "u2"]


@pytest.mark.parametrize("table", [*GONE, "users"])
def test_a_failed_delete_keeps_the_account_so_it_can_be_retried(world, table):
    world.db.fail_on = ("delete", table)
    assert _post().status_code == 503
    assert "u1" in world.db.users()

    world.db.fail_on = None
    assert _post().status_code == 200
    assert world.db.left() == GONE


@pytest.mark.parametrize("action", ["list", "remove"])
def test_failed_picture_delete_keeps_the_account_so_it_can_be_retried(world, action, capfd):
    world.db.fail_on = (action, "pictures")
    assert _post().status_code == 503
    assert "u1" in world.db.users()
    assert EMAIL not in "".join(capfd.readouterr())

    world.db.fail_on = None
    assert _post().status_code == 200
    assert world.db.users() == ["u2"]
    assert world.db.pictures == ["u2/c.jpg"]


@pytest.mark.parametrize("storage_fails", [False, True])
def test_a_picture_added_during_the_delete_is_removed_too(world, storage_fails, monkeypatch, capfd):
    real = FakeQuery.execute

    def execute(query):
        result = real(query)
        if (query.action, query.name) == ("delete", "users"):
            world.db.pictures.append("u1/late.jpg")
            world.db.fail_on = ("list", "pictures") if storage_fails else None
        return result

    monkeypatch.setattr(FakeQuery, "execute", execute)
    resp = _post()
    assert (resp.status_code, resp.json()) == (200, {"deleted": True})
    assert ("u1/late.jpg" in world.db.pictures) == storage_fails
    out = capfd.readouterr().out
    assert ("last screenshot check failed" in out) == storage_fails
    assert EMAIL not in out


def test_failed_lookup_is_503_and_changes_nothing(world):
    world.db.fail_on = ("select", "users")
    assert _post().status_code == 503
    _assert_untouched(world)


# ── rate limit ───────────────────────────────────────────────────────────────

def test_sixth_attempt_is_429_even_with_the_right_password(world):
    for _ in range(account.MAX_ATTEMPTS):
        assert _post("wrong").status_code == 403
    resp = _post()
    assert resp.status_code == 429
    assert 0 < int(resp.headers["Retry-After"]) <= account.WINDOW_SECONDS
    _assert_untouched(world)
    assert _post(email=OTHER).status_code == 200, "another user is not limited"


def test_limit_opens_again_when_the_window_has_passed():
    clock = [1000.0]
    limiter = account.AttemptLimiter(now=lambda: clock[0])
    for _ in range(account.MAX_ATTEMPTS):
        limiter.take("a")
        clock[0] += 60
    with pytest.raises(HTTPException) as refused:
        limiter.take("a")
    # Retry-After is honest: one second early is refused, on time is not.
    clock[0] += int(refused.value.headers["Retry-After"]) - 1.5
    with pytest.raises(HTTPException):
        limiter.take("a")
    clock[0] += 1.5
    limiter.take("a")


def test_limiter_forgets_users_whose_window_has_passed():
    clock = [0.0]
    limiter = account.AttemptLimiter(now=lambda: clock[0])
    limiter.take("a")
    clock[0] = account.WINDOW_SECONDS + 1
    limiter.take("b")
    assert list(limiter._tries) == ["b"]


# ── privacy and schema ───────────────────────────────────────────────────────

@pytest.mark.parametrize("setup", ["ok", "wrong", "stripe", "lookup", "delete"])
def test_no_password_or_email_in_logs_or_answers(world, setup, capfd, caplog):
    caplog.set_level("INFO", logger="api")
    world.pay.add("sub_a", "cus_new")
    if setup == "stripe":
        world.pay.fail.add("sub_a")
    if setup == "lookup":
        world.db.fail_on = ("select", "users")
    if setup == "delete":
        world.db.fail_on = ("delete", "users")
    resp = _post("hunter2-wrong" if setup == "wrong" else PASSWORD)
    out = capfd.readouterr()
    seen = out.out + out.err + caplog.text + resp.text
    for secret in (EMAIL, OTHER, PASSWORD, "hunter2-wrong", HASH):
        assert secret not in seen
    if setup != "wrong":
        assert "[account]" in out.out, "the step should be logged"


def test_every_table_in_the_sql_files_that_points_at_users_is_covered():
    found, table = set(), None
    for path in sorted((Path(__file__).parent / "sql").glob("*.sql")):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("--")[0]
            named = re.search(r"\b(?:CREATE|ALTER)\s+TABLE\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?(?:ONLY\s+)?"
                              r"(?:public\.)?\"?(\w+)", line, re.I)
            if named:
                table = named.group(1)
            if re.search(r"\bREFERENCES\s+(?:public\.)?\"?users\b", line, re.I):
                found.add(table)
    assert found == set(account.USER_TABLES)
