"""Underwater dive clip for the meet board: the window math, and a real clip joined from buffer pieces."""
import os, shutil, subprocess, time

import pytest

import underwater as U


def test_timing_defaults_and_clamps():
    t = U.timing({})
    assert (t['delay'], t['entry'], t['hold'], t['board_len'], t['board_rate']) == (2.0, 0.6, 2.0, 2.0, 0.5)
    assert t['board_delay'] == 2.0                              # follows the camera delay unless set
    t = U.timing({'uw_delay_secs': '1.5', 'uw_board_rate': 5, 'uw_cut_secs': 'x'})
    assert t['board_delay'] == 1.5 and t['board_rate'] == 1.0 and t['hold'] == 2.0


def test_windows():
    s = {'uw_delay_secs': 2, 'uw_entry_secs': 0.6, 'uw_board_delay_secs': 1.5, 'uw_board_secs': 3}
    assert U.stream_cut_at(100.0, s) == pytest.approx(102.6)
    assert U.clip_window(100.0, s) == pytest.approx((102.1, 105.1))


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='needs ffmpeg')
def test_clip_from_buffer_pieces(tmp_path):
    """Pieces as the buffer recorder writes them -> one MP4, with the dive's offset inside it."""
    ring = tmp_path / 'underwater' / 'ring'
    ring.mkdir(parents=True)
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=size=320x240:rate=25',
                    '-t', '8', '-c:v', 'libx264', '-g', '25', '-f', 'segment', '-segment_time', '1',
                    '-segment_format', 'mpegts', '-segment_list', str(ring / 'u1_list.csv'), '-segment_list_type', 'csv',
                    '-reset_timestamps', '0', str(ring / 'u1_%06d.ts')], check=True)
    sent = []
    settings = {'uw_board_on': True, 'uw_board_delay_secs': 2.0, 'uw_entry_secs': 0.6, 'uw_board_secs': 2.0}
    b = U.UnderwaterBoard(str(tmp_path), settings, lambda: shutil.which('ffmpeg'), emit=sent.append)
    t0 = time.time() - 20                    # the buffer started 20 s ago; its 8 s of pieces are all finished
    b._ring = {'proc': None, 'url': 'x', 'prefix': 'u1_', 't0': t0}
    horn = t0 + 1.0                          # window: t0 + 3.6 .. t0 + 5.6
    b.gen = 1
    b._make(horn, 'E5 H2', 1)
    assert sent, b.last
    d = sent[0]
    assert d['url'].startswith('/uw/clip/uw_') and d['rate'] == 0.5 and d['label'] == 'E5 H2'
    assert d['end'] - d['start'] == pytest.approx(2.0, abs=0.01)
    assert 0 <= d['start'] < 1.5             # the dive is near the front of the joined pieces
    path = os.path.join(b.clips_dir, d['url'].rsplit('/', 1)[1])
    dur = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                               capture_output=True, text=True).stdout)
    assert dur >= d['end'] - 0.1             # the clip holds the whole window


def test_no_buffer_says_so(tmp_path):
    b = U.UnderwaterBoard(str(tmp_path), {'uw_board_delay_secs': 0, 'uw_entry_secs': 0, 'uw_board_secs': 1},
                          lambda: 'ffmpeg', emit=lambda d: None)
    b.gen = 1
    b._make(time.time() - 10, 'E1 H1', 1)
    assert 'no underwater video' in b.last


def test_stream_page_saves_and_endpoints(monkeypatch):
    import CTS_Scoreboard as C
    monkeypatch.setattr(C, 'save_settings', lambda *a, **k: None)
    for k in ('uw_board_on', 'uw_cam_url', 'uw_delay_secs', 'uw_board_rate', 'uw_cut_on'):
        monkeypatch.setitem(C.settings, k, C.settings.get(k))
    c = C.app.test_client()
    page = c.get('/stream').get_data(as_text=True)
    assert 'name="uw_board_on"' in page and 'id="uwTest"' in page
    r = c.post('/stream', data={'uw_form': '1', 'return_to': '/stream', 'uw_board_on': 'on', 'uw_delay_secs': '1.4',
                                'uw_board_rate': '0.6', 'uw_cam_url': ''})
    assert r.status_code in (200, 302)
    assert C.settings['uw_board_on'] is True and C.settings['uw_delay_secs'] == 1.4 and C.settings['uw_board_rate'] == 0.6
    monkeypatch.setitem(C.settings, 'uw_cam_url', '')
    monkeypatch.setattr(C.UW, 'camera_url', lambda: None)
    assert c.post('/api/uw/test').status_code == 400
    assert 'board' in c.get('/api/uw/status').get_json()
    assert 'uw-clip.js' in c.get('/web/meetboard').get_data(as_text=True)
