import json,urllib.request,urllib.error,time,subprocess
M='http://192.168.8.243:8001/api/meets/7de83cd5'
def post(path,body,t=90):
    return json.load(urllib.request.urlopen(urllib.request.Request(M+path,data=json.dumps(body).encode(),headers={'Content-Type':'application/json'}),timeout=t))
ops=[("scratch_athlete",{"ath":a}) for a in (161,153,157,160)]+[("scratch",{"key":"R:74"}),("scratch",{"key":"R:73"}),
("legs",{"key":"R:70","legs":[150,151,162,139]}),("legs",{"key":"R:72","legs":[155,158,136,143]}),
("legs",{"key":"R:61","legs":[166,145,146,163]}),("legs",{"key":"R:63","legs":[140,141,142,149]}),
("legs",{"key":"R:64","legs":[167,146,159,163]}),("legs",{"key":"R:68","legs":[150,154,162,144]}),
("legs",{"key":"R:69","legs":[137,165,136,151]})]
while True:
    try:
        urllib.request.urlopen(M.rsplit('/',1)[0],timeout=10); break
    except Exception as e:
        print(time.strftime('%H:%M'),'waiting:',str(e)[:80],flush=True); time.sleep(180)
urllib.request.urlretrieve(M+'/db/backup','/tmp/uhs_fresh.zip')
subprocess.run('rm -rf /tmp/uhs_fresh && python3 -c "import zipfile;zipfile.ZipFile(\'/tmp/uhs_fresh.zip\').extractall(\'/tmp/uhs_fresh\')" && docker exec swimmeet rm -rf /tmp/uhs_fresh; docker cp /tmp/uhs_fresh swimmeet:/tmp/ && docker cp ~/claude/swimmeet/queue/uhs_check.py swimmeet:/tmp/',shell=True)
r=subprocess.run('docker exec swimmeet sh -c "python /tmp/uhs_check.py \\"$(find /tmp/uhs_fresh -name *.mdb | head -1)\\""',shell=True,capture_output=True,text=True)
print(r.stdout,r.stderr,flush=True)
if r.returncode: print('ABORT: names/keys do not match fresh backup',flush=True); raise SystemExit(1)
ptrs=json.loads([l for l in r.stdout.splitlines() if l.startswith('PTRS')][0][5:])
for op,args in ops:
    try:
        res=post('/db/op',{"op":op,"args":args}); print(time.strftime('%H:%M'),'OK',op,args,flush=True)
    except urllib.error.HTTPError as e:
        print(time.strftime('%H:%M'),'REFUSED',op,args,e.code,e.read()[:200],flush=True)
r=post('/db/reseed',{"ptrs":ptrs},180); print('RESEED',json.dumps(r)[:500],flush=True)
r=post('/db/score',{"method":"champ","ind_max":4,"rel_max":1,"fastest":False,"settings_only":True},90); print('SCORING',json.dumps(r)[:300],flush=True)
r=post('/meetboard/send',{},60); print('SENT',json.dumps(r)[:200],flush=True)
print('DONE',flush=True)
