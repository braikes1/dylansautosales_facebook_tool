# Source: search text fixes (SOURCE-SMART, branch `source-smart`)

**What changed:** `/source/suggest` always matches makes. `/source/search` works without a location, and `trim` works
without a `make`. Edits to `api/source.py`, `api/source_options.py`, `api/main.py`, both source test files, contract
section 6 and STATE.md. No new dependency, no database change.

**Why "ford" matched nothing:** the 429 in the log was our own daily limit, not Visor's (a Visor 429 is logged as 503).
Names live in memory, so each restart loads them again: 21 calls. The loader may use 30 a day, and the count survives
restarts because it is read from Visor's usage report. The third start in one UTC day could not load even the makes.

**Verify output**
```
api/test_source.py + test_source_options.py    503 passed
all api tests                                  1139 passed, 1 skipped, 2 failed, 14 errors
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on `origin/main`.
A second agent compared 6,000 search requests, old code against new: every one the old code sent to Visor is unchanged.
It found two bugs in the suggestions, both fixed: a make typed last (`mustang ford`) did not match, and the first fix for
that hid real models (`hummer ev pickup`). Its last check, 7,668 texts, lost no right model.

**Decisions**
- Checked on 2026-12-29 in Visor's public documents (downloaded without the key, not billed): location, make and trim
  are all optional; only `radius` and `sort=distance` need a location; price goes by request type, so still $0.002.
- API Agreement section 6.3(i) bars systematic sweeps, not a user's own search. Visor's changelog says its own tools
  "support state-level and nationwide searches".
- Without a location, `nearest` becomes `recent`, Visor's own default order. `radius` is ignored, not refused, so the
  app may keep sending it.
- The make list is our own (about 60). Visor's spelling and order win once loaded.
- A make named anywhere in the text is added to the suggestions but never removes a model.
- `model` without a `make` is still a 422.
- The log line now ends with the reason, such as `429 source_options_limit`.

**Needs review**
- Never run against the real Visor API.
- `SOURCE_OPTIONS_DAILY_LIMIT` of 20 or less on Render would log the same 429 on every start. Check that it is not set.
- Models (`mustang`, `camry`) still do not match after a few restarts in one day, until 00:00 UTC.
- A search with a misspelled `zip` parameter used to be a 422. It is now a paid nationwide search.
- `/source/suggest` does not know trims: the app has to send `Laramie` as `trim`.

**Next task:** let the app search without a location and with a trim alone, then try one real search ($0.002).
