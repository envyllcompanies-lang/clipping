import numpy as np

from clipping.moments import analysis as a


def test_smooth_keeps_length_for_short_clips():
    for T in (1, 3, 8, 9, 12):
        assert len(a._smooth(np.ones(T), 10)) == T


def test_type_confidences_on_8s_clip():
    T = 8
    f = {k: np.random.rand(T) for k in ("voice", "letterbox", "motion", "bright", "onsets", "music", "scene")}
    d = a.derived(f, {"letterbox_threshold": 0.5})
    conf = a.type_confidences(d, np.random.rand(T))
    assert all(len(v) == T for v in conf.values())
