"""Heat announcements stitched from recorded clips."""
import io
import zipfile

import pytest

import announce as A
import time
import CTS_Scoreboard as C

W200FR = {'sex_codes': [2], 'distance': 200, 'stroke_code': 1, 'relay': True}
M100FL = {'sex_codes': [1], 'distance': 100, 'stroke_code': 4, 'relay': False}


def test_words_and_script():
    assert A.words(5) == 'five' and A.words(21) == 'twenty-one' and A.words(40) == 'forty'
    script = dict(A.clip_script())
    assert script['event_12'] == 'Event twelve.' and script['heat_3'] == 'Heat three.'
    assert script['ev_F_200_1_R'] == "Women's two hundred freestyle relay."
    assert script['ev_M_200_5_I'] == "Men's two hundred individual medley."
    assert len([k for k in script if k.startswith('ev_')]) == 22


def test_build_new_event_and_next_heat():
    p = A.build(3, 1, 2, W200FR)
    assert [x['clip'] for x in p] == ['event_3', 'ev_F_200_1_R', 'heat_1', 'report']
    assert A.text_of(p) == "Event three. Women's 200 freestyle relay. Heat one. Please report to the blocks."
    assert [x['clip'] for x in A.build(3, 2, 2, W200FR, new_event=False)] == ['heat_2', 'report']
    assert [x['clip'] for x in A.build(9, 1, 1, M100FL)] == ['event_9', 'ev_M_100_4_I', 'report']   # one heat: no "heat one"


def test_resolve_falls_back_to_pieces():
    odd = {'sex_codes': [2], 'distance': 50, 'stroke_code': 2, 'relay': False}
    p = A.build(20, 1, 1, odd)
    have = {'event_20', 'g_F', 'd_50', 's_2', 'report'}
    assert [x['clip'] for x in A.resolve(p, have, odd)] == ['event_20', 'g_F', 'd_50', 's_2', 'report']
    assert [x['clip'] for x in A.resolve(p, {'event_20'}, odd)] == ['event_20', 'ev_F_50_2_I', 'report']


def test_pick_target():
    order = [(1, 1), (1, 2), (2, 1), (3, 1)]
    assert A.pick_target(order, (1, 1), False, set(), set()) == (1, 1)            # before the first race
    assert A.pick_target(order, (1, 1), True, set(), set()) == (1, 2)             # heat 1 in the water
    assert A.pick_target(order, (1, 1), True, set(), {(1, 2)}) == (2, 1)          # heat 2 already announced
    assert A.pick_target(order, (1, 2), False, {(1, 1), (1, 2)}, {(1, 2)}) == (2, 1)
    assert A.pick_target(order, (1, 1), False, set(), set(), override=(3, 1)) == (3, 1)
    assert A.pick_target(order, (3, 1), False, {(3, 1)}, set()) is None


@pytest.fixture
def board(monkeypatch, tmp_path):
    monkeypatch.setattr(C.app_paths, 'data_path', lambda *p: str(tmp_path.joinpath(*p)))
    monkeypatch.setattr(C, 'save_settings', lambda: None)
    monkeypatch.setitem(C.settings, 'announce', {'auto': False, 'delay': 0})
    monkeypatch.setattr(C.meet_board, 'heat_order', lambda ei: [(1, 1), (1, 2), (2, 1)])
    monkeypatch.setattr(C.meet_board, 'heat_count', lambda ei, e: 2 if e == 1 else 1)
    monkeypatch.setattr(C.event_info, 'event_meta', {1: W200FR, 2: M100FL}, raising=False)
    monkeypatch.setattr(C, 'last_event_sent', (1, 1))
    monkeypatch.setattr(C.music_state, 'speaker_sid', 'spk')
    C._ann.update(announced=set(), swum=set(), override=None, last=None, timer=None)
    sent = []
    monkeypatch.setattr(C.socketio, 'emit', lambda ev, data=None, **k: sent.append((ev, data, k)))
    return sent


def test_api_play_advances(board):
    c = C.app.test_client()
    v = c.get('/api/announce').get_json()
    assert v['target']['event'] == 1 and v['target']['heat'] == 1
    assert v['target']['text'].startswith("Event one. Women's 200 freestyle relay. Heat one.")
    c.post('/api/announce', json={'action': 'play'})
    play = [d for ev, d, k in board if ev == 'announce_play'][0]
    assert all('say' in it and 'url' not in it for it in play['items'])     # no clips yet: PC voice
    C.on_announce_done({'id': play['id']})                                  # the speaker tab finished saying it
    v = c.get('/api/announce').get_json()
    assert (v['target']['event'], v['target']['heat']) == (1, 2) and v['target']['text'] == "Event one. Women's 200 freestyle relay. Heat two. Please report to the blocks."


def test_clip_upload_zip_and_auto(board):
    c = C.app.test_client()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for n in ('event_1', 'heat_1', 'report', '../bad'):
            z.writestr(n + '.mp3', b'ID3fake')
    buf.seek(0)
    r = c.post('/api/announce/clips', data={'clips': (buf, 'clips.zip')}, content_type='multipart/form-data').get_json()
    assert sorted(r['saved']) == ['event_1', 'heat_1', 'report']
    c.post('/api/announce', json={'action': 'settings', 'auto': True, 'delay': 0})
    C._ann_race_over('1', '1')
    import time; time.sleep(0.5)
    play = [d for ev, d, k in board if ev == 'announce_play'][-1]
    # first announcement of event 1: names the event, then heat two; clips where they exist, PC voice otherwise
    assert play['items'][0]['url'] == '/announce/clip/event_1.mp3' and play['items'][-1]['url'] == '/announce/clip/report.mp3'
    assert [it.get('say') for it in play['items']][1:3] == ["Women's 200 freestyle relay.", 'Heat two.'] and 'url' not in play['items'][2]
    assert (1, 2) in C._ann['announced'] and (1, 1) in C._ann['swum']


def test_extra_announcement_buttons(board):
    c = C.app.test_client()
    d = c.get('/api/announce').get_json()
    assert [x['clip'] for x in d['extras']] == ['x_anthem', 'x_meeting', 'x_meeting_room', 'x_welcome', 'x_open', 'x_break15', 'x_break10', 'x_clear',
                                                    'x_clearpool', 'x_quiet', 'x_timers']
    r = c.post('/api/announce', json={'action': 'extra', 'clip': 'x_anthem'}).get_json()
    assert r['now']['text'] == 'Please stand for the national anthem.'
    assert r['target']['event'] == 1 and r['last'] is None          # the heat queue doesn't move
    assert c.post('/api/announce', json={'action': 'extra', 'clip': 'nope'}).status_code == 400
    assert 'x_welcome' in dict(A.clip_script())


def test_play_one_test_announcement(board, monkeypatch):
    c = C.app.test_client()
    r = c.post('/api/announce', json={'action': 'test_one'}).get_json()
    play = [d for ev, d, k in board if ev == 'announce_play'][-1]
    assert play['text'].startswith("Event one. Women's 200 freestyle relay. Heat one.") and r['said'] == play['text']
    assert [k for ev, d, k in board if ev == 'announce_play'][-1]['to'] == 'spk'
    assert r['target']['event'] == 1 and r['last'] is None and not C._ann['announced']    # nothing marked announced
    monkeypatch.setattr(C.meet_board, 'heat_order', lambda ei: [])                         # no meet loaded: the test line
    assert c.post('/api/announce', json={'action': 'test_one'}).get_json()['said'].startswith('Sound check.')
    monkeypatch.setattr(C.music_state, 'speaker_sid', None)
    assert c.post('/api/announce', json={'action': 'test_one'}).status_code == 400


def test_pink_noise_on_off(board, monkeypatch):
    c = C.app.test_client()
    r = c.post('/api/announce', json={'action': 'noise', 'on': True}).get_json()
    assert r['noise'] is True and [d for ev, d, k in board if ev == 'pink_noise'][-1]['on'] is True
    r = c.post('/api/announce', json={'action': 'noise', 'on': False}).get_json()
    assert r['noise'] is False and [d for ev, d, k in board if ev == 'pink_noise'][-1]['on'] is False
    r = c.post('/api/announce', json={'action': 'noise', 'on': True}).get_json()
    assert r['noise_db'] == -20 and [d for ev, d, k in board if ev == 'pink_noise'][-1] == {'on': True, 'db': -20}
    r = c.post('/api/announce', json={'action': 'settings', 'noise_db': -32}).get_json()   # its own level, live
    assert r['noise_db'] == -32 and r['volume'] == 100
    assert [d for ev, d, k in board if ev == 'pink_noise'][-1] == {'on': True, 'db': -32}
    assert c.post('/api/announce', json={'action': 'settings', 'noise_db': 5}).get_json()['noise_db'] == -10
    c.post('/api/announce', json={'action': 'noise', 'on': False})
    monkeypatch.setattr(C.music_state, 'speaker_sid', None)
    assert c.post('/api/announce', json={'action': 'noise', 'on': True}).status_code == 400
    assert C._ann['noise'] is False


def test_warmup_slide_comes_down_at_start_time(board, monkeypatch):
    import datetime as dt
    monkeypatch.setattr(C, 'send_event_info', lambda: None)
    monkeypatch.setattr(C, '_warmup_broadcast', lambda: None)
    monkeypatch.setitem(C.settings, 'warmup_slide_on', True)
    monkeypatch.setitem(C.settings, 'warmup_start', '15:00')
    monkeypatch.setitem(C.settings, 'warmup_auto_done', '')
    monkeypatch.setitem(C.settings, 'schedule_meet', {'date': '2026-11-12'})
    monkeypatch.setattr(C, 'last_event_sent', (9, 9))
    assert not C.warmup_auto_off(dt.datetime(2026, 11, 12, 14, 59))       # not yet
    assert not C.warmup_auto_off(dt.datetime(2026, 11, 13, 15, 1))        # another day's meet
    assert C.warmup_auto_off(dt.datetime(2026, 11, 12, 15, 0, 5))
    assert C.settings['warmup_slide_on'] is False and C.last_event_sent == (1, 1)
    C.settings['warmup_slide_on'] = True                                  # put back up by hand: stays up
    assert not C.warmup_auto_off(dt.datetime(2026, 11, 12, 15, 30))


def test_announcement_volume_is_its_own_setting(board):
    c = C.app.test_client()
    assert c.get('/api/announce').get_json()['volume'] == 100
    music_vol = C.settings.get('music', {}).get('volume')
    v = c.post('/api/announce', json={'action': 'settings', 'volume': 60}).get_json()
    assert v['volume'] == 60 and C.settings['announce']['volume'] == 60
    assert C.settings.get('music', {}).get('volume') == music_vol          # the music level is left alone
    assert c.post('/api/announce', json={'action': 'settings', 'volume': 400}).get_json()['volume'] == 150
    assert c.post('/api/announce', json={'action': 'settings', 'volume': 'x'}).get_json()['volume'] == 150
    c.post('/api/announce', json={'action': 'settings', 'volume': 100})


def test_auto_announce_stops_at_the_break(board, monkeypatch):
    monkeypatch.setitem(C.settings, 'break_slide', {'auto': True, 'after': 8, 'delay': 120})
    monkeypatch.setattr(C.meet_board, 'heat_count', lambda ei, e: 2)
    assert C._ann_break_after(8, 2)            # last heat of the break event: nothing after it
    assert not C._ann_break_after(8, 1)        # heat 2 of event 8 still gets announced
    assert not C._ann_break_after(7, 3)
    monkeypatch.setitem(C.settings, 'break_slide', {'auto': False, 'after': 8})
    assert not C._ann_break_after(8, 2)        # no automatic break set: announce as usual


def test_auto_announce_skips_a_heat_announced_by_hand(board, monkeypatch):
    monkeypatch.setattr(C.race_book, 'racing', True, raising=False)
    monkeypatch.setitem(C.settings, 'announce', {'auto': True, 'delay': 0, 'when': 'end'})
    c = C.app.test_client()
    c.post('/api/announce', json={'action': 'play'})            # pressed by hand while 1/1 swims: says 1/2
    plays = lambda: [d['text'] for ev, d, k in board if ev == 'announce_play']
    assert len(plays()) == 1 and 'Heat two' in plays()[0]
    monkeypatch.setattr(C.race_book, 'racing', False, raising=False)
    C._ann_race_over(1, 1)                                       # race over, automatic on
    time.sleep(0.3)
    assert len(plays()) == 1                                     # not said again, and didn't jump ahead to 2/1
    C._ann_race_over(1, 2)                                       # next race over: 2/1 is announced as usual
    for _ in range(100):                                         # the automatic one fires from a timer thread
        if len(plays()) == 2:
            break
        time.sleep(0.02)
    assert len(plays()) == 2 and plays()[1].startswith('Event two')


def test_panel_stays_on_the_heat_until_it_is_finished(board):
    c = C.app.test_client()
    c.post('/api/announce', json={'action': 'play'})
    v = c.get('/api/announce').get_json()
    assert (v['target']['event'], v['target']['heat']) == (1, 1) and v['target']['playing']   # still being said
    C.on_announce_done({'id': C._ann['seq']})                                                   # speaker tab: finished
    v = c.get('/api/announce').get_json()
    assert (v['target']['event'], v['target']['heat']) == (1, 2) and not v['target']['playing']


def test_break_announcement_closes_the_pool_30s_early(board, monkeypatch):
    started = []

    class FakeTimer:
        def __init__(self, secs, fn):
            self.secs, self.fn, self.daemon, self.cancelled = secs, fn, False, False
            started.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True
    monkeypatch.setattr(C.threading, 'Timer', FakeTimer)
    monkeypatch.setattr(C.music_state, 'speaker_sid', 'sid')
    sent = []
    monkeypatch.setattr(C, '_ann_send', lambda items, text: sent.append(text) or None)
    c = C.app.test_client()
    v = c.post('/api/announce', json={'action': 'extra', 'clip': 'x_break15'}).get_json()
    t = [x for x in started if x.secs == 15 * 60 - 30]
    assert t and v['break_close']['label'] == '15-minute break' and 860 <= v['break_close']['in'] <= 870
    c.post('/api/announce', json={'action': 'extra', 'clip': 'x_break10'})       # a new break replaces it
    assert t[0].cancelled and any(x.secs == 10 * 60 - 30 for x in started)
    started[-1].fn()                                                          # the countdown runs out
    assert 'pool is now closed' in sent[-1]
    assert c.get('/api/announce').get_json()['break_close'] is None
    c.post('/api/announce', json={'action': 'extra', 'clip': 'x_break10'})
    c.post('/api/announce', json={'action': 'break_cancel'})
    assert c.get('/api/announce').get_json()['break_close'] is None and started[-1].cancelled


def test_final_heat_can_keep_the_music_playing(board, monkeypatch):
    """Allow music to keep playing during the final heat announcement: only Announce final heat; the WiiM
    isn't told to announce (it would pause the music), the speaker tab says it without dipping the music."""
    monkeypatch.setattr(C, 'last_event_sent', (1, 1))
    c = C.app.test_client()
    C._ann['override'] = (1, 2)                                     # last heat of event 1
    assert c.get('/api/announce').get_json()['final_music'] is False
    c.post('/api/announce', json={'action': 'play_final'})
    play = [d for ev, d, k in board if ev == 'announce_play'][-1]
    assert not play.get('keep_music')                              # box off: as before
    r = c.post('/api/announce', json={'action': 'settings', 'final_music': True}).get_json()
    assert r['final_music'] is True
    wiim_calls = []
    monkeypatch.setitem(C.settings, 'music_output', 'wiim')
    monkeypatch.setitem(C.settings, 'wiim_host', '192.0.2.5')
    monkeypatch.setattr(C.wiim_player, 'announce', lambda *a: wiim_calls.append(a))
    monkeypatch.setattr(C.itunes, 'pause_for_announcement', lambda: wiim_calls.append('itunes'))
    C._ann['override'] = (1, 2)
    assert c.post('/api/announce', json={'action': 'play_final'}).status_code == 200
    play = [(d, k) for ev, d, k in board if ev == 'announce_play'][-1]
    assert play[0]['keep_music'] is True and play[1]['to'] == 'spk' and wiim_calls == []
    n = len([1 for ev, d, k in board if ev == 'announce_play'])
    C._ann.update(announced=set(), override=(1, 1))                # an ordinary heat still goes to the WiiM
    r = c.post('/api/announce', json={'action': 'play'}).get_json()
    assert 'WiiM' in (r.get('error') or '') and len([1 for ev, d, k in board if ev == 'announce_play']) == n
