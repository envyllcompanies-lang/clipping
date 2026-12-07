from clipping.builder import plan as bp
from clipping.style import profiles


def _words(n, start=2.0, step=0.9):
    text = ("okay so we go in here and he just drives straight into the cops. no way. bro what. ") * 20
    toks = text.split()[:n]
    return [
        {"index": i, "word": w, "start": start + i * step, "end": start + i * step + 0.5, "conf": 0.9}
        for i, w in enumerate(toks)
    ]


def test_fragment_without_event_is_not_a_clip():
    inp = bp.Inputs(60.0, _words(8, start=25.0), peak_t=30.0)
    assert bp.build_version(inp, profiles.load("house"), "short") is None


def test_spoken_story_makes_a_full_length_clip():
    inp = bp.Inputs(70.0, _words(70), peak_t=40.0)
    p = bp.build_version(inp, profiles.load("house"), "short")
    assert p is not None and p["length"] >= 20


def test_pauses_not_cut_without_activity_signal():
    inp = bp.Inputs(70.0, _words(30, step=2.0), peak_t=40.0)  # 1.5 s gaps between words
    p = bp.build_version(inp, profiles.load("house"), "short")
    assert p is not None and not p["dead_air_cuts"] and p["length"] >= 20
