# api/source_options.py
#
# Make, model, trim and year NAMES for the "Source" search form, from Visor's
# GET /v1/facets, and matching typed text such as "toyota cam" to them.
#
# Rules this file must keep:
#   - Only names are kept, in memory, for 24 hours, in a cache of fixed size.
#     Never counts, prices, listings or offers.
#   - suggest() never calls Visor. The names it searches are loaded in the
#     background, a make at a time, once every 24 hours.
#   - Facets cost $0.003 a call. They have their own daily limit, separate from
#     the user's searches. A restart does not reset it: Visor's own (free) usage
#     report is read before the first paid call. That report can run behind, so
#     the hard stop on spend is still the monthly cap in the Visor dashboard.

import math
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import date, datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from fastapi import HTTPException

# Loaded two ways, like main.py.
try:  # pragma: no cover - import shim
    from . import source
    from .places import words
except ImportError:  # pragma: no cover - import shim
    import source  # type: ignore
    from places import words  # type: ignore

UTC = timezone.utc

FACET_COST_MICROS = 3000        # $0.003
DEFAULT_DAILY_LIMIT = 50        # $0.15
MAX_DAILY_LIMIT = 55            # $0.165. The env var cannot go above this.
# Two servers can overlap during a deploy, each unaware of the other's calls
# since its last check, or still on their way. These three numbers together keep
# that under $0.20 (66 calls); see test_the_numbers_fit_together.
USAGE_CHECK_EVERY = 5           # paid calls between reads of Visor's usage report
MAX_CALLS_AT_ONCE = 4
USER_DAILY_LIMIT = 20           # so one person cannot use up everyone's lists
KEPT_FOR_USERS = 20             # the background loader stops when this many are left

USAGE_TIMEOUT_SECONDS = 5
FACET_TIMEOUT_SECONDS = 10
MAX_WAITING = 12                # requests waiting for someone else's call; sign-in shares the threads

FACET_VALUE_LIMIT = 100         # Visor's maximum
CACHE_SECONDS = 24 * 60 * 60
CACHE_ENTRIES = 256             # each holds at most 200 short names
PAUSE_SECONDS = 60              # after a failure, before the next try; doubles each time
MAX_PAUSE_SECONDS = 30 * 60

# Typed text is matched to the models of the most listed makes. 1 + 20 calls,
# $0.063, once a day. Other makes join when someone opens their model list.
INDEX_MAKES = 20
INDEX_GAP_SECONDS = 2           # Visor's first tier allows 60 calls a minute
INDEX_MAX_FAILURES = 3          # then a make is left out
MAX_SUGGESTIONS = 10

# The form has its own fields for these.
_SKIPPED_WORD_RE = re.compile(r"(19|20)\d\d|new|used|certified|cpo")
_ALIASES = {"chevy": "chevrolet", "vw": "volkswagen", "infinity": "infiniti"}
_SHORT_MAKES = {"mercedes": "mercedesbenz", "benz": "mercedesbenz", "alfa": "alfaromeo",
                "aston": "astonmartin", "rolls": "rollsroyce"}

# Our own list, so that a make always matches, even when Visor's names cannot be
# loaded. Roughly the best sellers first, then makes no longer sold new. Visor's
# own spelling and order win once its list is loaded.
KNOWN_MAKES = (
    "Toyota", "Ford", "Chevrolet", "Honda", "Nissan", "Hyundai", "Kia", "Jeep", "GMC", "Subaru",
    "Ram", "Tesla", "BMW", "Mazda", "Volkswagen", "Mercedes-Benz", "Lexus", "Dodge", "Buick",
    "Audi", "Cadillac", "Chrysler", "Acura", "Volvo", "Land Rover", "Lincoln", "INFINITI",
    "Porsche", "Genesis", "Mitsubishi", "MINI", "Rivian", "Jaguar", "Alfa Romeo", "FIAT",
    "Maserati", "Polestar", "Lucid", "VinFast", "INEOS", "Bentley", "Ferrari", "Lamborghini",
    "Aston Martin", "Rolls-Royce", "McLaren", "Lotus", "Scion", "Pontiac", "Saturn", "Mercury",
    "Hummer", "Saab", "Suzuki", "Oldsmobile", "Plymouth", "Isuzu", "smart", "Fisker", "Maybach")


# ── the daily limit ──────────────────────────────────────────────────────────

class FacetLimiter:
    """
    Counts paid facet calls for the current UTC day.

    A plain in-memory count would start again at zero on every restart, and
    loading the names again each time could pass the daily budget. So the count
    also takes in what Visor says the account spent on facets today. When that
    report cannot be read, no paid call is made.
    """

    def __init__(self, now=lambda: datetime.now(UTC)):
        self._now = now
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self._day = None
        self._used = 0
        self._by_user: Dict[str, int] = {}
        self._until_check = 0
        self._check_failed_until = 0.0

    def take(self, user: Optional[str] = None) -> date:
        """
        Count one call and return its day, or raise. Without a user it is the background loader,
        which leaves some calls for people.
        """
        limit = min(source._env_limit("SOURCE_OPTIONS_DAILY_LIMIT", DEFAULT_DAILY_LIMIT),
                    MAX_DAILY_LIMIT)
        if user is None:
            limit = max(0, limit - KEPT_FOR_USERS)
        # The lock is held while the usage report is read, so that no paid call
        # can slip out before the first answer.
        with self._lock:
            now = self._now()
            if self._day != now.date():
                self._day, self._used, self._until_check = now.date(), 0, 0
                self._by_user = {}
            if self._used < limit and self._until_check == 0:
                self._check_usage(now)
            if self._used >= limit or self._by_user.get(user or "", 0) >= USER_DAILY_LIMIT:
                raise source.daily_limit_error(
                    now, "source_options_limit",
                    "Make and model lists have reached their limit for today.")
            self._used += 1
            self._until_check -= 1
            if user is not None:
                self._by_user[user] = self._by_user.get(user, 0) + 1
            return self._day

    def give_back(self, day: date, user: Optional[str] = None) -> None:
        """Visor refused the call taken on `day`, so it was not billed."""
        with self._lock:
            if day != self._day:
                return
            self._used = max(0, self._used - 1)
            if user is not None and self._by_user.get(user):
                self._by_user[user] -= 1

    def _check_usage(self, now: datetime) -> None:
        # Whoever queued behind a failed check fails at once, not one by one.
        if time.monotonic() < self._check_failed_until:
            raise source._unavailable()
        try:
            self._used = max(self._used, _facet_calls_today(now))
        except HTTPException:
            self._check_failed_until = time.monotonic() + PAUSE_SECONDS
            raise
        self._until_check = USAGE_CHECK_EVERY


def _facet_calls_today(now: datetime) -> int:
    """From GET /v1/usage: free, but the key needs the usage.read permission."""
    today = now.strftime("%Y-%m-%d")
    try:
        rows = source._visor_get(
            "/usage",
            {"start_date": today, "end_date": today, "metering_class": "facet_counts"},
            lambda: None, timeout=USAGE_TIMEOUT_SECONDS).get("data")
        if not isinstance(rows, list):
            raise source._unavailable()
        # Whichever is higher, in case Visor raises the price.
        return sum(max(int(row["requests"]), math.ceil(row["charged_micros"] / FACET_COST_MICROS))
                   for row in rows)
    except (HTTPException, KeyError, TypeError, ValueError):
        print("[source] no make/model lists: Visor's usage report could not be read. "
              "The key needs the usage.read permission.", flush=True)
    raise source._unavailable()


limiter = FacetLimiter()


# ── the name cache ───────────────────────────────────────────────────────────

class Names(NamedTuple):
    names: Tuple[str, ...]      # most listed first
    words: Tuple[Tuple[str, ...], ...]  # _search_words() of each name
    truncated: bool             # Visor has more than it can return
    years: Tuple[int, ...]      # newest first; empty when the call named a year


Key = Tuple[Optional[int], Optional[str], Optional[str]]  # year, make, model

_lock = threading.Lock()
_cache: "OrderedDict[Key, Tuple[float, Names]]" = OrderedDict()
_loading: Dict[Key, "Future[Names]"] = {}
_calls = threading.BoundedSemaphore(MAX_CALLS_AT_ONCE)
_waiting = threading.BoundedSemaphore(MAX_WAITING)
_pause: Optional[Tuple[float, HTTPException]] = None  # no paid call before this time
_failures_in_a_row = 0
_index_running = False
_index_retry_at = 0.0
_index_failures: Dict[str, int] = {}  # make -> times its models could not be loaded


def reset() -> None:
    """For tests."""
    global _pause, _failures_in_a_row, _index_running, _index_retry_at
    with _lock:
        _cache.clear()
        _loading.clear()
        _index_failures.clear()
        _pause = None
        _failures_in_a_row = 0
        _index_running = False
        _index_retry_at = 0.0
    limiter.reset()


def _cached(key: Key) -> Optional[Names]:
    """Call with _lock held."""
    held = _cache.get(key)
    if held is None:
        return None
    if time.monotonic() - held[0] >= CACHE_SECONDS:
        del _cache[key]
        return None
    _cache.move_to_end(key)
    return held[1]


def _load(year: Optional[int] = None, make: Optional[str] = None,
          model: Optional[str] = None, *, user: Optional[str] = None) -> Names:
    """
    Makes, the models of a make, or the trims of a model. From the cache, or
    one paid call. People who ask for the same list at once share that call.
    """
    key = (year, make, model)
    with _lock:
        names = _cached(key)
        if names is not None:
            return names
        shared = _loading.get(key)
        if shared is None and _pause and time.monotonic() < _pause[0]:
            raise _copy(_pause[1])
        places_left = _calls if shared is None else _waiting
        if not places_left.acquire(blocking=False):
            raise source._error(503, "source_busy", "Vehicle search is busy. Try again in a minute.",
                                headers={"Retry-After": "5"})
        if shared is None:
            mine: "Future[Names]" = Future()
            _loading[key] = mine
    try:
        return _load_from_visor(key, user, mine) if shared is None else _wait_for(shared)
    finally:
        places_left.release()


def _wait_for(shared: "Future[Names]") -> Names:
    try:
        return shared.result(timeout=2 * (USAGE_TIMEOUT_SECONDS + FACET_TIMEOUT_SECONDS))
    except HTTPException as e:
        raise _copy(e)
    except FutureTimeout:
        raise source._unavailable()


def _load_from_visor(key: Key, user: Optional[str], mine: "Future[Names]") -> Names:
    global _pause, _failures_in_a_row
    try:
        names = _fetch(*key, user)
    except BaseException as e:
        with _lock:
            _loading.pop(key, None)
            # Calls that fail together are one failure, not several in a row.
            paused = _pause is not None and time.monotonic() < _pause[0]
            if not paused and not (isinstance(e, HTTPException) and e.status_code == 429):
                failure = _copy(e) if isinstance(e, HTTPException) else source._unavailable()
                wait = min(PAUSE_SECONDS * 2 ** min(_failures_in_a_row, 10), MAX_PAUSE_SECONDS)
                _failures_in_a_row += 1
                _pause = (time.monotonic() + wait, failure)
        mine.set_exception(e)
        raise
    with _lock:
        _failures_in_a_row = 0
        if key == (None, None, None):
            _index_failures.clear()  # a new day's list: every make gets another chance
        _cache[key] = (time.monotonic(), names)
        while len(_cache) > CACHE_ENTRIES:
            _cache.popitem(last=False)
        _loading.pop(key, None)
    mine.set_result(names)
    return names


def _copy(e: HTTPException) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.detail, headers=e.headers)


def _fetch(year: Optional[int], make: Optional[str], model: Optional[str],
           user: Optional[str]) -> Names:
    facet = "trim" if model else "model" if make else "make"
    # The price is per call, not per facet, so the years come free.
    params: Dict[str, Any] = {"facets": facet if year else f"{facet},year",
                              "facet_value_limit": FACET_VALUE_LIMIT}
    for name, value in (("year", year), ("make", make), ("model", model)):
        if value:
            params[name] = value

    taken: List[date] = []
    body = source._visor_get("/facets", params, lambda: taken.append(limiter.take(user)),
                             not_billed=lambda: limiter.give_back(taken[0], user),
                             timeout=FACET_TIMEOUT_SECONDS)
    facets = source._dict(source._dict(body.get("data")).get("facets"))
    if not isinstance(facets.get(facet), list):
        print("[source] Visor facets answer has no list of names", flush=True)
        raise source._unavailable()
    cut = source._dict(body.get("meta")).get("truncated_facets") or []
    # Never offer a name that /source/search would refuse.
    names = tuple(dict.fromkeys(
        v for v in _values(facets, facet)
        if len(v) <= source.NAME_MAX_LENGTH and re.match(source.NAME_PATTERN, v)))
    return Names(
        names=names,
        words=tuple(_search_words(name) for name in names),
        truncated=facet in cut,
        years=tuple(sorted({int(v) for v in _values(facets, "year")
                            if re.fullmatch(r"(19|20)\d\d", v)}, reverse=True)))


def _values(facets: Dict[str, Any], facet: str) -> List[str]:
    return [str(bucket["value"]).strip() for bucket in source._dicts(facets.get(facet))
            if bucket.get("value") is not None]


# ── the lists for the form ───────────────────────────────────────────────────

def options(user: str, year: Optional[int] = None, make: Optional[str] = None,
            model: Optional[str] = None) -> Dict[str, Any]:
    """
    Makes; or the models of `make`; or the trims of `make` and `model`.

    Names are checked against the lists first, so a wrong one costs nothing. A
    cold cache can need up to 3 paid calls (makes, models, trims).
    """
    result: Dict[str, Any] = {
        "year": year, "make": make, "model": model,
        "years": None, "makes": None, "models": None, "trims": None,
        "truncated": False, "unmatched": []}
    listed = "trims" if model else "models" if make else "makes"

    def unknown(param: str, value: Any, truncated: bool = False) -> Dict[str, Any]:
        # When Visor has more names than it can return, this may be one of the
        # rest, so it is not called wrong. Not worth a paid call to find out.
        return {**result, listed: [], "truncated": truncated,
                "unmatched": [] if truncated else [{"param": param, "value": value}]}

    top = _load(user=user)
    if year and year not in top.years:
        return unknown("year", year)
    if make:
        found = _same_name(make, top)
        if found is None:
            return unknown("make", make, top.truncated)
        result["make"] = make = found
    if model:
        models = _load(make=make, user=user)
        found = _same_name(model, models)
        if found is None:
            return unknown("model", model, models.truncated)
        result["model"] = model = found

    names = _load(year, make, model, user=user)
    result[listed] = list(names.names)
    result["truncated"] = names.truncated
    if not year:
        result["years"] = list(names.years)
    return result


def _same_name(typed: str, known: Names) -> Optional[str]:
    """Visor's spelling of a name: "f150" is "F-150"."""
    typed = typed.strip()
    if typed in known.names:
        return typed
    joined = "".join(words(typed))
    for name, name_words in zip(known.names, known.words):
        if joined and name_words[-1] == joined:
            return name
    return None


# ── matching typed text ──────────────────────────────────────────────────────

def suggest(text: str) -> Dict[str, Any]:
    """
    "toyota cam" or "camry" -> make and model, best first. Reads only the names
    already in memory. `ready` is false while they are still being loaded; until
    then a make still matches, from KNOWN_MAKES.
    """
    ready = prepare_suggestions()
    typed = [_ALIASES.get(w, w) for w in words(text)]
    typed = [w for w in typed if not _SKIPPED_WORD_RE.fullmatch(w)] or typed  # "used 2022 camry"

    with _lock:
        top = _cached((None, None, None))
        makes = [(make, make_words, _cached((None, make, None)), rank)
                 for make, make_words, rank in _all_makes(top)]
    found = _find(typed, makes) if len("".join(typed)) >= 2 else []
    named = [] if found else _named_makes(typed, makes)
    # "toyota camry se" has no match, "toyota camry" does.
    while not found and len("".join(typed := typed[:-1])) >= 2:
        found = _find(typed, makes)
    found.sort(key=lambda row: row[0])
    if named:
        # A make named in full anywhere ("mustang ford") is always offered. It replaces
        # other makes that were only guessed, but never a model ("hummer ev pickup").
        found = [row for row in found if row[2] or row[1] in named]
        have = {row[1] for row in found}
        added = [(None, make, None) for make in named if make not in have][:MAX_SUGGESTIONS]
        found = found[:MAX_SUGGESTIONS - len(added)] + added
    return {"suggestions": [{"make": make, "model": model}
                            for _, make, model in found[:MAX_SUGGESTIONS]],
            "ready": ready}


def _all_makes(top: Optional[Names]) -> List[Tuple[str, Tuple[str, ...], int]]:
    """
    Visor's makes, if loaded, then any of KNOWN_MAKES it did not list, each with
    its place in the results. Makes come before models (0), except one that is not
    in Visor's full list: it has no cars for sale, so it comes after them (4).
    """
    makes = [(make, make_words, 0) for make, make_words in zip(top.names, top.words)] if top else []
    listed = {make_words[-1] for _, make_words, _ in makes}
    rank = 4 if makes and not top.truncated else 0
    known = ((make, _search_words(make), rank) for make in KNOWN_MAKES)
    return makes + [row for row in known if row[1][-1] not in listed]


_Make = Tuple[str, Tuple[str, ...], Optional[Names], int]


def _named_makes(typed: List[str], makes: List[_Make]) -> List[str]:
    """Makes named in full somewhere in the text: "black ford", "escalade cadillac"."""
    runs = {"".join(typed[i:i + n]) for i in range(len(typed)) for n in (1, 2, 3)}
    runs |= {_SHORT_MAKES[run] for run in runs if run in _SHORT_MAKES}
    return [make for make, make_words, _, _ in makes if make_words[-1] in runs]


def _find(typed: List[str], makes: List[_Make]) -> List[Tuple[Any, str, Optional[str]]]:
    """(sort key, make, model) for every match. The make alone has model None."""
    found: List[Tuple[Any, str, Optional[str]]] = []
    for make_order, (make, make_words, names, rank) in enumerate(makes):
        # What can be left for the model once some words name the make. They come
        # first or last: "toyota cam", "camry toyota", "camry".
        rests = [typed]
        for i in range(1, len(typed) + 1):
            if _match(typed[:i], make_words):
                rests.append(typed[i:])
            if i < len(typed) and _match(typed[i:], make_words):
                rests.append(typed[:i])
        if [] in rests:
            found.append(((rank, make_order, 0), make, None))
        models = zip(names.names, names.words) if names else ()
        for model_order, (model, model_words) in enumerate(models):
            best = min((_match(rest, model_words) or 9 if rest else 2 for rest in rests))
            if best < 9:
                found.append(((best, model_order, make_order), make, model))
    return found


def _match(typed: List[str], known: Tuple[str, ...]) -> int:
    """1: the whole name. 2: its start. 3: each word starts a different word of it. 0: no."""
    joined, whole = "".join(typed), known[-1]
    if joined == whole:
        return 1
    if whole.startswith(joined):
        return 2
    left = list(known[:-1])
    for word in typed:
        hit = next((k for k in left if k.startswith(word)), None)
        if hit is None:
            return 0
        left.remove(hit)
    return 3


def _search_words(name: str) -> Tuple[str, ...]:
    """ "F-150" -> f, 150, f150. The last one is always the whole name."""
    parts = words(name)
    return (*parts, "".join(parts))


# ── loading the names to match, in the background ────────────────────────────

def _index_missing() -> Optional[List[str]]:
    """Makes whose models are not loaded. None when even the makes are not."""
    with _lock:
        top = _cached((None, None, None))
        if top is None:
            return None
        missing = [m for m in top.names[:INDEX_MAKES] if _cached((None, m, None)) is None
                   and _index_failures.get(m, 0) < INDEX_MAX_FAILURES]
        # One that failed goes last, so it cannot hold up the rest.
        return sorted(missing, key=lambda m: _index_failures.get(m, 0))


def prepare_suggestions() -> bool:
    """True when the names are loaded; if not, starts loading them."""
    global _index_running
    if _index_missing() == []:
        return True
    with _lock:
        if _index_running or time.monotonic() < max(_index_retry_at, _pause[0] if _pause else 0):
            return False
        _index_running = True
    try:
        _run_in_background(_fill_index)
    except RuntimeError:  # no thread to be had; a later keystroke tries again
        with _lock:
            _index_running = False
    return False


def _run_in_background(work) -> None:
    threading.Thread(target=work, name="source-names", daemon=True).start()


def _fill_index() -> None:
    """Loads what is missing, most listed makes first. Stops at the first failure."""
    global _index_running, _index_retry_at
    make = None
    try:
        _load()
        for make in _index_missing() or []:
            time.sleep(INDEX_GAP_SECONDS)
            _load(make=make)
        return
    except Exception as e:
        # Out of budget, or Visor is failing. What is loaded stays usable, and a
        # later suggest() carries on from here. A 429 here is always our own daily
        # limit, reached by a few restarts in one day; Visor's 429 arrives as 503.
        status = e.status_code if isinstance(e, HTTPException) else type(e).__name__
        code = source._dict(getattr(e, "detail", None)).get("code", "")
        print(f"[source] name loading stopped: {status} {code}".rstrip(), flush=True)
        with _lock:
            _index_retry_at = time.monotonic() + PAUSE_SECONDS
            if make and status not in (429, 503):
                _index_failures[make] = _index_failures.get(make, 0) + 1
    finally:
        with _lock:
            _index_running = False
