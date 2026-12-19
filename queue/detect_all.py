import json, time, urllib.request
B = 'http://192.168.8.243:5000'
P = 'http://192.168.8.243:8001/api/meets/7de83cd5'
def get(u, t=20):
    return json.load(urllib.request.urlopen(u, timeout=t))
def post(u, b, t=60):
    return json.load(urllib.request.urlopen(urllib.request.Request(u, data=json.dumps(b).encode(), headers={'Content-Type': 'application/json'}), timeout=t))
clips = sorted(c['file'] for c in get(B + '/api/video')['recent'] if c['file'].startswith('20261218/'))
print(len(clips), 'clips', flush=True)
for f in clips:
    try:
        post(B + '/api/video/detect', {'file': f})
    except Exception as e:
        print(f, 'detect error', e, flush=True); continue
    for _ in range(90):
        time.sleep(5)
        i = get(B + '/api/video/clipinfo?file=' + f)
        if not i.get('detecting'):
            break
    D = i.get('detect') or {}
    print(f, D.get('error') or '', D.get('start_src'), D.get('scale'), D.get('scale_src'),
          sorted((l, v.get('diff')) for l, v in (D.get('lanes') or {}).items()), flush=True)
try:
    print('sync', post(P + '/db/video/sync', {}, 120), flush=True)
except Exception as e:
    print('sync error', e, flush=True)
print('DONE', flush=True)
