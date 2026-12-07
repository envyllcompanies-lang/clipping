import numpy as np

from clipping.reframe import layout as L


def _lay():
    return L.StreamLayout(1920, 1080, (1500, 700, 400, 360), (1600, 760, 160, 200), (0, 0, 1920, 1080))


def test_game_crop_is_centered_and_static():
    frames = np.random.randint(0, 255, (30, 108, 192, 3), dtype=np.uint8)
    for layout in ("stacked", "full"):
        cp = L.plan(frames, 10.0, _lay(), layout=layout)
        game = next(p for p in cp["panels"] if p["name"] == "game")
        assert len(game["keyframes"]) == 1  # no panning path
        if layout == "full":
            x, y, w, h = game["keyframes"][0]["box"]
            assert abs((x + w / 2) - 960) < 2
