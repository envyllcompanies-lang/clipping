"""One persistent browser profile shared by the TikTok poster and the YouTube flipper."""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path

log = logging.getLogger("clipping.browserpost")
ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "var" / "browser-profile"


class NotSignedIn(Exception):
    """The site showed its login page: the owner has to run `clip browser login` once."""


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


@contextlib.contextmanager
def session(headless: bool | None = None):
    from playwright.sync_api import sync_playwright

    if headless is None:
        headless = os.environ.get("BROWSERPOST_HEADLESS", "1") != "0"
    PROFILE.mkdir(parents=True, exist_ok=True)
    kw = dict(
        user_data_dir=str(PROFILE),
        headless=headless,
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    with sync_playwright() as p:
        try:  # the Mac's real Chrome looks like a normal browser to TikTok and Google
            ctx = p.chromium.launch_persistent_context(channel="chrome", **kw)
        except Exception as e:  # noqa: BLE001
            log.info("Chrome not found (%s); using Playwright's Chromium", e)
            ctx = p.chromium.launch_persistent_context(**kw)
        try:
            yield ctx
        finally:
            ctx.close()
