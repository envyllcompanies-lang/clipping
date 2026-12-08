"""OAuth connect flows (docs 17-20, 24, 29): authorize URL with signed state, code exchange, identity read-back,
connect check against the account slot (doc 27), then the encrypted credential store."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import secrets
import time
import urllib.parse

import httpx

from clipping.core import db, settings

log = logging.getLogger(__name__)

PROVIDERS = {
    "youtube": {
        "auth": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "client": ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"),
        "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly "
        "https://www.googleapis.com/auth/yt-analytics.readonly",
        "extra": {"access_type": "offline", "prompt": "consent"},
    },
    "facebook": {
        "auth": "https://www.facebook.com/v21.0/dialog/oauth",
        "token": "https://graph.facebook.com/v21.0/oauth/access_token",
        "client": ("META_APP_ID", "META_APP_SECRET"),
        "scope": "pages_show_list,pages_read_engagement,pages_manage_posts,publish_video,instagram_basic,instagram_content_publish,"
        "instagram_manage_insights,business_management",
        "extra": {},
    },
    "threads": {
        "auth": "https://threads.net/oauth/authorize",
        "token": "https://graph.threads.net/oauth/access_token",
        "client": ("THREADS_APP_ID", "THREADS_APP_SECRET"),  # Meta issues Threads its own app id/secret
        "scope": "threads_basic,threads_content_publish,threads_manage_insights",
        "extra": {},
    },
    "tiktok": {
        "auth": "https://www.tiktok.com/v2/auth/authorize/",
        "token": "https://open.tiktokapis.com/v2/oauth/token/",
        "client": ("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET"),
        "scope": "user.info.basic,video.publish,video.upload,video.list",
        "extra": {},
        "client_param": "client_key",
    },
    "snapchat": {
        "auth": "https://accounts.snapchat.com/login/oauth2/authorize",
        "token": "https://accounts.snapchat.com/login/oauth2/access_token",
        "client": ("SNAP_CLIENT_ID", "SNAP_CLIENT_SECRET"),
        "scope": "snapchat-profile-api",
        "extra": {},
    },
}
PROVIDERS["instagram"] = PROVIDERS[
    "facebook"
]  # Instagram professional accounts connect through Facebook login


def _key() -> bytes:
    return hashlib.sha256(
        ("oauth-state:" + (settings.env("TOKEN_ENCRYPTION_KEY") or "dev")).encode()
    ).digest()


def make_state(platform: str, account_id: int | None, user_id: int) -> str:
    body = json.dumps(
        {"p": platform, "a": account_id, "u": user_id, "t": int(time.time()), "n": secrets.token_hex(4)}
    )
    sig = hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()[:24]
    return urllib.parse.quote(f"{body}|{sig}")


def read_state(state: str) -> dict | None:
    try:
        body, sig = urllib.parse.unquote(state).rsplit("|", 1)
    except ValueError:
        return None
    if not hmac.compare_digest(hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()[:24], sig):
        return None
    d = json.loads(body)
    return d if time.time() - d["t"] < 3600 else None


def redirect_uri(base: str, platform: str) -> str:
    """The callback address registered with each platform. OAUTH_REDIRECT_<PLATFORM> wins (e.g. a Google Desktop
    client's loopback http://127.0.0.1:8765), then OAUTH_REDIRECT_TEMPLATE (e.g. https://envyforged.com/{platform}/callback),
    else the dashboard's own /api/oauth/<platform>/callback. Instagram connects through the Facebook login."""
    key = "facebook" if platform == "instagram" else platform
    override = settings.env(f"OAUTH_REDIRECT_{key.upper()}")
    if override:
        return override
    tpl = settings.env("OAUTH_REDIRECT_TEMPLATE")
    if tpl:
        return tpl.format(base=settings.env("PUBLIC_BASE", base), platform=key)
    return f"{settings.env('PUBLIC_BASE', base)}/api/oauth/{key}/callback"


def manual_link(c, platform: str, account_id: int) -> str:
    """Connect link for the copy-paste flow (no public dashboard yet): open it, approve, then paste the address the
    browser lands on (even an error page) into `clip connect finish`."""
    return authorize_url(c, platform, account_id, "", 0)


def finish_manual(c, platform: str, landed_url: str, transport=None) -> dict:
    """Exchange the code from the pasted landing address and store the token (same path as the dashboard callback)."""
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(landed_url.strip()).query))
    if "code" not in q and "error" not in q:
        return {
            "ok": False,
            "message": "That address has no ?code=... in it. Copy the full address bar after approving.",
        }
    return handle_callback(c, platform, q, "", transport)


def client_creds(platform: str) -> tuple[str | None, str | None]:
    """(client id, secret) for a platform; Threads falls back to the main Meta app keys when its own aren't set."""
    p = PROVIDERS[platform]
    cid, sec = settings.env(p["client"][0]), settings.env(p["client"][1])
    if platform == "threads" and not cid:
        cid, sec = settings.env("META_APP_ID"), settings.env("META_APP_SECRET")
    return cid, sec


def authorize_url(c, platform: str, account_id: int | None, base: str, user_id: int) -> str:
    p = PROVIDERS[platform]
    cid = client_creds(platform)[0]
    if not cid:
        return f"/accounts?missing={p['client'][0]}"
    q = {
        p.get("client_param", "client_id"): cid,
        "redirect_uri": redirect_uri(base, platform),
        "response_type": "code",
        "scope": p["scope"],
        "state": make_state(platform, account_id, user_id),
        **p["extra"],
    }
    return p["auth"] + "?" + urllib.parse.urlencode(q)


def exchange(platform: str, code: str, base: str, transport=None) -> dict:
    p = PROVIDERS[platform]
    cid, sec = client_creds(platform)
    data = {
        p.get("client_param", "client_id"): cid,
        "client_secret": sec,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri(base, platform),
    }
    r = httpx.Client(timeout=30, transport=transport).post(p["token"], data=data)
    r.raise_for_status()
    return r.json()


def long_lived(platform: str, token: dict, transport=None) -> dict:
    """Meta's code exchange gives ~1 h tokens. Swap them for long-lived ones (60 days; Facebook Page tokens derived from
    a long-lived user token never expire). Keeps the short token if the swap fails, so the connect still completes."""
    try:
        h = httpx.Client(timeout=30, transport=transport)
        cid, sec = client_creds(platform)
        if platform in ("facebook", "instagram"):
            r = h.get(
                "https://graph.facebook.com/v21.0/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": cid,
                    "client_secret": sec,
                    "fb_exchange_token": token["access_token"],
                },
            )
        elif platform == "threads":
            r = h.get(
                "https://graph.threads.net/access_token",
                params={
                    "grant_type": "th_exchange_token",
                    "client_secret": sec,
                    "access_token": token["access_token"],
                },
            )
        else:
            return token
        r.raise_for_status()
        d = r.json()
        return token | {"access_token": d["access_token"], "expires_in": d.get("expires_in", 5184000)}
    except Exception:  # noqa: BLE001 - a failed upgrade must not lose the connection
        log.warning("long-lived token swap failed for %s", platform, exc_info=True)
        return token


def identity(platform: str, token: dict, transport=None) -> dict:
    """Read the connected account's identity back (handle/name/id) for the connect check."""
    h = httpx.Client(timeout=30, transport=transport)
    at = token["access_token"]
    if platform == "youtube":
        d = h.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {at}"},
        ).json()
        it = (d.get("items") or [{}])[0]
        return {
            "id": it.get("id"),
            "handle": (it.get("snippet", {}).get("customUrl") or "").lstrip("@"),
            "name": it.get("snippet", {}).get("title"),
        }
    if platform in ("facebook", "instagram"):
        pages = (
            h.get(
                "https://graph.facebook.com/v21.0/me/accounts",
                params={
                    "access_token": at,
                    "fields": "id,name,username,access_token,instagram_business_account{id,username}",
                },
            )
            .json()
            .get("data", [])
        )
        return {"pages": pages}
    if platform == "threads":
        d = h.get(
            "https://graph.threads.net/v1.0/me", params={"access_token": at, "fields": "id,username"}
        ).json()
        return {"id": d.get("id"), "handle": d.get("username")}
    if platform == "tiktok":
        d = (
            h.get(
                "https://open.tiktokapis.com/v2/user/info/",
                params={"fields": "open_id,username,display_name"},
                headers={"Authorization": f"Bearer {at}"},
            )
            .json()
            .get("data", {})
            .get("user", {})
        )
        return {"id": d.get("open_id"), "handle": d.get("username"), "name": d.get("display_name")}
    if platform == "snapchat":
        return {"id": token.get("profile_id"), "handle": token.get("username")}
    return {}


def handle_callback(c, platform: str, query: dict, base: str, transport=None) -> dict:
    st = read_state(query.get("state", ""))
    if st and platform == "facebook" and st["p"] == "instagram":
        platform = (
            "instagram"  # Instagram connects through the Facebook login, so it returns to /facebook/callback
        )
    if not st or st["p"] != platform:
        return {
            "ok": False,
            "message": "This sign-in link expired or was tampered with. Start again from the dashboard.",
        }
    if "error" in query:
        return {
            "ok": False,
            "message": f"{platform} said: {query.get('error_description') or query['error']}",
        }
    token = long_lived(platform, exchange(platform, query["code"], base, transport), transport)
    ident = identity(platform, token, transport)
    acc_id = st["a"]
    if acc_id is None:  # self-serve user (TikTok audit flow): their own account row
        acc_id = _user_account(c, st["u"], platform)
    try:
        from clipping.accounts import provision

        found, plat_id = provision.connect_check(c, acc_id, platform, ident)
    except ImportError:
        found, plat_id = None, ident.get("id")
    if found is not None and found is not True:
        db.audit(c, "connect_rejected", f"{platform}:{acc_id}", {"found": found})
        return {"ok": False, "message": found}
    from clipping.accounts import credentials

    exp = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=int(token.get("expires_in", 3600)))
    if platform in ("facebook", "instagram") and isinstance(plat_id, dict) and plat_id.get("page_token"):
        exp = None  # Page tokens issued from a long-lived user token don't expire
    secret = {
        k: v
        for k, v in token.items()
        if k in ("access_token", "refresh_token", "token_type", "open_id", "scope")
    }
    if platform in ("facebook", "instagram") and isinstance(plat_id, dict):
        secret["access_token"] = plat_id.get("page_token") or secret["access_token"]
        plat_id = plat_id.get("id")
    credentials.store(c, acc_id, platform, "oauth", secret, exp, token.get("scope", ""))
    c.execute(
        "UPDATE account SET platform_account_id=%s, handle=COALESCE(%s, handle) WHERE id=%s",
        (plat_id, ident.get("handle"), acc_id),
    )
    return {"ok": True, "message": f"Connected {platform} account {ident.get('handle') or plat_id}."}


def _user_account(c, user_id: int, platform: str) -> int:
    ch = db.scalar(
        c,
        "INSERT INTO channel(key,language,time_zone) VALUES (%s,'en','UTC') ON CONFLICT (key) DO UPDATE SET key=EXCLUDED.key RETURNING id",
        f"user-{user_id}",
    )
    return db.scalar(
        c,
        """INSERT INTO account(channel_id,platform) VALUES (%s,%s) ON CONFLICT (channel_id,platform)
                           DO UPDATE SET platform=EXCLUDED.platform RETURNING id""",
        ch,
        platform,
    )


def refreshers(transport=None) -> dict:
    """platform -> fn(secret) -> (new_secret, expiry) for credentials.refresh_all."""

    def make(platform):
        def fn(secret: dict):
            p = PROVIDERS[platform]
            if platform in ("facebook", "instagram"):
                r = httpx.Client(timeout=30, transport=transport).get(
                    p["token"],
                    params={
                        "grant_type": "fb_exchange_token",
                        "client_id": settings.env(p["client"][0]),
                        "client_secret": settings.env(p["client"][1]),
                        "fb_exchange_token": secret["access_token"],
                    },
                )
            elif platform == "threads":
                r = httpx.Client(timeout=30, transport=transport).get(
                    "https://graph.threads.net/refresh_access_token",
                    params={"grant_type": "th_refresh_token", "access_token": secret["access_token"]},
                )
            else:
                r = httpx.Client(timeout=30, transport=transport).post(
                    p["token"],
                    data={
                        p.get("client_param", "client_id"): settings.env(p["client"][0]),
                        "client_secret": settings.env(p["client"][1]),
                        "grant_type": "refresh_token",
                        "refresh_token": secret.get("refresh_token", ""),
                    },
                )
            r.raise_for_status()
            d = r.json()
            new = dict(
                secret,
                access_token=d["access_token"],
                **({"refresh_token": d["refresh_token"]} if d.get("refresh_token") else {}),
            )
            return new, dt.datetime.now(dt.UTC) + dt.timedelta(seconds=int(d.get("expires_in", 3600)))

        return fn

    return {p: make(p) for p in PROVIDERS}
