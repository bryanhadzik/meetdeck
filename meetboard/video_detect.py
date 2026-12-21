"""Find each lane's finish touch in a heat clip - an unofficial reference.

How it works (same rule that measured ~0.15-0.25 s on the Nov 20 meet):
- Each lane gets a small zone at the finish wall, from the marked lane lines (geometry) toward the turn wall.
- Motion in the zone = how much the picture changes over 6 frames (0.2 s).
- Each lane has reference times (the console's time for that lane, or pad / button / watches for an imported
  clip). Around each reference, the touch is the first moment the motion climbs halfway from its quiet level
  to its peak.
- The clip's clock (where the race started) is lined up from all the lanes together (median), so one lane with
  a wrong reference time can't pull it off.
Needs ffmpeg and numpy.
"""
import json, subprocess
import os
import numpy as np

AW, AH = 960, 540            # analysed at this size
LAG = 6


def _quad_mask(quad, w=AW, h=AH):
    """Boolean mask of a convex quadrilateral (4 x 2 pixel points, either winding)."""
    yy, xx = np.mgrid[0:h, 0:w]
    q = np.asarray(quad, float)
    pos = np.ones((h, w), bool)
    neg = np.ones((h, w), bool)
    for i in range(4):
        (x1, y1), (x2, y2) = q[i], q[(i + 1) % 4]
        cross = (x2 - x1) * (yy - y1) - (y2 - y1) * (xx - x1)
        pos &= cross >= 0
        neg &= cross <= 0
    return pos | neg


def lane_zones(geom, AW=AW, AH=AH):
    """{lane: (near_mask, wall_mask, quad_pixels)} from the marked geometry (fractions of the frame), for a
    picture AW x AH. finish[i] / turn[i]: lane line i (0 = lane-1 edge ... 8 = lane-8 edge) at the walls."""
    fin = np.array(geom['finish'], float) * [AW, AH]
    trn = np.array(geom['turn'], float) * [AW, AH]
    zones = {}
    for lane in range(1, 9):
        a, b = fin[lane - 1], fin[lane]
        da, db = trn[lane - 1] - a, trn[lane] - b
        da, db = da / (np.linalg.norm(da) or 1), db / (np.linalg.norm(db) or 1)
        hgt = np.linalg.norm(b - a)
        d = max(24.0, 2.2 * hgt)
        a2, b2 = a + (b - a) * 0.12, b - (b - a) * 0.12
        near = [a2, a2 + da * d * 0.35, b2 + db * d * 0.35, b2]
        wall = [a2 - da * 2, a2 + da * d * 0.15, b2 + db * d * 0.15, b2 - db * 2]
        full = [a2, a2 + da * d, b2 + db * d, b2]
        zones[lane] = (_quad_mask(near, AW, AH), _quad_mask(wall, AW, AH), [[round(float(x) / AW, 4), round(float(y) / AH, 4)] for x, y in full])
    return zones


LOW = 0x00004000        # BELOW_NORMAL_PRIORITY_CLASS: a quick check during a meet must never slow the stream down


def _flags(low=False):
    if os.name != 'nt':
        return 0
    return 0x08000000 | (LOW if low else 0)


def _merge(windows):
    """Overlapping or nearly touching (t0, t1) windows joined, in order."""
    out = []
    for a, b in sorted((max(0.0, float(a)), float(b)) for a, b in windows if b > a):
        if out and a <= out[-1][1] + 1.0:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _read_frames(ffmpeg, path, vf, size, windows=None, fps=30.0, low=False):
    """Yield (frame index in the clip, raw frame) for the whole clip, or only inside `windows` (clip seconds) - each
    window decoded on its own from just before it (much less work than the whole clip)."""
    spans = _merge(windows) if windows else [(None, None)]
    for a, b in spans:
        args = [ffmpeg, '-v', 'error']
        if a is not None:
            a = round(a * fps) / fps               # on the frame grid, so frame k of the window is frame i0 + k of the clip
            args += ['-ss', '%.4f' % a, '-copyts']
            # keep the clip's own timestamps and start the output exactly at the window, the same frame grid as
            # reading the whole clip
            vf = vf.replace('fps=%d,' % fps, 'fps=%d:start_time=%.4f,' % (fps, a)).replace(',fps=%d,' % fps, ',fps=%d:start_time=%.4f,' % (fps, a))
        args += ['-threads', '2'] if low else []
        args += ['-i', path]
        if a is not None:
            args += ['-to', '%.3f' % b]         # clip time: the timestamps are the clip's own (-copyts)
        args += ['-an', '-vf', vf, '-f', 'rawvideo', '-']
        p = subprocess.Popen(args, stdout=subprocess.PIPE, creationflags=_flags(low))
        i0 = int(round((a or 0.0) * fps))
        k = 0
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield i0 + k, buf, k
            k += 1
        p.wait()


def motion(ffmpeg, path, zones, fps_out=30, parts=False, windows=None, low=False):
    """Per-frame motion per lane: {lane: array}, and the frame rate. parts=True also returns the near-wall
    zone on its own: (sum, near, fps). windows: only these stretches of the clip (seconds); the rest stays 0."""
    n = AW * AH
    out, nr = {lane: {} for lane in zones}, {lane: {} for lane in zones}
    hist, last = [], 0
    vf = 'fps=%d,scale=%d:%d,format=gray' % (fps_out, AW, AH)
    for i, buf, k in _read_frames(ffmpeg, path, vf, n, windows, fps_out, low):
        if k == 0:
            hist = []                  # a new window: no history across the gap
        f = np.frombuffer(buf, np.uint8).reshape(AH, AW).astype(np.int16)
        hist.append(f)
        last = max(last, i + 1)
        if len(hist) > LAG:
            d = np.abs(f - hist.pop(0))
            for lane, (mn, mw, _) in zones.items():
                a = float(d[mn].mean())
                out[lane][i] = a + float(d[mw].mean())
                nr[lane][i] = a

    def arr(dd):
        x = np.zeros(last)
        for i, v in dd.items():
            x[i] = v
        return x
    if parts:
        return {lane: arr(v) for lane, v in out.items()}, {lane: arr(v) for lane, v in nr.items()}, float(fps_out)
    return {lane: arr(v) for lane, v in out.items()}, float(fps_out)


TOUCH_BIAS = 0.10      # the rise shows a few frames after the hand reaches the wall (fit to hand marks, Nov 2026)


def _lull_rise(x, t, exp, lo=-1.5, hi=0.5, frac=0.5, k=7, span=1.0):
    """The touch: swimmers glide into the wall (a lull in the near-wall motion), then the hand hits and the
    swimmer stops and comes up (a sharp rise). Returns (time, strength) of the rise half-way up, or None.
    Fit against 18 hand-marked touches: median miss 0.15 s, 15 of 18 within 0.5 s."""
    if len(x) < 10:
        return None
    xs = np.convolve(x, np.ones(k) / k, mode='same')
    w = np.where((t >= exp + lo) & (t <= exp + hi))[0]
    if len(w) < 5:
        return None
    lo_v = float(xs[w].min())
    m = [i for i in w if xs[i] <= lo_v + 0.05 * (float(xs[w].max()) - lo_v)][-1]   # the end of the lull
    after = np.where((t > t[m]) & (t <= t[m] + span))[0]
    if not len(after):
        return None
    pk = after[np.argmax(xs[after])]
    thr = xs[m] + frac * (xs[pk] - xs[m])
    j = [i for i in after if i <= pk and xs[i] >= thr]
    if not j:
        return None
    return float(t[j[0]]) + TOUCH_BIAS, float((xs[pk] - xs[m]) / (xs[m] + 1.0))


def _touch(near, t, off, ts):
    """Look for the touch near the lane's times; when the pad and the watches disagree by more than half a
    second, look near both and keep the clearer lull-then-rise (a bad pad mustn't steer the search)."""
    vals = [v for v in ts.values() if v]
    w = [v for k, v in ts.items() if k.startswith('watch') and v]
    other = [v for k, v in ts.items() if not k.startswith('watch') and v]
    if w and other and abs(float(np.mean(w)) - float(np.median(other))) > 0.5:
        anchors = [float(np.median(other)), float(np.mean(w))]      # pad/buttons and watches apart: try each
    else:
        anchors = [float(np.median(vals))]
    best = None
    for a in anchors:
        r = _lull_rise(near, t, off + a)
        if r and (best is None or r[1] > best[1]):
            best = r
    return best[0] if best else None


def _onset(x, t, lo, hi, qlo, qhi, frac=0.5):
    q, w = (t > qlo) & (t < qhi), (t > lo) & (t < hi)
    if q.sum() < 10 or w.sum() < 5:
        return None
    base, peak = float(np.median(x[q])), float(x[w].max())
    if peak - base < 3:
        return None
    i = np.where(w & (x > base + frac * (peak - base)))[0]
    return float(t[i[0]]) if len(i) else None


def strobe_flash(ffmpeg, path, box, guess, span=12.0, fps=30.0, min_jump=25.0, low=False):
    """The starter's strobe: the clip time of the biggest jump in brightness inside `box` (fractions
    [x0, y0, x1, y1]) within `span` s of the guess. Returns (time, jump) - time is None when no flash shows."""
    x0, y0, x1, y1 = [float(v) for v in box]
    # on the clip's own frame grid (same frames the motion is read from), so the start doesn't shift a frame or two
    # with where the search window happens to begin
    t0 = round(max(0.0, guess - span) * fps) / fps
    vf = 'crop=w=iw*%.5f:h=ih*%.5f:x=iw*%.5f:y=ih*%.5f,scale=24:24,fps=%d:start_time=%.4f,format=gray' % (x1 - x0, y1 - y0, x0, y0, fps, t0)
    p = subprocess.run([ffmpeg, '-v', 'error', '-ss', '%.4f' % t0, '-copyts', '-i', path, '-to', '%.3f' % (t0 + 2 * span), '-an', '-vf', vf,
                        '-f', 'rawvideo', '-'], capture_output=True, creationflags=_flags(low))
    a = np.frombuffer(p.stdout, np.uint8)
    n = len(a) // 576
    if n < 3:
        return None, 0.0
    b = a[:n * 576].reshape(n, 576).astype(float).mean(axis=1)
    jump = np.diff(b, prepend=b[0])
    i = int(np.argmax(jump))
    if jump[i] < min_jump:
        return None, float(jump[i])
    return round(t0 + i / fps, 3), float(jump[i])


def detect(ffmpeg, path, geom, refs, start_guess, start_fixed=None, wall_scale=None, quick=False):
    """refs: {lane: {'times': {name: seconds}, ...}}; start_guess: clip time (s) where the race started, roughly.
    wall_scale: real seconds per clip second from the recording's own start/stop times (a clip that dropped
    frames runs short). Everything is worked out in real (race) seconds; clip_t / start_in_clip stay clip seconds.
    Returns {'start_in_clip', 'scale', 'lanes': {lane: {...}}, 'zones': {lane: quad}}."""
    zones = lane_zones(geom)
    scale, scale_src, bph = 1.0, 'none', None
    start_label, windows = 'set by hand', None
    if quick:
        # right after the heat, during the meet: only the start (a hand mark or the strobe) and a few seconds around
        # each lane's expected touch are decoded, at low priority. No start found: left for the full check later.
        if wall_scale and 0.9 < float(wall_scale) < 1.1:
            scale, scale_src = float(wall_scale), 'recording length'
        if start_fixed is None and (geom.get('strobe') or {}).get('box'):
            g = start_guess if start_guess is not None else 0.0
            ft, _ = strobe_flash(ffmpeg, path, geom['strobe']['box'], g, span=4.0, low=True)     # the console's start is close
            if ft is None:
                ft, _ = strobe_flash(ffmpeg, path, geom['strobe']['box'], g, low=True)
            if ft is not None:
                start_fixed, start_label = ft, 'strobe'
        if start_fixed is None:
            return {'error': 'no strobe flash found right after the heat - it gets a full check after the meet',
                    'quick_failed': True, 'zones': {l: z[2] for l, z in zones.items()}}
        windows = []
        for r in refs.values():
            for v in (r.get('times') or {}).values():
                if v:
                    windows.append((float(start_fixed) + (float(v) - 10.0) / scale, float(start_fixed) + (float(v) + 4.0) / scale))
        if not windows:
            return {'error': 'no reference times for this heat', 'quick_failed': True}
    if not quick and (geom.get('board') or {}).get('box'):
        try:
            br = board_rate(ffmpeg, path, geom['board'])
        except Exception:
            br = None
        if br:
            scale, bph, scale_src = 1.0 / br[0], br[1], 'scoreboard clock (%d s)' % br[2]
    if scale_src == 'none' and wall_scale and 0.9 < float(wall_scale) < 1.1:
        scale, scale_src = float(wall_scale), 'recording length'
    sig, near, fps = motion(ffmpeg, path, zones, parts=True, windows=windows, low=quick)
    n = len(next(iter(sig.values()))) if sig else 0
    t = np.arange(n) / fps * scale            # real seconds from the clip's first frame
    if start_guess is not None:
        start_guess = start_guess * scale
    if start_fixed is not None:
        start_fixed = float(start_fixed) * scale
    TOL = 0.30
    lanes = {}
    for lane, r in refs.items():
        lane = int(lane)
        ts = {k: float(v) for k, v in (r.get('times') or {}).items() if v}
        if lane not in sig or not ts:
            continue
        vals = sorted(ts.values())
        lanes[lane] = {'times': ts, 'agree': len(vals) >= 2 and vals[-1] - vals[0] <= TOL,
                       'ref': float(np.median(vals)), 'name': r.get('name', '')}
    # line the clip up: for lanes whose times agree, find the touch near (start guess + ref) and take the median
    # of (touch - ref). The guess should be within a second or two; if too few lanes turn up, nearby starts are tried.
    best = None
    board_start = None
    src = 'lanes'
    if start_fixed is not None:
        best, src = (None, float(start_fixed)), start_label
    elif (geom.get('strobe') or {}).get('box'):
        ft, _ = strobe_flash(ffmpeg, path, geom['strobe']['box'], start_guess / scale if start_guess is not None else 0.0)
        if ft is not None:
            best, src = (None, ft * scale), 'strobe'
    if best is None and (geom.get('board') or {}).get('box') and start_guess is not None:
        ph = bph
        if ph is None:
            try:
                _, ph = board_ticks(ffmpeg, path, geom['board'])
            except Exception:
                ph = None
        if ph is not None:
            board_start = ph + round(start_guess - ph)
    agree = [l for l, L in lanes.items() if L['agree']]
    need = max(2, (len(agree) + 1) // 2)
    if best is None and board_start is not None:
        # the board's clock gives where in each second the race started, not which second: that comes from the
        # guess, which can be seconds out (a stream recording runs a few seconds behind the console). Try the
        # whole seconds around it and keep the one where the lanes' touches land on their times.
        def fit(s0):
            sc = 0.0
            for lane in agree:
                L = lanes[lane]
                o = _onset(sig[lane], t, s0 + L['ref'] - 2.5, s0 + L['ref'] + 1.5, s0 + L['ref'] - 9, s0 + L['ref'] - 5)
                if o is not None:
                    sc += max(0.0, 1.0 - abs(o - L['ref'] - s0) / 0.6)
            return sc
        scores = {k: fit(board_start + k) for k in range(-6, 7)}
        k = max(scores, key=lambda k: (round(scores[k], 2), -abs(k)))
        best, src = (None, board_start + (k if scores[k] > 0 else 0)), 'scoreboard clock'
    for shift in (sorted(np.arange(-10, 10.5, 1.0), key=abs) if best is None else []):
        s0 = start_guess + shift
        offs = []
        for lane in agree:
            L = lanes[lane]
            o = _onset(sig[lane], t, s0 + L['ref'] - 2.5, s0 + L['ref'] + 1.5, s0 + L['ref'] - 9, s0 + L['ref'] - 5)
            if o is not None:
                offs.append(o - L['ref'])
        if len(offs) >= need:
            best = (None, float(np.median(offs)))
            break
    if best is None:
        return {'error': 'not enough lanes with matching times to line the video up', 'zones': {l: z[2] for l, z in zones.items()}}
    off = best[1]
    res = {}
    for lane, L in lanes.items():
        est = L['ref']
        o = _touch(near[lane], t, off, L['times'])
        if o is None:                   # no clear lull-then-rise: fall back to the first burst of motion
            o = _onset(sig[lane], t, off + est - 2.5, off + est + 1.5, off + est - 9, off + est - 5)
        res[lane] = {'name': L['name'], 'times': L['times'], 'ref': round(est, 2),
                     'clip_t': round(o / scale, 3) if o is not None else None,
                     'video': round(o - off, 2) if o is not None else None,
                     'diff': round(o - off - est, 2) if o is not None else None}
    board = geom.get('board')
    if board:
        # when each lane's time showed up on the scoreboard in the picture (for checking the pad, not the clock:
        # the board shows a time 0.1-0.7 s after the console takes it)
        try:
            rows, bfps = board_rows(ffmpeg, path, board, windows=windows, low=quick)
            holds = board_holds(rows, bfps)
        except Exception:
            holds = {}
        for lane, R in res.items():
            ts = R['times']
            p = ts.get('pad') or ts.get('console') or ts.get('backup') or R['ref']
            lo, hi = min(list(ts.values()) + [p]), max(list(ts.values()) + [p])
            # the first hold from just before the earliest time to 2 s after the latest one: when a pad is late
            # (or missed), the board shows the backup's time first and that is worth seeing
            near = [h for h in holds.get(lane, []) if off + lo - 0.5 <= h * scale <= off + hi + 2.0]
            if near:
                h = min(near)
                R['board_clip_t'] = h
                R['board_lag'] = round(h * scale - off - p, 2)
    return {'start_in_clip': round(off / scale, 3), 'start_src': src, 'quick': bool(quick), 'scale': round(scale, 5), 'scale_src': scale_src, 'lanes': res, 'board': board, 'zones': {l: z[2] for l, z in zones.items()},
            'motion': {l: [round(float(v), 1) for v in sig[l][::3]] for l in sig}, 'motion_fps': fps / 3}


# ---------------------------------------------------------------- the scoreboard in the picture
# When the lane-time board is in the camera's view, each lane's row shows the running clock until that lane's pad
# (or button) registers, then holds the time. The frame where a row stops changing is when the console took that
# lane's time, and (that moment - the lane's console time) is where the race started in the clip - a start that
# needs no strobe and no guessing. board = {'box': [x0, y0, x1, y1] (fractions of the frame; the time digits from
# the top row to the bottom row), 'top': first lane shown in the box, 'bottom': last lane shown}.

def board_rows(ffmpeg, path, board, windows=None, low=False):
    """Per-frame change in each lane's row of the board: ({lane: array}, fps). windows: only these stretches."""
    x0, y0, x1, y1 = [float(v) for v in board['box']]
    top, bot = int(board.get('top', 1)), int(board.get('bottom', 8))
    lanes = list(range(top, bot + 1)) if bot >= top else list(range(top, bot - 1, -1))
    n, RH, RW = len(lanes), 12, 64
    fps = 30.0
    vf = 'crop=w=iw*%.5f:h=ih*%.5f:x=iw*%.5f:y=ih*%.5f,scale=%d:%d,fps=%d,format=gray' % (x1 - x0, y1 - y0, x0, y0, RW, RH * n, fps)
    size = RW * RH * n
    if windows:
        frames = {}
        for i, buf, k in _read_frames(ffmpeg, path, vf, size, windows, fps, low):
            frames[i] = (np.frombuffer(buf, np.uint8).reshape(RH * n, RW).astype(np.int16), k)
        if len(frames) < 2:
            return {}, fps
        last = max(frames) + 1
        out = {lane: np.zeros(last) for lane in lanes}
        for i, (f, k) in frames.items():
            if k == 0 or (i - 1) not in frames:
                continue
            d = np.abs(f - frames[i - 1][0])
            for j, lane in enumerate(lanes):
                out[lane][i] = d[j * RH + 2:(j + 1) * RH - 2, :].mean()
        return out, fps
    p = subprocess.Popen([ffmpeg, '-v', 'error', '-i', path, '-an', '-vf', vf, '-f', 'rawvideo', '-'], stdout=subprocess.PIPE,
                         creationflags=_flags(low))
    raw = p.stdout.read()
    p.wait()
    fr = np.frombuffer(raw, np.uint8)
    fr = fr[:len(fr) // size * size].reshape(-1, RH * n, RW).astype(np.int16)
    if len(fr) < 2:
        return {}, fps
    d = np.abs(np.diff(fr, axis=0))
    out = {}
    for i, lane in enumerate(lanes):
        band = d[:, i * RH + 2:(i + 1) * RH - 2, :]
        out[lane] = np.concatenate([[0.0], band.mean(axis=(1, 2))])
    return out, fps


def board_holds(rows, fps, hold=1.0):
    """{lane: [clip times]} - each moment a row stopped changing and stayed still for at least `hold` seconds."""
    out = {}
    k, h = 4, int(round(hold * fps))
    for lane, x in rows.items():
        if len(x) < h + k + 2:
            continue
        roll = np.array([x[max(0, i - k + 1):i + 1].max() for i in range(len(x))])
        busy = roll[roll > 0]
        if not len(busy):
            continue
        thr = max(1.5, 0.25 * float(np.percentile(roll, 95)))
        still = roll < thr
        ts, i = [], 1
        while i < len(x) - h:
            # a real hold: the row was running (changing most of the last second) and then stays still -
            # a lone blip (a keyframe in the recording) doesn't count
            if still[i] and not still[i - 1] and still[i:i + h].all() and (~still[max(0, i - int(fps)):i]).mean() >= 0.6:
                j = i
                while j > 0 and x[j] < thr:          # the last frame where the digits changed
                    j -= 1
                ts.append(round(j / fps, 3))
                while i < len(x) and still[i]:
                    i += 1
            i += 1
        out[lane] = ts
    return out


def board_start(holds, refs, tol=0.12):
    """Line the clip up from the board: the offset that puts the most lanes' holds on their console/pad times.
    refs: {lane: seconds}. Returns (start_in_clip, {lane: hold time}) or (None, {})."""
    cands = [h - r for l, r in refs.items() for h in holds.get(l, [])]
    best = (0, None)
    for o in cands:
        hit = {}
        for l, r in refs.items():
            near = [h for h in holds.get(l, []) if abs(h - (o + r)) <= tol]
            if near:
                hit[l] = min(near, key=lambda h: abs(h - (o + r)))
        if len(hit) > best[0] or (len(hit) == best[0] and best[1] and
                                   np.std([hit[l] - refs[l] for l in hit]) < np.std([best[1][l] - refs[l] for l in best[1]])):
            best = (len(hit), hit)
    need = 2 if sum(1 for l in refs if l in holds) >= 2 else 1
    if best[0] < need:
        return None, {}
    hit = best[1]
    return float(np.median([hit[l] - refs[l] for l in hit])), hit


# ---------------------------------------------------------------- the running clock on the board
# Every running lane on the board shows the race clock. The frame where its ones-of-seconds digit rolls over is the
# clock passing a whole second, so all of them sit at the same point within a second (the "phase"). The race started
# a whole number of seconds before any of them: the phase plus a rough start (good to within half a second) pins it
# to about a frame - the same thing as stopping on the board reading 3.0 and saying so, done for every heat.

def board_ticks(ffmpeg, path, board, secs=45.0, fps=30.0):
    """The running clock on the scoreboard in the picture: clip times where its ones-of-seconds digit rolls over
    (the clock passing a whole second). Returns (ticks, phase) - phase = the ticks' common position within a second."""
    x0, y0, x1, y1 = [float(v) for v in board['box']]
    top, bot = int(board.get('top', 1)), int(board.get('bottom', 8))
    n = abs(bot - top) + 1
    W = H = None
    try:                                # the picture's size, from ffmpeg itself (there may be no ffprobe beside it)
        import re as _re
        o = subprocess.run([ffmpeg, '-hide_banner', '-i', path], capture_output=True, text=True,
                           creationflags=0x08000000 if os.name == 'nt' else 0).stderr
        mm = _re.search(r'Video:.*?(\d{3,5})x(\d{3,5})', o)
        if mm:
            W, H = int(mm.group(1)), int(mm.group(2))
    except Exception:
        pass
    if not W:
        W, H = 1920, 1080
    cx, cy, w, h = int(x0 * W), int(y0 * H), max(4, int((x1 - x0) * W)), max(8, int((y1 - y0) * H))
    vf = 'crop=%d:%d:%d:%d,fps=%d,format=rgb24' % (w, h, cx, cy, fps)
    p = subprocess.run([ffmpeg, '-v', 'error', '-t', str(secs), '-i', path, '-an', '-vf', vf, '-f', 'rawvideo', '-'],
                       capture_output=True, creationflags=0x08000000 if os.name == 'nt' else 0)
    fr = np.frombuffer(p.stdout, np.uint8)
    fr = fr[:len(fr) // (w * h * 3) * w * h * 3].reshape(-1, h, w, 3)[..., 0].astype(np.float32)   # red: the digits
    if len(fr) < fps * 3:
        return [], None
    rh = h / n
    d = np.zeros((len(fr) - 1, w))
    for r in range(n):
        a, b = int(r * rh + 2), int((r + 1) * rh - 2)
        if b > a:
            d += np.abs(np.diff(fr[:, a:b, :], axis=0)).mean(axis=1)
    # each pixel column's changes; the ones digit's columns change about once a second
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
    ones = [x for x in range(w) if 0.6 <= rates[x] <= 1.6]
    if len(ones) < 2:
        return [], None
    ev = events(d[:, ones].sum(axis=1))
    ticks = [e / fps for e in ev]
    if len(ticks) < 3:
        return ticks, None
    # their common phase (circular median), and only the ticks that fit it
    ang = np.array([t % 1.0 for t in ticks]) * 2 * np.pi
    ph = (np.angle(np.mean(np.exp(1j * ang))) / (2 * np.pi)) % 1.0
    fit = [t for t in ticks if min(abs((t - ph) % 1.0), 1 - abs((t - ph) % 1.0)) < 0.08]
    if len(fit) < 3:
        return ticks, None
    res = np.array([((t - ph + 0.5) % 1.0) - 0.5 for t in fit])
    ph = (ph + float(np.median(res))) % 1.0
    return fit, round(ph, 3)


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
        mm = _re.search(r'Video:.*?(\d{3,5})x(\d{3,5})', o)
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
