# api/test_usage_status.py
#
# GET /usage/status (§6.3). Returns the same body shape as the 402 block so
# both clients parse one shape with one component.
#
# Run: python -m pytest api/test_usage_status.py -v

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

from api import usage_config


@pytest.fixture(autouse=True)
def _clean():
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)
    yield
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)


def _auth(email="user@test.com"):
    token = pyjwt.encode({"email": email, "tier": "standard", "exp": 4102444800},
                         os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _user(tier="standard", credits=0):
    return {
        "id": "11111111-1111-1111-1111-111111111111",
        "tier": tier,
        "current_period_start": "2026-08-01T00:00:00Z",
        "current_period_end": "2026-09-01T00:00:00Z",
        "billing_anchor_day": 1,
        "scrub_credits_balance": credits,
        "created_at": "2026-01-01T00:00:00Z",
    }


def _supabase(user_row=None, period_row=None):
    """Route table() by name — the endpoint reads users AND usage_periods."""
    users = MagicMock()
    users.select.return_value.eq.return_value.execute.return_value.data = \
        [user_row] if user_row else []

    periods = MagicMock()
    (periods.select.return_value.eq.return_value.eq.return_value
     .order.return_value.limit.return_value.execute.return_value.data) = \
        [period_row] if period_row else []

    sb = MagicMock()
    sb.table.side_effect = lambda name: {"users": users,
                                         "usage_periods": periods}[name]
    return sb


def _get_status(sb, email="user@test.com"):
    from api.main import app
    with patch("api.main.supabase", sb):
        return TestClient(app).get("/usage/status", headers=_auth(email))


class TestUsageStatus:

    def test_healthy_subscriber_reports_ok_and_remaining(self):
        sb = _supabase(_user(), {"period_start": "2026-08-01T00:00:00+00:00",
                                 "units_used": 58})
        resp = _get_status(sb)

        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == "ok"
        assert body["allowance"]["limit"] == 100
        assert body["allowance"]["used"] == 58
        assert body["allowance"]["remaining"] == 42
        assert body["tier"] == "standard"
        assert body["enforcement_mode"] == "shadow"

    def test_shape_matches_the_402_block_contract(self):
        """One shape, one parser, two call sites (§6.3)."""
        sb = _supabase(_user())
        body = _get_status(sb).json()
        for key in ("code", "message", "feature", "cost_per_scrub",
                    "allowance", "credits", "packs", "purchase_endpoint"):
            assert key in body, f"missing {key}"
        assert body["purchase_endpoint"] == "/billing/create-credit-checkout"

    def test_exhausted_allowance_reports_quota_exhausted(self):
        sb = _supabase(_user(), {"period_start": "2026-08-01T00:00:00+00:00",
                                 "units_used": 100})
        body = _get_status(sb).json()
        assert body["code"] == "scrub_quota_exhausted"
        assert body["allowance"]["remaining"] == 0

    def test_exhausted_allowance_with_credits_is_still_ok(self):
        sb = _supabase(_user(credits=25),
                       {"period_start": "2026-08-01T00:00:00+00:00",
                        "units_used": 100})
        body = _get_status(sb).json()
        assert body["code"] == "ok", "credits can still cover a scrub"
        assert body["credits"]["balance"] == 25

    def test_unsubscribed_user_is_not_403_and_still_sees_credits(self):
        """
        The UI has to explain why a paid-for balance is unreachable, so this
        returns the coded shape rather than an error.
        """
        sb = _supabase(_user(tier="no_tier", credits=40))
        resp = _get_status(sb)

        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == "scrub_requires_subscription"
        assert body["credits"]["balance"] == 40, "retained, just unreachable"
        assert body["allowance"]["limit"] == 0

    def test_no_period_row_yet_means_nothing_used(self):
        sb = _supabase(_user(), period_row=None)
        body = _get_status(sb).json()
        assert body["allowance"]["used"] == 0
        assert body["allowance"]["remaining"] == 100

    def test_stale_period_row_does_not_count_against_the_new_window(self):
        """Last month's usage must not eat this month's allowance."""
        sb = _supabase(_user(), {"period_start": "2026-07-01T00:00:00+00:00",
                                 "units_used": 100})
        body = _get_status(sb).json()
        assert body["allowance"]["used"] == 0
        assert body["allowance"]["remaining"] == 100

    def test_usage_periods_read_failure_degrades_to_zero(self):
        users = MagicMock()
        users.select.return_value.eq.return_value.execute.return_value.data = [_user()]
        broken = MagicMock()
        broken.select.side_effect = Exception("relation missing")
        sb = MagicMock()
        sb.table.side_effect = lambda n: {"users": users, "usage_periods": broken}[n]

        resp = _get_status(sb)
        assert resp.status_code == 200
        assert resp.json()["allowance"]["used"] == 0

    def test_packs_are_offered_without_price_ids(self):
        sb = _supabase(_user())
        body = _get_status(sb).json()
        assert [p["id"] for p in body["packs"]] == \
            ["pack_small", "pack_medium", "pack_large"]
        assert "stripe_price_id" not in json.dumps(body)

    def test_unknown_user_is_404(self):
        assert _get_status(_supabase(None)).status_code == 404

    def test_requires_a_jwt(self):
        from api.main import app
        with patch("api.main.supabase", _supabase(_user())):
            assert TestClient(app).get("/usage/status").status_code == 401
