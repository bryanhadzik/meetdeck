import time
import video_timing


def test_quick_check_runs_each_saved_heat_once(tmp_path):
    settings = {}
    v = video_timing.VideoTiming(str(tmp_path), settings, lambda: None)
    ran = []
    v.run_detect = lambda rel, refs=None, quick=False: ran.append((rel, quick))
    now = time.time()
    clips = [{'file': 'a.mp4', 'event': 1, 'heat': 1, 'ok': True, 'rec_start': now - 90, 'rec_end': now, 'refs': {'1': {}}},
             {'file': 'stub.mp4', 'event': 1, 'heat': 2, 'ok': True, 'rec_start': now - 3, 'rec_end': now, 'refs': {'1': {}}},
             {'file': 'bad.mp4', 'event': 1, 'heat': 3, 'ok': False, 'rec_start': now - 90, 'rec_end': now}]
    v.index = list(clips)
    for c in clips:
        v._live_add(c)
    for _ in range(50):
        if ran:
            break
        time.sleep(0.1)
    time.sleep(0.3)
    assert ran == [('a.mp4', True)]
    settings['video_live_detect'] = False
    v._live_add(clips[0])
    time.sleep(0.3)
    assert ran == [('a.mp4', True)]
    assert v.status()['live_detect'] is False
