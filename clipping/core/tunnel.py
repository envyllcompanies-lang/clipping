"""Keep the public address that Instagram and Threads fetch videos from alive.

A Cloudflare quick tunnel can be dropped on Cloudflare's side ("Tunnel not found"); cloudflared then retries the dead
tunnel forever and every Meta container fails (IG error 2207077, Threads "UNKNOWN") because the video URL is
unreachable. The watcher stops that cloudflared; launchd restarts scripts/mac-tunnel.sh, which gets a new address and
writes it to var/public_url (PUBLIC_BASE=auto follows it)."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time

from clipping.core import settings

LOG = settings.ROOT / "var" / "logs" / "tunnel.log"
QUICK_PATTERN = "cloudflared tunnel --no-autoupdate --url"
log = logging.getLogger("clipping.tunnel")
_state = {"checked": 0.0, "ok": False, "fails": 0, "killed": 0.0}


def quick_tunnel() -> bool:
    return os.environ.get("PUBLIC_BASE") == "auto"


def healthy(max_age_s: float = 60) -> bool:
    """GET {public}/healthz through the tunnel, cached for a minute."""
    if not quick_tunnel():
        return True
    if time.time() - _state["checked"] < max_age_s:
        return _state["ok"]
    import httpx

    base = settings.env("PUBLIC_BASE")
    ok = False
    if base:
        try:
            code = httpx.get(f"{base}/healthz", timeout=10).status_code
            ok = code < 500
            if not ok:
                log.warning("tunnel health %s -> HTTP %s", base, code)
        except Exception as e:  # noqa: BLE001
            log.warning("tunnel health %s failed: %r", base, e)
            ok = False
    _state.update(checked=time.time(), ok=ok, fails=0 if ok else _state["fails"] + 1)
    return ok


def log_says_dead(text: str) -> bool:
    """The last tunnel event in the log is a 'Tunnel not found' rather than a registered connection."""
    dead = [m.start() for m in re.finditer(r"Tunnel not found", text)]
    alive = [m.start() for m in re.finditer(r"Registered tunnel connection|public address:", text)]
    return bool(dead) and (not alive or dead[-1] > alive[-1])


def heal() -> str:
    """Restart a dead quick tunnel (at most every 5 minutes). Returns what it did."""
    if not quick_tunnel():
        return "named tunnel"
    try:
        with LOG.open("rb") as f:
            f.seek(max(0, LOG.stat().st_size - 8000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        tail = ""
    ok = healthy()
    if ok:
        return "ok"
    if not (log_says_dead(tail) or _state["fails"] >= 3):
        return "waiting"
    if time.time() - _state["killed"] < 300:
        return "restarting"
    subprocess.run(["pkill", "-f", QUICK_PATTERN], check=False)
    _state.update(killed=time.time(), checked=0.0, fails=0)
    return "restarted"
