"""Menu / pause-screen check for rendered clips (doc 15, opening-frame check).

The first second decides whether a feed keeps showing a short, so a clip that opens on a pause menu, map, weapon
wheel or loading screen (or spends much of its time there) is rejected. Detection reads the gameplay band (lower
half of the stacked layout, where the game is) with Tesseract and looks for menu vocabulary that never appears in
normal play. Cheap: ~6 frames per clip.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

MENU_WORDS = re.compile(
    r"\b(quit mission|photo studio|resume|settings|options|controls|quit game|load game|save game|"
    r"weapons?\s+items|select\s+back|loading|map legend|set waypoint|pause menu|story mode|online mode)\b",
    re.I,
)


def _frame_text(video: str, t: float, tmp: Path) -> str:
    import cv2
    import pytesseract

    png = tmp / f"f{t:.2f}.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", str(png)],
        check=False,
        timeout=60,
    )
    img = cv2.imread(str(png))
    if img is None:
        return ""
    h = img.shape[0]
    band = cv2.cvtColor(img[h // 2 :], cv2.COLOR_BGR2GRAY)  # gameplay band of the stacked layout
    band = cv2.resize(band, None, fx=0.75, fy=0.75)
    return pytesseract.image_to_string(band, config="--psm 11")


def menu_report(video: str, duration_s: float, n: int = 6) -> dict:
    """{'opening_menu': bool, 'menu_share': float, 'hits': [...]} for the rendered clip."""
    times = [0.3] + [duration_s * (i + 1) / (n + 1) for i in range(n - 1)]
    hits = []
    with tempfile.TemporaryDirectory() as d:
        for t in times:
            m = MENU_WORDS.search(_frame_text(video, t, Path(d)) or "")
            hits.append(m.group(0).lower() if m else None)
    flagged = [h for h in hits if h]
    return {"opening_menu": bool(hits[0]), "menu_share": len(flagged) / len(hits), "hits": hits}


def passes(report: dict, max_share: float = 0.34) -> tuple[bool, str]:
    if report["opening_menu"]:
        return False, f"opens on a menu/pause screen ({report['hits'][0]})"
    if report["menu_share"] > max_share:
        return False, f"menus in {report['menu_share']:.0%} of sampled frames ({', '.join(h for h in report['hits'] if h)})"
    return True, "no menu/pause screens"
