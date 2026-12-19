#!/bin/sh
# Install the release just published on the pool PC's MeetDeck (called by release.sh).
# On only while windows/.pool-auto exists (rm it to stop). Skipped on a meet day: a meet dated today on the pool PC.
#   POOL=http://192.168.8.243:8001 windows/pool_update.sh 2026.12.06.7
cd "$(dirname "$0")/.."
[ -f windows/.pool-auto ] || exit 0
POOL="${POOL:-$(cat windows/.pool-auto 2>/dev/null | head -1)}"
POOL="${POOL:-http://192.168.8.243:8001}"
WANT="$1"
cur=$(curl -s -m 8 "$POOL/api/version" | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])" 2>/dev/null)
[ -n "$cur" ] || { echo "Pool PC: not reachable ($POOL) - not updated"; exit 0; }
today=$(TZ=America/Denver date +%Y-%m-%d)
# a meet on now: dated today, or a multi-day meet that started in the last 2 days
if curl -s -m 8 "$POOL/api/meets" | python3 -c "import json,sys,datetime as d; t=d.date.fromisoformat('$today'); sys.exit(0 if any(0 <= (t - d.date.fromisoformat(str(m.get('date') or '')[:10])).days <= 2 for m in json.load(sys.stdin) if str(m.get('date') or '')[:10]) else 1)" 2>/dev/null; then
  echo "Pool PC: a meet is dated today - not updated (still $cur)"; exit 0
fi
[ "$cur" = "$WANT" ] && { echo "Pool PC: already on $WANT"; exit 0; }
# GitHub's "latest" can lag the release by a few seconds
for i in 1 2 3 4 5 6; do
  avail=$(curl -s -m 20 "$POOL/api/update?fresh=1" | python3 -c "import json,sys; d=json.load(sys.stdin); print((d.get('latest') or {}).get('version',''))" 2>/dev/null)
  [ "$avail" = "$WANT" ] && break
  sleep 10
done
[ "$avail" = "$WANT" ] || { echo "Pool PC: doesn't see $WANT yet (sees '$avail') - not updated"; exit 0; }
r=$(curl -s -m 320 -X POST "$POOL/api/update/install")
echo "Pool PC: $cur -> $WANT: $r"
for i in $(seq 1 30); do
  sleep 4
  now=$(curl -s -m 4 "$POOL/api/version" | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])" 2>/dev/null)
  [ "$now" = "$WANT" ] && { echo "Pool PC: running $WANT"; exit 0; }
done
echo "Pool PC: installed, but it hasn't answered on $WANT yet - check it"
