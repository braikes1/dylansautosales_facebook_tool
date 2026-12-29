# api/test_scrape_endpoints.py
#
# In-process regression suite for the two scrape endpoints, /fb/scrape_url and
# /fb/extract_html. These run the REAL app from api/main.py through TestClient —
# routing, auth, VIN matching, key mapping and gallery extraction are all the
# endpoint's own code, never a copy of it. Only the paid third-party calls are
# mocked (FireCrawl via api.main.requests, OpenAI via api.main.client), so this
# suite is free and fast and is meant to be run on every change.
#
# This replaces the old regression_test.py, which duplicated scrape_url's logic
# instead of calling it and therefore could not catch a regression in it (see
# docs/STATE.md — it reported PASS on a URL that 404s through the real endpoint).
# Live dealer-site coverage now lives in api/live_smoke.py, which costs real
# money and is run manually.
#
# Run: python -m pytest api/test_scrape_endpoints.py -v   (from the repo ROOT)

import os

os.environ.setdefault("SUPABASE_URL", "https://fake.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "fake-service-key")
os.environ.setdefault("JWT_SECRET", "test-secret-32-chars-long-padded!!")
os.environ.setdefault("OPENAI_API_KEY", "fake-openai-key")
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_fakekey")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_fakesecret")
os.environ.setdefault("FIRECRAWL_API_KEY", "fc-fake-key")

import json
from unittest.mock import MagicMock, patch

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from api.main import app
    return TestClient(app)


def _users_db(tier="standard", error=None):
    """Mock Supabase holding one user row with the given LIVE tier."""
    sb = MagicMock()
    execute = sb.table.return_value.select.return_value.eq.return_value.execute
    if error is not None:
        execute.side_effect = error
    else:
        execute.return_value.data = [] if tier is None else [{"tier": tier}]
    return sb


@pytest.fixture(autouse=True)
def _paid_user_in_db():
    """Both pull endpoints re-read the live tier. Default every test in this
    file to a paying user; the paywall tests below override it."""
    with patch("api.main.supabase", _users_db("standard")):
        yield


def _auth(email="user@test.com", tier="standard"):
    token = pyjwt.encode({"email": email, "tier": tier, "exp": 4102444800},
                         os.environ["JWT_SECRET"], algorithm="HS256")
    return {"Authorization": f"Bearer {token}"}


# -- FireCrawl doubles -------------------------------------------------------

# A DealerInspire-style VDP URL: the VIN sits in the slug, so scrape_url can
# parse it out and must match on it. Mirrors the Holman canary shape.
VIN_URL = ("https://www.holmanhonda.com/inventory/"
           "new-2026-honda-civic-sedan-lx-fwd-4d-sedan-2hgfe2f26th600118/")
VIN_IN_URL = "2HGFE2F26TH600118"

# A Dealer.com-style VDP URL: opaque hash id, no VIN anywhere in the path.
# Mirrors the Taverna sentinel shape.
HASH_URL = ("https://www.tavernachryslerdodgejeepramfiat.com/used/Chrysler/"
            "2019-Chrysler-Pacifica-a3b2a805ac184121ce021fae2884b994.htm")


def _vehicle(vin=VIN_IN_URL, **over):
    v = {
        "year": "2026", "make": "Honda", "model": "Civic Sedan",
        "trim": "LX FWD", "price": "$26,045", "mileage": "12 miles",
        "vin": vin, "exterior_color": "Meteorite Gray Metallic",
        "interior_color": "Black", "description": "A sharp commuter sedan.",
        "images": ["https://cdn.example/car1.jpg", "https://cdn.example/car2.jpg"],
        "condition": "New", "body_type": "Sedan", "fuel_type": "Gasoline",
    }
    v.update(over)
    return v


def _fc_response(vehicles=None, raw_html="", ok=True, status=200,
                 text="", payload=None):
    """Stand-in for the requests.Response FireCrawl hands back."""
    resp = MagicMock()
    resp.ok = ok
    resp.status_code = status
    resp.text = text
    if payload is None:
        payload = {"data": {"markdown": "# vehicle",
                            "rawHtml": raw_html,
                            "json": {"vehicles": vehicles
                                        if vehicles is not None else [_vehicle()]}}}
    resp.json.return_value = payload
    return resp


def _scrape(client, fc_resp, *, url=VIN_URL, vin=None, headers=None):
    """POST /fb/scrape_url with FireCrawl stubbed. Returns (response, requests_mock)."""
    reqs = MagicMock()
    reqs.post.return_value = fc_resp
    body = {"url": url}
    if vin is not None:
        body["vin"] = vin
    with patch("api.main.requests", reqs):
        r = client.post("/fb/scrape_url", json=body,
                        headers=_auth() if headers is None else headers)
    return r, reqs


def _wis_html(n=33, host="pictures.dealer.com"):
    """The Dealer.com photo blob that _extract_dealercom_gallery reads out of rawHtml."""
    imgs = [{"alt": "photo %d" % i, "id": str(i), "provider": "dealer",
             "title": "", "uri": "https://%s/v2/full/%d.jpg" % (host, i)}
            for i in range(n)]
    return ('<script>window.DDC={"wisVehicle":{"images":'
            + json.dumps(imgs) + ',"vin":"X"}};</script>')


def _dealeron_html(ip=48, sp=21, vin=VIN_IN_URL, dealer_id="19146",
                   thumbs=True, others=()):
    """A DealerOn VDP's photo markup, as _extract_dealeron_gallery sees it.

    Every gallery photo appears ONLY as a root-relative /inventoryphotos/...
    path repeated across responsive srcset width variants — never as an
    absolute URL — which is why the llm-extract fallback (startswith("http"))
    drops the whole set. `thumbs`/`others` reproduce the similar-vehicles
    carousel, whose photos use an extra /thumbs/ segment and belong to other
    VINs. Mirrors hustoncadillac.com.
    """
    def _variants(path):
        return ('<img src="%s" srcset="%s?bg-color=FFFFFF&width=400 400w,'
                '%s?bg-color=FFFFFF&width=800 800w">' % (path, path, path))

    v = vin.lower()
    parts = []
    for i in range(1, ip + 1):
        parts.append(_variants("/inventoryphotos/%s/%s/ip/%d.jpg" % (dealer_id, v, i)))
    for i in range(1, sp + 1):
        parts.append(_variants("/inventoryphotos/%s/%s/sp/%d.jpg" % (dealer_id, v, i)))
    if thumbs:
        parts.append(_variants("/inventoryphotos/%s/%s/ip/thumbs/1.jpg" % (dealer_id, v)))
    for other in others:
        parts.append(_variants(
            "/inventoryphotos/%s/%s/ip/thumbs/1.jpg" % (dealer_id, other.lower())))
    return "<html><body>" + "".join(parts) + "</body></html>"


# -- OpenAI doubles (for /fb/extract_html) ------------------------------------

def _chat(content):
    resp = MagicMock()
    resp.choices = [MagicMock(message=MagicMock(content=content))]
    return resp


FIELDS_JSON = json.dumps({
    "Mileage": "54,233 miles", "VIN": VIN_IN_URL, "Year": "2019",
    "Make": "Chrysler", "Model": "Pacifica", "Price": "$21,998",
    "Interior Color": "Black", "Exterior Color": "Billet Silver",
    "Body Type": "Van", "Description": "A roomy family hauler.",
})


def _extract(client, *, fields=FIELDS_JSON, images_out=None,
             fields_error=None, images_error=None,
             candidates=None, headers=None):
    """POST /fb/extract_html with both LLM calls stubbed."""
    oai = MagicMock()
    calls = []

    def _create(**kw):
        calls.append(kw)
        # First call is the fields prompt, second is the image-picker prompt.
        if len(calls) == 1:
            if fields_error:
                raise fields_error
            return _chat(fields)
        if images_error:
            raise images_error
        return _chat(json.dumps({"images": images_out or []}))

    oai.chat.completions.create.side_effect = _create

    body = {"url": HASH_URL,
            "html": "<html><body><h1>2019 Chrysler Pacifica</h1></body></html>"}
    if candidates is not None:
        body["images"] = candidates

    with patch("api.main.client", oai):
        r = client.post("/fb/extract_html", json=body,
                        headers=_auth() if headers is None else headers)
    return r, calls


# ---------------------------------------------------------------------------
# /fb/scrape_url — auth
# ---------------------------------------------------------------------------

class TestScrapeUrlAuth:

    def test_no_auth_header_is_401_and_never_calls_firecrawl(self, client):
        reqs = MagicMock()
        with patch("api.main.requests", reqs):
            r = client.post("/fb/scrape_url", json={"url": VIN_URL})
        assert r.status_code == 401
        reqs.post.assert_not_called()

    def test_garbage_token_is_401_and_never_calls_firecrawl(self, client):
        reqs = MagicMock()
        with patch("api.main.requests", reqs):
            r = client.post("/fb/scrape_url", json={"url": VIN_URL},
                            headers={"Authorization": "Bearer not-a-jwt"})
        assert r.status_code == 401
        reqs.post.assert_not_called()

    def test_token_signed_with_wrong_secret_is_401(self, client):
        bad = pyjwt.encode({"email": "u@test.com", "tier": "standard"},
                           "some-other-secret", algorithm="HS256")
        reqs = MagicMock()
        with patch("api.main.requests", reqs):
            r = client.post("/fb/scrape_url", json={"url": VIN_URL},
                            headers={"Authorization": "Bearer " + bad})
        assert r.status_code == 401
        reqs.post.assert_not_called()


# ---------------------------------------------------------------------------
# /fb/scrape_url — VIN matching (the fix regression_test.py could not exercise)
# ---------------------------------------------------------------------------

class TestScrapeUrlVinMatching:

    def test_vin_in_url_picks_the_matching_vehicle_not_the_first(self, client):
        """The VIN parsed out of the URL must select the vehicle, even when
        FireCrawl returns a different one first."""
        other = _vehicle(vin="1HGCM82633A004352", make="Toyota", model="Camry")
        r, _ = _scrape(client, _fc_response([other, _vehicle()]))
        assert r.status_code == 200
        assert r.json()["VIN"] == VIN_IN_URL
        assert r.json()["Make"] == "Honda"

    def test_vin_mismatch_is_404_naming_the_expected_vin(self, client):
        """A sold/expired listing serving a different vehicle must error loudly
        rather than silently returning vehicles[0].

        The mismatching VIN here is the real one observed on the stale Holman
        canary (docs/STATE.md): same model year and plant, different serial, so
        it shares the first 7 characters with the expected VIN. Comparison has
        to be over the whole 17 — a prefix match would call this a hit."""
        stale = _vehicle(vin="2HGFE2F51TH607925", model="Civic Sedan")
        r, _ = _scrape(client, _fc_response([stale]))
        assert r.status_code == 404
        assert VIN_IN_URL in r.json()["detail"]

    def test_a_vin_differing_only_in_the_last_character_is_a_mismatch(self, client):
        near_miss = VIN_IN_URL[:-1] + ("9" if VIN_IN_URL[-1] != "9" else "1")
        r, _ = _scrape(client, _fc_response([_vehicle(vin=near_miss)]))
        assert r.status_code == 404

    def test_client_supplied_vin_wins_over_the_url_vin(self, client):
        wanted = "1HGCM82633A004352"
        r, _ = _scrape(client,
                       _fc_response([_vehicle(), _vehicle(vin=wanted, make="Acura")]),
                       vin=wanted)
        assert r.status_code == 200
        assert r.json()["VIN"] == wanted
        assert r.json()["Make"] == "Acura"

    def test_client_supplied_vin_is_matched_case_insensitively(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(vin=VIN_IN_URL)]),
                       vin=VIN_IN_URL.lower())
        assert r.status_code == 200
        assert r.json()["VIN"] == VIN_IN_URL

    def test_url_without_a_vin_falls_back_to_first_vehicle(self, client):
        """Dealer.com URLs carry an opaque hash, not a VIN — that is not an
        error, and the pre-existing vehicles[0] behavior must be preserved."""
        first = _vehicle(vin="3C4NJDBN2TT198610", make="Chrysler", model="Pacifica")
        r, _ = _scrape(client, _fc_response([first, _vehicle()]), url=HASH_URL)
        assert r.status_code == 200
        assert r.json()["Make"] == "Chrysler"


# ---------------------------------------------------------------------------
# /fb/scrape_url — upstream failures
# ---------------------------------------------------------------------------

class TestScrapeUrlUpstreamFailures:

    def test_firecrawl_http_error_becomes_502(self, client):
        r, _ = _scrape(client, _fc_response(ok=False, status=429, text="rate limited"))
        assert r.status_code == 502
        assert "429" in r.json()["detail"]

    def test_missing_extract_key_becomes_502(self, client):
        r, _ = _scrape(client, _fc_response(payload={"data": {"markdown": "x"}}))
        assert r.status_code == 502

    def test_empty_vehicles_list_becomes_404(self, client):
        r, _ = _scrape(client, _fc_response([]))
        assert r.status_code == 404
        assert "no vehicles" in r.json()["detail"].lower()

    def test_firecrawl_is_asked_for_rawhtml_markdown_and_extract(self, client):
        """rawHtml is what the Dealer.com gallery fix reads; dropping it from the
        request would silently regress photo counts back to the LLM subset.

        The key is pinned here rather than left to the module-level setdefault:
        test_scrape.py sorts earlier and calls load_dotenv(api/.env) at import,
        so by collection time os.environ already holds the developer's REAL
        FireCrawl key. Asserting against it would make this test order-dependent
        and would print a live credential into the failure diff."""
        with patch.dict(os.environ, {"FIRECRAWL_API_KEY": "fc-fake-key"}):
            r, reqs = _scrape(client, _fc_response(raw_html=_wis_html()))
        assert r.status_code == 200
        sent = reqs.post.call_args.kwargs["json"]
        # Firecrawl v2: the structured-extract request is a {"type": "json"}
        # object inside formats, and the endpoint is /v2/scrape.
        assert reqs.post.call_args.args[0] == "https://api.firecrawl.dev/v2/scrape"
        str_formats = {f for f in sent["formats"] if isinstance(f, str)}
        json_formats = [f for f in sent["formats"] if isinstance(f, dict)]
        assert str_formats == {"markdown", "rawHtml"}
        assert len(json_formats) == 1 and json_formats[0]["type"] == "json"
        assert "extract" not in sent
        assert sent["url"] == VIN_URL
        assert "vehicles" in json_formats[0]["schema"]["properties"]
        hdrs = reqs.post.call_args.kwargs["headers"]
        assert hdrs["Authorization"] == "Bearer fc-fake-key"

    @pytest.mark.parametrize("url", [
        VIN_URL,
        HASH_URL,
        # waitFor domain: its payload is built on a separate branch.
        "https://www.toyotaofhollywood.com/vehicle/New/2026/Toyota/Camry/4T1DAACK0TU741453/",
    ])
    def test_firecrawl_cache_is_off(self, client, url):
        """Firecrawl v2 serves a cached page up to 2 days old unless maxAge is
        0 (v1 never cached). A cached page can show a sold car or an old price."""
        _, reqs = _scrape(client, _fc_response([]), url=url)
        sent = reqs.post.call_args.kwargs["json"]
        assert "maxAge" in sent
        assert sent["maxAge"] == 0

    @pytest.mark.parametrize("url", [
        VIN_URL,
        HASH_URL,
        "https://www.toyotaofhollywood.com/vehicle/New/2026/Toyota/Camry/4T1DAACK0TU741453/",
    ])
    def test_firecrawl_proxy_is_basic(self, client, url):
        """v1 used the basic proxy. v2 defaults to "auto", which can retry with
        the costlier enhanced proxy, so basic is pinned explicitly."""
        _, reqs = _scrape(client, _fc_response([]), url=url)
        sent = reqs.post.call_args.kwargs["json"]
        assert sent.get("proxy") == "basic"


# ---------------------------------------------------------------------------
# /fb/scrape_url — field mapping
# ---------------------------------------------------------------------------

# The contract panel.js and facebook_fill.js consume (CLAUDE.md: both endpoints
# return the same Title-Case dict).
EXPECTED_KEYS = {
    "Mileage", "VIN", "Year", "Make", "Model", "Price", "Interior Color",
    "Exterior Color", "Body Type", "Description", "Condition", "Fuel Type",
    "images",
}


class TestScrapeUrlFieldMapping:

    def test_returns_the_full_title_case_contract(self, client):
        r, _ = _scrape(client, _fc_response())
        assert r.status_code == 200
        assert set(r.json().keys()) == EXPECTED_KEYS

    def test_lowercase_firecrawl_keys_are_mapped_to_title_case(self, client):
        r, _ = _scrape(client, _fc_response())
        body = r.json()
        assert body["Exterior Color"] == "Meteorite Gray Metallic"
        assert body["Interior Color"] == "Black"
        assert body["Body Type"] == "Sedan"
        assert body["Price"] == "$26,045"
        assert body["Condition"] == "New"

    def test_body_type_suffix_is_stripped_from_model(self, client):
        """'Civic Sedan' -> 'Civic'; Facebook's Model field rejects the suffix."""
        r, _ = _scrape(client, _fc_response())
        assert r.json()["Model"] == "Civic"

    def test_suffix_stripping_leaves_a_clean_model_alone(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(model="4Runner")]))
        assert r.json()["Model"] == "4Runner"

    def test_blank_fuel_type_defaults_to_gasoline(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(fuel_type="")]))
        assert r.json()["Fuel Type"] == "Gasoline"

    def test_explicit_fuel_type_is_preserved(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(fuel_type="Electric")]))
        assert r.json()["Fuel Type"] == "Electric"

    def test_missing_fields_become_empty_strings_not_null(self, client):
        v = _vehicle()
        del v["interior_color"]
        v["description"] = None
        r, _ = _scrape(client, _fc_response([v]))
        body = r.json()
        assert body["Interior Color"] == ""
        assert body["Description"] == ""

    def test_whitespace_is_stripped_from_values(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(price="  $26,045  ")]))
        assert r.json()["Price"] == "$26,045"


# ---------------------------------------------------------------------------
# /fb/scrape_url — Dealer.com gallery extraction
# ---------------------------------------------------------------------------

class TestScrapeUrlGallery:

    def test_wisvehicle_blob_supplies_the_full_gallery(self, client):
        """The embedded blob has all 33 photos; the LLM only saw 2. The blob wins."""
        r, _ = _scrape(client, _fc_response(raw_html=_wis_html(33)), url=HASH_URL)
        imgs = r.json()["images"]
        assert len(imgs) == 33
        assert imgs[0] == "https://pictures.dealer.com/v2/full/0.jpg"

    def test_pages_without_the_blob_fall_back_to_llm_images(self, client):
        r, _ = _scrape(client, _fc_response(raw_html="<html><body>no blob</body></html>"))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]

    def test_missing_rawhtml_entirely_falls_back_to_llm_images(self, client):
        payload = {"data": {"markdown": "x",
                            "json": {"vehicles": [_vehicle()]}}}
        r, _ = _scrape(client, _fc_response(payload=payload))
        assert len(r.json()["images"]) == 2

    def test_non_http_llm_image_entries_are_dropped(self, client):
        v = _vehicle(images=["https://cdn.example/ok.jpg", "/relative.jpg",
                             "data:image/png;base64,AAA", None, 12])
        r, _ = _scrape(client, _fc_response([v]))
        assert r.json()["images"] == ["https://cdn.example/ok.jpg"]

    def test_gallery_host_is_not_pinned(self, client):
        """Taverna serves images.dealer.com, others pictures.dealer.com — a host
        filter here would silently drop one dealer group's photos."""
        r, _ = _scrape(client,
                       _fc_response(raw_html=_wis_html(5, host="images.dealer.com")),
                       url=HASH_URL)
        assert len(r.json()["images"]) == 5

    def test_duplicate_gallery_uris_are_collapsed_in_order(self, client):
        dupes = [{"uri": "https://pictures.dealer.com/a.jpg"},
                 {"uri": "https://pictures.dealer.com/b.jpg"},
                 {"uri": "https://pictures.dealer.com/a.jpg"}]
        html = '<script>{"wisVehicle":{"images":' + json.dumps(dupes) + '}}</script>'
        r, _ = _scrape(client, _fc_response(raw_html=html), url=HASH_URL)
        assert r.json()["images"] == ["https://pictures.dealer.com/a.jpg",
                                      "https://pictures.dealer.com/b.jpg"]

    def test_a_longer_images_array_before_wisvehicle_is_ignored(self, client):
        """Only an array that FOLLOWS the wisVehicle marker counts. Other
        'images' arrays on the page (ad templates, related vehicles) must not
        win, even when they are longer."""
        stray = [{"uri": "https://ads.example/banner%d.jpg" % i} for i in range(50)]
        html = ('<script>{"promo":{"images":' + json.dumps(stray) + '}}</script>'
                + "<!--" + ("x" * 8000) + "-->"
                + _wis_html(3))
        r, _ = _scrape(client, _fc_response(raw_html=html), url=HASH_URL)
        imgs = r.json()["images"]
        assert len(imgs) == 3
        assert all("dealer.com" in u for u in imgs)

    def test_a_longer_images_array_beyond_the_window_after_wisvehicle_is_ignored(self, client):
        """The proximity window is the other half of the guard: an 'images'
        array sitting after the marker but far past it belongs to some other
        component, and must lose to the real gallery even though it is longer.
        Without the window cap, whichever array on the page is longest wins."""
        stray = [{"uri": "https://ads.example/banner%d.jpg" % i} for i in range(50)]
        html = (_wis_html(3)
                + "<!--" + ("x" * 8000) + "-->"
                + '<script>{"related":{"images":' + json.dumps(stray) + '}}</script>')
        r, _ = _scrape(client, _fc_response(raw_html=html), url=HASH_URL)
        imgs = r.json()["images"]
        assert len(imgs) == 3
        assert all("dealer.com" in u for u in imgs)


# ---------------------------------------------------------------------------
# /fb/scrape_url — DealerOn galleries (relative inventoryphotos paths)
# ---------------------------------------------------------------------------

class TestScrapeUrlDealerOnGallery:

    def test_relative_inventoryphotos_paths_supply_the_full_gallery(self, client):
        """48 interior/exterior + 21 studio = the 69 the carousel shows. The
        llm-extract list only had 2, and could never carry these at all since
        they are relative."""
        r, _ = _scrape(client, _fc_response(raw_html=_dealeron_html(48, 21)))
        imgs = r.json()["images"]
        assert len(imgs) == 69
        assert imgs[0] == ("https://www.holmanhonda.com/inventoryphotos/19146/"
                           "2hgfe2f26th600118/ip/1.jpg")

    def test_absolute_urls_are_built_from_the_request_origin(self, client):
        """The paths are root-relative, so the origin has to come from the URL
        the client asked for — there is no host in the markup to read."""
        r, _ = _scrape(client, _fc_response(raw_html=_dealeron_html(2, 0)))
        assert all(u.startswith("https://www.holmanhonda.com/inventoryphotos/")
                   for u in r.json()["images"])

    def test_gallery_is_ordered_ip_then_sp_each_numerically(self, client):
        """Not lexicographic: photo 2 must precede photo 10, and the
        interior/exterior set precedes the studio set (ip/1 is what the page
        itself advertises as rel=image_src)."""
        imgs = _scrape(client, _fc_response(raw_html=_dealeron_html(12, 3)))[0].json()["images"]
        tail = [u.rsplit("/inventoryphotos/19146/2hgfe2f26th600118/", 1)[1] for u in imgs]
        assert tail[:4] == ["ip/1.jpg", "ip/2.jpg", "ip/3.jpg", "ip/4.jpg"]
        assert tail[11:] == ["ip/12.jpg", "sp/1.jpg", "sp/2.jpg", "sp/3.jpg"]

    def test_thumbnail_variants_are_excluded(self, client):
        """.../ip/thumbs/1.jpg is a carousel thumbnail, not a gallery photo."""
        imgs = _scrape(client, _fc_response(raw_html=_dealeron_html(3, 0, thumbs=True)))[0].json()["images"]
        assert len(imgs) == 3
        assert not any("/thumbs/" in u for u in imgs)

    def test_other_vehicles_photos_on_the_page_are_excluded(self, client):
        """A VDP also carries a similar-vehicles carousel. Attaching those to
        this listing would show the customer a different car."""
        html = _dealeron_html(4, 0, others=("1GYKNCR45TZ117357", "1GYKNBR41TZ110769"))
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert len(imgs) == 4
        assert all("2hgfe2f26th600118" in u for u in imgs)

    def test_expected_vin_absent_from_the_page_falls_back_rather_than_guessing(self, client):
        """If the only photos on the page belong to some other vehicle, return
        nothing from this path instead of mislabelling them as this listing's."""
        html = _dealeron_html(6, 2, vin="1GYKNCR45TZ117357", thumbs=False)
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]

    def test_url_without_a_vin_uses_the_ai_results_vin(self, client):
        """Some platforms put no VIN in the URL. The listing is then the AI's
        first vehicle, so its VIN picks the photos: never the largest set on
        the page, which here belongs to another car."""
        html = (_dealeron_html(8, 0, vin="1GYKNCR45TZ117357", thumbs=False)
                + _dealeron_html(3, 0, thumbs=False))
        r, _ = _scrape(client, _fc_response(raw_html=html), url=HASH_URL)
        assert r.json()["VIN"] == VIN_IN_URL
        imgs = r.json()["images"]
        assert len(imgs) == 3
        assert all("/%s/" % VIN_IN_URL.lower() in u for u in imgs)

    @pytest.mark.parametrize("ai_vin", ["", None, "N/A"])
    def test_no_vin_anywhere_skips_the_reader(self, client, capsys, ai_vin):
        html = _dealeron_html(8, 0, vin="1GYKNCR45TZ117357", thumbs=False)
        r, _ = _scrape(client, _fc_response([_vehicle(vin=ai_vin)], raw_html=html), url=HASH_URL)
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]
        assert "tried=dealeron-inventoryphotos:no-vin," in capsys.readouterr().out

    def test_absurdly_long_photo_number_does_not_crash(self, client):
        """int() raises ValueError above 4,300 digits."""
        html = _dealeron_html(3, 0) + (
            '<img src="/inventoryphotos/19146/%s/ip/%s.jpg">' % (VIN_IN_URL.lower(), "9" * 5000))
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert r.status_code == 200
        assert len(r.json()["images"]) == 3

    @pytest.mark.parametrize("base", [
        "https://evil.test", "//evil.test", "https://evil.test/x", "http://www.holmanhonda.com",
        "https://www.holmanhonda.com.evil.test", "https://www.holmanhonda.com@evil.test",
        "https://" + "a" * 300 + ".test",
    ])
    def test_photo_on_the_wrong_host_is_rejected(self, client, base):
        """Not returned, and not rebuilt on the dealer's host either."""
        path = "/inventoryphotos/19146/%s/ip/%%d.jpg" % VIN_IN_URL.lower()
        html = ('<img src="%s">' % (base + path % 1)        # bad copy first, good copy below
                + '<img src="%s">' % (base + path % 9)      # only ever on the wrong host
                + _dealeron_html(3, 0))
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == ["https://www.holmanhonda.com" + path % i for i in (1, 2, 3)]

    def test_absolute_photos_on_the_dealers_own_host_are_kept(self, client):
        """Most photos on the real pages are written this way."""
        html = _dealeron_html(4, 0).replace('"/inventoryphotos', '"https://www.holmanhonda.com/inventoryphotos')
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert len(imgs) == 4
        assert all(u.startswith("https://www.holmanhonda.com/inventoryphotos/") for u in imgs)

    @staticmethod
    def _www_page(photos, host="www.holmanhonda.com", count=30):
        """As on the real DealerOn pages: photo 1 is root-relative, the rest are
        absolute on `host`."""
        path = "/inventoryphotos/19146/%s/ip/%%d.jpg" % VIN_IN_URL.lower()
        return ('<div data-image-count="%d"></div><img src="%s">' % (count, path % 1)
                + "".join('<img src="https://%s%s">' % (host, path % i)
                          for i in range(2, photos + 1)))

    @pytest.mark.parametrize("page_host, photo_host", [
        ("holmanhonda.com", "www.holmanhonda.com"),
        ("www.holmanhonda.com", "holmanhonda.com"),
        ("HolmanHonda.com", "WWW.holmanhonda.com"),
    ])
    def test_www_and_no_www_are_the_same_host(self, client, capsys, page_host, photo_host):
        """A link pasted without www. used to lose every photo but the relative
        one, and the AI's first 5 were returned instead of all 30."""
        r, _ = _scrape(client, _fc_response([_vehicle(images=_ai_list(5))],
                                            raw_html=self._www_page(30, photo_host)),
                       url=VIN_URL.replace("www.holmanhonda.com", page_host))
        imgs = r.json()["images"]
        assert len(imgs) == 30
        assert [int(u.rsplit("/", 1)[1][:-4]) for u in imgs] == list(range(1, 31))
        # The URL stays as the page wrote it.
        assert all(u.startswith("https://%s/" % photo_host) for u in imgs[1:])
        out = capsys.readouterr().out
        assert "[gallery] reader=dealeron-inventoryphotos photos=30 page_shows=30" in out
        assert "WARNING" not in out

    @pytest.mark.parametrize("bad_host", [
        "www.evil.test", "evil.test", "photos.holmanhonda.com", "www.www.holmanhonda.com",
        "wwwholmanhonda.com", "www.holmanhonda.com.evil.test", "www2.holmanhonda.com",
    ])
    def test_truly_different_host_is_still_dropped_without_www(self, client, bad_host):
        """Only one leading www. is ignored. Photos 2-10 are on the dealer's www.
        host and kept; photo 11 exists only on the other host and is dropped."""
        html = self._www_page(10, count=10) + (
            '<img src="https://%s/inventoryphotos/19146/%s/ip/11.jpg">' % (bad_host, VIN_IN_URL.lower()))
        imgs = _scrape(client, _fc_response(raw_html=html),
                       url=VIN_URL.replace("www.", ""))[0].json()["images"]
        assert len(imgs) == 10
        assert {u.split("/")[2] for u in imgs} == {"holmanhonda.com", "www.holmanhonda.com"}
        assert not any(u.endswith("/11.jpg") for u in imgs)

    def test_dealercom_blob_still_wins_when_both_are_present(self, client):
        """The Dealer.com path is unchanged and keeps priority; this one only
        runs when that blob is absent."""
        html = _wis_html(5) + _dealeron_html(40, 10)
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert len(imgs) == 5
        assert all("pictures.dealer.com" in u for u in imgs)

    def test_pages_with_neither_source_still_fall_back_to_llm_images(self, client):
        """Guards the untouched generic fallback: a page with no blob and no
        inventoryphotos paths behaves exactly as it did before this path."""
        r, _ = _scrape(client, _fc_response(raw_html="<html><body>nothing</body></html>"))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]

    def test_warns_when_fewer_photos_than_the_page_declares(self, client, capsys):
        """The hero counter says 12; only 10 photos are in the HTML."""
        html = ('<div class="hero-carousel__image-counter" data-image-count="12"></div>'
                + _dealeron_html(10, 0))
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert len(r.json()["images"]) == 10
        out = capsys.readouterr().out
        assert "[gallery] reader=dealeron-inventoryphotos photos=10 page_shows=12" in out
        assert "[gallery] WARNING reader=dealeron-inventoryphotos found 10 photos but the page shows 12" in out

    def test_no_warning_when_the_count_matches(self, client, capsys):
        html = '<div data-image-count="10"></div>' + _dealeron_html(10, 0)
        _scrape(client, _fc_response(raw_html=html))
        out = capsys.readouterr().out
        assert "page_shows=10" in out
        assert "WARNING" not in out

    def test_same_photo_in_different_case_is_one_photo(self, client):
        html = _dealeron_html(3, 0) + _dealeron_html(3, 0, vin=VIN_IN_URL.upper())
        assert len(_scrape(client, _fc_response(raw_html=html))[0].json()["images"]) == 3

    def test_non_https_page_falls_back_rather_than_returning_http_photos(self, client):
        """Photo URLs are built from the page's origin; only https is accepted."""
        r, _ = _scrape(client, _fc_response(raw_html=_dealeron_html(4, 0)),
                       url=VIN_URL.replace("https://", "http://"))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]


# ---------------------------------------------------------------------------
# /fb/scrape_url — Cars Commerce (DealerInspire) and Southeast Toyota galleries
# ---------------------------------------------------------------------------

def _cc_photo(i, vin=VIN_IN_URL, thumb=False):
    h = "%032x" % (0xabc000 + i)
    return ("https://vehicle-images.carscommerce.inc/b290-110012849/%s/%s%s.webp"
            % (vin, "thumbnails/large/" if thumb else "", h))


def _cc_html(n=24, vin=VIN_IN_URL, stock_slides=0, placeholder_slides=0, others=()):
    """A Cars Commerce VDP as the reader sees it: an og:image thumbnail first,
    then lazy gallery slides (data-src) numbered vehicle-image-N, generic
    stock-image slides at the end, and a similar-vehicles card per other VIN.
    Mirrors greenacresnissan.com (24 photos + 2 stock slides = 26)."""
    parts = ['<meta property="og:image" content="%s">' % _cc_photo(1, vin, thumb=True)]
    slot = 0
    for i in range(1, n + 1):
        slot += 1
        parts.append('<img src="data:image/gif;base64,R0lGOD" data-src="%s" '
                     'srcset="%s?w=400 400w" data-testid="vehicle-image-%d">'
                     % (_cc_photo(i, vin), _cc_photo(i, vin), slot))
    for i in range(stock_slides):
        slot += 1
        parts.append('<img data-src="https://vehicle-images.carscommerce.inc/stock-images/'
                     'nissan/%032x.webp" data-testid="vehicle-image-%d">' % (0xdef000 + i, slot))
    for _ in range(placeholder_slides):
        slot += 1
        parts.append('<img src="data:image/gif;base64,R0lGOD" data-testid="vehicle-image-%d">' % slot)
    for other in others:
        parts.append('<img src="%s">' % _cc_photo(1, other))
    return "<html><body>" + "".join(parts) + "</body></html>"


def _set_photo(name, vin=VIN_IN_URL):
    return ("https://portphotos.setoyota.com/portphoto/Processed/75442025/%s/%s_1024x768_%s_x.Jpeg"
            % (vin, name, vin))


def _set_html(angles=16, vin=VIN_IN_URL, oem_slides=25, oem_first=0):
    """A Southeast Toyota VDP slider: High + Low per angle, one interior, then
    OEM marketing slides on another host (`oem_first` of them before the car's
    photos). Each slide is an <img> inside its own <a data-src>. Mirrors
    toyotaofhollywood.com (33 own photos in a 58-slide slider)."""
    names = []
    for a in range(angles):
        names += ["Exterior/%d/High" % (a * 22), "Exterior/%d/Low" % (a * 22)]
    urls = [_set_photo(n, vin) for n in names]
    urls.append("https://portphotos.setoyota.com/portphoto/Processed/75442025/%s/"
                "Interior/INT_Interior_%s_y.Jpeg" % (vin, vin))
    oem = ["https://delivery-p1.adobeaemcloud.com/adobe/assets/urn:aaid:%d/as/image.png?width=1920" % k
           for k in range(oem_first + oem_slides)]
    parts = ['<a data-src="%s" data-fancybox="vdp-vehicle-images">'
             '<img src="%s" data-src="%s" id="vdp-slider-img-%d"></a>' % (u, u, u, slot)
             for slot, u in enumerate(oem[:oem_first] + urls + oem[oem_first:])]
    return "<html><body>" + "".join(parts) + "</body></html>", urls


class TestScrapeUrlCarsCommerceGallery:

    def test_full_gallery_in_page_order(self, client):
        r, _ = _scrape(client, _fc_response(raw_html=_cc_html(24)))
        imgs = r.json()["images"]
        assert imgs == [_cc_photo(i) for i in range(1, 25)]

    def test_thumbnail_copy_is_replaced_by_full_size_in_place(self, client):
        """Photo 1 first appears as the og:image thumbnail; it stays first but
        as the full-size URL, and is not counted twice."""
        imgs = _scrape(client, _fc_response(raw_html=_cc_html(3)))[0].json()["images"]
        assert imgs[0] == _cc_photo(1)
        assert not any("thumbnails/" in u for u in imgs)
        assert len(imgs) == 3

    def test_stock_images_and_other_cars_are_excluded(self, client, capsys):
        html = _cc_html(24, stock_slides=2, others=("5N1BT3BA2TC892841",))
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert len(imgs) == 24
        assert all(VIN_IN_URL in u and "stock-images" not in u for u in imgs)
        out = capsys.readouterr().out
        # 26 slides, 2 of them stock: the page shows 24 of this car.
        assert "[gallery] reader=cars-commerce photos=24 page_shows=24" in out
        assert "WARNING" not in out

    def test_warns_when_a_slide_has_no_readable_photo(self, client, capsys):
        """A lazy slide with only a placeholder still counts as a photo the
        page shows, so a shortfall is reported rather than hidden."""
        _scrape(client, _fc_response(raw_html=_cc_html(10, placeholder_slides=2)))
        out = capsys.readouterr().out
        assert "[gallery] WARNING reader=cars-commerce found 10 photos but the page shows 12" in out

    def test_slide_number_before_the_image_is_still_matched_to_it(self, client, capsys):
        """<img data-testid=... src=stock>: 30 stock slides are not this car's
        photos, whichever attribute comes first."""
        html = _cc_html(24) + "".join(
            '<img data-testid="vehicle-image-%d" src="https://vehicle-images.carscommerce.inc/'
            'stock-images/nissan/%032x.webp">' % (25 + i, i) for i in range(30))
        html += '<img data-testid="vehicle-image-1"><script src="https://cdn.other.test/a.js"></script>'
        r, _ = _scrape(client, _fc_response([_vehicle(images=_ai_list(40))], raw_html=html))
        assert len(r.json()["images"]) == 24
        out = capsys.readouterr().out
        assert "reader=cars-commerce photos=24 page_shows=24" in out
        assert "WARNING" not in out

    @pytest.mark.parametrize("own, repeats", [(24, 2), (1, 3)])
    def test_same_stock_picture_on_several_slides_is_not_counted(self, client, capsys, own, repeats):
        """A stock picture used twice (or on most slides of a car with one photo
        so far) is not a lazy-load placeholder: no false shortfall warning."""
        html = _cc_html(own) + "".join(
            '<img data-src="https://vehicle-images.carscommerce.inc/stock-images/nissan/%032x.webp" '
            'data-testid="vehicle-image-%d">' % (0xdef000, own + 1 + i) for i in range(repeats))
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == [_cc_photo(i) for i in range(1, own + 1)]
        out = capsys.readouterr().out
        assert "reader=cars-commerce photos=%d page_shows=%d " % (own, own) in out
        assert "WARNING" not in out

    def test_blank_src_after_the_stock_picture_is_ignored(self, client, capsys):
        """<img data-src=stock src=blank>: the slide shows the stock picture."""
        html = _cc_html(24) + "".join(
            '<img data-src="https://vehicle-images.carscommerce.inc/stock-images/nissan/%032x.webp" '
            'src="https://cdn.other.test/blank.gif" data-testid="vehicle-image-%d">' % (i, i)
            for i in (25, 26))
        _scrape(client, _fc_response(raw_html=html))
        out = capsys.readouterr().out
        assert "photos=24 page_shows=24" in out
        assert "WARNING" not in out

    def test_url_without_a_vin_falls_back_to_llm_images(self, client):
        """No VIN means no way to tell this car from the similar-vehicles cards."""
        r, _ = _scrape(client, _fc_response(raw_html=_cc_html(5)), url=HASH_URL)
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]

    def test_expected_vin_absent_falls_back_to_llm_images(self, client):
        html = _cc_html(5, vin="5N1BT3BA2TC892841")
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg",
                                      "https://cdn.example/car2.jpg"]

    def test_malformed_and_non_https_copies_are_rejected(self, client):
        good = _cc_photo(1)
        html = ('<img src="%s">' % good.replace("https://", "http://")
                + '<img src="%s">' % good.replace("https://vehicle-images.carscommerce.inc",
                                                    "https://user@vehicle-images.carscommerce.inc")
                + '<img src="%s">' % good)
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == [good]

    def test_dealercom_blob_still_wins(self, client):
        html = _wis_html(5) + _cc_html(24)
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert len(imgs) == 5
        assert all("pictures.dealer.com" in u for u in imgs)

    def test_dealeron_reader_runs_before_cars_commerce(self, client, capsys):
        """The order only settles a tie. A declared count does not let the first
        reader end the search, so a fuller later reader wins."""
        dealeron = '<div data-image-count="3"></div>' + _dealeron_html(3, 0)
        imgs = _scrape(client, _fc_response(raw_html=dealeron + _cc_html(3)))[0].json()["images"]
        assert len(imgs) == 3 and all("/inventoryphotos/" in u for u in imgs)
        assert ("tried=dealeron-inventoryphotos:3,cars-commerce:3,setoyota-portphotos:0"
                in capsys.readouterr().out)

        imgs = _scrape(client, _fc_response(raw_html=dealeron + _cc_html(24)))[0].json()["images"]
        assert imgs == [_cc_photo(i) for i in range(1, 25)]
        assert ("[gallery] reader=cars-commerce photos=24 page_shows=24 "
                "tried=dealeron-inventoryphotos:3,cars-commerce:24,setoyota-portphotos:0"
                in capsys.readouterr().out)


class TestScrapeUrlSetoyotaGallery:

    def test_full_gallery_high_and_low_kept_oem_slides_dropped(self, client, capsys):
        html, urls = _set_html()
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == urls and len(imgs) == 33
        out = capsys.readouterr().out
        assert ("[gallery] reader=setoyota-portphotos photos=33 page_shows=33 "
                "tried=dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:33") in out
        assert "WARNING" not in out

    def test_marketing_slide_before_the_photos_gives_no_false_warning(self, client, capsys):
        """The first photo's <a data-src> follows the marketing slide. It must
        not be credited to that slide, which would make the page show 34."""
        html, urls = _set_html(oem_first=1)
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == urls
        out = capsys.readouterr().out
        assert "photos=33 page_shows=33" in out
        assert "WARNING" not in out

    def test_marketing_picture_used_on_two_slides_is_counted_but_never_returned(
            self, client, capsys):
        """A picture on two slides may be a blank one standing in for a photo,
        so both slides count. For a marketing picture that gives a false warning,
        and nothing else: all 33 are returned, even against a longer AI list."""
        html, urls = _set_html()
        html = html.replace("urn:aaid:1/", "urn:aaid:0/")
        r, _ = _scrape(client, _fc_response([_vehicle(images=_ai_list(40))], raw_html=html))
        assert r.json()["images"] == urls
        out = capsys.readouterr().out
        assert "photos=33 page_shows=35" in out
        assert "found 33 photos but the page shows 35" in out

    def test_20_of_33_blanked_with_an_ordinary_name_does_not_cost_photos(self, client, capsys):
        """As on saved Toyota page r1: 20 of the 33 photo slides show one blank
        picture whose name says nothing, and the AI list has 18 of this car."""
        html, urls = _set_html()
        for u in urls[-20:]:
            html = html.replace(u, "https://cdn.other.test/img01.png")
        ai = _ai_list(18)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))
        assert r.json()["images"] == ai
        assert ("found 13 photos, under half of the 33 the page shows"
                in capsys.readouterr().out)

    def test_placeholder_on_under_half_of_the_slides_warns(self, client, capsys):
        """5 of the car's 33 slides show one shared blank picture instead."""
        html, urls = _set_html()
        for u in urls[-5:]:
            html = html.replace(u, "https://cdn.other.test/blank.gif")
        imgs = _scrape(client, _fc_response(raw_html=html))[0].json()["images"]
        assert imgs == urls[:28]
        assert ("[gallery] WARNING reader=setoyota-portphotos found 28 photos "
                "but the page shows 33") in capsys.readouterr().out

    def test_other_vehicles_photos_are_excluded(self, client):
        html, urls = _set_html(angles=2, oem_slides=0)
        other, _ = _set_html(angles=3, vin="5TFLA5DB1SX123456", oem_slides=0)
        imgs = _scrape(client, _fc_response(raw_html=html + other))[0].json()["images"]
        assert imgs == urls


LLM_IMAGES = ["https://cdn.example/car1.jpg", "https://cdn.example/car2.jpg"]

# The two real Cars Commerce pages: (URL, VIN, length of the AI list).
REAL_CC_PAGES = [
    pytest.param("https://www.bramanmiami.com/inventory/used-2022-mercedes-benz-s-class-"
                 "maybach-s-580-4matic-4d-sedan-w1k6x7gb3na111896/", "W1K6X7GB3NA111896", 25,
                 id="braman"),
    pytest.param("https://www.greenacresnissan.com/inventory/new-2026-nissan-rogue-sv-fwd-"
                 "crossover-5n1bt3ba2tc892841/", "5N1BT3BA2TC892841", 26, id="greenacres"),
]


OTHER_VIN = "5N1BT3BA2TC892841"


def _ai_list(n, vin=VIN_IN_URL):
    """n AI photos whose URLs carry `vin`. Once a reader has found a photo of
    this car, AI photos without its VIN are ignored."""
    return ["https://cdn.example/%s/ai%d.jpg" % (vin.lower(), i) for i in range(1, n + 1)]


class TestScrapeUrlUnderHalfFallback:
    """A reader that finds fewer than half of the expected photos (the page's
    declared count, else the AI list's length) loses to the AI list, but only
    to a longer one. Half or more keeps the reader."""

    @staticmethod
    def _page(found, shows=24):
        """A DealerOn page declaring `shows` photos with `found` in the HTML."""
        photos = _dealeron_html(found, 0) if found else "<html><body></body></html>"
        return '<div data-image-count="%d"></div>' % shows + photos

    def test_1_of_24_falls_back_to_llm_images(self, client, capsys):
        ai = _ai_list(2)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=self._page(1)))
        assert r.json()["images"] == ai
        out = capsys.readouterr().out
        assert ("[gallery] WARNING reader=dealeron-inventoryphotos found 1 photos, "
                "under half of the 24 the page shows") in out
        assert "[gallery] reader=llm-extract photos=2" in out
        assert "tried=dealeron-inventoryphotos:1(under-half),cars-commerce:0," in out

    @pytest.mark.parametrize("ai_count, winner", [(10, "reader"), (11, "reader"), (12, "ai")])
    def test_11_of_24_falls_back_only_to_a_longer_ai_list(self, client, ai_count, winner):
        """The last count under half."""
        ai = _ai_list(ai_count)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=self._page(11)))
        imgs = r.json()["images"]
        if winner == "ai":
            assert imgs == ai
        else:
            assert len(imgs) == 11 and all("/inventoryphotos/" in u for u in imgs)

    @pytest.mark.parametrize("ai", [
        [], None, ["/inventoryphotos/19146/2hgfe2f26th600118/ip/%d.jpg" % i for i in range(1, 25)],
    ])
    def test_11_correct_photos_are_kept_when_the_ai_list_is_empty(self, client, capsys, ai):
        """Relative AI entries are unusable, so that list counts as empty too."""
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=self._page(11)))
        assert len(r.json()["images"]) == 11
        out = capsys.readouterr().out
        assert ("[gallery] WARNING reader=dealeron-inventoryphotos found 11 photos, "
                "under half of the 24 the page shows (AI list has 0)") in out
        assert "[gallery] reader=dealeron-inventoryphotos photos=11 page_shows=24" in out
        assert out.count("[gallery] WARNING") == 1

    def test_another_widgets_count_does_not_discard_a_full_gallery(self, client):
        """The car has 20 photos; something else on the page declares 50."""
        html = '<div data-image-count="20"></div>' + self._page(20, shows=50)
        r, _ = _scrape(client, _fc_response([_vehicle(images=_ai_list(10))], raw_html=html))
        assert len(r.json()["images"]) == 20

    def test_no_declared_count_compares_against_the_ai_list(self, client, capsys):
        ai = _ai_list(25)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=_dealeron_html(1, 0)))
        assert r.json()["images"] == ai
        assert ("[gallery] WARNING reader=dealeron-inventoryphotos found 1 photos, "
                "under half of the 25 in the AI list (AI list has 25)") in capsys.readouterr().out

    @pytest.mark.parametrize("url, vin, ai_count", REAL_CC_PAGES)
    def test_real_page_with_the_slides_stripped_uses_the_longer_ai_list(
            self, client, capsys, url, vin, ai_count):
        """Slides added only by JavaScript: the HTML keeps one og:image
        thumbnail of this car, no slides, and so no declared count."""
        html = _cc_html(0, vin=vin, others=(VIN_IN_URL,))
        ai = _ai_list(ai_count, vin)
        r, _ = _scrape(client, _fc_response([_vehicle(vin=vin, images=ai)], raw_html=html), url=url)
        assert r.json()["images"] == ai
        out = capsys.readouterr().out
        assert ("[gallery] WARNING reader=cars-commerce found 1 photos, "
                "under half of the %d in the AI list" % ai_count) in out
        assert "[gallery] reader=llm-extract photos=%d" % ai_count in out

    @pytest.mark.parametrize("url, vin, ai_count", REAL_CC_PAGES)
    def test_slides_moved_to_an_unknown_folder_still_count(self, client, capsys, url, vin, ai_count):
        """The platform changes its photo paths: the reader can't read the
        slides, but the VIN in them shows they are this car's."""
        html = _cc_html(24, vin=vin).replace("/%s/0" % vin, "/%s/resized/800x600/0" % vin)
        ai = _ai_list(ai_count, vin)
        r, _ = _scrape(client, _fc_response([_vehicle(vin=vin, images=ai)], raw_html=html), url=url)
        assert r.json()["images"] == ai
        assert "found 1 photos, under half of the 24 the page shows" in capsys.readouterr().out

    def test_slides_that_all_show_something_else_declare_no_count(self, client):
        """24 different other pictures leave 0 countable slides. 0 is not a
        count to compare with, so the AI list's length is used."""
        html = _cc_html(0) + "".join(
            '<img src="https://cdn.other.test/%d.jpg" data-testid="vehicle-image-%d">' % (i, i)
            for i in range(1, 25))
        ai = _ai_list(25)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))
        assert r.json()["images"] == ai

    def test_placeholder_repeated_on_many_slides_still_counts(self, client, capsys):
        """One real slide, then 23 lazy ones showing the same blank picture
        from another host: the page shows 24 photos, not 1."""
        html = _cc_html(1) + "".join(
            '<img src="https://cdn.other.test/blank.gif" data-testid="vehicle-image-%d">' % i
            for i in range(2, 25))
        ai = _ai_list(25)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))
        assert r.json()["images"] == ai
        assert "found 1 photos, under half of the 24 the page shows" in capsys.readouterr().out

    @pytest.mark.parametrize("blank", [2, 11, 12])
    def test_placeholder_on_half_or_fewer_of_the_slides_still_counts(self, client, capsys, blank):
        real = 24 - blank
        html = _cc_html(real) + "".join(
            '<img src="https://cdn.other.test/blank.gif" data-testid="vehicle-image-%d">' % i
            for i in range(real + 1, 25))
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert len(r.json()["images"]) == real
        assert ("[gallery] WARNING reader=cars-commerce found %d photos but the page shows 24"
                % real) in capsys.readouterr().out

    def test_12_of_24_keeps_the_reader(self, client, capsys):
        """Exactly half keeps the reader (and still gets the shortfall warning)."""
        r, _ = _scrape(client, _fc_response(raw_html=self._page(12)))
        assert len(r.json()["images"]) == 12
        out = capsys.readouterr().out
        assert "[gallery] reader=dealeron-inventoryphotos photos=12 page_shows=24" in out
        assert "found 12 photos but the page shows 24" in out
        assert "under half" not in out

    def test_24_of_24_keeps_the_reader_without_a_warning(self, client, capsys):
        r, _ = _scrape(client, _fc_response(raw_html=self._page(24)))
        assert len(r.json()["images"]) == 24
        assert "WARNING" not in capsys.readouterr().out

    def test_0_of_24_falls_back(self, client, capsys):
        """Zero always means the AI list. The page says photos exist, so warn."""
        r, _ = _scrape(client, _fc_response(raw_html=self._page(0)))
        assert r.json()["images"] == LLM_IMAGES
        out = capsys.readouterr().out
        assert "tried=dealeron-inventoryphotos:0," in out
        assert "[gallery] WARNING reader=dealeron-inventoryphotos found 0 photos" in out

    def test_thumbnail_only_cars_commerce_page_falls_back(self, client, capsys):
        """The case this rule exists for: a gallery loaded only by JavaScript
        leaves 24 placeholder slides and one og:image thumbnail in the HTML."""
        html = _cc_html(0, placeholder_slides=24)
        ai = _ai_list(2)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))
        assert r.json()["images"] == ai
        assert ("[gallery] WARNING reader=cars-commerce found 1 photos, "
                "under half of the 24 the page shows") in capsys.readouterr().out


class TestScrapeUrlOnlyThisCarsAiPhotos:
    """Once a reader has found a photo of this car, the AI list may only replace
    its photos with more photos of the same car (VIN in the URL)."""

    @staticmethod
    def _run(client, html, ai):
        return _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))[0].json()["images"]

    @pytest.mark.parametrize("ai, ignored", [
        (_ai_list(11, OTHER_VIN), 11),
        (_ai_list(5) + _ai_list(6, OTHER_VIN), 6),
        (["https://cdn.example/stock-images/nissan/%d.jpg" % i for i in range(11)], 11),
    ], ids=["another-car", "5-right-6-wrong", "stock-images"])
    def test_5_of_5_correct_photos_beat_11_of_another_car(self, client, capsys, ai, ignored):
        """The page declares no count, so only the AI list hints at more photos."""
        imgs = self._run(client, _dealeron_html(5, 0), ai)
        assert len(imgs) == 5
        assert all("/inventoryphotos/19146/%s/" % VIN_IN_URL.lower() in u for u in imgs)
        out = capsys.readouterr().out
        assert ("[gallery] WARNING reader=dealeron-inventoryphotos found 5 photos; ignoring "
                "%d of the 11 AI photos" % ignored) in out
        assert "[gallery] reader=dealeron-inventoryphotos photos=5 page_shows=unknown" in out

    def test_more_ai_photos_of_this_car_are_used_without_the_other_cars(self, client, capsys):
        """11 of this car and 3 of another: the 11 are returned, not 14 or 5."""
        own = _ai_list(11)
        ai = own[:4] + _ai_list(3, OTHER_VIN) + own[4:]
        assert self._run(client, _dealeron_html(5, 0), ai) == own
        out = capsys.readouterr().out
        assert "ignoring 3 of the 14 AI photos" in out
        assert "found 5 photos, under half of the 11 in the AI list" in out
        assert "[gallery] reader=llm-extract photos=11" in out

    @pytest.mark.parametrize("own_ai, returned", [(5, 5), (6, 6)])
    def test_a_declared_count_uses_the_same_filter(self, client, own_ai, returned):
        """5 of a declared 24. The AI's photos of this car must outnumber the
        reader's; 20 of another car never count."""
        html = '<div data-image-count="24"></div>' + _dealeron_html(5, 0)
        imgs = self._run(client, html, _ai_list(own_ai) + _ai_list(20, OTHER_VIN))
        assert len(imgs) == returned
        assert all(VIN_IN_URL.lower() in u for u in imgs)
        assert any("cdn.example" in u for u in imgs) == (returned == 6)

    def test_another_widgets_count_cannot_bring_in_another_car(self, client):
        """All 20 found, but another widget on the page declares 50."""
        html = '<div data-image-count="50"></div>' + _dealeron_html(20, 0)
        imgs = self._run(client, html, _ai_list(25, OTHER_VIN))
        assert len(imgs) == 20 and all("/inventoryphotos/" in u for u in imgs)

    def test_the_ai_results_vin_is_used_when_the_url_has_none(self, client):
        r, _ = _scrape(client, _fc_response([_vehicle(images=_ai_list(11, OTHER_VIN))],
                                            raw_html=_dealeron_html(5, 0)), url=HASH_URL)
        assert len(r.json()["images"]) == 5


    @pytest.mark.parametrize("slides", [0, 24])
    def test_lone_thumbnail_beats_a_good_ai_list_without_the_vin(self, client, capsys, slides):
        """Documents a known cost of the VIN rule, not a wish: the reader finds
        one thumbnail, the AI has 25 photos on URLs without the VIN, and the one
        thumbnail is returned. The WARNING is how this would be noticed."""
        ai = ["https://cdn.example/photos/%032x.jpg" % i for i in range(25)]
        assert self._run(client, _cc_html(0, placeholder_slides=slides), ai) == [_cc_photo(1, thumb=True)]
        assert ("[gallery] WARNING reader=cars-commerce found 1 photos; ignoring "
                "25 of the 25 AI photos") in capsys.readouterr().out


class TestScrapeUrlStrayPhotoFromAnotherPlatform:
    """One photo of this car in another platform's URL form must not stop the
    page's real reader from running."""

    DEALERON = _dealeron_html(1, 0, thumbs=False)
    CARS_COMMERCE = '<meta property="og:image" content="%s">' % _cc_photo(1, thumb=True)

    @pytest.mark.parametrize("stray", [DEALERON, CARS_COMMERCE], ids=["dealeron", "cars-commerce"])
    @pytest.mark.parametrize("ai_count", [0, 2, 4, 25])
    def test_toyota_page_still_returns_its_full_gallery(self, client, capsys, stray, ai_count):
        """The AI list holds only banners without the VIN, as on two saved pages."""
        html, urls = _set_html()
        ai = ["https://cdn.example/banner%d.jpg" % i for i in range(ai_count)]
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=stray + html))
        assert r.json()["images"] == urls and len(urls) == 33
        out = capsys.readouterr().out
        assert "[gallery] reader=setoyota-portphotos photos=33 page_shows=33" in out
        assert "WARNING" not in out

    def test_the_fuller_reader_wins_when_neither_declares_a_count(self, client):
        html = self.DEALERON + "".join('<img src="%s">' % _cc_photo(i) for i in range(1, 25))
        r, _ = _scrape(client, _fc_response(raw_html=html))
        assert r.json()["images"] == [_cc_photo(i) for i in range(1, 25)]

    def test_a_stray_slide_that_declares_one_photo_does_not_end_the_search(self, client):
        """12 DealerOn photos without a count, one Cars Commerce slide (1 of 1),
        and 25 AI photos of this car: the 25 are used, not the 1."""
        ai = _ai_list(25)
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=_dealeron_html(12, 0) + _cc_html(1)))
        assert r.json()["images"] == ai

    @staticmethod
    def _full_page(page):
        """(page URL, VIN, HTML, this car's photos), laid out like a saved page."""
        if page == "toyota":
            html, urls = _set_html()
            return VIN_URL, VIN_IN_URL, html, urls
        url, vin, _ = {p.id: p.values for p in REAL_CC_PAGES}[page]
        return url, vin, _cc_html(24, vin=vin, stock_slides=2), [_cc_photo(i, vin) for i in range(1, 25)]

    @pytest.mark.parametrize("page, total", [("toyota", 33), ("braman", 24), ("greenacres", 24)])
    @pytest.mark.parametrize("declared", [1, 2])
    def test_a_stray_dealeron_photo_with_its_own_count_loses_to_a_full_gallery(
            self, client, capsys, page, total, declared):
        url, vin, html, photos = self._full_page(page)
        stray = ('<div data-image-count="%d"></div>' % declared
                 + _dealeron_html(1, 0, vin=vin, thumbs=False))
        r, _ = _scrape(client, _fc_response([_vehicle(vin=vin)], raw_html=stray + html), url=url)
        assert r.json()["images"] == photos and len(photos) == total
        out = capsys.readouterr().out
        assert "photos=%d page_shows=%d tried=dealeron-inventoryphotos:1," % (total, total) in out
        assert "WARNING" not in out

    def test_a_stray_numbered_cars_commerce_slide_loses_to_a_full_toyota_gallery(
            self, client, capsys):
        url, vin, html, photos = self._full_page("toyota")
        stray = '<img data-src="%s" data-testid="vehicle-image-1">' % _cc_photo(1)
        r, _ = _scrape(client, _fc_response(raw_html=stray + html), url=url)
        assert r.json()["images"] == photos and len(photos) == 33
        out = capsys.readouterr().out
        assert "cars-commerce:1,setoyota-portphotos:33" in out
        assert "WARNING" not in out


class TestScrapeUrlNoPhotoTwice:

    def test_two_sizes_in_the_ai_list_do_not_replace_a_full_gallery(self, client):
        """5 photos, 3 marketing pictures on 2 slides each, and an AI list with
        the same 5 photos in two sizes."""
        html = _cc_html(5) + "".join(
            '<img src="https://cdn.other.test/promo%d.png" data-testid="vehicle-image-%d">' % (k // 2, 10 + k)
            for k in range(6))
        ai = [_cc_photo(i, thumb=t) for t in (False, True) for i in range(1, 6)]
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=html))
        assert r.json()["images"] == [_cc_photo(i) for i in range(1, 6)]

    def test_ai_list_repeats_are_dropped_in_order(self, client):
        """As on the saved Braman pages: photo 1 as a thumbnail and again in full
        size. Photo 2 is simply listed twice."""
        ai = [_cc_photo(1, thumb=True), _cc_photo(2), _cc_photo(1), _cc_photo(3), _cc_photo(2),
              _cc_photo(3, thumb=True)]
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html=_cc_html(0)))
        assert r.json()["images"] == [_cc_photo(1), _cc_photo(2), _cc_photo(3)]

    def test_the_plain_ai_fallback_drops_exact_repeats_only(self, client):
        ai = ["https://cdn.example/photo?id=1", "https://cdn.example/photo?id=2",
              "https://cdn.example/photo?id=1", "https://cdn.example/photo?id=3"]
        r, _ = _scrape(client, _fc_response([_vehicle(images=ai)], raw_html="<html></html>"))
        assert r.json()["images"] == [ai[0], ai[1], ai[3]]


class TestScrapeUrlReaderErrors:

    @pytest.mark.parametrize("position", [0, 1, 2])
    def test_a_reader_that_raises_never_fails_the_pull(self, client, capsys, position):
        def broken(raw_html, page_url, target_vin):
            raise RuntimeError("page text that must not be logged")
        from api.main import _HTML_PHOTO_READERS
        readers = list(_HTML_PHOTO_READERS)
        name = readers[position][0]
        readers[position] = (name, broken) + readers[position][2:]
        with patch("api.main._HTML_PHOTO_READERS", tuple(readers)):
            r, _ = _scrape(client, _fc_response(raw_html="<html>nothing</html>"))
        assert r.status_code == 200
        assert r.json()["images"] == LLM_IMAGES
        out = capsys.readouterr().out
        assert "[gallery] WARNING reader=%s raised RuntimeError" % name in out
        assert "%s:error" % name in out
        assert "must not be logged" not in out

    def test_an_unparseable_ai_url_does_not_fail_a_pull(self, client):
        """The AI list is now read even when a reader succeeds, and urlparse
        raises on an unclosed [ in the host."""
        bad = _vehicle(images=["http://[broken/1.jpg", "https://cdn.example/car1.jpg"])
        r, _ = _scrape(client, _fc_response([bad], raw_html=_dealeron_html(5, 0)))
        assert r.status_code == 200 and len(r.json()["images"]) == 5
        r, _ = _scrape(client, _fc_response([bad], raw_html="<html></html>"))
        assert r.json()["images"] == ["https://cdn.example/car1.jpg"]


class TestScrapeUrlGalleryLogLine:

    @pytest.mark.parametrize("html", [
        _wis_html(4),                                                   # Dealer.com
        _dealeron_html(10, 0),                                          # a reader wins
        '<div data-image-count="12"></div>' + _dealeron_html(10, 0),    # shortfall warning
        '<div data-image-count="24"></div>' + _dealeron_html(1, 0),     # under-half warning
        "<html></html>",                                                # AI list
    ])
    def test_gallery_lines_never_show_the_query_string(self, client, capsys, html):
        _scrape(client, _fc_response(raw_html=html),
                url=VIN_URL + "?token=SIGNED123&email=jane@x.test")
        lines = [l for l in capsys.readouterr().out.splitlines() if l.startswith("[gallery]")]
        assert lines
        for line in lines:
            assert line.endswith("url=" + VIN_URL)
            assert "SIGNED123" not in line and "jane" not in line

    def test_llm_fallback_logs_every_reader_tried(self, client, capsys):
        _scrape(client, _fc_response(raw_html="<html>nothing</html>"))
        out = capsys.readouterr().out
        assert ("[gallery] reader=llm-extract photos=2 page_shows=unknown tried="
                "dealeron-inventoryphotos:0,cars-commerce:0,setoyota-portphotos:0") in out

    def test_dealercom_logs_without_running_the_new_readers(self, client, capsys):
        _scrape(client, _fc_response(raw_html=_wis_html(4)), url=HASH_URL)
        out = capsys.readouterr().out
        assert "[gallery] reader=wisVehicle photos=4 page_shows=unknown tried=-" in out


# ---------------------------------------------------------------------------
# /fb/extract_html — the fallback path
# ---------------------------------------------------------------------------

class TestExtractHtmlAuth:

    def test_no_auth_header_is_401_and_never_calls_openai(self, client):
        oai = MagicMock()
        with patch("api.main.client", oai):
            r = client.post("/fb/extract_html",
                            json={"url": HASH_URL, "html": "<p>x</p>"})
        assert r.status_code == 401
        oai.chat.completions.create.assert_not_called()

    def test_garbage_token_is_401(self, client):
        oai = MagicMock()
        with patch("api.main.client", oai):
            r = client.post("/fb/extract_html",
                            json={"url": HASH_URL, "html": "<p>x</p>"},
                            headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401
        oai.chat.completions.create.assert_not_called()


class TestExtractHtmlFields:

    def test_llm_fields_are_mapped_into_the_result(self, client):
        r, _ = _extract(client)
        body = r.json()
        assert r.status_code == 200
        assert body["Make"] == "Chrysler"
        assert body["Model"] == "Pacifica"
        assert body["Mileage"] == "54,233 miles"

    def test_fenced_json_from_the_model_is_parsed(self, client):
        r, _ = _extract(client, fields="```json\n" + FIELDS_JSON + "\n```")
        assert r.status_code == 200
        assert r.json()["Make"] == "Chrysler"

    def test_prose_around_the_json_object_is_tolerated(self, client):
        r, _ = _extract(client,
                        fields="Sure! Here you go:\n" + FIELDS_JSON + "\nHope that helps.")
        assert r.status_code == 200
        assert r.json()["VIN"] == VIN_IN_URL

    def test_fields_absent_from_the_model_output_are_empty_strings(self, client):
        r, _ = _extract(client, fields=json.dumps({"Make": "Honda"}))
        body = r.json()
        assert body["Make"] == "Honda"
        assert body["VIN"] == ""
        assert body["Price"] == ""

    def test_llm_failure_still_returns_200_with_the_error_in_description(self, client):
        """The extension must never see a hard failure here — it degrades to an
        empty form the user can fill in by hand."""
        r, _ = _extract(client, fields_error=RuntimeError("openai down"))
        assert r.status_code == 200
        assert "AI field extraction failed" in r.json()["Description"]

    def test_unparseable_model_output_is_caught_the_same_way(self, client):
        r, _ = _extract(client, fields="I could not find a vehicle on that page.")
        assert r.status_code == 200
        assert "AI field extraction failed" in r.json()["Description"]

    def test_html_is_parsed_to_text_before_being_sent_to_the_model(self, client):
        """Markup must be stripped — sending raw HTML wastes the token budget and
        buries the values."""
        oai = MagicMock()
        oai.chat.completions.create.return_value = _chat(FIELDS_JSON)
        html = ("<html><script>var junk=1;</script>"
                "<body><h1>2019 Chrysler Pacifica</h1></body></html>")
        with patch("api.main.client", oai):
            client.post("/fb/extract_html", json={"url": HASH_URL, "html": html},
                        headers=_auth())
        prompt = oai.chat.completions.create.call_args.kwargs["messages"][0]["content"]
        assert "2019 Chrysler Pacifica" in prompt
        assert "<h1>" not in prompt


CANDIDATES = [
    {"src": "https://cdn.example/logo.png", "alt": "dealer logo",
     "width": 40, "height": 40},
    {"src": "https://cdn.example/car-front.jpg", "alt": "front",
     "width": 1200, "height": 800},
    {"src": "https://cdn.example/car-rear.jpg", "alt": "rear",
     "width": 1000, "height": 700},
]


class TestExtractHtmlImages:

    def test_model_selected_photos_are_returned(self, client):
        picked = ["https://cdn.example/car-front.jpg", "https://cdn.example/car-rear.jpg"]
        r, _ = _extract(client, images_out=picked, candidates=CANDIDATES)
        assert r.json()["images"] == picked

    def test_no_candidates_means_no_image_call_and_an_empty_list(self, client):
        r, calls = _extract(client, candidates=None)
        assert r.json()["images"] == []
        assert len(calls) == 1  # fields only — no image prompt

    def test_image_llm_failure_falls_back_to_largest_candidates(self, client):
        """Area-sorted fallback: the 1200x800 hero must outrank the 40x40 logo."""
        r, _ = _extract(client, images_error=RuntimeError("boom"), candidates=CANDIDATES)
        assert r.json()["images"] == ["https://cdn.example/car-front.jpg",
                                      "https://cdn.example/car-rear.jpg",
                                      "https://cdn.example/logo.png"]

    def test_empty_model_selection_falls_back_to_largest_candidates(self, client):
        r, _ = _extract(client, images_out=[], candidates=CANDIDATES)
        assert r.json()["images"][0] == "https://cdn.example/car-front.jpg"

    def test_fallback_is_capped_at_eight_images(self, client):
        many = [{"src": "https://cdn.example/%d.jpg" % i, "width": i, "height": i}
                for i in range(1, 21)]
        r, _ = _extract(client, images_out=[], candidates=many)
        assert len(r.json()["images"]) == 8

    def test_only_sixty_candidates_are_sent_to_the_model(self, client):
        """The prompt is capped so a 200-photo gallery can't blow the context."""
        many = [{"src": "https://cdn.example/%d.jpg" % i, "width": 800, "height": 600}
                for i in range(200)]
        oai = MagicMock()
        oai.chat.completions.create.side_effect = [
            _chat(FIELDS_JSON), _chat(json.dumps({"images": []}))]
        with patch("api.main.client", oai):
            client.post("/fb/extract_html",
                        json={"url": HASH_URL, "html": "<p>x</p>", "images": many},
                        headers=_auth())
        img_prompt = (oai.chat.completions.create
                      .call_args_list[1].kwargs["messages"][0]["content"])
        assert "cdn.example/59.jpg" in img_prompt
        assert "cdn.example/60.jpg" not in img_prompt

    def test_non_string_model_output_entries_are_dropped(self, client):
        oai = MagicMock()
        oai.chat.completions.create.side_effect = [
            _chat(FIELDS_JSON),
            _chat(json.dumps({"images": ["https://cdn.example/ok.jpg", 5, None]})),
        ]
        with patch("api.main.client", oai):
            r = client.post("/fb/extract_html",
                            json={"url": HASH_URL, "html": "<p>x</p>",
                                  "images": CANDIDATES},
                            headers=_auth())
        assert r.json()["images"] == ["https://cdn.example/ok.jpg"]


# ---------------------------------------------------------------------------
# Cross-endpoint contract
# ---------------------------------------------------------------------------

class TestSharedContract:

    def test_both_endpoints_agree_on_the_core_field_names(self, client):
        """panel.js and facebook_fill.js read one shape regardless of which path
        produced the data (CLAUDE.md). Drift here breaks the FB composer fill."""
        fc, _ = _scrape(client, _fc_response())
        ai, _ = _extract(client, candidates=CANDIDATES, images_out=[])
        shared = {"Mileage", "VIN", "Year", "Make", "Model", "Price",
                  "Interior Color", "Exterior Color", "Body Type",
                  "Description", "images"}
        assert shared <= set(fc.json())
        assert shared <= set(ai.json())

    def test_health_needs_no_auth(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# Paywall (SELL-1): only a LIVE paid tier may pull. Every refusal must happen
# before FireCrawl (api.main.requests) or OpenAI (api.main.client) is touched.
# ---------------------------------------------------------------------------

PULLS = [
    ("/fb/scrape_url", {"url": VIN_URL}),
    ("/fb/extract_html", {"url": HASH_URL, "html": "<html><body>x</body></html>",
                          "images": [{"src": "https://cdn.example/a.jpg"}]}),
]


def _pull(client, path, body, *, db, token_tier="standard"):
    """Call a pull endpoint with every paid third party mocked. Returns
    (response, firecrawl_mock, openai_mock)."""
    reqs, oai = MagicMock(), MagicMock()
    reqs.post.return_value = _fc_response([_vehicle()])
    oai.chat.completions.create.return_value = _chat(FIELDS_JSON)
    with patch("api.main.supabase", db), patch("api.main.requests", reqs), \
            patch("api.main.client", oai):
        r = client.post(path, json=body, headers=_auth(tier=token_tier))
    return r, reqs, oai


def _no_outside_calls(reqs, oai):
    reqs.post.assert_not_called()
    reqs.get.assert_not_called()
    oai.chat.completions.create.assert_not_called()


@pytest.mark.parametrize("path,body", PULLS)
class TestPullPaywall:

    def test_no_tier_is_refused_with_zero_outside_calls(self, client, path, body):
        r, reqs, oai = _pull(client, path, body, db=_users_db("no_tier"),
                             token_tier="no_tier")
        assert r.status_code == 403
        assert "subscription" in r.json()["detail"]
        _no_outside_calls(reqs, oai)

    def test_standard_is_allowed(self, client, path, body):
        r, reqs, oai = _pull(client, path, body, db=_users_db("standard"))
        assert r.status_code == 200
        assert r.json()["VIN"] == VIN_IN_URL
        if path == "/fb/scrape_url":
            reqs.post.assert_called_once()
        else:
            assert oai.chat.completions.create.called

    def test_downgraded_user_with_old_standard_token_is_refused(self, client, path, body):
        # Token was minted while paid; the DB now says no_tier.
        r, reqs, oai = _pull(client, path, body, db=_users_db("no_tier"),
                             token_tier="standard")
        assert r.status_code == 403
        _no_outside_calls(reqs, oai)

    def test_database_error_does_not_allow_access(self, client, path, body):
        r, reqs, oai = _pull(client, path, body,
                             db=_users_db(error=RuntimeError("supabase down")))
        assert r.status_code == 503
        _no_outside_calls(reqs, oai)

    def test_supabase_not_configured_does_not_allow_access(self, client, path, body):
        r, reqs, oai = _pull(client, path, body, db=None)
        assert r.status_code == 503
        _no_outside_calls(reqs, oai)

    def test_user_row_missing_is_refused(self, client, path, body):
        r, reqs, oai = _pull(client, path, body, db=_users_db(None))
        assert r.status_code == 403
        _no_outside_calls(reqs, oai)

    @pytest.mark.parametrize("tier", [None, "", "free", "enterprise"])
    def test_unknown_or_blank_tier_is_refused(self, client, path, body, tier):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.execute \
            .return_value.data = [{"tier": tier}]
        r, reqs, oai = _pull(client, path, body, db=db)
        assert r.status_code == 403
        _no_outside_calls(reqs, oai)

    def test_tier_is_read_live_for_the_tokens_email(self, client, path, body):
        db = _users_db("standard")
        _pull(client, path, body, db=db)
        db.table.assert_called_with("users")
        db.table.return_value.select.return_value.eq.assert_called_with(
            "email", "user@test.com")
