# 2026-07-13 — Install button "not working live" — root cause: unpushed commit

## Orient

- Branch: `main`. Confirmed last local commit was `e936664` (install button wiring on `account.html`,
  `#extensionBtn`), per `docs/STATE.md` and `git log`.
- `git status` showed local `main` was **ahead of `origin/main` by 1 commit** — a signal investigated below.

## Investigation

User reported the "Download Extension" button on the live signed-in `account.html` doesn't go to the Chrome
Web Store. Checked, in order:

1. **Rendered href/target/rel in the local file** — correct:
   `href="https://chromewebstore.google.com/detail/marketfill/fglemlgblmefkgdaggaldadkmciabdnl"`,
   `target="_blank"`, `rel="noopener noreferrer"`. Matches spec exactly.
2. **JS click handlers** — grepped `account.html`'s script block for anything touching `extensionBtn`. Only
   match is the `id="extensionBtn"` attribute itself; the only `addEventListener` calls in the file are on
   `logoutBtn`, `subscribeBtn`, and `manageBtn`. Nothing intercepts or overrides the anchor's default click
   behavior.
3. **Build/bundling step** — `render.yaml` deploys `website/` as `runtime: static` with `buildCommand: ""`.
   No bundler, templating, or minification step exists that could have dropped the change; Render serves the
   raw files in `website/` as-is.
4. **Deployed version vs. commit `e936664`** — this is the actual cause. `git log origin/main -1` showed
   `661cab8` (the watermark-scrub commit) as the remote HEAD — **`e936664` had only ever been committed
   locally and was never pushed.** `git rev-list --left-right --count origin/main...HEAD` confirmed
   `0 <ahead-behind> 1` (0 behind, 1 ahead). Render's `postbot-website` static site deploys from the GitHub
   remote, so it was still serving the pre-fix `href="#"` version the whole time the user was testing "live."

## Root cause

**Deploy issue, not a code issue.** The button fix committed in `e936664` was correct from the start; it just
never shipped because the commit sat unpushed on the local branch. No code in `account.html` needed to
change.

## Fix

`git push origin main` — pushed `e936664` to `origin/main` (confirmed: `661cab8..e936664 main -> main`).
Render's static site auto-deploys from the connected GitHub branch, so this should trigger a redeploy of
`website/` with the corrected button.

## Verify

- Confirmed pre-push: `origin/main` HEAD was `661cab8`; local HEAD was `e936664`, 1 commit ahead.
- Confirmed post-push: `origin/main` HEAD is now `e936664`.
- **Still needed**: reload the live `account.html` (may require a hard refresh / cache-bust once Render's
  redeploy finishes) and re-confirm the button now opens
  `https://chromewebstore.google.com/detail/marketfill/fglemlgblmefkgdaggaldadkmciabdnl` in a new tab. If it's
  still stale after redeploy completes, the next suspect would be a CDN/browser cache layer on Render's static
  hosting or the browser's own cache — not application code.
