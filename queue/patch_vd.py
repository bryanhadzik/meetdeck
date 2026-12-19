p = '/home/bryan/claude/swimmeet/meetboard/video_detect.py'
s = open(p).read()
s += '''

def board_rate(ffmpeg, path, board, fps=30.0):
    """How fast the clip runs against the race clock on the scoreboard in the picture. The ones-of-seconds digit
    rolls over once per real second for the whole race, so the spacing of those roll-overs in the clip is the
    clip's own rate (a recording that dropped frames runs short: about 0.98 clip seconds per real second).
    Returns (clip seconds per real second, phase of the ticks in real time, ticks used) or None."""
    x0, y0, x1, y1 = [float(v) for v in board['box']]
    top, bot = int(board.get('top', 1)), int(board.get('bottom', 8))
    n = abs(bot - top) + 1
    W = H = None
    try:
        import re as _re
        o = subprocess.run([ffmpeg, '-hide_banner', '-i', path], capture_output=True, text=True,
                           creationflags=0x08000000 if os.name == 'nt' else 0).stderr
        mm = _re.search(r'Video:.*?(\\d{3,5})x(\\d{3,5})', o)
        if mm:
            W, H = int(mm.group(1)), int(mm.group(2))
    except Exception:
        pass
    if not W:
        W, H = 1920, 1080
    cx, cy, w, h = int(x0 * W), int(y0 * H), max(4, int((x1 - x0) * W)), max(8, int((y1 - y0) * H))
    vf = 'crop=%d:%d:%d:%d,fps=%d,format=rgb24' % (w, h, cx, cy, fps)
    p = subprocess.run([ffmpeg, '-v', 'error', '-i', path, '-an', '-vf', vf, '-f', 'rawvideo', '-'],
                       capture_output=True, creationflags=0x08000000 if os.name == 'nt' else 0)
    fr = np.frombuffer(p.stdout, np.uint8)
    fr = fr[:len(fr) // (w * h * 3) * w * h * 3].reshape(-1, h, w, 3)[..., 0].astype(np.float32)
    if len(fr) < fps * 20:
        return None
    rh = h / n
    d = np.zeros((len(fr) - 1, w))
    for r in range(n):
        a, b = int(r * rh + 2), int((r + 1) * rh - 2)
        if b > a:
            d += np.abs(np.diff(fr[:, a:b, :], axis=0)).mean(axis=1)
    T = len(d) / fps
    def events(sig):
        thr = max(2.0, 4 * float(np.median(sig)), 0.35 * float(np.percentile(sig, 99)))
        idx = np.where(sig > thr)[0] + 1
        out = []
        for e in idx:
            if not out or e - out[-1] > 4:
                out.append(int(e))
        return out
    rates = np.array([len(events(d[:, x])) / T for x in range(w)])
    ones = [x for x in range(w) if 0.5 <= rates[x] <= 1.6]
    if len(ones) < 2:
        return None
    ticks = np.array(events(d[:, ones].sum(axis=1)), float) / fps
    if len(ticks) < 20:
        return None
    # the rate where the ticks line up best on whole seconds (coherence of their phase)
    best = (0.0, 1.0, 0.0)
    for b in np.arange(0.94, 1.0601, 0.0005):
        z = np.mean(np.exp(2j * np.pi * ticks / b))
        if abs(z) > best[0]:
            best = (abs(z), float(b), float(np.angle(z) / (2 * np.pi)) % 1.0)
    coh, b, ph = best
    if coh < 0.6:
        return None
    real = ticks / b
    fit = [t for t in real if min(abs((t - ph) % 1.0), 1 - abs((t - ph) % 1.0)) < 0.08]
    if len(fit) < 15:
        return None
    # refine: least squares of tick time (clip) against its whole-second count
    k = np.round(np.array(fit) - ph)
    clip = np.array(fit) * b
    A = np.vstack([k, np.ones_like(k)]).T
    (b2, c2), *_ = np.linalg.lstsq(A, clip, rcond=None)
    if not (0.94 <= b2 <= 1.06):
        return None
    ph2 = (c2 / b2) % 1.0
    return round(float(b2), 5), round(float(ph2), 3), len(fit)
'''

def rep(old, new):
    global s
    assert s.count(old) == 1, old[:80]
    s = s.replace(old, new)

rep('''def detect(ffmpeg, path, geom, refs, start_guess, start_fixed=None):
    """refs: {lane: {'times': {name: seconds}, ...}}; start_guess: clip time (s) where the race started, roughly.
    Returns {'start_in_clip', 'lanes': {lane: {...}}, 'zones': {lane: quad}}."""
    zones = lane_zones(geom)
    sig, near, fps = motion(ffmpeg, path, zones, parts=True)
    n = len(next(iter(sig.values()))) if sig else 0
    t = np.arange(n) / fps''',
'''def detect(ffmpeg, path, geom, refs, start_guess, start_fixed=None, wall_scale=None):
    """refs: {lane: {'times': {name: seconds}, ...}}; start_guess: clip time (s) where the race started, roughly.
    wall_scale: real seconds per clip second from the recording's own start/stop times (a clip that dropped
    frames runs short). Everything is worked out in real (race) seconds; clip_t / start_in_clip stay clip seconds.
    Returns {'start_in_clip', 'scale', 'lanes': {lane: {...}}, 'zones': {lane: quad}}."""
    zones = lane_zones(geom)
    scale, scale_src, bph = 1.0, 'none', None
    if (geom.get('board') or {}).get('box'):
        try:
            br = board_rate(ffmpeg, path, geom['board'])
        except Exception:
            br = None
        if br:
            scale, bph, scale_src = 1.0 / br[0], br[1], 'scoreboard clock (%d s)' % br[2]
    if scale_src == 'none' and wall_scale and 0.9 < float(wall_scale) < 1.1:
        scale, scale_src = float(wall_scale), 'recording length'
    sig, near, fps = motion(ffmpeg, path, zones, parts=True)
    n = len(next(iter(sig.values()))) if sig else 0
    t = np.arange(n) / fps * scale            # real seconds from the clip's first frame
    if start_guess is not None:
        start_guess = start_guess * scale
    if start_fixed is not None:
        start_fixed = float(start_fixed) * scale''')

rep('''        ft, _ = strobe_flash(ffmpeg, path, geom['strobe']['box'], start_guess)
        if ft is not None:
            best, src = (None, ft), 'strobe'
    if best is None and (geom.get('board') or {}).get('box') and start_guess is not None:
        try:
            _, ph = board_ticks(ffmpeg, path, geom['board'])
        except Exception:
            ph = None
        if ph is not None:''',
'''        ft, _ = strobe_flash(ffmpeg, path, geom['strobe']['box'], start_guess / scale if start_guess is not None else 0.0)
        if ft is not None:
            best, src = (None, ft * scale), 'strobe'
    if best is None and (geom.get('board') or {}).get('box') and start_guess is not None:
        ph = bph
        if ph is None:
            try:
                _, ph = board_ticks(ffmpeg, path, geom['board'])
            except Exception:
                ph = None
        if ph is not None:''')

rep('''                     'clip_t': round(o, 3) if o is not None else None,''',
'''                     'clip_t': round(o / scale, 3) if o is not None else None,''')

rep('''            near = [h for h in holds.get(lane, []) if off + lo - 0.5 <= h <= off + hi + 2.0]
            if near:
                h = min(near)
                R['board_clip_t'] = h
                R['board_lag'] = round(h - off - p, 2)
    return {'start_in_clip': round(off, 3), 'start_src': src, 'lanes': res,''',
'''            near = [h for h in holds.get(lane, []) if off + lo - 0.5 <= h * scale <= off + hi + 2.0]
            if near:
                h = min(near)
                R['board_clip_t'] = h
                R['board_lag'] = round(h * scale - off - p, 2)
    return {'start_in_clip': round(off / scale, 3), 'start_src': src, 'scale': round(scale, 5), 'scale_src': scale_src, 'lanes': res,''')
open(p, 'w').write(s)
print('patched')
