# api/test_inhouse.py
#
# In-house accounts: paid access without a plan, limits still on, and the
# contact list nobody else can read. All contacts here are made up.
#
# Run: python -m pytest api/test_inhouse.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import json
from unittest.mock import MagicMock, patch

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from api import inhouse, main, source, usage_config

client = TestClient(main.app)

CONTACTS = {"insurance": [{"name": "Fake Agent", "phone": "555-0100"}],
            "wholesale": [{"name": "Fake Buyer", "phone": "555-0101"}, "plain text entry"]}
EMPTY = {"insurance": [], "wholesale": []}

# Every endpoint behind a paid-plan check.
PAID = [
    ("POST", "/fb/scrape_url", {"url": "https://dealer.example/car"}),
    ("POST", "/fb/extract_html", {"url": "https://dealer.example/car", "html": "<p>car</p>"}),
    ("POST", "/fb/scrub_image", {"image_url": "https://dealer.example/car.jpg"}),
    ("GET", "/source/search?make=toyota&zip=33331", None),
    ("GET", "/source/cars/abc123", None),
    ("GET", "/source/options", None),
    ("GET", "/source/suggest?q=toy", None),
    ("GET", "/source/cities?q=dav", None),
]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    usage_config.reset_cache()
    source.limiter.reset()
    monkeypatch.delenv("USAGE_ENFORCEMENT_MODE", raising=False)
    monkeypatch.delenv("VISOR_API_KEY", raising=False)
    monkeypatch.setenv("INHOUSE_CONTACTS_FILE", str(tmp_path / "contacts.json"))
    yield
    usage_config.reset_cache()
    source.limiter.reset()


@pytest.fixture
def contacts_file(tmp_path):
    path = tmp_path / "contacts.json"
    path.write_text(json.dumps(CONTACTS), encoding="utf-8")
    return path


def _auth(**claims):
    token = pyjwt.encode({"email": "user@test.com", "tier": "no_tier", "exp": 4102444800, **claims},
                         main._JWT_SECRET, algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _user(**over):
    return {"id": "11111111-1111-1111-1111-111111111111", "email": "user@test.com",
            "tier": "no_tier", "in_house": False, "scrub_credits_balance": 0,
            "current_period_start": None, "current_period_end": None,
            "billing_anchor_day": None, "created_at": "2026-01-01T00:00:00Z", **over}


class FakeDb:
    """Returns only the columns asked for, so a forgotten select shows up."""

    def __init__(self, user, rpc_result=None):
        self.user, self.rpcs, self.writes = user, [], []
        self._rpc_result = rpc_result

    def table(self, name):
        query = MagicMock()

        def select(columns):
            rows = []
            if name == "users" and self.user is not None:
                rows = [{c.strip(): self.user[c.strip()] for c in columns.split(",")}]
            chain = MagicMock()
            chain.eq.return_value = chain.order.return_value = chain.limit.return_value = chain
            chain.execute.return_value.data = rows
            return chain

        query.select.side_effect = select
        for verb in ("insert", "update", "upsert"):
            getattr(query, verb).side_effect = (
                lambda row, _verb=verb: self.writes.append((name, _verb, row)) or MagicMock())
        return query

    def rpc(self, name, args):
        self.rpcs.append((name, args))
        done = MagicMock()
        done.execute.return_value.data = self._rpc_result
        return done


def _call(db, method, path, body=None, headers=None):
    """One request with every paid third party faked."""
    with patch("api.main.supabase", db), patch("api.main.client", MagicMock()), \
         patch("api.main.requests", MagicMock()), patch("api.source.requests", MagicMock()):
        return TestClient(main.app, raise_server_exceptions=False).request(
            method, path, json=body, headers=headers or _auth())


# ── paid-plan checks ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path,body", PAID)
def test_in_house_passes_every_paid_check(method, path, body):
    resp = _call(FakeDb(_user(in_house=True)), method, path, body)
    assert resp.status_code not in (401, 402, 403)


@pytest.mark.parametrize("method,path,body", PAID)
def test_no_plan_and_not_in_house_is_still_403(method, path, body):
    # The token's own claims must not help.
    resp = _call(FakeDb(_user()), method, path, body, _auth(tier="standard", in_house=True))
    assert resp.status_code == 403


@pytest.mark.parametrize("value", [False, None, "true", 1])
def test_only_a_real_true_counts(value):
    assert inhouse.plan_allowance({"tier": "no_tier", "in_house": value}) is None


def test_plan_allowance():
    assert inhouse.plan_allowance({}) is None
    assert inhouse.plan_allowance({"tier": "standard"}) == 100
    assert inhouse.plan_allowance({"tier": "no_tier", "in_house": True}) == 100
    assert inhouse.plan_allowance({"tier": "pro", "in_house": True}) == 500


# ── limits still apply ───────────────────────────────────────────────────────

def test_in_house_scrubs_are_metered_and_blocked_at_the_limit(monkeypatch):
    monkeypatch.setenv("USAGE_ENFORCEMENT_MODE", "enforce")
    db = FakeDb(_user(in_house=True), rpc_result={
        "granted": False, "block_reason": "quota_exhausted", "allowance_limit": 100,
        "allowance_used": 100, "allowance_remaining": 0, "credits_balance": 0})
    resp = _call(db, "POST", "/fb/scrub_image", {"image_url": "https://dealer.example/car.jpg"})
    assert resp.status_code == 402
    assert [(name, args["p_allowance"]) for name, args in db.rpcs] == [("consume_units", 100)]


def test_in_house_hits_the_daily_search_limit(monkeypatch):
    monkeypatch.setenv("VISOR_API_KEY", "vis_fake")
    monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
    source.limiter.take("user@test.com")
    resp = _call(FakeDb(_user(in_house=True)), "GET", "/source/search?make=toyota&zip=33331")
    assert resp.status_code == 429
    assert resp.json()["detail"]["code"] == "source_user_limit"


# ── account status ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [True, False])
def test_verify_returns_in_house(value):
    resp = _call(FakeDb(_user(in_house=value)), "GET", "/auth/verify", headers=_auth(in_house=not value))
    assert resp.json() == {"email": "user@test.com", "tier": "no_tier", "in_house": value}


def test_usage_status_treats_in_house_as_entitled():
    body = _call(FakeDb(_user(in_house=True)), "GET", "/usage/status").json()
    assert (body["code"], body["allowance"]["limit"], body["tier"]) == ("ok", 100, "no_tier")
    body = _call(FakeDb(_user()), "GET", "/usage/status").json()
    assert body["code"] == "scrub_requires_subscription"


# ── nobody can set it from outside ───────────────────────────────────────────

def test_register_ignores_in_house():
    db = FakeDb(None)
    resp = _call(db, "POST", "/auth/register?in_house=true",
                 {"email": "new@test.com", "password": "pw", "in_house": True})
    assert resp.status_code == 200
    (table, verb, row), = db.writes
    assert (table, verb) == ("users", "insert")
    assert set(row) == {"email", "password_hash", "tier"}
    assert "in_house" not in pyjwt.decode(resp.json()["token"], main._JWT_SECRET, algorithms=["HS256"])


def test_no_endpoint_accepts_in_house():
    api = main.app.openapi()
    assert "in_house" not in json.dumps(api["components"]["schemas"])
    for path in api["paths"].values():
        for operation in path.values():
            assert "in_house" not in json.dumps(operation.get("parameters", []))


# ── contacts ─────────────────────────────────────────────────────────────────

def test_in_house_gets_the_contacts(contacts_file):
    resp = _call(FakeDb(_user(in_house=True)), "GET", "/inhouse/contacts")
    assert resp.status_code == 200
    assert resp.json() == CONTACTS
    assert resp.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("user", [
    _user(), _user(tier="standard"), _user(tier="pro"), _user(in_house=None), None])
def test_other_accounts_get_403_and_no_contacts(contacts_file, user):
    resp = _call(FakeDb(user), "GET", "/inhouse/contacts",
                 headers=_auth(tier="standard", in_house=True))
    assert resp.status_code == 403
    assert "555-01" not in resp.text


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
def test_contacts_need_a_valid_sign_in(contacts_file, headers):
    with patch("api.main.supabase", FakeDb(_user(in_house=True))):
        assert client.get("/inhouse/contacts", headers=headers).status_code == 401


def test_contacts_are_refused_when_the_account_cannot_be_read(contacts_file):
    db = MagicMock()
    db.table.side_effect = RuntimeError("down")
    resp = _call(db, "GET", "/inhouse/contacts")
    assert resp.status_code == 503
    assert "555-01" not in resp.text


def test_missing_file_is_empty_lists():
    resp = _call(FakeDb(_user(in_house=True)), "GET", "/inhouse/contacts")
    assert (resp.status_code, resp.json()) == (200, EMPTY)


def test_only_the_two_groups_are_returned(contacts_file):
    contacts_file.write_text(json.dumps({"insurance": ["a"], "notes": ["private"]}), encoding="utf-8")
    assert inhouse.contacts() == {"insurance": ["a"], "wholesale": []}


def test_file_saved_by_windows_notepad_is_read(contacts_file):
    contacts_file.write_text(json.dumps(CONTACTS), encoding="utf-8-sig")
    assert inhouse.contacts() == CONTACTS


@pytest.mark.parametrize("value", [None, "", "  "])
def test_default_path(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("INHOUSE_CONTACTS_FILE")
    else:
        monkeypatch.setenv("INHOUSE_CONTACTS_FILE", value)
    with patch("builtins.open", side_effect=FileNotFoundError) as opened:
        assert inhouse.contacts() == EMPTY
    assert opened.call_args.args[0] == "/etc/secrets/inhouse_contacts.json"


@pytest.mark.parametrize("raw", [
    b'{"insurance": ["Fake Agent 555-0100"',              # cut off
    b'{"insurance": "Fake Agent 555-0100"}',              # not a list
    b'["Fake Agent 555-0100"]',                           # not an object
    b'{"insurance": ["Fake Agent 555-0100 \xff"]}',       # not UTF-8
    b'{"insurance": ["Fake Agent 555-0100", NaN]}',       # not real JSON
    b'{"insurance": ["Fake Agent 555-0100 \\ud800"]}',    # half a character
    b'{"insurance": ["Fake Agent 555-0100", ' + b"[" * 100000,
], ids=["cut_off", "not_a_list", "not_an_object", "not_utf8", "nan", "half_character", "deep_nesting"])
def test_a_broken_file_is_503_and_never_logged(contacts_file, capfd, raw):
    contacts_file.write_bytes(raw)
    resp = _call(FakeDb(_user(in_house=True)), "GET", "/inhouse/contacts")
    assert resp.status_code == 503
    out, err = capfd.readouterr()
    assert "contacts file is not usable" in out
    assert "555-0100" not in resp.text + out + err


def test_contacts_are_not_logged_on_success(contacts_file, capfd, caplog):
    caplog.set_level(0)
    assert _call(FakeDb(_user(in_house=True)), "GET", "/inhouse/contacts").status_code == 200
    out, err = capfd.readouterr()
    assert "555-01" not in out + err + caplog.text
