"""Set one of our YouTube videos to Public in YouTube Studio (uploads from an unverified API project land Private)."""

from __future__ import annotations

from clipping.browserpost.browser import NotSignedIn


def flip(ctx, video_id: str) -> str:
    """'public' when changed, 'already' when it was public already."""
    page = ctx.new_page()
    try:
        page.goto(
            f"https://studio.youtube.com/video/{video_id}/edit", wait_until="domcontentloaded", timeout=60_000
        )
        if "accounts.google.com" in page.url:
            raise NotSignedIn("YouTube")
        vis = page.locator("ytcp-video-metadata-visibility")
        vis.wait_for(timeout=60_000)
        if "Public" in vis.inner_text():
            return "already"
        page.get_by_label("Edit video visibility status").click()
        page.locator("tp-yt-paper-radio-button[name='PUBLIC']").click()
        page.locator("ytcp-button#save-button:visible").click()  # the dialog's "Done"
        page.wait_for_timeout(800)  # Save only takes the change once the dialog has closed
        with page.expect_response(lambda r: "metadata_update" in r.url, timeout=30_000) as resp:
            page.locator("ytcp-button#save:not([disabled])").click()
        if "UPDATE_SUCCESS" not in resp.value.text():
            raise RuntimeError("YouTube did not accept the change")
        return "public"
    finally:
        page.close()
