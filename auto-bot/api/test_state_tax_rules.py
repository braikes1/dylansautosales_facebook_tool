# api/test_state_tax_rules.py
#
# The shape of api/data/state_tax_rules.json, and the Florida rules we know to be right.
# Reads the file only: no app, no network. It cannot tell whether a rule is TRUE, only whether
# it is well formed, sourced and never half filled in.
#
# Run: python -m pytest api/test_state_tax_rules.py -v

import copy
import json
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import pytest

FILE = Path(__file__).parent / "data" / "state_tax_rules.json"
DATA = json.loads(FILE.read_text(encoding="utf-8"))
ROWS = {row["state"]: row for row in DATA["states"]}

STATES = (
    "AK AL AR AZ CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS MT NC ND NE NH NJ NM NV NY "
    "OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY"
).split()

# The lessor's choice here is only about when tax is due: the payments are taxed either way.
LESSOR_CHOICE_OF_TIMING = {"NM"}

RULE_KEYS = {"value", "basis", "source_url", "read_on", "quote", "note"}


# --- what each value may look like -------------------------------------------------------------

def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def text(v):
    return isinstance(v, str) and bool(v.strip())


def depends(v):
    return isinstance(v, dict) and set(v) == {"depends"} and text(v["depends"])


def one_of(*allowed):
    return lambda v: isinstance(v, str) and v in allowed


def percent(v):
    return number(v) and 0 <= v <= 15


def dollars(v):
    return number(v) and v > 0


def tier(t):
    """One condition and one effect: another rate, a flat tax instead, or an extra rate on its own base."""
    if not (isinstance(t, dict) and text(t.get("applies_when"))):
        return False
    effect = {k: v for k, v in t.items() if k != "applies_when"}
    if set(effect) == {"rate"}:
        return percent(effect["rate"])
    if set(effect) == {"flat_amount"}:
        return dollars(effect["flat_amount"])
    return set(effect) == {"extra_rate", "taxed_on"} and percent(effect["extra_rate"]) and text(effect["taxed_on"])


def rate(v):
    if not isinstance(v, dict):
        return percent(v) or v == "not_applicable"
    if set(v) == {"schedule"}:
        return text(v["schedule"])
    return (
        {"base"} < set(v) <= {"base", "flat_amount", "tiers", "taxed_on"}
        and percent(v["base"])
        and ("flat_amount" not in v or dollars(v["flat_amount"]))
        and ("taxed_on" not in v or text(v["taxed_on"]))
        and ("tiers" not in v or (isinstance(v["tiers"], list) and bool(v["tiers"]) and all(map(tier, v["tiers"]))))
    )


def amount_and_detail(v):
    return (v["amount"] is None or (number(v["amount"]) and v["amount"] > 0)) and text(v["detail"])


def cap(v):
    if isinstance(v, list):
        return bool(v) and all(isinstance(x, dict) and cap(x) for x in v)
    if isinstance(v, dict):
        return (
            set(v) == {"applies_to", "type", "amount", "detail"}
            and v["applies_to"] in ("state", "local", "total")
            and v["type"] in ("max_taxable_amount", "max_tax", "other")
            and amount_and_detail(v)
        )
    return v in ("none", "not_applicable")


def money_cap(v):
    if isinstance(v, dict):
        return set(v) == {"amount", "detail"} and amount_and_detail(v)
    return v in ("none", "not_applicable")


def taxed(v):
    return one_of("taxed", "not_taxed", "not_applicable")(v) or depends(v)


def taxed_on_lease(v):
    return taxed(v) or v == "no_effect"


def yes_no(v):
    return isinstance(v, bool) or v == "not_applicable" or depends(v)


SHAPE = {
    "purchase": {
        "state_rate": rate,
        "replacement_tax": lambda v: v in ("none", "not_applicable")
        or (isinstance(v, dict) and set(v) == {"name"} and text(v["name"])),
        "local_tax_applies": lambda v: isinstance(v, bool) or depends(v),
        "cap": cap,
        "rate_location": lambda v: one_of("buyer", "dealer", "not_applicable")(v) or depends(v),
    },
    "fees": {
        "doc_fee": taxed,
        "dealer_prep_fee": taxed,
        "tag_agency_or_efiling_fee": taxed,
        "title_fee": taxed,
        "registration_fee": taxed,
        "service_contract": taxed,
        "gap": taxed,
    },
    "trade_in": {"reduces_taxable_price": yes_no, "cap": money_cap},
    "manufacturer_rebate": {"reduces_taxable_price": yes_no},
    "lease": {
        "method": lambda v: one_of("each_payment", "total_of_payments", "full_price", "title_or_value_tax",
                                   "not_applicable")(v) or depends(v),
        "rate": rate,
        "cap": cap,
        "down_payment": taxed_on_lease,
        "trade_in": taxed_on_lease,
        "signing_fees": taxed_on_lease,
    },
    "doc_fee_cap": money_cap,
}


def rules_of(row):
    """Every (path, rule, value check) in one state's row."""
    for section, checks in SHAPE.items():
        if callable(checks):
            yield section, row[section], checks
        else:
            for name, check in checks.items():
                yield f"{section}.{name}", row[section][name], check


def problems(row):
    """Everything wrong with one row, in words. Empty when the row is well formed."""
    found = []
    if set(row) != {"state", "name", "effective_notes"} | set(SHAPE):
        return [f"wrong keys: {sorted(row)}"]
    for section, checks in SHAPE.items():
        if not callable(checks) and set(row[section]) != set(checks):
            return [f"{section}: wrong keys: {sorted(row[section])}"]
    if not text(row["name"]):
        found.append("no name")
    if not (isinstance(row["effective_notes"], list) and all(text(n) for n in row["effective_notes"])):
        found.append("effective_notes is not a list of texts")

    for path, rule, valid in rules_of(row):
        if set(rule) != RULE_KEYS:
            found.append(f"{path}: wrong keys: {sorted(rule)}")
            continue
        if rule["note"] is not None and not text(rule["note"]):
            found.append(f"{path}: empty note")
        if rule["value"] is None:
            # Unknown is unknown: no source to hide behind, and a note on where we looked.
            if any(rule[k] is not None for k in ("basis", "source_url", "read_on", "quote")):
                found.append(f"{path}: null value with a source")
            if not text(rule["note"]):
                found.append(f"{path}: null value with no note")
            continue
        if not valid(rule["value"]):
            found.append(f"{path}: bad value {rule['value']!r}")
        if rule["basis"] not in ("explicit", "general_rule"):
            found.append(f"{path}: bad basis {rule['basis']!r}")
        if not text(rule["quote"]):
            found.append(f"{path}: no quote")
        if not official(rule["source_url"]):
            found.append(f"{path}: not an official source: {rule['source_url']}")
        if not read_date(rule["read_on"]):
            found.append(f"{path}: bad read_on {rule['read_on']!r}")
    return found


def official(url):
    """A government site, or one the file lists as official together with the reason."""
    if not text(url):
        return False
    parts = urlparse(url)
    host = parts.hostname or ""
    return parts.scheme in ("http", "https") and (
        host.endswith((".gov", ".us"))
        or host in DATA["official_sources_not_gov"]
        or url in DATA["official_sources_not_gov"]
    )


def read_date(value):
    try:
        return date(2026, 12, 1) <= date.fromisoformat(value) <= date.fromisoformat(DATA["compiled_on"])
    except (TypeError, ValueError):
        return False


# --- the file ----------------------------------------------------------------------------------

def test_the_file_says_which_day_it_describes():
    assert set(DATA) == {"effective_on", "compiled_on", "definitions", "official_sources_not_gov", "states"}
    assert DATA["effective_on"] == "2027-01-01"
    date.fromisoformat(DATA["compiled_on"])


def test_one_row_for_each_state_and_dc_in_order():
    assert len(STATES) == 51
    assert [row["state"] for row in DATA["states"]] == STATES


@pytest.mark.parametrize("state", STATES)
def test_row_is_well_formed(state):
    assert problems(ROWS[state]) == []


def test_every_extra_official_source_is_used_and_explained():
    used = set()
    for row in DATA["states"]:
        for _, rule, _ in rules_of(row):
            if rule["source_url"]:
                used |= {rule["source_url"], urlparse(rule["source_url"]).hostname}
    extra = DATA["official_sources_not_gov"]
    assert set(extra) <= used
    assert all(text(why) for why in extra.values())
    # Anyone can put a file on Google Drive: only single files may be listed, never the host.
    assert "drive.google.com" not in extra


@pytest.mark.parametrize("state", STATES)
def test_row_agrees_with_itself(state):
    row = ROWS[state]
    value = {path: rule["value"] for path, rule, _ in rules_of(row)}
    if value["trade_in.reduces_taxable_price"] in (False, "not_applicable"):
        assert value["trade_in.cap"] in (None, "not_applicable"), "a cap on a credit that does not exist"
    if value["purchase.local_tax_applies"] is True:
        assert value["purchase.rate_location"] != "not_applicable", "local tax needs a place to take the rate from"
    if depends(value["lease.method"]) and "lessor" in value["lease.method"]["depends"].lower():
        # The lessor chooses how tax is paid, so a plain "taxed" would tax the customer twice under the other choice.
        assert value["lease.down_payment"] != "taxed" or state in LESSOR_CHOICE_OF_TIMING


# --- Florida, which we know --------------------------------------------------------------------

def test_florida():
    value = {path: rule["value"] for path, rule, _ in rules_of(ROWS["FL"])}
    assert value["purchase.state_rate"] == 6
    assert value["purchase.replacement_tax"] == "none"
    assert value["purchase.local_tax_applies"] is True
    for path in ("purchase.cap", "lease.cap"):
        assert value[path]["applies_to"] == "local"
        assert value[path]["type"] == "max_taxable_amount"
        assert value[path]["amount"] == 5000
    assert value["lease.method"] == "each_payment"
    assert value["fees.doc_fee"] == "taxed"
    assert value["fees.dealer_prep_fee"] == "taxed"
    assert value["fees.title_fee"] == "not_taxed"
    assert value["fees.registration_fee"] == "not_taxed"
    assert value["trade_in.reduces_taxable_price"] is True
    assert value["manufacturer_rebate.reduces_taxable_price"] is False


# --- the checks themselves can fail ------------------------------------------------------------

@pytest.mark.parametrize("path, change", [
    ("doc_fee", {"value": "yes"}),
    ("doc_fee", {"value": True}),
    ("doc_fee", {"value": None}),
    ("doc_fee", {"source_url": None}),
    ("doc_fee", {"source_url": "https://www.example-tax-blog.com/florida"}),
    ("doc_fee", {"source_url": "https://floridarevenue.gov.example.com/"}),
    ("doc_fee", {"quote": ""}),
    ("doc_fee", {"read_on": "soon"}),
    ("doc_fee", {"basis": "guess"}),
    ("doc_fee", {"extra": 1}),
])
def test_a_broken_rule_is_caught(path, change):
    row = copy.deepcopy(ROWS["FL"])
    assert problems(row) == []
    row["fees"][path].update(change)
    assert len(problems(row)) >= 1


@pytest.mark.parametrize("value", [
    {"base": 5.0},
    {"base": 5.0, "tiers": []},
    {"base": 5.0, "tiers": [{"applies_when": "over $50,000"}]},
    {"base": 5.0, "tiers": [{"applies_when": "over $50,000", "extra_rate": 1.0}]},
    {"base": 5.0, "tiers": [{"applies_when": "over $50,000", "rate": 6.0, "flat_amount": 10}]},
    {"base": 5.0, "flat_amount": "10"},
    {"schedule": " "},
    50,
    True,
])
def test_a_broken_rate_is_caught(value):
    assert not rate(value)


def test_a_missing_rule_is_caught():
    row = copy.deepcopy(ROWS["FL"])
    del row["lease"]["down_payment"]
    assert problems(row) != []
