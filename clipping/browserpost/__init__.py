"""Posting and fixing visibility through a real, signed-in browser on the Mac: no API approval, no AI, no credits.

* TikTok: Shorts go up through TikTok Studio's normal upload page, so they're Public without TikTok's app audit.
* YouTube: our uploads land Private (unverified Google API project); this flips them to Public in YouTube Studio.

One-time setup on the Mac (owner 2026-12-15):
    ~/clipping/.venv/bin/pip install playwright
    ~/clipping/.venv/bin/clip browser login   # sign in to TikTok and YouTube Studio in the window, then close it

Sessions live in var/browser-profile. If playwright isn't installed or a site is signed out, it logs and skips;
the rest of the pipeline is unaffected.
"""
