"""Publish community posts to Instagram (carousel / single image / reel), Facebook Page (multi-photo post / photo /
video) and Threads (carousel / image / video). Originals are sent as-is; Instagram gets a JPEG copy only when the
original isn't one or its shape is outside 4:5-1.91:1."""

from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import shutil
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from clipping.community import media
from clipping.community.service import ensure_tables
from clipping.core import db
from clipping.publish import meta
from clipping.publish.base import PublishError, QuotaExceeded, TokenError, TransientError

log = logging.getLogger("clipping.community")

PLATFORMS = (
    "instagram",
    "facebook",
    "threads",
    "youtube",
    "tiktok",
)  # tiktok: posted by browserpost (owner 2026-12-15)
SPACING_H = 2.0  # one guide carousel per account every 2 hours
SHORT_SPACING_MIN = {
    "instagram": 10,
    "facebook": 10,
    "threads": 10,
    "youtube": 10,
    "tiktok": 64,  # TikTok's 15/day cap spread over the posting hours (owner 2026-12-15: up to the cap)
}  # owner 2026-12-13: a Short every 10 min on every platform; IG's own 24 h publishing limit is checked live below
HOURS = range(7, 23)  # local time on the channel
MAX_ATTEMPTS = 4


def _accounts(c: psycopg.Connection) -> list[dict]:
    """API platforms need a connected account; platforms the browser can post to right now (clipping.browserpost)
    only need the channel to be in use (some account on it connected)."""
    from clipping.browserpost import runner

    bp = runner.active(c)
    return db.all_(
        c,
        """SELECT a.*, ch.time_zone FROM account a JOIN channel ch ON ch.id = a.channel_id
            WHERE a.platform = ANY(%s) AND NOT ch.paused AND (a.paused_until IS NULL OR a.paused_until < now())
              AND (
                (a.platform <> ALL(%s::text[]) AND a.status IN ('connected', 'verified') AND a.platform_account_id IS NOT NULL)
                OR (a.platform = ANY(%s::text[]) AND EXISTS (SELECT 1 FROM account b WHERE b.channel_id = a.channel_id
                                                     AND b.status IN ('connected', 'verified')))
              )""",
        list(PLATFORMS),
        bp,
        bp,
    )


def _public(c: psycopg.Connection, path: str, owner_id: int) -> str:
    from clipping.storage import bucket, files

    src = Path(path)
    name = f"{secrets.token_urlsafe(24)}{src.suffix.lower()}"
    dst = files.managed("public") / name
    shutil.copyfile(src, dst)
    files.register(
        c, dst, "public", "community", owner_id, expires_at=dt.datetime.now(dt.UTC) + dt.timedelta(hours=24)
    )
    return f"{bucket.public_base()}/{name}"


def _release(c: psycopg.Connection, row: dict) -> None:
    from clipping.storage import bucket

    for u in row.get("public_urls") or []:
        try:
            bucket.delete_by_url(c, u)
        except Exception as e:  # noqa: BLE001 - cleanup must never block publishing
            log.warning("community public cleanup %s: %s", u, e)


def _set(c: psycopg.Connection, rid: int, **kw) -> None:
    cols = ", ".join(f"{k}=%s" for k in kw)
    vals = [db.j(v) if isinstance(v, (list, dict)) else v for v in kw.values()]
    c.execute(f"UPDATE community_publish SET {cols} WHERE id=%s", (*vals, rid))


# ---------------- Instagram / Threads: containers fetched from public URLs ----------------
def _container_start(c, g: meta._Graph, acc: dict, post: dict, row: dict) -> None:
    uid = acc["platform_account_id"]
    items = post["media"][: 10 if acc["platform"] == "instagram" else 20]
    edge = "media" if acc["platform"] == "instagram" else "threads"
    text_key = "caption" if acc["platform"] == "instagram" else "text"
    text = post["caption"][: 2200 if acc["platform"] == "instagram" else 500]
    urls = []

    def url_for(it):
        p = it["path"]
        if acc["platform"] == "instagram" and it["type"] == "image":
            p = str(media.instagram_copy(Path(p)))
        u = _public(c, p, row["id"])
        urls.append(u)
        return u

    if post["kind"] in ("video", "short"):
        it = items[0]
        data = (
            {"media_type": "REELS", "video_url": url_for(it), "share_to_feed": "true", text_key: text}
            if acc["platform"] == "instagram"
            else {"media_type": "VIDEO", "video_url": url_for(it), text_key: text}
        )
        d = g.call("POST", f"{uid}/{edge}", acc, data=data)
        state = {"final": d["id"]}
    elif len(items) == 1:
        it = items[0]
        data = {"image_url": url_for(it), text_key: text}
        if acc["platform"] == "threads":
            data["media_type"] = "IMAGE"
        d = g.call("POST", f"{uid}/{edge}", acc, data=data)
        state = {"final": d["id"]}
    else:
        kids = []
        for it in items:
            data = {"is_carousel_item": "true"}
            if it["type"] == "video":
                data.update(media_type="VIDEO", video_url=url_for(it))
            else:
                data.update(image_url=url_for(it))
                if acc["platform"] == "threads":
                    data["media_type"] = "IMAGE"
            kids.append(g.call("POST", f"{uid}/{edge}", acc, data=data)["id"])
        state = {"children": kids, "final": None, "text": text}
    c.execute(
        "INSERT INTO quota_use(account_id,platform,scope) VALUES (%s,%s,'publish')",
        (acc["id"], acc["platform"]),
    )
    _set(c, row["id"], status="uploading", container=json.dumps(state), public_urls=urls)


def _status(g: meta._Graph, acc: dict, cid: str) -> str:
    if acc["platform"] == "instagram":
        d = g.call("GET", cid, acc, params={"fields": "status_code,status"})
        return d.get("status_code") or "IN_PROGRESS"
    d = g.call("GET", cid, acc, params={"fields": "status,error_message"})
    return d.get("status") or "IN_PROGRESS"


def _container_poll(c, g: meta._Graph, acc: dict, row: dict) -> None:
    state = json.loads(row["container"] or "{}")
    uid = acc["platform_account_id"]
    edge = "media" if acc["platform"] == "instagram" else "threads"
    if not state.get("final"):
        sts = [_status(g, acc, k) for k in state["children"]]
        if any(s in ("ERROR", "EXPIRED") for s in sts):
            raise PublishError(f"carousel item failed: {sts}")
        if not all(s in ("FINISHED", "PUBLISHED") for s in sts):
            return
        text_key = "caption" if acc["platform"] == "instagram" else "text"
        d = g.call(
            "POST",
            f"{uid}/{edge}",
            acc,
            data={"media_type": "CAROUSEL", "children": ",".join(state["children"]), text_key: state["text"]},
        )
        state["final"] = d["id"]
        _set(c, row["id"], container=json.dumps(state))
        return
    s = _status(g, acc, state["final"])
    if s in ("ERROR", "EXPIRED"):
        raise PublishError(f"container {s}")
    if s != "FINISHED":
        return
    pub_edge = "media_publish" if acc["platform"] == "instagram" else "threads_publish"
    pub = g.call("POST", f"{uid}/{pub_edge}", acc, data={"creation_id": state["final"]})
    _set(c, row["id"], status="live", platform_post_id=pub["id"], posted_at=dt.datetime.now(dt.UTC))
    _release(c, row)


# ---------------- Facebook Page: direct uploads, no public URL ----------------
def _facebook(c, g: meta.Facebook, acc: dict, post: dict, row: dict) -> None:
    page = acc["platform_account_id"]
    items, text = post["media"], post["caption"]
    if post["kind"] == "short":  # vertical Short -> Facebook Reel (same upload path as the clips)
        from clipping.publish.base import Payload

        r = g.publish(Payload("facebook", acc, items[0]["path"], {"description": text}))
        pid = r.platform_post_id
    elif post["kind"] == "video":
        with open(items[0]["path"], "rb") as fh:
            d = g.call("POST", f"{page}/videos", acc, data={"description": text}, files={"source": fh})
        pid = d.get("id")
    elif len(items) == 1:
        with open(items[0]["path"], "rb") as fh:
            d = g.call("POST", f"{page}/photos", acc, data={"message": text}, files={"source": fh})
        pid = d.get("post_id") or d.get("id")
    else:
        ids = []
        for it in items[:30]:
            with open(it["path"], "rb") as fh:
                ids.append(
                    g.call("POST", f"{page}/photos", acc, data={"published": "false"}, files={"source": fh})[
                        "id"
                    ]
                )
        data = {"message": text}
        for i, mid in enumerate(ids):
            data[f"attached_media[{i}]"] = json.dumps({"media_fbid": mid})
        pid = g.call("POST", f"{page}/feed", acc, data=data)["id"]
    _set(c, row["id"], status="live", platform_post_id=pid, posted_at=dt.datetime.now(dt.UTC))


def _youtube(c, ad, acc: dict, post: dict, row: dict) -> None:
    """The Short itself, uploaded as-is. Title = our caption line; description = the full caption with the credit.
    (YouTube has no API for community posts, so carousels don't go here.)"""
    from clipping.publish.base import Payload

    line = post["caption"].split("\n")[0]
    title = (line if len(line) <= 90 else line[:90].rsplit(" ", 1)[0]) + " #Shorts"
    private = acc.get("mode") == "fallback"
    body = {
        "snippet": {"title": title[:100], "description": post["caption"], "categoryId": "20"},
        "status": {
            "privacyStatus": "private" if private else "public",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": False,
        },
    }
    r = ad.publish(Payload("youtube", acc, post["media"][0]["path"], body, meta={"private": private}))
    c.execute(
        "INSERT INTO quota_use(account_id,platform,scope) VALUES (%s,%s,'publish')", (acc["id"], "youtube")
    )
    _set(c, row["id"], status="live", platform_post_id=r.platform_post_id, posted_at=dt.datetime.now(dt.UTC))


def _ig_has_room(ad, acc: dict) -> bool:
    """Instagram's own rolling 24 h publishing limit (content_publishing_limit), so posting every 10 min never runs
    into it; a failed check doesn't block posting."""
    try:
        left = ad.remaining_quota(acc) if ad else None
    except Exception:  # noqa: BLE001
        return True
    return left is None or left > 1


def _local_hour(acc: dict, now: dt.datetime) -> int:
    try:
        return now.astimezone(ZoneInfo(acc.get("time_zone") or "America/New_York")).hour
    except Exception:  # noqa: BLE001
        return now.hour


def _fail(c, row: dict, e: Exception) -> None:
    att = row["attempts"] + 1
    if isinstance(e, TransientError) and att < MAX_ATTEMPTS:
        _set(c, row["id"], attempts=att, error=str(e)[:500])
        return
    _set(c, row["id"], status="failed", attempts=att, error=str(e)[:500])
    _release(c, row)
    if isinstance(e, TokenError):
        c.execute("UPDATE account SET status='token_expired' WHERE id=%s", (row["account_id"],))


def run(c: psycopg.Connection, now: dt.datetime | None = None) -> dict:
    from clipping.core import tunnel
    from clipping.publish import registry

    from clipping.browserpost import runner

    bp = set(runner.active(c))  # posted through the browser this pass; the rest through their APIs
    ensure_tables(c)
    now = now or dt.datetime.now(dt.UTC)
    ads = registry.adapters(c)
    accs = {a["id"]: a for a in _accounts(c)}
    done = {"started": 0, "live": 0}
    # 1) move in-flight containers along
    for row in db.all_(c, "SELECT * FROM community_publish WHERE status IN ('uploading', 'starting')"):
        acc = accs.get(row["account_id"])
        if not acc:
            continue
        post = db.one(c, "SELECT * FROM community_post WHERE id=%s", row["community_post_id"])
        try:
            if acc["platform"] in bp:
                continue  # the browser poster (clipping.browserpost) uploads these
            if row["status"] == "starting":
                if acc["platform"] == "facebook":
                    _facebook(c, ads["facebook"], acc, post, row)
                elif acc["platform"] == "youtube":
                    _youtube(c, ads["youtube"], acc, post, row)
                elif tunnel.healthy():
                    _container_start(c, ads[acc["platform"]], acc, post, row)
            else:
                _container_poll(c, ads[acc["platform"]], acc, row)
        except QuotaExceeded as e:  # the platform's real daily limit: wait for its reset, then post this one
            log.warning(
                "community publish %s (%s) waits for quota reset at %s: %s",
                row["id"],
                acc["platform"],
                e.until,
                e,
            )
            if e.scope == "project":
                c.execute("UPDATE account SET paused_until=%s WHERE platform=%s", (e.until, acc["platform"]))
            else:
                c.execute("UPDATE account SET paused_until=%s WHERE id=%s", (e.until, acc["id"]))
            c.execute("DELETE FROM community_publish WHERE id=%s", (row["id"],))
            continue
        except PublishError as e:
            log.warning("community publish %s (%s) failed: %s", row["id"], acc["platform"], e)
            _fail(c, row, e)
        r2 = db.one(c, "SELECT status FROM community_publish WHERE id=%s", row["id"])
        if r2 and r2["status"] == "live":
            done["live"] += 1
    # 2) start the next post on any account that's due: Shorts on their own fast cadence, carousels every 2 h
    for acc in accs.values():
        if _local_hour(acc, now) not in HOURS:
            continue
        if db.scalar(
            c,
            "SELECT 1 FROM community_publish WHERE account_id=%s AND status IN ('starting','uploading')",
            acc["id"],
        ):
            continue
        plan = [(["short"], SHORT_SPACING_MIN.get(acc["platform"], 10))]
        if acc["platform"] != "youtube" and acc["platform"] not in bp:  # carousels: API platforms only
            plan.append((["images", "video"], SPACING_H * 60))
        for kinds, minutes in plan:
            recent = db.scalar(
                c,
                """SELECT 1 FROM community_publish x JOIN community_post cp ON cp.id = x.community_post_id
                    WHERE x.account_id=%s AND cp.kind = ANY(%s) AND x.created_at > %s - make_interval(mins => %s)""",
                acc["id"],
                kinds,
                now,
                int(minutes),
            )
            if recent:
                continue
            post = db.one(
                c,
                """SELECT * FROM community_post cp WHERE cp.status='ready' AND cp.kind = ANY(%s)
                     AND jsonb_array_length(cp.media) > 0
                     AND NOT EXISTS (SELECT 1 FROM community_publish x WHERE x.community_post_id=cp.id AND x.platform=%s)
                   ORDER BY COALESCE(cp.likes, 0) DESC, cp.created_at DESC LIMIT 1""",
                kinds,
                acc["platform"],
            )
            if not post:
                continue
            if acc["platform"] == "instagram" and not _ig_has_room(ads.get("instagram"), acc):
                continue
            db.one(
                c,
                """INSERT INTO community_publish(community_post_id, account_id, platform) VALUES (%s,%s,%s)
                   ON CONFLICT DO NOTHING RETURNING id""",
                post["id"],
                acc["id"],
                acc["platform"],
            )
            done["started"] += 1
            break
    # 3) a post every connected platform has finished with is published (its files can go); YouTube only takes Shorts
    plats = {a["platform"] for a in accs.values()}
    c.execute(
        """UPDATE community_post cp SET status='published' WHERE cp.status='ready'
            AND (SELECT count(*) FROM community_publish x WHERE x.community_post_id=cp.id
                 AND x.status IN ('live','failed')) >= CASE WHEN cp.kind='short' THEN %s ELSE %s END""",
        (len(plats) or 99, len(plats - {"youtube"} - bp)),
    )
    return done
