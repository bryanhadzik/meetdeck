A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('public_results.py', [
('''def build(m: dict, scoring: dict | None = None, store=None, only: set | None = None, splits: dict | None = None) -> dict:''',
'''def build(m: dict, scoring: dict | None = None, store=None, only: set | None = None, splits: dict | None = None,
          recs: dict | None = None) -> dict:'''),
('''            sp = split_points(splits.get(r.get("key"), []), r["time_v"], v.get("dist") or 0) \\''',
'''            nr = ((recs or {}).get(v["ptr"]) or {}).get("broken", {}).get(r.get("key"))
            if nr:
                out[-1]["rec"] = nr
            sp = split_points(splits.get(r.get("key"), []), r["time_v"], v.get("dist") or 0) \\'''),
('''        ev = {"no": v["no"], "label": v["label"], "rows": out, "sig": sig, "state": lines}''',
'''        ev = {"no": v["no"], "label": v["label"], "rows": out, "sig": sig, "state": lines}
        if (recs or {}).get(v["ptr"], {}).get("lines"):
            ev["recs"] = recs[v["ptr"]]["lines"]'''),
])

patch('main.py', [
('''    doc = public_results.build(m_, sc_, _usc if _settings().get("usc_on", True) else None, only=only, splits=sp_)''',
'''    try:
        recs_ = _public_records(d, m_)
    except Exception as x:                 # records are extra too
        print("public records:", x)
        recs_ = None
    doc = public_results.build(m_, sc_, _usc if _settings().get("usc_on", True) else None, only=only, splits=sp_, recs=recs_)'''),
('''def _public_doc(mid: str, stream: bool = True) -> dict:''',
'''POOL_REC = re.compile(r"\\bPAC\\b|pratt", re.I)        # the pool record (Pratt Aquatic Center) - the one the phone page shows


def _public_records(d: Path, m: dict) -> dict:
    """{event ptr: {lines: [{tag, time, who, year}], broken: {entry key: "New pool record"}}} for the phone results page."""
    sexof = lambda g: {"G": "F", "W": "F", "B": "M"}.get((g or "").upper()[:1], (g or "").upper()[:1])
    recs = [r for r in _program_records(d) if POOL_REC.search(r.get("name") or "")]
    out = {}
    for v in m["events"]:
        mine = [r for r in recs if sexof(r["gender"]) == sexof(v.get("gender")) and int(r["dist"] or 0) == int(v["dist"] or 0)
                and r["stroke"] == v["stroke"] and r["indrel"] == (v.get("ind_rel") or "I")]
        if mine:
            r = min(mine, key=lambda r: r["time"])
            who = r.get("holder") or (r.get("team") + (f" ({r['relay_names']})" if r.get("relay_names") else "") if r.get("team") else r.get("relay_names") or "")
            out[v["ptr"]] = {"lines": [{"tag": "Pratt Aquatic Center record", "time": round(r["time"], 2), "who": who,
                                        "year": str(r.get("year") or "")}], "broken": {}}
    for b in _records_broken(d, m):
        if POOL_REC.search(b.get("tag") or ""):
            out.setdefault(b["event"], {"lines": [], "broken": {}})["broken"][b["key"]] = \\
                "Ties the Pratt Aquatic Center record" if b.get("tie") else "New Pratt Aquatic Center record"
    return out


def _public_doc(mid: str, stream: bool = True) -> dict:'''),
])

patch('static/public-results.html', [
('''      <div class="rows">${done ? stateLines(v) + watchLine(v)''',
'''      <div class="rows">${recLines(v)}${done ? stateLines(v) + watchLine(v)'''),
('''function stateLines(v) {''',
'''// the pool record (Pratt Aquatic Center) for the event
function recLines(v) {
  if (!v.recs || !v.recs.length) return "";
  return `<div class="sl">${v.recs.map(x => `<div>${esc(x.tag)} <b>${ft(x.time)}</b>${x.who ? ` ${esc(x.who)}` : ""}${x.year ? ` (${esc(x.year)})` : ""}</div>`).join("")}</div>`;
}
function stateLines(v) {'''),
('''${r.dqtxt ? `<div class="legs dq">${esc(r.dqtxt)}</div>` : ""}${stateRow(r)}</div>''',
'''${r.dqtxt ? `<div class="legs dq">${esc(r.dqtxt)}</div>` : ""}${r.rec ? `<div class="st"><span class="chip rec">${esc(r.rec)}</span></div>` : ""}${stateRow(r)}</div>'''),
('''.chip.pb{''',
'''.chip.rec{background:color-mix(in srgb,#d4a017 22%,transparent);color:#a07400}
.chip.pb{'''),
])
print("ok")
