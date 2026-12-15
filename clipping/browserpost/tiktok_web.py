"""Upload one video through TikTok Studio's web uploader, as a person would. Posts go up Public."""

from __future__ import annotations

import re
import time

from clipping.browserpost.browser import NotSignedIn

UPLOAD = "https://www.tiktok.com/tiktokstudio/upload"


def upload(ctx, path: str, caption: str, timeout_s: int = 600) -> None:
    page = ctx.new_page()
    try:
        page.goto(UPLOAD, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3000)
        if "/login" in page.url:
            raise NotSignedIn("TikTok")
        page.locator("input[type=file]").first.set_input_files(path, timeout=60_000)
        editor = page.locator("div[contenteditable='true']").first
        editor.wait_for(timeout=180_000)
        editor.click()
        page.keyboard.press("ControlOrMeta+A")
        page.keyboard.press("Backspace")
        page.keyboard.insert_text(caption[:2000])
        page.wait_for_timeout(800)
        page.keyboard.press("Escape")  # close any hashtag suggestion list
        post = (
            page.locator("button[data-e2e='post_video_button']")
            .or_(page.get_by_role("button", name="Post", exact=True))
            .first
        )
        end = time.time() + timeout_s
        while time.time() < end:  # the Post button stays disabled until the upload has finished
            if post.is_visible() and post.is_enabled() and post.get_attribute("aria-disabled") != "true":
                break
            page.wait_for_timeout(2000)
        else:
            raise TimeoutError("TikTok upload did not finish")
        post.click()
        try:  # a content-check or "post now?" confirmation sometimes follows
            page.get_by_role("button", name=re.compile(r"^Post now$", re.I)).click(timeout=6000)
        except Exception:  # noqa: BLE001
            pass
        done = page.get_by_text(
            re.compile(r"(video has been uploaded|Manage your posts|uploaded successfully)", re.I)
        )
        end = time.time() + 180
        while time.time() < end:
            if "tiktokstudio/content" in page.url or done.first.is_visible():
                return
            page.wait_for_timeout(2000)
        raise TimeoutError("TikTok did not confirm the post")
    finally:
        page.close()
