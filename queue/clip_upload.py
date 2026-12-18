import time,subprocess
while True:
    r=subprocess.run(['curl','-s','-m','20','-F','clips=@/home/bryan/claude/swimmeet/queue/xo.zip','http://192.168.8.243:5000/api/announce/clips'],capture_output=True,text=True)
    if '"x_opening_fri","have":true' in r.stdout.replace(' ',''):
        print(time.strftime('%H:%M'),'UPLOADED',flush=True); break
    print(time.strftime('%H:%M'),'waiting',r.stdout[:80],flush=True); time.sleep(180)
