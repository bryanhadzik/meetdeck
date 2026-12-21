A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('scans.py', [
# Claude says how each page is turned
('''                "page": {"type": "integer", "description": "1-based page number in the file"},
                "kind": {"type": "string", "enum": ["referee", "timer", "dq", "other", "blank"]},''',
'''                "page": {"type": "integer", "description": "1-based page number in the file"},
                "kind": {"type": "string", "enum": ["referee", "timer", "dq", "other", "blank"]},
                "turned": {"type": "integer", "enum": [0, 90, 180, 270],
                           "description": "how the page's printing is turned as scanned: 0 upright; 90 turned clockwise "
                                          "(lines of text run top to bottom); 180 upside down; 270 turned counter-clockwise "
                                          "(lines of text run bottom to top)"},'''),
('''def add(d: Path, data: bytes, name: str, source: str) -> dict:''',
'''def turn_pages(d: Path, sid: str, turn: dict) -> bool:
    """Turn pages of a stored scan upright ({page: degrees it's turned clockwise}); the first original is kept."""
    turn = {int(k): int(v) % 360 for k, v in (turn or {}).items() if int(v) % 360}
    rec = next((s for s in load(d)["scans"] if s["id"] == sid), None)
    if not rec or not turn:
        return False
    p = path_of(d, rec)
    data = p.read_bytes()
    up = upright(data, rec["ext"], turn)
    orig = _dir(d) / f"{sid}.orig{rec['ext']}"
    if not orig.exists():
        orig.write_bytes(data)
    tmp = p.with_name(p.name + ".turning")
    tmp.write_bytes(up)
    os.replace(tmp, p)

    def fn(idx):
        for s in idx["scans"]:
            if s["id"] == sid:
                t = {str(k): v for k, v in (s.get("turned") or {}).items()}
                for k, v in turn.items():
                    t[str(k)] = (int(t.get(str(k), 0)) + v) % 360
                s["turned"] = t
                s["bytes"] = len(up)
    update(d, fn)
    return True


ORIENT_TOOL = {"name": "report_orientation", "description": "How each scanned page is turned.",
               "input_schema": {"type": "object", "properties": {"pages": {"type": "array", "items": {
                   "type": "object", "properties": {"page": {"type": "integer"}, "turned": TOOL_TURNED},
                   "required": ["page", "turned"]}}}, "required": ["pages"]}} if False else None


def orient(d: Path, sid: str, key: str, model: str = "") -> dict:
    """Ask Claude just how the pages are turned (for scans read before MeetDeck turned them), and turn them upright."""
    rec = next((s for s in load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        return {}
    tool = {"name": "report_orientation", "description": "How each scanned page is turned.",
            "input_schema": {"type": "object", "properties": {"pages": {"type": "array", "items": {
                "type": "object", "properties": {"page": {"type": "integer", "description": "1-based page number"},
                                                 "turned": TOOL["input_schema"]["properties"]["pages"]["items"]["properties"]["turned"]},
                "required": ["page", "turned"]}}}, "required": ["pages"]}}
    content = _content(path_of(d, rec), rec["ext"]) + [{"type": "text", "text": "Report how every page of this scan is turned."}]
    r = claude_api.call(key, content, model=model, max_tokens=1000, system="You look at scanned paper forms.", timeout=120, tool=tool)
    turn = {int(p["page"]): int(p.get("turned") or 0) for p in (r.get("data") or {}).get("pages") or [] if p.get("page")}
    done = turn_pages(d, sid, turn)
    return {"turn": turn, "turned": done}


def add(d: Path, data: bytes, name: str, source: str) -> dict:'''),
# after reading: turn the pages Claude says are sideways (pages a QR code already turned are upright)
('''        pages = (r.get("data") or {}).get("pages") or []
        mark(status="done", pages=pages, model=r.get("model"), read_at=time.strftime("%Y-%m-%d %H:%M:%S"),
             usage=r.get("usage"), ms=r.get("ms"))''',
'''        pages = (r.get("data") or {}).get("pages") or []
        mark(status="done", pages=pages, model=r.get("model"), read_at=time.strftime("%Y-%m-%d %H:%M:%S"),
             usage=r.get("usage"), ms=r.get("ms"))
        try:                       # sideways or upside-down pages (a DQ slip scanned crosswise): stored upright
            turn = {int(p["page"]): int(p.get("turned") or 0) for p in pages if p.get("page") and int(p.get("turned") or 0) % 360}
            if turn:
                turn_pages(d, sid, turn)
        except Exception as x:
            print("scan turn:", x)'''),
])
s = open(A + 'scans.py').read()
# drop the unused placeholder
a = s.index('ORIENT_TOOL = {')
b = s.index('def orient(')
s = s[:a] + s[b:]
open(A + 'scans.py', 'w').write(s)

patch('main.py', [
('''    k = (mid, sid, int(n))
    if k not in _SCAN_PNG:''',
'''    k = (mid, sid, int(n), json.dumps(rec.get("turned") or {}, sort_keys=True))
    if k not in _SCAN_PNG:'''),
('''    return Response(_SCAN_PNG[k], media_type="image/png", headers={"Cache-Control": "max-age=3600"})''',
'''    return Response(_SCAN_PNG[k], media_type="image/png", headers={"Cache-Control": "no-cache"})'''),
('''@app.post("/api/meets/{mid}/scans/{sid}/read")''',
'''@app.post("/api/meets/{mid}/scans/orient")
def scans_orient(mid: str, body: dict = None):
    """Turn already-read scans upright (read before MeetDeck turned pages): asks Claude only how each page is turned.
    body: {ids: [...]} or nothing for every DQ slip / other page that has no QR code and wasn't turned yet."""
    d = _dir(mid)
    st = _settings()
    if not _ckey(st):
        raise HTTPException(400, "No Claude API key set up")
    ids = (body or {}).get("ids")
    todo = [s for s in scans.load(d)["scans"] if (s["id"] in ids if ids else
            (s.get("status") == "done" and not s.get("turned") and not s.get("qr")
             and any(p.get("kind") in ("dq", "other") for p in s.get("pages") or [])))]
    out = []
    for s in todo:
        try:
            r = scans.orient(d, s["id"], st["claude_key"], st.get("claude_model") or "")
            out.append({"id": s["id"], "name": s.get("name"), **r})
        except Exception as x:
            out.append({"id": s["id"], "name": s.get("name"), "error": str(x)})
    return {"checked": len(todo), "turned": sum(1 for o in out if o.get("turned")), "scans": out}


@app.post("/api/meets/{mid}/scans/{sid}/read")'''),
])
print("ok")
