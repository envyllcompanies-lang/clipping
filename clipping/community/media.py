"""Community media: download originals, keep only slides that show the game, make platform copies only when a
platform can't take the original (Instagram: JPEG, 4:5-1.91:1). Originals are never re-encoded."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import httpx
import numpy as np

from clipping.community.source import COOKIES, HEADERS

# Share of a 128x128 thumbnail whose 3x3 neighbourhood is flat (luma std < 3). Measured 2026-12-08 on Bandit Gorilla
# Gaming carousels: game screenshots (with title text and map insets) 19-43 %, text-only cards and the channel's
# mascot end cards 52-61 %.
FLAT_MAX = 0.48
PROMO = re.compile(
    r"\bsubscribe\b|\bfollow (us|me|for)\b|link in bio|\bmerch\b|\bdiscord\b|\bpatreon\b|tik\s*tok|instagram|"
    r"giveaway|\bsponsor",
    re.I,
)


def flat_share(img_bgr: np.ndarray) -> float:
    import cv2

    g = cv2.cvtColor(cv2.resize(img_bgr, (128, 128), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    g = g.astype(np.float32)
    m = cv2.blur(g, (3, 3), borderType=cv2.BORDER_REFLECT)
    m2 = cv2.blur(g * g, (3, 3), borderType=cv2.BORDER_REFLECT)
    sd = np.sqrt(np.maximum(m2 - m * m, 0))[1:-1, 1:-1]
    return float((sd < 3).mean())


def center_text(img_bgr: np.ndarray) -> str:
    try:
        import cv2
        import pytesseract
    except ImportError:
        return ""
    h, w = img_bgr.shape[:2]
    band = cv2.cvtColor(img_bgr[h // 4 : 3 * h // 4, w // 5 : 4 * w // 5], cv2.COLOR_BGR2GRAY)
    try:
        return pytesseract.image_to_string(band, config="--psm 11")
    except Exception:  # noqa: BLE001 - OCR missing or failed: treat as no text
        return ""


def slide_verdict(img_bgr: np.ndarray) -> str | None:
    """None if the slide shows the game; otherwise why it's dropped."""
    from clipping.gate.screens import WATERMARK_WORDS

    fs = flat_share(img_bgr)
    if fs > FLAT_MAX:
        return f"not game footage (flat {fs:.0%})"
    txt = center_text(img_bgr)
    m = WATERMARK_WORDS.search(txt) or PROMO.search(txt)
    if m:
        return f"mark/promo in the middle: {m.group(0)!r}"
    return None


def download(url: str, dst_stem: Path, client: httpx.Client | None = None) -> Path | None:
    cl = client or httpx.Client(timeout=60, headers=HEADERS, cookies=COOKIES, follow_redirects=True)
    r = cl.get(url, headers={"Accept": "image/jpeg,image/png,image/*;q=0.8"})
    if r.status_code >= 400 or not r.content:
        return None
    ct = r.headers.get("content-type", "")
    ext = ".png" if "png" in ct else ".webp" if "webp" in ct else ".jpg"
    p = dst_stem.with_suffix(ext)
    p.write_bytes(r.content)
    return p


def read(path: Path) -> np.ndarray | None:
    import cv2

    return cv2.imread(str(path), cv2.IMREAD_COLOR)


def instagram_copy(path: Path) -> Path:
    """Instagram takes JPEG between 4:5 and 1.91:1. Return the original when it already fits; otherwise pad (never
    crop) onto a black canvas and save JPEG at quality 95."""
    import cv2

    img = read(path)
    h, w = img.shape[:2]
    ratio = w / h
    if path.suffix.lower() in (".jpg", ".jpeg") and 0.8 <= ratio <= 1.91:
        return path
    if ratio < 0.8:  # too tall: pad the sides to 4:5
        nw = int(round(h * 0.8))
        pad = (nw - w) // 2
        img = cv2.copyMakeBorder(img, 0, 0, pad, nw - w - pad, cv2.BORDER_CONSTANT, value=(0, 0, 0))
    elif ratio > 1.91:  # too wide: pad top and bottom
        nh = int(round(w / 1.91))
        pad = (nh - h) // 2
        img = cv2.copyMakeBorder(img, pad, nh - h - pad, 0, 0, cv2.BORDER_CONSTANT, value=(0, 0, 0))
    out = path.with_name(path.stem + "_ig.jpg")
    cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return out


def download_video(video_id: str, dst_stem: Path, ytdlp: list[str]) -> Path | None:
    """Best H.264/AAC MP4 as uploaded (stream copy, no re-encode), up to 1080p on the short side."""
    out = dst_stem.with_suffix(".mp4")
    r = subprocess.run(
        [
            *ytdlp,
            "-f",
            "bv*[vcodec^=avc1][height<=1920][width<=1920]+ba[acodec^=mp4a]/b[ext=mp4][vcodec^=avc1]",
            "--merge-output-format",
            "mp4",
            "-o",
            str(out),
            "--no-playlist",
            f"https://www.youtube.com/watch?v={video_id}",
        ],
        capture_output=True,
        timeout=600,
    )
    return out if r.returncode == 0 and out.exists() else None
