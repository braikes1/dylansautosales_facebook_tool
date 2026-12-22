# api/data/build_us_places.py
#
# Rebuilds us_places.tsv from the US Census Gazetteer places file (public domain).
# Not used by the server. Run it by hand when Census publishes a new year. From
# https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2026_Gazetteer/ take
# 2026_Gaz_place_national.zip and 2026_Gaz_zcta_national.zip (ZIP code areas), then:
#
#   python api/data/build_us_places.py 2026_Gaz_place_national.txt 2026_Gaz_zcta_national.txt

import csv
import re
import sys
from pathlib import Path

OUT = Path(__file__).with_name("us_places.tsv")

# Census adds the kind of place to the name, in lower case: "Miami city".
KIND_RE = re.compile(
    r" (CDP|city and borough|city|town|village|borough|municipality|corporation"
    r"|comunidad|zona urbana|urban county"
    r"|(?:unified|consolidated|metropolitan|metro) government)$")

# City-county governments, and names nobody types, by their everyday name.
EVERYDAY_NAMES = {
    ("GA", "Athens-Clarke County"): "Athens",
    ("GA", "Augusta-Richmond County"): "Augusta",
    ("GA", "Cusseta-Chattahoochee County"): "Cusseta",
    ("GA", "Georgetown-Quitman County"): "Georgetown",
    ("GA", "Macon-Bibb County"): "Macon",
    ("HI", "Urban Honolulu"): "Honolulu",
    ("ID", "Boise City"): "Boise",
    ("KY", "Lexington-Fayette"): "Lexington",
    ("KY", "Louisville/Jefferson County"): "Louisville",
    ("MT", "Anaconda-Deer Lodge County"): "Anaconda",
    ("MT", "Butte-Silver Bow"): "Butte",
    ("TN", "Hartsville/Trousdale County"): "Hartsville",
    ("TN", "Lynchburg, Moore County"): "Lynchburg",
    ("TN", "Nashville-Davidson"): "Nashville",
}

# Census gives the middle of the city limits, water and far islands included. For
# San Francisco that is in the ocean, 34 miles out. These cities use the middle of
# their downtown ZIP code instead.
DOWNTOWN_ZIPS = {
    ("AK", "Anchorage"): "99501",
    ("AK", "Juneau"): "99801",
    ("CA", "Los Angeles"): "90012",
    ("CA", "San Francisco"): "94103",
    ("LA", "New Orleans"): "70112",
    ("TX", "Corpus Christi"): "78401",
    ("TX", "Galveston"): "77550",
}

# More names people type for the same place.
EXTRA_NAMES = {("NY", "New York"): "New York City"}


def names(state, census_name):
    """Every name to find the place by: "San Buenaventura (Ventura) city" is two."""
    name = KIND_RE.sub("", census_name.replace(" (balance)", ""))
    if (state, name) in EVERYDAY_NAMES:
        return [EVERYDAY_NAMES[(state, name)]]
    both = re.fullmatch(r"(.+) \((.+)\)", name)
    if both:
        return list(both.groups())
    if (state, name) in EXTRA_NAMES and census_name.endswith(" city"):
        return [name, EXTRA_NAMES[(state, name)]]
    return [name]


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="|"):
            yield {k.strip(): v.strip() for k, v in r.items()}


def main(path, zip_path):
    zips = {r["GEOID"]: r for r in read(zip_path)}
    rows = []
    for r in read(path):
        for name in names(r["USPS"], r["NAME"]):
            point = r
            if r["LSAD"] != "57" and (r["USPS"], name) in DOWNTOWN_ZIPS:
                point = zips[DOWNTOWN_ZIPS[(r["USPS"], name)]]
            rows.append((r["USPS"], name, "0" if r["LSAD"] == "57" else "1",
                         f"{float(r['ALAND_SQMI']):.1f}",
                         f"{float(point['INTPTLAT']):.4f}", f"{float(point['INTPTLONG']):.4f}"))
    rows.sort()
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# US Census Bureau, {Path(path).name} (public domain). Made by build_us_places.py.\n"
                "# state, name, incorporated (1) or not (0), land square miles, latitude, longitude\n")
        f.writelines("\t".join(row) + "\n" for row in rows)
    print(f"{len(rows)} rows")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
