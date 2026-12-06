import json, numpy as np, statistics as st, itertools
D=json.load(open('/out/touch_signals.json'))
def clean(r):
    p=r['times'].get('pad'); return p is not None and abs((r['mark']-r['start'])-p)<1
def sm(x,k): return np.convolve(x,np.ones(k)/k,mode='same') if k>1 else x
def lull_rise(r, key, lo, hi, frac, k, rise_span):
    x = np.array(r['near'])+np.array(r['wall']) if key=='sum' else np.array(r[key])
    x = sm(x,k); t=r['t0']+np.arange(len(x))/r['fps']
    ref=float(np.median([v for v in r['times'].values() if v])); exp=r['start']+ref
    w=np.where((t>=exp+lo)&(t<=exp+hi))[0]
    if len(w)<5: return None
    m=w[np.argmin(x[w])]
    after=np.where((t>t[m])&(t<=t[m]+rise_span))[0]
    if not len(after): return None
    pk=after[np.argmax(x[after])]
    thr=x[m]+frac*(x[pk]-x[m])
    j=[i for i in after if i<=pk and x[i]>=thr]
    return float(t[j[0]]) if j else None
res=[]
for key,lo,hi,frac,k,rs in itertools.product(('sum','wall','near'),(-2.0,-1.5,-1.0),(0.5,1.0),(0.2,0.3,0.5),(3,5,7),(1.0,1.5)):
    e=[];a=[]
    for r in D:
        g=lull_rise(r,key,lo,hi,frac,k,rs)
        if g is None: continue
        a.append(g-r['mark'])
        if clean(r): e.append(g-r['mark'])
    if len(e)<16: continue
    res.append((st.median([abs(x) for x in e]), sum(abs(x)<.2 for x in e), key,lo,hi,frac,k,rs, st.median(e), sum(abs(x)<.1 for x in e), len(e), sum(abs(x)<.2 for x in a), len(a)))
res.sort(key=lambda r:(-r[1],r[0]))
print('med|e|  <0.2  zone lo hi frac smooth span | median  <0.1  n | all lanes <0.2')
for r in res[:12]: print('%.3f  %2d   %-4s %4.1f %4.1f %.1f %d %.1f | %+.3f %2d %2d | %d/%d'%r)
print('--- chosen: near, -1.5..+0.5, half-way, smooth 7, span 1.0, +0.10 s')
e=[];rows=[]
for r in D:
    g=lull_rise(r,'near',-1.5,0.5,0.5,7,1.0)
    if g is None: rows.append((r['event'],r['heat'],r['lane'],None)); continue
    g+=0.10; rows.append((r['event'],r['heat'],r['lane'],round(g-r['mark'],2), clean(r)))
    if clean(r): e.append(g-r['mark'])
print('clean n',len(e),'med|e|',round(st.median([abs(x) for x in e]),3),'<0.1',sum(abs(x)<.1 for x in e),'<0.2',sum(abs(x)<.2 for x in e),'<0.3',sum(abs(x)<.3 for x in e),'<0.5',sum(abs(x)<.5 for x in e))
print(rows)
print('--- with a second search near the watches when pad and watches disagree')
def strength(r, g, key='near', k=7):
    x=sm(np.array(r[key]),k); t=r['t0']+np.arange(len(x))/r['fps']
    i=int(np.argmin(abs(t-g))); lo=x[max(0,i-int(1.2*r['fps'])):i+1].min(); hi=x[i:i+int(1.0*r['fps'])].max()
    return (hi-lo)/(lo+1.0)
def detect2(r):
    ts=r['times']; anchors=[float(np.median([v for v in ts.values() if v]))]
    w=[v for k,v in ts.items() if k.startswith('watch') and v]
    if w and ts.get('pad') and abs(np.mean(w)-ts['pad'])>0.5: anchors.append(float(np.mean(w)))
    best=None
    for a in anchors:
        rr=dict(r); rr['times']={'x':a}
        g=lull_rise(rr,'near',-1.5,0.5,0.5,7,1.0)
        if g is None: continue
        s=strength(r,g)
        if best is None or s>best[0]: best=(s,g+0.10)
    return best[1] if best else None
e=[];rows=[]
for r in D:
    g=detect2(r)
    rows.append((r['event'],r['heat'],r['lane'],None if g is None else round(g-r['mark'],2)))
    if g is not None and clean(r): e.append(g-r['mark'])
print('clean med|e|',round(st.median([abs(x) for x in e]),3),'<0.2',sum(abs(x)<.2 for x in e),'<0.5',sum(abs(x)<.5 for x in e),'of',len(e))
print([x for x in rows if x[:3] in [(11,4,7),(12,3,7),(17,1,6),(12,5,4),(12,5,5)]])
