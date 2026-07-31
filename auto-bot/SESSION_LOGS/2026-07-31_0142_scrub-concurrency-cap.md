# Cap scrub concurrency at 3 in-flight requests

2026-07-31 01:42 EDT. Branch `main`, started from HEAD `2f67f30`
("fix(scrape_url): read full Dealer.com photo gallery from embedded wisVehicle JSON") — matches `docs/STATE.md`.

## Fan-out located before changing anything

`extension/panel.js` (`onScrubToggle`), originally lines 360-385: an unbounded
`Promise.all(items.map(...))` fired one `POST /fb/scrub_image` request per photo with no
ceiling — flagged by an in-code TODO (former lines 356-359, "usage cap ... no ceiling. Add a
per-user soft cap before GA") referencing audit finding P-02.

**Promise.all rejection check (per the STOP-and-report gate):** each iteration already wraps its
own `fetch`/response handling in try/catch/finally and never rethrows, so `Promise.all` never
sees a rejection from this call regardless of concurrency scheme. No downstream code relies on
all-or-nothing rejection. Safe to replace without a behavior change in error propagation.

## Change — `extension/panel.js` only

1. New constant `SCRUB_CONCURRENCY_LIMIT = 3` at the top of the module (below `API`).
2. New helper `runWithConcurrencyLimit(items, limit, worker)`: a fixed-size worker pool (`min(limit,
   items.length)` parallel loops) pulling from a shared `nextIndex` cursor, so dispatch order
   follows the input array and at most `limit` workers run at once. A worker throwing is caught
   inside the pool and logged — it does not stop the remaining loops from continuing to pull work.
3. `onScrubToggle`'s fan-out now calls `runWithConcurrencyLimit(items, SCRUB_CONCURRENCY_LIMIT,
   async (item) => {...})` with the exact same per-item body as before (unchanged): same fetch
   call, same response handling, same `{scrubbed: false}` passthrough (still just skips the `if
   (data.scrubbed && data.scrubbed_url)` branch, not converted to success/error), same
   `item.classList` scrubbing/scrubbed state, same running `done`/status-text counter.

Untouched, as required: the scrub request itself (`fetch` call/body), response handling, tier
gating, and all UI outside the fan-out loop.

`git diff --stat`: `1 file changed, 22 insertions(+), 24 deletions(-)` (`extension/panel.js`).

## VERIFY

This is a Chrome MV3 side-panel extension gated behind a live Standard-tier login and a real
dealer VDP with 10+ photos — no existing test harness drives the extension UI (`api/test_auth.py`
/ `test_billing.py` are backend-only; `extension/` has no JS test runner). Rather than fabricate a
live-session claim, I extracted the exact `runWithConcurrencyLimit` function text out of the
committed `panel.js` (byte-for-byte, via string-slice between markers, not retyped) and drove it
in Node with mock workers standing in for `/fb/scrub_image`, so the concurrency/ordering/failure
logic under test is the real shipped code, only the network call is mocked. Script:
`verify_scrub_pool.js` (scratchpad, not committed).

### 1. 12 mock photos, cap = 3, tracking peak in-flight count and dispatch order

```
[scenario 1] 12 photos, cap = 3
  peak concurrent in-flight: 3 [PASS]
  all items processed: [PASS]
  dispatch (start) order preserved: [PASS]
  finish order (informational, not required in-order): 0,1,3,2,4,6,5,7,8,9,10,11
```

Peak never exceeds 3 despite randomized per-item delays (20-50ms) designed to force overlap; all
12 items are dispatched in original array order (workers 4-12 only start as slots free up);
finish order interleaves (expected — that's the point of concurrency) but is not required to match
input order per the task (only *results*, i.e. what each item ends up showing, must not be
misattributed — see scenario 2 below for that check).

### 2. Mid-batch failure at item 3 (of 8), cap = 3

```
[scenario 2] mid-batch failure at item 3, cap = 3
  results: ["ok","ok","ok",null,"ok","ok","ok","ok"]
  remaining queue still completed: [PASS]
  failed item left as null/未処理 (not silently marked ok): [PASS]
```

Item 3's worker threw; every other item (including items 4-7, queued behind the failure at the
time it threw) still completed successfully. The failure did not abort or truncate the batch, and
the caught error is logged via `console.warn` — matching the failed-photo behavior already present
in `onScrubToggle`'s own try/catch (unchanged), which leaves the photo unscrubbed rather than
converting it to a fake success.

### 3. Syntax check

```
node --check extension/panel.js
SYNTAX OK
```

### 4. Backend unit tests (unaffected by this change, run as a regression sanity check)

```
python -m pytest api/test_auth.py api/test_billing.py -q
26 passed, 23 warnings
```

## Known follow-up

The concurrency cap is now verified against the real pooling logic in isolation, but not yet
against a live Chrome side panel + Standard-tier account + 10+-photo dealer VDP + Network tab
inspection, because no such session was available in this environment. Recommend a manual pass
before calling this fully closed: load the unpacked extension, log in with a Standard-tier
account, open a vehicle with 10+ photos, toggle "Remove watermarks," and confirm in DevTools →
Network that no more than 3 `scrub_image` requests are pending simultaneously.
