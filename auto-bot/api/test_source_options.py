# api/test_source_options.py
#
# GET /source/options, /source/suggest and /source/cities, and searching by city.
# Visor is always faked: these tests never spend money.
#
# Run: python -m pytest api/test_source_options.py -v

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt as pyjwt
import pytest
import requests
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api import places, source, source_options
from api.main import app

client = TestClient(app)

KEY = "vis_live_SECRETSECRET"
CATALOG = {
    "Toyota": {"Camry": ["SE", "LE", "XSE"], "RAV4": ["XLE"], "Corolla Cross": ["L"]},
    "Ford": {"F-150": ["XLT", "Lariat"], "Mustang": ["GT"]},
    "Chevrolet": {"Silverado 1500": ["LT"], "Camaro": ["SS"]},
    "Mercedes-Benz": {"C-Class": ["C 300"]},
}
YEARS = ["2025", "2026", "2024"]


class FakeVisor:
    """Answers requests.get, and keeps a bill like the real one."""

    def __init__(self):
        self.calls = []             # (path, params)
        self.facet_calls = 0        # billed today
        self.catalog = CATALOG
        self.truncated = []
        self.status = {}            # path -> HTTP status to fail with
        self.broken_makes = ()
        self.refuse_with = 500
        self.usage_body = None
        self.delay = 0
        self._lock = threading.Lock()

    def get(self, url, params=None, headers=None, **_):
        path = url.replace(source.VISOR_BASE, "")
        time.sleep(self.delay)
        with self._lock:
            self.calls.append((path, params))
            status = self.status.get(path, 200)
            if isinstance(status, Exception):
                raise status
            if path == "/facets" and (params.get("make") in self.broken_makes):
                status = self.refuse_with
            if path == "/facets" and status == 200:
                self.facet_calls += 1
        resp = MagicMock()
        resp.status_code = status
        resp.json.return_value = getattr(self, "_" + path.strip("/"))(params)
        return resp

    def _usage(self, params):
        if self.usage_body is not None:
            return self.usage_body
        return {"data": [{"date": params["start_date"], "metering_class": "facet_counts",
                          "requests": self.facet_calls, "charged_micros": self.facet_calls * 3000}]}

    def _facets(self, params):
        if "model" in params:
            names = self.catalog[params["make"]][params["model"]]
        elif "make" in params:
            names = list(self.catalog[params["make"]])
        else:
            names = list(self.catalog)
        facets = {}
        for facet in params["facets"].split(","):
            values = YEARS if facet == "year" else names
            facets[facet] = [{"value": v, "count": 987654} for v in values]
        return {"data": {"total": 987654, "facets": facets, "range_facets": {}, "stats": {}},
                "meta": {"truncated_facets": self.truncated}}

    def _listings(self, params):
        return {"data": [], "meta": {}, "pagination": {"total": 0, "next_offset": None}}

    def paid(self):
        return [params for path, params in self.calls if path == "/facets"]


def _auth(email="user@test.com"):
    token = pyjwt.encode({"email": email, "tier": "standard", "exp": 4102444800},
                         os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


def _supabase(tier="standard"):
    sb = MagicMock()
    sb.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{"tier": tier}]
    return sb


@pytest.fixture(autouse=True)
def visor(monkeypatch):
    fake = FakeVisor()
    monkeypatch.setenv("VISOR_API_KEY", KEY)
    for name in ("SOURCE_USER_DAILY_LIMIT", "SOURCE_GLOBAL_DAILY_LIMIT", "SOURCE_OPTIONS_DAILY_LIMIT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("api.source.requests.get", fake.get)
    monkeypatch.setattr("api.main.supabase", _supabase())
    monkeypatch.setattr(source_options, "INDEX_GAP_SECONDS", 0)
    # Held until a test runs it, so no test depends on thread timing.
    fake.background = []
    monkeypatch.setattr(source_options, "_run_in_background", fake.background.append)
    source.limiter.reset()
    source_options.reset()
    yield fake
    source.limiter.reset()
    source_options.reset()


def _get(url, headers=None):
    return client.get(url, headers=_auth() if headers is None else headers)


def _load_all(visor):
    _get("/source/suggest?q=zz")
    while visor.background:
        visor.background.pop()()


def _suggested(q):
    return [(s["make"], s["model"]) for s in _get(f"/source/suggest?q={q}").json()["suggestions"]]


# ── who gets in ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", ["/source/options", "/source/suggest?q=cam", "/source/cities?q=mia",
                                 "/source/search?make=toyota&city=Miami&state=FL"])
class TestGate:

    def test_no_token_is_401(self, url, visor):
        assert _get(url, headers={}).status_code == 401
        assert not visor.calls and not visor.background

    def test_unpaid_is_403(self, url, visor, monkeypatch):
        monkeypatch.setattr("api.main.supabase", _supabase("no_tier"))
        assert _get(url).status_code == 403
        assert not visor.calls and not visor.background


# ── the lists ────────────────────────────────────────────────────────────────

class TestOptions:

    def test_makes_and_years(self, visor):
        resp = _get("/source/options")
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-store"
        assert resp.json() == {
            "year": None, "make": None, "model": None, "years": [2026, 2025, 2024],
            "makes": ["Toyota", "Ford", "Chevrolet", "Mercedes-Benz"],
            "models": None, "trims": None, "truncated": False, "unmatched": []}
        assert visor.paid() == [{"facets": "make,year", "facet_value_limit": 100}]

    def test_models_of_a_make(self, visor):
        body = _get("/source/options?make=toyota").json()
        assert (body["make"], body["models"]) == ("Toyota", ["Camry", "RAV4", "Corolla Cross"])
        assert body["years"] == [2026, 2025, 2024]
        assert body["makes"] is None and body["trims"] is None
        assert visor.paid()[-1] == {"facets": "model,year", "facet_value_limit": 100, "make": "Toyota"}

    def test_trims_with_a_year(self, visor):
        body = _get("/source/options?make=ford&model=f150&year=2025").json()
        assert (body["make"], body["model"], body["year"]) == ("Ford", "F-150", 2025)
        assert body["trims"] == ["XLT", "Lariat"]
        assert body["years"] is None
        assert visor.paid()[-1] == {"facets": "trim", "facet_value_limit": 100,
                                    "year": 2025, "make": "Ford", "model": "F-150"}
        assert len(visor.paid()) == 3  # makes, models, trims: the worst case

    def test_makes_and_models_by_year(self, visor):
        assert _get("/source/options?year=2025").json()["makes"][0] == "Toyota"
        assert visor.paid()[-1] == {"facets": "make", "facet_value_limit": 100, "year": 2025}
        _get("/source/options?year=2025&make=Ford")
        assert visor.paid()[-1] == {"facets": "model", "facet_value_limit": 100,
                                    "year": 2025, "make": "Ford"}

    @pytest.mark.parametrize("query,listed,param,value", [
        ("make=Toyotta", "models", "make", "Toyotta"),
        ("make=Toyota&model=Camri", "trims", "model", "Camri"),
        ("year=1950", "makes", "year", 1950)])
    def test_unknown_names_are_reported_and_never_sent(self, visor, query, listed, param, value):
        body = _get(f"/source/options?{query}").json()
        assert body[listed] == []
        assert body["unmatched"] == [{"param": param, "value": value}]
        assert not any(value in params.values() for params in visor.paid())

    def test_model_without_make_is_422(self, visor):
        assert _get("/source/options?model=Camry").status_code == 422
        assert not visor.calls

    @pytest.mark.parametrize("query", ["make=a,b", "make=%20", "year=abc", "year=1800"])
    def test_bad_input_is_422_and_free(self, visor, query):
        assert _get(f"/source/options?{query}").status_code == 422
        assert not visor.calls

    def test_cut_list_is_flagged_and_missing_names_are_not_called_wrong_or_paid_for(self, visor):
        visor.truncated = ["make", "model"]
        assert _get("/source/options").json()["truncated"] is True
        _get("/source/options?make=Ford")
        before = len(visor.paid())
        for query in ("make=Ineos", "make=Ford&model=Pinto"):
            body = _get(f"/source/options?{query}").json()
            assert (body["truncated"], body["unmatched"]) == (True, [])
            assert (body["trims"] if "model" in query else body["models"]) == []
        assert len(visor.paid()) == before

    def test_names_search_would_refuse_are_left_out(self, visor):
        visor.catalog = {"Toyota": {}, "A, B": {}, "x" * 61: {}, " ": {}}
        assert _get("/source/options").json()["makes"] == ["Toyota"]

    def test_only_names_are_kept_and_returned(self, visor):
        text = _get("/source/options?make=Ford").text + repr(source_options._cache)
        assert "987654" not in text


# ── the cache ────────────────────────────────────────────────────────────────

class TestCache:

    def test_second_request_is_free_for_everyone(self, visor):
        for email in ("a@test.com", "b@test.com"):
            assert _get("/source/options?make=Ford", _auth(email)).status_code == 200
        assert len(visor.paid()) == 2  # makes, then Ford

    def test_kept_24_hours(self, visor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        _get("/source/options")
        clock[0] += 24 * 3600 - 1
        _get("/source/options")
        assert len(visor.paid()) == 1
        clock[0] += 1
        _get("/source/options")
        assert len(visor.paid()) == 2

    def test_size_is_bounded(self, visor, monkeypatch):
        monkeypatch.setattr(source_options, "CACHE_ENTRIES", 3)
        for make in CATALOG:
            _get(f"/source/options?make={make}")
        assert len(source_options._cache) == 3

    def test_simultaneous_requests_share_one_call(self, visor):
        visor.delay = 0.1
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda _: source_options.options("a@test.com")["makes"], range(8)))
        assert all(r == list(CATALOG) for r in results)
        assert len(visor.paid()) == 1

    def test_simultaneous_requests_share_one_failure(self, visor):
        visor.delay = 0.1
        visor.status["/facets"] = 500

        def attempt(_):
            try:
                source_options.options("a@test.com")
            except HTTPException as e:
                return e.status_code
        with ThreadPoolExecutor(8) as pool:
            assert set(pool.map(attempt, range(8))) == {502}
        assert len(visor.paid()) == 1


# ── spending ─────────────────────────────────────────────────────────────────

def _ask_for_everything():
    """Tries far more lists than the budget allows. Returns the last error."""
    error = None
    for year in (None, 2026, 2025, 2024):
        for i, (make, models) in enumerate(CATALOG.items()):
            for model in (None, *models):
                try:
                    source_options.options(f"{year}{i}@test.com", year=year, make=make, model=model)
                except HTTPException as e:
                    error = e
    return error


class TestSpending:

    def test_does_not_use_up_the_users_searches(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        _get("/source/options?make=Ford")
        assert _get("/source/search?make=Ford&zip=33331").status_code == 200
        assert _get("/source/search?make=Ford&zip=33331").status_code == 429
        assert _get("/source/options?make=Toyota").status_code == 200

    def test_limit_is_429_with_the_reset_time_and_cached_lists_still_work(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "1")
        _get("/source/options")
        resp = _get("/source/options?make=Ford")
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "source_options_limit"
        assert resp.json()["detail"]["resets_at"].endswith("T00:00:00Z")
        assert 0 < int(resp.headers["retry-after"]) <= 86400
        assert _get("/source/options").status_code == 200
        assert len(visor.paid()) == 1

    def test_default_limit_is_50(self, visor):
        visor.facet_calls = 49
        assert _get("/source/options").status_code == 200
        assert _get("/source/options?make=Ford").status_code == 429

    def test_the_numbers_fit_together(self):
        most = 200_000 // source_options.FACET_COST_MICROS
        # A second server can be one check behind, and both can have calls on their way.
        assert (source_options.MAX_DAILY_LIMIT + source_options.USAGE_CHECK_EVERY
                + 2 * (source_options.MAX_CALLS_AT_ONCE - 1)) <= most
        assert source_options.DEFAULT_DAILY_LIMIT <= source_options.MAX_DAILY_LIMIT
        # Loading the names never eats into the users' share.
        assert (1 + source_options.INDEX_MAKES
                <= source_options.DEFAULT_DAILY_LIMIT - source_options.KEPT_FOR_USERS)

    @pytest.mark.parametrize("setting", ["1000", "55"])
    def test_stays_under_20_cents_across_restarts(self, visor, monkeypatch, setting):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", setting)
        for _ in range(12):
            error = _ask_for_everything()
            source_options.reset()  # what a restart does
        assert error.detail["code"] == "source_options_limit"
        assert visor.facet_calls == 55

    def test_stays_under_20_cents_with_servers_overlapping(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "55")
        most = 0
        for seed in range(400):
            rng = random.Random(seed)
            visor.facet_calls = 0
            # Each server's calls that are counted but not yet on Visor's bill.
            servers = [[source_options.FacetLimiter(), 0] for _ in range(2)]
            for n in range(500):
                server = rng.choice(servers)
                if server[1] and (rng.random() < 0.5 or server[1] == source_options.MAX_CALLS_AT_ONCE):
                    server[1] -= 1
                    visor.facet_calls += 1
                    continue
                try:
                    server[0].take(f"user{n}")
                    server[1] += 1
                except HTTPException:
                    pass
            most = max(most, visor.facet_calls + servers[0][1] + servers[1][1])
        assert 55 < most and most * 3000 < 200_000

    def test_one_user_cannot_use_up_everyones_lists(self, visor):
        def tries(user):
            done = 0
            for _ in range(50):
                try:
                    source_options.limiter.take(user)
                    done += 1
                except HTTPException as e:
                    assert e.detail["code"] == "source_options_limit"
            return done
        assert (tries("a"), tries("b"), tries("c")) == (20, 20, 10)

    def test_restarts_leave_calls_for_users(self, visor, monkeypatch):
        visor.catalog = {f"Make{i}": {"Model": []} for i in range(40)}
        for _ in range(4):
            source_options.reset()
            _load_all(visor)
        assert visor.facet_calls == 30
        source_options.reset()
        assert _get("/source/options?make=Make39").status_code == 200

    def test_simultaneous_calls_cannot_pass_the_limit(self, visor):
        def attempt(i):
            try:
                source_options.limiter.take(f"user{i}")
                return 1
            except HTTPException:
                return 0
        with ThreadPoolExecutor(20) as pool:
            assert sum(pool.map(attempt, range(500))) == 50

    def test_zero_switches_lists_off(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "0")
        assert _get("/source/options").status_code == 429
        assert not visor.calls

    def test_resets_at_utc_midnight(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "1")
        now = [datetime(2026, 12, 22, 23, 59, 30, tzinfo=timezone.utc)]
        limiter = source_options.FacetLimiter(now=lambda: now[0])
        limiter.take("a")
        with pytest.raises(HTTPException):
            limiter.take("a")
        now[0] += timedelta(seconds=30)
        limiter.take("a")
        assert [p["start_date"] for path, p in visor.calls] == ["2026-12-22", "2026-12-23"]

    def test_usage_is_asked_for_the_way_the_docs_say(self, visor):
        source_options.FacetLimiter(
            now=lambda: datetime(2026, 12, 22, tzinfo=timezone.utc)).take("a")
        assert visor.calls == [("/usage", {"start_date": "2026-12-22", "end_date": "2026-12-22",
                                           "metering_class": "facet_counts"})]

    def test_spend_by_another_server_is_noticed(self, visor):
        source_options.limiter.take("a")
        visor.facet_calls = 50
        for _ in range(4):
            source_options.limiter.take("a")
        with pytest.raises(HTTPException):
            source_options.limiter.take("a")

    @pytest.mark.parametrize("row", [{"requests": 50, "charged_micros": 0},
                                     {"requests": 0, "charged_micros": 147_001}])
    def test_the_higher_of_count_and_cost_is_used(self, visor, row):
        visor.usage_body = {"data": [row]}
        assert _get("/source/options").status_code == 429

    def test_failed_usage_check_is_not_repeated_by_everyone_waiting(self, visor):
        visor.delay = 0.1
        visor.status["/usage"] = 500

        def attempt(i):
            with pytest.raises(HTTPException) as refused:
                source_options.limiter.take(f"user{i}")
            return refused.value.status_code
        with ThreadPoolExecutor(20) as pool:
            assert set(pool.map(attempt, range(20))) == {502}
        assert len(visor.calls) == 1

    def test_only_a_few_requests_can_wait_for_visor(self, visor):
        # Sign-in shares the server's threads.
        source_options.options("a@test.com")
        visor.delay = 0.3

        def attempt(year):
            try:
                source_options.options(f"{year}@test.com", make="Ford", year=year)
            except HTTPException as e:
                return e.detail["code"]
        with ThreadPoolExecutor(30) as pool:
            answers = list(pool.map(attempt, [2026] * 30))
        # One makes the call.
        assert answers.count("source_busy") == 30 - 1 - source_options.MAX_WAITING
        # And the places are given back.
        assert source_options._waiting._value == source_options.MAX_WAITING
        assert source_options._calls._value == source_options.MAX_CALLS_AT_ONCE

    def test_only_a_few_paid_calls_at_once(self, visor):
        source_options.options("a@test.com")
        visor.delay = 0.3
        lists = [{"make": make, "year": year} for make in CATALOG for year in (2026, 2025)]

        def attempt(i):
            try:
                source_options.options(f"{i}@test.com", **lists[i])
            except HTTPException as e:
                return e.detail["code"]
        with ThreadPoolExecutor(len(lists)) as pool:
            answers = list(pool.map(attempt, range(len(lists))))
        assert answers.count("source_busy") == len(lists) - source_options.MAX_CALLS_AT_ONCE

    def test_calls_failing_together_are_one_failure(self, visor):
        source_options.options("a@test.com")
        visor.delay = 0.2
        visor.status["/facets"] = 500

        def attempt(year):
            with pytest.raises(HTTPException):
                source_options.options(f"{year}@test.com", year=year)
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(attempt, [2026, 2025, 2024]))
        assert len(visor.paid()) == 4
        assert source_options._failures_in_a_row == 1
        assert source_options._pause[0] - time.monotonic() <= source_options.PAUSE_SECONDS

    def test_nobody_waits_long_for_visor(self, visor, monkeypatch):
        timeouts = {}
        real = visor.get

        def get(url, timeout=None, **kw):
            timeouts[url.replace(source.VISOR_BASE, "")] = timeout
            return real(url, **kw)
        monkeypatch.setattr("api.source.requests.get", get)
        _get("/source/options")
        assert timeouts == {"/usage": 5, "/facets": 10}
        monkeypatch.setattr(source_options, "USAGE_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(source_options, "FACET_TIMEOUT_SECONDS", 0.05)
        source_options._loading[(None, "Ford", None)] = source_options.Future()  # never answers
        assert _get("/source/options?make=Ford").status_code == 502

    @pytest.mark.parametrize("status", [401, 403, 429, 500, requests.Timeout()])
    def test_no_paid_call_when_usage_cannot_be_read(self, visor, status, capsys):
        visor.status["/usage"] = status
        assert _get("/source/options").status_code == 502
        assert not visor.paid()
        assert "usage.read" in capsys.readouterr().out

    @pytest.mark.parametrize("body", [{}, [], {"data": None}, {"data": ["x"]}, {"data": [{}]},
                                      {"data": [{"requests": "x", "charged_micros": None}]}])
    def test_no_paid_call_when_usage_makes_no_sense(self, visor, body):
        visor.usage_body = body
        assert _get("/source/options").status_code == 502
        assert not visor.paid()

    def test_refused_calls_are_given_back(self, visor):
        # Visor does not bill errors. A timeout may have been billed, so it stays counted.
        visor.status["/facets"] = 503
        _get("/source/options")
        assert (source_options.limiter._used, source_options.limiter._by_user) == (0, {"user@test.com": 0})
        source_options.reset()
        visor.status["/facets"] = requests.Timeout()
        _get("/source/options")
        assert source_options.limiter._used == 1

    def test_a_call_from_yesterday_is_not_given_back_today(self, visor):
        now = [datetime(2026, 12, 22, 23, 59, 59, tzinfo=timezone.utc)]
        limiter = source_options.FacetLimiter(now=lambda: now[0])
        yesterday = limiter.take("a")
        now[0] += timedelta(seconds=2)
        today = limiter.take("a")
        limiter.give_back(yesterday, "a")
        assert limiter._used == 1
        limiter.give_back(today, "a")
        assert limiter._used == 0

    def test_a_day_of_timeouts_does_not_use_up_the_day(self, visor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        visor.status["/facets"] = requests.Timeout()
        for minute in range(8 * 60):
            assert _get("/source/options", _auth(f"{minute}@test.com")).status_code == 502
            clock[0] += 60
        assert len(visor.paid()) < 25
        visor.status.clear()
        clock[0] += source_options.MAX_PAUSE_SECONDS
        assert _get("/source/options").status_code == 200
        # A good answer sets the pause back to its shortest.
        visor.status["/facets"] = 500
        assert _get("/source/options?make=Ford").status_code == 502
        visor.status.clear()
        clock[0] += source_options.PAUSE_SECONDS
        assert _get("/source/options?make=Ford").status_code == 200

    def test_daily_limit_does_not_start_a_pause(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "1")
        _get("/source/options")
        assert _get("/source/options?make=Ford").status_code == 429
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", "5")
        assert _get("/source/options?make=Ford").status_code == 200

    @pytest.mark.parametrize("body", [{}, {"data": []}, {"data": {"facets": {}}}])
    def test_unexpected_facets_are_502(self, visor, monkeypatch, body):
        monkeypatch.setattr(visor, "_facets", lambda params: body)
        assert _get("/source/options").status_code == 502

    def test_key_is_never_logged_or_returned(self, visor, capsys):
        visor.status["/facets"] = requests.exceptions.InvalidHeader(f"Bearer {KEY}")
        resp = _get("/source/options")
        assert KEY not in resp.text + "".join(capsys.readouterr())


# ── typed text ───────────────────────────────────────────────────────────────

class TestSuggest:

    @pytest.mark.parametrize("typed,first", [
        ("toyota cam", ("Toyota", "Camry")), ("camry", ("Toyota", "Camry")),
        ("CAMRY toyota", ("Toyota", "Camry")), ("toy", ("Toyota", None)),
        ("f150", ("Ford", "F-150")), ("f-1", ("Ford", "F-150")), ("ford f 150", ("Ford", "F-150")),
        ("rav 4", ("Toyota", "RAV4")), ("chevy silv", ("Chevrolet", "Silverado 1500")),
        ("1500", ("Chevrolet", "Silverado 1500")), ("mercedes c", ("Mercedes-Benz", "C-Class")),
        ("cross", ("Toyota", "Corolla Cross")), ("vw golf", ("Volkswagen", "Golf")),
        ("infinity q50", ("Infiniti", "Q50")), ("2022 camry", ("Toyota", "Camry")),
        ("toyota camry 2022", ("Toyota", "Camry")), ("2022 toyota cam", ("Toyota", "Camry")),
        ("toyota camry se", ("Toyota", "Camry")), ("used toyota camry", ("Toyota", "Camry")),
        ("new", None), ("toyota zzz", ("Toyota", None)),
        ("mercedes b", ("Mercedes-Benz", None)), ("cross corolla", ("Toyota", "Corolla Cross"))])
    def test_match(self, visor, typed, first):
        visor.catalog = {**CATALOG, "Volkswagen": {"Golf": []}, "Infiniti": {"Q50": []}}
        _load_all(visor)
        assert next(iter(_suggested(typed)), None) == first

    def test_several_matches_most_listed_first(self, visor):
        _load_all(visor)
        assert _suggested("cam") == [("Toyota", "Camry"), ("Chevrolet", "Camaro")]
        assert _suggested("ford") == [("Ford", None), ("Ford", "F-150"), ("Ford", "Mustang")]

    @pytest.mark.parametrize("typed,expected", [
        ("ford f", [("Ford", "F-150")]), ("toyota c", [("Toyota", "Camry"), ("Toyota", "Corolla Cross")]),
        ("chevy c", [("Chevrolet", "Camaro")])])
    def test_a_word_that_names_the_make_is_not_used_again(self, visor, typed, expected):
        _load_all(visor)
        assert _suggested(typed) == expected

    @pytest.mark.parametrize("typed", ["", "c", "-", "zzz", "2022", "%F0%9F%9A%97"])
    def test_no_match(self, visor, typed):
        _load_all(visor)
        assert _suggested(typed) == []

    def test_at_most_ten(self, visor):
        visor.catalog = {"Toyota": {f"Car {i}": [] for i in range(50)}}
        _load_all(visor)
        assert len(_suggested("car")) == 10

    def test_typing_never_calls_visor(self, visor):
        _load_all(visor)
        before = len(visor.calls)
        for typed in ("t", "to", "toy", "toyota", "toyota c", "toyota ca", "toyota cam", "nope"):
            assert _get(f"/source/suggest?q={typed}").json()["ready"] is True
        assert len(visor.calls) == before and not visor.background

    def test_first_keystroke_answers_at_once_and_loads_once(self, visor):
        for typed in ("cam", "camr", "camry"):
            assert _get(f"/source/suggest?q={typed}").json() == {"suggestions": [], "ready": False}
        assert not visor.calls and len(visor.background) == 1

    def test_opening_the_form_starts_the_loading(self, visor):
        _get("/source/options")
        assert len(visor.background) == 1
        visor.background.pop()()
        assert _suggested("camry") == [("Toyota", "Camry")]

    def test_loads_one_call_per_make_up_to_the_cap(self, visor, monkeypatch):
        monkeypatch.setattr(source_options, "INDEX_MAKES", 2)
        _load_all(visor)
        assert [p.get("make") for p in visor.paid()] == [None, "Toyota", "Ford"]
        assert _get("/source/suggest?q=chevr").json() == {
            "suggestions": [{"make": "Chevrolet", "model": None}], "ready": True}
        # Opening that make's list adds its models.
        _get("/source/options?make=Chevrolet")
        assert _suggested("camaro") == [("Chevrolet", "Camaro")]

    def test_out_of_budget_keeps_what_is_loaded_and_waits(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_OPTIONS_DAILY_LIMIT", str(source_options.KEPT_FOR_USERS + 2))
        _load_all(visor)
        assert _suggested("camry") == [("Toyota", "Camry")]
        assert _get("/source/suggest?q=mustang").json() == {"suggestions": [], "ready": False}
        assert not visor.background  # not one loader per keystroke

    def test_carries_on_after_an_outage(self, visor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        visor.status["/facets"] = 500
        _load_all(visor)
        assert len(visor.paid()) == 1
        visor.status.clear()
        clock[0] += source_options.PAUSE_SECONDS
        _load_all(visor)
        assert _get("/source/suggest?q=camry").json()["ready"] is True

    def test_one_broken_make_does_not_block_the_rest(self, visor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        visor.broken_makes = ("Toyota",)
        for _ in range(source_options.INDEX_MAX_FAILURES):
            _load_all(visor)
            clock[0] += source_options.MAX_PAUSE_SECONDS
        assert _suggested("mustang") == [("Ford", "Mustang")]
        assert _get("/source/suggest?q=mustang").json()["ready"] is True  # given up on

    @pytest.mark.parametrize("status", [400, 404])
    def test_a_make_visor_refuses_does_not_block_the_rest(self, visor, monkeypatch, status):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(visor, "refuse_with", status)
        visor.broken_makes = ("Toyota",)
        _load_all(visor)
        clock[0] += source_options.MAX_PAUSE_SECONDS
        _load_all(visor)
        assert _suggested("mustang") == [("Ford", "Mustang")]

    def test_failures_are_forgotten_after_a_good_answer(self, visor, monkeypatch):
        clock = [1000.0]
        monkeypatch.setattr(source_options.time, "monotonic", lambda: clock[0])
        for _ in range(source_options.INDEX_MAX_FAILURES + 1):  # one blip a day
            visor.broken_makes = ("Toyota",)
            _load_all(visor)
            visor.broken_makes = ()
            clock[0] += source_options.PAUSE_SECONDS
            _load_all(visor)
            assert _suggested("camry") == [("Toyota", "Camry")]
            clock[0] += source_options.CACHE_SECONDS
            source_options.limiter.reset()
            visor.facet_calls = 0

    def test_makes_match_after_restarts_used_up_the_day(self, visor, capsys):
        """The bug: each restart loads the names again, until our own daily limit stops even the makes."""
        visor.catalog = {**CATALOG, **{f"Make {i}": {"M": []} for i in range(20)}}
        for _ in range(3):
            source_options.reset()  # a restart: memory is empty, Visor's bill is not
            _load_all(visor)
        assert visor.facet_calls == source_options.DEFAULT_DAILY_LIMIT - source_options.KEPT_FOR_USERS
        assert "name loading stopped: 429 source_options_limit" in capsys.readouterr().out
        assert _get("/source/suggest?q=ford").json() == {
            "suggestions": [{"make": "Ford", "model": None}], "ready": False}

    @pytest.mark.parametrize("path,failure", [
        ("/facets", 429), ("/facets", 500), ("/facets", requests.Timeout()), ("/usage", 403), ("/usage", 429)])
    def test_makes_match_when_visor_fails(self, visor, path, failure):
        visor.status[path] = failure
        _load_all(visor)
        assert _suggested("ford") == [("Ford", None)]

    @pytest.mark.parametrize("typed,make", [
        ("fo", "Ford"), ("FORD", "Ford"), ("chevy", "Chevrolet"), ("vw", "Volkswagen"), ("benz", "Mercedes-Benz"),
        ("mercedes", "Mercedes-Benz"), ("infinity", "INFINITI"), ("land r", "Land Rover"), ("used 2022 ford", "Ford"),
        ("ford mustang", "Ford"), ("mustang ford", "Ford"), ("camry toyota 2022", "Toyota"), ("black ford", "Ford"),
        ("c hr toyota", "Toyota"), ("c300 mercedes", "Mercedes-Benz"), ("c300 benz", "Mercedes-Benz"), ("wraith rolls", "Rolls-Royce"),
        ("giulia alfa", "Alfa Romeo"), ("db11 aston", "Aston Martin"), ("evoque land rover black", "Land Rover"),
        ("silverado chevy", "Chevrolet"), ("rolls", "Rolls-Royce"), ("to", "Toyota")])
    def test_makes_match_before_anything_is_loaded(self, visor, typed, make):
        assert _suggested(typed)[0] == (make, None)
        assert not visor.calls

    def test_every_known_make_matches_itself(self, visor):
        for make in source_options.KNOWN_MAKES:
            assert _suggested(make)[0] == (make, None)

    def test_visors_spelling_wins_and_no_make_is_offered_twice(self, visor):
        visor.catalog = {"Mini": {"Cooper": []}, "RAM": {"1500": []}}
        _load_all(visor)
        assert _suggested("mini") == [("Mini", None), ("Mini", "Cooper")]
        assert _suggested("ram") == [("RAM", None), ("RAM", "1500")]

    @pytest.mark.parametrize("catalog,truncated", [({}, []), ({"Toyota": {"Camry": []}}, ["make"])])
    def test_a_make_missing_from_visors_list_still_matches(self, visor, catalog, truncated):
        visor.catalog, visor.truncated = catalog, truncated
        _load_all(visor)
        assert _suggested("ford") == [("Ford", None)]

    def test_makes_visor_does_not_list_come_after_real_models(self, visor):
        visor.catalog = {"Lexus": {"IS": []}, "Hyundai": {"Santa Fe": []}, "GMC": {"HUMMER EV": []}}
        _load_all(visor)
        assert _suggested("is") == [("Lexus", "IS"), ("Isuzu", None)]
        assert _suggested("sa")[0] == ("Hyundai", "Santa Fe")
        assert _suggested("hummer") == [("GMC", "HUMMER EV"), ("Hummer", None)]

    def test_visors_order_of_makes_wins(self, visor):
        visor.catalog = {"Maserati": {}, "Mazda": {}, "Honda": {}, "Hyundai": {}, "Ford": {}, "FIAT": {}}
        _load_all(visor)
        assert _suggested("ma")[:2] == [("Maserati", None), ("Mazda", None)]

    def test_unlisted_makes_come_first_when_visors_list_was_cut_short(self, visor):
        visor.catalog, visor.truncated = {"Lexus": {"IS": []}}, ["make"]
        _load_all(visor)
        assert _suggested("is") == [("Isuzu", None), ("Lexus", "IS")]

    @pytest.mark.parametrize("typed,expected", [
        ("hummer ev pickup", [("GMC", "HUMMER EV"), ("Hummer", None)]),
        ("genesis coupe 2.0t", [("Hyundai", "Genesis Coupe"), ("Genesis", None)]),
        ("jetta smart", [("Volkswagen", "Jetta"), ("smart", None)]),
        ("jetta black ford", [("Volkswagen", "Jetta"), ("Ford", None)])])
    def test_a_named_make_never_hides_a_model(self, visor, typed, expected):
        visor.catalog = {"GMC": {"HUMMER EV": []}, "Hyundai": {"Genesis Coupe": []}, "Genesis": {"G80": []},
                         "Volkswagen": {"Jetta": []}}
        _load_all(visor)
        assert _suggested(typed) == expected

    def test_a_named_make_is_offered_among_many_models(self, visor):
        visor.catalog = {"Toyota": {f"Car {i}": [] for i in range(50)}}
        _load_all(visor)
        found = _suggested("car black ford")
        assert len(found) == 10 and found[-1] == ("Ford", None) and found[0] == ("Toyota", "Car 0")

    def test_make_last_with_models_loaded(self, visor):
        _load_all(visor)
        assert _suggested("mustang ford") == [("Ford", "Mustang")]
        assert _suggested("black ford") == [("Ford", None)]
        assert _suggested("toyota camry se") == [("Toyota", "Camry")]

    def test_an_unexpected_error_is_logged_and_makes_still_match(self, visor, monkeypatch, capsys):
        def fail(**_):
            raise RuntimeError("secret")
        monkeypatch.setattr(source_options, "_load", fail)
        _load_all(visor)
        assert "name loading stopped: RuntimeError\n" in capsys.readouterr().out
        assert _suggested("ford") == [("Ford", None)]

    def test_known_makes_are_not_sent_to_visor(self, visor):
        _load_all(visor)
        assert [p.get("make") for p in visor.paid()] == [None, *CATALOG]

    def test_calls_are_spaced_out(self, visor, monkeypatch):
        gaps = []
        monkeypatch.setattr(source_options, "INDEX_GAP_SECONDS", 2)
        monkeypatch.setattr(source_options.time, "sleep", gaps.append)
        _load_all(visor)
        assert gaps.count(2) == len(CATALOG)

    def test_no_thread_to_be_had(self, visor, monkeypatch):
        def fail(_):
            raise RuntimeError("can't start new thread")
        with monkeypatch.context() as m:
            m.setattr(source_options, "_run_in_background", fail)
            assert _get("/source/suggest?q=camry").json() == {"suggestions": [], "ready": False}
        _load_all(visor)
        assert _suggested("camry") == [("Toyota", "Camry")]

    def test_real_background_thread(self, visor, monkeypatch):
        monkeypatch.undo()
        monkeypatch.setenv("VISOR_API_KEY", KEY)
        monkeypatch.setattr("api.source.requests.get", visor.get)
        monkeypatch.setattr(source_options, "INDEX_GAP_SECONDS", 0)
        source_options.suggest("camry")
        for thread in threading.enumerate():
            if thread.name == "source-names":
                thread.join(10)
        assert source_options.suggest("camry") == {
            "suggestions": [{"make": "Toyota", "model": "Camry"}], "ready": True}


# ── cities ───────────────────────────────────────────────────────────────────

class TestCitySearch:

    def _params(self, visor, query):
        resp = _get(f"/source/search?make=toyota&{query}")
        assert resp.status_code == 200, resp.text
        return visor.calls[-1][1]

    def test_city_becomes_a_point(self, visor):
        params = self._params(visor, "city=miami&state=fl&radius=25")
        assert (round(params["latitude"], 1), round(params["longitude"], 1)) == (25.8, -80.2)
        assert params["radius"] == 25 and params["sort"] == "distance"
        assert "postal_code" not in params and "city" not in params and "state" not in params

    def test_zip_is_sent_as_before(self, visor):
        params = self._params(visor, "zip=33331")
        assert params["postal_code"] == "33331"
        assert "latitude" not in params and "longitude" not in params

    @pytest.mark.parametrize("query", [
        "city=Miami", "state=FL", "zip=", "zip=33331&city=Miami&state=FL", "zip=33331&state=FL",
        "city=&state=FL", "city=Miami&state=Florida", "city=Miami&state=F1", "zip=&city=Miami&state=FL"])
    def test_incomplete_or_mixed_location_is_422_and_free(self, visor, query):
        assert _get(f"/source/search?make=toyota&{query}").status_code == 422
        assert not visor.calls

    @pytest.mark.parametrize("city,state", [("Edison", "NJ"), ("Brooklyn", "NY"), ("Miami", "ZZ"), ("!!", "FL")])
    def test_unknown_city_is_422_free_and_not_counted(self, visor, monkeypatch, city, state):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        resp = _get(f"/source/search?make=toyota&city={city}&state={state}")
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "source_city_not_found"
        assert not visor.calls
        assert _get("/source/search?make=toyota&zip=33331").status_code == 200

    def test_city_search_counts_as_one_search(self, visor, monkeypatch):
        monkeypatch.setenv("SOURCE_USER_DAILY_LIMIT", "1")
        self._params(visor, "city=Miami&state=FL")
        assert _get("/source/search?make=toyota&city=Miami&state=FL").status_code == 429


class TestPlaces:

    @pytest.mark.parametrize("city,state,lat,lon", [
        ("New York", "NY", 40.7, -73.9), ("Nashville", "TN", 36.2, -86.8),
        ("Louisville", "KY", 38.2, -85.6), ("Lexington", "KY", 38.0, -84.5),
        ("Indianapolis", "IN", 39.8, -86.1), ("Honolulu", "HI", 21.3, -157.8),
        ("Boise", "ID", 43.6, -116.2), ("Augusta", "GA", 33.4, -82.1),
        ("Ventura", "CA", 34.3, -119.3), ("Carson City", "NV", 39.2, -119.7),
        ("Canon City", "CO", 38.4, -105.2), ("saint louis", "mo", 38.6, -90.2),
        ("St. Louis", "MO", 38.6, -90.2), ("ft lauderdale", "FL", 26.1, -80.1),
        ("Coeur d Alene", "ID", 47.7, -116.8), ("Washington", "DC", 38.9, -77.0),
        ("New York City", "NY", 40.7, -73.9),
        ("Spring Hill", "FL", 28.5, -82.5), ("Springhill", "FL", 30.7, -86.9),
        ("Lake View", "TX", 29.5, -101.0), ("Lakeview", "TX", 34.7, -100.7),
        # Coastal cities, where the middle of the city limits can be out at sea.
        ("San Francisco", "CA", 37.77, -122.42), ("Galveston", "TX", 29.30, -94.79),
        ("Corpus Christi", "TX", 27.80, -97.40), ("Anchorage", "AK", 61.22, -149.90),
        ("New Orleans", "LA", 29.95, -90.07), ("Juneau", "AK", 58.30, -134.30),
        ("Los Angeles", "CA", 34.05, -118.24), ("San Diego", "CA", 32.72, -117.16),
        ("Seattle", "WA", 47.61, -122.33), ("Boston", "MA", 42.36, -71.06),
        ("Tampa", "FL", 27.95, -82.46), ("St. Petersburg", "FL", 27.77, -82.64),
        ("Miami Beach", "FL", 25.79, -80.13), ("Key West", "FL", 24.56, -81.78),
        ("Norfolk", "VA", 36.85, -76.29), ("Oakland", "CA", 37.80, -122.27),
        ("Mobile", "AL", 30.69, -88.04), ("Chicago", "IL", 41.88, -87.63),
        ("Milwaukee", "WI", 43.04, -87.91), ("Cleveland", "OH", 41.50, -81.69)])
    def test_find(self, city, state, lat, lon):
        place = places.find(city, state)
        assert abs(place.latitude - lat) < 0.12 and abs(place.longitude - lon) < 0.15

    def test_same_name_in_one_state_is_the_real_city(self):
        assert places.find("Burbank", "CA").incorporated
        assert places.find("Paradise", "CA").incorporated

    def test_one_place_with_two_names_is_offered_once(self):
        names = [c["city"] for c in places.suggest("new york") if c["state"] == "NY"]
        assert names == ["New York", "New York Mills"]

    def test_every_row_is_a_us_point_with_a_plain_name(self):
        rows = [place for _, place in places._get_index().rows]
        assert len(rows) > 32000
        assert len({p.state for p in rows}) == 52  # 50 states, DC, PR
        for p in rows:
            assert 17 < p.latitude < 72 and (-180 < p.longitude < -64 or p.longitude > 172), p
            assert not p.name.endswith((" CDP", " city", " town", " village", " borough",
                                        "(balance)", " government")), p

    @pytest.mark.parametrize("typed,first", [
        ("mia", "Miami FL"), ("new y", "New York NY"), ("nash", "Nashville TN"), ("los a", "Los Angeles CA"),
        ("st lou", "St. Louis MO"), ("saint lou", "St. Louis MO"), ("ft w", "Fort Worth TX"),
        ("springfield, il", "Springfield IL"), ("springfield il", "Springfield IL"),
        ("davie", "Davie FL"), ("PORTLAND, m", "Portland ME"),
        ("miami florida", "Miami FL"), ("springfield, illinois", "Springfield IL"),
        ("raleigh north carolina", "Raleigh NC"), ("washington d.c.", "Washington DC"),
        ("new york city", "New York City NY")])
    def test_suggest(self, visor, typed, first):
        resp = _get(f"/source/cities?q={typed}")
        assert resp.headers["cache-control"] == "no-store"
        cities = resp.json()["cities"]
        assert f"{cities[0]['city']} {cities[0]['state']}" == first
        assert not visor.calls and not visor.background

    @pytest.mark.parametrize("typed,expected", [
        ("spring", "Spring TX"), ("arlington", "Arlington VA"), ("nash", "Nash TX"),
        ("port or", "Port Orange FL")])
    def test_suggest_includes(self, typed, expected):
        assert expected in [f"{c['city']} {c['state']}" for c in places.suggest(typed)]

    def test_empty_desert_does_not_outrank_a_city(self):
        # Hayfork is a larger area than Hayward, with about 2,000 people.
        assert places.suggest("hay")[0] == {"city": "Hayward", "state": "CA"}

    def test_suggest_in_one_state(self):
        cities = _get("/source/cities?q=spring&state=fl").json()["cities"]
        assert cities and {c["state"] for c in cities} == {"FL"}

    @pytest.mark.parametrize("typed", ["", "m", "zzzz", ",", ", fl", "!!"])
    def test_no_suggestions(self, typed):
        assert _get(f"/source/cities?q={typed}").json() == {"cities": []}

    def test_at_most_ten_and_no_repeats(self):
        cities = _get("/source/cities?q=st").json()["cities"]
        assert len(cities) == 10 == len({(c["city"], c["state"]) for c in cities})

    def test_every_suggestion_can_be_searched(self):
        for typed in ("sa", "st", "la", "o'", "wh", "ca", "port"):
            for c in places.suggest(typed):
                assert places.find(c["city"], c["state"]) is not None
