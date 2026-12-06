"""Pull per-lane motion signals around each hand-marked touch (from meet-board's /api/video/marks and its clip URL)
so touch-detection methods can be compared with the marks offline. Writes touch_signals.npz-style JSON."""
import json
import subprocess
import sys
import urllib.parse
import urllib.request

import numpy as np

import video_detect as V

BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://192.168.8.243:5000'
OUT = sys.argv[2] if len(sys.argv) > 2 else 'touch_signals.json'
PRE, POST = 14.0, 6.0


def signals(url, t0, dur, zones, fps=30):
    p = subprocess.run(['ffmpeg', '-v', 'error', '-ss', '%.2f' % t0, '-i', url, '-t', '%.2f' % dur, '-an', '-vf',
                        'fps=%d,scale=%d:%d,format=gray' % (fps, V.AW, V.AH), '-f', 'rawvideo', '-'], capture_output=True)
    n = V.AW * V.AH
    a = np.frombuffer(p.stdout, np.uint8)
    k = len(a) // n
    fr = a[:k * n].reshape(k, V.AH, V.AW).astype(np.int16)
    out = {}
    for lane, (mn, mw, _) in zones.items():
        near, wall = [], []
        for i in range(k):
            if i < V.LAG:
                near.append(0.0); wall.append(0.0); continue
            d = np.abs(fr[i] - fr[i - V.LAG])
            near.append(float(d[mn].mean())); wall.append(float(d[mw].mean()))
        out[lane] = {'near': near, 'wall': wall}
    return out, fps


marks = json.load(urllib.request.urlopen(BASE + '/api/video/marks', timeout=30))
res = []
for c in marks:
    url = BASE + '/api/video/clip/' + urllib.parse.quote(c['file'])
    zones = V.lane_zones(c['geom'])
    start = c['start_fixed'] if c['start_fixed'] is not None else c['start_in_clip']
    for lane, m in c['marks'].items():
        t_mark = m['clip_t']
        t0 = max(0.0, t_mark - PRE)
        sig, fps = signals(url, t0, PRE + POST, {int(lane): zones[int(lane)]})
        ref = (c['refs'] or {}).get(lane, {}).get('times', {})
        res.append({'event': c['event'], 'heat': c['heat'], 'lane': int(lane), 'start': start, 't0': t0, 'fps': fps,
                    'mark': t_mark, 'detected': c['detected'].get(lane), 'times': ref,
                    'near': sig[int(lane)]['near'], 'wall': sig[int(lane)]['wall']})
        print(c['event'], c['heat'], lane, len(sig[int(lane)]['near']), 'frames', flush=True)
json.dump(res, open(OUT, 'w'))
print('wrote', OUT, len(res))
