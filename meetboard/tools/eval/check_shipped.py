import json, statistics as st, numpy as np, sys
sys.path.insert(0, '/src')
import video_detect as V
D=json.load(open('/out/touch_signals.json'))
e=[];rows=[]
for r in D:
    t=r['t0']+np.arange(len(r['near']))/r['fps']
    g=V._touch(np.array(r['near']), t, r['start'], {k: v for k, v in r['times'].items() if v})
    clean = r['times'].get('pad') is not None and abs((r['mark']-r['start'])-r['times']['pad'])<1
    d=None if g is None else round(g-r['mark'],2); rows.append(d)
    if clean and d is not None: e.append(d)
print('clean', len(e), 'median miss', round(st.median([abs(x) for x in e]),3), '<0.1', sum(abs(x)<.1 for x in e), '<0.2', sum(abs(x)<.2 for x in e), '<0.5', sum(abs(x)<.5 for x in e))
print('all lanes:', rows)
