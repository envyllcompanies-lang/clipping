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


def test_source_credit_format():
    from clipping.packaging.write import source_credit

    assert source_credit("@ludwig", "twitch") == "ludwig (tw)"
    assert source_credit("x", "youtube") == "x (yt)"


def test_twitch_60s_clip_a_few_ms_long_is_kept():
    words = [{"index": i, "word": "w", "start": 1 + i, "end": 1.5 + i, "conf": 0.9} for i in range(40)]
    p = bp.build_version(bp.Inputs(60.005, words, direct=True), profiles.load("house"), "short")
    assert p and p["end_t"] == 60.005


def test_viewer_title_is_reported_where_produce_reads_it():
    """produce() gates on pk['features']['hook_pattern']; a top-level lookup dropped every clip (2026-12-08)."""
    from clipping.packaging import write

    words = [{"index": i, "word": "so", "start": i * 0.5, "end": i * 0.5 + 0.4, "conf": 0.9} for i in range(20)]
    pk = write.package(
        words,
        {"start_t": 0.0, "end_t": 10.0, "payoff_t": 6.0, "moment_type": None},
        language="en",
        creator="fanfan",
        platform="twitch",
        viewer_title="Fanfan cried after petting a dog in GTA 6",
        credit_on_video=True,
    )
    assert pk["features"]["hook_pattern"] == "viewer_title"
    assert pk["fields"]["instagram"]["caption"] == "Fanfan cried after petting a dog in GTA 6\n\nfanfan (tw)"
