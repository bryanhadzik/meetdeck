"""WiimPlayer follows MusicState on a fake WiiM."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import wiim  # noqa: E402


class FakeWiim:
    def __init__(self):
        self.log = []
        self.state = 'none'
        self.pos = 0.0
        self.vol = 50

    def play(self, url):
        self.log.append(('play', url)); self.state = 'play'; self.pos = 0.0

    def pause(self):
        self.log.append(('pause',)); self.state = 'pause'

    def resume(self):
        self.log.append(('resume',)); self.state = 'play'

    def stop(self):
        self.log.append(('stop',)); self.state = 'stop'

    def set_volume(self, v):
        self.vol = int(round(v)); self.log.append(('vol', self.vol))

    def status(self):
        return {'status': self.state, 'position': self.pos, 'duration': 180.0, 'vol': self.vol}


def make():
    st = {'track': None, 'mode': 'manual', 'status': 'stopped', 'play_id': 0, 'volume': 0.8}
    ev = {'progress': [], 'ended': []}
    fake = FakeWiim()
    p = wiim.WiimPlayer(lambda: dict(st), lambda t, m: 'http://pc:5000/%s/file/%s' % (m, t),
                        lambda a, b: ev['progress'].append((a, b)), lambda t: ev['ended'].append(t),
                        lambda s: None, sleep=lambda s: None)
    p._client = lambda: fake
    p.enabled, p.host = True, 'wiim'
    return p, st, fake, ev


def kinds(fake):
    return [x[0] for x in fake.log]


def test_play_pause_resume_stop():
    p, st, fake, ev = make()
    st.update(track='a.mp3', status='playing', play_id=1)
    p.step()
    assert ('play', 'http://pc:5000/manual/file/a.mp3') in fake.log
    assert fake.vol == 80
    fake.pos = 12.0; p.step()
    assert ev['progress'][-1] == (12.0, 180.0)
    st['status'] = 'paused'; fake.log.clear(); p.step()
    assert kinds(fake)[-2:] == ['pause', 'vol'] and fake.vol == 80   # faded down, paused, level restored
    st['status'] = 'playing'; fake.log.clear(); p.step()
    assert kinds(fake) == ['resume']
    st['status'] = 'stopped'; fake.log.clear(); p.step()
    assert 'stop' in kinds(fake)


def test_new_song_and_volume_and_duck():
    p, st, fake, ev = make()
    st.update(track='a.mp3', status='playing', play_id=1); p.step()
    st.update(track='b.mp3', play_id=2); fake.log.clear(); p.step()
    assert fake.log[-1] == ('play', 'http://pc:5000/manual/file/b.mp3')
    st['volume'] = 0.5; p.step()
    assert fake.vol == 50
    p.ducking = True; p.step()
    assert fake.vol == 18
    p.ducking = False; p.step()
    assert fake.vol == 50


def test_end_of_song_reported_once():
    p, st, fake, ev = make()
    st.update(track='a.mp3', mode='warmup', status='playing', play_id=1); p.step()
    p.step()                       # sees "play"
    fake.state = 'stop'; p.step()
    assert ev['ended'] == ['a.mp3']
    p.step()
    assert ev['ended'] == ['a.mp3']


def test_stop_before_play_seen_is_not_an_end():
    p, st, fake, ev = make()
    st.update(track='a.mp3', status='playing', play_id=1)
    fake.play = lambda url: (fake.log.append(('play', url)), setattr(fake, 'state', 'load'))
    p.step()
    fake.state = 'stop'; p.step()  # still loading / blip: not an end within 20 s
    assert ev['ended'] == []


def test_target_volume():
    assert wiim.target_volume(0.8, False) == 80
    assert wiim.target_volume(1.5, False) == 100
    assert wiim.target_volume(1.0, True) == 35


def test_announcement_pauses_music_and_resumes_where_it_was():
    p, st, fake, ev = make()
    done = []
    p.on_announce_done = done.append
    st.update(track='a.mp3', status='playing', play_id=1); p.step()
    fake.pos = 42.0
    seeks = []
    fake.seek = lambda s: seeks.append(s)
    polls = {'n': 0}
    real_status = fake.status

    def status():
        # the announcement plays for a few polls, then stops
        if fake.log and fake.log[-1][0] == 'play' and 'announce' in fake.log[-1][1]:
            polls['n'] += 1
            if polls['n'] > 3:
                fake.state = 'stop'
        return real_status()
    fake.status = status
    p.announce(7, 'http://pc:5000/announce/seq/7.mp3')
    fake.log.clear(); p.step()
    plays = [x[1] for x in fake.log if x[0] == 'play']
    assert plays == ['http://pc:5000/announce/seq/7.mp3', 'http://pc:5000/manual/file/a.mp3']
    assert done == [7]
    assert seeks == [42.0]
    assert fake.vol == 80 and p._applied['status'] == 'playing'


def test_announcement_with_no_music_leaves_it_stopped():
    p, st, fake, ev = make()
    done = []
    p.on_announce_done = done.append
    real_status = fake.status

    def status():                  # plays for one poll, then ends
        r = real_status()
        if fake.state == 'play':
            fake.state = 'stop'
        return r
    fake.status = status
    p.announce(3, 'http://pc/announce/seq/3.mp3')
    p.step()
    assert done == [3]
    assert [x[0] for x in fake.log].count('play') == 1
