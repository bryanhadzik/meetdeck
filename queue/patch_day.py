A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:100])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('main.py', [
('''    """Printable reports laid out like Meet Manager's: heatsheet (Meet Program), referee program, timer sheets."""
    import heatsheet
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    m = meetdb.load(db)
    licensee = _report_header(d)''',
'''    """Printable reports laid out like Meet Manager's: heatsheet (Meet Program), referee program, timer sheets.
    day: a multi-day meet - only that day's events (0 = every day)."""
    import heatsheet
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    m = meetdb.load(db)
    licensee = _report_header(d)
    if day and kind in DAY_KINDS:
        m = _one_day(m, int(day))
        if not m["events"]:
            raise HTTPException(400, f"No events on day {day}")'''),
('''PRINT_GUARD_OPS = {''',
'''DAY_KINDS = {"heatsheet", "psych", "referee", "referee3a", "referee3b", "timer", "timerqr", "relayslips", "relayblank", "awards"}


def _one_day(m, day: int) -> dict:
    """The meet cut down to one day's events (and their entries and sessions), for printing one day."""
    keep = {v["ptr"] for v in m["events"] if int(v.get("day") or 1) == day}
    out = dict(m)
    out["events"] = [v for v in m["events"] if v["ptr"] in keep]
    out["entries"] = [e for e in m["entries"] if e["event"] in keep]
    if m.get("sessions"):
        out["sessions"] = [dict(s, items=[it for it in s.get("items") or [] if it.get("event") in keep])
                           for s in m["sessions"] if any(it.get("event") in keep for it in s.get("items") or [])]
    return out


PRINT_GUARD_OPS = {'''),
])

patch('static/db.html', [
# one Day choice at the top of the Print menu (multi-day meets only)
('''      <div class="pgrp">Heat sheets <span class="muted">before the meet</span></div>''',
'''      <div class="prow hidden" id="prDayRow" style="border-bottom:1px solid var(--line);padding-bottom:6px;margin-bottom:4px"><span><b>Print for</b> <span class="muted" style="font-size:11px">(a multi-day meet: one day's sessions)</span></span>
        <select id="prDay" title="Heat sheets, referee programs, timer sheets, relay cards and awards for one day of the meet, or every day"></select></div>
      <div class="pgrp">Heat sheets <span class="muted">before the meet</span></div>'''),
('''  { const days = [...new Set(M.events.filter(v => v.ind_rel === "R").map(v => v.day || 1))].sort((a, b) => a - b), sel = $("#prRelDay"), cur = sel.value;''',
'''  { const days = [...new Set(M.events.map(v => v.day || 1))].sort((a, b) => a - b), sel = $("#prDay"), cur = sel.value;
    const dn = d => { const t = new Date((M.meet.start || "") + "T12:00"); if (isNaN(t)) return `Day ${d}`; t.setDate(t.getDate() + d - 1); return `Day ${d} - ${t.toLocaleDateString(undefined, {weekday: "long", month: "numeric", day: "numeric"})}`; };
    const o = `<option value="0">Every day</option>` + days.map(d => `<option value="${d}">${dn(d)}</option>`).join("");
    $("#prDayRow").classList.toggle("hidden", days.length < 2);
    if (sel.dataset.o !== o) {
      // first time: today's day of the meet when it's on now, else every day
      let today = 0; const s = new Date((M.meet.start || "") + "T00:00"); if (!isNaN(s)) { const k = Math.floor((Date.now() - s) / 864e5) + 1; if (days.includes(k)) today = k; }
      sel.innerHTML = o; sel.dataset.o = o; sel.value = cur && [...sel.options].some(x => x.value === cur) ? cur : String(today);
    } }
  { const days = [...new Set(M.events.filter(v => v.ind_rel === "R").map(v => v.day || 1))].sort((a, b) => a - b), sel = $("#prRelDay"), cur = sel.value;'''),
('''    sel.classList.toggle("hidden", days.length < 2);
    if (sel.dataset.o !== o) { sel.innerHTML = o; sel.dataset.o = o; sel.value = cur && [...sel.options].some(x => x.value === cur) ? cur : "0"; } }''',
'''    sel.classList.add("hidden");               // the Print for (day) choice at the top covers relay slips too
    if (sel.dataset.o !== o) { sel.innerHTML = o; sel.dataset.o = o; sel.value = cur && [...sel.options].some(x => x.value === cur) ? cur : "0"; } }'''),
('''function relayArgs(kind) {
  if (kind === "relayslips") { const v = $("#prRelBy").value || "team", day = +$("#prRelDay").value || 0;''',
'''const DAYK = ["heatsheet", "psych", "referee", "referee3a", "referee3b", "timer", "timerqr", "relayslips", "relayblank", "awards"];
function relayArgs(kind) {
  const day = DAYK.includes(kind) && !$("#prDayRow").classList.contains("hidden") ? +$("#prDay").value || 0 : 0;
  const a = relayArgs0(kind);
  return day ? {...a, day} : a;
}
function relayArgs0(kind) {
  if (kind === "relayslips") { const v = $("#prRelBy").value || "team", day = +$("#prDay").value || 0;'''),
])
print('ok')
