A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('main.py', [
('''    for p in scored:
        rows[str(p)] = {"at": time.strftime("%Y-%m-%d %H:%M"), "rows": meetdb.event_rows(m_now, p)}''',
'''    raw = _event_raw(db, set(scored)) if scored else {}
    for p in scored:
        rows[str(p)] = {"at": time.strftime("%Y-%m-%d %H:%M"), "rows": meetdb.event_rows(m_now, p), "raw": raw.get(p, {})}'''),
('''@app.get("/api/meets/{mid}/db/stale-why/{ptr}")''',
'''# the columns that make an event's result: put back as they were when it was scored (undo the changes since)
RESULT_COLS = ["Fin_Time", "Fin_stat", "Fin_dqcode", "Fin_dqcodeSecond", "fin_dqofficial", "fin_adjuststat", "Scr_stat",
               "Fin_exh", "Pre_exh", "Fin_back1", "Fin_back2", "Fin_back3", "Fin_pad", "Fin_watch1", "Sem_watch1",
               "Pre_watch1", "Fin_heat", "Fin_lane", "Fin_place", "Fin_heatplace", "Fin_ptsplace", "Ev_score"]


def _event_raw(db, ptrs: set) -> dict:
    """{event ptr: {entry key: {column: value}}} - the result columns of those events' entries, straight from the database."""
    t = meetdb.read(db, ["Entry", "Relay"])
    out = {}
    for tab, pre in (("Entry", "E"), ("Relay", "R")):
        for r in t[tab]["rows"]:
            p = r.get("Event_ptr")
            if p not in ptrs:
                continue
            key = f"E:{p}:{r.get('Ath_no')}" if pre == "E" else f"R:{r.get('Relay_no')}"
            out.setdefault(p, {})[key] = {c: r.get(c) for c in RESULT_COLS if c in r}
    return out


def _raw_at_scoring(d: Path, ptr: int):
    """The event as it was scored: kept at scoring time, or found in the database versions (newest first)."""
    snap = (_dbinfo(d).get("score_rows") or {}).get(str(ptr)) or {}
    if snap.get("raw"):
        return snap["raw"]
    sig = ((_dbinfo(d).get("scoring") or {}).get("sigs") or {}).get(str(ptr))
    vd = _dbdir(d) / "versions"
    if not sig or not vd.exists():
        return None
    tmp = _dbdir(d) / "undo-scan.mdb"
    try:
        for v in sorted(vd.glob("*.mdb.gz"), reverse=True):
            tmp.write_bytes(gzip.decompress(v.read_bytes()))
            try:
                if meetdb.event_sig(meetdb.load(tmp), ptr) == sig:
                    return _event_raw(tmp, {ptr}).get(ptr) or None
            finally:
                meetdb.close(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    return None


@app.post("/api/meets/{mid}/db/unchange/{ptr}")
def db_unchange(mid: str, ptr: int):
    """Rescore is red: put the event's times, DQs and scratches back the way they were when it was scored."""
    d = _dir(mid)
    db = _dbfile(d)
    m = meetdb.load(db)
    v = next((x for x in m["events"] if x["ptr"] == ptr), None)
    if not v:
        raise HTTPException(404)
    raw = _raw_at_scoring(d, ptr)
    if not raw:
        raise HTTPException(409, "MeetDeck doesn't have a copy of this event from when it was scored (the database versions "
                                 "from then are gone), so it can't be put back. Fix it by hand, or Rescore it.")
    now = _event_raw(db, {ptr}).get(ptr, {})
    if set(raw) != set(now):
        added = len(set(now) - set(raw)); gone = len(set(raw) - set(now))
        raise HTTPException(409, f"Swimmers were {'added to' if added else 'removed from'} #{v['no']} since it was scored, "
                                 "so it can't simply be put back. Fix it by hand, or Rescore it.")
    ops = []
    for k, cols in raw.items():
        diff = {c: val for c, val in cols.items() if now[k].get(c) != val}
        if diff:
            e = meetdb.find(m, k)
            ops.append({"op": "update", "table": meetdb._table(e), "match": meetdb._match(e), "set": diff})
    if not ops:
        return db_get(mid)
    msg = f"Undid the changes to #{v['no']} {v['label']} since it was scored ({len(ops)} swim(s) put back)"
    _snapshot(d, "before: " + msg)
    meetdb.apply(db, ops)
    _dblog(d, msg)
    _public_auto(mid)
    return db_get(mid)


@app.get("/api/meets/{mid}/db/stale-why/{ptr}")'''),
])

patch('static/db.html', [
('''function heatState(ents) {''',
'''// right-click a red Rescore: undo the changes made since the event was scored
document.addEventListener("contextmenu", async ev => {
  const el = ev.target.closest && ev.target.closest("[data-stalewhy]"); if (!el) return;
  const p = +el.dataset.stalewhy, v = M.events.find(x => x.ptr === p);
  if (!v || eventState(v).status !== "stale") return;
  ev.preventDefault();
  let why = ""; try { const j = await (await fetch(`${API}/stale-why/${p}`)).json(); why = j.text || ""; } catch (x) {}
  if (!confirm(`Undo the changes to #${v.no} ${v.label} since it was scored?\\n\\n${why}\\n\\nIts times, DQs and scratches go back to how they were when it was scored, and it shows Scored again.`)) return;
  try { S = await api(`${API}/unchange/${p}`, J({})); toast(S.log[0]?.msg || "Put back"); show(); } catch (e) { alert(e.message); }
});
function heatState(ents) {'''),
('''data-stalewhy="${v.ptr}" title="Times, DQs or scratches changed since this race was scored">Rescore event</button>''',
'''data-stalewhy="${v.ptr}" title="Times, DQs or scratches changed since this race was scored (right-click to undo those changes)">Rescore event</button>'''),
])
print("ok")
