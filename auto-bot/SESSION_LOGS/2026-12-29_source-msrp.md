# Source: MSRP for new cars (SOURCE-MSRP, branch `source-msrp`)

**What changed:** `/source/search` and `/source/cars/{listing_id}` send `msrp`. Edits to `api/source.py`,
`api/test_source.py`, contract section 6 and STATE.md. No new dependency, no database change.

**Why:** the app can show MSRP beside the asking price.

**Verify output**
```
api/test_source.py    236 passed (15 new)
all api tests         1078 passed, 1 skipped, 2 failed, 14 errors
```
The 2 failures (`test_usage_status.py`) and 14 errors (`test_usage_concurrency.py`) are the same on the commit before
this change. A second agent passed it: 8,000 faked Visor answers, old code against new, differed only in `msrp`.

**Decisions**
- Checked on 2026-12-29 in Visor's public spec (downloaded without the key, not billed): extra `fields` do not change
  search pricing, and car detail already returns the build.
- Search sends Visor's `msrp`. Car detail has no such field, so it sends `vehicle.build.combined_msrp`.
- `base_msrp` and `dealer_msrp` never stand in. Zero or a non-number is null.
- Only `inventory_type` of exactly `new` gets a figure, so certified cars are null.

**Needs review**
- Never run against the real Visor API.
- The two endpoints can show different figures for one car. Car detail's may leave out the destination charge.
- The app does not read `msrp` yet.

**Lesson:** one name, "MSRP", is two different Visor figures, so the list and the car screen may disagree.
Try writing yourself: a test where search and detail get the same car and you compare the two `msrp` values.

**Next task:** show `msrp` in the app.
