import os, tempfile, time
import video_timing


def _vt():
    d = tempfile.mkdtemp()
    st = {}
    v = video_timing.VideoTiming(d, st, lambda: None)
    return v, st


def test_stream_lines_go_on_imported_clips_only():
    v, st = _vt()
    v.index = [{'file': 'import/a.mp4', 'imported': True, 'ok': True, 'event': 1, 'heat': 1, 'geom': {'finish': [], 'turn': [], 'board': {'box': [0, 0, .1, .1]}}},
               {'file': '20261204/E01H01.mp4', 'ok': True, 'event': 1, 'heat': 1}]
    v._redetect = lambda files: None
    g = {'finish': [[.1, i / 10] for i in range(9)], 'turn': [[.9, i / 10] for i in range(9)]}
    v.set_geom(g, 'import/a.mp4')
    assert v.index[0]['geom']['finish'] == g['finish'] and v.index[0]['geom']['board'] == {'box': [0, 0, .1, .1]}
    assert st['video_geom_stream']['turn'] == g['turn']
    assert 'video_geom' not in st and 'geom' not in v.index[1]
    v.set_geom(g, '20261204/E01H01.mp4')          # a camera clip: the camera's lines
    assert st['video_geom']['finish'] == g['finish']


def test_restream_order_viewed_clip_then_newest_meet():
    v, st = _vt()
    day = lambda d, h: time.mktime(time.strptime('2026-12-%02d %02d:00' % (d, h), '%Y-%m-%d %H:%M'))
    v.index = [{'file': 'import/n1.mp4', 'imported': True, 'ok': True, 'refs': {'1': {}}, 'rec_start': day(1, 10)},
               {'file': 'import/d2.mp4', 'imported': True, 'ok': True, 'refs': {'1': {}}, 'rec_start': day(4, 11)},
               {'file': 'import/d1.mp4', 'imported': True, 'ok': True, 'refs': {'1': {}}, 'rec_start': day(4, 10)}]
    got = []
    v._redetect = lambda files: got.extend(files)
    g = {'finish': [[.1, i / 10] for i in range(9)], 'turn': [[.9, i / 10] for i in range(9)]}
    v.set_geom(g, 'import/d2.mp4')
    assert got == ['import/d2.mp4', 'import/d1.mp4', 'import/n1.mp4']
