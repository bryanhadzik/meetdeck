A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:100])
        s = s.replace(old, new)
    open(p, 'w').write(s)

# ---- heatsheet: where each heat and lane line sits on the printed page (points from the top), for highlighting scans
patch('heatsheet.py', [
('''            self.layout.setdefault(self.page, []).append({"event": v["no"], "heat": hi + 1,
                                                          "lanes": {str(ln + 1): e["key"] for ln, e in enumerate(lanes) if e}})
            y += 12.2
            prev = None
            for j, e in enumerate(lanes):
                if j:
                    y += 23.0 if (relay and prev) else 11.5
                prev = e''',
'''            ent = {"event": v["no"], "heat": hi + 1, "lanes": {str(ln + 1): e["key"] for ln, e in enumerate(lanes) if e},
                   "y": round(y, 1), "ly": {}, "ph": PAGE_H, "relay": relay}
            self.layout.setdefault(self.page, []).append(ent)
            y += 12.2
            prev = None
            for j, e in enumerate(lanes):
                if j:
                    y += 23.0 if (relay and prev) else 11.5
                prev = e
                ent["ly"][str(j + 1)] = round(y, 1)'''),
('''            if e:
                self.layout.setdefault(self.page, []).append({"event": v["no"], "heat": hi + 1, "lanes": {str(lane): e["key"]}})
            self.text(36.0, y, "Lane", size=HSZ)''',
'''            if e:
                self.layout.setdefault(self.page, []).append({"event": v["no"], "heat": hi + 1, "lanes": {str(lane): e["key"]},
                                                              "y": round(y, 1), "ly": {str(lane): round(y, 1)}, "ph": PAGE_H,
                                                              "relay": relay})
            self.text(36.0, y, "Lane", size=HSZ)'''),
])

# ---- scans: hand the printed position to the page
patch('scans.py', [
('''                pr = next((x for x in printed if str(x["event"]) == str(h.get("event")) and x["heat"] == h.get("heat")), None)
''',
'''                pr = next((x for x in printed if str(x["event"]) == str(h.get("event")) and x["heat"] == h.get("heat")), None)
                if pr and pr.get("ly"):         # where the heat and its lanes were printed (points from the top)
                    hh["pos"] = {"y": pr.get("y"), "ly": pr["ly"], "ph": pr.get("ph") or 792, "relay": bool(pr.get("relay"))}
'''),
])

# ---- main: a scan page as a picture (PDFs too), so the preview can mark a lane on it
patch('main.py', [
('''@app.post("/api/meets/{mid}/scans/mark")''',
'''_SCAN_PNG = {}


@app.get("/api/meets/{mid}/scans/{sid}/page/{n}.png")
def scans_page_png(mid: str, sid: str, n: int):
    """One page of a scan as a PNG (PDF scans rendered), for the preview that marks a heat or lane on it."""
    from fastapi.responses import Response
    d = _dir(mid)
    rec = next((s for s in scans.load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        raise HTTPException(404)
    k = (mid, sid, int(n))
    if k not in _SCAN_PNG:
        import io as _io
        for i, im in enumerate(scans._page_images(scans.path_of(d, rec).read_bytes(), rec["ext"], dpi=130), 1):
            if i == int(n):
                b = _io.BytesIO()
                im.convert("L").save(b, "PNG")
                _SCAN_PNG[k] = b.getvalue()
                break
        else:
            raise HTTPException(404)
        while len(_SCAN_PNG) > 80:
            _SCAN_PNG.pop(next(iter(_SCAN_PNG)))
    return Response(_SCAN_PNG[k], media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.post("/api/meets/{mid}/scans/mark")'''),
])

# ---- the page: links carry the heat / lane, the pinned preview marks them on the sheet
patch('static/db.html', [
('''function scLink(r) {
  return `<a class="scprev" data-scprev="${r.sid}" data-ext="${esc(r.ext || "")}" data-page="${r.page || 1}" href="/api/meets/${MID}/scans/${r.sid}/file"''',
'''function scLink(r, lane) {
  const ln = lane || (r.kind === "timer" && r.lane) || "";
  const pos = r.h && r.h.pos ? ` data-pos="${esc(JSON.stringify(r.h.pos))}" data-ln="${esc(String(ln))}" data-what="${esc(`Event ${r.h.event} heat ${r.h.heat}${ln ? " lane " + ln : ""}`)}"` : "";
  return `<a class="scprev" data-scprev="${r.sid}" data-ext="${esc(r.ext || "")}" data-page="${r.page || 1}"${pos} href="/api/meets/${MID}/scans/${r.sid}/file"'''),
('''Referee ${d.reads.map(scLink).join("")}</span>
        ${q.ns_note''',
'''Referee ${d.reads.map(r => scLink(r, q.lane)).join("")}</span>
        ${q.ns_note'''),
('''  const url = `/api/meets/${MID}/scans/${a.dataset.scprev}/file`, pdf = (a.dataset.ext || "").toLowerCase() === ".pdf";
  const want = url + "|" + (pin ? 1 : 0);''',
'''  let url = `/api/meets/${MID}/scans/${a.dataset.scprev}/file`, pdf = (a.dataset.ext || "").toLowerCase() === ".pdf";
  // pinned from a heat or lane whose place on the printed sheet is known: show the page as a picture and mark it
  let pos = null;
  try { pos = pin && a.dataset.pos ? JSON.parse(a.dataset.pos) : null; } catch (x) { pos = null; }
  const file = url;
  if (pos) { url = `/api/meets/${MID}/scans/${a.dataset.scprev}/page/${a.dataset.page || 1}.png`; pdf = false; }
  const want = url + "|" + (pin ? 1 : 0) + "|" + (a.dataset.ln || "") + "|" + (a.dataset.what || "");'''),
('''        <a href="${url}" target="_blank" rel="noopener" style="color:#9cf;margin-left:auto">Open in new tab</a>''',
'''        ${pos ? `<span style="background:#ffe066;color:#222;border-radius:4px;padding:1px 8px;font-weight:700">${esc(a.dataset.what || "")}</span>` : ""}
        <a href="${file}" target="_blank" rel="noopener" style="color:#9cf;margin-left:auto">Open in new tab</a>'''),
('''      : (pin ? `<div data-scimg style="flex:1;overflow:auto;cursor:grab;background:#ddd"><img src="${url}" draggable="false" style="display:block;width:100%"></div>`''',
'''      : (pin ? `<div data-scimg style="flex:1;overflow:auto;cursor:grab;background:#ddd"><div data-scwrap style="position:relative;width:100%"><img src="${url}" draggable="false" style="display:block;width:100%">${pos ? scMarks(pos, a.dataset.ln) : ""}</div></div>`'''),
('''// a pinned picture: wheel zooms around the pointer, drag moves it, double-click fits it back to the width''',
'''// yellow bands on the sheet: the heat (light) and the lane (strong), from where they were printed
function scMarks(pos, ln) {
  const ph = pos.ph || 792, ys = Object.values(pos.ly || {}).map(Number), pc = v => (100 * v / ph).toFixed(2) + "%";
  const rowH = pos.relay ? 23 : 12.5;
  let out = "";
  if (pos.y != null && ys.length) out += `<div style="position:absolute;left:1%;right:1%;top:${pc(pos.y - 10)};height:${pc(Math.max(...ys) - pos.y + rowH + 2)};background:rgba(255,224,102,.22);border:1px solid rgba(220,170,0,.7);pointer-events:none"></div>`;
  const y = (pos.ly || {})[String(ln)];
  if (y != null) out += `<div data-scmark-lane style="position:absolute;left:0;right:0;top:${pc(y - 10)};height:${pc(rowH)};background:rgba(255,200,0,.38);outline:2px solid #e0a800;pointer-events:none"></div>`;
  return out;
}
// open on the marked lane (or heat): scroll it into the middle once the picture is in
document.addEventListener("load", e => {
  const img = e.target; if (!img || img.tagName !== "IMG" || !img.closest("#scPrevBox")) return;
  const v = img.closest("[data-scimg]"), mk = v && (v.querySelector("[data-scmark-lane]") || v.querySelector("[data-scwrap] > div"));
  if (mk) v.scrollTop = Math.max(0, mk.offsetTop - v.clientHeight / 2 + mk.offsetHeight / 2);
}, true);
// a pinned picture: wheel zooms around the pointer, drag moves it, double-click fits it back to the width'''),
])
print('ok')
