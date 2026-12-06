from clipping.gate import screens


def test_passes_rejects_opening_menu_and_menu_heavy_clips():
    assert screens.passes({"opening_menu": True, "menu_share": 0.2, "hits": ["photo studio", None]})[0] is False
    assert screens.passes({"opening_menu": False, "menu_share": 0.5, "hits": [None, "resume", "settings"]})[0] is False
    assert screens.passes({"opening_menu": False, "menu_share": 0.0, "hits": [None, None]})[0] is True


def test_menu_words_match_pause_vocab_not_gameplay():
    assert screens.MENU_WORDS.search("Quit Mission  Photo Studio")
    assert not screens.MENU_WORDS.search("wanted level five stars cops heist")
