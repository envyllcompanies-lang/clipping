"""Community media: download originals, keep only slides that show the game, make platform copies only when a
platform can't take the original (Instagram: JPEG, 4:5-1.91:1). Originals are never re-encoded."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import httpx
import numpy as np

from clipping.community.source import COOKIES, HEADERS

# Share of the slide that is picture rather than flat card or lettering: 16x16 blocks of a 256x256 copy whose
# luma varies (std > 5) with mostly mid-tones (> 45 % of pixels away from the block's extremes; lettering is two-tone).
# Measured 2026-12-08 on Bandit Gorilla Gaming carousels: full screenshots 33-63 %, cards with small outfit
# screenshots 14-20 %, text-only cards 7-11 %. End cards (mascot + "which one did you get first?") are dropped by
# their question, or when they're the last slide and under END_CARD_MAX.
PHOTO_MIN = 0.12
END_CARD_MAX = 0.20
CTA = re.compile(
    r"\b(which|how many|what|did|do|would|have)\b[^?]{0,60}\byou\b[^?]{0,40}\?|comment|let (me|us) know|"
    r"\bfollow (us|me|for)\b|\bsubscribe\b|tag a friend",
    re.I,
)
PROMO = re.compile(
    r"\bsubscribe\b|\bfollow (us|me|for)\b|link in bio|\bmerch\b|\bdiscord\b|\bpatreon\b|tik\s*tok|instagram|"
    r"giveaway|\bsponsor",
    re.I,
)


def photo_share(img_bgr: np.ndarray) -> float:
    import cv2

    g = cv2.cvtColor(cv2.resize(img_bgr, (256, 256), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    b = g.astype(np.float32).reshape(16, 16, 16, 16).swapaxes(1, 2).reshape(256, 256)  # 256 blocks x 256 px
    mn, mx = b.min(1, keepdims=True), b.max(1, keepdims=True)
    rg = mx - mn
    mid = ((b > mn + 0.2 * rg) & (b < mx - 0.2 * rg)).mean(1)
    photo = (b.std(1) > 5) & (rg[:, 0] > 10) & (mid > 0.45)
    return float(photo.mean())


def full_text(img_bgr: np.ndarray) -> str:
    try:
        import cv2
        import pytesseract
    except ImportError:
        return ""
    try:
        return pytesseract.image_to_string(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY), config="--psm 11")
    except Exception:  # noqa: BLE001
        return ""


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


def slide_verdict(img_bgr: np.ndarray, last: bool = False) -> str | None:
    """None if the slide shows the game (screenshots, map, outfits, even inside a card); otherwise why it's dropped."""
    from clipping.gate.screens import WATERMARK_WORDS

    ps = photo_share(img_bgr)
    if ps < PHOTO_MIN:
        return f"no game picture ({ps:.0%} picture)"
    words = " ".join(full_text(img_bgr).split())
    if CTA.search(words):
        return f"end card / call to action: {CTA.search(words).group(0)[:40]!r}"
    if last and ps < END_CARD_MAX and "?" in words:
        return f"end card ({ps:.0%} picture)"
    m = WATERMARK_WORDS.search(center_text(img_bgr)) or PROMO.search(words)
    if m and not m.group(0).startswith("@"):  # OCR turns busy screenshots into fake '@handles'
        return f"mark/promo: {m.group(0)!r}"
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
