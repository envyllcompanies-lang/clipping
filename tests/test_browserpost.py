from clipping.browserpost import browser, runner


def test_browser_platforms_join_only_when_the_browser_can_post(monkeypatch):
    flags = {}
    monkeypatch.setattr(runner.db, "get_flag", lambda c, k, d=None: flags.get(k, d))
    monkeypatch.setattr(browser, "available", lambda: False)
    assert runner.active(None) == []  # no Playwright: every platform keeps its API path
    monkeypatch.setattr(browser, "available", lambda: True)
    assert runner.active(None) == list(runner.BROWSER)
    flags[runner.SIGNED_OUT] = {"facebook": "2026-12-15T00:00:00+00:00"}
    assert "facebook" not in runner.active(None)  # signed out: back to the API until `clip browser login`
    assert runner.tiktok_ready(None)


def test_kick_is_a_noop_without_playwright(monkeypatch):
    monkeypatch.setattr(browser, "available", lambda: False)
    runner.kick()
    assert runner._thread is None or not runner._thread.is_alive()
