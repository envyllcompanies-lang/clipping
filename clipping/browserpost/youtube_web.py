"""Upload a Short through YouTube Studio's normal upload dialog, set straight to Public (owner 2026-12-16).

Unlike the Data API from the unverified Google project, this needs no OAuth token (so no weekly re-login) and
the video is Public at once, so nothing has to be flipped afterwards.
"""

from __future__ import annotations

import os
import re
import time

from clipping.browserpost.browser import NotSignedIn

CHANNEL = os.environ.get("YOUTUBE_CHANNEL_ID", "UC8YbywQgDlilnPMRjWmfdOg")  # EnvyGTA


class DailyLimit(Exception):
    """YouTube's daily upload limit for the channel: pause YouTube for a day."""


def _title(caption: str) -> str:
    line = (caption or "").split("\n")[0].strip() or "GTA 6"
    line = line if len(line) <= 90 else line[:90].rsplit(" ", 1)[0]
    return f"{line} #Shorts"[:100]


def _fill(page, sel: str, text: str) -> None:
    box = page.locator(sel).first
    box.wait_for(timeout=120_000)
    box.click()
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.press("Backspace")
    page.keyboard.insert_text(text)


def upload(ctx, path: str, caption: str) -> None:
    page = ctx.new_page()
    try:
        page.goto(f"https://studio.youtube.com/channel/{CHANNEL}/videos/upload?d=ud", timeout=60_000)
        page.wait_for_timeout(4000)
        if "accounts.google.com" in page.url:
            raise NotSignedIn("youtube")
        page.locator("input[type=file][name=Filedata]").first.set_input_files(path, timeout=60_000)
        page.wait_for_timeout(3000)
        if page.get_by_text(re.compile("daily upload limit", re.I)).count():
            raise DailyLimit("YouTube daily upload limit reached")
        _fill(page, "#title-textarea #textbox", _title(caption))
        _fill(page, "#description-textarea #textbox", (caption or "")[:4900])
        page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first.click()
        for _ in range(3):  # Details -> Video elements -> Checks -> Visibility
            page.locator("#next-button").first.click()
            page.wait_for_timeout(1500)
        page.locator("tp-yt-paper-radio-button[name='PUBLIC']").first.click()
        done = page.locator("#done-button").first
        end = time.time() + 900
        while time.time() < end:  # Publish enables once the upload has finished
            if done.is_visible() and done.get_attribute("aria-disabled") != "true":
                break
            if page.get_by_text(re.compile("daily upload limit", re.I)).count():
                raise DailyLimit("YouTube daily upload limit reached")
            page.wait_for_timeout(3000)
        else:
            raise TimeoutError("YouTube upload did not finish")
        done.click()
        ok = page.get_by_text(re.compile(r"(Video|Short) published", re.I))
        end = time.time() + 180
        while time.time() < end:
            if ok.count() and ok.first.is_visible():
                return
            page.wait_for_timeout(2000)
        raise TimeoutError("YouTube did not confirm the upload")
    finally:
        page.close()
