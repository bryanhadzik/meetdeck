#!/bin/bash
while pgrep -f release_after_detect.sh >/dev/null; do sleep 20; done
sleep 30
curl -s -m 300 -X POST http://192.168.8.243:8001/api/meets/7de83cd5/public/publish -H 'Content-Type: application/json' -d '{}' | head -c 300
