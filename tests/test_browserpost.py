from clipping.browserpost import browser, runner


def test_tiktok_joins_rotation_only_when_browser_can_post(monkeypatch):
    flags = {}
    monkeypatch.setattr(runner.db, "get_flag", lambda c, k, d=None: flags.get(k, d))
    monkeypatch.setattr(browser, "available", lambda: False)
    assert not runner.tiktok_ready(None)
    monkeypatch.setattr(browser, "available", lambda: True)
    assert runner.tiktok_ready(None)
    flags[runner.SIGNED_OUT] = {"tiktok": "2026-12-15T00:00:00+00:00"}
    assert not runner.tiktok_ready(None)


def test_kick_is_a_noop_without_playwright(monkeypatch):
    monkeypatch.setattr(browser, "available", lambda: False)
    runner.kick()
    assert runner._thread is None or not runner._thread.is_alive()
