from clipping.builder import plan as bp
from clipping.style import profiles


def test_direct_clip_is_whole_and_uncut():
    words = [
        {"index": i, "word": "w", "start": 1 + i * 0.4, "end": 1.3 + i * 0.4, "conf": 0.9} for i in range(30)
    ]
    inp = bp.Inputs(24.0, words, direct=True)
    p = bp.build_version(inp, profiles.load("house"), "short")
    assert p["segments"] == [{"start": 0.0, "end": 24.0, "role": "body"}]
    assert p["dead_air_cuts"] == [] and p["hook"] is None
    assert bp.build_version(bp.Inputs(6.0, words, direct=True), profiles.load("house"), "short") is None
