A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('meetdb.py', [
('''def event_sig(m, ptr) -> str:''',
'''def event_rows(m, ptr) -> dict:
    """What scoring looked at for one event, per entry - kept so a later change can be named (why Rescore)."""
    return {e["key"]: [round(e["time"] or 0, 2), (e["stat"] or "").strip(), bool(e["scr"]), bool(e["exh"]), e["dq"] or ""]
            for e in m["entries"] if e["event"] == ptr}


def event_sig(m, ptr) -> str:'''),
])

patch('main.py', [
# keep the scored rows (normal scoring)
('''    info = _dbinfo(d)
    info["scoring_stack"] = (info.get("scoring_stack", []) + [prev])[-40:]   # for undo
    info["scoring"] = summary''',
'''    info = _dbinfo(d)
    info["scoring_stack"] = (info.get("scoring_stack", []) + [prev])[-40:]   # for undo
    info["scoring"] = summary
    rows = dict(info.get("score_rows") or {}) if same else {}
    for p in scored:
        rows[str(p)] = {"at": time.strftime("%Y-%m-%d %H:%M"), "rows": meetdb.event_rows(m_now, p)}
    info["score_rows"] = {k: v for k, v in rows.items() if int(k) in set(summary["events"])}'''),
# the hover text
('''@app.post("/api/meets/{mid}/db/unscore")''',
'''def _who(m, e) -> str:
    if e.get("kind") == "R":
        t = m["teams"].get(e["team"]) or {}
        return f'{t.get("abbr") or t.get("name") or "?"} "{e.get("ltr") or ""}" relay'
    a = m["athletes"].get(e.get("ath")) or {}
    return f'{a.get("first", "")} {a.get("last", "")}'.strip() or "?"


def _row_txt(r) -> str:
    t, stat, scr, exh, dq = r
    if scr:
        return "scratched"
    bits = [meetdb.fmt_time(t) if t else "no time"]
    if stat == "R":
        bits = ["no-show"]
    elif stat in ("Q", "D", "F"):
        bits.append("DQ" + (f" {dq}" if dq else ""))
    if exh:
        bits.append("exhibition")
    return ", ".join(bits)


@app.get("/api/meets/{mid}/db/stale-why/{ptr}")
def db_stale_why(mid: str, ptr: int):
    """Why an event needs rescoring: what changed in it since it was scored."""
    d = _dir(mid)
    m = meetdb.load(_dbfile(d))
    v = next((x for x in m["events"] if x["ptr"] == ptr), None)
    if not v:
        raise HTTPException(404)
    info = _dbinfo(d)
    snap = (info.get("score_rows") or {}).get(str(ptr))
    lines = []
    if snap:
        old, new = snap["rows"], meetdb.event_rows(m, ptr)
        ents = {e["key"]: e for e in m["entries"]}
        for k in sorted(set(old) | set(new), key=lambda k: ((ents.get(k) or {}).get("heat") or 0, (ents.get(k) or {}).get("lane") or 0)):
            a, b = old.get(k), new.get(k)
            if a == b:
                continue
            e = ents.get(k)
            who = _who(m, e) if e else "an entry now removed"
            where = f' (H{e.get("heat")} L{e.get("lane")})' if e and e.get("heat") else ""
            if a is None:
                lines.append(f"{who}{where}: added ({_row_txt(b)})")
            elif b is None:
                lines.append(f"{who}: removed (was {_row_txt(a)})")
            else:
                lines.append(f"{who}{where}: {_row_txt(a)} -> {_row_txt(b)}")
        head = f"Changed since it was scored at {snap['at']}:"
    else:       # scored before MeetDeck kept the scored rows: name the logged changes since its last scoring
        logf = _dbdir(d) / "log.jsonl"
        log = [json.loads(x) for x in logf.read_text().splitlines() if x.strip()] if logf.exists() else []
        tag = f"#{v['no']} "
        last = max((i for i, l in enumerate(log) if l.get("kind") == "score" and l["msg"].startswith("Scored")
                    and v["no"] in [int(x) for x in re.findall(r"#(\\d+)", l["msg"])]), default=-1)
        for l in log[last + 1:]:
            if l.get("kind") in ("change", "scan") and tag in l["msg"] + " ":
                lines.append(f'{l["when"][11:16]}  {l["msg"]}')
        head = (f"Changed since it was scored ({log[last]['when'][5:16]}):" if last >= 0 else "Changes logged:")
    if not lines:
        lines = ["(nothing logged - a time or DQ was changed some other way)"]
    if len(lines) > 25:
        lines = lines[:25] + [f"... and {len(lines) - 25} more"]
    return {"ptr": ptr, "text": head + "\\n" + "\\n".join(lines)}


@app.post("/api/meets/{mid}/db/unscore")'''),
# team manager results: every team, one zip of per-team zips
('''        if group == "final":
            f = _fmr(d)''',
'''        if group == "teams":        # each team's own Team Manager results zip, all in one download
            counts = _dbinfo(d).get("result_exports_team") or {}
            for t in sorted(m["teams"].values(), key=lambda t: t.get("name") or ""):
                if not any(e["team"] == t["no"] and not e["scr"] for e in m["entries"]):
                    continue
                data, name = results_mod.hy3_zip(m, _dbfile(d), lic, int(counts.get(str(t["no"]), 0)) or 1, t["no"])
                tn = re.sub(r'[^A-Za-z0-9 ._-]', '', t.get("name") or t.get("abbr") or str(t["no"])).strip()
                z.writestr(f"{tn} - {name}", data)
        if group == "final":
            f = _fmr(d)'''),
('''    label = {"coaches": "results for coaches", "final": "final results (48-hour)", "keep": "meet records"}.get(group, group)''',
'''    label = {"coaches": "results for coaches", "final": "final results (48-hour)", "keep": "meet records",
             "teams": "Team Manager results by team"}.get(group, group)'''),
])

patch('static/db.html', [
('''title="Times, DQs or scratches changed since this race was scored">Rescore event</button>''',
'''data-stalewhy="${v.ptr}" title="Times, DQs or scratches changed since this race was scored">Rescore event</button>'''),
('''<div><button class="small" data-score="${v.ptr}" style="background:var(--err);color:#fff">Rescore E${v.no}</button></div>''',
'''<div><button class="small" data-score="${v.ptr}" data-stalewhy="${v.ptr}" style="background:var(--err);color:#fff">Rescore E${v.no}</button></div>'''),
('''      return `<button data-ev="${v.ptr}" class="${v.ptr === EV ? "on" : ""}" title="${esc(st.label)}''',
'''      return `<button data-ev="${v.ptr}" ${st.status === "stale" ? `data-stalewhy="${v.ptr}"` : ""} class="${v.ptr === EV ? "on" : ""}" title="${esc(st.label)}'''),
('''<span class="pill ${eventState(v).status}">${eventState(v).label}</span>''',
'''<span class="pill ${eventState(v).status}" ${eventState(v).status === "stale" ? `data-stalewhy="${v.ptr}"` : ""}>${eventState(v).label}</span>'''),
('''function heatState(ents) {''',
'''// hovering a Rescore button or pill shows what changed in the event since it was scored
const WHY = {};
document.addEventListener("mouseover", async ev => {
  const el = ev.target.closest && ev.target.closest("[data-stalewhy]"); if (!el) return;
  const p = el.dataset.stalewhy, k = p + "|" + ((S.event_sigs || {})[p] || "");
  if (!WHY[k]) WHY[k] = fetch(`${API}/stale-why/${p}`).then(r => r.ok ? r.json() : null).then(j => j && j.text).catch(() => null);
  const t = await WHY[k]; if (t) document.querySelectorAll(`[data-stalewhy="${p}"]`).forEach(x => x.title = t);
});
function heatState(ents) {'''),
])

patch('static/index.html', [
('''      `<button ${dis} onclick="location='${base}/send/keep.zip'">Download records (zip)</button><span class="grow"></span>${mark("keep", "Saved")}`);''',
'''      `<button ${dis} onclick="location='${base}/send/keep.zip'">Download records (zip)</button><span class="grow"></span>${mark("keep", "Saved")}`) +
    card(4, "Team Manager results for each team", "one zip per team, for each coach",
      (S.teams || []).map(t => file(`<b>${esc(t.name)}</b>${t.abbr ? ` <span class="muted">(${esc(t.abbr)})</span>` : ""}`,
        `<button class="ghost small" ${dis} onclick="location='${base}/db/export/hy3?team=${encodeURIComponent(t.no)}'">Download</button>`)).join("")
        || `<div class="muted" style="font-size:13px">No teams yet.</div>`,
      `<button ${dis} onclick="location='${base}/send/teams.zip'" title="One zip holding every team's own Team Manager results zip (.hy3 + .cl2), named by team">Download every team (one zip)</button>
       <span class="muted" style="font-size:12.5px">${(S.teams || []).length} team${(S.teams || []).length === 1 ? "" : "s"} &middot; each coach imports their own zip into Team Manager / SwimTopia</span>`);'''),
])
print("ok")
patch('main.py', [
('''        out["dqs"] = sum(1 for e in m["entries"] if (e["stat"] or "").strip() in ("Q", "F", "D"))
    return out''',
'''        out["dqs"] = sum(1 for e in m["entries"] if (e["stat"] or "").strip() in ("Q", "F", "D"))
        out["teams"] = [{"no": t["no"], "name": t.get("name") or t.get("abbr"), "abbr": t.get("abbr") or ""}
                        for t in sorted(m["teams"].values(), key=lambda t: t.get("name") or "")
                        if any(e["team"] == t["no"] and not e["scr"] for e in m["entries"])]
    return out'''),
])
print("ok2")
