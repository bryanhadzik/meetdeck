import os
"""Videos on the TVs: upload, play on every meet board, stop, a board saying it ended, delete."""
import io
import time

import CTS_Scoreboard as C


def test_upload_play_stop_delete(monkeypatch, tmp_path):
    monkeypatch.setattr(C, '_screen_video_folder', lambda: str(tmp_path))
    shows = tmp_path.parent / (tmp_path.name + '-shows')
    monkeypatch.setattr(C, '_screen_show_folder', lambda stem=None: str(shows / stem) if stem else (shows.mkdir(exist_ok=True) or str(shows)))
    sent = []
    monkeypatch.setattr(C, '_socketio_emit', lambda ev, *a, **k: sent.append((ev, a[0] if a else None)))
    C.SCREEN_VIDEO['playing'] = None
    c = C.app.test_client()

    r = c.post('/screen_video/upload', data={'videos': [(io.BytesIO(b'x' * 10), 'Mel Roberts montage.mp4'),
                                                        (io.BytesIO(b'y'), 'notes.txt'),
                                                        (io.BytesIO(b'z'), '../../evil.mp4')]},
               content_type='multipart/form-data').get_json()
    assert r['saved'] == ['Mel Roberts montage.mp4', 'evil.mp4'] and r['skipped'] == ['notes.txt']
    assert [v['title'] for v in r['videos']] == ['evil', 'Mel Roberts montage']
    assert not (tmp_path.parent / 'evil.mp4').exists()

    assert c.get('/screen_video/file/Mel%20Roberts%20montage.mp4').data == b'x' * 10
    assert c.get('/screen_video/file/..%2Fsettings.json').status_code == 404

    assert c.post('/api/screen_video', json={'play': 'nope.mp4'}).status_code == 404
    r = c.post('/api/screen_video', json={'play': 'Mel Roberts montage.mp4'}).get_json()
    assert r['playing']['file'] == 'Mel Roberts montage.mp4'
    ev, d = sent[-1]
    assert ev == 'screen_video' and d['url'] == '/screen_video/file/Mel%20Roberts%20montage.mp4' and d['id']

    assert c.post('/api/screen_video', json={'ended': 1}).get_json()['playing']        # someone else's id
    assert c.post('/api/screen_video', json={'ended': d['id']}).get_json()['playing'] is None

    c.post('/api/screen_video', json={'play': 'evil.mp4'})
    r = c.post('/api/screen_video', json={'stop': True}).get_json()
    assert r['playing'] is None and sent[-1][1]['stop'] is True

    r = c.post('/screen_video/delete', json={'file': 'evil.mp4'}).get_json()
    assert [v['file'] for v in r['videos']] == ['Mel Roberts montage.mp4']
    assert c.post('/screen_video/delete', json={'file': 'evil.mp4'}).status_code == 404


def test_meet_board_page_loads_the_player():
    html = C.app.test_client().get('/web/meetboard').get_data(as_text=True)
    assert 'screen-video.js' in html and 'mbScreenVideo(socket)' in html


def test_screens_menu_on_meetdeck_pages_can_reach_it():
    # MeetDeck's pages (port 8001) call these from the shared top bar's Screens menu
    c = C.app.test_client()
    o = {'Origin': 'http://192.168.8.243:8001'}
    r = c.get('/api/screen_video', headers=o)
    assert r.headers.get('Access-Control-Allow-Origin') == '*'
    r = c.options('/api/screen_video', headers={**o, 'Access-Control-Request-Method': 'POST',
                                                'Access-Control-Request-Headers': 'Content-Type'})
    assert r.status_code == 200 and 'POST' in r.headers.get('Access-Control-Allow-Methods', '')
    assert r.headers.get('Access-Control-Allow-Private-Network') == 'true'


def test_boards_report_how_the_video_went():
    c = C.app.test_client()
    r = c.post('/api/screen_video', json={'report': {'id': 5, 'stage': 'playing', 'hist': 'got canplay playing',
                                                     't': 3.5, 'vw': 1920, 'page': '/web/meetboard',
                                                     'nested': {'x': 1}}})
    assert r.get_json() == {'ok': True}
    reps = c.get('/api/screen_video').get_json()['reports']
    me = [x for x in reps if x['page'] == '/web/meetboard' and x['id'] == 5]
    assert me and me[0]['stage'] == 'playing' and me[0]['vw'] == 1920 and 'nested' not in me[0]


def test_slideshow_zip_upload_play_delete(monkeypatch, tmp_path):
    import json, zipfile
    vids, shows = tmp_path / 'v', tmp_path / 's'
    vids.mkdir()
    monkeypatch.setattr(C, '_screen_video_folder', lambda: str(vids))
    monkeypatch.setattr(C, '_screen_show_folder',
                        lambda stem=None: str(shows / stem) if stem else (shows.mkdir(exist_ok=True) or str(shows)))
    sent = []
    monkeypatch.setattr(C, '_socketio_emit', lambda ev, *a, **k: sent.append((ev, a[0] if a else None)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('show.json', json.dumps({'slides': [{'img': 's000.jpg', 'dur': 6}]}))
        z.writestr('s000.jpg', b'jpg')
        z.writestr('../evil.jpg', b'x')            # flattened to evil.jpg inside the show
        z.writestr('run.exe', b'x')                # not a picture: left out
    buf.seek(0)
    c = C.app.test_client()
    r = c.post('/screen_video/upload', data={'videos': [(buf, 'Mel montage.zip')]},
               content_type='multipart/form-data').get_json()
    assert r['saved'] == ['Mel montage.show']
    assert [v['file'] for v in r['videos']] == ['Mel montage.show'] and r['videos'][0]['kind'] == 'show'
    assert sorted(os.listdir(shows / 'Mel montage')) == ['evil.jpg', 's000.jpg', 'show.json']
    assert not (tmp_path / 'evil.jpg').exists()
    assert c.get('/screen_show/Mel%20montage/s000.jpg').data == b'jpg'
    assert c.get('/screen_show/Mel%20montage/run.exe').status_code == 404
    assert c.get('/screen_show/nope/show.json').status_code == 404

    r = c.post('/api/screen_video', json={'play': 'Mel montage.show'}).get_json()
    assert r['playing']['file'] == 'Mel montage.show'
    ev, d = sent[-1]
    assert ev == 'screen_video' and d['show'] == '/screen_show/Mel%20montage/' and 'url' not in d

    bad = io.BytesIO()
    with zipfile.ZipFile(bad, 'w') as z:
        z.writestr('a.jpg', b'x')
    bad.seek(0)
    r = c.post('/screen_video/upload', data={'videos': [(bad, 'No json.zip')]},
               content_type='multipart/form-data').get_json()
    assert r['skipped'] == ['No json.zip']

    r = c.post('/screen_video/delete', json={'file': 'Mel montage.show'}).get_json()
    assert r['videos'] == [] and not (shows / 'Mel montage').exists()


def test_slideshow_loops_until_5_minutes_before_the_meet(monkeypatch, tmp_path):
    import datetime, json
    shows = tmp_path / 's'
    (shows / 'Mel').mkdir(parents=True)
    (shows / 'Mel' / 'show.json').write_text(json.dumps({'slides': [{'img': 'a.jpg', 'dur': 6}]}))
    monkeypatch.setattr(C, '_screen_show_folder', lambda stem=None: str(shows / stem) if stem else str(shows))
    monkeypatch.setattr(C, '_screen_video_folder', lambda: str(tmp_path))
    monkeypatch.setattr(C, 'save_settings', lambda: None)
    sent = []
    monkeypatch.setattr(C, '_socketio_emit', lambda ev, *a, **k: sent.append((ev, a[0] if a else None)))
    today = datetime.date.today()
    tomorrow = today + datetime.timedelta(days=1)
    soon = (datetime.datetime.now() + datetime.timedelta(hours=2)).replace(second=0, microsecond=0)
    if soon.date() != today:
        import pytest
        pytest.skip('too close to midnight')
    monkeypatch.setitem(C.settings, 'warmup_start', soon.strftime('%H:%M'))
    monkeypatch.setitem(C.settings, 'schedule_meet', {'date': today.isoformat(), 'sessions': [
        {'date': today.isoformat(), 'start': '00:01'}, {'date': tomorrow.isoformat(), 'start': '09:00'}]})
    c = C.app.test_client()
    pl = c.post('/api/screen_video', json={'play': 'Mel.show'}).get_json()['playing']
    want = time.mktime((soon - datetime.timedelta(minutes=5)).timetuple())
    assert pl['loop'] and abs(pl['stop_at'] - want) < 1     # the warm-up start (edited here) wins on day 1
    ev, d = sent[-1]
    assert d['loop'] is True and 6780 < d['stop_in'] <= 6900
    # a board saying it ended doesn't end a loop; the stop time does
    c.post('/api/screen_video', json={'ended': pl['id']})
    assert C.SCREEN_VIDEO['playing']
    assert not C.screen_show_auto_stop(now=want - 1)
    assert C.screen_show_auto_stop(now=want + 1)
    assert C.SCREEN_VIDEO['playing'] is None and sent[-1][1] == {'stop': True, 'id': pl['id']}
    # day 2: MeetDeck's session time
    at, until = C._show_stop_at(datetime.datetime.combine(tomorrow, datetime.time(7, 0)))
    assert until == '8:55 AM'
    assert C._show_stop_at(datetime.datetime.combine(tomorrow, datetime.time(9, 30))) == (None, '')   # already started
    # another meet's date: no stop time, it loops until Stop
    monkeypatch.setitem(C.settings, 'schedule_meet', {'date': '2001-01-01'})
    pl = c.post('/api/screen_video', json={'play': 'Mel.show'}).get_json()['playing']
    assert pl['loop'] and pl['stop_at'] is None and 'stop_in' not in sent[-1][1]
    c.post('/api/screen_video', json={'stop': True})
