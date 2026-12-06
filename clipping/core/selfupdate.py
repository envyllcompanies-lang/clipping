"""Relaunch on new code: the daemons restart themselves when the code on disk changes.

Nothing is downloaded automatically; code reaches the Mac only when the owner (or an assistant through folder access
the owner approved) puts it there, e.g. the installer or a copied fix. Then nobody has to type in Terminal or restart:

* `changed()`: true once the code or settings on disk differ from what this process started with. The worker loop
  exits between jobs and the dashboard exits from a watcher thread; launchd (KeepAlive) starts them again on the new
  code within seconds. Workers are idempotent and restartable (CLAUDE.md), so a relaunch loses nothing.

Off unless CLIPPING_SELF_UPDATE=1 (the Mac installer sets it); never on in tests or on dev machines.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from clipping.core import settings  # noqa: F401  (loads .env, where the installer sets CLIPPING_SELF_UPDATE)

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
WATCH = ("clipping", "sql", "config")
SKIP = ("config/games",)  # the system writes resolved ids and HUD profiles here itself


def enabled() -> bool:
    return os.environ.get("CLIPPING_SELF_UPDATE") == "1"


def fingerprint(root: Path | None = None) -> float:
    root = root or ROOT
    newest = 0.0
    for top in WATCH:
        for p in (root / top).rglob("*"):
            rel = p.relative_to(root).as_posix()
            if p.suffix in (".py", ".yaml", ".yml", ".sql") and not rel.startswith(SKIP):
                try:
                    newest = max(newest, p.stat().st_mtime)
                except OSError:
                    pass
    return newest


_START = fingerprint() if enabled() else 0.0


def changed(settle_s: float = 5.0) -> bool:
    """Code on disk is newer than this process, and has stopped changing for settle_s (no half-written updates)."""
    if not enabled():
        return False
    fp = fingerprint()
    return fp > _START and time.time() - fp >= settle_s


def watch_and_exit(every_s: float = 15.0) -> None:
    """For long-running servers (the dashboard): exit when the code changes; launchd starts the new code."""
    if not enabled():
        return

    def run() -> None:
        while True:
            time.sleep(every_s)
            if changed():
                log.warning("code changed on disk; exiting so launchd relaunches the new version")
                os._exit(0)

    threading.Thread(target=run, name="selfupdate-watch", daemon=True).start()
