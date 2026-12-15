"""Background pass of the browser poster, kicked every minute by the server worker (pipeline.browser_poster).

Runs in its own thread with its own DB connection so a slow upload never holds up the rest of the worker.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading

from clipping.browserpost import browser
from clipping.core import db

log = logging.getLogger("clipping.browserpost")
_thread: threading.Thread | None = None
_warned = False
MAX_ATTEMPTS = 3
SIGNED_OUT = "browser_signed_out"  # flag: {"tiktok": iso time, "youtube": iso time}

DDL = """CREATE TABLE IF NOT EXISTS browser_flip (
  video_id text PRIMARY KEY, result text NOT NULL, flipped_at timestamptz NOT NULL DEFAULT now())"""


def tiktok_ready(c) -> bool:
    """TikTok joins the Shorts rotation only once the browser can post (so its rows never block file cleanup)."""
    return browser.available() and not (db.get_flag(c, SIGNED_OUT) or {}).get("tiktok")


def kick() -> None:
    global _thread, _warned
    if not browser.available():
        if not _warned:
            log.warning(
                "browser poster off: run `~/clipping/.venv/bin/pip install playwright` once on the Mac"
            )
            _warned = True
        return
    if _thread and _thread.is_alive():
        return
    _thread = threading.Thread(target=_safe_pass, name="browser-poster", daemon=True)
    _thread.start()


def _safe_pass() -> None:
    try:
        run_once()
    except Exception:  # noqa: BLE001 - a browser hiccup must never take the worker down
        log.exception("browser poster pass failed")


def _mark_signed_out(c, site: str, value: bool) -> None:
    f = dict(db.get_flag(c, SIGNED_OUT) or {})
    if value:
        f[site] = dt.datetime.now(dt.UTC).isoformat()
        log.warning("browser poster: %s is signed out; run `clip browser login` on the Mac", site)
    else:
        f.pop(site, None)
    db.set_flag(c, SIGNED_OUT, f)


def run_once(headless: bool | None = None) -> dict:
    out = {"tiktok": 0, "youtube": 0}
    with db.connect() as c:
        if db.get_flag(c, "pause_posting") or db.get_flag(c, "global_pause"):
            return out
        c.execute(DDL)
        tik = db.all_(
            c,
            """SELECT x.*, cp.caption, cp.media FROM community_publish x
                 JOIN community_post cp ON cp.id = x.community_post_id
                WHERE x.platform='tiktok' AND x.status='starting' ORDER BY x.id LIMIT 1""",
        )
        yts = db.all_(
            c,
            """SELECT DISTINCT x.platform_post_id AS vid FROM community_publish x
                WHERE x.platform='youtube' AND x.status='live' AND x.platform_post_id IS NOT NULL
                  AND x.posted_at > now() - interval '7 days'
                  AND NOT EXISTS (SELECT 1 FROM browser_flip f WHERE f.video_id = x.platform_post_id)""",
        )
        if not tik and not yts:
            return out
        with browser.session(headless) as ctx:
            from clipping.browserpost import tiktok_web, youtube_flip

            for r in tik:
                media = r["media"] or []
                try:
                    tiktok_web.upload(ctx, media[0]["path"], r["caption"] or "")
                    c.execute(
                        "UPDATE community_publish SET status='live', posted_at=%s, platform_post_id='web' WHERE id=%s",
                        (dt.datetime.now(dt.UTC), r["id"]),
                    )
                    _mark_signed_out(c, "tiktok", False)
                    out["tiktok"] += 1
                except browser.NotSignedIn:
                    _mark_signed_out(c, "tiktok", True)
                    c.execute("DELETE FROM community_publish WHERE id=%s", (r["id"],))  # retried after login
                except Exception as e:  # noqa: BLE001
                    att = r["attempts"] + 1
                    status = "failed" if att >= MAX_ATTEMPTS else "starting"
                    c.execute(
                        "UPDATE community_publish SET attempts=%s, status=%s, error=%s WHERE id=%s",
                        (att, status, f"browser: {e}"[:500], r["id"]),
                    )
                    log.warning("browser poster: TikTok post %s attempt %s failed: %s", r["id"], att, e)
            for r in yts:
                try:
                    res = youtube_flip.flip(ctx, r["vid"])
                    c.execute(
                        "INSERT INTO browser_flip(video_id, result) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                        (r["vid"], res),
                    )
                    _mark_signed_out(c, "youtube", False)
                    out["youtube"] += res == "public"
                except browser.NotSignedIn:
                    _mark_signed_out(c, "youtube", True)
                    break
                except Exception as e:  # noqa: BLE001 - retried on the next pass
                    log.warning("browser poster: YouTube flip %s failed: %s", r["vid"], e)
    if any(out.values()):
        log.info("browser poster: %s", out)
    return out


def login() -> None:
    """Open a visible window on TikTok and YouTube Studio so the owner can sign in once; sessions are kept."""
    with browser.session(headless=False) as ctx:
        a = ctx.new_page()
        a.goto("https://www.tiktok.com/login")
        b = ctx.new_page()
        b.goto("https://studio.youtube.com")
        print("Sign in to TikTok and YouTube Studio in the window, then close the window to finish.")
        while ctx.pages:  # done when the owner closes the window
            try:
                ctx.pages[0].wait_for_timeout(1000)
            except Exception:  # noqa: BLE001
                pass
    with db.connect() as c:
        db.set_flag(c, SIGNED_OUT, {})
