# Source: sort and filters (branch `source-filters`)

**What changed:** `GET /source/search` takes 9 more optional parameters: `sort`, `min_price`, `max_price`, `min_miles`,
`max_miles`, `exterior_color`, `interior_color`, `condition`, `drivetrain`. Edits to `api/source.py`, `api/main.py`,
`api/test_source.py`, contract section 6 and STATE.md. No new dependency, no database change.

**Why:** the app needs to sort and narrow search results.

**Verify output**
```
api/test_source.py + test_source_options.py    402 passed (88 new)
all api tests                                  1038 passed, 1 skipped, 2 failed, 14 errors
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on the commit before
this change. A second agent found no code bug: the request without new parameters is byte-identical to before, and
the tests caught all 23 wrong mappings it tried. It also ran the source tests on the pinned fastapi 0.168.1.

**Decisions**
- Names and values come from Visor's OpenAPI spec. Mileage is `min_mileage` / `max_mileage` there.
- `recent` sends `days_on_market`, the only sort the spec describes as newest first.
- `discount` has no minus sign: the spec says it puts the best discount first.
- One value per filter. Price and miles are capped at 10,000,000; Visor states no maximum.

**Needs review**
- Never run against the real Visor API. Order, missing values and cost are taken from its docs.
- Unknown parameter names are ignored, as before, so a misspelled filter is a paid search without it.

**Next task:** add the sort and filter controls to the app, then try one real search ($0.002).
