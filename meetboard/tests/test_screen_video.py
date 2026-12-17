"""Videos on the TVs: upload, play on every meet board, stop, a board saying it ended, delete."""
import io

import CTS_Scoreboard as C


def test_upload_play_stop_delete(monkeypatch, tmp_path):
    monkeypatch.setattr(C, '_screen_video_folder', lambda: str(tmp_path))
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
