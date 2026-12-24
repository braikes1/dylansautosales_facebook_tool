-- 20261224_bug_reports_screenshot.sql
--
-- The optional screenshot on a bug report (POST /bugs, api/screenshots.py): the
-- path of the picture, and the private bucket it is in. JPEG only, 3 MB.
--
-- ALREADY APPLIED in production as migration 20261224172334 bug_reports_screenshot.
-- This file is the record of it; do not run it there again. IF NOT EXISTS and
-- ON CONFLICT are the only differences from what ran, so a second run changes
-- nothing.
--
-- The bucket has no storage policies: only the API's service-role key can read
-- or write it. Paths are <user_id>/<random id>.jpg. Rows do not own their files,
-- so deleting an account removes the files through the storage API.

ALTER TABLE public.bug_reports ADD COLUMN IF NOT EXISTS screenshot_path text;

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES ('bug-screenshots', 'bug-screenshots', false, 3145728, ARRAY['image/jpeg'])
ON CONFLICT (id) DO NOTHING;
