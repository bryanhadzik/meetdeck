import sys; sys.path.insert(0,'/app'); import meetdb
m=meetdb.load(sys.argv[1]); A=m['athletes']
want={161:'Angus',153:'Moho',157:'Florence',160:'Sellers',150:'Bradley',151:'VanWagoner',162:'Barraclough',139:'Rogers',155:'Porter',158:'VanWagoner',136:'Bigler',143:'DeBerard',166:'Despain',145:'Hermann',146:'Frederick',163:"O'Brien",140:'Hacking',141:'Lyman',142:'Anderson',149:'Porter',167:'McKee',159:'Petrasova',154:'Downard',144:'Melendez',137:'Keel',165:'Timothy'}
bad=[(k,v,A.get(k,A.get(str(k),{})).get('last')) for k,v in want.items() if A.get(k,A.get(str(k),{})).get('last','').replace(' ','').lower()!=v.replace(' ','').lower()]
E={e['key']:e for e in m['entries']}
for k in ['R:70','R:72','R:61','R:63','R:64','R:68','R:69','R:74','R:73']:
    e=E.get(k)
    if not e: bad.append((k,'missing'))
    else: print(k,'event',e['event'],e['ltr'],e['team'])
ptrs=sorted({e['event'] for e in m['entries'] if (e['kind']!='R' and e['ath'] in (161,153,157,160)) or e['key'] in ('R:70','R:72','R:61','R:63','R:64','R:68','R:69','R:74','R:73','R:65')})
import json; print('PTRS',json.dumps(ptrs))
print('BAD',bad); sys.exit(1 if bad else 0)
