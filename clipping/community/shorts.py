"""Viral GTA 6 YouTube Shorts, reposted as they are (owner 2026-12-08: "stop getting clips from twitch and kick and
trying to edit them and instead just take the viral ones from youtube"). The original file is posted untouched (no
re-render, no re-encode) with our own caption and a 'channel (yt)' credit. Needs yt-dlp in the venv."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import psycopg

from clipping.community import caption as cap
from clipping.community.service import ensure_tables, root
from clipping.core import db

log = logging.getLogger("clipping.community")

GTA6 = re.compile(r"\bgta\s*(6|vi)\b|grand theft auto (6|vi)", re.I)
# owner 2026-12-09: rank by gameplay + virality, not by "GTA 6" in the title (that filtered out the biggest ones)
SEARCHES = (
    "ytsearch60:gta 6 shorts",
    "ytsearch50:gta shorts",
    "ytsearch40:gta funny moments",
    "ytsearch40:gta 5 shorts",
    "ytsearch40:gaming shorts",
    "ytsearch40:gameplay funny moments shorts",
    "ytsearch40:video game moments shorts",
    "ytsearchdate60:gta #shorts",
    "ytsearchdate40:gaming #shorts",
)
# owner 2026-12-13: post every 10 min, so take more of them; ranking by views/hour still puts the most viral first
MIN_VIEWS = 10_000
MAX_AGE_D = 14
MAX_S = 90


def _run(ytdlp: list[str], *args: str, timeout: int = 120) -> dict:
    try:
        r = subprocess.run([*ytdlp, *args], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout or "{}") if r.returncode == 0 else {}
    except (subprocess.SubprocessError, ValueError):
        return {}


def candidates(ytdlp: list[str], channels: list[str]) -> list[dict]:
    seen, out = set(), []
    # channels first (the owner's subscriptions lead), then searches; channel tabs are GTA pages, so their Shorts
    # don't need "GTA 6" in the title
    lists = [
        *(h if h.startswith("http") else f"https://www.youtube.com/@{h}/shorts" for h in channels),
        *SEARCHES,
    ]
    for q in lists:
        args = ["-J", "--flat-playlist"] + (["--playlist-end", "20"] if q.startswith("http") else [])
        for e in _run(ytdlp, *args, q).get("entries") or []:
            vid = e.get("id")
            dur, views = e.get("duration"), e.get("view_count") or 0
            if not vid or vid in seen:
                continue
            if dur and dur > MAX_S:
                continue
            if views and views < MIN_VIEWS:
                continue
            seen.add(vid)
            out.append(e)
    return out


def details(ytdlp: list[str], vid: str) -> dict:
    return _run(ytdlp, "-j", "--skip-download", f"https://www.youtube.com/shorts/{vid}", timeout=60)


def viral_score(d: dict) -> float:
    """Views per hour since upload (spreading right now beats big-but-old)."""
    import datetime as dt

    ts = d.get("timestamp")
    if ts:
        age_h = max(1.0, (dt.datetime.now(dt.UTC).timestamp() - ts) / 3600)
    elif d.get("upload_date"):
        up = dt.datetime.strptime(d["upload_date"], "%Y%m%d").replace(tzinfo=dt.UTC)
        age_h = max(1.0, (dt.datetime.now(dt.UTC) - up).total_seconds() / 3600 + 12)
    else:
        return 0.0
    if age_h > MAX_AGE_D * 24:
        return 0.0
    return (d.get("view_count") or 0) / age_h


CLIP_TEMPLATES = [
    "Nah, {topic} 😂",
    "{Topic}… GTA 6 is wild",
    "GTA 6 moment: {topic} 😭",
    "Only in GTA 6: {topic} 💀",
    "Wait for it… {topic} 👀",
]
_TAGS = re.compile(r"#\w+|@\w+|https?://\S+|\|.*$|\b(shorts?|gta\s*(6|vi)|grand theft auto (6|vi))\b", re.I)


def clip_line(title: str, seed: str) -> str:
    t = cap._EMOJI.sub("", title or "")
    t = _TAGS.sub(" ", t)
    t = re.sub(r"\b(in|on|for)\s*$", "", re.sub(r"\s+", " ", t).strip(" -:|,.!?"), flags=re.I).strip()
    if t.isupper():
        t = t.lower()
    if len(t.split()) < 2:
        return "GTA 6 is wild for this 😭"
    if t[0].isupper() and len(t) > 1 and t[1].islower() and t.split()[0].lower() not in cap._PROPER:
        t = t[0].lower() + t[1:]
    opts = CLIP_TEMPLATES
    k = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    for i in range(len(opts)):
        line = opts[(k + i) % len(opts)].format(topic=t, Topic=t[:1].upper() + t[1:])
        if cap.similar(line.lower(), (title or "").lower()) < 0.6:
            return line
    return opts[k % len(opts)].format(topic=t, Topic=t[:1].upper() + t[1:])


def llm_clip_line(title: str, c=None) -> str | None:
    from clipping.llm import client as llm

    if not llm.available():
        return None
    d = llm.call_json(
        f"A viral GTA 6 Short is titled {title!r}. Write a fresh one-line caption (max 80 characters, at most one "
        "emoji) in your own words, like a GTA fan page would. No hashtags, no @handles, no channel names. "
        'Return {"caption": str}.',
        max_tokens=150,
        c=c,
    )
    line = ((d or {}).get("caption") or "").strip().strip('"')
    return line[:150] if line and "#" not in line and "@" not in line else None


def download(ytdlp: list[str], vid: str, dst) -> str | None:
    """The uploaded H.264/AAC streams, merged without re-encoding."""
    out = dst / f"{vid}.mp4"
    subprocess.run(
        [
            *ytdlp,
            "-f",
            "bv*[vcodec^=avc1][height<=1920]+ba[acodec^=mp4a]/b[ext=mp4][vcodec^=avc1]/bv*[height<=1920]+ba/b",
            "--merge-output-format",
            "mp4",
            "-o",
            str(out),
            f"https://www.youtube.com/shorts/{vid}",
        ],
        capture_output=True,
        timeout=600,
    )
    return str(out) if out.exists() else None


def scan(c: psycopg.Connection, ytdlp: list[str] | None, channels: list[str], per_run: int = 20) -> int:
    """Queue the most viral unused GTA 6 Shorts. Ones with another page's big mark across the middle are skipped."""
    from clipping.core import media as cm
    from clipping.gate.screens import watermark_hits

    ensure_tables(c)
    if not ytdlp:
        return 0
    cands = [
        e
        for e in candidates(ytdlp, channels)
        if not db.scalar(c, "SELECT 1 FROM community_post WHERE source_key=%s", f"short:{e['id']}")
    ]
    scored = []
    cands.sort(key=lambda e: -(e.get("view_count") or 0))  # look up the most-watched first
    for e in cands[:80]:
        d = details(ytdlp, e["id"])
        if "Gaming" not in (d.get("categories") or []) and not GTA6.search(d.get("title") or ""):
            continue  # gameplay only (YouTube's Gaming category, or plainly GTA)
        s = viral_score(d)
        if s > 0 and (d.get("view_count") or 0) >= MIN_VIEWS and (d.get("duration") or 0) <= MAX_S:
            h, w = d.get("height") or 0, d.get("width") or 0
            if (
                not (h and w) or h / w < 1.7
            ):  # full-screen portrait only (9:16-ish), made for vertical scrolling
                continue
            scored.append((s, d))
    scored.sort(key=lambda x: -x[0])
    n = 0
    for _s, d in scored[:per_run]:
        vid = d["id"]
        handle = (d.get("uploader_id") or "").lstrip("@") or d.get("channel") or "youtube"
        folder = root() / f"short_{vid}"
        folder.mkdir(parents=True, exist_ok=True)
        path = download(ytdlp, vid, folder)
        status, reason, items, text = "ready", None, [], None
        if not path:
            status, reason = "skipped", "download failed"
        else:
            dur = cm.duration(path)
            wm = watermark_hits(path, dur)
            if wm:
                status, reason = "skipped", f"mark in the middle: {wm[0]}"
            else:
                items = [{"type": "video", "path": path, "duration": dur}]
                line = llm_clip_line(d.get("title") or "", c) or clip_line(d.get("title") or "", vid)
                text = line  # owner 2026-12-09: no credit line
        if status != "ready":
            shutil.rmtree(folder, ignore_errors=True)
        row = db.one(
            c,
            """INSERT INTO community_post(source_key, channel, source_text, likes, caption, media, kind, status, reason)
               VALUES (%s,%s,%s,%s,%s,%s,'short',%s,%s) ON CONFLICT (source_key) DO NOTHING RETURNING id""",
            f"short:{vid}",
            handle,
            d.get("title"),
            d.get("view_count"),
            text,
            db.j(items),
            status,
            reason,
        )
        if row and status == "ready":
            n += 1
            # a page that produced a viral gameplay Short gets checked first from now on (owner: add good fits)
            known = list(db.get_flag(c, "community_channels") or [])
            if handle and handle != "youtube" and handle not in known:
                db.set_flag(c, "community_channels", (known + [handle])[-60:])
            log.info("short %s queued from %s (%s views)", vid, handle, d.get("view_count"))
    return n


def subscriptions(c: psycopg.Connection) -> list[str]:
    """Shorts tabs of every channel the owner's YouTube account (EnvyGTA) subscribes to (owner 2026-12-08: "I'm
    going to start subscribing to channels so you can find the best clips"). Uses the connected account's read-only
    scope; no quota cost beyond 1 unit per 50 subscriptions."""
    import httpx

    from clipping.publish import registry

    acc = db.one(
        c,
        "SELECT * FROM account WHERE platform='youtube' AND status IN ('connected','verified') ORDER BY id LIMIT 1",
    )
    if not acc:
        return []
    try:
        tok = registry.token_provider(c)(acc)
    except Exception:  # noqa: BLE001 - no token: skip this source
        return []
    out, page = [], None
    for _ in range(4):
        params = {"part": "snippet", "mine": "true", "maxResults": 50}
        if page:
            params["pageToken"] = page
        r = httpx.get(
            "https://www.googleapis.com/youtube/v3/subscriptions",
            params=params,
            headers={"Authorization": f"Bearer {tok}"},
            timeout=30,
        )
        if r.status_code >= 400:
            log.warning("subscriptions: %s %s", r.status_code, r.text[:200])
            break
        d = r.json()
        for it in d.get("items", []):
            cid = ((it.get("snippet") or {}).get("resourceId") or {}).get("channelId")
            if cid:
                out.append(f"https://www.youtube.com/channel/{cid}/shorts")
        page = d.get("nextPageToken")
        if not page:
            break
    return out
