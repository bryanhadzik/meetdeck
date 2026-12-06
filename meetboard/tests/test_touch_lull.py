"""Touch = the rise in near-wall motion after the swimmer's glide into the wall."""
import numpy as np

import video_detect as V


def _signal(touch=50.0, fps=30):
    t = np.arange(int(60 * fps)) / fps
    x = np.full_like(t, 2.0)
    x[(t > touch - 3.0) & (t < touch - 1.4)] = 20.0      # strokes coming in
    x[(t >= touch - 1.4) & (t < touch)] = 3.0              # the glide into the wall
    x[(t >= touch) & (t < touch + 2.0)] = 25.0             # hand hits, swimmer stops and comes up
    return t, x


def test_finds_the_rise_after_the_lull_not_the_first_burst():
    t, x = _signal()
    got = V._touch(x, t, 0.0, {'pad': 50.05, 'watch': 49.9})
    assert abs(got - 50.0) < 0.25          # the old first-burst method lands about 2.5 s early


def test_bad_pad_does_not_steer_the_search():
    t, x = _signal(touch=50.0)
    got = V._touch(x, t, 0.0, {'pad': 44.0, 'backup': 44.1, 'watch': 50.1, 'watch2': 49.95})
    assert abs(got - 50.0) < 0.25
