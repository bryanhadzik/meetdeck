"""Heat announcements spoken by a Kokoro text-to-speech server (OpenAI-style API), with the swimmers' names.

    POST {url}/v1/audio/speech  {"model": "kokoro", "input": text, "voice": "am_michael", "response_format": "mp3"}

Each spoken line is saved once in the announce folder as tts_<hash>.mp3, so it plays like a recorded clip
(speaker tab, WiiM, stream) and the same heat isn't generated twice.
"""
import hashlib
import json
import os
import re
import urllib.request

DEFAULT_URL = os.environ.get('KOKORO_URL', 'http://127.0.0.1:8880')
DEFAULT_VOICE = 'am_michael'
PREFIX = 'tts_'


def clip_name(text, voice, speed=1.0):
    h = hashlib.sha1(('%s|%.2f|%s' % (voice, float(speed), text)).encode('utf-8')).hexdigest()[:16]
    return PREFIX + h


def is_tts(name):
    return str(name).startswith(PREFIX)


def synth(folder, url, voice, text, speed=1.0, timeout=45):
    """The clip name (in folder) of text spoken by Kokoro; made now if it isn't saved yet."""
    name = clip_name(text, voice, speed)
    path = os.path.join(folder, name + '.mp3')
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return name
    body = json.dumps({'model': 'kokoro', 'input': text, 'voice': voice or DEFAULT_VOICE,
                       'response_format': 'mp3', 'speed': float(speed or 1.0)}).encode('utf-8')
    req = urllib.request.Request((url or DEFAULT_URL).rstrip('/') + '/v1/audio/speech', data=body,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if len(data) < 200:
        raise RuntimeError('Kokoro sent back no audio')
    tmp = path + '.part'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)
    return name


def voices(url, timeout=5):
    with urllib.request.urlopen((url or DEFAULT_URL).rstrip('/') + '/v1/audio/voices', timeout=timeout) as r:
        d = json.loads(r.read().decode('utf-8'))
    v = d.get('voices') if isinstance(d, dict) else d
    return [x if isinstance(x, str) else (x.get('id') or x.get('name')) for x in (v or [])]


_SCHOOL_WORDS = re.compile(r'\s+(high school|high|hs|h\.s\.|swim team|swimming|swim & dive|swim and dive)$', re.I)


def spoken_team(name):
    """'Tooele High School' -> 'Tooele' (what an announcer says)."""
    n = (name or '').strip()
    for _ in range(2):
        n = _SCHOOL_WORDS.sub('', n).strip()
    return n


def lane_lines(lanes, words, team_name=lambda code: code):
    """'Lane four, Emma Larsen, Tooele.' for each lane with a swimmer (relays: 'Lane four, Tooele A.')."""
    out = []
    for l in lanes:
        name = (l.get('name') or '').strip().rstrip('*').strip()
        if not name:
            continue
        team = spoken_team(team_name(l.get('team') or '')) if l.get('team') else ''
        relay_like = team and name.lower().startswith(team.lower())
        line = 'Lane %s, %s' % (words(int(l['lane'])), name)
        if team and not relay_like and team.lower() not in name.lower():
            line += ', ' + team
        out.append(line + '.')
    return out


# How to say words Kokoro gets wrong: a respelling it reads the right way (checked against its phonemizer:
# 'Tooilla' -> tuˈɪlə, too-ILL-uh). Kokoro's API mangles IPA links, so respellings only.
BUILTIN_SAY_LIKE = {
    'Tooele': 'Tooilla',
    'Nephi': 'Neefye',
    'Lehi': 'Leehigh',
    'Juab': 'Jooab',
}


def parse_say_like(text):
    """'Tooele = /tuˈɪlə/' or 'Siobhan = shiv-awn', one per line -> {word: how}."""
    out = {}
    for line in (text or '').splitlines():
        if '=' not in line:
            continue
        w, how = line.split('=', 1)
        w, how = w.strip(), how.strip()
        if w and how and len(w) <= 60 and len(how) <= 80:
            out[w] = how
    return out


def say_like_text(table):
    return '\n'.join('%s = %s' % (k, v) for k, v in table.items())


def apply_say_like(text, table):
    """The text Kokoro is sent: listed words swapped for their respelling (longest words first)."""
    for w in sorted(table or {}, key=len, reverse=True):
        how = table[w].strip().strip('/')
        if how:
            text = re.sub(r'(?<!\w)%s(?!\w)' % re.escape(w), lambda m, r=how: r, text, flags=re.I)
    return text
