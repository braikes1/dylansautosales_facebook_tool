# api/test_scrub_metering.py
#
# Tests for the metered /fb/scrub_image flow (§5.2) and the period-mirroring
# webhook handlers. Supabase, Stripe and OpenAI are all mocked; the SQL side of
# metering is covered against a real Postgres in test_usage_concurrency.py.
#
# Run: python -m pytest api/test_scrub_metering.py -v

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
def _clean_env():
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)
    yield
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)


def _auth(email="user@test.com"):
    token = pyjwt.encode({"email": email, "tier": "standard", "exp": 4102444800},
                         os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _supabase(tier="standard", rpc_result=None, rpc_error=None):
    """Mock Supabase: the user SELECT plus the consume/refund RPCs."""
    sb = MagicMock()
    sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{
        "tier": tier,
        "current_period_start": "2026-08-01T00:00:00Z",
        "current_period_end": "2026-09-01T00:00:00Z",
        "billing_anchor_day": 1,
        "scrub_credits_balance": 0,
        "created_at": "2026-01-01T00:00:00Z",
    }]
    if rpc_error is not None:
        sb.rpc.side_effect = rpc_error
    else:
        sb.rpc.return_value.execute.return_value.data = rpc_result
    return sb


GRANTED = {"granted": True, "source": "allowance", "charged": 1,
           "allowance_limit": 100, "allowance_used": 1, "allowance_remaining": 99,
           "credits_balance": 0, "period_start": "2026-08-01T00:00:00+00:00",
           "period_end": "2026-09-01T00:00:00+00:00"}

BLOCKED = {"granted": False, "block_reason": "quota_exhausted", "source": None,
           "charged": 0, "allowance_limit": 100, "allowance_used": 100,
           "allowance_remaining": 0, "credits_balance": 0,
           "period_start": "2026-08-01T00:00:00+00:00",
           "period_end": "2026-09-01T00:00:00+00:00"}


def _vision(answer="YES"):
    resp = MagicMock()
    resp.choices = [MagicMock(message=MagicMock(content=answer))]
    return resp


def _edit_ok():
    resp = MagicMock()
    resp.data = [MagicMock(b64_json="ZmFrZQ==")]
    return resp


def _image_get():
    r = MagicMock()
    r.content = b"\xff\xd8\xff-fake-jpeg"
    r.headers = {"Content-Type": "image/jpeg"}
    r.raise_for_status = MagicMock()
    return r


def _post(client, sb, *, vision="YES", edit=_edit_ok, edit_error=None,
          get_error=None, body=None):
    reqs = MagicMock()
    if get_error:
        reqs.get.side_effect = get_error
    else:
        reqs.get.return_value = _image_get()

    oai = MagicMock()
    oai.chat.completions.create.return_value = _vision(vision)
    if edit_error:
        oai.images.edit.side_effect = edit_error
    else:
        oai.images.edit.return_value = edit()

    with patch("api.main.supabase", sb), \
         patch("api.main.requests", reqs), \
         patch("api.main.client", oai):
        return client.post("/fb/scrub_image",
                           json=body or {"image_url": "https://d.example/car.jpg"},
                           headers=_auth())


# ── tier gate ────────────────────────────────────────────────────────────────

class TestTierGate:

    def test_no_tier_is_rejected_before_any_openai_call(self):
        from api.main import app
        sb = _supabase(tier="no_tier")
        oai = MagicMock()
        with patch("api.main.supabase", sb), patch("api.main.client", oai):
            resp = TestClient(app).post("/fb/scrub_image",
                                        json={"image_url": "https://d/x.jpg"},
                                        headers=_auth())
        assert resp.status_code == 403
        oai.chat.completions.create.assert_not_called()
        sb.rpc.assert_not_called()

    def test_unknown_tier_is_rejected(self):
        from api.main import app
        sb = _supabase(tier="enterprise")
        with patch("api.main.supabase", sb), patch("api.main.client", MagicMock()):
            resp = TestClient(app).post("/fb/scrub_image",
                                        json={"image_url": "https://d/x.jpg"},
                                        headers=_auth())
        assert resp.status_code == 403

    def test_pro_tier_is_allowed(self):
        """Config-driven gate: Pro works the day it launches, no code change."""
        from api.main import app
        sb = _supabase(tier="pro", rpc_result=GRANTED)
        resp = _post(TestClient(app), sb)
        assert resp.status_code == 200
        assert resp.json()["status"] == "scrubbed"


# ── metering ─────────────────────────────────────────────────────────────────

class TestMetering:

    def test_successful_scrub_charges_and_reports_usage(self):
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        resp = _post(TestClient(app), sb)

        assert resp.status_code == 200
        data = resp.json()
        assert data["scrubbed"] is True
        assert data["status"] == "scrubbed"
        assert data["usage"]["charged"] == 1
        assert data["usage"]["allowance_remaining"] == 99

        called = [c[0][0] for c in sb.rpc.call_args_list]
        assert called == ["consume_units"], "should charge once, refund never"

    def test_consume_happens_before_any_openai_call(self):
        """A blocked request must cost nothing, so the meter runs first."""
        from api.main import app
        order = []
        sb = _supabase(rpc_result=GRANTED)
        sb.rpc.side_effect = lambda *a, **k: (
            order.append("consume"), MagicMock(execute=MagicMock(
                return_value=MagicMock(data=GRANTED))))[1]

        reqs = MagicMock()
        reqs.get.return_value = _image_get()
        oai = MagicMock()
        oai.chat.completions.create.side_effect = lambda *a, **k: (
            order.append("vision"), _vision("NO"))[1]

        with patch("api.main.supabase", sb), patch("api.main.requests", reqs), \
             patch("api.main.client", oai):
            TestClient(app).post("/fb/scrub_image",
                                 json={"image_url": "https://d/x.jpg"},
                                 headers=_auth())

        assert order == ["consume", "vision"]

    def test_no_watermark_keeps_the_charge(self):
        """§9.2: the vision call ran and was billed, so the unit is spent."""
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        resp = _post(TestClient(app), sb, vision="NO")

        data = resp.json()
        assert data["status"] == "no_watermark"
        assert data["scrubbed"] is False
        assert data["usage"]["charged"] == 1
        assert [c[0][0] for c in sb.rpc.call_args_list] == ["consume_units"]

    def test_hard_error_refunds_the_unit(self):
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        resp = _post(TestClient(app), sb, get_error=Exception("image fetch failed"))

        data = resp.json()
        assert data["status"] == "error"
        assert data["scrubbed"] is False
        assert data["usage"]["charged"] == 0
        assert data["usage"]["refunded"] is True
        assert data["usage"]["allowance_remaining"] == 100, "unit given back"

        fns = [c[0][0] for c in sb.rpc.call_args_list]
        assert fns == ["consume_units", "refund_units"]
        assert sb.rpc.call_args_list[1][0][1]["p_reason"] == "refund_error"

    def test_openai_edit_failure_also_refunds(self):
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        # both the fidelity attempt and the retry fail
        resp = _post(TestClient(app), sb, edit_error=Exception("model exploded"))

        assert resp.json()["status"] == "error"
        assert [c[0][0] for c in sb.rpc.call_args_list] == \
            ["consume_units", "refund_units"]

    def test_refund_uses_the_same_request_id_as_the_charge(self):
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        _post(TestClient(app), sb, get_error=Exception("boom"),
              body={"image_url": "https://d/x.jpg", "request_id": "client-key-1"})

        consume_args = sb.rpc.call_args_list[0][0][1]
        refund_args = sb.rpc.call_args_list[1][0][1]
        assert consume_args["p_request_id"] == "client-key-1"
        assert refund_args["p_request_id"] == "client-key-1"

    def test_server_mints_a_request_id_when_client_sends_none(self):
        """Without one, a refund could not be keyed to the charge."""
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        _post(TestClient(app), sb)
        rid = sb.rpc.call_args_list[0][0][1]["p_request_id"]
        assert rid and len(rid) >= 32

    def test_credits_are_spendable_for_a_subscriber(self):
        """Past the gate means an active subscription, so credits may be used."""
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        _post(TestClient(app), sb)
        assert sb.rpc.call_args_list[0][0][1]["p_allow_credits"] is True


class TestEnforcementModes:

    def test_shadow_mode_allows_an_exhausted_user_through(self, capsys):
        from api.main import app
        os.environ["USAGE_ENFORCEMENT_MODE"] = "shadow"
        sb = _supabase(rpc_result=BLOCKED)
        resp = _post(TestClient(app), sb)

        assert resp.status_code == 200, "shadow must never block"
        assert resp.json()["status"] == "scrubbed"
        assert "WOULD BLOCK" in capsys.readouterr().out

    def test_enforce_mode_returns_402_without_calling_openai(self):
        from api.main import app
        os.environ["USAGE_ENFORCEMENT_MODE"] = "enforce"
        sb = _supabase(rpc_result=BLOCKED)

        reqs, oai = MagicMock(), MagicMock()
        reqs.get.return_value = _image_get()
        with patch("api.main.supabase", sb), patch("api.main.requests", reqs), \
             patch("api.main.client", oai):
            resp = TestClient(app).post("/fb/scrub_image",
                                        json={"image_url": "https://d/x.jpg"},
                                        headers=_auth())

        assert resp.status_code == 402
        oai.chat.completions.create.assert_not_called()
        oai.images.edit.assert_not_called()

        detail = resp.json()["detail"]
        assert detail["code"] == "scrub_quota_exhausted"
        assert detail["allowance"]["remaining"] == 0
        assert detail["packs"], "clients need the packs to render an upsell"
        assert "stripe_price_id" not in json.dumps(detail)

    def test_off_mode_skips_the_meter_entirely(self):
        from api.main import app
        os.environ["USAGE_ENFORCEMENT_MODE"] = "off"
        sb = _supabase(rpc_result=GRANTED)
        resp = _post(TestClient(app), sb)

        assert resp.status_code == 200
        sb.rpc.assert_not_called()
        assert "usage" not in resp.json()


class TestMeterFailsOpen:

    def test_rpc_failure_still_scrubs(self, capsys):
        """
        The migration may not be applied yet. A missing consume_units must not
        turn every scrub into a 500.
        """
        from api.main import app
        sb = _supabase(rpc_error=Exception('function consume_units does not exist'))
        resp = _post(TestClient(app), sb)

        assert resp.status_code == 200
        assert resp.json()["status"] == "scrubbed"
        assert "usage" not in resp.json(), "no decision, so nothing to report"
        assert "meter unavailable" in capsys.readouterr().out

    def test_refund_failure_does_not_surface_to_the_client(self, capsys):
        from api.main import app
        sb = _supabase(rpc_result=GRANTED)
        calls = {"n": 0}

        def rpc(fn, params):
            calls["n"] += 1
            if fn == "refund_units":
                raise Exception("refund exploded")
            return MagicMock(execute=MagicMock(return_value=MagicMock(data=GRANTED)))

        sb.rpc.side_effect = rpc
        resp = _post(TestClient(app), sb, get_error=Exception("boom"))

        assert resp.status_code == 200
        assert resp.json()["status"] == "error"
        # charge stands, and it is loud
        assert resp.json()["usage"]["charged"] == 1
        assert "REFUND FAILED" in capsys.readouterr().out


# ── webhook period mirroring (§4) ────────────────────────────────────────────

class TestPeriodMirroring:

    def _sub(self, sub_id="sub_1", start=1754006400, end=1756684800,
             anchor=1754006400):
        return {"id": sub_id, "current_period_start": start,
                "current_period_end": end, "billing_cycle_anchor": anchor}

    def _fire(self, event, sb, sub=None):
        from api.main import app
        with patch("api.main.supabase", sb), \
             patch("api.main.stripe.Webhook.construct_event", return_value=event), \
             patch("api.main.stripe.Subscription.retrieve",
                   return_value=sub or self._sub()):
            return TestClient(app).post(
                "/billing/webhook", content=b"{}",
                headers={"stripe-signature": "t=1,v1=x",
                         "content-type": "application/json"})

    def _sb_with_customer(self, email="paid@test.com"):
        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
            {"email": email}]
        return sb

    def _written(self, sb):
        return [c[0][0] for c in sb.table.return_value.update.call_args_list]

    def test_invoice_paid_advances_the_window(self):
        sb = self._sb_with_customer()
        resp = self._fire({"type": "invoice.paid",
                           "data": {"object": {"customer": "cus_1",
                                               "subscription": "sub_1"}}}, sb)
        assert resp.status_code == 200
        written = self._written(sb)[0]
        assert written["current_period_start"].startswith("2025-08-01")
        assert written["stripe_subscription_id"] == "sub_1"
        assert written["billing_anchor_day"] == 1

    def test_subscription_updated_reanchors_without_a_retrieve(self):
        sb = self._sb_with_customer()
        sub = self._sub(start=1760000000, end=1762600000, anchor=1760000000)
        event = {"type": "customer.subscription.updated",
                 "data": {"object": dict(sub, customer="cus_1")}}
        from api.main import app
        with patch("api.main.supabase", sb), \
             patch("api.main.stripe.Webhook.construct_event", return_value=event), \
             patch("api.main.stripe.Subscription.retrieve") as retrieve:
            resp = TestClient(app).post(
                "/billing/webhook", content=b"{}",
                headers={"stripe-signature": "t=1,v1=x",
                         "content-type": "application/json"})
        assert resp.status_code == 200
        # The event object is already the subscription, so no extra API call.
        retrieve.assert_not_called()
        assert self._written(sb)[0]["stripe_subscription_id"] == "sub_1"

    def test_checkout_completed_seeds_the_window(self):
        sb = self._sb_with_customer()
        event = {"type": "checkout.session.completed",
                 "data": {"object": {"mode": "subscription",
                                     "client_reference_id": "paid@test.com",
                                     "customer": "cus_1",
                                     "subscription": "sub_1"}}}
        resp = self._fire(event, sb)
        assert resp.status_code == 200
        writes = self._written(sb)
        assert writes[0]["tier"] == "standard"
        assert "current_period_end" in writes[1]

    def test_window_read_from_subscription_items_when_top_level_absent(self):
        """Newer Stripe API versions moved the window onto the items."""
        sb = self._sb_with_customer()
        sub = {"id": "sub_2", "billing_cycle_anchor": 1754006400,
               "items": {"data": [{"current_period_start": 1754006400,
                                   "current_period_end": 1756684800}]}}
        resp = self._fire({"type": "invoice.paid",
                           "data": {"object": {"customer": "cus_1",
                                               "subscription": "sub_2"}}}, sb, sub=sub)
        assert resp.status_code == 200
        assert "current_period_end" in self._written(sb)[0]

    def test_mirror_failure_still_returns_200(self):
        """A 500 here would trigger a Stripe retry storm."""
        sb = self._sb_with_customer()
        sb.table.return_value.update.return_value.eq.return_value.execute.side_effect = \
            Exception("supabase down")
        resp = self._fire({"type": "invoice.paid",
                           "data": {"object": {"customer": "cus_1",
                                               "subscription": "sub_1"}}}, sb)
        assert resp.status_code == 200

    def test_unknown_customer_is_a_noop(self):
        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
        resp = self._fire({"type": "invoice.paid",
                           "data": {"object": {"customer": "cus_ghost",
                                               "subscription": "sub_1"}}}, sb)
        assert resp.status_code == 200
        sb.table.return_value.update.assert_not_called()

    def test_subscription_deleted_does_not_clear_credits(self):
        """§9.1: purchased credits are non-expiring and survive cancellation."""
        sb = self._sb_with_customer()
        event = {"type": "customer.subscription.deleted",
                 "data": {"object": {"customer": "cus_1"}}}
        resp = self._fire(event, sb)
        assert resp.status_code == 200
        for written in self._written(sb):
            assert "scrub_credits_balance" not in written
        assert self._written(sb)[0] == {"tier": "no_tier"}
