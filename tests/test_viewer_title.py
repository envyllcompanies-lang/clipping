from clipping.packaging.write import clean_viewer_title


def test_reaction_only_titles_rejected():
    assert clean_viewer_title("THAT WAS INSANE", "samwitch") is None
    assert clean_viewer_title("1v1 vs op thoughts", "samwitch") is None


def test_descriptive_titles_kept():
    assert clean_viewer_title("samwitch crashes into cop car", "samwitch") == "Samwitch crashes into cop car"
    assert clean_viewer_title("Lucia forgot the crash", "x") == "Lucia forgot the crash"


def test_stream_titles_rejected():
    for t in [
        "Carmen · Grand Theft Auto VI",
        "VAMPP LIFEE ⭐ AHHHHHHHHH ⭐ GTA + RIVALS LATER? ⭐",
        "FINALLY STARTING CH. 2",
        "salut nocturne HORRRRREEEYRRR !discord !prime",
        "💛 DROPS | GTA 6: Auf nach Vice City",
    ]:
        assert clean_viewer_title(t, "x") is None, t
    assert clean_viewer_title("Freyja accidentally punts a cat", "x") == "Freyja accidentally punts a cat"
