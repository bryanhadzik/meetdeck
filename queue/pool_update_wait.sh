#!/bin/bash
cd ~/claude/swimmeet
until curl -s -m 10 -o /dev/null http://192.168.8.243:8001/; do sleep 180; done
sleep 60
windows/pool_update.sh 2026.12.17.29; echo "rc=$? $(date +%H:%M)"
