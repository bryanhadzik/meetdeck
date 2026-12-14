"""Kokoro announcements: what gets said for each lane."""
import announce as A
import tts


def test_spoken_team():
    assert tts.spoken_team('Tooele High School') == 'Tooele'
    assert tts.spoken_team('Stansbury HS') == 'Stansbury'
    assert tts.spoken_team('Grantsville') == 'Grantsville'


def test_lane_lines():
    lanes = [{'lane': 1, 'name': '', 'team': ''},
             {'lane': 4, 'name': 'Emma Larsen', 'team': 'TOO'},
             {'lane': 5, 'name': 'Tooele A', 'team': 'TOO'},
             {'lane': 6, 'name': 'Kai Ng*', 'team': ''}]
    names = {'TOO': 'Tooele High School'}
    assert tts.lane_lines(lanes, A.words, lambda c: names.get(c, c)) == [
        'Lane four, Emma Larsen, Tooele.', 'Lane five, Tooele A.', 'Lane six, Kai Ng.']


def test_clip_name_safe_and_stable():
    n = tts.clip_name('Event one.', 'am_michael', 1.0)
    assert n == tts.clip_name('Event one.', 'am_michael', 1) and tts.is_tts(n)
    assert A.SAFE.match(n)
    assert n != tts.clip_name('Event one.', 'af_heart', 1.0)


def test_say_like():
    t = tts.parse_say_like('Tooele = Tooilla\nSiobhan = shiv awn\nbad line')
    assert t == {'Tooele': 'Tooilla', 'Siobhan': 'shiv awn'}
    assert tts.apply_say_like('Lane four, Siobhan Ward, Tooele.', t) == 'Lane four, shiv awn Ward, Tooilla.'
    assert tts.apply_say_like('TOOELE A', t) == 'Tooilla A'
    assert tts.parse_say_like(tts.say_like_text(t)) == t
