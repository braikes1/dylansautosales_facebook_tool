# Bug reports table + POST /bugs (2026-09-08)

## What shipped

- `api/sql/20260907_bug_reports.sql` — new `bug_reports` table (`id`, `user_id` FK→`users`,
  `description`, `category`, `app_version`, `created_at`, `status default 'open'`), RLS enabled
  with an insert-own policy (`auth.uid() = user_id`). Same caveat as the rest of this app: auth is
  a custom `users` table + stateless JWT, not Supabase Auth, and the API talks to Supabase with
  the service-role key (bypasses RLS) — RLS here is defense-in-depth, not the enforcement layer;
  the real enforcement is `POST /bugs` looking up the caller's `users.id` from their JWT
  server-side before inserting.
- `api/main.py` — `BugReportBody` model + `POST /bugs`, following the same `_require_jwt` /
  `HTTPException(detail=...)` pattern as `/billing/*`.
- `api/test_bugs.py` — 3 mocked tests (401 no-token, 200 success with correct `user_id` on the
  insert, 404 unknown user). All pass; rest of suite unaffected (pre-existing failures in
  `test_usage_status.py` / `test_usage_concurrency.py` predate this change, confirmed via
  `git stash` against `main`).

## Migration applied live (Supabase MCP, project `ygahfrndwhajtfuvslgt` / "DAS Facebook")

`list_tables` before the migration showed only `users`, `usage_periods`, `usage_ledger` — no
`bug_reports`. Applied via `apply_migration` (name `20260907_bug_reports`): `{"success":true}`.

`list_tables` (verbose) after the migration:

```json
{"name":"public.bug_reports","rls_enabled":true,"rows":0,"columns":[
  {"name":"id","data_type":"uuid","default_value":"gen_random_uuid()"},
  {"name":"user_id","data_type":"uuid"},
  {"name":"description","data_type":"text"},
  {"name":"category","data_type":"text"},
  {"name":"app_version","data_type":"text","options":["nullable","updatable"]},
  {"name":"created_at","data_type":"timestamp with time zone","default_value":"now()"},
  {"name":"status","data_type":"text","default_value":"'open'::text"}
],"primary_keys":["id"],"foreign_key_constraints":[
  {"name":"bug_reports_user_id_fkey","source_table":"public.bug_reports","source_columns":["user_id"],
   "target_table":"public.users","target_columns":["id"]}
]}
```

Table is live, RLS on, FK to `users` correct, `status` defaults to `open` as required.

(Unrelated pre-existing advisory surfaced by the same `list_tables` call: `usage_periods` and
`usage_ledger` have RLS disabled. Not touched — out of scope for this task, flagging for
awareness only.)

## Live verification — what was actually done and what wasn't

**Deployed Render service (`dylansautosales-facebook-tool.onrender.com`):** this repo is 7
commits ahead of `origin/main` and hasn't been pushed, so the deployed API does not have
`/bugs` yet — a curl there 404s. Did not push/deploy (out of scope, and a real production
action requiring separate confirmation).

**Local `uvicorn` server:** no-token curl against `POST /bugs` correctly returned
`401 {"detail":"Missing or malformed Authorization header."}` — confirmed live, not mocked:

```
HTTP/1.1 401 Unauthorized
{"detail":"Missing or malformed Authorization header."}
```

`POST /auth/login` against the same local server returned `500 Internal Server Error` (plain
text, no JSON body) with the smoke-test credentials from `api/.env`, on two separate server
startups. Root cause not diagnosed (traceback wasn't captured from the uvicorn terminal) —
**flagging as a follow-up**: something in this environment's env-var loading (`api/.env` isn't
read via `load_dotenv()` anywhere in `main.py` — env vars are read via `os.environ.get` only, so
`.env` values are only picked up if the shell that launches uvicorn explicitly sources them) is
suspect, but unconfirmed. This blocked getting a real JWT locally, so the "valid token + 200 +
row visible" half of the live check could not be done end-to-end through the HTTP API in this
session.

**Data-layer verification (accepted substitute, via Supabase MCP `execute_sql` against the live
project):**

1. Picked a real existing user rather than fabricating a UUID:
   ```
   SELECT id, email FROM users LIMIT 1;
   → [{"id":"0bdbfe94-a708-4354-bf29-aaba85797ff1","email":"bryanraikes44@gmail.com"}]
   ```
2. Inserted a test row using that user_id:
   ```
   INSERT INTO bug_reports (user_id, description, category, app_version)
   VALUES ('0bdbfe94-a708-4354-bf29-aaba85797ff1', 'MCP verification test row for bug_reports table/RLS', 'test', 'mcp-verify-1.0')
   RETURNING id, user_id, description, category, app_version, status, created_at;
   → [{"id":"13129bd6-9ba9-4211-b51a-b3addf836e70","user_id":"0bdbfe94-a708-4354-bf29-aaba85797ff1",
       "description":"MCP verification test row for bug_reports table/RLS","category":"test",
       "app_version":"mcp-verify-1.0","status":"open","created_at":"2026-09-08 04:24:46.858094+00"}]
   ```
3. Read it back independently:
   ```
   SELECT id, user_id, description, category, app_version, status, created_at
   FROM bug_reports WHERE id = '13129bd6-9ba9-4211-b51a-b3addf836e70';
   → [{"id":"13129bd6-9ba9-4211-b51a-b3addf836e70", ... same row, "status":"open", ...}]
   ```
4. Deleted the test row so no fake data was left behind:
   ```
   DELETE FROM bug_reports WHERE id = '13129bd6-9ba9-4211-b51a-b3addf836e70' RETURNING id;
   → [{"id":"13129bd6-9ba9-4211-b51a-b3addf836e70"}]
   ```

This confirms the table schema, FK constraint, default `status='open'`, and that RLS didn't
block a legitimate insert/read. It does **not** exercise `_require_jwt` or the `/bugs` handler
itself against a live token — that logic is only verified by the mocked `api/test_bugs.py` suite
plus the fact that it's structurally identical to the already-proven `/billing/*` auth pattern.

## Accepted risk / follow-ups

- **Accepted for now:** `/bugs` endpoint auth logic (`_require_jwt`) is unverified live end-to-end
  (no successful local login this session). Risk is judged low — it's the same helper already
  exercised live by every other authenticated endpoint (`/billing/create-checkout`,
  `/usage/status`, `/billing/portal`), not new code.
- **Follow-up (separate task):** diagnose the local `/auth/login` 500 — check whether `.env` is
  actually being sourced into the uvicorn process's environment, and get a traceback from the
  uvicorn terminal next time.
- **Follow-up (separate task):** push the 7 pending commits (including this change) to
  `origin/main` so Render actually serves `/bugs`, then re-run a true live curl check against the
  deployed URL.
- Not touched, flagged only: `usage_periods` / `usage_ledger` have RLS disabled per Supabase
  advisor — pre-existing, out of scope here.
