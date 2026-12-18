"""Play the meet music on a WiiM streamer (WiiM Pro, Mini, Amp...) instead of
the speaker tab.

The WiiM pulls each song straight from meet-board over HTTP
(/music/file/... and /warmup/file/...), so nothing plays on the PC. It is
driven by the LinkPlay HTTP API every WiiM has:

    https://<wiim>/httpapi.asp?command=setPlayerCmd:play:<url>
                                       setPlayerCmd:pause | resume | stop
                                       setPlayerCmd:vol:<0-100>
                                       getPlayerStatus

The server's MusicState stays the source of truth. WiimPlayer follows it the
way the speaker tab does: a new play_id starts that song, pause/resume/stop
are passed on, and the WiiM's own status ("play" then "stop") is what tells us
a song ran to its end so warm-up can roll on to the next one.
"""
import json
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request

FADE_S = 1.5          # fade out before pause / stop / song change
FADE_STEPS = 8
DUCK_FACTOR = 0.35    # volume while the mic is talking (WiiM volume is not in dB)


def _ctx():
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE        # WiiMs use a self-signed certificate
    return c


class WiimClient:
    """Thin LinkPlay HTTP API client. Raises OSError/ValueError on failure."""

    def __init__(self, host, timeout=3.0):
        self.host = (host or '').strip()
        self.timeout = timeout
        self._scheme = None

    def _get(self, command):
        if not self.host:
            raise OSError('no WiiM address set')
        q = 'command=' + command
        schemes = [self._scheme] if self._scheme else ['https', 'http']
        last = None
        for s in schemes:
            try:
                url = '%s://%s/httpapi.asp?%s' % (s, self.host, q)
                with urllib.request.urlopen(url, context=_ctx() if s == 'https' else None,
                                            timeout=self.timeout) as r:
                    self._scheme = s
                    return r.read().decode('utf-8', 'replace')
            except Exception as e:      # noqa: BLE001 - try the other scheme
                last = e
        self._scheme = None
        raise OSError(str(last))

    def play(self, url):
        # The whole URL is percent-encoded once more: the WiiM decodes the query
        # string, and a raw '&' or '#' in a song name would cut the URL short.
        return self._get('setPlayerCmd:play:' + urllib.parse.quote(url, safe=''))

    def pause(self):
        return self._get('setPlayerCmd:pause')

    def resume(self):
        return self._get('setPlayerCmd:resume')

    def stop(self):
        return self._get('setPlayerCmd:stop')

    def seek(self, secs):
        return self._get('setPlayerCmd:seek:%d' % max(0, int(secs)))

    def set_volume(self, vol):
        return self._get('setPlayerCmd:vol:%d' % max(0, min(100, int(round(vol)))))

    def status(self):
        d = json.loads(self._get('getPlayerStatus'))
        return {'status': d.get('status', ''), 'position': int(d.get('curpos') or 0) / 1000.0,
                'duration': int(d.get('totlen') or 0) / 1000.0, 'vol': int(d.get('vol') or 0)}

    def name(self):
        d = json.loads(self._get('getStatusEx'))
        return d.get('DeviceName') or d.get('ssid') or 'WiiM'


def local_ip_for(host):
    """This PC's address on the network the WiiM is on (what the WiiM must call back)."""
    h = (host or '').split(':')[0]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((h, 80))               # no packet is sent; just picks the route
        return s.getsockname()[0]
    finally:
        s.close()


def target_volume(volume, ducking):
    v = max(0.0, min(1.0, float(volume or 0))) * 100.0
    if ducking:
        v *= DUCK_FACTOR
    return int(round(v))


class WiimPlayer:
    """Follows MusicState on a WiiM. Call wake() after any state change.

    get_state() -> dict with track, mode, status, play_id, volume
    file_url(track, mode) -> URL the WiiM can fetch
    on_progress(position, duration) / on_ended(track) / on_status(text)
    """

    def __init__(self, get_state, file_url, on_progress, on_ended, on_status, sleep=time.sleep,
                 on_announce_done=None):
        self.get_state = get_state
        self.file_url = file_url
        self.on_progress = on_progress
        self.on_ended = on_ended
        self.on_status = on_status
        self.sleep = sleep
        self.host = ''
        self.enabled = False
        self.ducking = False
        self._wake = threading.Event()
        self._applied = {'play_id': None, 'status': 'stopped', 'vol': None}
        self._seen_play = False         # the WiiM has reported "play" for the current song
        self._started_at = 0.0
        self.status_text = ''
        self._thread = None
        self.on_announce_done = on_announce_done or (lambda ann_id: None)
        self.ann_volume = 0.7           # announcements' own WiiM volume (0-1)
        self._ann_queue = []            # [(id, url)]
        self._lock = threading.Lock()

    # -- control ---------------------------------------------------------
    def configure(self, enabled, host):
        host = (host or '').strip()
        was = self.enabled
        if was and (not enabled or host != self.host):
            self._quiet_stop()          # leaving WiiM mode (or moving to another WiiM): stop the old one
        self.enabled, self.host = bool(enabled and host), host
        self._applied = {'play_id': None, 'status': 'stopped', 'vol': None}
        self._seen_play = False
        if not self.enabled:
            self._set_status('')
        self.start()
        self.wake()

    def set_ducking(self, on):
        on = bool(on)
        if on != self.ducking:
            self.ducking = on
            self.wake()

    def announce(self, ann_id, url):
        """Play an announcement now. Music pauses and picks up where it was afterwards."""
        with self._lock:
            self._ann_queue.append((ann_id, url))
        self.wake()

    def cancel_announce(self):
        """Stop the announcement that is playing (and any queued); the music then picks up again."""
        with self._lock:
            self._ann_queue.clear() if hasattr(self._ann_queue, 'clear') else None
        self._ann_cancel = True
        self.wake()

    def wake(self):
        self._wake.set()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name='wiim', daemon=True)
            self._thread.start()

    # -- internals -------------------------------------------------------
    def _client(self):
        return WiimClient(self.host)

    def _set_status(self, text):
        if text != self.status_text:
            self.status_text = text
            try:
                self.on_status(text)
            except Exception:           # noqa: BLE001
                pass

    def _quiet_stop(self):
        try:
            WiimClient(self.host, timeout=2).stop()
        except Exception:               # noqa: BLE001
            pass

    def _fade(self, c, frm, to):
        if frm is None or frm == to:
            return
        for i in range(1, FADE_STEPS + 1):
            c.set_volume(frm + (to - frm) * i / FADE_STEPS)
            self.sleep(FADE_S / FADE_STEPS)

    def _run(self):
        while True:
            self._wake.wait(1.0)
            self._wake.clear()
            if not self.enabled:
                continue
            try:
                self.step()
            except Exception as e:      # noqa: BLE001 - WiiM offline etc.; keep trying
                self._applied['vol'] = None
                self._set_status('WiiM not reachable (%s)' % self.host)

    def _announce_now(self, c, ann_id, url):
        """Play one announcement, then put the music back the way it was."""
        a = self._applied
        resume = None
        if a['status'] in ('playing', 'paused'):
            try:
                s = c.status()
                resume = (a['play_id'], a['status'], s['position'])
            except Exception:           # noqa: BLE001
                resume = (a['play_id'], a['status'], 0.0)
            if a['status'] == 'playing':
                self._fade(c, a['vol'], 0)
        self._set_status('Announcing on WiiM')
        c.set_volume(target_volume(self.ann_volume, False))
        self._ann_cancel = False
        c.play(url)
        t0, seen = time.time(), False
        while time.time() - t0 < 600:      # long one-offs (the opening) run 2-3 min
            self.sleep(0.4)
            if getattr(self, '_ann_cancel', False):
                self._ann_cancel = False
                try:
                    c.stop()
                except Exception:       # noqa: BLE001
                    pass
                break
            s = c.status()
            if s['status'] == 'play':
                seen = True
            elif s['status'] in ('stop', 'none') and (seen or time.time() - t0 > 15):
                break
        self.on_announce_done(ann_id)
        a['vol'] = None
        if resume:
            pid, status, pos = resume
            st = self.get_state()
            if st.get('play_id') == pid and st.get('status') in ('playing', 'paused') and st.get('track'):
                # same song still current: reload it and jump back to where it was
                c.set_volume(0)
                c.play(self.file_url(st['track'], st.get('mode')))
                for _ in range(40):
                    self.sleep(0.25)
                    if c.status()['status'] == 'play':
                        break
                if pos > 1:
                    c.seek(pos)
                self._seen_play = False
                self._started_at = time.time()
                if st.get('status') == 'paused':
                    c.pause()
                    a['status'] = 'paused'
                else:
                    want = target_volume(st.get('volume'), self.ducking)
                    self._fade(c, 0, want)
                    a['status'], a['vol'] = 'playing', want
                return
        # nothing to pick back up (or the operator changed songs meanwhile): the WiiM
        # is stopped now, and the normal sync starts whatever should be playing
        st = self.get_state()
        a['status'] = 'stopped'
        a['play_id'] = st.get('play_id') if st.get('status') == 'stopped' else None
        self._seen_play = False

    def step(self):
        """One sync pass: push state changes to the WiiM, then read its progress."""
        c = self._client()
        with self._lock:
            ann = self._ann_queue.pop(0) if self._ann_queue else None
        if ann:
            self._announce_now(c, *ann)
            if self._ann_queue:
                self.wake()
        st = self.get_state()
        a = self._applied
        want_vol = target_volume(st.get('volume'), self.ducking)

        if st.get('status') == 'stopped' or not st.get('track'):
            if a['status'] != 'stopped':
                if a['status'] == 'playing':
                    self._fade(c, a['vol'], 0)
                c.stop()
                a['status'], a['play_id'] = 'stopped', st.get('play_id')
                self._seen_play = False
        elif st.get('play_id') != a['play_id']:
            if a['status'] == 'playing':
                self._fade(c, a['vol'], 0)       # fade the old song out first
            c.set_volume(want_vol)
            c.play(self.file_url(st['track'], st.get('mode')))
            a['play_id'], a['vol'] = st.get('play_id'), want_vol
            a['status'] = 'playing'
            self._seen_play = False
            self._started_at = time.time()
            if st.get('status') == 'paused':
                c.pause()
                a['status'] = 'paused'
        elif st.get('status') == 'paused' and a['status'] == 'playing':
            self._fade(c, a['vol'], 0)
            c.pause()
            c.set_volume(want_vol)
            a['status'], a['vol'] = 'paused', want_vol
        elif st.get('status') == 'playing' and a['status'] == 'paused':
            c.resume()
            a['status'] = 'playing'

        if a['status'] != 'stopped' and a['vol'] != want_vol and a['status'] == 'playing':
            c.set_volume(want_vol)
            a['vol'] = want_vol

        if a['status'] == 'stopped':
            self._set_status('WiiM ready')
            return
        s = c.status()
        self._set_status('Playing on WiiM' if s['status'] == 'play' else
                         ('Loading on WiiM...' if s['status'] in ('load', 'loading') else 'WiiM: ' + s['status']))
        if s['status'] == 'play':
            self._seen_play = True
            self.on_progress(s['position'], s['duration'])
        elif s['status'] == 'pause':
            self.on_progress(s['position'], s['duration'])
        elif s['status'] in ('stop', 'none') and a['status'] == 'playing':
            # "stop" after it has been playing = the song ended. A WiiM that never
            # got to "play" within 20 s could not fetch or decode the file.
            if self._seen_play:
                a['status'] = 'stopped'
                self._seen_play = False
                self.on_ended(st.get('track'))
            elif time.time() - self._started_at > 20:
                a['status'] = 'stopped'
                self._set_status('WiiM could not play this song')
                self.on_ended(st.get('track'))
