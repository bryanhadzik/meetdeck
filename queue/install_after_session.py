#!/usr/bin/env python3
"""Install the newest MeetDeck release on the pool PC once the meet has gone quiet:
no new heat clip recorded for 20 minutes (and no heat being recorded). Gives up at 22:45 (internet off at 23:00)."""
import json, time, urllib.request, subprocess, datetime
P = 'http://192.168.8.243:8001'
B = 'http://192.168.8.243:5000'
def get(u, t=20):
    return json.load(urllib.request.urlopen(u, timeout=t))
while True:
    now = datetime.datetime.now()
    if now.hour == 22 and now.minute >= 45 or now.hour >= 23:
        print(time.strftime('%H:%M'), 'too late tonight - not installed', flush=True); break
    try:
        v = get(B + '/api/video')
        last = max([c.get('rec_end') or 0 for c in v.get('recent') or []] + [0])
        quiet = time.time() - last
        rec = v.get('recording') or v.get('current')
        print(time.strftime('%H:%M'), 'quiet for %d min' % (quiet // 60), flush=True)
        if quiet > 20 * 60 and not rec:
            want = get(P + '/api/update?fresh=1', 30).get('latest', {}).get('version')
            cur = get(P + '/api/version').get('version')
            if want and want != cur:
                r = urllib.request.urlopen(urllib.request.Request(P + '/api/update/install', data=b'', method='POST'), timeout=320).read()
                print(time.strftime('%H:%M'), 'install', cur, '->', want, r[:100], flush=True)
                for _ in range(40):
                    time.sleep(4)
                    try:
                        if get(P + '/api/version', 5).get('version') == want:
                            print(time.strftime('%H:%M'), 'running', want, flush=True); break
                    except Exception:
                        pass
            else:
                print('already on', cur, flush=True)
            break
    except Exception as e:
        print(time.strftime('%H:%M'), 'error', e, flush=True)
    time.sleep(120)
