# api/test_usage.py
#
# Unit tests for the config loader and the period math. No database and no
# network: consume/refund are thin RPC wrappers verified against a real
# Postgres in test_usage_concurrency.py, so what needs covering here is the
# arithmetic and the client-facing payload shapes.
#
# Run: python -m pytest api/test_usage.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from api import usage, usage_config

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _clean_config_cache():
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)
    yield
    usage_config.reset_cache()
    os.environ.pop("USAGE_ENFORCEMENT_MODE", None)


def _dt(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


# ── config ───────────────────────────────────────────────────────────────────

class TestConfig:

    def test_ships_in_shadow_mode(self):
        assert usage_config.get_config()["enforcement_mode"] == "shadow"
        assert usage_config.enforcement_mode() == "shadow"

    def test_env_var_overrides_enforcement_mode(self):
        os.environ["USAGE_ENFORCEMENT_MODE"] = "off"
        assert usage_config.enforcement_mode() == "off"

    def test_garbage_env_override_is_ignored(self):
        os.environ["USAGE_ENFORCEMENT_MODE"] = "banana"
        assert usage_config.enforcement_mode() == "shadow"

    def test_known_tiers_have_allowances(self):
        assert usage_config.tier_allowance("standard") == 100
        assert usage_config.tier_allowance("pro") == 500

    def test_unknown_tier_returns_none_not_zero(self):
        """
        None means 'no entitlement, reject at the gate' (§9.3); 0 would mean
        'entitled but out of allowance, may fall through to credits'. Conflating
        them would hand a cancelled account a credit-spending path.
        """
        assert usage_config.tier_allowance("no_tier") is None
        assert usage_config.tier_allowance("free") is None   # legacy spelling
        assert usage_config.tier_allowance("") is None
        assert usage_config.tier_allowance(None) is None
        assert usage_config.tier_allowance("enterprise") is None

    def test_tier_lookup_is_case_insensitive(self):
        assert usage_config.tier_allowance("STANDARD") == 100

    def test_settled_decisions_are_reflected(self):
        assert usage_config.credits_usable_without_subscription() is False
        assert usage_config.refund_on_no_watermark() is False
        assert usage_config.refund_on_hard_error() is True

    def test_packs_never_leak_stripe_price_id(self):
        packs = usage_config.credit_packs_public()
        assert packs, "expected configured packs"
        for p in packs:
            assert "stripe_price_id" not in p
        # server-side lookup still has it
        assert usage_config.pack_by_id("pack_small")["stripe_price_id"]

    def test_packs_are_sorted_and_price_formatted(self):
        packs = usage_config.credit_packs_public()
        assert [p["id"] for p in packs] == ["pack_small", "pack_medium", "pack_large"]
        assert packs[0]["price_display"] == "$9.00"
        assert packs[1]["price_display"] == "$29.00"

    def test_unknown_pack_id_is_none(self):
        assert usage_config.pack_by_id("pack_nope") is None


class TestConfigValidation:

    def _load(self, payload, tmp_path):
        path = tmp_path / "usage_limits.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with patch.object(usage_config, "CONFIG_PATH", path):
            usage_config.reset_cache()
            return usage_config.get_config(force_reload=True)

    def _base(self):
        return {
            "version": 1,
            "enforcement_mode": "shadow",
            "features": {"scrub": {
                "cost_per_scrub": 1,
                "tiers": {"standard": {"monthly_allowance": 10}},
            }},
            "credit_packs": [],
        }

    def test_valid_config_loads(self, tmp_path):
        assert self._load(self._base(), tmp_path)["version"] == 1

    def test_rejects_bad_enforcement_mode(self, tmp_path):
        cfg = self._base()
        cfg["enforcement_mode"] = "enforce_maybe"
        with pytest.raises(usage_config.UsageConfigError, match="enforcement_mode"):
            self._load(cfg, tmp_path)

    def test_rejects_a_no_tier_entitlement(self, tmp_path):
        """Product decision §9.3: a 'no_tier' entitlement must not be definable."""
        cfg = self._base()
        cfg["features"]["scrub"]["tiers"]["no_tier"] = {"monthly_allowance": 5}
        with pytest.raises(usage_config.UsageConfigError, match="no_tier"):
            self._load(cfg, tmp_path)

    def test_rejects_the_legacy_free_tier(self, tmp_path):
        """
        'free' was renamed to 'no_tier', but the guard must keep rejecting the
        old spelling. tier_allowance() would honour a 'free' key if the
        validator let one through, which is exactly the entitlement §9.3 says
        cannot exist — renaming the guard instead of widening it would have
        silently halved its coverage.
        """
        cfg = self._base()
        cfg["features"]["scrub"]["tiers"]["free"] = {"monthly_allowance": 5}
        with pytest.raises(usage_config.UsageConfigError, match="free"):
            self._load(cfg, tmp_path)

    def test_reserved_tier_check_is_case_and_space_insensitive(self, tmp_path):
        """
        The check normalizes keys the way tier_allowance() resolves them, so a
        cosmetically different spelling cannot smuggle the entitlement in.
        """
        cfg = self._base()
        cfg["features"]["scrub"]["tiers"][" No_Tier "] = {"monthly_allowance": 5}
        with pytest.raises(usage_config.UsageConfigError, match="no_tier"):
            self._load(cfg, tmp_path)

    def test_rejects_non_positive_cost(self, tmp_path):
        cfg = self._base()
        cfg["features"]["scrub"]["cost_per_scrub"] = 0
        with pytest.raises(usage_config.UsageConfigError, match="cost_per_scrub"):
            self._load(cfg, tmp_path)

    def test_rejects_duplicate_pack_ids(self, tmp_path):
        cfg = self._base()
        pack = {"id": "dup", "units": 1, "price_cents": 100, "currency": "usd",
                "display_name": "x", "stripe_price_id": "price_x"}
        cfg["credit_packs"] = [pack, dict(pack)]
        with pytest.raises(usage_config.UsageConfigError, match="duplicate"):
            self._load(cfg, tmp_path)

    def test_rejects_boolean_masquerading_as_allowance(self, tmp_path):
        """bool is an int subclass in Python; True must not pass as an allowance."""
        cfg = self._base()
        cfg["features"]["scrub"]["tiers"]["standard"]["monthly_allowance"] = True
        with pytest.raises(usage_config.UsageConfigError, match="monthly_allowance"):
            self._load(cfg, tmp_path)


# ── period math (§4) ─────────────────────────────────────────────────────────

class TestResolvePeriod:

    def test_uses_mirrored_stripe_window_when_current(self):
        user = {
            "current_period_start": "2026-07-23T14:05:00Z",
            "current_period_end": "2026-08-23T14:05:00Z",
        }
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 1))
        assert start == _dt(2026, 7, 23, 14, 5)
        assert end == _dt(2026, 8, 23, 14, 5)

    def test_rolls_forward_when_mirrored_window_is_stale(self):
        """A missed invoice.paid must not freeze the user in an expired period."""
        user = {
            "current_period_start": "2026-05-23T14:05:00Z",
            "current_period_end": "2026-06-23T14:05:00Z",
            "billing_anchor_day": 23,
        }
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 25))
        assert start == _dt(2026, 8, 23, 14, 5)
        assert end == _dt(2026, 9, 23, 14, 5)

    def test_falls_back_to_created_at_when_no_window(self):
        user = {"created_at": "2026-03-09T08:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 15))
        assert start == _dt(2026, 8, 9, 8, 0)
        assert end == _dt(2026, 9, 9, 8, 0)

    def test_anchor_31_clamps_into_february(self):
        """Stripe's rule: a 31st anchor lands on the last day of a short month."""
        user = {"billing_anchor_day": 31, "created_at": "2026-01-31T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 2, 10))
        assert start == _dt(2026, 1, 31)
        assert end == _dt(2026, 2, 28)

    def test_anchor_31_recovers_after_a_short_month(self):
        """
        The anchor must not drift: Feb 28 → Mar 31, not Mar 28. Cumulative
        clamping would permanently pull the billing date backwards.
        """
        user = {"billing_anchor_day": 31, "created_at": "2026-01-31T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 3, 5))
        assert start == _dt(2026, 2, 28)
        assert end == _dt(2026, 3, 31)

    def test_anchor_31_across_a_leap_february(self):
        user = {"billing_anchor_day": 31, "created_at": "2028-01-31T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2028, 2, 10))
        assert end == _dt(2028, 2, 29)

    def test_window_crosses_a_year_boundary(self):
        user = {"billing_anchor_day": 15, "created_at": "2026-12-15T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 12, 20))
        assert start == _dt(2026, 12, 15)
        assert end == _dt(2027, 1, 15)

    def test_dormant_account_resolves_without_spinning(self):
        """Years of inactivity must still land on the window containing now."""
        user = {"billing_anchor_day": 5, "created_at": "2019-01-05T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 20))
        assert start == _dt(2026, 8, 5)
        assert end == _dt(2026, 9, 5)

    def test_period_contains_now_and_is_a_month_long(self):
        user = {"created_at": "2026-01-17T09:30:00Z"}
        for month in range(1, 13):
            now = _dt(2026, month, 20)
            start, end = usage.resolve_period(user, now=now)
            assert start <= now < end, f"month {month}: {start} !<= {now} < {end}"
            assert 28 <= (end - start).days <= 31

    def test_future_created_at_does_not_produce_an_inverted_window(self):
        """Clock skew or a backdated row must not yield start > now."""
        user = {"created_at": "2026-09-10T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 1))
        assert start <= _dt(2026, 8, 1) < end

    def test_invalid_anchor_day_is_ignored(self):
        user = {"billing_anchor_day": 99, "created_at": "2026-04-12T00:00:00Z"}
        start, end = usage.resolve_period(user, now=_dt(2026, 8, 20))
        assert start == _dt(2026, 8, 12)


class TestDaysUntil:

    def test_rounds_up_partial_days(self):
        assert usage.days_until(_dt(2026, 8, 23, 14, 5), now=_dt(2026, 8, 7, 14, 5)) == 16
        assert usage.days_until(_dt(2026, 8, 8, 1, 0), now=_dt(2026, 8, 7, 14, 0)) == 1

    def test_never_negative(self):
        assert usage.days_until(_dt(2026, 8, 1), now=_dt(2026, 9, 1)) == 0


# ── enforcement + payloads (§2, §6) ──────────────────────────────────────────

GRANTED = {"granted": True, "source": "allowance", "charged": 1,
           "allowance_limit": 100, "allowance_used": 58, "allowance_remaining": 42,
           "credits_balance": 0, "period_end": "2026-08-23T14:05:00+00:00",
           "period_start": "2026-07-23T14:05:00+00:00"}

BLOCKED = {"granted": False, "block_reason": "quota_exhausted", "source": None,
           "charged": 0, "allowance_limit": 100, "allowance_used": 100,
           "allowance_remaining": 0, "credits_balance": 0,
           "period_end": "2026-08-23T14:05:00+00:00",
           "period_start": "2026-07-23T14:05:00+00:00"}


class TestEnforcement:

    def test_granted_never_blocks(self):
        assert usage.should_block(GRANTED, email="a@b.com") is False

    def test_shadow_mode_allows_but_logs(self, capsys):
        os.environ["USAGE_ENFORCEMENT_MODE"] = "shadow"
        assert usage.should_block(BLOCKED, email="a@b.com") is False
        assert "WOULD BLOCK" in capsys.readouterr().out

    def test_enforce_mode_blocks(self):
        os.environ["USAGE_ENFORCEMENT_MODE"] = "enforce"
        assert usage.should_block(BLOCKED, email="a@b.com") is True

    def test_off_mode_allows(self):
        os.environ["USAGE_ENFORCEMENT_MODE"] = "off"
        assert usage.should_block(BLOCKED, email="a@b.com") is False


class TestPayloads:

    def test_usage_block_is_additive_and_complete(self):
        block = usage.build_usage_block(GRANTED)
        assert block == {
            "charged": 1, "source": "allowance", "allowance_remaining": 42,
            "allowance_limit": 100, "credits_balance": 0,
            "period_end": "2026-08-23T14:05:00+00:00",
        }

    def test_block_payload_matches_the_documented_contract(self):
        payload = usage.build_block_payload(BLOCKED, now=_dt(2026, 8, 7, 14, 5))
        assert payload["code"] == "scrub_quota_exhausted"
        assert payload["feature"] == "scrub"
        assert payload["cost_per_scrub"] == 1
        assert payload["allowance"]["remaining"] == 0
        assert payload["allowance"]["resets_in_days"] == 16
        assert payload["credits"]["balance"] == 0
        assert payload["purchase_endpoint"] == "/billing/create-credit-checkout"
        assert [p["id"] for p in payload["packs"]] == \
            ["pack_small", "pack_medium", "pack_large"]

    def test_block_payload_never_exposes_price_ids(self):
        payload = usage.build_block_payload(BLOCKED)
        assert "stripe_price_id" not in json.dumps(payload)

    def test_subscription_code_gets_its_own_message(self):
        payload = usage.build_block_payload(BLOCKED, code="scrub_requires_subscription")
        assert payload["code"] == "scrub_requires_subscription"
        assert "subscription" in payload["message"].lower()


class TestRpcWrappers:
    """The wrappers must send the exact arg names the SQL functions declare."""

    def _client(self, data):
        client = MagicMock()
        client.rpc.return_value.execute.return_value.data = data
        return client

    def test_consume_sends_expected_params(self):
        client = self._client(GRANTED)
        out = usage.consume(client, "a@b.com", units=1, allowance=100,
                            period_start=_dt(2026, 7, 23), period_end=_dt(2026, 8, 23),
                            allow_credits=False, request_id="req-1")
        assert out == GRANTED
        fn, params = client.rpc.call_args[0]
        assert fn == "consume_units"
        assert set(params) == {"p_email", "p_feature", "p_units", "p_allowance",
                               "p_period_start", "p_period_end", "p_allow_credits",
                               "p_request_id"}
        assert params["p_period_start"] == "2026-07-23T00:00:00+00:00"
        assert params["p_allow_credits"] is False

    def test_refund_sends_expected_params(self):
        client = self._client({"refunded": True})
        usage.refund(client, "a@b.com", request_id="req-1", reason="refund_error")
        fn, params = client.rpc.call_args[0]
        assert fn == "refund_units"
        assert set(params) == {"p_email", "p_feature", "p_request_id", "p_reason"}

    def test_empty_rpc_response_does_not_crash(self):
        client = self._client(None)
        assert usage.consume(client, "a@b.com", units=1, allowance=1,
                             period_start=_dt(2026, 7, 1), period_end=_dt(2026, 8, 1),
                             allow_credits=False) == {}
