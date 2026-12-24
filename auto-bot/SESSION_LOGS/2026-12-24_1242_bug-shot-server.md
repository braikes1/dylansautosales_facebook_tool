# BUG-SHOT-SERVER: a screenshot on bug reports (branch `bug-shot-server`)

**What changed:** new `api/screenshots.py` (check, save, delete), `screenshot` on `POST /bugs` in `api/main.py`, and
picture removal in `api/account.py`. Migration record `api/sql/20261224_bug_reports_screenshot.sql`, not run in
production. Tests in `api/test_screenshots.py` and `api/test_delete_account.py`. Contract and STATE.md. No new
dependency.

**Why:** a picture shows a bug faster than a description, and it must never cost us the report.

**Verify output**
```
                                                        py 3.10        pinned versions (py 3.13, supabase 2.34.2)
test_screenshots, test_bugs, test_delete_account:       128 passed     128 passed
everything else, without test_usage_concurrency.py:     2 failed, 696 passed, 1 skipped     2 failed, 697 passed
test_usage_concurrency.py:                              14 errors      not run alone
```
The 2 failures (`test_usage_status.py`) and 14 errors are the same on `main`. The errors come from the older
`20260907_bug_reports.sql`, which needs a role `authenticated` that the test database does not have.
The new SQL file was run twice on a throwaway local Postgres with a stand-in `storage.buckets`: same result both times.

Second agent: **PASS**, twice. First pass: every requirement, 40 mutations, 30 caught. It found that a report sent during
an account deletion could leave its picture behind, and two gaps in the tests. All fixed, then it passed the fixes.
A picture can still stay behind if storage also fails at that same moment. Accepted.

**Decisions**
- `screenshot_saved` is returned only when a screenshot was sent, so other answers stay exactly as they were.
- `screenshot` accepts any type, so a wrong one gives `screenshot_saved: false` and not a 422 that loses the report.
- The JPEG check reads the file's structure, not its pixels. Decoding pixels needs an image library.
- If the report cannot be saved, its picture is removed again.
- Pictures are deleted just before the `users` row, so a storage failure is a 503 the user can retry. A second pass
  after it catches a report sent during the delete.

**Problems hit:** Git Bash turned the leading `/9j/` of the test picture into a Windows path. A test that replaced
`base64.b64decode` everywhere also broke the JWT check; it now replaces it in one module only.

**Needs review**
- Tested with fakes only, never against the real bucket. After the deploy, send one report with a picture.
- `POST /bugs` has no rate limit, so a signed-in user can fill the bucket 3 MB at a time. Not changed.
- A 422 (for example, no `description`) repeats the request to its sender, picture included. FastAPI's default.
- The website's privacy page does not mention screenshots.

**Lesson:** deleting "everything of a user" in several steps leaves gaps that a second request can fall into. Try
writing yourself: a test that a report whose insert fails because the user is gone leaves no picture.

**Next task:** merge, deploy, then let the app send `screenshot`.
