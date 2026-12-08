"""Read YouTube channels' Posts tabs without an API key: the page's embedded ytInitialData JSON."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
COOKIES = {"CONSENT": "YES+", "SOCS": "CAI"}  # skip the EU consent interstitial
_DATA = re.compile(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", re.S)


@dataclass
class Post:
    post_id: str
    channel: str  # handle without @
    channel_name: str
    text: str
    likes: int
    age_h: float
    images: list[str] = field(default_factory=list)  # original-resolution URLs, in slide order
    video_id: str | None = None
    video_s: float | None = None

    @property
    def key(self) -> str:
        return f"yt:{self.post_id}"


def initial_data(html: str) -> dict | None:
    m = _DATA.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def _walk(o, key: str, out: list) -> list:
    if isinstance(o, dict):
        if key in o:
            out.append(o[key])
        for v in o.values():
            _walk(v, key, out)
    elif isinstance(o, list):
        for v in o:
            _walk(v, key, out)
    return out


def _text(t: dict | None) -> str:
    if not t:
        return ""
    return t.get("simpleText") or "".join(r.get("text", "") for r in t.get("runs", []))


def parse_count(s: str) -> int:
    """'345' / '9.3K' / '1.2M' -> int (0 if blank)."""
    s = (s or "").strip().replace(",", "")
    m = re.match(r"([\d.]+)\s*([KkMm]?)", s)
    if not m:
        return 0
    n = float(m.group(1))
    return int(n * {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1))


def parse_age_h(s: str) -> float:
    """'40 minutes ago' / '2 hours ago' / '3 days ago (edited)' -> hours."""
    m = re.search(r"(\d+)\s*(second|minute|hour|day|week|month|year)", s or "")
    if not m:
        return 1e9
    n = int(m.group(1))
    return (
        n
        * {
            "second": 1 / 3600,
            "minute": 1 / 60,
            "hour": 1,
            "day": 24,
            "week": 168,
            "month": 720,
            "year": 8760,
        }[m.group(2)]
    )


def original_url(thumb_url: str) -> str:
    """yt3.ggpht.com/...=s1080-c-fcrop64=... -> the uploaded original ('=s0'), uncropped, full size."""
    u = thumb_url if thumb_url.startswith("http") else "https:" + thumb_url
    return u.split("=")[0] + "=s0"


def _length_s(s: str) -> float | None:
    parts = [int(p) for p in re.findall(r"\d+", s or "")]
    if not parts:
        return None
    v = 0
    for p in parts:
        v = v * 60 + p
    return float(v)


def parse_posts(data: dict, channel: str) -> list[Post]:
    out = []
    for p in _walk(data, "backstagePostRenderer", []):
        att = p.get("backstageAttachment") or {}
        images = []
        if "postMultiImageRenderer" in att:
            for im in att["postMultiImageRenderer"].get("images", []):
                th = ((im.get("backstageImageRenderer") or {}).get("image") or {}).get("thumbnails") or []
                if th:
                    images.append(original_url(th[-1]["url"]))
        elif "backstageImageRenderer" in att:
            th = (att["backstageImageRenderer"].get("image") or {}).get("thumbnails") or []
            if th:
                images.append(original_url(th[-1]["url"]))
        vid = vlen = None
        if "videoRenderer" in att:
            vr = att["videoRenderer"]
            vid = vr.get("videoId")
            vlen = _length_s(_text(vr.get("lengthText")))
        out.append(
            Post(
                post_id=p.get("postId", ""),
                channel=channel,
                channel_name=_text(p.get("authorText")),
                text=_text(p.get("contentText")),
                likes=parse_count(_text(p.get("voteCount"))),
                age_h=parse_age_h(_text(p.get("publishedTimeText"))),
                images=images,
                video_id=vid,
                video_s=vlen,
            )
        )
    return [p for p in out if p.post_id]


def fetch_posts(channel: str, client: httpx.Client | None = None) -> list[Post]:
    cl = client or httpx.Client(timeout=30, headers=HEADERS, cookies=COOKIES, follow_redirects=True)
    r = cl.get(f"https://www.youtube.com/@{channel}/posts")
    if r.status_code >= 400:
        return []
    data = initial_data(r.text)
    return parse_posts(data, channel) if data else []


def search_channels(query: str, client: httpx.Client | None = None) -> list[str]:
    """Channel handles from a YouTube channel search (no API quota)."""
    cl = client or httpx.Client(timeout=30, headers=HEADERS, cookies=COOKIES, follow_redirects=True)
    r = cl.get("https://www.youtube.com/results", params={"search_query": query, "sp": "EgIQAg=="})
    data = initial_data(r.text) if r.status_code < 400 else None
    out = []
    for ch in _walk(data or {}, "channelRenderer", []):
        url = ((ch.get("navigationEndpoint") or {}).get("browseEndpoint") or {}).get("canonicalBaseUrl") or ""
        if url.startswith("/@"):
            out.append(url[2:])
    return out
