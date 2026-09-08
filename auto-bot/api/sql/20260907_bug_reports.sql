-- 20260907_bug_reports.sql
--
-- Adds a bug_reports table so the extension/website can let users file bug
-- reports without emailing support directly.
--
-- Note: this app authenticates with a custom users table + stateless JWTs,
-- not Supabase Auth (see CLAUDE.md "Auth + billing") — there is no
-- auth.uid() session tied to these requests. The API talks to Supabase with
-- the service-role key, which bypasses RLS entirely, so RLS here is
-- defense-in-depth against any future direct-from-client access (e.g. if a
-- publishable/anon key is ever used against this table) rather than the
-- primary enforcement layer for the /bugs endpoint itself, which checks
-- user_id server-side before inserting.

BEGIN;

CREATE TABLE bug_reports (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  description  text NOT NULL,
  category     text NOT NULL,
  app_version  text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  status       text NOT NULL DEFAULT 'open'
);

CREATE INDEX bug_reports_user_id_idx ON bug_reports(user_id);

ALTER TABLE bug_reports ENABLE ROW LEVEL SECURITY;

CREATE POLICY bug_reports_insert_own ON bug_reports
  FOR INSERT
  TO authenticated
  WITH CHECK (auth.uid() = user_id);

COMMIT;
