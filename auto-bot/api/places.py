# api/places.py
#
# US city names and their coordinates, for "Source" searches by city. Visor has no
# city parameter, only a point and a radius. Data: data/us_places.tsv, from the
# US Census Gazetteer places file (public domain). No network and no cost.
#
# The file has cities, towns, villages and census-designated places. It does not
# have New York City's boroughs, or townships such as Edison, NJ: those callers
# need a ZIP.

import bisect
import heapq
import re
import threading
import unicodedata
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple

DATA_FILE = Path(__file__).with_name("data") / "us_places.tsv"
MAX_SUGGESTIONS = 10

_SHORT_FORMS = {"saint": "st", "fort": "ft", "mount": "mt"}
_LONG_FORMS = {short: long for long, short in _SHORT_FORMS.items()}

STATES = {name.replace(" ", ""): code for code, name in {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "DC": "district of columbia",
    "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho", "IL": "illinois",
    "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york",
    "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon",
    "PA": "pennsylvania", "PR": "puerto rico", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont",
    "VA": "virginia", "WA": "washington", "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
}.items()}


class Place(NamedTuple):
    state: str
    name: str
    incorporated: bool
    land: float
    latitude: float
    longitude: float


def words(text: str) -> List[str]:
    """Lower case, no accents, no punctuation: "Coeur d'Alene" -> coeur, dalene."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", re.sub(r"['’]", "", plain.casefold()))


def _keys(name: str, space: str = "") -> List[str]:
    """ "St. Louis" is found as stlouis and as saintlouis."""
    parts = words(name)
    return list({space.join(forms.get(p, p) for p in parts)
                 for forms in ({}, _SHORT_FORMS, _LONG_FORMS)})


def _same_name_order(place: Place) -> Tuple[bool, float, float]:
    """Two places with one name in one state: the real city, then the larger."""
    return (not place.incorporated, -place.land, place.latitude)


def _size(place: Place) -> float:
    # The file has no population, so land area stands in for it. Census-designated
    # places can be big (Arlington, VA) but many are empty desert, so they count less.
    return place.land if place.incorporated else min(place.land, 60) / 2


class _Index:
    def __init__(self) -> None:
        self.rows: List[Tuple[str, Place]] = []
        with open(DATA_FILE, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#"):
                    continue
                state, name, incorporated, land, lat, lon = line.rstrip("\n").split("\t")
                place = Place(state, name, incorporated == "1", float(land), float(lat), float(lon))
                self.rows.extend((key, place) for key in _keys(name))
        self.rows.sort(key=lambda row: row[0])
        self.keys = [key for key, _ in self.rows]
        self.states = {place.state for _, place in self.rows}
        # Under both "spring hill" and "springhill": Florida has one of each.
        self.exact: Dict[Tuple[str, str], Place] = {}
        for place in {place for _, place in self.rows}:
            for key in _keys(place.name) + _keys(place.name, " "):
                held = self.exact.get((place.state, key))
                if held is None or self._order(key, place) < self._order(key, held):
                    self.exact[(place.state, key)] = place

    @staticmethod
    def _order(key: str, place: Place) -> Tuple[bool, bool, float, float]:
        # A name spelled exactly this way comes before one that only joins to it.
        return (key not in _keys(place.name, " "), *_same_name_order(place))


_index: Optional[_Index] = None
_lock = threading.Lock()


def _get_index() -> _Index:
    """Read once, on first use."""
    global _index
    with _lock:
        if _index is None:
            _index = _Index()
        return _index


def find(city: str, state: str) -> Optional[Place]:
    exact, state, parts = _get_index().exact, state.strip().upper(), words(city)
    return exact.get((state, " ".join(parts))) or exact.get((state, "".join(parts)))


def suggest(text: str, state: Optional[str] = None) -> List[Dict[str, str]]:
    """
    Cities whose name starts with `text`, best first. "springfield, il" and
    "springfield il" also work.
    """
    index = _get_index()
    if state:
        return _starting_with(index, text, {state.strip().upper()})
    before_comma, comma, after_comma = text.partition(",")
    if comma:
        typed = "".join(words(after_comma))
        codes = {code for name, code in STATES.items() if name.startswith(typed)}
        return _starting_with(index, before_comma, codes | {typed.upper()})
    parts = text.split()
    in_state: List[Dict[str, str]] = []
    for count in (1, 2, 3):  # "miami fl", "raleigh north carolina"
        if len(parts) > count:
            last = "".join(words(" ".join(parts[-count:])))
            code = STATES.get(last) or (last.upper() if last.upper() in index.states else None)
            if code:
                in_state += _starting_with(index, " ".join(parts[:-count]), {code})
    # The last word can also be the start of a name ("port or" for Port Orange).
    return _unique(in_state + _starting_with(index, text))


def _starting_with(index: _Index, text: str, states: Iterable[str] = ("",)) -> List[Dict[str, str]]:
    """`states` can hold the start of a state code, while it is being typed."""
    states = tuple(states)
    key = "".join(words(text))
    if len(key) < 2:
        return []
    found = []
    for i in range(bisect.bisect_left(index.keys, key), len(index.keys)):
        if not index.keys[i].startswith(key):
            break
        place = index.rows[i][1]
        if place.state.startswith(states):
            found.append((-_size(place), place.name, place.state, index.keys[i] == key,
                          (place.latitude, place.longitude)))
    # Extra rows, because one city can be found under two keys.
    best = heapq.nsmallest(MAX_SUGGESTIONS * 3, found)
    # The largest match, then towns with exactly this name, then the rest: "nash"
    # is probably Nashville, but "spring" must still offer Spring, TX.
    exact = heapq.nsmallest(MAX_SUGGESTIONS // 2, (row for row in found if row[3]))
    # One place under two names ("New York", "New York City") is offered once.
    places = {}
    for _, name, st, _, point in best[:1] + exact + best:
        places.setdefault(point, {"city": name, "state": st})
    return _unique(list(places.values()))


def _unique(cities: List[Dict[str, str]]) -> List[Dict[str, str]]:
    return list({(c["city"], c["state"]): c for c in cities}.values())[:MAX_SUGGESTIONS]
