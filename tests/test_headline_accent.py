from clipping.captions import headline as h


def test_accent_prefers_creator_name():
    assert h.pick_accent("Lacy restarts GTA 6 for one viewer 🤯", ["lacy"]) == {"lacy"}


def test_accent_loaded_word_then_none():
    assert h.pick_accent("Never argue with Lucia in GTA 6", []) == {"never"}
    assert h.pick_accent("He drives to the store", []) == set()


def test_render_with_accent(tmp_path):
    r = h.render("Never argue with Lucia", "en", "box", 48, 600, tmp_path / "a.png", accent_words={"never"})
    assert (tmp_path / "a.png").exists() and r["w"] > 0
