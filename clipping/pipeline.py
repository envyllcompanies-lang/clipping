"""Pipeline job chain (doc 25). Server: score -> extract. M1: audio clean -> transcribe -> events -> build/render.
Each handler is idempotent and enqueues the next step with a dedupe key."""

from __future__ import annotations

import logging
import re

import psycopg

from clipping.core import config, db, jobs
from clipping.worker import handler, periodic

log = logging.getLogger(__name__)


@periodic("server", "heatmap_live", 120)
def heatmap_live(c: psycopg.Connection) -> None:
    from clipping.heatmap import service

    failed = []
    for r in db.all_(
        c, "SELECT id FROM stream WHERE status='recording' OR ended_at > now() - interval '2 hours'"
    ):
        try:  # one bad stream must not stop every other stream from being scored
            service.score_stream(c, r["id"], request_windows=not db.get_flag(c, "pause_extract_server"))
        except Exception:
            log.exception("heatmap_live: stream %s failed", r["id"])
            failed.append(r["id"])
    if failed:
        log.warning("heatmap_live: %d stream(s) failed: %s", len(failed), failed)


@handler("server", "heatmap_rescore")
def heatmap_rescore(c: psycopg.Connection, p: dict) -> dict:
    from clipping.heatmap import service

    return {"moments": service.score_stream(c, p["stream_id"])}


@handler("server", "vod_fetch_check")
def vod_fetch_check(c: psycopg.Connection, p: dict) -> dict:
    from clipping.ingest import clips

    req = clips.needs_vod(c, p["clip_row"])
    if req:
        # below live work: a backlog of VOD pulls must never delay recording or live clips
        jobs.enqueue(
            c, "vod_fetch", req, dedupe_key=f"vod:{req['video_id']}:{int(req['start_s'])}", priority=-1
        )
    return {"requested": bool(req)}


def _yt_dlp() -> list[str] | None:
    """Command prefix for yt-dlp if the owner has installed it in this venv; None otherwise (YouTube source off)."""
    import importlib.util
    import sys

    if not importlib.util.find_spec("yt_dlp") and not _ytdlp_tried[0]:
        # owner 2026-12-08 16:07: "install it" -> one pip install of yt-dlp (listed in pyproject) into this venv
        import subprocess

        _ytdlp_tried[0] = True
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "yt-dlp>=2025.1"],
            capture_output=True,
            text=True,
            timeout=600,
        )
        log.warning("yt-dlp install: rc=%s %s", r.returncode, (r.stderr or "")[-300:])
        importlib.invalidate_caches()
    return [sys.executable, "-m", "yt_dlp"] if importlib.util.find_spec("yt_dlp") else None


_ytdlp_tried = [False]


GTA6_TITLE = re.compile(r"\bgta\s*(6|vi)\b|grand theft auto (6|vi)", re.I)


def _is_gta6_clip(clip_id: str) -> bool:
    """Ask Twitch which game the clip was made in (creators play other games on the same stream). Unknown -> allow."""
    from clipping.radar.sources import TwitchHelix

    api = TwitchHelix.from_env()
    gid = config.game().get("twitch_id")
    if not api or not gid:
        return True
    try:
        data = api.get("clips", {"id": clip_id}).get("data") or []
    except Exception:  # noqa: BLE001
        return True
    return not data or str(data[0].get("game_id")) == str(gid)


CONTEXT_BEFORE_S = 20  # seconds of setup fetched before a viewer clip
CONTEXT_AFTER_S = 15  # and of reaction after it


@handler("server", "vod_fetch")
def vod_fetch(c: psycopg.Connection, p: dict) -> dict:
    """Pull only the VOD range around a strong viewer clip (doc 04) and feed it to the pipeline as a window.

    The VOD becomes a stream row (platform_stream_id 'vod:<id>'), the clip span a moment, the fetched range an
    extracted window; from there it is cleaned, transcribed, built and posted like live footage."""
    import datetime as dt
    import os
    import subprocess

    from clipping.ingest import clips
    from clipping.storage import files

    if not p.get("direct"):  # owner 2026-12-08: auto-cut VOD ranges came out bad; only whole viewer clips now
        return {"skipped": "only whole viewer clips are posted now"}
    if db.get_flag(c, "pause_extract_server"):
        raise jobs.Deferred("disk guard: extraction paused", 900)
    # Fetching is ~10x faster than the MacBook can clean/transcribe/build; keep only a short buffer of VOD windows
    # Count windows that still have M1 work queued or running. A window whose clip was rejected (gate, plan, no
    # usable moment) or whose job died has no work left and must not hold a slot: counting those by window status
    # stalled fetching for up to 3 hours at a time.
    waiting = db.scalar(
        c,
        """SELECT count(DISTINCT (payload->>'window_id')) FROM job
            WHERE type IN ('audio_clean','transcribe','events','build') AND status IN ('queued','running')
              AND updated_at > now() - interval '3 hours'""",
    )
    if waiting >= 4:  # a few short pieces on disk at a time; each is deleted once rendered
        raise jobs.Deferred(f"{waiting} VOD windows waiting to be processed", 60)
    vod_start = dt.datetime.fromisoformat(p["vod_start"])
    direct = bool(p.get("direct"))  # a viewer clip posted whole (owner 2026-12-08)
    stream_key = f"vod:{p['video_id']}" if p.get("video_id") else f"clip:{p['clip_id']}"
    sid = db.scalar(
        c,
        """INSERT INTO stream(creator_id, platform_stream_id, started_at, ended_at, status, language, vod_id)
           SELECT %s, %s, %s, %s, 'vod', cr.language, %s FROM creator cr WHERE cr.id=%s
           ON CONFLICT (creator_id, platform_stream_id) DO UPDATE SET vod_id=EXCLUDED.vod_id RETURNING id""",
        p["creator_id"],
        stream_key,
        vod_start,
        vod_start,
        p.get("video_id"),
        p["creator_id"],
    )
    if sid is None:  # the creator row is gone (removed or merged): nothing to attach this VOD to
        return {"skipped": "creator no longer tracked"}
    start_s, dur = float(p["start_s"]), float(p["duration_s"])
    # The moment is the viewer clip's own span, not the whole fetched range (the range only adds context/padding).
    # Older queued requests lack clip_*: derive them from how needs_vod padded the range.
    pad = config.settings()["recorder"]["window_pad_s"]
    c_start = float(p.get("clip_start_s", start_s + 45 + pad))
    c_dur = float(p.get("clip_duration_s", max(10.0, dur - 75 - 2 * pad)))
    clip_id = p.get("clip_id")
    if not clip_id:  # older queued requests: find the viewer clip this range was built around
        row = db.one(
            c,
            """SELECT clip_id, vod_offset, duration, title FROM platform_clip WHERE video_id=%s AND vod_offset IS NOT NULL
                ORDER BY abs(vod_offset - %s) LIMIT 1""",
            p["video_id"],
            c_start,
        )
        if row and abs(row["vod_offset"] - c_start) < 30:
            clip_id, c_start, c_dur = (
                row["clip_id"],
                float(row["vod_offset"]),
                float(row["duration"] or c_dur),
            )
            p = p | {"clip_title": row["title"]}
    if not clip_id:  # no viewer clip here, so nothing proves the streamer was playing GTA 6 at this point
        return {"skipped": "no viewer clip to confirm the game"}
    if p.get("url"):
        if p.get("source") not in ("reddit", "kick") and not GTA6_TITLE.search(p.get("clip_title") or ""):
            return {"skipped": "not a GTA 6 video"}
    elif not _is_gta6_clip(clip_id):
        return {"skipped": "clip is from another game"}
    mid = db.scalar(
        c,
        """INSERT INTO moment(stream_id,start_s,end_s,peak_s,signals,score,status,reason)
           VALUES (%s,%s,%s,%s,%s,%s,'candidate',%s) RETURNING id""",
        sid,
        c_start,
        c_start + c_dur,
        c_start + c_dur / 2,
        db.j({"viewer_clips": 1.0, "clip_title": p.get("clip_title"), "clip_id": clip_id, "direct": direct}),
        1.0,
        "viewer clip (VOD): " + (p.get("clip_title") or "")[:120],
    )
    # Fetch the viewer clip's span with context around it (owner: full moments, not clippings): the setup before
    # and the reaction after let the builder start and end on whole sentences. The moment stays the clip's span.
    # Subscriber-only or deleted VODs can't be fetched: then the clip itself.
    start_s, dur = (
        max(0.0, c_start - CONTEXT_BEFORE_S),
        c_dur + min(c_start, CONTEXT_BEFORE_S) + CONTEXT_AFTER_S,
    )
    a, b = vod_start + dt.timedelta(seconds=start_s), vod_start + dt.timedelta(seconds=start_s + dur)
    wid = db.scalar(
        c, """INSERT INTO "window"(moment_id,start_utc,end_utc) VALUES (%s,%s,%s) RETURNING id""", mid, a, b
    )
    out = files.managed("windows") / f"w{wid}.ts"
    tmp = out.with_suffix(".part.ts")

    def fetch(cmd: str, secs: float):
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=max(300, secs * 4))

    ffmpeg_src = p.get("url") and p.get("source") in ("reddit", "kick")
    if direct and ffmpeg_src:  # Reddit (DASH playlist) / Kick (HLS): ffmpeg reads both directly
        start_s, dur = 0.0, c_dur
        r = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                p["url"],
                "-t",
                "90",
                "-c",
                "copy",
                "-f",
                "mpegts",
                str(tmp),
            ],
            capture_output=True,
            text=True,
            timeout=600,
        )
    elif direct and p.get("url") and not _yt_dlp():
        raise jobs.Deferred("yt-dlp not installed yet", 3600)
    elif direct and p.get("url"):  # a YouTube Short from the creator's own channel, whole
        start_s, dur = 0.0, c_dur
        r = subprocess.run(
            [
                *_yt_dlp(),
                "-q",
                "--no-playlist",
                "-f",
                "bv*[height<=1920]+ba/b",
                "--merge-output-format",
                "mp4",
                "-o",
                str(tmp.with_suffix(".mp4")),
                p["url"],
            ],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if tmp.with_suffix(".mp4").exists():
            os.replace(tmp.with_suffix(".mp4"), tmp)
    elif direct:  # the clip itself, whole
        start_s, dur = c_start, c_dur
        c.execute(
            """UPDATE "window" SET start_utc=%s, end_utc=%s WHERE id=%s""",
            (vod_start + dt.timedelta(seconds=start_s), vod_start + dt.timedelta(seconds=start_s + dur), wid),
        )
        r = fetch(clips.clip_command(clip_id, str(tmp)), dur)
    else:
        r = fetch(clips.vod_range_command(p["video_id"], start_s, dur, str(tmp)), dur)
    if not direct and (r.returncode or not tmp.exists() or tmp.stat().st_size < 50_000) and clip_id:
        tmp.unlink(missing_ok=True)
        start_s, dur = c_start, c_dur
        c.execute(
            """UPDATE "window" SET start_utc=%s, end_utc=%s WHERE id=%s""",
            (vod_start + dt.timedelta(seconds=start_s), vod_start + dt.timedelta(seconds=start_s + dur), wid),
        )
        r = fetch(clips.clip_command(clip_id, str(tmp)), dur)
    if r.returncode or not tmp.exists() or tmp.stat().st_size < 50_000:
        c.execute("""UPDATE "window" SET status='unrecoverable' WHERE id=%s""", (wid,))
        tmp.unlink(missing_ok=True)
        raise jobs.PermanentError(f"VOD range fetch failed: {(r.stderr or r.stdout)[-400:]}")
    if direct and p.get("url"):  # someone else's page watermark/handle burned in -> never posted (owner rule)
        from clipping.gate import screens

        wm = screens.watermark_hits(str(tmp), c_dur)
        if wm:
            tmp.unlink(missing_ok=True)
            c.execute("""UPDATE "window" SET status='unrecoverable' WHERE id=%s""", (wid,))
            c.execute(
                "UPDATE moment SET status='discarded', reason=%s WHERE id=%s", (f"watermark: {wm[0]}", mid)
            )
            return {"skipped": f"watermark ({wm[0]})"}
    os.replace(tmp, out)
    c.execute("""UPDATE "window" SET path=%s, status='extracted' WHERE id=%s""", (str(out), wid))
    files.register(c, out, "window", "window", wid)  # expiry from storage.max_age_h.window
    after_extract(c, wid)
    return {"window_id": wid, "stream_id": sid}


@periodic("server", "direct_clips", 900)
def direct_clips(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: post the fastest-spreading GTA 6 viewer clips whole (views per hour since the clip was
    made, so a clip blowing up right now beats an old one with more total views). Every 15 min queue the best unused ones
    from the last 2 days (15-60 s, from tracked creators) at the front of the fetch queue."""
    if True:  # owner 2026-12-08 15:38: stop pulling and editing Twitch/Kick clips; viral YouTube Shorts only
        return
    if db.get_flag(c, "pause_extract_server"):
        return
    from pathlib import Path

    if db.get_flag(c, "rebuild_direct_v1") is None:  # once: clips the headline-gate bug dropped (2026-12-08)
        for r in db.all_(
            c,
            """SELECT w.id, w.path FROM moment m JOIN "window" w ON w.moment_id = m.id
                WHERE (m.signals->>'direct')::boolean AND m.status = 'discarded'
                  AND m.reason IN ('no truthful headline', 'no valid boundaries')
                  AND m.created_at > now() - interval '1 day'""",
        ):
            if r["path"] and Path(r["path"]).exists():
                jobs.enqueue(c, "build", {"window_id": r["id"]}, dedupe_key=f"rebuild:{r['id']}", priority=5)
        db.set_flag(c, "rebuild_direct_v1", True)
    rows = db.all_(
        c,
        """SELECT pc.* FROM platform_clip pc JOIN creator cr ON cr.id = pc.creator_id
            WHERE pc.created_at > now() - interval '48 hours' AND COALESCE(cr.language, 'en') = ANY(%s) AND COALESCE(pc.view_count, 0) >= 500
              AND pc.duration BETWEEN 15 AND 60 AND NOT pc.trend_only
              AND NOT EXISTS (SELECT 1 FROM moment m WHERE m.signals->>'clip_id' = pc.clip_id)
              AND NOT EXISTS (SELECT 1 FROM job j WHERE j.type='vod_fetch' AND j.dedupe_key = 'direct:' || pc.clip_id)
            ORDER BY COALESCE(pc.view_count, 0)
                     / GREATEST(1.0, EXTRACT(EPOCH FROM now() - pc.created_at) / 3600.0) DESC LIMIT 6""",
        _active_langs(),  # only languages with a live channel (owner: English only for now)
    )
    for r in rows:
        jobs.enqueue(
            c,
            "vod_fetch",
            {
                "direct": True,
                "clip_id": r["clip_id"],
                "video_id": r["video_id"],
                "creator_id": r["creator_id"],
                "vod_start": (r["created_at"]).isoformat(),
                "start_s": 0.0,
                "duration_s": float(r["duration"]),
                "clip_start_s": 0.0,
                "clip_duration_s": float(r["duration"]),
                "clip_title": r["title"],
            },
            dedupe_key=f"direct:{r['clip_id']}",
            priority=5,
        )


@periodic("server", "youtube_clips", 3600)
def youtube_clips(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: also take GTA 6 Shorts from the tracked creators' own YouTube channels (their footage, no
    other page's watermark). Listed with yt-dlp (no API quota), top by views, 15-60 s, posted whole."""
    if True:  # owner 2026-12-08 15:38: stop pulling and editing Twitch/Kick clips; viral YouTube Shorts only
        return
    import datetime as dt
    import json
    import subprocess

    if db.get_flag(c, "pause_extract_server") or not _yt_dlp():
        return
    creators = db.all_(
        c,
        """SELECT id, platform_id, handle FROM creator WHERE platform='youtube' AND NOT blocklisted AND NOT paused
              AND COALESCE(language, 'en') = ANY(%s) ORDER BY pinned DESC, id LIMIT 30""",
        _active_langs(),
    )
    picks = []
    for cr in creators:
        try:
            r = subprocess.run(
                [
                    *_yt_dlp(),
                    "-J",
                    "--flat-playlist",
                    "--playlist-end",
                    "15",
                    f"https://www.youtube.com/channel/{cr['platform_id']}/shorts",
                ],
                capture_output=True,
                text=True,
                timeout=90,
            )
            entries = (json.loads(r.stdout or "{}").get("entries") or []) if r.returncode == 0 else []
        except (subprocess.SubprocessError, ValueError):
            continue
        for e in entries:
            title, dur = e.get("title") or "", e.get("duration")
            if GTA6_TITLE.search(title) and (dur is None or 15 <= dur <= 60):
                picks.append((e.get("view_count") or 0, cr, e))
    # Owner 2026-12-08: any GTA page counts, not only tracked streamers. Search the newest GTA 6 Shorts and keep the
    # ones already pulling views; the uploading channel is credited "channel (yt)".
    for q in ("ytsearchdate40:gta 6 #shorts", "ytsearchdate40:gta 6 clip", "ytsearchdate30:gta 6 tips"):
        try:
            r = subprocess.run(
                [*_yt_dlp(), "-J", "--flat-playlist", q], capture_output=True, text=True, timeout=120
            )
            entries = (json.loads(r.stdout or "{}").get("entries") or []) if r.returncode == 0 else []
        except (subprocess.SubprocessError, ValueError):
            continue
        for e in entries:
            title, dur, views = e.get("title") or "", e.get("duration"), e.get("view_count") or 0
            chan, chan_id = e.get("channel") or e.get("uploader"), e.get("channel_id")
            if (
                GTA6_TITLE.search(title)
                and chan
                and chan_id
                and (dur is None or 15 <= dur <= 60)
                and views >= 5000
            ):
                cid = _creator_for(c, "youtube", chan_id, chan)
                picks.append((views, {"id": cid}, e))
    picks.sort(key=lambda x: -x[0])
    for _views, cr, e in picks[:6]:
        vid = e["id"]
        if db.scalar(c, "SELECT 1 FROM moment WHERE signals->>'clip_id'=%s", f"yt:{vid}"):
            continue
        jobs.enqueue(
            c,
            "vod_fetch",
            {
                "direct": True,
                "url": f"https://www.youtube.com/shorts/{vid}",
                "clip_id": f"yt:{vid}",
                "video_id": None,
                "creator_id": cr["id"],
                "vod_start": dt.datetime.now(dt.UTC).isoformat(),
                "start_s": 0.0,
                "duration_s": float(e.get("duration") or 45),
                "clip_start_s": 0.0,
                "clip_duration_s": float(e.get("duration") or 45),
                "clip_title": e.get("title"),
            },
            dedupe_key=f"direct:yt:{vid}",
            priority=5,
        )


def _active_langs() -> list[str]:
    """Stream languages that have an active channel; clips in any other language would be downloaded and dropped."""
    return sorted({ch["stream_language"] for ch in config.channels().values() if ch.get("active", True)}) or [
        "en"
    ]


def _creator_for(c: psycopg.Connection, platform: str, platform_id: str, handle: str) -> int:
    return db.scalar(
        c,
        """INSERT INTO creator(platform, platform_id, handle, language) VALUES (%s,%s,%s,'en')
           ON CONFLICT (platform, platform_id) DO UPDATE SET handle=EXCLUDED.handle RETURNING id""",
        platform,
        platform_id,
        handle,
    )


def _queue_direct(
    c: psycopg.Connection, source: str, key: str, url: str, creator_id: int, title: str, dur: float
):
    import datetime as dt

    if db.scalar(c, "SELECT 1 FROM moment WHERE signals->>'clip_id'=%s", key):
        return
    jobs.enqueue(
        c,
        "vod_fetch",
        {
            "direct": True,
            "source": source,
            "url": url,
            "clip_id": key,
            "video_id": None,
            "creator_id": creator_id,
            "vod_start": dt.datetime.now(dt.UTC).isoformat(),
            "start_s": 0.0,
            "duration_s": dur,
            "clip_start_s": 0.0,
            "clip_duration_s": dur,
            "clip_title": title,
        },
        dedupe_key=f"direct:{key}",
        priority=4,
    )


@periodic("server", "reddit_clips", 3600)
def reddit_clips(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: viral GTA videos from r/GTA6 and r/GTA (today's top posts, public JSON, no account).
    Videos only, 10-90 s, 500+ upvotes, not NSFW; credited 'username (rd)'. Watermarked ones are dropped after
    download."""
    if True:  # owner 2026-12-08 15:38: stop pulling and editing Twitch/Kick clips; viral YouTube Shorts only
        return
    import httpx

    if db.get_flag(c, "pause_extract_server"):
        return
    ua = {"User-Agent": "gta-clips/1.0 (by envyllcompanies)"}
    for sub in ("GTA6", "GTA"):
        try:
            data = httpx.get(
                f"https://www.reddit.com/r/{sub}/top.json?t=day&limit=40", headers=ua, timeout=20
            ).json()
        except Exception:  # noqa: BLE001
            continue
        for ch in (data.get("data") or {}).get("children", []):
            d = ch.get("data") or {}
            rv = ((d.get("media") or {}).get("reddit_video")) or {}
            dur = float(rv.get("duration") or 0)
            if not d.get("is_video") or d.get("over_18") or d.get("score", 0) < 500 or not 10 <= dur <= 90:
                continue
            url = rv.get("dash_url") or rv.get("hls_url")
            author = d.get("author") or "reddit"
            if not url or author in ("[deleted]", "AutoModerator"):
                continue
            cid = _creator_for(c, "reddit", author, author)
            _queue_direct(c, "reddit", f"rd:{d['id']}", url, cid, d.get("title") or "", dur)


@periodic("server", "kick_clips", 3600)
def kick_clips(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: GTA clips from the tracked Kick creators (today's most-viewed), credited 'name (kick)'."""
    if True:  # owner 2026-12-08 15:38: stop pulling and editing Twitch/Kick clips; viral YouTube Shorts only
        return
    import httpx

    if db.get_flag(c, "pause_extract_server"):
        return
    ua = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    for cr in db.all_(
        c,
        """SELECT id, handle FROM creator WHERE platform='kick' AND NOT blocklisted AND NOT paused
            AND COALESCE(language, 'en') = ANY(%s) ORDER BY id LIMIT 25""",
        _active_langs(),
    ):
        try:
            r = httpx.get(
                f"https://kick.com/api/v2/channels/{cr['handle']}/clips?sort=view&time=day",
                headers=ua,
                timeout=20,
            )
            clips_ = r.json().get("clips", []) if r.status_code == 200 else []
        except Exception:  # noqa: BLE001
            continue
        for cl in clips_[:5]:
            cat = ((cl.get("category") or {}).get("name") or "").lower()
            dur = float(cl.get("duration") or 0)
            url = cl.get("video_url") or cl.get("clip_url")
            if (
                "grand theft auto" in cat
                and 10 <= dur <= 90
                and url
                and (cl.get("views") or cl.get("view_count") or 0) >= 200
            ):
                _queue_direct(c, "kick", f"kk:{cl.get('id')}", url, cr["id"], cl.get("title") or "", dur)


@periodic("server", "revive_guard_paused", 600)
def revive_guard_paused(c: psycopg.Connection) -> None:
    """Jobs that died while the disk guard was paused (before deferral existed) get another go once disk is normal."""
    if db.get_flag(c, "pause_extract_server"):
        return
    c.execute(
        """UPDATE job SET status='queued', attempts=0, run_after=now(), updated_at=now()
            WHERE status='dead' AND type IN ('extract_window','vod_fetch') AND last_error LIKE 'disk guard%%'"""
    )
    # jobs that died on an environment problem since fixed in code (missing module/tool) get one more round
    c.execute(
        """UPDATE job SET status='queued', attempts=0, run_after=now(), updated_at=now()
            WHERE status='dead' AND updated_at > now() - interval '2 days'
              AND (last_error LIKE 'No module named%%' OR last_error LIKE '%%wget: command not found%%'
                   OR last_error LIKE '%%panns_data%%' OR last_error LIKE '%%Error parsing filterchain%%'
                   OR last_error LIKE '%%operands could not be broadcast%%')"""
    )
    c.execute("UPDATE job SET priority=-1 WHERE type='vod_fetch' AND status='queued' AND priority=0")


@handler("m1", "audio_clean")
def audio_clean(c: psycopg.Connection, p: dict) -> dict:
    from clipping.audio import cleanup

    if db.get_flag(c, "pause_heavy_m1"):
        raise RuntimeError("disk guard: heavy work paused")
    res = cleanup.process_window(c, p["window_id"])
    jobs.enqueue(c, "transcribe", p, dedupe_key=f"asr:{p['window_id']}")
    return {"separated": res["separated"]}


@handler("m1", "transcribe")
def transcribe(c: psycopg.Connection, p: dict) -> dict:
    from clipping.transcribe import engine

    res = engine.process_window(c, p["window_id"])
    jobs.enqueue(c, "events", p, dedupe_key=f"events:{p['window_id']}")
    return res


@handler("m1", "events")
def events(c: psycopg.Connection, p: dict) -> dict:
    from clipping.events import service

    res = service.process_window(c, p["window_id"])
    jobs.enqueue(c, "build", p, dedupe_key=f"build:{p['window_id']}")
    return res


@handler("m1", "build")
def build(c: psycopg.Connection, p: dict) -> dict:
    from clipping.produce import produce

    if db.get_flag(c, "global_pause"):
        raise RuntimeError("global pause: rendering held")
    return produce(c, p["window_id"])


def after_extract(c: psycopg.Connection, window_id: int) -> None:
    jobs.enqueue(c, "audio_clean", {"window_id": window_id}, dedupe_key=f"clean:{window_id}")


_ = config  # config imported for handlers added in later phases


# ---------------- Phase 4-5: control and publishing (server) ----------------
@periodic("server", "commands", 5)
def run_commands(c: psycopg.Connection) -> None:
    from clipping.dashboard import commands

    commands.execute_pending(c)


@periodic("server", "alerts", 60)
def alerts(c: psycopg.Connection) -> None:
    from clipping.dashboard import alerts as al

    al.run_checks(c)
    al.deliver(c)


@periodic("server", "token_refresh", 300)
def token_refresh(c: psycopg.Connection) -> None:
    from clipping.accounts import credentials
    from clipping.publish import oauth

    credentials.refresh_all(c, oauth.refreshers())


@periodic("server", "disk_report", 60)
def disk_report(c: psycopg.Connection) -> None:
    """Sizes only (no contents) of the biggest folders and apps, written to var/logs/disk_report.txt by a detached
    background shell so the scheduler never waits on it (a blocking du over the home folder took 15+ minutes).
    macOS lumps most of this under 'System Data'. Once a day."""
    import shlex
    import subprocess
    import time
    from pathlib import Path

    from clipping.core import settings

    out = settings.ROOT / "var" / "logs" / "disk_report.txt"
    if (
        out.exists()
        and time.time() - out.stat().st_mtime < 86400
        and not out.read_text().startswith("failed")
    ):
        return
    home = Path.home()
    targets = [
        home / "Parallels",
        home / "Library" / "Containers",
        home / "Library" / "Application Support",
        home / "Library" / "Caches",
        home / "Library" / "Developer",
        home / ".Trash",
        home / "Downloads",
        home / "Documents",
        home / "Desktop",
        home / "Movies",
        home / "Pictures",
        home / ".cache",
        home / ".npm",
        home / "OneDrive - University of Southern California",
        home / "Library" / "Group Containers",
        Path("/opt/homebrew"),
        *sorted(Path("/Applications").glob("*.app")),
    ]
    parts = " ".join(shlex.quote(str(t)) for t in targets if t.exists())
    tmp = out.with_suffix(".part")
    script = (
        f'for t in {parts}; do du -sk "$t" 2>/dev/null; done | sort -rn | head -50 '
        f"| awk -F'\\t' '{{printf \"%7.1f GB  %s\\n\", $1/1048576, $2}}' > {shlex.quote(str(tmp))}; "
        f"echo; echo 'local snapshots:' >> {shlex.quote(str(tmp))}; tmutil listlocalsnapshots / >> {shlex.quote(str(tmp))} 2>&1; "
        f"mv {shlex.quote(str(tmp))} {shlex.quote(str(out))}"
    )
    out.write_text("running\n")
    subprocess.Popen(
        ["/bin/sh", "-c", script],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


@periodic("server", "clean_work", 600)
def clean_work(c: psycopg.Connection) -> None:
    """Per-window scratch folders (stems, frames) are only needed while that window is processed: drop any untouched
    for an hour (they reached 1.2 GB in a morning)."""
    import shutil
    import time

    from clipping.storage import files

    root = files.managed("work")
    for d in root.glob("w*"):
        try:
            if d.is_dir() and time.time() - d.stat().st_mtime > 3600:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


@periodic("server", "stuck_jobs", 120)
def stuck_jobs(c: psycopg.Connection) -> None:
    """A worker on this machine whose job has run over 15 minutes is hung (a 30 s clip transcribes in seconds): stop
    it so launchd relaunches it on current code. Its lease then expires and the job is retried."""
    import os
    import signal
    import socket

    host = socket.gethostname()
    for r in db.all_(
        c,
        """SELECT id, type, locked_by FROM job WHERE status='running' AND updated_at < now() - interval '15 minutes'
            AND locked_by LIKE %s""",
        f"%:{host}:%",
    ):
        try:
            pid = int(r["locked_by"].rsplit(":", 1)[1])
            if pid != os.getpid():
                os.kill(pid, signal.SIGKILL)
                db.alert(
                    c,
                    "stuck_job",
                    f"job {r['id']} ({r['type']}) hung over 15 min; restarted its worker",
                    str(r["id"]),
                )
        except (ValueError, ProcessLookupError, PermissionError):
            pass


@periodic("server", "tunnel_watch", 60)
def tunnel_watch(c: psycopg.Connection) -> None:
    from clipping.core import tunnel

    did = tunnel.heal()
    if did == "restarted":
        db.alert(c, "tunnel", "public tunnel was dead; restarted it for a new address", "quick")
    if did == "ok":
        # Meta posts that failed only because the video URL was unreachable get one more go, once each
        rows = db.all_(
            c,
            """UPDATE post p SET status='scheduled', attempts=0, error=NULL, upload_session=NULL,
                   scheduled_at=now() + (row_number_over.n * interval '4 minutes'),
                   fields = COALESCE(p.fields,'{}'::jsonb) || '{"_revived": true}'::jsonb
                 FROM (SELECT p2.id, row_number() OVER (ORDER BY p2.id) n FROM post p2
                         JOIN clip_version cv ON cv.id=p2.clip_version_id
                        WHERE p2.status='failed_permanent' AND p2.platform IN ('instagram','threads')
                          AND (p2.error LIKE '%%2207077%%' OR p2.error='UNKNOWN')
                          AND p2.created_at > now() - interval '2 days'
                          AND NOT COALESCE(p2.fields ? '_revived', false)
                          AND cv.path IS NOT NULL AND cv.status NOT IN ('media_deleted','pulled')) row_number_over
                WHERE p.id=row_number_over.id RETURNING p.id""",
        )
        for r in rows:
            c.execute("INSERT INTO post_transition(post_id,to_status) VALUES (%s,'scheduled')", (r["id"],))


@periodic("server", "scheduler", 60)
def scheduler(c: psycopg.Connection) -> None:
    from clipping.produce import sync_channels
    from clipping.publish import framework

    sync_channels(c)  # slot/warm-up edits in config/channels apply now, not at the next render
    if db.get_flag(c, "cancel_weed_deletes") != "2026-12-07":
        # 2026-12-07 13:11 MST: short/swaying clips were pulled to stop their *scheduled* posts; the pull also queued
        # deletes of their already-live posts, which the owner never asked for. Cancel those deletes once.
        c.execute(
            """UPDATE job SET status='dead', last_error='cancelled: weeding pull, live posts stay', updated_at=now()
                WHERE type='post_delete' AND status IN ('queued','running')
                  AND created_at BETWEEN '2026-12-07 20:00+00' AND '2026-12-07 20:30+00'"""
        )
        db.set_flag(c, "cancel_weed_deletes", "2026-12-07")
    if db.get_flag(c, "weed_short_v2") != "done":
        # the weeding pull also asked the owner to delete Instagram/Threads posts by hand: withdraw those tasks
        c.execute(
            """DELETE FROM fallback_task WHERE kind='manual_delete'
                AND created_at BETWEEN '2026-12-07 20:00+00' AND '2026-12-07 20:30+00'"""
        )
        # clips cut too short before the full-moment fix: stop their scheduled posts, leave live ones up
        from clipping.gate import takedown

        for r in db.all_(
            c,
            """SELECT DISTINCT cv.clip_id FROM post p JOIN clip_version cv ON cv.id=p.clip_version_id
                WHERE p.status IN ('scheduled','retry_wait') AND cv.duration_s < 18""",
        ):
            takedown.unschedule_clip(c, r["clip_id"], "too short (owner: full moments)")
        db.set_flag(c, "weed_short_v2", "done")
    if db.get_flag(c, "reslot_done") != "10min-v2":  # once, after the move to 10-minute slots
        framework.reslot(c)
        db.set_flag(c, "reslot_done", "10min-v2")
    framework.schedule(c)


@periodic("server", "publisher", 30)
def publisher(c: psycopg.Connection) -> None:
    from clipping.publish import framework, registry

    if db.get_flag(c, "posting_paused_set") != "2026-12-08-resume2":
        # owner 2026-12-07 paused posting over clip quality; 2026-12-08 08:54 resumed it for the whole viewer clips
        # only whole viewer clips go out: cancel anything still scheduled from the old auto-cut clips (live posts stay)
        c.execute(
            """UPDATE post p SET status='cancelled', error='old-style clip, unscheduled (owner 2026-12-08)'
                 FROM clip_version cv JOIN clip cl ON cl.id = cv.clip_id
                WHERE p.clip_version_id = cv.id AND p.status IN ('scheduled', 'retry', 'queued')
                  AND COALESCE(cl.edit_plan->'versions'->'short'->>'reason_code', '') <> 'viewer_clip_whole'"""
        )
        db.set_flag(c, "pause_posting", False)
        db.set_flag(c, "posting_paused_set", "2026-12-08-resume2")
    if (
        db.get_flag(c, "cancel_old_inflight") is None
    ):  # old clip 23 started uploading in the seconds before the cancel
        c.execute(
            """UPDATE post p SET status='cancelled', error='old-style clip, stopped mid-upload (owner 2026-12-08)'
                 FROM clip_version cv JOIN clip cl ON cl.id = cv.clip_id
                WHERE p.clip_version_id = cv.id AND p.status IN ('uploading', 'retry') AND p.platform <> 'facebook'
                  AND COALESCE(cl.edit_plan->'versions'->'short'->>'reason_code', '') <> 'viewer_clip_whole'"""
        )
        db.set_flag(c, "cancel_old_inflight", True)
    if db.get_flag(c, "pause_posting"):
        return  # nothing goes out; scheduled posts wait (rendering keeps going)
    framework.run_due(c, registry.adapters(c))


@periodic("server", "community_scan", 3600)
def community_scan(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: guide/gameplay community posts from GTA 6 YouTube pages, every game slide kept."""
    import time

    from clipping.community import service

    if db.get_flag(c, "pause_heavy_server"):  # small files (a Short or a few images), deleted once posted
        return
    last = float(db.get_flag(c, "community_discover_at") or 0)
    if time.time() - last > 86400:
        import httpx

        from clipping.community import source

        db.set_flag(c, "community_discover_at", time.time())
        try:
            service.discover(c, httpx.Client(timeout=30, headers=source.HEADERS, cookies=source.COOKIES))
        except Exception as e:  # noqa: BLE001 - discovery is best effort
            log.warning("community discover failed: %s", e)
    if db.get_flag(c, "community_refilter_v2") is None:  # first slide filter dropped map/outfit cards: retake
        import shutil
        from pathlib import Path

        service.ensure_tables(c)
        for r in db.all_(
            c,
            """SELECT id, media FROM community_post cp WHERE kind <> 'short' AND NOT EXISTS (
                 SELECT 1 FROM community_publish x WHERE x.community_post_id = cp.id AND x.status <> 'starting')""",
        ):
            for m in r["media"]:
                shutil.rmtree(Path(m["path"]).parent, ignore_errors=True)
            c.execute("DELETE FROM community_publish WHERE community_post_id=%s", (r["id"],))
            c.execute("DELETE FROM community_post WHERE id=%s", (r["id"],))
        db.set_flag(c, "community_refilter_v2", True)
    service.scan(c, _yt_dlp())
    service.cleanup(c)


@periodic("server", "viral_shorts", 1200)
def viral_shorts(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: the most viral GTA 6 YouTube Shorts, posted untouched with our caption + 'channel (yt)'."""
    from clipping.community import service, shorts

    if db.get_flag(c, "pause_heavy_server"):  # small files (a Short or a few images), deleted once posted
        return
    shorts.scan(c, _yt_dlp(), shorts.subscriptions(c) + service.channels(c))


@periodic("server", "free_space", 1800)
def free_space(c: psycopg.Connection) -> None:
    """Owner 2026-12-08: "you should be making space as you go". When the Mac drops under 8 GB free, clear caches that
    rebuild themselves (Homebrew downloads, pip/npm/yarn caches, Xcode build products and simulator caches). Never
    documents, photos, app data or the Trash. Runs detached so the scheduler never waits on it."""
    import shutil as sh
    import subprocess
    from pathlib import Path

    home = Path.home()
    if sh.disk_usage(home).free / 1e9 >= 8:
        return
    targets = [
        home / "Library/Caches/Homebrew",
        home / "Library/Caches/pip",
        home / "Library/Caches/Yarn",
        home / "Library/Caches/node-gyp",
        home / ".npm/_cacache",
        home / ".cache/pip",
        home / "Library/Developer/Xcode/DerivedData",
        home / "Library/Developer/CoreSimulator/Caches",
    ]
    rm = " ".join(f"'{t}'/*" for t in targets if t.exists())
    script = f"rm -rf {rm} 2>/dev/null; command -v brew >/dev/null && brew cleanup -s --prune=all >/dev/null 2>&1; true"
    log.warning("free_space: under 8 GB free, clearing rebuildable caches")
    subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True)


@periodic("server", "community_publisher", 60)
def community_publisher(c: psycopg.Connection) -> None:
    from clipping.community import publish

    if db.get_flag(c, "pause_posting") or db.get_flag(c, "global_pause"):
        return
    if (
        db.get_flag(c, "community_drop_credit") is None
    ):  # owner 2026-12-09: no credit line on queued posts either
        c.execute(
            "UPDATE community_post SET caption = split_part(caption, E'\\n\\n', 1) WHERE status='ready' AND caption LIKE '%%(yt)'"
        )
        db.set_flag(c, "community_drop_credit", True)
    publish.run(c)


@handler("server", "post_delete")
def post_delete(c: psycopg.Connection, p: dict) -> dict:
    from clipping.publish import framework, registry

    return {"deleted": framework.delete_post(c, p["post_id"], registry.adapters(c))}


# ---------------- Phase 6: accounts and languages ----------------
@periodic("server", "language_weekly", 7 * 86400)
def language_weekly(c: psycopg.Connection) -> None:
    from clipping.languages import market

    market.weekly(c)


@periodic("server", "signup_codes", 30)
def signup_codes(c: psycopg.Connection) -> None:
    """Poll the owner inbox for verification codes only while some slot is mid-signup (doc 27)."""
    import time

    from clipping.accounts import provision

    provision.purge_codes(c)
    if not db.scalar(c, "SELECT count(*) FROM account_slot WHERE status='signed_up'"):
        return
    gm = provision.gmail_client(c)
    if gm:
        for raw in gm.recent_raw(int(time.time()) - 900):
            provision.route_code(c, raw)


# ---------------- Phase 7: analytics and autopilot ----------------
@periodic("server", "stats", 3600)
def stats(c: psycopg.Connection) -> None:
    from clipping.analytics import loop
    from clipping.publish import registry

    loop.pull_stats(c, registry.adapters(c))


@periodic("server", "analytics_weekly", 7 * 86400)
def analytics_weekly(c: psycopg.Connection) -> None:
    from clipping.analytics import loop
    from clipping.heatmap import service

    service.refit(c)
    loop.weekly(c)


@periodic("m1", "nightly_backtests", 1800)
def nightly_backtests(c: psycopg.Connection) -> None:
    """Refresh the rolling real dataset and run every stage backtest; results show on the dashboard (doc 30)."""
    import time

    from clipping.eval import harness, real

    # The worker relaunches on every code change and periodics fire at start, so without this the renderer ran the
    # whole backtest suite (minutes, no claims, no heartbeat) after each deploy. Once a day, between 1 and 5 am.
    last = db.get_flag(c, "backtests_last_run") or 0
    if time.time() - float(last) < 20 * 3600 or time.localtime().tm_hour not in range(1, 5):
        return
    db.set_flag(c, "backtests_last_run", time.time())
    real.build_recent(c)
    harness.run_all()


@periodic("server", "browser_poster", 60)
def browser_poster(c: psycopg.Connection) -> None:
    """TikTok uploads and YouTube Private-to-Public flips through a signed-in browser (no API audit, no AI)."""
    from clipping.browserpost import runner

    runner.kick()
