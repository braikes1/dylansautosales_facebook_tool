# Source: form lists, autofill and city search (branch `source-options`)

**What changed:** `GET /source/options`, `/source/suggest` and `/source/cities`; `/source/search` also takes `city`
and `state`. New `api/source_options.py`, `api/places.py`, `api/data/`, `api/test_source_options.py`; small edits to
`api/source.py` and `api/main.py`; contract section 6; STATE.md. ZIP searches and car detail are unchanged. No new
dependency, no database change.

**Why:** the app's search form needs make, model, trim and year lists, matching while typing, and search by city.

**Verify output**
```
api/test_source.py + test_source_options.py          314 passed (108 old ones, not edited)
api/test_scrape_endpoints.py                         192 passed
api/test_usage_concurrency.py + test_scrub_metering  23 passed, 14 errors
all other api tests                                  2 failed, 123 passed, 1 skipped
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on `main`.

**Decisions**
- Suggestions come from names already in memory. A background loader fills them: 1 + 20 calls a day ($0.063).
- The facet limit reads Visor's free `/v1/usage` report, so a restart does not reset it. No report, no paid call.
- 50 facet calls a day ($0.15), at most 55. Two servers overlapping: $0.183 at worst, $0.198 at the maximum setting.
- 20 new lists a day per person, and 20 calls are kept for people, so the loader cannot use up the day.
- Seven cities use their downtown ZIP's center, because Census puts San Francisco's 34 miles out at sea.

**Problems hit:** a second agent reviewed twice. Round 1: 3 high, 5 medium, 5 low. Round 2: the high and medium ones
fixed or reduced, 6 new small ones. Round 2 findings were fixed and tested, not reviewed a third time.

**Needs review**
- `VISOR_API_KEY` must have `usage.read`. Not checked.
- Visor's usage report can run behind. A restart before it catches up could add up to $0.165. Set the monthly cap.
- New York City's boroughs and townships such as Edison, NJ are not in the Census places file. The county
  subdivisions file has them.
- Never run against the real Visor API.

**Lesson:** a limit kept in memory is not a daily limit when the server restarts. Ask who else knows the true count.
Try writing yourself: a test that `/source/cities?q=portland` offers both Oregon and Maine.

**Next task:** add `usage.read` to the key, set the monthly cap, then try `/source/options?make=Toyota` once ($0.006).
