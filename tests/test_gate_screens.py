from clipping.gate import screens


def test_passes_rejects_opening_menu_and_menu_heavy_clips():
    assert screens.passes({"opening_menu": True, "menu_share": 0.2, "hits": ["photo studio", None]})[0] is False
    assert screens.passes({"opening_menu": False, "menu_share": 0.5, "hits": [None, "resume", "settings"]})[0] is False
    assert screens.passes({"opening_menu": False, "menu_share": 0.0, "hits": [None, None]})[0] is True


def test_menu_words_match_pause_vocab_not_gameplay():
    assert screens.MENU_WORDS.search("Quit Mission  Photo Studio")
    assert not screens.MENU_WORDS.search("wanted level five stars cops heist")


def test_framing_checklist_flags_double_camera_off_center_and_weak_headline():
    cp = {
        "layout": "stacked",
        "canvas": [1080, 1920],
        "source": {"facecam": [0, 0, 400, 300]},
        "panels": [{"name": "game", "keyframes": [{"t": 0, "box": [0, 0, 600, 700]}]}],
        "face_dst": [50, 100, 200, 200],
    }
    fails = screens.framing_checklist(cp, "3 seconds of pure chaos")
    assert any("double camera" in f for f in fails)
    assert any("off-center" in f for f in fails)
    assert any(f.startswith("headline") for f in fails)
    cp["panels"][0]["keyframes"][0]["box"] = [800, 0, 600, 700]
    cp["face_dst"] = [440, 100, 200, 200]
    assert screens.framing_checklist(cp, "Nickeh hits the craziest sniper shot") == []
