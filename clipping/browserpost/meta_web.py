"""Post a Short to Facebook (Envygta Page), Instagram and Threads through their normal websites, as a person would.

Posted this way, nothing says "via GTACLIPPER" (owner 2026-12-15: app-made posts were getting little reach), and
Instagram and Threads need no API connection or Page link. Selectors favour visible text and ARIA labels.
"""

from __future__ import annotations

import re
import time

from clipping.browserpost.browser import NotSignedIn

FB_PAGE_ID = "1377690768770733"  # Envygta
LOGIN = re.compile(r"/login|accounts/login|checkpoint", re.I)


def _attach(page, path: str, opener, scope=None) -> None:
    """Attach the file: an <input type=file> already on the page (or in scope) if there is one, else through the
    file chooser the opener button raises."""
    inp = (scope or page).locator("input[type=file]")
    if inp.count():
        inp.first.set_input_files(path, timeout=30_000)
        return
    with page.expect_file_chooser(timeout=30_000) as fc:
        opener.click()
    fc.value.set_files(path)


def _type(page, box, text: str) -> None:
    box.click()
    page.keyboard.insert_text(text)
    page.wait_for_timeout(600)
    page.keyboard.press("Escape")  # close any hashtag / mention suggestions


def _click_until(page, names: list[str], final: str, timeout_s: int = 600) -> None:
    """Click through Next-style steps until the final button (Share / Post) is enabled, then click it."""
    end = time.time() + timeout_s
    while time.time() < end:
        fin = page.get_by_role("button", name=final, exact=True).filter(visible=True)
        if fin.count() and fin.first.is_enabled() and fin.first.get_attribute("aria-disabled") != "true":
            fin.first.click()
            return
        for n in names:
            b = page.get_by_role("button", name=n, exact=True).filter(visible=True)
            if b.count() and b.first.is_enabled() and b.first.get_attribute("aria-disabled") != "true":
                b.first.click()
                break
        page.wait_for_timeout(2500)
    raise TimeoutError(f"never reached an enabled {final!r} button")


def _confirm(page, pattern: str, timeout_s: int = 300) -> None:
    done = page.get_by_text(re.compile(pattern, re.I))
    end = time.time() + timeout_s
    while time.time() < end:
        if done.count() and done.first.is_visible():
            return
        page.wait_for_timeout(2000)
    raise TimeoutError("the site did not confirm the post")


def facebook(ctx, path: str, caption: str) -> None:
    page = ctx.new_page()
    try:
        page.goto(
            f"https://business.facebook.com/latest/reels_composer/?asset_id={FB_PAGE_ID}", timeout=60_000
        )
        page.wait_for_timeout(4000)
        if LOGIN.search(page.url):
            raise NotSignedIn("facebook")
        _attach(page, path, page.get_by_role("button", name="Add Video").first)
        box = page.locator("[contenteditable=true][aria-label*='dialogue box'], [contenteditable=true]").first
        box.wait_for(timeout=60_000)
        _type(page, box, caption[:2000])
        _click_until(page, ["Next"], "Share")
        _confirm(page, r"(reel (was|has been) (shared|published)|published|scheduled|Your reel is)")
        page.wait_for_timeout(3000)
    finally:
        page.close()


def instagram(ctx, path: str, caption: str) -> None:
    page = ctx.new_page()
    try:
        page.goto("https://www.instagram.com/", timeout=60_000)
        page.wait_for_timeout(4000)
        if LOGIN.search(page.url):
            raise NotSignedIn("instagram")
        for txt in ("Not now", "Not Now"):  # notification / save-login prompts
            b = page.get_by_role("button", name=txt)
            if b.count():
                b.first.click()
        page.locator("svg[aria-label='New post']").first.click()
        page.wait_for_timeout(1500)
        post = page.get_by_text("Post", exact=True).filter(visible=True)  # newer menu: Post / Live / Ad
        if post.count():
            post.first.click()
        _attach(page, path, page.get_by_role("button", name="Select from computer").first)
        ok = page.get_by_role("button", name="OK")  # "Video posts are now shared as reels"
        try:
            ok.first.click(timeout=8000)
        except Exception:  # noqa: BLE001
            pass
        for _ in range(2):  # crop, then edit
            page.get_by_role("button", name="Next").filter(visible=True).first.click(timeout=120_000)
            page.wait_for_timeout(2000)
        box = page.locator("[contenteditable=true][aria-label*='caption']").first
        box.wait_for(timeout=60_000)
        _type(page, box, caption[:2200])
        page.get_by_role("button", name="Share", exact=True).filter(visible=True).first.click()
        _confirm(page, r"(has been shared|post shared|reel shared)", 600)
    finally:
        page.close()


def threads(ctx, path: str, caption: str) -> None:
    page = ctx.new_page()
    try:
        page.goto("https://www.threads.com/", timeout=60_000)
        page.wait_for_timeout(4000)
        if LOGIN.search(page.url) or page.get_by_role("link", name=re.compile("^Log in$", re.I)).count():
            raise NotSignedIn("threads")
        page.get_by_role("button", name=re.compile(r"^(Create|What's new\?)", re.I)).first.click()
        page.wait_for_timeout(1500)
        dialog = page.get_by_role("dialog").last
        box = dialog.locator("[contenteditable=true]").first
        box.wait_for(timeout=30_000)
        _type(page, box, caption[:500])
        _attach(page, path, dialog.get_by_role("button", name=re.compile("attach media", re.I)).first, dialog)
        end = time.time() + 600
        btn = dialog.get_by_role("button", name="Post", exact=True)
        while time.time() < end:  # Post enables once the video has uploaded
            if btn.count() and btn.first.is_enabled() and btn.first.get_attribute("aria-disabled") != "true":
                break
            page.wait_for_timeout(2500)
        btn.first.click()
        _confirm(page, r"^(Posted|View)$", 300)
    finally:
        page.close()
