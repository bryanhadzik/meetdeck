A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:100])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('main.py', [
('''def db_report(mid: str, kind: str, download: int = 0, lane: int = 0, team: int = 0, sort: str = "team", event: int = 0, n: int = 3, day: int = 0,
              skip: int = 0):''',
'''def db_report(mid: str, kind: str, download: int = 0, lane: int = 0, team: int = 0, sort: str = "team", event: int = 0, n: int = 3, day: int = 0,
              skip: int = 0, events: str = ""):'''),
('''            scored = {v["ptr"] for v in m["events"] if sigs.get(str(v["ptr"])) and sigs.get(str(v["ptr"])) == meetdb.event_sig(m, v["ptr"])}
            pdf = awards.awards_pdf(m, event=event, skip=skip, scored=scored)''',
'''            scored = {v["ptr"] for v in m["events"] if sigs.get(str(v["ptr"])) and sigs.get(str(v["ptr"])) == meetdb.event_sig(m, v["ptr"])}
            if events:                  # the Awards tab: just the events ticked there
                pick = {int(x) for x in str(events).split(",") if x.strip().isdigit()}
                scored = scored & pick
                if not scored:
                    raise ValueError("None of the ticked events is scored - score them first (Score event)")
            pdf = awards.awards_pdf(m, event=event, skip=skip, scored=scored)'''),
('''                  skip=int(body.get("skip") or 0))
    name = re.search(r'filename="([^"]+)"', r.headers.get("content-disposition", ""))''',
'''                  skip=int(body.get("skip") or 0), events=str(body.get("events") or ""))
    name = re.search(r'filename="([^"]+)"', r.headers.get("content-disposition", ""))'''),
('''@app.post("/api/meets/{mid}/db/print/{kind}")''',
'''@app.get("/api/meets/{mid}/awards")
def awards_list(mid: str):
    """The Awards tab: every event with placed swims - its labels, whether it's scored, and whether its labels
    were printed (and if the results changed since)."""
    import awards
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        return {"events": []}
    m = meetdb.load(db)
    sigs = (_dbinfo(d).get("scoring") or {}).get("sigs") or {}
    printed = _meta(d).get("awards_printed") or {}
    out = []
    for v in sorted(m["events"], key=lambda v: (v.get("order") or (99, v["no"]), v["no"])):
        rows = awards.labels(m, v["ptr"])
        if not rows:
            continue
        sig = meetdb.event_sig(m, v["ptr"])
        pr = printed.get(str(v["ptr"])) or {}
        out.append({"ptr": v["ptr"], "no": f"{v['no']}{v.get('ltr') or ''}", "label": rows[0]["event"],
                    "scored": bool(sigs.get(str(v["ptr"]))) and sigs.get(str(v["ptr"])) == sig,
                    "printed": pr.get("at"), "changed": bool(pr.get("at")) and pr.get("sig") != sig, "labels": rows})
    return {"events": out}


@app.post("/api/meets/{mid}/awards/printed")
def awards_printed(mid: str, body: dict):
    """{ptrs: [...], on}: mark events' award labels as printed (or not)."""
    d = _dir(mid)
    m = meetdb.load(_dbfile(d))
    mt = _meta(d)
    pr = dict(mt.get("awards_printed") or {})
    for p in body.get("ptrs") or []:
        if body.get("on"):
            pr[str(int(p))] = {"at": time.strftime("%Y-%m-%d %H:%M"), "sig": meetdb.event_sig(m, int(p))}
        else:
            pr.pop(str(int(p)), None)
    mt["awards_printed"] = pr
    _save(d, mt)
    return awards_list(mid)


@app.post("/api/meets/{mid}/db/print/{kind}")'''),
])

patch('static/db.html', [
('''<button data-tab="scores">Scores</button>''',
 '''<button data-tab="scores">Scores</button><button data-tab="awards" title="Award labels: pick the scored events to print, see which are already printed">Awards</button>'''),
('''    <section id="tab-scores" class="hidden"><div id="scoreView"></div></section>''',
 '''    <section id="tab-scores" class="hidden"><div id="scoreView"></div></section>

    <section id="tab-awards" class="hidden"><div id="awView"></div></section>'''),
('''  ["events", "swimmers", "relays", "scores", "scans", "teams", "meet", "rules", "changes"].forEach(t => $("#tab-" + t).classList.toggle("hidden", t !== TAB));''',
 '''  ["events", "swimmers", "relays", "scores", "awards", "scans", "teams", "meet", "rules", "changes"].forEach(t => $("#tab-" + t).classList.toggle("hidden", t !== TAB));'''),
('''  if (TAB === "scores") renderScores();
  if (TAB === "changes") renderChanges();
}''',
'''  if (TAB === "scores") renderScores();
  if (TAB === "awards") awLoad();
  if (TAB === "changes") renderChanges();
}

// ---------------- Awards: tick the scored events to print, see which are printed ----------------
let AW = null, AW_PICK = null, AW_OPEN = new Set();
async function awLoad() {
  try { AW = await api(`/api/meets/${MID}/awards`); } catch (e) { $("#awView").innerHTML = `<div class="muted">${esc(e.message)}</div>`; return; }
  // ticked by default: scored events not printed yet, or changed since they were printed
  if (!AW_PICK) AW_PICK = new Set(AW.events.filter(v => v.scored && (!v.printed || v.changed)).map(v => v.ptr));
  else AW.events.forEach(v => { if (v.scored && !v.printed && !AW_PICK.has(v.ptr) && !AW_PICK.seen?.has(v.ptr)) AW_PICK.add(v.ptr); });
  AW_PICK.seen = new Set(AW.events.map(v => v.ptr));
  awRender();
}
function awRender() {
  if (!AW) return;
  const evs = AW.events, pick = evs.filter(v => v.scored && AW_PICK.has(v.ptr));
  const n = pick.reduce((a, v) => a + v.labels.length, 0), dp = !$("#dpRow").classList.contains("hidden");
  const rows = evs.map(v => {
    const open = AW_OPEN.has(v.ptr);
    const st = !v.scored ? `<span class="muted">not scored yet</span>` : v.changed ? `<span style="color:var(--warn);font-weight:600" title="Places or times changed after these labels were printed">changed since printed ${esc(v.printed)}</span>` : v.printed ? `<span class="muted">printed ${esc(v.printed)}</span>` : "";
    return `<tr${v.scored ? "" : ' style="opacity:.55"'}><td><input type="checkbox" data-awpick="${v.ptr}" ${v.scored ? "" : "disabled"} ${v.scored && AW_PICK.has(v.ptr) ? "checked" : ""} title="Print this event's labels"></td>
      <td><a href="#" data-awopen="${v.ptr}" style="text-decoration:none;color:inherit"><b>#${esc(v.no)}</b> ${esc(v.label)}</a> <span class="muted" style="font-size:12px">${v.labels.length} label${v.labels.length > 1 ? "s" : ""} ${open ? "&#9652;" : "&#9662;"}</span></td>
      <td style="white-space:nowrap"><label style="font-size:12.5px"><input type="checkbox" data-awdone="${v.ptr}" ${v.printed ? "checked" : ""}> printed</label> ${st}</td></tr>` +
      (open ? `<tr><td></td><td colspan="2"><table class="mini" style="font-size:12.5px;margin:2px 0 8px">${v.labels.map(L => `<tr><td style="padding-right:10px"><b>${L.place}</b></td><td style="padding-right:10px">${esc(L.who)}${L.legs && L.legs.length ? `<div class="muted" style="font-size:11.5px">${esc(L.legs.join(", "))}</div>` : ""}</td><td style="padding-right:10px" class="muted">${esc(L.school || "")}</td><td class="mono">${esc(L.time)}</td></tr>`).join("")}</table></td></tr>` : "");
  }).join("");
  $("#awView").innerHTML = `<div class="card" style="padding:10px 14px">
    <div class="row" style="gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
      <b style="font-size:15px">Award labels</b><span class="muted" style="font-size:12.5px">Avery 5160 - top 12 individual, top 3 relays. Tick the events to print; printed ones are marked so they aren't printed twice.</span></div>
    <div class="row" style="gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
      <button class="ghost small" data-awall="1">Tick all scored, not printed</button><button class="ghost small" data-awall="0">Untick all</button>
      <span class="grow"></span>
      <label style="font-size:12.5px" title="The first sheet is partly used: the labels before this number were peeled off already (1 = top left, numbered across then down)">first label on the sheet # <input id="awSkip" type="number" min="1" max="30" value="${AW_SKIP}" style="width:44px"></label>
      <b>${pick.length} event${pick.length === 1 ? "" : "s"}, ${n} label${n === 1 ? "" : "s"}</b>
      ${dp ? `<button class="small" data-awgo="dp" ${n ? "" : "disabled"}>Print now</button>` : ""}<button class="${dp ? "ghost " : ""}small" data-awgo="pr" ${n ? "" : "disabled"}>Print…</button><button class="ghost small" data-awgo="pdf" ${n ? "" : "disabled"}>PDF</button></div>
    ${evs.length ? `<table style="width:100%;border-collapse:collapse">${rows}</table>` : `<div class="muted">No event has places yet - awards show up here once an event is swum.</div>`}</div>`;
}
let AW_SKIP = 1;
document.addEventListener("change", ev => {
  const p = ev.target.closest && ev.target.closest("[data-awpick]");
  if (p) { (p.checked ? AW_PICK.add(+p.dataset.awpick) : AW_PICK.delete(+p.dataset.awpick)); awRender(); return; }
  const d = ev.target.closest && ev.target.closest("[data-awdone]");
  if (d) { api(`/api/meets/${MID}/awards/printed`, J({ptrs: [+d.dataset.awdone], on: d.checked})).then(r => { AW = r; if (d.checked) AW_PICK.delete(+d.dataset.awdone); awRender(); }).catch(e => toast(e.message)); return; }
  if (ev.target.id === "awSkip") AW_SKIP = Math.max(1, Math.min(30, +ev.target.value || 1));
});
document.addEventListener("click", async ev => {
  const o = ev.target.closest && ev.target.closest("[data-awopen]");
  if (o) { ev.preventDefault(); const p = +o.dataset.awopen; AW_OPEN.has(p) ? AW_OPEN.delete(p) : AW_OPEN.add(p); awRender(); return; }
  const a = ev.target.closest && ev.target.closest("[data-awall]");
  if (a) { AW_PICK = Object.assign(new Set(a.dataset.awall === "1" ? AW.events.filter(v => v.scored && (!v.printed || v.changed)).map(v => v.ptr) : []), {seen: AW_PICK && AW_PICK.seen}); awRender(); return; }
  const g = ev.target.closest && ev.target.closest("[data-awgo]");
  if (!g) return;
  const ptrs = AW.events.filter(v => v.scored && AW_PICK.has(v.ptr)).map(v => v.ptr);
  if (!ptrs.length) return;
  const sk = $("#awSkip"); AW_SKIP = Math.max(1, Math.min(30, +(sk && sk.value) || 1));
  const args = {events: ptrs.join(","), skip: AW_SKIP - 1};
  try {
    if (g.dataset.awgo === "dp") {
      g.disabled = true; g.textContent = "Printing…";
      await api(`${API}/print/awards`, J({copies: 1, printer: $("#dpPrinter").value, ...args}));
      toast(`Printed award labels for ${ptrs.length} event(s)`);
    } else {
      window.open(`${API}/report/awards.pdf?` + new URLSearchParams(g.dataset.awgo === "pdf" ? {...args, download: 1} : args), "_blank");
    }
    AW = await api(`/api/meets/${MID}/awards/printed`, J({ptrs, on: true}));     // marked printed (untick "printed" if it didn't)
    ptrs.forEach(p => AW_PICK.delete(p));
    AW_SKIP = 1; awRender();
  } catch (e) { toast(e.message); awRender(); }
});'''),
])
print('ok')
