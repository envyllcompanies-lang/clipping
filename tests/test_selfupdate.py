import os
import time


def test_changed_after_settling(tmp_path, monkeypatch):
    from clipping.core import selfupdate

    (tmp_path / "clipping").mkdir()
    f = tmp_path / "clipping" / "a.py"
    f.write_text("x = 1\n")
    monkeypatch.setenv("CLIPPING_SELF_UPDATE", "1")
    monkeypatch.setattr(selfupdate, "ROOT", tmp_path)
    monkeypatch.setattr(selfupdate, "WATCH", ("clipping",))
    start = time.time() - 100
    os.utime(f, (start, start))
    monkeypatch.setattr(selfupdate, "_START", start)
    assert selfupdate.changed() is False
    new = time.time() - 30
    os.utime(f, (new, new))
    monkeypatch.setattr(selfupdate, "fingerprint", lambda root=tmp_path: new)
    assert selfupdate.changed() is True


def test_games_config_and_disabled_flag_are_ignored(tmp_path, monkeypatch):
    from clipping.core import selfupdate

    (tmp_path / "clipping").mkdir()
    (tmp_path / "config" / "games").mkdir(parents=True)
    (tmp_path / "clipping" / "a.py").write_text("x = 1\n")
    base = selfupdate.fingerprint(tmp_path)
    time.sleep(0.01)
    (tmp_path / "config" / "games" / "gta6.yaml").write_text("twitch_id: '1'\n")
    assert selfupdate.fingerprint(tmp_path) == base  # the system's own cache writes never trigger a relaunch
    (tmp_path / "config" / "settings.yaml").write_text("a: 1\n")
    assert selfupdate.fingerprint(tmp_path) > base
    monkeypatch.delenv("CLIPPING_SELF_UPDATE", raising=False)
    assert selfupdate.changed() is False
