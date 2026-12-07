from clipping.packaging.write import clean_viewer_title


def test_reaction_only_titles_rejected():
    assert clean_viewer_title("THAT WAS INSANE", "samwitch") is None
    assert clean_viewer_title("1v1 vs op thoughts", "samwitch") is None


def test_descriptive_titles_kept():
    assert clean_viewer_title("samwitch crashes into cop car", "samwitch") == "Samwitch crashes into cop car"
    assert clean_viewer_title("Lucia forgot the crash", "x") == "Lucia forgot the crash"
