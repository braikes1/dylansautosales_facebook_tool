# api/test_credits.py
#
# POST /billing/create-credit-checkout and the credit-pack grant path in the
# webhook. Supabase and Stripe mocked; grant_units itself is exercised against
# a real Postgres in test_usage_concurrency.py.
# GET /usage/status lives in test_usage_status.py.
#
# Run: python -m pytest api/test_credits.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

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
    """Route table() by name — /usage/status reads users AND usage_periods."""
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


# ── POST /billing/create-credit-checkout ─────────────────────────────────────

REAL_PACK = {"id": "pack_medium", "units": 200, "price_cents": 2900,
             "currency": "usd", "display_name": "200 scrubs",
             "stripe_price_id": "price_live_medium", "sort": 2}


class TestCreditCheckout:

    def _post(self, pack_id="pack_medium", pack=REAL_PACK):
        from api.main import app
        session = MagicMock()
        session.url = "https://checkout.stripe.com/pay/cs_test_credit"
        with patch("api.main.supabase", _supabase(_user())), \
             patch("api.main.usage_config.pack_by_id", return_value=pack), \
             patch("api.main.stripe.checkout.Session.create",
                   return_value=session) as create:
            resp = TestClient(app).post("/billing/create-credit-checkout",
                                        json={"pack_id": pack_id},
                                        headers=_auth())
        return resp, create

    def test_returns_a_checkout_url(self):
        resp, _ = self._post()
        assert resp.status_code == 200
        assert resp.json()["checkout_url"].startswith("https://checkout.stripe.com")

    def test_uses_one_time_payment_mode_not_subscription(self):
        """A subscription-mode session here would grant a tier, not credits."""
        _, create = self._post()
        kwargs = create.call_args[1]
        assert kwargs["mode"] == "payment"
        assert kwargs["line_items"][0]["price"] == "price_live_medium"

    def test_stamps_units_into_metadata_at_purchase_time(self):
        """
        So a later config change to pack size cannot retroactively alter what a
        completed purchase granted.
        """
        _, create = self._post()
        meta = create.call_args[1]["metadata"]
        assert meta == {"kind": "credit_pack", "pack_id": "pack_medium",
                        "units": "200"}
        assert create.call_args[1]["client_reference_id"] == "user@test.com"

    def test_unknown_pack_is_400(self):
        resp, create = self._post(pack_id="pack_nope", pack=None)
        assert resp.status_code == 400
        create.assert_not_called()

    def test_placeholder_price_is_rejected_legibly(self):
        """
        The shipped config still has placeholder price ids. Fail with something
        readable rather than letting Stripe reject an invented price.
        """
        placeholder = dict(REAL_PACK, stripe_price_id="price_PLACEHOLDER_MEDIUM")
        resp, create = self._post(pack=placeholder)
        assert resp.status_code == 503
        assert "not purchasable" in resp.json()["detail"].lower()
        create.assert_not_called()

    def test_default_shipped_config_is_not_yet_purchasable(self):
        """Guards against shipping a live purchase flow on placeholder prices."""
        from api.main import app
        with patch("api.main.supabase", _supabase(_user())), \
             patch("api.main.stripe.checkout.Session.create") as create:
            resp = TestClient(app).post("/billing/create-credit-checkout",
                                        json={"pack_id": "pack_small"},
                                        headers=_auth())
        assert resp.status_code == 503
        create.assert_not_called()

    def test_requires_a_jwt(self):
        from api.main import app
        assert TestClient(app).post("/billing/create-credit-checkout",
                                    json={"pack_id": "pack_small"}).status_code == 401


# ── webhook grant path ───────────────────────────────────────────────────────

class TestCreditGrantWebhook:

    def _fire(self, event, sb=None, grant_result=None, grant_error=None):
        from api.main import app
        sb = sb or MagicMock()
        if grant_error:
            sb.rpc.side_effect = grant_error
        else:
            sb.rpc.return_value.execute.return_value.data = \
                grant_result or {"granted": True, "units": 200,
                                 "credits_balance": 200}
        with patch("api.main.supabase", sb), \
             patch("api.main.stripe.Webhook.construct_event", return_value=event):
            resp = TestClient(app).post(
                "/billing/webhook", content=b"{}",
                headers={"stripe-signature": "t=1,v1=x",
                         "content-type": "application/json"})
        return resp, sb

    def _session(self, **over):
        base = {"id": "cs_1", "mode": "payment", "payment_status": "paid",
                "client_reference_id": "buyer@test.com", "customer": "cus_1",
                "metadata": {"kind": "credit_pack", "pack_id": "pack_medium",
                             "units": "200"}}
        base.update(over)
        return base

    def _event(self, session, etype="checkout.session.completed", eid="evt_1"):
        return {"id": eid, "type": etype, "data": {"object": session}}

    def test_paid_credit_pack_grants_units(self):
        resp, sb = self._fire(self._event(self._session()))
        assert resp.status_code == 200
        fn, params = sb.rpc.call_args[0]
        assert fn == "grant_units"
        assert params["p_email"] == "buyer@test.com"
        assert params["p_units"] == 200
        assert params["p_pack_id"] == "pack_medium"
        assert params["p_stripe_event_id"] == "evt_1", "idempotency key"

    def test_credit_pack_never_changes_tier(self):
        """The original bug, re-asserted now that this path does real work."""
        resp, sb = self._fire(self._event(self._session()))
        assert resp.status_code == 200
        sb.table.return_value.update.assert_not_called()

    def test_units_come_from_metadata_not_current_config(self):
        """A pack resized in config must not change a completed purchase."""
        session = self._session(metadata={"kind": "credit_pack",
                                          "pack_id": "pack_medium",
                                          "units": "999"})
        _, sb = self._fire(self._event(session))
        assert sb.rpc.call_args[0][1]["p_units"] == 999

    def test_units_fall_back_to_config_when_metadata_lacks_them(self):
        session = self._session(metadata={"kind": "credit_pack",
                                          "pack_id": "pack_small"})
        _, sb = self._fire(self._event(session))
        assert sb.rpc.call_args[0][1]["p_units"] == 50

    def test_unpaid_session_defers_the_grant(self):
        """Delayed payment methods complete the session before money arrives."""
        resp, sb = self._fire(self._event(self._session(payment_status="unpaid")))
        assert resp.status_code == 200
        sb.rpc.assert_not_called()

    def test_async_payment_succeeded_grants(self):
        event = self._event(self._session(),
                            etype="checkout.session.async_payment_succeeded",
                            eid="evt_async")
        resp, sb = self._fire(event)
        assert resp.status_code == 200
        assert sb.rpc.call_args[0][0] == "grant_units"
        assert sb.rpc.call_args[0][1]["p_stripe_event_id"] == "evt_async"

    def test_non_credit_pack_payment_is_ignored(self):
        session = self._session(metadata={"kind": "something_else"})
        resp, sb = self._fire(self._event(session))
        assert resp.status_code == 200
        sb.rpc.assert_not_called()

    def test_payment_with_no_metadata_is_ignored(self):
        session = self._session(metadata={})
        resp, sb = self._fire(self._event(session))
        assert resp.status_code == 200
        sb.rpc.assert_not_called()

    def test_missing_client_reference_id_does_not_crash(self):
        session = self._session(client_reference_id=None)
        resp, sb = self._fire(self._event(session))
        assert resp.status_code == 200
        sb.rpc.assert_not_called()

    def test_undeterminable_units_does_not_grant(self):
        session = self._session(metadata={"kind": "credit_pack",
                                          "pack_id": "pack_ghost"})
        resp, sb = self._fire(self._event(session))
        assert resp.status_code == 200
        sb.rpc.assert_not_called()

    def test_grant_failure_still_returns_200(self):
        """A 500 here would put Stripe into a retry storm."""
        resp, _ = self._fire(self._event(self._session()),
                             grant_error=Exception("supabase down"))
        assert resp.status_code == 200

    def test_already_granted_result_is_accepted_quietly(self):
        resp, _ = self._fire(self._event(self._session()),
                             grant_result={"granted": False,
                                           "block_reason": "already_granted"})
        assert resp.status_code == 200
