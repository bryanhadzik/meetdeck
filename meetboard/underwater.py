"""Underwater camera: timing against its delay, and a short dive clip for the spectator meet board.

The underwater camera runs about 2 s behind real life. Cutting OBS to it at the start shows swimmers still on
the blocks, so the stream cut waits for the camera to catch up: it goes in at start + delay + entry (the moment
the delayed picture shows them hitting the water) and holds a couple of seconds.

The meet board can't play the camera's RTSP feed, so it gets a clip file. The camera is recorded into a short
rolling buffer of 1-second pieces (stream copy, almost no CPU). After each start, once the pieces covering
start + delay + entry .. + clip length are written, they're joined into an MP4 and the board is told to show it
full screen: it seeks to the dive, plays it in slow motion (playbackRate), and closes itself. No re-encode, so
it works with any ffmpeg build; the camera should send H.264.
"""
import glob, os, subprocess, threading, time
import orphans

SEG_S = 1                   # buffer piece length (pieces still split only at the camera's keyframes)
RING_KEEP_S = 90            # pieces older than this are dropped
CLIPS_KEEP = 20             # board clips kept on disk
_NOWIN = 0x08000000 if os.name == 'nt' else 0


def num(settings, key, default, lo, hi):
    try:
        v = float(settings.get(key))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def timing(settings):
    """The underwater timing settings, clamped. Seconds."""
    return {
        'delay': num(settings, 'uw_delay_secs', 2.0, 0.0, 8.0),        # camera behind real life (as OBS shows it)
        'entry': num(settings, 'uw_entry_secs', 0.6, 0.0, 3.0),        # start -> swimmers in the water
        'hold': num(settings, 'uw_cut_secs', 2.0, 0.1, 30.0),          # stream: how long on the underwater scene
        'board_delay': num(settings, 'uw_board_delay_secs', num(settings, 'uw_delay_secs', 2.0, 0.0, 8.0), 0.0, 8.0),
        'board_len': num(settings, 'uw_board_secs', 2.0, 1.0, 6.0),    # board: seconds of real time shown
        'board_rate': num(settings, 'uw_board_rate', 0.5, 0.25, 1.0),  # board: playback speed (0.5 = half speed)
    }


def stream_cut_at(horn, settings):
    """Wall-clock time to cut OBS to the underwater scene: when the delayed picture shows the entry."""
    t = timing(settings)
    return horn + t['delay'] + t['entry']


def clip_window(horn, settings):
    """(a, b): the wall-clock span of the buffer recording that shows start+entry .. +board_len."""
    t = timing(settings)
    a = horn + t['board_delay'] + t['entry']
    return a, a + t['board_len']


class UnderwaterBoard:
    """Rolling recorder of the underwater camera + the board clip after each start."""

    def __init__(self, data_dir, settings, ffmpeg_fn, obs=None, emit=None, log=print):
        self.dir = os.path.join(data_dir, 'underwater')
        self.ring_dir = os.path.join(self.dir, 'ring')
        self.clips_dir = os.path.join(self.dir, 'clips')
        self.settings, self.ffmpeg_fn, self.obs, self.emit, self.log = settings, ffmpeg_fn, obs, emit, log
        self._ring = None
        self._url_cache = (0.0, None)
        self.gen = 0
        self.last = ''              # what happened with the last clip (Stream page)
        self.last_clip = None       # the payload last sent to the board
        os.makedirs(self.clips_dir, exist_ok=True)

    @property
    def enabled(self):
        return bool(self.settings.get('uw_board_on'))

    # ---------------------------------------------------------------- camera
    def camera_url(self):
        """The setting wins; otherwise the RTSP media source in the OBS underwater scene."""
        u = (self.settings.get('uw_cam_url') or '').strip()
        if u:
            return u
        at, url = self._url_cache
        if url and time.time() - at < 600:
            return url
        if self.obs is None or self.obs.status().get('link') != 'up':
            return url
        try:
            scene = self.settings.get('uw_scene') or 'Underwater'
            items = self.obs.call('GetSceneItemList', {'sceneName': scene}).get('sceneItems') or []
            for i in items:
                if i.get('inputKind') not in ('ffmpeg_source', 'vlc_source'):
                    continue
                s = self.obs.call('GetInputSettings', {'inputName': i['sourceName']}).get('inputSettings') or {}
                cand = s.get('input') or ''
                if not cand and s.get('playlist'):
                    cand = (s['playlist'][0] or {}).get('value', '')
                if cand.lower().startswith(('rtsp://', 'rtsps://', 'rtmp://', 'srt://', 'http')):
                    self._url_cache = (time.time(), cand)
                    return cand
        except Exception as e:
            self.last = 'OBS: %s' % e
        return url

    # ---------------------------------------------------------------- rolling buffer
    def tick(self):
        """Every few seconds: keep the buffer recorder running while the board clip is on; drop old pieces."""
        ff = self.ffmpeg_fn() if self.enabled else None
        url = self.camera_url() if ff else None
        rg = self._ring
        if rg and (not ff or not url or url != rg['url'] or rg['proc'].poll() is not None):
            self._ring_stop()
            rg = None
        if ff and url and not rg:
            self._ring_start(ff, url)
        elif rg and not rg.get('t0'):
            first = os.path.join(self.ring_dir, rg['prefix'] + '000000.ts')
            if os.path.exists(first):
                rg['t0'] = os.path.getmtime(first) if os.name != 'nt' else os.path.getctime(first)
        self._prune()

    def _ring_start(self, ff, url):
        os.makedirs(self.ring_dir, exist_ok=True)
        orphans.kill_recorders(os.path.join(self.ring_dir, 'u'))    # an earlier run's recorders
        prefix = 'u%d_' % int(time.time())
        args = [ff, '-hide_banner', '-loglevel', 'error', '-nostats']
        if url.lower().startswith('rtsp'):
            args += ['-rtsp_transport', 'tcp']
        args += ['-use_wallclock_as_timestamps', '1', '-i', url, '-map', '0:v:0', '-c', 'copy',
                 '-f', 'segment', '-segment_time', str(SEG_S), '-segment_format', 'mpegts',
                 '-segment_list', os.path.join(self.ring_dir, prefix + 'list.csv'), '-segment_list_type', 'csv',
                 '-reset_timestamps', '0', os.path.join(self.ring_dir, prefix + '%06d.ts')]
        try:
            p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=_NOWIN)
        except Exception as ex:
            self.last = 'buffer recorder would not start: %s' % ex
            return
        self._ring = {'proc': p, 'url': url, 'prefix': prefix, 't0': None}
        for _ in range(40):                   # the first piece's arrival is the buffer's time zero
            if os.path.exists(os.path.join(self.ring_dir, prefix + '000000.ts')):
                self._ring['t0'] = time.time()
                break
            if p.poll() is not None:
                break
            time.sleep(0.1)

    def _ring_stop(self):
        rg, self._ring = self._ring, None
        if not rg:
            return
        try:
            rg['proc'].stdin.write(b'q'); rg['proc'].stdin.flush()
            rg['proc'].wait(timeout=5)
        except Exception:
            try:
                rg['proc'].kill()
            except Exception:
                pass

    def pieces(self, rg=None):
        """[(path, start, end)] in wall-clock time."""
        rg = rg or self._ring
        out = []
        if not rg or not rg.get('t0'):
            return out
        try:
            with open(os.path.join(self.ring_dir, rg['prefix'] + 'list.csv')) as f:
                for line in f:
                    parts = line.strip().split(',')
                    if len(parts) >= 3:
                        out.append((os.path.join(self.ring_dir, parts[0]), rg['t0'] + float(parts[1]), rg['t0'] + float(parts[2])))
        except (OSError, ValueError):
            pass
        return out

    def _prune(self):
        now, rg = time.time(), self._ring
        keep = rg['prefix'] if rg else None
        for f in glob.glob(os.path.join(self.ring_dir, 'u*_*')):
            name = os.path.basename(f)
            try:
                age = now - os.path.getmtime(f)
                if keep and name.startswith(keep):
                    if name.endswith('.ts') and age > RING_KEEP_S:
                        os.remove(f)
                elif age > 60:
                    os.remove(f)
            except OSError:
                pass
        clips = sorted(glob.glob(os.path.join(self.clips_dir, 'uw_*.mp4')), key=os.path.getmtime)
        for f in clips[:-CLIPS_KEEP]:
            try:
                os.remove(f)
            except OSError:
                pass

    # ---------------------------------------------------------------- the clip
    def race_started(self, horn, label='', force=False):
        """After a start (horn = wall-clock start): make the dive clip and send it to the board."""
        if not (self.enabled or force):
            return
        self.gen += 1
        gen = self.gen
        threading.Thread(target=self._make, args=(horn, label, gen), daemon=True).start()

    def _make(self, horn, label, gen):
        a, b = clip_window(horn, self.settings)
        picks, rg = [], self._ring
        deadline = b + 8.0
        while True:                           # wait for the piece holding the end of the window to be finished
            ps = self.pieces(rg)
            picks = [x for x in ps if x[2] > a and x[1] < b and os.path.exists(x[0])]
            if (ps and ps[-1][2] >= b) or time.time() >= deadline:
                break
            time.sleep(0.25)
        if gen != self.gen:
            return                            # a newer start took over
        if not picks:
            self.last = '%s: no underwater video in the buffer (is the camera recording?)' % (label or 'clip')
            return
        name = 'uw_%s.mp4' % time.strftime('%Y%m%d_%H%M%S', time.localtime(horn))
        path = os.path.join(self.clips_dir, name)
        lst = path + '.txt'
        try:
            with open(lst, 'w') as f:
                for x in picks:
                    f.write("file '%s'\n" % x[0].replace('\\', '/').replace("'", "'\\''"))
            p = subprocess.run([self.ffmpeg_fn(), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0',
                                '-i', lst, '-an', '-c', 'copy', '-movflags', '+faststart', path],
                               capture_output=True, timeout=60, creationflags=_NOWIN)
            ok = p.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 0
            if not ok:
                self.last = 'clip failed: %s' % p.stderr.decode(errors='replace').strip()[-200:]
                return
        except Exception as ex:
            self.last = 'clip failed: %s' % ex
            return
        finally:
            try:
                os.remove(lst)
            except OSError:
                pass
        if gen != self.gen:
            return
        t = timing(self.settings)
        start = max(0.0, a - picks[0][1])     # where the dive is inside the joined pieces
        payload = {'url': '/uw/clip/' + name, 'start': round(start, 2), 'end': round(start + (b - a), 2),
                   'rate': t['board_rate'], 'label': label, 'id': gen}
        self.last_clip = payload
        self.last = '%s: board clip %.1f s at %gx (%s)' % (label or 'clip', b - a, t['board_rate'], name)
        if self.emit:
            self.emit(payload)
