"""Browser hand-off: lets an assistant post finished clips by hand through each platform's own website.

The platforms' upload pages need the video as a file. The browser that posts can't reach this Mac's disk, so the
clip is fetched from here by the upload page itself (CORS open on these routes) and handed to the page's file input.

Auth: the owner's current 2FA code (`?code=123456`), checked like the login form (one step either side). These routes
answer 404 without a valid code, so the public tunnel address alone reveals nothing.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from clipping.core import crypto, db
from clipping.dashboard import auth

router = APIRouter(prefix="/handoff")
PLATFORMS = ("youtube", "tiktok", "instagram", "facebook", "threads", "snapchat")
CORS = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}
SKIP = ("rejected", "pulled", "planned", "needs_rebuild", "needs_rerender", "deleted")


DDL = """CREATE TABLE IF NOT EXISTS handoff_post (
  clip_version_id int NOT NULL REFERENCES clip_version(id), platform text NOT NULL, url text,
  posted_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (clip_version_id, platform))"""


def _check(c, code: str) -> None:
    c.execute(DDL)  # also in sql/schema.sql; here so a restart without `clip db migrate` still works
    code = (code or "").strip()
    if not code.isdigit():
        raise HTTPException(404)
    for row in db.all_(
        c, "SELECT totp_secret_enc FROM app_user WHERE is_owner AND totp_secret_enc IS NOT NULL"
    ):
        if auth.verify_totp(crypto.decrypt(row["totp_secret_enc"]), code):
            return
    raise HTTPException(404)


def queue(c, limit: int = 30) -> list[dict]:
    rows = db.all_(
        c,
        f"""SELECT cv.id, cv.duration_s, cv.path, cv.created_at, cl.packaging->'fields' AS fields,
                  COALESCE((SELECT jsonb_agg(h.platform) FROM handoff_post h WHERE h.clip_version_id=cv.id),
                           '[]'::jsonb) AS done
             FROM clip_version cv JOIN clip cl ON cl.id=cv.clip_id
            WHERE cv.path IS NOT NULL AND cv.status NOT IN ({",".join("%s" for _ in SKIP)})
            ORDER BY cv.id DESC LIMIT %s""",
        *SKIP,
        limit,
    )
    out = []
    for r in rows:
        if not Path(r["path"]).exists():
            continue
        done = set(r["done"] or [])
        out.append(
            {
                "id": r["id"],
                "duration_s": r["duration_s"],
                "created_at": str(r["created_at"]),
                "fields": r["fields"] or {},
                "todo": [p for p in PLATFORMS if p not in done],
                "done": sorted(done),
            }
        )
    return out


def register(app, conn_dep) -> None:
    from fastapi import Depends

    @router.get("/queue")
    def handoff_queue(code: str = "", c=Depends(conn_dep)):
        _check(c, code)
        return JSONResponse({"clips": queue(c)}, headers=CORS)

    @router.get("/clip/{cv_id}.mp4")
    def handoff_clip(cv_id: int, code: str = "", c=Depends(conn_dep)):
        _check(c, code)
        p = db.scalar(c, "SELECT path FROM clip_version WHERE id=%s", cv_id)
        if not p or not Path(p).exists():
            raise HTTPException(404)
        return FileResponse(p, media_type="video/mp4", headers=CORS, filename=f"clip-{cv_id}.mp4")

    @router.post("/done")
    def handoff_done(cv_id: int, platform: str, code: str = "", url: str = "", c=Depends(conn_dep)):
        _check(c, code)
        if platform not in PLATFORMS:
            raise HTTPException(400, "unknown platform")
        c.execute(
            """INSERT INTO handoff_post(clip_version_id, platform, url) VALUES (%s,%s,%s)
               ON CONFLICT (clip_version_id, platform) DO UPDATE SET url=EXCLUDED.url, posted_at=now()""",
            (cv_id, platform, url or None),
        )
        return JSONResponse({"ok": True}, headers=CORS)

    app.include_router(router)
