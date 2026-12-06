import json, numpy as np
D=json.load(open('/out/touch_signals.json'))
def clean(r):
    p=r['times'].get('pad'); return p is not None and abs((r['mark']-r['start'])-p)<1
offs=np.round(np.arange(-4,2.01,0.2),1)
for key in ('near','wall'):
    M=[]
    for r in D:
        if not clean(r): continue
        x=np.array(r[key]); x=(x-np.median(x))/(np.percentile(x,95)-np.median(x)+1e-6)
        t=r['t0']+np.arange(len(x))/r['fps']
        M.append([x[np.argmin(abs(t-(r['mark']+o)))] for o in offs])
    M=np.array(M)
    print(key, 'mean normalized motion by time from your mark (s):')
    print('  '+' '.join('%5.1f'%o for o in offs)); print('  '+' '.join('%5.2f'%v for v in M.mean(0)))
    print('  per-lane peak offset:',[float(offs[np.argmax(m)]) for m in M])
