import time
import CTS_Scoreboard as C


def test_detect_day_runs_unchecked_clips_of_that_day(monkeypatch):
    now = time.time()
    day = time.strftime('%Y%m%d', time.localtime(now))
    clips = [
        {'file': 'a.mp4', 'event': 1, 'heat': 1, 'ok': True, 'rec_start': now - 500, 'rec_end': now - 400, 'refs': {'1': {}}},
        {'file': 'b.mp4', 'event': 1, 'heat': 2, 'ok': True, 'rec_start': now - 300, 'rec_end': now - 200, 'detect': {'x': 1}},
        {'file': 'c.mp4', 'event': 2, 'heat': 1, 'ok': True, 'rec_start': now - 200, 'rec_end': now - 198},   # stub
        {'file': 'd.mp4', 'event': 2, 'heat': 1, 'ok': True, 'rec_start': now - 9 * 86400, 'rec_end': now - 9 * 86400 + 90},
        {'file': 'e.mp4', 'event': 3, 'heat': 1, 'ok': False, 'rec_start': now - 100, 'rec_end': now - 10},
        {'file': 'f.mp4', 'event': 3, 'heat': 2, 'ok': True, 'rec_start': now - 90, 'rec_end': now - 5, 'start_fixed': 8.7},
    ]
    ran = []
    monkeypatch.setattr(C.VIDEO, 'index', clips)
    monkeypatch.setattr(C.VIDEO, 'run_detect', lambda f, refs=None: ran.append((f, refs)))
    monkeypatch.setattr(C, '_video_refs', lambda e, h, c: {'5': {'times': {'console': 30.0}}})
    assert C._video_detect_day(day) == 2
    assert ran == [('a.mp4', None), ('f.mp4', {'5': {'times': {'console': 30.0}}})]
    assert C._VIDEO_DAY['done'] == 2 and not C._VIDEO_DAY['running']


def test_after_meet_fires_once_on_the_last_heat(monkeypatch):
    fired = []

    class T:
        def __init__(self, s, fn, args=()):
            fired.append(args)
            self.daemon = False

        def start(self):
            pass
    monkeypatch.setattr(C.threading, 'Timer', T)
    monkeypatch.setattr(C.VIDEO.__class__, 'enabled', property(lambda self: True))
    monkeypatch.setattr(C.meet_board, 'heat_order', lambda info: [(1, 1), (22, 1), (22, 2)])
    monkeypatch.setitem(C._VIDEO_DAY, 'fired', None)
    C._video_after_meet(22, 1)
    assert fired == []
    C._video_after_meet(99, 1)            # console test race
    assert fired == []
    C._video_after_meet(22, 2)
    C._video_after_meet(22, 2)            # seen twice: once
    assert len(fired) == 1
    monkeypatch.setitem(C._VIDEO_DAY, 'fired', None)
    C._video_after_meet(23, 1)            # console advanced to the next event instead of the next heat
    assert len(fired) == 2


def test_detect_day_route():
    c = C.app.test_client()
    j = c.get('/api/video/detect-day').get_json()
    assert set(j) == {'running', 'done', 'todo'}
