"""
LIVE SMOKE TEST - THIS SPENDS REAL MONEY. RUN IT MANUALLY, NOT ON EVERY CHANGE.

Hits the deployed Render API for real: a real login, and one real FireCrawl
scrape of one real dealer page. Its job is to catch the things the in-process
suite structurally cannot - a bad deploy, an expired/rotated key, a Supabase
outage, FireCrawl blocking a dealer, or a dealer changing its page shape.

Everything that can be checked without spending money is checked in
api/test_scrape_endpoints.py, which runs in ~1s for free. Run that one
constantly. Run this one after a deploy, or occasionally to re-validate the
sentinel URLs, and read the output yourself.

    python api/live_smoke.py                 # default target (Taverna)
    python api/live_smoke.py --target holman
    python api/live_smoke.py --list

Cost per run: 1 FireCrawl scrape with structured extraction (their credits, and
`rawHtml` makes the response ~1 MB) plus a handful of free API round-trips. No
OpenAI spend - /fb/scrape_url uses FireCrawl's extractor, not our key.

Requires, from api/.env or the environment:
    SMOKE_EMAIL, SMOKE_PASSWORD   a real account on the target API, tier=standard
Optional:
    SMOKE_API_BASE                defaults to the production Render URL

DELIBERATELY NOT NAMED test_*.py OR *_test.py: pytest collects both patterns, so
either name would let a bare `pytest api/` fire real billed requests. That is
exactly what the file it replaces (regression_test.py) did. Do not rename it,
and do not wire it into CI, a pre-commit hook, or a watch loop.
"""

import argparse
import json
import os
import sys

import requests

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
except ImportError:
    pass

API_BASE = os.environ.get("SMOKE_API_BASE",
                          "https://dylansautosales-facebook-tool.onrender.com").rstrip("/")

# Live third-party dealer pages. These go stale on their own schedule - a
# vehicle sells, a dealer group replatforms - so a failure here is a prompt to
# check the page in a browser before assuming the API broke.
TARGETS = {
    "taverna": {
        "label": "Taverna Chrysler (Dealer.com sentinel)",
        "url": ("https://www.tavernachryslerdodgejeepramfiat.com/used/Chrysler/"
                "2019-Chrysler-Pacifica-a3b2a805ac184121ce021fae2884b994.htm"),
        "expect_make": "Chrysler",
        # Dealer.com embeds the whole gallery as a wisVehicle JSON blob in the
        # page HTML. Asserting a real gallery here is the one check that proves
        # the blob is still being served in the shape _extract_dealercom_gallery
        # expects - a mock can only prove we parse the shape we recorded.
        "min_images": 10,
        "default": True,
    },
    "holman": {
        "label": "Holman Honda (DealerInspire canary) - URL IS STALE",
        "url": ("https://www.holmanhonda.com/inventory/"
                "new-2026-honda-civic-sedan-lx-fwd-4d-sedan-2hgfe2f26th600118/"),
        "expect_make": "Honda",
        "min_images": 5,
        # docs/STATE.md: the page now serves VIN 2HGFE2F51TH607925 while the URL
        # slug still says 2HGFE2F26TH600118, so the real endpoint correctly
        # returns 404 on it. The old harness reported PASS because it took
        # vehicles[0] and never checked the VIN. Re-harvest a live VDP from this
        # dealer before relying on this target.
        "known_stale": True,
    },
    "arrigo": {
        "label": "Arrigo CDJR (DealerInspire sentinel)",
        "url": ("https://www.arrigochryslerdodgejeepramofwestpalmbeach.com/inventory/"
                "new-2026-jeep-compass-latitude-4x4-utility-3c4njdbn2tt198610/"),
        "expect_make": "Jeep",
        # DealerInspire photo counts come from the LLM extractor and are
        # genuinely unstable run-to-run (10-26 observed on one unchanged page),
        # so this floor is deliberately low. See docs/STATE.md.
        "min_images": 3,
    },
}

REQUIRED_FIELDS = ["Make", "Model", "Year", "Price", "VIN",
                   "Body Type", "Exterior Color", "Fuel Type", "Description"]

failures = []


def check(name, ok, detail=""):
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           ("  -- " + detail) if detail else ""))
    if not ok:
        failures.append(name)
    return ok


def section(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def smoke_health():
    section("1. Health check  (%s)" % API_BASE)
    try:
        r = requests.get(API_BASE + "/health", timeout=60)
    except requests.RequestException as e:
        return check("GET /health", False, "request failed: %s" % e)
    if not check("GET /health -> 200", r.status_code == 200,
                 "got %s" % r.status_code):
        return False
    return check("body is {'status': 'ok'}", r.json() == {"status": "ok"},
                 repr(r.text[:120]))


def smoke_auth():
    """Real login against the real Supabase-backed user table. Returns a token."""
    section("2. Auth  (real account, real Supabase)")
    email = os.environ.get("SMOKE_EMAIL")
    password = os.environ.get("SMOKE_PASSWORD")
    if not email or not password:
        check("SMOKE_EMAIL / SMOKE_PASSWORD are set", False,
              "set them in api/.env or the environment")
        return None

    try:
        r = requests.post(API_BASE + "/auth/login",
                          json={"email": email, "password": password}, timeout=60)
    except requests.RequestException as e:
        check("POST /auth/login", False, "request failed: %s" % e)
        return None

    if not check("POST /auth/login -> 200", r.status_code == 200,
                 "got %s: %s" % (r.status_code, r.text[:200])):
        return None

    token = r.json().get("token")
    if not check("login returns a token", bool(token)):
        return None

    try:
        v = requests.get(API_BASE + "/auth/verify",
                         headers={"Authorization": "Bearer " + token}, timeout=60)
    except requests.RequestException as e:
        check("GET /auth/verify", False, "request failed: %s" % e)
        return None

    if not check("GET /auth/verify -> 200", v.status_code == 200,
                 "got %s: %s" % (v.status_code, v.text[:200])):
        return None

    tier = v.json().get("tier")
    check("live tier is 'standard' (scraping requires it)", tier == "standard",
          "got %r" % tier)
    print("       account: %s  tier: %r" % (v.json().get("email"), tier))
    return token


def smoke_auth_is_enforced():
    """Free check - a rejected request never reaches FireCrawl, so it costs
    nothing. Worth doing live because an auth gate that works locally but not in
    production is exactly the kind of thing a deploy can break."""
    section("3. Auth is enforced on /fb/scrape_url  (no spend - rejected early)")
    url = TARGETS["taverna"]["url"]
    try:
        r = requests.post(API_BASE + "/fb/scrape_url", json={"url": url}, timeout=60)
        check("no token -> 401", r.status_code == 401, "got %s" % r.status_code)
        r = requests.post(API_BASE + "/fb/scrape_url", json={"url": url},
                          headers={"Authorization": "Bearer not-a-real-jwt"}, timeout=60)
        check("garbage token -> 401", r.status_code == 401, "got %s" % r.status_code)
    except requests.RequestException as e:
        check("auth-gate probes", False, "request failed: %s" % e)


def smoke_scrape(token, key):
    """THE BILLED CHECK - one real FireCrawl scrape of one real dealer page."""
    target = TARGETS[key]
    section("4. Real scrape  (BILLED: 1 FireCrawl scrape)")
    print("  target: %s" % target["label"])
    print("  url:    %s" % target["url"])
    if target.get("known_stale"):
        print("  NOTE:   this target is recorded as stale in docs/STATE.md - a 404")
        print("          here is the endpoint behaving correctly, not a regression.")
    print()

    try:
        r = requests.post(API_BASE + "/fb/scrape_url",
                          json={"url": target["url"]},
                          headers={"Authorization": "Bearer " + token},
                          timeout=180)
    except requests.RequestException as e:
        return check("POST /fb/scrape_url", False, "request failed: %s" % e)

    if r.status_code != 200:
        return check("POST /fb/scrape_url -> 200", False,
                     "got %s: %s" % (r.status_code, r.text[:400]))
    check("POST /fb/scrape_url -> 200", True)

    data = r.json()
    print("\n  --- returned ---")
    print("  " + json.dumps({k: v for k, v in data.items() if k != "images"},
                            indent=2).replace("\n", "\n  "))
    imgs = data.get("images") or []
    print("  images: %d" % len(imgs))
    if imgs:
        print("  first:  %s" % imgs[0])
    print()

    check("Make is %s" % target["expect_make"],
          data.get("Make", "").strip().lower() == target["expect_make"].lower(),
          "got %r" % data.get("Make"))

    missing = [f for f in REQUIRED_FIELDS if not str(data.get(f, "")).strip()]
    check("all required fields populated", not missing,
          "empty: %s" % ", ".join(missing) if missing else "")

    # Mileage is checked separately: new-vehicle VDPs legitimately have no
    # odometer reading, so an empty value is only a failure on a used listing.
    if "/used/" in target["url"]:
        check("Mileage populated (used listing)",
              bool(str(data.get("Mileage", "")).strip()),
              "got %r" % data.get("Mileage"))

    check("gallery has >= %d photos" % target["min_images"],
          len(imgs) >= target["min_images"], "got %d" % len(imgs))
    check("all image URLs are absolute http(s)",
          all(isinstance(u, str) and u.startswith("http") for u in imgs))
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    default = next(k for k, v in TARGETS.items() if v.get("default"))
    ap.add_argument("--target", choices=sorted(TARGETS), default=default,
                    help="dealer page to scrape (default: %s)" % default)
    ap.add_argument("--list", action="store_true", help="list targets and exit")
    args = ap.parse_args()

    if args.list:
        for k, v in sorted(TARGETS.items()):
            flags = []
            if v.get("default"):
                flags.append("default")
            if v.get("known_stale"):
                flags.append("STALE")
            print("%-10s %s%s" % (k, v["label"],
                                  ("  [%s]" % ", ".join(flags)) if flags else ""))
        return 0

    print("*" * 70)
    print("LIVE SMOKE TEST - spends real money (1 FireCrawl scrape).")
    print("For the free, fast suite: python -m pytest api/test_scrape_endpoints.py")
    print("*" * 70)

    smoke_health()
    token = smoke_auth()
    smoke_auth_is_enforced()

    if token:
        smoke_scrape(token, args.target)
    else:
        section("4. Real scrape")
        check("scrape (skipped - no token)", False, "auth failed above")

    section("RESULT")
    if failures:
        print("  FAILED (%d): %s" % (len(failures), "; ".join(failures)))
        print("\n  A failure here is not automatically a code regression - check")
        print("  whether the dealer page is still live and shows the same vehicle")
        print("  before changing anything in api/main.py.")
        return 1
    print("  ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
