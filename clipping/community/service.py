"""Scan GTA 6 channels' Posts tabs, keep guide/gameplay posts, download every slide that shows the game, write our
caption, and store them ready for the community publisher."""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

import httpx
import psycopg

from clipping.community import caption as cap
from clipping.community import media, source
from clipping.core import db, settings

log = logging.getLogger("clipping.community")

DDL = """
CREATE TABLE IF NOT EXISTS community_post (
  id serial PRIMARY KEY, source_key text UNIQUE NOT NULL, channel text NOT NULL, source_text text,
  likes int, caption text, media jsonb NOT NULL DEFAULT '[]', dropped jsonb NOT NULL DEFAULT '[]',
  kind text NOT NULL DEFAULT 'images', status text NOT NULL DEFAULT 'ready', reason text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS community_publish (
  id serial PRIMARY KEY, community_post_id int NOT NULL REFERENCES community_post(id), account_id int NOT NULL,
  platform text NOT NULL, status text NOT NULL DEFAULT 'starting', container text, platform_post_id text,
  public_urls jsonb NOT NULL DEFAULT '[]', error text, attempts int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(), posted_at timestamptz,
  UNIQUE(community_post_id, platform)
);
"""

# seed pages (owner 2026-12-08: "find pages ... and use for content"); more are found by search once a day
SEEDS = [
    "BanditGorillaGaming",
    "TGG_",
    "GameRiot",
    "GTA-6-Explained",
    "GTA6SOL",
    "yourgta6guide",
]
QUERIES = ["gta 6 guide", "gta 6 tips", "gta 6 secrets", "gta 6 easter eggs"]

GUIDE = re.compile(
    r"\b(where|how|every|all|best|free|hidden|secret|easter egg|tips?|guide|locations?|unlock|find|get|cheapest|"
    r"fastest|rare|missable|moves?|outfits?|cars?|weapons?|garages?|money|stats?|map|ranked|mission|side quest|"
    r"detail|did you know|mechanic|ability|trick|glitch|spot|collectibles?|\d+)\b",
    re.I,
)
NOT_GUIDE = re.compile(
    r"patch notes|update notes|leak|rumou?r|trailer|price|pre-?order|giveaway|merch|discord|sale|sponsor|"
    r"subscribe|livestream|stream (tonight|today)|\bpoll\b|vote|which (one|is better)",
    re.I,
)
MIN_LIKES = 150
MAX_AGE_H = 36
MAX_VIDEO_S = 90


def ensure_tables(c: psycopg.Connection) -> None:
    c.execute(DDL)


def root() -> Path:
    p = settings.data_dir() / "community"
    p.mkdir(parents=True, exist_ok=True)
    return p


def channels(c: psycopg.Connection) -> list[str]:
    found = db.get_flag(c, "community_channels") or []
    tracked = [
        r["handle"].lstrip("@")
        for r in db.all_(
            c,
            "SELECT handle FROM creator WHERE platform='youtube' AND NOT blocklisted AND handle IS NOT NULL LIMIT 20",
        )
    ]
    seen, out = set(), []
    for h in SEEDS + list(found) + tracked:
        if h and h.lower() not in seen:
            seen.add(h.lower())
            out.append(h)
    return out[:70]


def discover(c: psycopg.Connection, client: httpx.Client) -> list[str]:
    found = list(db.get_flag(c, "community_channels") or [])
    for q in QUERIES:
        try:
            for h in source.search_channels(q, client)[:8]:
                if h not in found and "gta" in h.lower():
                    found.append(h)
        except httpx.HTTPError as e:
            log.warning("community search %r failed: %s", q, e)
    db.set_flag(c, "community_channels", found[-30:])
    return found


def wanted(p: source.Post) -> str | None:
    """None if this post should be taken; otherwise why not."""
    if p.age_h > MAX_AGE_H:
        return "old"
    if p.likes < MIN_LIKES:
        return f"{p.likes} likes"
    if not (p.images or p.video_id):
        return "no media"
    if p.video_id and not p.images and (p.video_s or 1e9) > MAX_VIDEO_S:
        return "video too long"
    txt = p.text or ""
    if NOT_GUIDE.search(txt):
        return "not a guide/gameplay post"
    if not re.search(r"\bgta|grand theft auto", txt + " " + p.channel + " " + p.channel_name, re.I):
        return "not GTA"
    if not GUIDE.search(txt):
        return "not a guide/gameplay post"
    return None


def take(c: psycopg.Connection, p: source.Post, client: httpx.Client, ytdlp: list[str] | None) -> dict:
    """Download, filter slides, caption, store. Returns the stored row (status ready or skipped)."""
    d = root() / re.sub(r"\W", "_", p.post_id)
    d.mkdir(parents=True, exist_ok=True)
    items, dropped = [], []
    kind = "images"
    if p.images:
        for i, url in enumerate(p.images):
            f = media.download(url, d / f"{i:02d}", client)
            img = media.read(f) if f else None
            if img is None:
                dropped.append({"slide": i, "why": "download failed"})
                continue
            why = media.slide_verdict(img, last=i == len(p.images) - 1)
            if why:
                dropped.append({"slide": i, "why": why})
                f.unlink(missing_ok=True)
                continue
            h, w = img.shape[:2]
            items.append({"type": "image", "path": str(f), "w": w, "h": h, "slide": i})
    elif p.video_id and ytdlp:
        f = media.download_video(p.video_id, d / "video", ytdlp)
        if f:
            items.append({"type": "video", "path": str(f)})
            kind = "video"
    status, reason = "ready", None
    if not items:
        status, reason = "skipped", "no game slides" if p.images else "video unavailable"
        shutil.rmtree(d, ignore_errors=True)
    text = cap.caption(p.text, p.channel, len(items), c=c, seed=p.post_id) if items else None
    return (
        db.one(
            c,
            """INSERT INTO community_post(source_key, channel, source_text, likes, caption, media, dropped, kind, status, reason)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (source_key) DO NOTHING RETURNING *""",
            p.key,
            p.channel,
            p.text,
            p.likes,
            text,
            db.j(items),
            db.j(dropped),
            kind,
            status,
            reason,
        )
        or {}
    )


def scan(c: psycopg.Connection, ytdlp: list[str] | None = None, per_run: int = 6) -> int:
    ensure_tables(c)
    client = httpx.Client(timeout=30, headers=source.HEADERS, cookies=source.COOKIES, follow_redirects=True)
    cands = []
    for ch in channels(c):
        try:
            posts = source.fetch_posts(ch, client)
        except httpx.HTTPError as e:
            log.warning("community %s: %s", ch, e)
            continue
        for p in posts:
            if wanted(p) is None and not db.scalar(
                c, "SELECT 1 FROM community_post WHERE source_key=%s", p.key
            ):
                cands.append(p)
    cands.sort(key=lambda p: p.likes / max(1.0, p.age_h), reverse=True)  # spreading fastest first
    n = 0
    for p in cands[:per_run]:
        row = take(c, p, client, ytdlp)
        if row.get("status") == "ready":
            n += 1
            log.info("community post %s from %s: %d items", row["id"], p.channel, len(row["media"]))
    return n


def cleanup(c: psycopg.Connection) -> None:
    """A post's files are deleted once every platform is done with it (live or failed for good), per the storage
    rule; posts never published are dropped after 3 days."""
    ensure_tables(c)
    rows = db.all_(
        c,
        """SELECT cp.id, cp.media FROM community_post cp
            WHERE cp.status IN ('ready', 'published') AND (
                  (cp.status = 'published' AND NOT EXISTS (SELECT 1 FROM community_publish x
                       WHERE x.community_post_id = cp.id AND x.status NOT IN ('live', 'failed')))
               OR (cp.created_at < now() - interval '3 days'))""",
    )
    for r in rows:
        dirs = {Path(m["path"]).parent for m in r["media"]}
        for d in dirs:
            shutil.rmtree(d, ignore_errors=True)
        c.execute("UPDATE community_post SET status='done', media='[]' WHERE id=%s", (r["id"],))
