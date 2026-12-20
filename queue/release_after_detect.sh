#!/bin/bash
# Wait for the pool meet board's "find touches in today's heats" run to finish, then release and install on the pool PC.
B=http://192.168.8.243:5000; P=http://192.168.8.243:8001
cd ~/claude/swimmeet
for i in $(seq 1 240); do
  r=$(curl -s -m 10 $B/api/video/detect-day)
  echo "$(date +%T) $r"
  echo "$r" | grep -q '"running":false' && break
  sleep 30
done
windows/release.sh "Video timing: checking heats at the top, lanes/strobe/scoreboard marking at the bottom" > /tmp/rel42.log 2>&1
V=$(grep -o 'Released MeetDeck [0-9.]*' /tmp/rel42.log | awk '{print $3}'); echo "V=$V"; [ -z "$V" ] && exit 1
for i in 1 2 3 4 5 6; do a=$(curl -s -m 20 "$P/api/update?fresh=1" | python3 -c "import json,sys;print((json.load(sys.stdin).get('latest') or {}).get('version',''))"); [ "$a" = "$V" ] && break; sleep 10; done
for t in 1 2 3; do r=$(curl -s -m 320 -X POST $P/api/update/install); echo "$r" | head -c 150; echo "$r" | grep -q '"ok":true' && break; sleep 20; done
for i in $(seq 1 40); do sleep 4; v=$(curl -s -m 4 $P/api/version | python3 -c "import json,sys;print(json.load(sys.stdin)['version'])" 2>/dev/null); [ "$v" = "$V" ] && { echo " pool running $v"; break; }; done
