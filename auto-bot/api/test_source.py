# api/test_source.py
#
# GET /source/search and GET /source/cars/{listing_id}. Visor is always faked:
# these tests never spend money.
#
# Run: python -m pytest api/test_source.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt as pyjwt
import pytest
import requests
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api import source
from api.main import app

client = TestClient(app)

KEY = "vis_live_SECRETSECRET"
SEARCH = "/source/search?make=toyota&zip=33331"
CAR_ID = "d39712b4d65d5e3f8ca261a07aaf7c9c"
CAR = f"/source/cars/{CAR_ID}"


# ── fakes ────────────────────────────────────────────────────────────────────

def _auth(email="user@test.com", claim="standard"):
    token = pyjwt.encode({"email": email, "tier": claim, "exp": 4102444800},
                         os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _supabase(tier="standard"):
    sb = MagicMock()
    sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = (
        [{"tier": tier}] if tier else [])
    return sb


def _answer(body=None, status=200):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body
    return resp


def _search_body(rows=None, next_offset=None, total=1):
    rows = rows if rows is not None else [{
        "id": CAR_ID, "vin": "4T1DAACK2TU371283", "year": 2026, "make": "Toyota",
        "model": "Camry", "trim": "SE", "price": 34919, "msrp": 35500, "miles": 0,
        "inventory_type": "new",
        "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
        "dealer_name": "Test Toyota", "city": "Davie", "state": "FL", "distance_miles": 4.2,
        "last_checked_at": "2026-12-22 01:10:36.424000",
        # Visor did not get asked for these; they must not leak if it sends them.
        "estimated_dealer_fees": 999, "vdp_url": "https://dealer.example/car",
    }]
    return {"data": rows, "meta": {},
            "pagination": {"limit": 50, "offset": 0, "total": total, "next_offset": next_offset}}


def _rebate(key="toyota:1", **over):
    offer = {
        "program_key": key, "program_numbers": ["26-06Z"], "name": "Customer Cash",
        "source": "manufacturer", "funder": "manufacturer", "benefit": "rebate",
        "audiences": ["everyone"], "fits": "model", "eligibility": "everyone",
        "amounts": {"cash": 1000, "finance": 1000, "promo_apr": 0, "lease": 0},
        "amount_basis": "fixed", "max_amount": 1000,
        "requirements": {
            "captive_lender_required": True, "lender": "TFS", "vehicle": ["tagged_vin"],
            "from_dealer_stock": True, "proof": ["military_id"],
            "timing": [{"rule": "discharged_within_months", "value": 24, "unit": "months", "date": None}],
            "household_members_eligible": True, "qualifying_vehicle": "any Toyota",
            "take_delivery_by": "2027-01-04"},
        "stacking": {"rule": "only_where_listed", "combines_with": ["toyota:2"], "excludes": ["toyota:3"]},
        "expires_on": "2027-01-04", "terms_url": "https://toyota.example/terms", "evidence": None,
    }
    offer.update(over)
    return offer


def _detail_body(**over):
    data = {
        "id": CAR_ID, "requested_listing_id": None, "vin": "4T1DAACK2TU371283",
        "status": "active", "price": 34000, "price_with_fees": 35194, "miles": 5,
        "inventory_type": "new", "stock_number": "264856",
        "vdp_url": "https://dealer.example/car", "comments": "Lease for $399/mo",
        "last_checked_at": "2026-12-22 01:10:36.424000",
        "dealer": {"name": "Test Toyota", "city": "Davie", "state": "FL",
                   "postal_code": "33331", "phone": "555-0100"},
        "vehicle": {"build": {"year": 2026, "make": "Toyota", "model": "Camry", "trim": "SE",
                              "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
                              "base_exterior_color": "Blue", "base_interior_color": "Black",
                              "base_msrp": 31000, "combined_msrp": 35750}},
        "pricing": {
            "fee_disclosure": "itemized", "estimated_fees": 777, "estimated_dealer_fees": 777,
            "incentives": 1000, "total": 35194, "total_before_incentives": 36194,
            "line_items": [
                {"raw_label": "Doc fee", "amount_usd": 899, "role": "seller_fee",
                 "eligibility": "everyone", "placement": "added_to_displayed"},
                {"raw_label": "Estimated dealer fee", "amount_usd": 777, "role": "seller_fee"},
                {"raw_label": "Window tint", "amount_usd": 295, "role": "seller_add_on",
                 "eligibility": "everyone", "placement": "inside_displayed"},
                {"raw_label": "Market adjustment", "amount_usd": 500, "role": "dealer_markup",
                 "placement": "added_to_displayed"},
                {"raw_label": "Customer Cash", "amount_usd": 1000, "role": "manufacturer_incentive",
                 "eligibility": "everyone", "direction": "subtract", "placement": "inside_displayed"},
                {"raw_label": "Military", "amount_usd": 500, "role": "conditional_applicability",
                 "applicability": "qualified_buyer", "direction": "subtract", "placement": "not_in_totals"},
                {"raw_label": "Lease per month", "amount_usd": 399, "role": "payment_quote",
                 "direction": "informational"},
                {"raw_label": "Total fees", "amount_usd": 899, "role": "aggregate"},
            ]},
        "incentives": {
            "status": "ok", "checked_on": "2026-12-22",
            "region": {"code": "SE", "basis": "buyer_postal_code", "match": "exact",
                       "rule": "buyer_residence"},
            "dealer_price_includes_rebates": "yes",
            "cash": [_rebate()],
            "finance": [{"program_key": "toyota:apr", "name": "Special APR", "apr": 0.9,
                         "term_months": 48, "credit_tier": "very_well_qualified", "lender": "TFS",
                         "audiences": ["everyone"], "expires_on": "2027-01-04",
                         "terms_url": "https://toyota.example/apr"},
                        {"program_key": "toyota:apr2", "name": None, "apr": 3.9, "term_months": 0}],
            "lease": [{"program_key": "toyota:lease", "monthly": 399, "residual": 20123,
                       "term_months": 36, "due_at_signing": 3999}],
            "scenarios": [
                {"payment": "cash", "rate": None, "applied": ["toyota:1"], "rebates": 1000,
                 "price": 35194, "price_status": "computed"},
                {"payment": "promo_apr",
                 "rate": {"program_key": "toyota:apr", "apr": 0.9, "term_months": 48},
                 "applied": [], "rebates": 0, "price": 36194, "price_status": "computed"},
                {"payment": "lease", "rate": None, "applied": ["toyota:1"], "rebates": 500,
                 "price": None, "price_status": "not_a_purchase"},
            ]},
        "lease_quote": {"monthly": 420.54, "money_factor": 0.00482, "residual": 19290.68},
    }
    data.update(over)
    return {"data": data, "meta": {}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("VISOR_API_KEY", KEY)
    for name in ("SOURCE_USER_DAILY_LIMIT", "SOURCE_GLOBAL_DAILY_LIMIT", "SOURCE_PICS_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    source.limiter.reset()
    yield
    source.limiter.reset()


def _call(url, answer=None, *, tier="standard", headers=None, error=None):
    """Returns (response, fake requests.get)."""
    with patch("api.main.supabase", _supabase(tier)), \
         patch("api.source.requests.get", return_value=answer, side_effect=error) as get:
        return client.get(url, headers=_auth() if headers is None else headers), get


# ── who gets in ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [SEARCH, CAR])
class TestGate:

    def test_no_token_is_401_and_free(self, url):
        resp, get = _call(url, headers={})
        assert resp.status_code == 401
        get.assert_not_called()

    def test_live_unpaid_plan_is_403_even_with_a_paid_token(self, url):
        resp, get = _call(url, tier="no_tier")
        assert resp.status_code == 403
        get.assert_not_called()

    def test_deleted_user_is_403(self, url):
        resp, get = _call(url, tier=None)
        assert resp.status_code == 403
        get.assert_not_called()

    def test_failed_plan_lookup_is_503(self, url):
        sb = MagicMock()
        sb.table.side_effect = RuntimeError("down")
        with patch("api.main.supabase", sb), patch("api.source.requests.get") as get:
            assert client.get(url, headers=_auth()).status_code == 503
        get.assert_not_called()


# ── search ───────────────────────────────────────────────────────────────────

class TestSearch:

    def test_sends_one_cheap_call(self):
        _, get = _call("/source/search?make=toyota&model=Camry&trim=SE&year=2026"
                       "&zip=33331&radius=75&page=3", _answer(_search_body()))
        get.assert_called_once()
        assert get.call_args.args == ("https://api.visor.vin/v1/listings",)
        kwargs = get.call_args.kwargs
        assert kwargs["params"] == {
            "make": "toyota", "model": "Camry", "trim": "SE", "year": 2026,
            "postal_code": "33331", "radius": 75, "sort": "distance",
            "limit": 100, "offset": 200, "fields": source.SEARCH_FIELDS}
        assert "include" not in kwargs["params"]  # rebates would cost 20x more
        assert kwargs["headers"]["Authorization"] == f"Bearer {KEY}"
        assert kwargs["headers"]["User-Agent"]
        assert kwargs["allow_redirects"] is False
        assert kwargs["timeout"]

    def test_spaces_around_the_make_are_dropped(self):
        _, get = _call("/source/search?make=%20land%20rover%20&zip=33331", _answer(_search_body()))
        assert get.call_args.kwargs["params"]["make"] == "land rover"

    def test_response_shape(self):
        resp, _ = _call(SEARCH, _answer(_search_body(next_offset=100, total=120)))
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-store"
        assert resp.json() == {
            "has_pics": True, "pics_enabled": False,
            "cars": [{
                "listing_id": CAR_ID, "vin": "4T1DAACK2TU371283", "year": 2026,
                "make": "Toyota", "model": "Camry", "trim": "SE", "miles": 0,
                "inventory_type": "new",
                "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
                "asking_price": 34919, "msrp": 35500,
                "dealer_name": "Test Toyota",
                "city": "Davie", "state": "FL", "distance_miles": 4.2,
                "last_checked_at": "2026-12-22T01:10:36Z"}],
            "page": 1, "page_size": 100, "total": 120, "next_page": 2, "unmatched": []}

    def test_no_price_stays_none(self):
        resp, _ = _call(SEARCH, _answer(_search_body([{"id": "a", "vin": "b", "price": None}])))
        assert resp.json()["cars"][0]["asking_price"] is None

    def test_no_cars(self):
        resp, _ = _call(SEARCH, _answer(_search_body([], total=0)))
        assert resp.json()["cars"] == []
        assert resp.json()["next_page"] is None

    def test_misspelled_name_is_reported(self):
        body = _search_body([], total=0)
        body["meta"] = {"warnings": [{"code": "unmatched_filter_value", "param": "model",
                                      "value": "Camri", "suggestions": ["us/toyota/camry"]}]}
        resp, _ = _call(SEARCH, _answer(body))
        assert resp.json()["unmatched"] == [{"param": "model", "value": "Camri"}]

    def test_paging_stops_at_the_cap(self):
        resp, _ = _call(f"{SEARCH}&page={source.MAX_PAGE}", _answer(_search_body(next_offset=500)))
        assert resp.json()["next_page"] is None

    @pytest.mark.parametrize("query", [
        "make=&zip=33331",                            # blank is not "any make"
        "make&zip=33331",
        "make=%20&zip=33331",
        *[f"make=%{x}&zip=33331" for x in ("09", "0A", "1C", "1D", "1E", "1F")],
        "make=%1C&model=Camry&zip=33331",
        f"make={'x' * 61}&zip=33331",
        "make=toyota&make=&zip=33331",                # the last one is used
        "make=toyota,honda&zip=33331",
        "make=toyota&model=&zip=33331",
        "make=toyota&zip=3333",
        "make=toyota&zip=33331%0A",
        "make=toyota&zip=33331&radius=501",
        "make=toyota&zip=33331&radius=0",
        "make=toyota&zip=33331&page=0",
        f"make=toyota&zip=33331&page={source.MAX_PAGE + 1}",
        "make=toyota&zip=33331&year=abc",
    ])
    def test_bad_input_is_422_and_free(self, query):
        resp, get = _call(f"/source/search?{query}")
        assert resp.status_code == 422
        get.assert_not_called()


# ── search: sort and filters ─────────────────────────────────────────────────

# Written out, not read from source.py, so a changed value fails here.
TODAY = [("make", "toyota"), ("postal_code", "33331"), ("radius", 50), ("sort", "distance"),
         ("limit", 100), ("offset", 0),
         ("fields", "id,vin,year,make,model,trim,price,msrp,miles,inventory_type,"
                    "exterior_color,interior_color,"
                    "dealer_name,city,state,distance_miles,last_checked_at")]
VISOR_COLORS = ["Black", "White", "Silver", "Gray", "Red", "Blue", "Green", "Yellow", "Orange",
                "Brown", "Tan", "Beige", "Gold", "Purple", "Burgundy"]
ALL_FILTERS = ("&sort=price_low&min_price=10000&max_price=30000&min_miles=5&max_miles=60000"
               "&exterior_color=Black&interior_color=Tan&condition=used&drivetrain=4WD")


class TestSortAndFilters:

    def _sent(self, extra=""):
        resp, get = _call(SEARCH + extra, _answer(_search_body()))
        assert resp.status_code == 200, resp.text
        get.assert_called_once()
        return get.call_args.kwargs["params"]

    def test_nothing_new_sends_exactly_what_it_did_before(self):
        assert list(self._sent().items()) == TODAY  # order too

    @pytest.mark.parametrize("sort,visor", [
        ("nearest", "distance"), ("price_low", "price"), ("price_high", "-price"),
        ("miles_low", "miles"), ("year_new", "-year"), ("discount", "discount"),
        ("recent", "days_on_market")])
    def test_sort_changes_only_the_sort(self, sort, visor):
        assert self._sent(f"&sort={sort}") == {**dict(TODAY), "sort": visor}

    @pytest.mark.parametrize("extra,added", [
        ("&min_price=10000", {"min_price": 10000}),
        ("&max_price=30000", {"max_price": 30000}),
        ("&min_miles=5", {"min_mileage": 5}),
        ("&max_miles=60000", {"max_mileage": 60000}),
        ("&min_price=0&max_miles=0", {"min_price": 0, "max_mileage": 0}),  # 0 is a value
        ("&min_price=20000&max_price=20000", {"min_price": 20000, "max_price": 20000}),
        ("&condition=new", {"inventory_type": "new"}),
        ("&condition=used", {"inventory_type": "used,certified"}),
        ("&condition=certified", {"inventory_type": "certified"}),
        *[(f"&drivetrain={x}", {"drivetrain": x}) for x in ("AWD", "4WD", "FWD", "RWD")],
        *[(f"&exterior_color={x}", {"base_exterior_color": x}) for x in VISOR_COLORS],
        *[(f"&interior_color={x}", {"base_interior_color": x}) for x in VISOR_COLORS],
    ])
    def test_each_filter_adds_only_itself(self, extra, added):
        assert self._sent(extra) == {**dict(TODAY), **added}

    def test_load_more_keeps_the_sort_and_every_filter(self):
        first, second = self._sent(ALL_FILTERS), self._sent(ALL_FILTERS + "&page=2")
        assert first == {
            **dict(TODAY), "sort": "price", "min_price": 10000, "max_price": 30000,
            "min_mileage": 5, "max_mileage": 60000, "base_exterior_color": "Black",
            "base_interior_color": "Tan", "inventory_type": "used,certified", "drivetrain": "4WD"}
        assert second == {**first, "offset": 100}

    def test_works_with_a_city_search(self):
        _, get = _call("/source/search?make=toyota&city=Miami&state=FL" + ALL_FILTERS,
                       _answer(_search_body()))
        params = get.call_args.kwargs["params"]
        assert params["sort"] == "price"
        assert params["max_mileage"] == 60000
        assert "latitude" in params

    def test_one_search_counts_once(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        self._sent(ALL_FILTERS)
        assert _call(SEARCH + ALL_FILTERS)[0].status_code == 429

    @pytest.mark.parametrize("extra", [
        "sort=price", "sort=-price", "sort=PRICE_LOW", "sort=", "sort=price_low,miles_low",
        "min_price=-1", "max_price=-1", "min_price=abc", "min_price=", "max_price=10.5",
        "max_price=10000001", "min_miles=-1", "max_miles=-1", "max_miles=many",
        "max_miles=10000001",
        "min_price=2&max_price=1", "min_miles=2&max_miles=1", "min_price=1&max_price=0",
        "exterior_color=Midnight", "exterior_color=black", "exterior_color=Black,White",
        "exterior_color=", "interior_color=Leather", "interior_color=",
        "condition=cpo", "condition=used,certified", "condition=", "condition=New",
        "drivetrain=awd", "drivetrain=2WD", "drivetrain=AWD,4WD", "drivetrain=",
    ])
    def test_bad_values_are_422_free_and_not_counted(self, monkeypatch, extra):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        resp, get = _call(f"{SEARCH}&{extra}")
        assert resp.status_code == 422
        get.assert_not_called()
        assert _call(SEARCH, _answer(_search_body()))[0].status_code == 200

    @pytest.mark.parametrize("name", ["price", "miles"])
    def test_min_above_max_names_the_field(self, name):
        resp, _ = _call(f"{SEARCH}&min_{name}=2&max_{name}=1")
        error = resp.json()["detail"][0]
        assert error["loc"] == ["query", f"min_{name}"]
        assert error["msg"] == f"min_{name} cannot be more than max_{name}"


# ── search: any make ─────────────────────────────────────────────────────────

class TestAnyMake:

    def _sent(self, query):
        resp, get = _call(f"/source/search?{query}", _answer(_search_body()))
        assert resp.status_code == 200, resp.text
        get.assert_called_once()
        assert get.call_args.args == ("https://api.visor.vin/v1/listings",)
        return get.call_args.kwargs["params"]

    def test_only_the_make_is_missing(self):
        assert list(self._sent("zip=33331").items()) == TODAY[1:]  # order too

    def test_filters_alone(self):
        assert self._sent("zip=33331&max_miles=20000&min_price=18000&max_price=25000") == {
            **dict(TODAY[1:]), "max_mileage": 20000, "min_price": 18000, "max_price": 25000}

    def test_every_filter_and_load_more(self):
        with_make = self._sent("make=toyota&zip=33331&page=2" + ALL_FILTERS)
        without = self._sent("zip=33331&page=2" + ALL_FILTERS)
        assert with_make == {"make": "toyota", **without}
        assert without["offset"] == 100

    def test_year_alone(self):
        assert self._sent("zip=33331&year=2024") == {**dict(TODAY[1:]), "year": 2024}

    def test_city_search(self):
        params = self._sent("city=Miami&state=FL")
        assert "make" not in params and "postal_code" not in params
        assert "latitude" in params and "longitude" in params

    def test_trim_alone(self):
        assert self._sent("zip=33331&trim=Laramie") == {**dict(TODAY[1:]), "trim": "Laramie"}

    def test_trim_with_every_filter(self):
        plain = self._sent("zip=33331&year=2024" + ALL_FILTERS)
        assert self._sent("zip=33331&year=2024&trim=%20TRD%20Off-Road%20" + ALL_FILTERS) == {
            **plain, "trim": "TRD Off-Road"}

    @pytest.mark.parametrize("trim", ["", "%20", "Laramie,Limited", "x" * 61])
    def test_bad_trim_alone_is_422_and_free(self, trim):
        resp, get = _call(f"/source/search?zip=33331&trim={trim}")
        assert resp.status_code == 422
        get.assert_not_called()

    def test_unknown_trim_alone_is_reported(self):
        body = _search_body(rows=[], total=0)
        body["meta"] = {"warnings": [{"code": "unmatched_filter_value", "param": "trim", "value": "Larami"}]}
        resp, _ = _call("/source/search?trim=Larami", _answer(body))
        assert resp.json()["unmatched"] == [{"param": "trim", "value": "Larami"}]

    @pytest.mark.parametrize("extra", ["model=Camry", "model=Camry&trim=SE",
                                       "model=Camry&year=2026&max_price=25000"])
    def test_model_needs_a_make(self, monkeypatch, extra):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        resp, get = _call(f"/source/search?zip=33331&{extra}")
        assert resp.status_code == 422
        assert [e["loc"] for e in resp.json()["detail"]] == [["query", "make"]]
        get.assert_not_called()
        assert _call(SEARCH, _answer(_search_body()))[0].status_code == 200  # not counted

    def test_still_needs_a_paid_plan_and_counts_as_one_search(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        resp, get = _call("/source/search?zip=33331", tier="no_tier")
        assert resp.status_code == 403
        get.assert_not_called()
        self._sent("zip=33331")
        assert _call("/source/search?zip=33331")[0].status_code == 429


# ── search: no location ──────────────────────────────────────────────────────

class TestNationwide:

    _sent = TestAnyMake._sent
    BASE = {k: v for k, v in TODAY if k not in ("postal_code", "radius")}
    NOWHERE = {**BASE, "sort": "days_on_market"}

    def test_no_place_no_radius_and_a_sort_that_needs_neither(self):
        assert self._sent("make=toyota") == self.NOWHERE

    @pytest.mark.parametrize("extra", ["&radius=25", "&radius=500", "&sort=nearest", "&sort=nearest&radius=25"])
    def test_radius_and_nearest_mean_nothing_without_a_place(self, extra):
        assert self._sent("make=toyota" + extra) == self.NOWHERE

    @pytest.mark.parametrize("sort,visor", [
        ("price_low", "price"), ("price_high", "-price"), ("miles_low", "miles"), ("year_new", "-year"),
        ("discount", "discount"), ("recent", "days_on_market")])
    def test_other_sorts_are_kept(self, sort, visor):
        assert self._sent(f"make=toyota&sort={sort}") == {**self.NOWHERE, "sort": visor}

    def test_a_radius_out_of_range_is_still_422(self):
        resp, get = _call("/source/search?make=toyota&radius=501")
        assert resp.status_code == 422
        get.assert_not_called()

    def test_every_filter_is_kept(self):
        near = self._sent("make=toyota&zip=33331&model=Camry&trim=SE&year=2024" + ALL_FILTERS)
        assert self._sent("make=toyota&model=Camry&trim=SE&year=2024" + ALL_FILTERS) == {
            k: v for k, v in near.items() if k not in ("postal_code", "radius")}

    def test_trim_alone(self):
        no_make = {k: v for k, v in self.NOWHERE.items() if k != "make"}
        assert self._sent("trim=Laramie") == {**no_make, "trim": "Laramie"}

    def test_load_more(self):
        assert self._sent("make=toyota&page=3") == {**self.NOWHERE, "offset": 200}
        resp, _ = _call("/source/search?make=toyota&page=5", _answer(_search_body(next_offset=500)))
        assert resp.json()["next_page"] is None

    def test_distance_is_null(self):
        body = _search_body()
        del body["data"][0]["distance_miles"]  # Visor sends it only for a search with a place
        resp, _ = _call("/source/search?make=toyota", _answer(body))
        assert resp.json()["cars"][0]["distance_miles"] is None

    def test_still_needs_a_paid_plan_and_counts_as_one_search(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        resp, get = _call("/source/search?make=toyota", tier="no_tier")
        assert resp.status_code == 403
        get.assert_not_called()
        self._sent("make=toyota")
        resp, get = _call("/source/search?make=toyota")
        assert resp.status_code == 429
        get.assert_not_called()


# ── one car ──────────────────────────────────────────────────────────────────

class TestCar:

    def _car(self, **over):
        resp, _ = _call(CAR, _answer(_detail_body(**over)))
        assert resp.status_code == 200
        return resp.json()["car"]

    def test_sends_one_call_and_never_asks_for_a_lease_quote(self):
        _, get = _call(f"{CAR}?zip=33331", _answer(_detail_body()))
        get.assert_called_once()
        assert get.call_args.args == (f"https://api.visor.vin/v1/listings/{CAR_ID}",)
        assert get.call_args.kwargs["params"] == {"include": "incentives",
                                                  "buyer_postal_code": "33331"}

    def test_zip_is_optional(self):
        _, get = _call(CAR, _answer(_detail_body()))
        assert get.call_args.kwargs["params"] == {"include": "incentives"}

    def test_price_dates_and_link(self):
        car = self._car()
        assert car["asking_price"] == 34000
        assert "price" not in car
        assert car["last_checked_at"] == "2026-12-22T01:10:36Z"
        assert car["dealer_listing_url"] == "https://dealer.example/car"
        assert (car["year"], car["make"], car["model"], car["trim"]) == (2026, "Toyota", "Camry", "SE")

    def test_fees_and_add_ons_are_itemized(self):
        car = self._car()
        assert car["fee_disclosure"] == "itemized"
        assert car["dealer_fees"] == [{"label": "Doc fee", "amount": 899, "type": "seller_fee",
                                       "applies_to": "everyone", "in_asking_price": False}]
        assert [(x["label"], x["in_asking_price"]) for x in car["add_ons"]] == [
            ("Window tint", True), ("Market adjustment", False)]
        assert [(x["label"], x["applies_to"], x["in_asking_price"])
                for x in car["dealer_listed_rebates"]] == [
            ("Customer Cash", "everyone", True), ("Military", "qualified_buyer", None)]

    @pytest.mark.parametrize("label", [
        "Est Dealer Fee", "Est. doc fee", "Estimated fee", "Typical dealer fee", "Approx fee",
        "Lease for $399/mo", "$399 per month", "Monthly payment", "Residual", "Money factor"])
    def test_barred_labels_are_dropped_from_every_list(self, label):
        roles = ("seller_fee", "seller_add_on", "manufacturer_incentive", "conditional_applicability")
        lines = [{"raw_label": label, "amount_usd": 1, "role": role, "direction": "subtract"}
                 for role in roles]
        car = self._car(pricing={"line_items": lines})
        assert car["dealer_fees"] == car["add_ons"] == car["dealer_listed_rebates"] == []

    def test_ordinary_labels_are_not_mistaken_for_barred_ones(self):
        labels = ["Best Price Package", "Destination", "Motor vehicle fee", "Electronic filing"]
        car = self._car(pricing={"line_items": [
            {"raw_label": x, "amount_usd": 1, "role": "seller_fee"} for x in labels]})
        assert [x["label"] for x in car["dealer_fees"]] == labels

    def test_conditional_discounts_are_listed_and_general_ones_are_not(self):
        def line(label, role, **over):
            return {"raw_label": label, "amount_usd": 500, "role": role, **over}
        car = self._car(pricing={"reconciles": False, "line_items": [
            line("Trade-in", "dealer_discount", eligibility="trade_in"),
            line("Dealer discount", "dealer_discount", eligibility="everyone"),
            line("Dealer discount 2", "dealer_discount"),
            line("Note", "conditional_applicability", direction="informational")]})
        assert [x["label"] for x in car["dealer_listed_rebates"]] == ["Trade-in"]
        assert car["price_breakdown_reconciles"] is False

    def test_no_estimates_and_no_lease_figures_anywhere(self):
        text = json.dumps(self._car()).lower()
        for word in ("estimat", "777", "residual", "money_factor", "monthly", "due_at_signing",
                     "399", "420.54", "20123", "19290"):
            assert word not in text, word

    def test_rebate_keeps_every_condition_and_expiry(self):
        rebate = self._car()["offers"]["rebates"][0]
        sent = _rebate()
        for name in ("requirements", "stacking", "eligibility", "audiences", "fits", "amounts",
                     "amount_basis", "max_amount", "expires_on", "program_numbers", "terms_url"):
            assert rebate[name] == sent[name], name

    def test_whole_response_shape(self):
        """Exact, so a field that goes missing or slips in fails here."""
        resp, _ = _call(CAR, _answer(_detail_body(requested_listing_id="old-id")))
        assert resp.headers["cache-control"] == "no-store"
        body = resp.json()
        assert set(body) == {"has_pics", "pics_enabled", "car"}
        car = body["car"]
        offers = car.pop("offers")
        for name in ("dealer_fees", "add_ons", "dealer_listed_rebates"):  # tested above
            car.pop(name)
        assert car == {
            "listing_id": CAR_ID, "requested_listing_id": "old-id", "vin": "4T1DAACK2TU371283",
            "status": "active", "inventory_type": "new", "miles": 5, "stock_number": "264856",
            "year": 2026, "make": "Toyota", "model": "Camry", "trim": "SE",
            "exterior_color": "Dark Cosmos", "interior_color": "Black SofTex",
            "asking_price": 34000, "msrp": 35750, "last_checked_at": "2026-12-22T01:10:36Z",
            "dealer_listing_url": "https://dealer.example/car",
            "dealer": {"name": "Test Toyota", "city": "Davie", "state": "FL",
                       "postal_code": "33331", "phone": "555-0100"},
            "fee_disclosure": "itemized", "price_breakdown_reconciles": None}
        assert set(offers) == {"status", "checked_on", "region", "asking_price_includes_rebates",
                               "rebates", "finance", "price_after_rebates"}
        assert offers["status"] == "ok"
        assert offers["checked_on"] == "2026-12-22"
        assert offers["region"] == {"code": "SE", "basis": "buyer_postal_code", "match": "exact",
                                    "rule": "buyer_residence"}
        expected = _rebate()
        del expected["evidence"]
        assert offers["rebates"] == [expected]

    @pytest.mark.parametrize("status", ["rollover_pending", "unavailable"])
    def test_offer_status_is_passed_through(self, status):
        offers = {"status": status, "checked_on": None, "region": None,
                  "dealer_price_includes_rebates": "unknown",
                  "cash": [], "finance": [], "lease": [], "scenarios": []}
        assert self._car(incentives=offers)["offers"]["status"] == status

    def test_finance_offers(self):
        finance = self._car()["offers"]["finance"]
        assert finance[0] == {
            "program_key": "toyota:apr", "name": "Special APR", "apr": 0.9, "term_months": 48,
            "credit_tier": "very_well_qualified", "lender": "TFS", "audiences": ["everyone"],
            "expires_on": "2027-01-04", "terms_url": "https://toyota.example/apr"}
        assert finance[1]["term_months"] is None  # Visor sends 0 for "not stated"

    def test_computed_prices_are_visors_own_and_lease_is_dropped(self):
        prices = self._car()["offers"]["price_after_rebates"]
        assert [(p["payment"], p["price"], p["rebates_total"]) for p in prices] == [
            ("cash", 35194, 1000), ("promo_apr", 36194, 0)]
        assert prices[1]["rate"] == {"program_key": "toyota:apr", "apr": 0.9, "term_months": 48}

    @pytest.mark.parametrize("status", ["rebates_may_be_in_price", "dealer_rebates_differ",
                                        "no_dealer_total", "something_new"])
    def test_uncomputed_price_is_none_with_nothing_to_subtract(self, status):
        offers = _detail_body()["data"]["incentives"]
        # A price sent with the wrong status must not be trusted either.
        offers["scenarios"] = [{"payment": "cash", "rate": None, "applied": ["toyota:1"],
                                "rebates": 1000, "price": 1, "price_status": status}]
        assert self._car(incentives=offers)["offers"]["price_after_rebates"] == [{
            "payment": "cash", "rate": None, "price": None, "price_status": status,
            "rebates_applied": [], "rebates_total": None}]

    def test_rebate_already_in_the_price_never_changes_asking_price(self):
        car = self._car()
        assert car["offers"]["asking_price_includes_rebates"] == "yes"
        assert car["asking_price"] == 34000

    def test_car_without_offer_data(self):
        for incentives in (None, "gone"):
            offers = self._car(incentives=incentives)["offers"]
            assert offers["status"] == "not_covered"
            assert offers["asking_price_includes_rebates"] == "unknown"
            assert offers["rebates"] == offers["finance"] == offers["price_after_rebates"] == []

    def test_sparse_car(self):
        car = self._car(price=None, pricing=None, dealer=None, vehicle=None,
                        last_checked_at=None, vdp_url="javascript:alert(1)")
        assert car["asking_price"] is None
        assert car["dealer_fees"] == car["add_ons"] == []
        assert car["last_checked_at"] is None
        assert car["dealer_listing_url"] is None

    @pytest.mark.parametrize("bad", ["a.b", "a%20b", "a%3Finclude=x", "x" * 65])
    def test_odd_ids_are_422_and_free(self, bad):
        resp, get = _call(f"/source/cars/{bad}")
        assert resp.status_code == 422
        get.assert_not_called()


# ── MSRP ─────────────────────────────────────────────────────────────────────

class TestMsrp:

    def _row(self, **over):
        row = {"id": CAR_ID, "inventory_type": "new", "price": 34919, "msrp": 35500, **over}
        resp, _ = _call(SEARCH, _answer(_search_body([row])))
        return resp.json()["cars"][0]

    def _car(self, build=None, **over):
        build = {"base_msrp": 31000, "combined_msrp": 35750} if build is None else build
        resp, _ = _call(CAR, _answer(_detail_body(vehicle={"build": build}, **over)))
        return resp.json()["car"]

    @pytest.mark.parametrize("inventory_type", ["used", "certified", "New", "", None])
    def test_only_new_cars_have_an_msrp(self, inventory_type):
        for car in (self._row(inventory_type=inventory_type),
                    self._car(inventory_type=inventory_type)):
            assert "msrp" in car and car["msrp"] is None

    @pytest.mark.parametrize("value", [None, 0, -1, "35500"])
    def test_no_usable_figure_is_none(self, value):
        assert self._row(msrp=value)["msrp"] is None
        assert self._car(build={"combined_msrp": value})["msrp"] is None

    def test_left_out_by_visor_is_none(self):
        resp, _ = _call(SEARCH, _answer(_search_body([{"id": "a", "inventory_type": "new"}])))
        assert resp.json()["cars"][0]["msrp"] is None
        assert self._car(build={})["msrp"] is None

    def test_msrp_never_becomes_the_asking_price(self):
        for car in (self._row(price=None), self._car(price=None)):
            assert car["asking_price"] is None
            assert car["msrp"] is not None

    def test_dealer_msrp_never_stands_in(self):
        assert self._row(msrp=None, dealer_msrp=36000)["msrp"] is None

    def test_base_msrp_never_stands_in(self):
        assert self._car(build={"base_msrp": 31000, "combined_msrp": None})["msrp"] is None

    def test_the_figure_is_visors_own(self):
        assert self._row(msrp=35500.5, price=1)["msrp"] == 35500.5
        assert self._car(price=1)["msrp"] == 35750

    def test_other_msrp_figures_are_not_sent(self):
        car = self._row(dealer_msrp=36000, base_msrp=31000, msrp_source="catalog")
        assert not {"dealer_msrp", "base_msrp", "msrp_source"} & set(car)


# ── colors ───────────────────────────────────────────────────────────────────

class TestColors:

    def _both(self, **colors):
        """The same colors through search and through car detail."""
        search, _ = _call(SEARCH, _answer(_search_body([{"id": CAR_ID, **colors}])))
        detail, _ = _call(CAR, _answer(_detail_body(vehicle={"build": colors})))
        return [search.json()["cars"][0], detail.json()["car"]]

    def test_the_names_are_visors_own(self):
        for car in self._both(exterior_color=" Magnetic Grey Metallic ", interior_color="Espresso, Natural Leather"):
            assert car["exterior_color"] == "Magnetic Grey Metallic"
            assert car["interior_color"] == "Espresso, Natural Leather"

    @pytest.mark.parametrize("value", [
        None, "", "  ", "-", "Unknown", "UNKNOWN", "N/A", "n/a", "None", "Not Specified",
        "not_available", "NA", "null", "TBD", "Unspecified", "Unknown Color", "Color: Unknown",
        "Unknown / Unknown", "Not Listed", "Not Provided", "Unavailable", "To Be Determined",
        "Call for color", "Contact Dealer", "Black\ud800", 0, 7, ["Black"], {"name": "Black"}])
    def test_not_known_is_none(self, value):
        for car in self._both(exterior_color=value, interior_color=value):
            assert car["exterior_color"] is None
            assert car["interior_color"] is None

    @pytest.mark.parametrize("name", [
        "Unknown Pleasures Black", "Null Grey", "NA Red", "TBD Blue", "Missing Link Green",
        "\u9ed1\u8272", "\u00c9b\u00e8ne", "Black/Red", "1G3"])
    def test_real_names_are_kept(self, name):
        for car in self._both(exterior_color=name, interior_color=name):
            assert car["exterior_color"] == car["interior_color"] == name

    def test_detail_reads_only_the_build(self):
        resp, _ = _call(CAR, _answer(_detail_body(
            vehicle={"build": {}, "exterior_color": "Red", "interior_color": "Red"},
            exterior_color="Blue", interior_color="Black")))
        car = resp.json()["car"]
        assert car["exterior_color"] is None and car["interior_color"] is None

    def test_left_out_by_visor_is_none(self):
        for car in self._both():
            assert "exterior_color" in car and car["exterior_color"] is None
            assert "interior_color" in car and car["interior_color"] is None

    def test_car_without_a_build_is_none(self):
        resp, _ = _call(CAR, _answer(_detail_body(vehicle=None)))
        assert resp.json()["car"]["exterior_color"] is None
        assert resp.json()["car"]["interior_color"] is None

    def test_one_color_never_stands_in_for_the_other(self):
        for car in self._both(exterior_color="Ice Cap"):
            assert (car["exterior_color"], car["interior_color"]) == ("Ice Cap", None)
        for car in self._both(interior_color="Boulder"):
            assert (car["exterior_color"], car["interior_color"]) == (None, "Boulder")

    def test_color_groups_never_stand_in_and_are_not_sent(self):
        for car in self._both(base_exterior_color="Blue", base_interior_color="Black"):
            assert car["exterior_color"] is None and car["interior_color"] is None
            assert not {"base_exterior_color", "base_interior_color"} & set(car)

    def test_the_color_searched_for_never_stands_in(self):
        resp, _ = _call(SEARCH + "&exterior_color=Blue&interior_color=Black",
                        _answer(_search_body([{"id": CAR_ID}])))
        car = resp.json()["cars"][0]
        assert car["exterior_color"] is None and car["interior_color"] is None

    def test_neither_call_asks_for_a_paid_extra(self):
        _, get = _call(SEARCH, _answer(_search_body()))
        get.assert_called_once()
        assert "include" not in get.call_args.kwargs["params"]
        _, get = _call(CAR, _answer(_detail_body()))
        get.assert_called_once()
        assert get.call_args.kwargs["params"] == {"include": "incentives"}


# ── flags ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url,body", [(SEARCH, _search_body()), (CAR, _detail_body())])
@pytest.mark.parametrize("value,expected", [("", False), ("false", False), ("0", False),
                                            ("true", True), ("1", True), (" ON ", True)])
def test_pics_flags(monkeypatch, url, body, value, expected):
    monkeypatch.setenv("SOURCE_PICS_ENABLED", value)
    resp, _ = _call(url, _answer(body))
    assert resp.json()["pics_enabled"] is expected
    assert resp.json()["has_pics"] is True


# ── limits ───────────────────────────────────────────────────────────────────

class TestLimits:

    def test_user_limit_covers_both_endpoints(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "2")
        assert _call(SEARCH, _answer(_search_body()))[0].status_code == 200
        assert _call(CAR, _answer(_detail_body()))[0].status_code == 200
        resp, get = _call(SEARCH, _answer(_search_body()))
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "source_user_limit"
        assert resp.json()["detail"]["resets_at"].endswith("T00:00:00Z")
        assert 0 < int(resp.headers["retry-after"]) <= 86400
        get.assert_not_called()
        # Someone else still gets through.
        assert _call(SEARCH, _answer(_search_body()),
                     headers=_auth("other@test.com"))[0].status_code == 200

    def test_global_limit_stops_everyone(self, monkeypatch):
        monkeypatch.setenv("SOURCE_GLOBAL_DAILY_LIMIT", "1")
        _call(SEARCH, _answer(_search_body()))
        resp, get = _call(SEARCH, headers=_auth("other@test.com"))
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "source_global_limit"
        get.assert_not_called()

    @pytest.mark.parametrize("name", ["SOURCE_USER_DAILY_LIMIT", "SOURCE_GLOBAL_DAILY_LIMIT"])
    @pytest.mark.parametrize("value", ["0", "-5"])
    def test_zero_switches_source_off(self, monkeypatch, name, value):
        monkeypatch.setenv(name, value)
        resp, get = _call(SEARCH)
        assert resp.status_code == 429
        get.assert_not_called()

    def test_bad_value_uses_the_default(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "lots")
        assert source._env_limit("SOURCE_USER_DAILY_LIMIT", 50) == 50

    def test_resets_at_utc_midnight(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        now = [datetime(2026, 12, 22, 23, 59, 30, tzinfo=timezone.utc)]
        limiter = source.DailyLimiter(now=lambda: now[0])
        limiter.take("a")
        with pytest.raises(HTTPException) as refused:
            limiter.take("a")
        assert refused.value.headers["Retry-After"] == "30"
        assert refused.value.detail["resets_at"] == "2026-12-23T00:00:00Z"
        now[0] += timedelta(seconds=30)
        limiter.take("a")

    def test_refused_calls_do_not_use_up_the_global_limit(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        monkeypatch.setenv("SOURCE_GLOBAL_DAILY_LIMIT", "2")
        limiter = source.DailyLimiter()
        limiter.take("a")
        for _ in range(5):
            with pytest.raises(HTTPException):
                limiter.take("a")
        limiter.take("b")

    def test_simultaneous_calls_cannot_pass_the_limit(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "100")
        monkeypatch.setenv("SOURCE_GLOBAL_DAILY_LIMIT", "100")
        limiter = source.DailyLimiter()

        def attempt(_):
            try:
                limiter.take("a")
                return 1
            except HTTPException:
                return 0
        with ThreadPoolExecutor(20) as pool:
            assert sum(pool.map(attempt, range(1000))) == 100

    def test_failed_visor_calls_still_count(self, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        assert _call(SEARCH, error=requests.Timeout())[0].status_code == 502
        assert _call(SEARCH)[0].status_code == 429


# ── Visor failures, and the key ──────────────────────────────────────────────

class TestFailures:

    @pytest.mark.parametrize("visor,ours,code", [
        (400, 400, "source_bad_request"), (404, 404, "source_not_found"),
        (429, 503, "source_busy"), (401, 502, "source_unavailable"),
        (402, 502, "source_unavailable"), (403, 502, "source_unavailable"),
        (302, 502, "source_unavailable"), (500, 502, "source_unavailable"),
        (503, 502, "source_unavailable")])
    def test_status_map_with_no_retry(self, visor, ours, code, capsys):
        resp, get = _call(CAR, _answer({"error": {"message": KEY}}, visor))
        assert (resp.status_code, resp.json()["detail"]["code"]) == (ours, code)
        get.assert_called_once()
        assert resp.headers.get("retry-after") == ("60" if visor == 429 else None)
        assert KEY not in resp.text + "".join(capsys.readouterr())

    @pytest.mark.parametrize("url", [SEARCH, CAR])
    @pytest.mark.parametrize("body", [None, [], {}, {"data": None}, {"data": "x"}])
    def test_unexpected_body_is_502(self, url, body):
        assert _call(url, _answer(body))[0].status_code == 502

    def test_error_text_never_reaches_the_log_or_the_user(self, capsys):
        resp, _ = _call(SEARCH, error=requests.exceptions.InvalidHeader(f"Bearer {KEY}"))
        assert resp.status_code == 502
        out = "".join(capsys.readouterr())
        assert "InvalidHeader" in out
        assert KEY not in out + resp.text

    @pytest.mark.parametrize("value", ["", "  ", "two words", "line\nbreak"])
    def test_missing_or_broken_key_is_503_and_not_counted(self, monkeypatch, value, capsys):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        monkeypatch.setenv("VISOR_API_KEY", value)
        resp, get = _call(SEARCH)
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "source_not_configured"
        get.assert_not_called()
        monkeypatch.setenv("VISOR_API_KEY", KEY)
        assert _call(SEARCH, _answer(_search_body()))[0].status_code == 200

    def test_success_does_not_log_visor_data(self, capsys):
        _call(CAR, _answer(_detail_body()))
        assert "".join(capsys.readouterr()) == ""
