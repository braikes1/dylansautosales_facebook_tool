# api/test_webhook_signed.py
# SELL-6: /billing/webhook driven by REAL signed events through the REAL
# stripe.Webhook.construct_event — no patching of construct_event. The other
# webhook tests patch it to return plain dicts, which is exactly how the
# stripe-python 17 crash (event objects are not dicts) went unnoticed.
# Only Supabase and outgoing Stripe API calls are mocked.
# Run from repo root: python -m pytest api/test_webhook_signed.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import hashlib
import hmac
import json
import time
from unittest.mock import MagicMock, patch

import pytest
import stripe
from fastapi.testclient import TestClient

SECRET = "whsec_sell6_test_secret"

# 2025-08-01 → 2025-09-01 UTC, anchor day 1
P_START, P_END = 1754006400, 1756684800


def _sign(payload: bytes, secret: str = SECRET) -> str:
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload,
                   hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _event(etype: str, obj: dict, eid: str = "evt_sell6") -> bytes:
    return json.dumps({"id": eid, "object": "event", "type": etype,
                       "api_version": "2026-11-18.endive",
                       "data": {"object": obj}}).encode()


def _supabase(email="buyer@test.com"):
    sb = MagicMock()
    sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
        {"email": email}]
    sb.rpc.return_value.execute.return_value.data = {
        "granted": True, "units": 200, "credits_balance": 200}
    return sb


def _real_subscription(sub_id="sub_1"):
    """What stripe.Subscription.retrieve really returns on stripe 17: a
    StripeObject (not a dict), with the period on the items (new API shape)."""
    return stripe.Subscription.construct_from({
        "id": sub_id, "object": "subscription", "customer": "cus_1",
        "billing_cycle_anchor": P_START,
        "items": {"object": "list", "data": [{
            "id": "si_1", "object": "subscription_item",
            "current_period_start": P_START, "current_period_end": P_END}]},
    }, "sk_test_fakekey")


def _post(payload: bytes, sb, signature=None, secret=SECRET, sub=None):
    from api.main import app
    headers = {"content-type": "application/json",
               "stripe-signature": signature or _sign(payload)}
    with patch("api.main._STRIPE_WEBHOOK_SECRET", secret), \
         patch("api.main.supabase", sb), \
         patch("api.main.stripe.Subscription.retrieve",
               return_value=sub or _real_subscription()) as retrieve:
        resp = TestClient(app, raise_server_exceptions=False).post(
            "/billing/webhook", content=payload, headers=headers)
    return resp, retrieve


def _updates(sb):
    return [c[0][0] for c in sb.table.return_value.update.call_args_list]


class TestSignedWebhook:

    def test_running_stripe_is_the_pinned_one(self):
        """These tests prove the fix only against the production library.
        Skips (loudly) rather than fails, so a dev interpreter with another
        stripe does not add a standing failure to every run."""
        if stripe.VERSION != "17.1.0":
            pytest.skip(f"stripe {stripe.VERSION} installed, production pins "
                        f"17.1.0: these results do not prove the prod fix")

    def test_subscription_checkout_sets_standard_and_saves_customer(self):
        sb = _supabase()
        payload = _event("checkout.session.completed", {
            "id": "cs_1", "object": "checkout.session", "mode": "subscription",
            "client_reference_id": "buyer@test.com", "customer": "cus_1",
            "subscription": "sub_1", "metadata": {}})
        resp, retrieve = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        updates = _updates(sb)
        assert {"tier": "standard", "stripe_customer_id": "cus_1"} in updates
        # Window seeded from the real (non-dict) Subscription object.
        retrieve.assert_called_once_with("sub_1")
        window = [u for u in updates if "stripe_subscription_id" in u]
        assert window, updates
        assert window[0]["stripe_subscription_id"] == "sub_1"
        assert window[0]["current_period_start"].startswith("2025-08-01")
        assert window[0]["current_period_end"].startswith("2025-09-01")
        assert window[0]["billing_anchor_day"] == 1

    def test_credit_pack_grants_units_and_never_changes_tier(self):
        sb = _supabase()
        payload = _event("checkout.session.completed", {
            "id": "cs_2", "object": "checkout.session", "mode": "payment",
            "payment_status": "paid", "client_reference_id": "buyer@test.com",
            "customer": "cus_1",
            "metadata": {"kind": "credit_pack", "pack_id": "pack_medium",
                         "units": "200"}}, eid="evt_pack")
        resp, retrieve = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        assert not any("tier" in u for u in _updates(sb)), _updates(sb)
        retrieve.assert_not_called()
        fn, params = sb.rpc.call_args[0]
        assert fn == "grant_units"
        assert params["p_units"] == 200
        assert params["p_email"] == "buyer@test.com"
        assert params["p_stripe_event_id"] == "evt_pack"

    def test_renewal_new_api_shape_updates_period(self):
        """2025-03-31.basil+: invoice.subscription is gone; the id lives at
        invoice.parent.subscription_details.subscription."""
        sb = _supabase()
        payload = _event("invoice.paid", {
            "id": "in_1", "object": "invoice", "customer": "cus_1",
            "parent": {"type": "subscription_details",
                       "subscription_details": {"subscription": "sub_1"}}})
        resp, retrieve = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        retrieve.assert_called_once_with("sub_1")
        w = _updates(sb)[0]
        assert w["stripe_subscription_id"] == "sub_1"
        assert w["current_period_start"].startswith("2025-08-01")
        assert w["current_period_end"].startswith("2025-09-01")
        assert not any("tier" in u for u in _updates(sb))

    def test_renewal_legacy_api_shape_updates_period(self):
        sb = _supabase()
        payload = _event("invoice.paid", {
            "id": "in_2", "object": "invoice", "customer": "cus_1",
            "subscription": "sub_1"})
        resp, retrieve = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        retrieve.assert_called_once_with("sub_1")
        assert _updates(sb)[0]["current_period_end"].startswith("2025-09-01")

    def test_subscription_updated_mirrors_from_event_object(self):
        sb = _supabase()
        payload = _event("customer.subscription.updated", {
            "id": "sub_1", "object": "subscription", "customer": "cus_1",
            "billing_cycle_anchor": P_START,
            "items": {"object": "list", "data": [{
                "id": "si_1", "object": "subscription_item",
                "current_period_start": P_START, "current_period_end": P_END}]}})
        resp, retrieve = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        retrieve.assert_not_called()
        w = _updates(sb)[0]
        assert w["stripe_subscription_id"] == "sub_1"
        assert w["current_period_end"].startswith("2025-09-01")

    def test_cancel_sets_no_tier(self):
        sb = _supabase("paid@test.com")
        payload = _event("customer.subscription.deleted", {
            "id": "sub_1", "object": "subscription", "customer": "cus_1",
            "status": "canceled"})
        resp, _ = _post(payload, sb)

        assert resp.status_code == 200, resp.text
        assert _updates(sb) == [{"tier": "no_tier"}]
        sb.table.return_value.update.return_value.eq.assert_called_with(
            "email", "paid@test.com")

    def test_bad_signature_is_400_and_touches_nothing(self):
        sb = _supabase()
        payload = _event("checkout.session.completed", {
            "id": "cs_x", "object": "checkout.session", "mode": "subscription",
            "client_reference_id": "attacker@test.com", "customer": "cus_x"})
        resp, retrieve = _post(payload, sb,
                               signature=_sign(payload, "whsec_wrong"))

        assert resp.status_code == 400
        sb.table.assert_not_called()
        retrieve.assert_not_called()

    def test_tampered_body_is_400(self):
        sb = _supabase()
        good = _event("checkout.session.completed", {
            "id": "cs_y", "object": "checkout.session", "mode": "payment",
            "client_reference_id": "attacker@test.com"})
        evil = good.replace(b'"payment"', b'"subscription"')
        resp, _ = _post(evil, sb, signature=_sign(good))

        assert resp.status_code == 400
        sb.table.assert_not_called()

    def test_empty_secret_refuses_even_a_correctly_forged_event(self):
        """With no secret configured, an event HMAC'd with the empty key must
        not be accepted (stripe-python 15.x would accept it)."""
        sb = _supabase()
        payload = _event("checkout.session.completed", {
            "id": "cs_f", "object": "checkout.session", "mode": "subscription",
            "client_reference_id": "attacker@test.com", "customer": "cus_f"})
        resp, retrieve = _post(payload, sb, secret="",
                               signature=_sign(payload, ""))

        assert resp.status_code == 503
        sb.table.assert_not_called()
        retrieve.assert_not_called()

    def test_empty_secret_refuses_unsigned(self):
        sb = _supabase()
        payload = _event("invoice.paid", {"id": "in_f", "customer": "cus_1",
                                          "subscription": "sub_1"})
        from api.main import app
        with patch("api.main._STRIPE_WEBHOOK_SECRET", ""), \
             patch("api.main.supabase", sb):
            resp = TestClient(app, raise_server_exceptions=False).post(
                "/billing/webhook", content=payload,
                headers={"content-type": "application/json"})
        assert resp.status_code == 503
        sb.table.assert_not_called()
