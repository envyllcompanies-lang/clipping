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


EXPLICIT_WORDS = re.compile(
    r"\b(nude|naked|nudity|strip ?club|stripper|strip(?:ping|s)? (?:show|tease)|lap ?dance|boobs?|tits|"
    r"topless|porn|sex scene|nsfw|onlyfans|shower scene)\b",
    re.I,
)


NUDENET = (
    Path(__file__).resolve().parents[2] / "assets" / "models" / "nudenet_320n.onnx"
)  # AGPL weights, local only
EXPOSED = {2: "buttocks", 3: "female breast", 4: "female genitalia", 6: "anus", 14: "male genitalia"}


def _nudenet():
    import onnxruntime as ort

    return ort.InferenceSession(str(NUDENET), providers=["CPUExecutionProvider"])


def exposed_score(sess, img) -> tuple[float, str | None]:
    """Highest exposed-body-part confidence in one BGR frame (NudeNet YOLOv8 head: 4 box + 18 class rows)."""
    import cv2

    h, w = img.shape[:2]
    m = max(h, w)
    sq = cv2.copyMakeBorder(img, 0, m - h, 0, m - w, cv2.BORDER_CONSTANT)
    blob = cv2.dnn.blobFromImage(sq, 1 / 255.0, (320, 320), swapRB=True, crop=False)
    out = sess.run(None, {sess.get_inputs()[0].name: blob})[0][0]  # (22, N)
    cls = out[4:]
    best, label = 0.0, None
    for k, name in EXPOSED.items():
        v = float(cls[k].max())
        if v > best:
            best, label = v, name
    return best, label


def _frame(video: str, t: float, tmp: Path):
    import cv2

    png = tmp / f"f{t:.2f}.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", str(png)],
        check=False,
        timeout=60,
    )
    img = cv2.imread(str(png))
    return None if img is None else img[img.shape[0] // 2 :]  # gameplay band of the stacked layout


def explicit_report(video: str, duration_s: float, text: str = "", n: int = 8) -> dict:
    """Explicit words in title/speech + NudeNet exposed-part scores on sampled full frames."""
    import cv2

    words = EXPLICIT_WORDS.findall(text or "")
    scores = []
    if NUDENET.exists():
        sess = _nudenet()
        with tempfile.TemporaryDirectory() as d:
            for i in range(n):
                t = duration_s * (i + 0.5) / n
                png = Path(d) / f"n{i}.png"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-y",
                        "-ss",
                        f"{t:.2f}",
                        "-i",
                        video,
                        "-frames:v",
                        "1",
                        str(png),
                    ],
                    check=False,
                    timeout=60,
                )
                img = cv2.imread(str(png))
                if img is not None:
                    sc, lab = exposed_score(sess, img)
                    scores.append((round(sc, 3), lab))
    return {"words": sorted({w.lower() for w in words}), "nudity": scores, "model": NUDENET.exists()}


def explicit_passes(report: dict, thresh: float = 0.45, frames_over: int = 1) -> tuple[bool, str]:
    if report["words"]:
        return False, f"explicit words in title/speech: {', '.join(report['words'])}"
    hits = [(s, lab) for s, lab in report.get("nudity", []) if s >= thresh]
    if len(hits) >= frames_over:
        s, lab = max(hits)
        return False, f"nudity detected ({lab}, {s:.0%}) in {len(hits)} sampled frame(s)"
    return True, "no explicit content" + (
        "" if report.get("model") else " (word check only; nudity model missing)"
    )


def _frame_text(video: str, t: float, tmp: Path, full: bool = False, center: bool = False) -> str:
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
    h, w = img.shape[:2]
    if center:  # middle of the picture: 20-80 % across, 25-75 % down
        img = img[h // 4 : 3 * h // 4, w // 5 : 4 * w // 5]
    band = cv2.cvtColor(img if (full or center) else img[h // 2 :], cv2.COLOR_BGR2GRAY)  # default: gameplay band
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


WATERMARK_WORDS = re.compile(
    r"tik\s*tok|instagram|reels|youtube|capcut|snapchat|@\s?[a-z0-9_.]{3,}|\bfollow\b|\bsubscribe\b", re.I
)


def watermark_hits(video: str, duration_s: float, n: int = 4) -> list[str]:
    """A big watermark across the middle of the picture (owner 2026-12-08: small corner @handles are fine; a mark in
    the middle of the gameplay is not). OCR on the central region of n frames."""
    times = [duration_s * (i + 1) / (n + 1) for i in range(n)]
    hits = []
    with tempfile.TemporaryDirectory() as d:
        for t in times:
            m = WATERMARK_WORDS.search(_frame_text(video, t, Path(d), center=True) or "")
            if m:
                hits.append(m.group(0))
    return hits


def passes(report: dict, max_share: float = 0.34) -> tuple[bool, str]:
    if report["opening_menu"]:
        return False, f"opens on a menu/pause screen ({report['hits'][0]})"
    if report["menu_share"] > max_share:
        return (
            False,
            f"menus in {report['menu_share']:.0%} of sampled frames ({', '.join(h for h in report['hits'] if h)})",
        )
    return True, "no menu/pause screens"


def _overlap(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    return ix * iy / max(1, bw * bh)


def framing_checklist(cp: dict, hook_text: str) -> list[str]:
    """Owner checklist on the saved crop plan: streamer centered in the top panel, no second copy of the facecam
    inside the gameplay crop, and a strong middle headline. Returns the failures (empty = pass)."""
    from clipping.packaging.write import headline_issues

    fails = []
    src = cp.get("source") or {}
    cam = src.get("facecam")
    game = next((p for p in cp.get("panels", []) if p["name"] == "game"), None)
    if cam and game and cp.get("layout") in ("stacked", "small_cam"):
        kfs = game.get("keyframes") or []
        dup = sum(1 for k in kfs if _overlap(k["box"], cam) > 0.25)
        if kfs and dup / len(kfs) > 0.1:
            fails.append(f"double camera: facecam inside the gameplay crop in {dup / len(kfs):.0%} of frames")
    if cp.get("layout") == "full" and cam and game:
        kfs = game.get("keyframes") or []
        if kfs and sum(1 for k in kfs if _overlap(k["box"], cam) > 0.5) / len(kfs) > 0.5:
            fails.append("facecam left inside a full-screen crop (should be stacked)")
    fd = cp.get("face_dst")
    if cp.get("layout") == "stacked" and fd:
        cx = (fd[0] + fd[2] / 2) / cp["canvas"][0]
        if not 0.3 <= cx <= 0.7:
            fails.append(f"streamer off-center in the top panel (face at {cx:.0%} across)")
    fails += [f"headline: {x}" for x in headline_issues(hook_text)]
    return fails


def output_shape_issues(meta: dict, canvas: tuple[int, int]) -> list[str]:
    """ffprobe result of the finished MP4: right size, square pixels (no anamorphic stretch on playback)."""
    v = next((s for s in meta.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v:
        return ["no video stream"]
    out = []
    if (v.get("width"), v.get("height")) != tuple(canvas):
        out.append(f"output {v.get('width')}x{v.get('height')}, expected {canvas[0]}x{canvas[1]}")
    sar = v.get("sample_aspect_ratio", "1:1")
    if sar not in ("1:1", "0:1", "N/A"):
        out.append(f"non-square pixels (SAR {sar})")
    return out
