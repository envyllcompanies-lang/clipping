# Handoff: running Clipping without Claude

Written 2026-12-15 so any developer, AI agent or script can keep the system running. Nothing here needs Claude.

## What runs, and where

Everything runs on the owner's MacBook under launchd (`scripts/mac-install.sh`): the worker, the dashboard
(http://127.0.0.1:8000), the Cloudflare tunnel and a keep-awake job. `scripts/mac-status.sh` shows health. Code that
changes on disk is picked up automatically (`clipping/core/selfupdate.py`); there is no deploy step.

Current posting (English pages only, `config/channels/en.yaml`):

| Platform | How it posts | Visibility |
|---|---|---|
| YouTube (EnvyGTA) | `browserpost` through YouTube Studio's upload dialog (`youtube_web.py`), set to Public | Public. Until the browser is signed in: Data API, lands Private, flipped Public by `youtube_flip.py` |
| Facebook (Envygta Page) | `browserpost` through Business Suite's reel composer (no "via GTACLIPPER"); Graph API until the browser is signed in | Public |
| Instagram (envy_gta) | `browserpost` through instagram.com (no API connection or Page link needed) | Public |
| Threads (envy_gta) | `browserpost` through threads.com | Public |
| TikTok | `browserpost` through TikTok Studio's web uploader (the TikTok app is still in sandbox) | Public |
| Snapchat | Not yet (owner: later) | |

A Short goes out every 10 min per account from 07:00 to 23:00, up to each platform's daily limit
(`config/platforms.yaml` `limit_24h`); TikTok is spread to ~15/day. Warm-up is off (`warmup_days: 0`).

## The browser poster (`clipping/browserpost/`)

Runs inside the worker every minute (`pipeline.browser_poster`), in its own thread, with a persistent browser profile at
`var/browser-profile`. It:

1. uploads the oldest queued Short per browser platform (`runner.BROWSER`: YouTube, TikTok, Facebook, Instagram, Threads)
   through each site's normal web uploader (`tiktok_web.py`, `meta_web.py`); a platform the browser can't post to
   yet (Playwright missing, or signed out) keeps its API path if it has one;
2. opens each API-made YouTube upload from the last 7 days that isn't in `browser_flip` and sets it Public (only
   needed while YouTube falls back to the API). YouTube's daily upload limit pauses YouTube for 24 h.

One-time setup on the Mac: double-click `Set up browser poster.command` (installs Playwright, opens a window to sign in
to TikTok, YouTube Studio, Facebook, Instagram and Threads). By hand: `.venv/bin/pip install playwright` then `.venv/bin/clip browser login`.
Manual pass: `.venv/bin/clip browser run [--show]`.

If a site signs out, the flag `browser_signed_out` records it, TikTok drops out of the rotation and the log says to run
`clip browser login` again. If TikTok or YouTube changes its page layout, fix the selectors in `tiktok_web.py` /
`youtube_flip.py` / `meta_web.py` (watch `var/logs/worker.log` for `browser poster` lines). Posting TikTok through its website is
against TikTok's automation terms; the 15/day spread keeps it near normal use.

## Things that still need a person

- **YouTube API sign-in expires every 7 days** (only matters while YouTube falls back to the API) while the Google project `gtaclipper-515704` is in "Testing". Fix once,
  either way: (a) Google Auth Platform → Branding: add a homepage and privacy-policy URL on a registered domain, then
  Audience → Publish app (stays unverified; refresh tokens stop expiring); or (b) put the EnvyCars uploader's OAuth
  client (`~/envy-youtube-pipeline/client_secret.json`) into `.env` as `GOOGLE_OAUTH_CLIENT_ID/SECRET` and
  `GOOGLE_CLOUD_PROJECT`, then reconnect. Until then: dashboard → Accounts → YouTube → Reconnect, weekly.
- **The tunnel address changes when the Mac restarts** (`var/public_url`). OAuth reconnects need the current
  `https://<tunnel>/<platform>/callback` added to the Meta app (Facebook Login for Business → Valid OAuth Redirect
  URIs), the Threads app and the TikTok sandbox (Login Kit → Redirect URI). Token refreshes don't need it. A fixed
  domain (e.g. a named Cloudflare tunnel on envyforged.com) removes this.
- **Platform reviews** (YouTube API audit, TikTok app review, Meta App Review) would make every post Public through the
  APIs and retire the browser poster; they need public policy pages first (doc 29).

## For an AI or developer taking over

Read `CLAUDE.md` (conventions, decisions), `docs/00-build-plan.md`, then the component doc you're touching. Tests:
`pytest`; lint: `ruff`. Secrets are only in `.env` on the Mac; never commit them.
