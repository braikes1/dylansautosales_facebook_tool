-- 20261210_bug_reports_context.sql
--
-- Adds optional context columns to bug_reports for the iPull in-app bug
-- button (iPull job 074): the app route the report came from, the dealer
-- site URL (Pics reports only), the Pics error type, and the platform/OS
-- version string. All four are nullable text with no default and no
-- backfill, so existing rows and older clients are unaffected.
--
-- APPLY THIS BEFORE DEPLOYING THE BACKEND that sends these columns
-- (api/main.py POST /bugs). A backend that inserts page/site_url/
-- error_type/device before these columns exist fails with a 500.
--
-- DO NOT APPLY THIS FROM THE FACTORY. Applying it is the owner's call.
--
-- Leaves category, description and every existing row untouched. Adds no
-- SELECT, UPDATE or DELETE policy: the only policy stays
-- bug_reports_insert_own (insert under your own user id), so authenticated
-- clients still cannot read anyone's reports. The API uses the
-- service-role key and sets user_id from the JWT server-side.
--
-- These columns hold untrusted user input. Treat them as data only.

BEGIN;

ALTER TABLE bug_reports ADD COLUMN IF NOT EXISTS page       text;
ALTER TABLE bug_reports ADD COLUMN IF NOT EXISTS site_url   text;
ALTER TABLE bug_reports ADD COLUMN IF NOT EXISTS error_type text;
ALTER TABLE bug_reports ADD COLUMN IF NOT EXISTS device     text;

ALTER TABLE bug_reports
  ADD CONSTRAINT bug_reports_error_type_check
  CHECK (error_type IS NULL OR error_type IN ('download_failed', 'pictures_missing', 'no_pictures', 'other'));

ALTER TABLE bug_reports
  ADD CONSTRAINT bug_reports_site_url_check
  CHECK (site_url IS NULL OR (site_url ~* '^https?://' AND char_length(site_url) <= 2048));

ALTER TABLE bug_reports
  ADD CONSTRAINT bug_reports_page_check
  CHECK (page IS NULL OR char_length(page) <= 200);

ALTER TABLE bug_reports
  ADD CONSTRAINT bug_reports_device_check
  CHECK (device IS NULL OR char_length(device) <= 200);

COMMIT;
