"""Cut to the underwater camera at each start, hold, and go back."""
import time

import CTS_Scoreboard as C


class FakeOBS:
    def __init__(self, scene='Meet Streaming', media='OBS_MEDIA_STATE_PLAYING'):
        self.scene, self.media, self.calls = scene, media, []

    def status(self):
        return {'link': 'up'}

    def call(self, t, d=None):
        self.calls.append((t, d))
        if t == 'GetCurrentProgramScene':
            return {'currentProgramSceneName': self.scene, 'sceneName': self.scene}
        if t == 'GetSceneItemList':
            return {'sceneItems': [{'sourceName': 'Underwater cam', 'inputKind': 'ffmpeg_source', 'sceneItemEnabled': True},
                                   {'sourceName': 'Overlay', 'inputKind': 'browser_source', 'sceneItemEnabled': True}]}
        if t == 'GetMediaInputStatus':
            return {'mediaState': self.media}
        if t == 'SetCurrentProgramScene':
            self.scene = d['sceneName']
        return {}


def _setup(monkeypatch, fake, secs=0.3):
    monkeypatch.setattr(C, 'obs', fake)
    monkeypatch.setitem(C.settings, 'uw_cut_on', True)
    monkeypatch.setitem(C.settings, 'uw_cut_secs', secs)
    monkeypatch.setitem(C.settings, 'uw_scene', 'Underwater')
    monkeypatch.setitem(C.settings, 'uw_delay_secs', 0)     # cut in at once (the delay has its own test)
    monkeypatch.setitem(C.settings, 'uw_entry_secs', 0)


def _scenes(fake):
    return [d['sceneName'] for t, d in fake.calls if t == 'SetCurrentProgramScene']


def test_cuts_in_holds_and_returns(monkeypatch):
    fake = FakeOBS()
    _setup(monkeypatch, fake)
    C._underwater_cut('7')
    time.sleep(0.1)
    assert fake.scene == 'Underwater'
    assert ('SetSceneSceneTransitionOverride', {'sceneName': 'Underwater', 'transitionName': 'Cut'}) in fake.calls
    time.sleep(0.4)
    assert fake.scene == 'Meet Streaming' and _scenes(fake) == ['Underwater', 'Meet Streaming']


def test_off_test_race_and_dead_camera_do_nothing(monkeypatch):
    fake = FakeOBS()
    _setup(monkeypatch, fake)
    C.settings['uw_cut_on'] = False
    C._underwater_cut('7')
    C.settings['uw_cut_on'] = True
    C._underwater_cut('99')                 # the test race
    time.sleep(0.1)
    assert _scenes(fake) == []
    dead = FakeOBS(media='OBS_MEDIA_STATE_ERROR')
    _setup(monkeypatch, dead)
    C._underwater_cut('7')
    time.sleep(0.1)
    assert _scenes(dead) == [] and 'no picture' in C.UW_CUT['last']


def test_operator_change_during_hold_is_kept(monkeypatch):
    fake = FakeOBS()
    _setup(monkeypatch, fake)
    C._underwater_cut('7')
    time.sleep(0.1)
    fake.scene = 'Wide shot'                # the operator switched by hand
    time.sleep(0.4)
    assert fake.scene == 'Wide shot'


def test_cut_waits_for_the_camera_delay(monkeypatch):
    """The camera runs behind: the cut goes in at start + delay + entry, when its picture shows the entry."""
    fake = FakeOBS()
    _setup(monkeypatch, fake, secs=0.2)
    C.settings['uw_delay_secs'] = 0.3
    C.settings['uw_entry_secs'] = 0.2
    horn = time.time() - 0.1                # meet-board heard of the start 0.1 s late
    C._underwater_cut('7', horn)
    time.sleep(0.25)
    assert _scenes(fake) == []              # still on the blocks in the delayed picture
    time.sleep(0.3)                         # past horn + 0.5
    assert fake.scene == 'Underwater'
    time.sleep(0.3)
    assert _scenes(fake) == ['Underwater', 'Meet Streaming']


def test_operator_change_during_the_wait_cancels(monkeypatch):
    fake = FakeOBS()
    _setup(monkeypatch, fake)
    C.settings['uw_delay_secs'] = 0.3
    C._underwater_cut('7', time.time())
    time.sleep(0.1)
    fake.scene = 'Wide shot'
    time.sleep(0.5)
    assert _scenes(fake) == [] and fake.scene == 'Wide shot'


def test_horn_from_the_console_clock(monkeypatch):
    monkeypatch.setitem(C.race_book.s, 'running_time', '0.4')
    assert abs(C._race_horn() - (time.time() - 0.4)) < 0.05
    monkeypatch.setitem(C.race_book.s, 'running_time', '45.10')   # joined mid-race: no cut
    assert C._race_horn() is None


def test_play_one_warmup_song_then_shuffle_continues():
    import music
    m = music.MusicState()
    files = ['a.mp3', 'b.mp3', 'c.mp3']
    assert m.start_warmup(files) is None
    assert m.play_warmup('nope.mp3', files) == 'unknown song'
    assert m.play_warmup('c.mp3', files) is None
    assert m.mode == 'warmup' and m.track == 'c.mp3' and m.status == 'playing'
    m.advance(files)
    assert m.track != 'c.mp3' and m.mode == 'warmup'
