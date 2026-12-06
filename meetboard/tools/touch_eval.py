"""Score touch-detection methods against hand marks (signals from touch_eval_extract.py)."""
import json
import statistics as st
import sys

import numpy as np

D = json.load(open(sys.argv[1] if len(sys.argv) > 1 else 'touch_signals.json'))


def smooth(x, k=3):
    return np.convolve(x, np.ones(k) / k, mode='same') if k > 1 else x


def window(r, lo, hi):
    t = r['t0'] + np.arange(len(r['near'])) / r['fps']
    ref = float(np.median(sorted(v for v in r['times'].values() if v)))
    exp = r['start'] + ref
    return t, (t >= exp + lo) & (t <= exp + hi), exp


def m_onset(r, lo=-2.5, hi=1.5):
    t, w, exp = window(r, lo, hi)
    x = np.array(r['near']) + np.array(r['wall'])
    q = (t > exp - 9) & (t < exp - 5)
    if w.sum() < 5 or q.sum() < 10:
        return None
    base, peak = np.median(x[q]), x[w].max()
    i = np.where(w & (x > base + 0.5 * (peak - base)))[0]
    return float(t[i[0]]) if len(i) else None


def m_argmax(key, lo=-2.5, hi=1.5, k=3):
    def f(r):
        t, w, _ = window(r, lo, hi)
        x = smooth(np.array(r['near']) + np.array(r['wall']) if key == 'sum' else np.array(r[key]), k)
        if w.sum() < 5:
            return None
        i = np.where(w)[0]
        return float(t[i[np.argmax(x[i])]])
    return f


def m_rise(key, lo=-2.5, hi=1.5, k=3):
    def f(r):
        t, w, _ = window(r, lo, hi)
        x = smooth(np.array(r[key]), k)
        dx = np.diff(x, prepend=x[0])
        i = np.where(w)[0]
        return float(t[i[np.argmax(dx[i])]]) if len(i) else None
    return f


def m_wall_vs_near(lo=-2.5, hi=1.5, k=5, frac=0.5):
    """The hand reaching the wall: wall-strip motion crossing frac of its peak while the near zone is busy."""
    def f(r):
        t, w, _ = window(r, lo, hi)
        x = smooth(np.array(r['wall']), k)
        i = np.where(w)[0]
        if not len(i):
            return None
        pk = i[np.argmax(x[i])]
        base = np.percentile(x[i], 10)
        j = [n for n in i if n <= pk and x[n] >= base + frac * (x[pk] - base)]
        return float(t[j[0]]) if j else None
    return f


METHODS = {
    'current (first big motion)': m_onset,
    'peak motion (both zones)': m_argmax('sum'),
    'peak motion at the wall strip': m_argmax('wall'),
    'peak motion near the wall': m_argmax('near'),
    'fastest rise at the wall strip': m_rise('wall'),
    'wall strip half-way up to its peak': m_wall_vs_near(),
    'wall strip 30% up to its peak': m_wall_vs_near(frac=0.3),
    'wall strip 70% up to its peak': m_wall_vs_near(frac=0.7),
    'peak at the wall strip, window -1.5..+1.0': m_argmax('wall', -1.5, 1.0),
    'peak motion (both), window -1.5..+1.0': m_argmax('sum', -1.5, 1.0),
}


def clean(r):
    pad = r['times'].get('pad')
    return pad is not None and abs((r['mark'] - r['start']) - pad) < 1.0


rows = []
for name, f in METHODS.items():
    errs, all_errs = [], []
    for r in D:
        g = f(r)
        if g is None:
            continue
        e = g - r['mark']
        all_errs.append(e)
        if clean(r):
            errs.append(e)
    if not errs:
        continue
    rows.append((st.median([abs(e) for e in errs]), name, errs, all_errs))
rows.sort()
print('%-44s %5s %8s %8s %6s %6s %6s | all lanes: within 0.2' % ('method', 'n', 'median', 'med|e|', '<0.1', '<0.2', '<0.5'))
for _, name, e, a in rows:
    print('%-44s %5d %+8.3f %8.3f %6d %6d %6d | %d/%d' % (name, len(e), st.median(e), st.median([abs(x) for x in e]),
          sum(abs(x) < .1 for x in e), sum(abs(x) < .2 for x in e), sum(abs(x) < .5 for x in e),
          sum(abs(x) < .2 for x in a), len(a)))
