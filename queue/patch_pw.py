A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:100])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('main.py', [
# ---- the confirm header, for the "already printed" warning
('''@app.middleware("http")
async def _settings_cors(request: Request, call_next):''',
'''import contextvars
_CONFIRM_PRINTED = contextvars.ContextVar("confirm_printed", default=False)


@app.middleware("http")
async def _printed_confirm(request: Request, call_next):
    """X-Confirm-Printed: the operator saw the "already printed" warning and went ahead."""
    _CONFIRM_PRINTED.set(request.headers.get("x-confirm-printed") == "1")
    return await call_next(request)


# ---- printed sheets: a change that makes a printed heat sheet / referee program / timer sheets / relay cards out of
# date asks first ("already printed" warning); once confirmed they're marked to reprint until they're printed again
PRINT_DOCS = {"heatsheet": ("heatsheet", "Heat sheets"), "referee": ("referee", "Referee program"),
              "referee3a": ("referee", "Referee program"), "referee3b": ("referee", "Referee program"),
              "timer": ("timer", "Timer sheets"), "timerqr": ("timer", "Timer sheets"),
              "lanes": ("lanes", "Lane assignments"), "relayslips": ("relayslips", "Relay cards")}
DOC_NAMES = {v[0]: v[1] for v in PRINT_DOCS.values()}


def _mark_printed(d, kind: str):
    if kind not in PRINT_DOCS:
        return
    mt = _meta(d)
    pd = dict(mt.get("printed_docs") or {})
    pd[PRINT_DOCS[kind][0]] = {"at": time.strftime("%Y-%m-%d %H:%M")}
    mt["printed_docs"] = pd
    _save(d, mt)


def _guard_printed(d, m, ptrs=None, relay=True):
    """Before a change to heats, lanes, swimmers or relays: if sheets showing it were printed (and aren't already
    marked to reprint), refuse with the warning unless the operator confirmed. ptrs: the events it touches (None =
    any); events already swum don't count - their paper is used. relay: it touches relays (relay cards)."""
    import reseed
    mt = _meta(d)
    pd = mt.get("printed_docs") or {}
    live = [k for k, v in pd.items() if not v.get("stale") and (k != "relayslips" or relay)]
    if not live:
        return
    if ptrs is not None:
        ptrs = [p for p in ptrs if not reseed.swum(m, p)]
        if not ptrs:
            return
    names = [DOC_NAMES.get(k, k) for k in live]
    txt = ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
    if not _CONFIRM_PRINTED.get():
        raise HTTPException(409, {"printed": f"{txt} {'have' if len(names) > 1 or txt.endswith('s') else 'has'} been printed. "
                                             f"Making this change will make the printed copies out of date, and they will need "
                                             f"to be reprinted.\\n\\nMake the change anyway?"})
    pd = dict(pd)
    for k in live:
        pd[k] = {**pd[k], "stale": time.strftime("%Y-%m-%d %H:%M")}
    mt["printed_docs"] = pd
    _save(d, mt)


def _op_scope(m, op, args):
    """(events the change touches or None for any, touches relays) for the printed-sheets warning."""
    evs = {v["ptr"]: v for v in m["events"]}
    try:
        if args.get("key"):
            e = meetdb.find(m, args["key"])
            return [e["event"]], e["kind"] == "R"
        if args.get("ptr") is not None:
            p = int(args["ptr"])
            return [p], (evs.get(p) or {}).get("ind_rel") == "R"
        if args.get("ath") is not None:
            a = int(args["ath"])
            es = [e for e in m["entries"] if (e["kind"] != "R" and e.get("ath") == a) or (e["kind"] == "R" and a in (e.get("legs") or []))]
            return sorted({e["event"] for e in es}), any(e["kind"] == "R" for e in es)
    except Exception:
        pass
    return None, True


PRINT_GUARD_OPS = {"scratch", "scratch_athlete", "move", "seed", "add_entry", "delete", "legs", "insert_heat", "close_heats",
                   "exh", "exh_athlete", "athlete", "team"}


@app.middleware("http")
async def _settings_cors(request: Request, call_next):'''),
# ---- db_op: ask first
('''    m = meetdb.load(db)
    args = dict(body.get("args", {}))
    raw = args.pop("raw", None)            # the console's whole reply for a heat, kept beside the meet''',
'''    m = meetdb.load(db)
    args = dict(body.get("args", {}))
    if body.get("op") in PRINT_GUARD_OPS:
        _guard_printed(d, m, *_op_scope(m, body.get("op"), args))
    raw = args.pop("raw", None)            # the console's whole reply for a heat, kept beside the meet'''),
# ---- reseed / apply seeding: ask first
('''    order, lanes, skip = _reseed_ctx(d, m)
    ptrs = [int(p) for p in body.get("ptrs") or []]
    all_ops, done, moved = [], [], 0''',
'''    order, lanes, skip = _reseed_ctx(d, m)
    ptrs = [int(p) for p in body.get("ptrs") or []]
    _guard_printed(d, m, ptrs, any(v.get("ind_rel") == "R" for v in m["events"] if v["ptr"] in ptrs))
    all_ops, done, moved = [], [], 0'''),
('''    if _meet_started(meetdb.load(_dbfile(d))):
        raise HTTPException(409, STARTED_MSG)
    ptrs = body.get("ptrs")
    msg = _push_seeding(''',
'''    if _meet_started(meetdb.load(_dbfile(d))):
        raise HTTPException(409, STARTED_MSG)
    ptrs = body.get("ptrs")
    _guard_printed(d, meetdb.load(_dbfile(d)), [int(x) for x in ptrs] if ptrs else None)
    msg = _push_seeding('''),
# ---- printing records it (Print now, Print..., PDF); Preview doesn't
('''              skip: int = 0, events: str = ""):''',
'''              skip: int = 0, events: str = "", mark: int = 0):'''),
('''    _activity(d, f"print_{kind}")
    disp = "attachment" if download else "inline"''',
'''    _activity(d, f"print_{kind}")
    if mark:                            # printed (or saved as a PDF to print) - not a Preview
        _mark_printed(d, kind)
    disp = "attachment" if download else "inline"'''),
('''                  skip=int(body.get("skip") or 0), events=str(body.get("events") or ""))''',
'''                  skip=int(body.get("skip") or 0), events=str(body.get("events") or ""), mark=1)'''),
])

patch('static/db.html', [
# ---- api(): the printed warning is a confirm, then the same request again
('''async function api(url, opt) {
  const r = await fetch(url, opt);
  if (!r.ok) { let t = await r.text(); try { t = JSON.parse(t).detail || t; } catch (e) {} throw new Error(t); }''',
'''async function api(url, opt, again) {
  const r = await fetch(url, opt);
  if (!r.ok) { let t = await r.text(); try { t = JSON.parse(t).detail || t; } catch (e) {}
    if (r.status === 409 && t && typeof t === "object" && t.printed && !again) {    // sheets already printed: ask first
      if (!confirm(t.printed)) throw new Error("Not changed - the printed sheets are still right");
      return api(url, {...(opt || {}), headers: {...((opt || {}).headers || {}), "X-Confirm-Printed": "1"}}, true);
    }
    throw new Error(typeof t === "object" ? JSON.stringify(t) : t); }'''),
# ---- Print... / PDF count as printed, Preview doesn't
('''  if (d.pr || d.pdf) {
    const kind = d.pr || d.pdf, lane = (kind === "timer" || kind === "timerqr") && $("#prLane").value ? `?lane=${$("#prLane").value}` : "";
    if (!relayOk(kind)) return;
    const ra = relayArgs(kind), url = `${API}/report/${kind}.pdf${lane}` + (Object.keys(ra).length ? "?" + new URLSearchParams(ra) : "");
    $("#printPop").classList.add("hidden");
    if (d.pdf) {''',
'''  if (d.pr || d.pdf || d.prev) {
    const kind = d.pr || d.pdf || d.prev, ln = (kind === "timer" || kind === "timerqr") && $("#prLane").value ? {lane: $("#prLane").value} : {};
    if (!relayOk(kind)) return;
    // Print... and PDF count as printed (the "already printed" warning); Preview is just a look
    const ra = {...ln, ...relayArgs(kind), ...(d.prev ? {} : {mark: 1})}, url = `${API}/report/${kind}.pdf` + (Object.keys(ra).length ? "?" + new URLSearchParams(ra) : "");
    $("#printPop").classList.add("hidden");
    if (d.pdf || d.prev) {'''),
('''setTimeout(dpSetup, 800);''',
'''setTimeout(dpSetup, 800);
// a Preview button beside every PDF in the Print menu: the same PDF, but it doesn't count as printed
document.querySelectorAll("#printPop button[data-pdf]").forEach(b => {
  b.insertAdjacentHTML("afterend", `<button class="ghost small" data-prev="${b.dataset.pdf}" title="Look at it first - doesn't count as printed">Preview</button>`);
  b.title = "Save or open the PDF to print - counts as printed (you'll be warned before a change makes it out of date)";
});'''),
])
print('ok')
