import pytest

from clipping.gate.screens import output_shape_issues
from clipping.render.engine import fit_box


@pytest.mark.parametrize(
    "box",
    [(1700, 900, 400, 400), (-50, -20, 600, 300), (0, 0, 3000, 2000), (100, 100, 607, 1080)],
)
def test_fit_box_keeps_panel_aspect_inside_frame(box):
    aspect = 1080 / 1152
    x0, y0, x1, y1 = fit_box(*box, 1920, 1080, aspect)
    assert 0 <= x0 < x1 <= 1920 and 0 <= y0 < y1 <= 1080
    assert abs((x1 - x0) / (y1 - y0) / aspect - 1) < 0.01


def test_output_shape():
    ok = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920, "sample_aspect_ratio": "1:1"}]}
    bad = {"streams": [{"codec_type": "video", "width": 1080, "height": 1920, "sample_aspect_ratio": "4:3"}]}
    assert output_shape_issues(ok, (1080, 1920)) == []
    assert output_shape_issues(bad, (1080, 1920))
