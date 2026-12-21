"""Scanned paper from the timing table (referee programs first): kept with the meet, read by Claude, and checked
against the meet - finish order against the times, DQs the referee wrote against what's in the meet. Nothing changes
in the meet by itself; the run page's Scans tab shows what was read and the operator applies it.

Storage: <meet>/scans/<id>.<ext> and <meet>/scans/index.json (its own file, so reading a scan in the background
never races the meet's meta.json)."""
import base64
import io
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

import claude_api
import dqcodes
import meetdb

EXTS = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".tif": "image/tiff", ".tiff": "image/tiff"}
_LOCK = threading.Lock()
ON_READ = None          # set by the app: called (meet dir, scan id) after a scan is read and renamed


# ---------------- storage ----------------
def _dir(d: Path) -> Path:
    p = d / "scans"
    p.mkdir(exist_ok=True)
    return p


def load(d: Path) -> dict:
    f = d / "scans" / "index.json"
    try:
        idx = json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        idx = {}
    idx.setdefault("scans", [])
    idx.setdefault("marks", {})
    return idx


def _write(d: Path, idx: dict):
    f = _dir(d) / "index.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(idx, indent=1))
    tmp.replace(f)


def update(d: Path, fn):
    """Change the index under the lock: fn(idx) edits it in place."""
    with _LOCK:
        idx = load(d)
        out = fn(idx)
        _write(d, idx)
        return out


# ---------------- the QR code on MeetDeck's printouts ----------------
# Each referee program page carries "MD1|<meet id>|R|<print stamp>|<page>". What every printing put on each page
# (event, heat, lane -> entry) is kept in <meet>/prints/<stamp>.json, so a scan maps to exactly what was printed.
def save_print(d: Path, stamp: str, layout: dict):
    p = d / "prints"
    p.mkdir(exist_ok=True)
    (p / f"{stamp}.json").write_text(json.dumps(layout))
    for old in sorted(p.glob("*.json"))[:-60]:          # keep the newest 60 printings
        old.unlink()


def load_print(d: Path, stamp: str) -> dict:
    try:
        return json.loads((d / "prints" / f"{Path(stamp).name}.json").read_text())
    except (OSError, ValueError):
        return {}


def _vendor():
    """Windows installs carry the QR reader and PDF renderer in app/vendor (app updates don't touch site-packages)."""
    import sys
    v = Path(__file__).with_name("vendor")
    if v.is_dir() and str(v) not in sys.path:
        sys.path.append(str(v))


def _page_images(data: bytes, ext: str, dpi=300):
    """Each page of a scan as a PIL image (PDFs rendered with pdfium)."""
    from PIL import Image
    if ext == ".pdf":
        _vendor()
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(data)
        try:
            for i in range(min(len(doc), 40)):
                yield doc[i].render(scale=dpi / 72).to_pil()
        finally:
            doc.close()
        return
    im = Image.open(io.BytesIO(data))
    for i in range(min(getattr(im, "n_frames", 1), 40)):
        im.seek(i)
        yield im.copy()


def qr_tags(data: bytes, ext: str) -> dict:
    """{page number (1-based): {meet, kind, stamp, page}} for every page whose MeetDeck QR code can be read."""
    out = {}
    _vendor()
    try:
        import zxingcpp
    except ImportError:
        return out
    try:
        for n, im in enumerate(_page_images(data, ext), 1):
            # the code sits in the top right corner: read just that corner first (faster, and works on rough scans)
            im = im.convert("L")
            if im.size[0] < 2000:          # a low-resolution scan: enlarge so the small code has enough pixels
                im = im.resize((im.size[0] * 2, im.size[1] * 2))
            w, h = im.size
            found, rot = None, 0
            for box in ((int(w * 0.6), 0, w, int(h * 0.3)), (0, 0, w, h)):
                for b in zxingcpp.read_barcodes(im.crop(box)):
                    t = b.text or ""
                    if t.startswith("MD1|"):
                        found = t
                        # how far the page is turned clockwise (a landscape sheet scanned sideways: 90 or 270)
                        rot = int(round((getattr(b, "rotation", None) if hasattr(b, "rotation") else b.orientation) or 0))
                        break
                if found:
                    break
            if found:
                parts = found.split("|")
                if len(parts) >= 5:
                    out[n] = {"meet": parts[1], "kind": parts[2], "stamp": parts[3], "page": int(parts[4]) if parts[4].isdigit() else 0,
                              "rot": (round(rot / 90) * 90) % 360}
    except Exception as x:
        print("scan QR:", x)
    return out


def upright(data: bytes, ext: str, turn: dict) -> bytes:
    """The scan with each page in turn ({page: degrees it's turned clockwise}) turned back upright."""
    if ext == ".pdf":
        from pypdf import PdfReader, PdfWriter
        r, w = PdfReader(io.BytesIO(data)), PdfWriter()
        for n, pg in enumerate(r.pages, 1):
            if turn.get(n):
                pg.rotate((360 - turn[n]) % 360)         # pypdf turns clockwise
            w.add_page(pg)
        b = io.BytesIO()
        w.write(b)
        return b.getvalue()
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    frames = []
    for i in range(getattr(im, "n_frames", 1)):
        im.seek(i)
        f = im.copy()
        frames.append(f.rotate(turn[i + 1], expand=True) if turn.get(i + 1) else f)   # PIL turns counter-clockwise
    b = io.BytesIO()
    fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".tif": "TIFF", ".tiff": "TIFF"}.get(ext, "PNG")
    if fmt == "JPEG":
        frames[0].convert("RGB").save(b, fmt, quality=92)
    else:
        frames[0].save(b, fmt, save_all=len(frames) > 1, append_images=frames[1:])
    return b.getvalue()


def meet_of(data: bytes, name: str) -> str:
    """The meet a scanned file's QR codes point to ('' when none can be read)."""
    tags = qr_tags(data, Path(name).suffix.lower())
    meets = {t["meet"] for t in tags.values()}
    return meets.pop() if len(meets) == 1 else ""


def turn_pages(d: Path, sid: str, turn: dict) -> bool:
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


def _content_box(im):
    """(left, top, right, bottom) of what's on a scanned page, as fractions - the paper slip, not the bare scanner glass
    around it (that scans pure white; paper scans a shade grey with print on it). None when it fills the page."""
    g = im.convert("L")
    g.thumbnail((600, 600))
    w, h = g.size
    px = g.load()
    cols = [sum(1 for y in range(0, h, 2) if px[x, y] < 238) / (h / 2) for x in range(w)]
    rows = [sum(1 for x in range(0, w, 2) if px[x, y] < 238) / (w / 2) for y in range(h)]

    def span(v, n):
        on = [i for i, f in enumerate(v) if f > 0.03]
        if not on:
            return 0, n
        return on[0], on[-1] + 1
    x0, x1 = span(cols, w)
    y0, y1 = span(rows, h)
    m = 0.01
    box = (max(0, x0 / w - m), max(0, y0 / h - m), min(1, x1 / w + m), min(1, y1 / h + m))
    if (box[2] - box[0]) * (box[3] - box[1]) > 0.85:
        return None
    return box


def crop_pages(d: Path, sid: str, pages) -> int:
    """Cut the bare scanner glass off these pages of a stored scan (a small DQ slip on a letter-size scan). The first
    original is kept next to it. Returns how many pages were cropped."""
    rec = next((s for s in load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        return 0
    pages = {int(p) for p in pages}
    p = path_of(d, rec)
    data, ext = p.read_bytes(), rec["ext"]
    done = {}
    if ext == ".pdf":
        _vendor()
        import pypdfium2 as pdfium
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import RectangleObject
        doc = pdfium.PdfDocument(data)
        try:
            boxes = {n: _content_box(doc[n - 1].render(scale=1.0).to_pil()) for n in pages if n <= len(doc)}
        finally:
            doc.close()
        r, wr = PdfReader(io.BytesIO(data)), PdfWriter()
        for n, pg in enumerate(r.pages, 1):
            b = boxes.get(n)
            if b:
                mb = pg.mediabox
                mx, my, w, h = float(mb.left), float(mb.bottom), float(mb.width), float(mb.height)
                rot = int(pg.get("/Rotate") or 0) % 360
                pts = []
                for fx, fy in ((b[0], b[1]), (b[2], b[3])):          # fractions of the page as shown (turned)
                    if rot == 0:
                        X, Y = fx * w, h - fy * h
                    elif rot == 90:
                        X, Y = fy * w, fx * h
                    elif rot == 180:
                        X, Y = w - fx * w, fy * h
                    else:
                        X, Y = w - fy * w, h - fx * h
                    pts.append((mx + X, my + Y))
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                pg.cropbox = RectangleObject([min(xs), min(ys), max(xs), max(ys)])
                done[n] = [round(v, 3) for v in b]
            wr.add_page(pg)
        out = io.BytesIO()
        wr.write(out)
        new = out.getvalue()
    else:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if getattr(im, "n_frames", 1) > 1 or 1 not in pages:
            return 0
        b = _content_box(im)
        if not b:
            return 0
        W, H = im.size
        im = im.crop((int(b[0] * W), int(b[1] * H), int(b[2] * W), int(b[3] * H)))
        o = io.BytesIO()
        fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".tif": "TIFF", ".tiff": "TIFF"}.get(ext, "PNG")
        (im.convert("RGB") if fmt == "JPEG" else im).save(o, fmt, **({"quality": 92} if fmt == "JPEG" else {}))
        new = o.getvalue()
        done[1] = [round(v, 3) for v in b]
    if not done:
        return 0
    orig = _dir(d) / f"{sid}.orig{ext}"
    if not orig.exists():
        orig.write_bytes(data)
    tmp = p.with_name(p.name + ".cropping")
    tmp.write_bytes(new)
    os.replace(tmp, p)

    def fn(idx):
        for s in idx["scans"]:
            if s["id"] == sid:
                s["cropped"] = {**(s.get("cropped") or {}), **{str(k): v for k, v in done.items()}}
                s["bytes"] = len(new)
    update(d, fn)
    return len(done)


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


def add(d: Path, data: bytes, name: str, source: str) -> dict:
    ext = Path(name).suffix.lower()
    if ext not in EXTS:
        raise ValueError("Scans can be PDF, JPG, PNG or TIFF")
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    tags = qr_tags(data, ext)
    turn = {n: t.get("rot", 0) for n, t in tags.items() if t.get("rot")}
    if turn:                       # pages scanned sideways or upside down: keep the original, read and show them upright
        try:
            up = upright(data, ext, turn)
            (_dir(d) / f"{sid}.orig{ext}").write_bytes(data)
            data = up
        except Exception as x:
            print("scan upright:", x)
            turn = {}
    (_dir(d) / f"{sid}{ext}").write_bytes(data)
    rec = {"id": sid, "name": name, "ext": ext, "bytes": len(data), "source": source,
           "received": time.strftime("%Y-%m-%d %H:%M:%S"), "status": "new", "pages": [], "error": "",
           "qr": {str(k): v for k, v in tags.items()}}
    if turn:
        rec["turned"] = {str(k): v for k, v in turn.items()}
    update(d, lambda idx: idx["scans"].append(rec))
    return rec


# ---------------- tidying the scanner's folder ----------------
_BAD = '<>:"/\\|?*'


def safe_name(s: str, n=90) -> str:
    out = "".join("-" if ch in _BAD or ord(ch) < 32 else ch for ch in (s or "")).strip(" .")
    return out[:n].strip(" .") or "scan"


def describe(rec: dict) -> str:
    """A file name that says what the scan is: 'Referee - Ev 12 H1-4, Ev 13 H1', 'Timer sheet - ...', 'Blank page'."""
    kinds, evs = [], {}
    for p in rec.get("pages") or []:
        k = p.get("kind") or "other"
        if k not in kinds:
            kinds.append(k)
        for h in p.get("heats") or []:
            try:
                evs.setdefault(int(h.get("event")), set()).add(int(h.get("heat")))
            except (TypeError, ValueError):
                pass
    label = {"referee": "Referee", "reference": "Referee (reference copy)", "replaced": "Replaced by a newer scan", "timer": "Timer sheet", "dq": "DQ slip", "blank": "Blank page", "other": "Scan"}
    head = " + ".join(label.get(k, "Scan") for k in kinds if k != "blank" or len(kinds) == 1) or "Scan"
    if not evs:
        return head
    def hs(h):
        h = sorted(h)
        return f"H{h[0]}" if len(h) == 1 else (f"H{h[0]}-{h[-1]}" if h == list(range(h[0], h[-1] + 1)) else "H" + ",".join(map(str, h)))
    parts = [f"Ev {e} {hs(h)}" for e, h in sorted(evs.items())]
    return f"{head} - " + ", ".join(parts)


def tidy(d: Path, sid: str):
    """After a scan is read: rename it (in MeetDeck and in the scanner's meet subfolder) to what it is."""
    rec = next((s for s in load(d)["scans"] if s["id"] == sid), None)
    if not rec or rec.get("status") != "done":
        return
    base = safe_name(describe(rec))
    stamp = (rec.get("received") or "")[11:16].replace(":", "")
    new = f"{base} ({stamp}){rec['ext']}" if stamp else f"{base}{rec['ext']}"
    src = rec.get("src_path")
    if src:
        try:
            sp = Path(src)
            if sp.is_file():
                dest = sp.with_name(new)
                i = 2
                while dest.exists() and dest != sp:
                    dest = sp.with_name(f"{Path(new).stem} {i}{rec['ext']}")
                    i += 1
                if dest != sp:
                    sp.rename(dest)
                src, new = str(dest), dest.name
        except OSError as x:
            print("scan rename:", x)
    def fn(idx):
        for s in idx["scans"]:
            if s["id"] == sid:
                s.setdefault("original_name", s.get("name"))
                s.update(name=new, src_path=src)
    update(d, fn)


def path_of(d: Path, rec: dict) -> Path:
    return d / "scans" / f"{rec['id']}{rec['ext']}"


# ---------------- reading with Claude ----------------
SYSTEM = """You read scanned paper forms from a high school swim meet's timing table. Most are the referee's program:
printed event titles ("Event 12  Girls 100 Yard Freestyle"), "Heat N of M" headings, a row per lane with the swimmer or
relay team, a small DQ checkbox, one or two Code boxes and an Infraction box, and under each heat an order-of-finish row
of boxes labelled 1st, 2nd, 3rd... where the referee writes lane numbers. Older referee programs have no boxes: there the
referee writes DQ notes and codes by hand beside the lane.

Report every page. For each heat printed on a page give the printed event number and heat number, every lane the
referee marked as a DQ (box checked, a code written, an infraction written, or a handwritten DQ note) with exactly what
is written, and the order of finish as the lane numbers written in the place boxes (only boxes with something in them,
in place order). Copy handwriting as written - never invent a DQ or a lane. Writing that has been crossed out or
scribbled over was taken back by the referee: it is not a DQ - leave that lane out (mention it in the heat's note). When a mark, letter or digit is hard to read,
give your best reading and set unsure. List every heat on the page even when nothing is written (empty dqs and finish),
so it's clear the page was read.

Timer sheets (kind "timer") are one lane's page: rows of "Lane N  Heat H  swimmer or relay ... ____ ____ ____  [box]"
under printed event titles; the three blanks are the lane's timers 1, 2 and 3 (left to right) and the box is "Soft Touch ?".
For a timer sheet give each event/heat row as a heat with that lane in "watches": the times exactly as written in each of
the three blanks (m:ss.hh or ss.hh, "" for a blank left empty) and whether the soft-touch box is checked. Copy digits
as written; set unsure when a digit is hard to read. A row with nothing written still gets listed with empty times.
DQ slips (kind "dq") are the stroke and turn judge's disqualification slip for one swimmer or relay: event number, heat,
lane, the swimmer's name, the infraction and/or code, often initials or a signature. Give it as one heat (the event and
heat written on the slip) with that lane in dqs - the code and infraction exactly as written. A page holding several
slips (a sheet of them, or slips scanned together) gets one heat entry per slip.
Other pages (a note, a blank page) get the matching kind and a short note.

Give your answer only by calling the report_pages tool, once, with every page."""

TOOL = {
    "name": "report_pages",
    "description": "What is written on each scanned page.",
    "input_schema": {
        "type": "object",
        "properties": {"pages": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "page": {"type": "integer", "description": "1-based page number in the file"},
                "kind": {"type": "string", "enum": ["referee", "timer", "dq", "other", "blank"]},
                "turned": {"type": "integer", "enum": [0, 90, 180, 270],
                           "description": "how the page's printing is turned as scanned: 0 upright; 90 turned clockwise "
                                          "(lines of text run top to bottom); 180 upside down; 270 turned counter-clockwise "
                                          "(lines of text run bottom to top)"},
                "note": {"type": "string", "description": "anything else written on the page worth knowing"},
                "heats": {"type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "event": {"type": "integer"},
                        "heat": {"type": "integer"},
                        "dqs": {"type": "array", "items": {
                            "type": "object",
                            "properties": {
                                "lane": {"type": "integer"},
                                "box_checked": {"type": "boolean"},
                                "code": {"type": "string", "description": "DQ code as written, e.g. 7B; empty if none"},
                                "code2": {"type": "string", "description": "second code (medley events), empty if none"},
                                "infraction": {"type": "string", "description": "words written, empty if none"},
                                "unsure": {"type": "boolean"}},
                            "required": ["lane", "code", "infraction", "unsure"]}},
                        "finish": {"type": "array", "items": {
                            "type": "object",
                            "properties": {"place": {"type": "integer"}, "lane": {"type": "integer"}, "unsure": {"type": "boolean"}},
                            "required": ["place", "lane"]}},
                        "watches": {"type": "array", "description": "timer sheets: the times the timers wrote", "items": {
                            "type": "object",
                            "properties": {
                                "lane": {"type": "integer"},
                                "times": {"type": "array", "items": {"type": "string"}, "description": "timer 1, 2, 3 as written; \"\" if empty"},
                                "soft_touch": {"type": "boolean"},
                                "unsure": {"type": "boolean"}},
                            "required": ["lane", "times"]}},
                        "note": {"type": "string"}},
                    "required": ["event", "heat", "dqs", "finish"]}}},
            "required": ["page", "kind", "heats"]}}},
        "required": ["pages"]},
}


def _codes_hint() -> str:
    return ("DQ codes this meet uses (code: meaning): " + "; ".join(f"{c['code']}: {c['desc']}" for c in dqcodes.CODES)
            + ". Referees may write codes from the older 2013 sheet (7H walking on bottom, 7J standing on bottom, 7K pulling "
              "on lane line, 7L finish in wrong lane, 7M unsportsmanlike conduct): report the code exactly as written.")


def _content(path: Path, ext: str) -> list:
    data = path.read_bytes()
    if ext == ".pdf":
        if len(data) > 30_000_000:
            raise claude_api.ClaudeError("That PDF is over 30 MB - scan fewer pages per file, or at a lower resolution")
        return [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.b64encode(data).decode()}}]
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
    frames = []
    try:
        for i in range(getattr(im, "n_frames", 1)):     # multi-page TIFF
            im.seek(i)
            frames.append(im.copy())
    except EOFError:
        pass
    out = []
    for fr in frames[:20]:
        fr = fr.convert("L") if fr.mode not in ("L", "RGB") else fr
        fr.thumbnail((2200, 2200))
        b = io.BytesIO()
        fr.save(b, "JPEG", quality=88)
        out.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b.getvalue()).decode()}})
    return out


def read(d: Path, sid: str, key: str, model: str = ""):
    """Send one scan to Claude and keep what it read (runs in a background thread)."""
    rec = next((s for s in load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        return

    def mark(**kw):
        def fn(idx):
            for s in idx["scans"]:
                if s["id"] == sid:
                    s.update(kw)
        update(d, fn)
    mark(status="reading", error="")
    try:
        hint = ""
        for pn, t in sorted((rec.get("qr") or {}).items(), key=lambda x: int(x[0])):
            lay = (load_print(d, t["stamp"]).get("pages") or {}).get(str(t["page"])) or []
            if lay:
                hint += f"\nScan page {pn} is printed page {t['page']}: " + ", ".join(f"event {x['event']} heat {x['heat']}" for x in lay) + "."
        if hint:
            hint = "\n\nThe QR codes on the pages say what was printed on them - use these event and heat numbers:" + hint
        content = _content(path_of(d, rec), rec["ext"]) + [{"type": "text", "text": _codes_hint() + hint + "\n\nReport every page of this scan."}]
        r = claude_api.call(key, content, model=model, max_tokens=16000, system=SYSTEM, timeout=240, tool=TOOL)
        pages = (r.get("data") or {}).get("pages") or []
        mark(status="done", pages=pages, model=r.get("model"), read_at=time.strftime("%Y-%m-%d %H:%M:%S"),
             usage=r.get("usage"), ms=r.get("ms"))
        try:                       # sideways or upside-down pages (a DQ slip scanned crosswise): stored upright
            turn = {int(p["page"]): int(p.get("turned") or 0) for p in pages if p.get("page") and int(p.get("turned") or 0) % 360}
            if turn:
                turn_pages(d, sid, turn)
        except Exception as x:
            print("scan turn:", x)
        try:                       # a DQ slip on a letter-size scan: cut off the bare glass around it
            dq = [int(p["page"]) for p in pages if p.get("page") and p.get("kind") == "dq"]
            if dq:
                crop_pages(d, sid, dq)
        except Exception as x:
            print("scan crop:", x)
        try:
            tidy(d, sid)
        except Exception as x:
            print("scan tidy:", x)
        if ON_READ:
            try:
                ON_READ(d, sid)
            except Exception as x:
                print("scan after read:", x)
    except Exception as e:
        mark(status="error", error=str(e))


def read_async(d: Path, sid: str, key: str, model: str = ""):
    threading.Thread(target=read, args=(d, sid, key, model), daemon=True).start()


# ---------------- checking against the meet ----------------
def _event(m, no):
    for v in m["events"]:
        try:
            if int(v["no"]) == int(no):
                return v
        except (TypeError, ValueError):
            continue
    return None


FINISH_TOL = 1.50          # seconds: closer finishes than this can be in either order on the referee's sheet


def check(m: dict, idx: dict, d: Path | None = None) -> list:
    """Each scan with what it read, checked against the meet: per heat, the finish order next to the order of the
    times, and each DQ next to the swimmer and what the meet already has."""
    out = []
    marks = idx.get("marks") or {}
    # the same printed page scanned again (more written on it since): only the newest scan of it counts
    latest = {}
    for s in sorted(idx["scans"], key=lambda x: x.get("received") or ""):
        for p in s.get("pages") or []:
            t = (s.get("qr") or {}).get(str(p.get("page")))
            if t and t.get("stamp"):
                latest[(t["stamp"], t.get("page"), t.get("kind"))] = (s["id"], p.get("page"), s.get("name") or "")
    for s in idx["scans"]:
        pages = []
        qr = s.get("qr") or {}
        for p in s.get("pages") or []:
            heats = []
            tag = qr.get(str(p.get("page")))
            newer = latest.get((tag["stamp"], tag.get("page"), tag.get("kind"))) if tag and tag.get("stamp") else None
            if newer and newer[:2] != (s["id"], p.get("page")):
                pages.append({"page": p.get("page"), "kind": "replaced", "note": f"Scanned again later ({newer[2]}) - the newer scan is used",
                              "heats": [], "lane": None, "replaced_by": newer[0]})
                continue
            printed = []
            if tag and d is not None:
                printed = (load_print(d, tag["stamp"]).get("pages") or {}).get(str(tag["page"])) or []
            if tag and tag.get("kind") == "RX":    # the reference copy of the referee program: kept, never checked
                pages.append({"page": p.get("page"), "kind": "reference", "note": "Reference copy of the referee program - not checked",
                              "heats": [], "lane": None})
                continue
            for h in p.get("heats") or []:
                v = _event(m, h.get("event"))
                hh = {"event": h.get("event"), "heat": h.get("heat"), "note": h.get("note") or "", "found": bool(v)}
                if not v:
                    hh["problem"] = f"No event {h.get('event')} in this meet"
                    heats.append(hh)
                    continue
                hh["label"] = meetdb.ev_label(m, v["ptr"])
                ents = [e for e in m["entries"] if e["event"] == v["ptr"] and e.get("heat") == h.get("heat") and not e.get("scr")]
                by_lane = {e["lane"]: e for e in ents}
                pr = next((x for x in printed if str(x["event"]) == str(h.get("event")) and x["heat"] == h.get("heat")), None)
                if pr and pr.get("ly"):         # where the heat and its lanes were printed (points from the top)
                    hh["pos"] = {"y": pr.get("y"), "ly": pr["ly"], "ph": pr.get("ph") or 792, "relay": bool(pr.get("relay"))}
                    for k_ in ("fmt", "x", "w", "rh", "pw", "h", "fy"):     # referee programs: the heat's column and rows
                        if pr.get(k_) is not None:
                            hh["pos"][k_] = pr[k_]
                if pr:                      # lanes as they were printed: the swimmer the referee saw in that lane
                    keyed = {e["key"]: e for e in m["entries"] if e["event"] == v["ptr"] and not e.get("scr")}
                    moved = {int(ln): keyed[k] for ln, k in pr["lanes"].items() if k in keyed}
                    if moved and any(e.get("heat") != h.get("heat") or e.get("lane") != ln for ln, e in moved.items()):
                        hh["moved"] = True
                    if moved:
                        by_lane = moved
                        ents = list(moved.values())
                if not ents:
                    hh["problem"] = f"Event {h.get('event')} has no heat {h.get('heat')}"
                # finish order: the referee's lanes against the lanes in time order (DQs with a time still swam)
                ref = [f for f in sorted(h.get("finish") or [], key=lambda f: f.get("place") or 99) if f.get("lane")]
                timed = sorted((e for e in ents if (e.get("time") or 0) > 0 and (e.get("stat") or "").strip() not in ("F", "D", "R")),
                               key=lambda e: e["time"])
                fin = {"ref": [{"lane": f["lane"], "unsure": bool(f.get("unsure")), "who": meetdb.who(m, by_lane[f["lane"]]) if f["lane"] in by_lane else ""}
                               for f in ref],
                       "times": [{"lane": e["lane"], "t": e["time"], "who": meetdb.who(m, e)} for e in timed]}
                # compare the lanes the referee wrote that have a time: their order by time against the referee's order
                tl = [e["lane"] for e in timed]
                ref_t = [f["lane"] for f in ref if f["lane"] in tl]
                tl_f = [ln for ln in tl if ln in ref_t]
                fin["empty_lanes"] = [f["lane"] for f in ref if f["lane"] not in by_lane]
                fin["untimed"] = [f["lane"] for f in ref if f["lane"] in by_lane and f["lane"] not in tl]
                by_t = {e["lane"]: e for e in timed}
                fin["times"] = [{"lane": ln, "t": by_t[ln]["time"], "who": meetdb.who(m, by_t[ln])} for ln in tl_f]
                if not ref:
                    fin["verdict"] = "none"
                elif not ref_t:
                    fin["verdict"] = "no_times"
                else:
                    # a referee can't split touches a few tenths apart: only an order the times contradict by more than
                    # FINISH_TOL counts as a mismatch
                    tt = {e["lane"]: e["time"] for e in timed}
                    bad = set()
                    for i in range(len(ref_t)):
                        for j in range(i + 1, len(ref_t)):
                            if tt[ref_t[i]] > tt[ref_t[j]] + FINISH_TOL:
                                bad.update((i, j))
                    fin["diffs"] = sorted(bad)
                    fin["swapped_close"] = bool(not bad and ref_t != tl_f)
                    fin["ref"] = [r for r in fin["ref"] if r["lane"] in tl] + [r for r in fin["ref"] if r["lane"] not in tl]
                    fin["verdict"] = "agree" if not fin["diffs"] and not fin["empty_lanes"] else "differs"
                    ts = fin["times"]   # close finishes the pads may have split differently
                    fin["close"] = [i for i in range(len(ts) - 1) if ts[i + 1]["t"] - ts[i]["t"] <= 0.10]
                fin["item"] = f"{s['id']}:{p.get('page')}:{h.get('event')}:{h.get('heat')}:order"
                fin["state"] = marks.get(fin["item"], "")
                hh["finish"] = fin
                dqs = []
                for i, q in enumerate(h.get("dqs") or []):
                    lane = q.get("lane")
                    e = by_lane.get(lane)
                    written = (q.get("code") or "").strip().upper().replace(" ", "")
                    code = dqcodes.normalize(written)          # the referee's 2013-sheet code -> Meet Manager's
                    code2 = dqcodes.normalize(q.get("code2") or "")
                    item = f"{s['id']}:{p.get('page')}:{h.get('event')}:{h.get('heat')}:{lane}"
                    dd = {"item": item, "lane": lane, "code": code, "code2": code2, "infraction": q.get("infraction") or "",
                          "box": bool(q.get("box_checked")), "unsure": bool(q.get("unsure")), "state": marks.get(item, "")}
                    note = " ".join(str(q.get(k) or "") for k in ("infraction", "code"))
                    dd["ns_note"] = bool(re.search(r"no[\s-]*show|\bns\b|scratch|did\s*n[o']?t\s*swim|\bdns\b", note, re.I)) and code not in dqcodes.BY_CODE
                    if written != code:
                        dd["written"] = written
                    dd["code_ok"] = code in dqcodes.BY_CODE
                    dd["code2_ok"] = not code2 or code2 in dqcodes.BY_CODE
                    if dd["code_ok"]:
                        dd["desc"] = dqcodes.describe(code, v.get("stroke", ""), v.get("ind_rel") == "R")
                        dd["no_time"] = code in dqcodes.NO_TIME
                    if code2 and dd["code2_ok"]:
                        dd["desc2"] = dqcodes.describe(code2, v.get("stroke", ""), True)
                    if not e:
                        dd["problem"] = f"Nobody in lane {lane} in this heat"
                    else:
                        st = (e.get("stat") or "").strip()
                        dd.update(key=e["key"], who=meetdb.who(m, e), time=e.get("time") or 0,
                                  meet_dq=(e.get("dq") or "").upper() if st in ("Q", "F", "D") else "", meet_ns=st == "R")
                        # the meet already has this DQ: same code, or the referee wrote no code / something that
                        # isn't a DQ code (a misread, or a number of their own) - the code in the results stands
                        if dd["meet_dq"] and (dd["meet_dq"] == code or not code or not dd["code_ok"]):
                            dd["already"] = True
                        # the referee wrote "no show" (or NS / scratch) in the DQ space: not a DQ - it agrees when the
                        # meet has this lane as a no-show
                        if dd["ns_note"] and dd["meet_ns"]:
                            dd["already"] = True
                    dqs.append(dd)
                hh["dqs"] = dqs
                heats.append(hh)
            lane = None                     # a timer sheet is for one lane: the lane most of its rows are for
            if p.get("kind") == "timer":
                import collections, re as _re
                ls = collections.Counter(w.get("lane") for h in p.get("heats") or [] for w in h.get("watches") or [] if w.get("lane"))
                lane = ls.most_common(1)[0][0] if ls else None
                if not lane:
                    mm = _re.search(r"\blane\s*(\d+)", p.get("note") or "", _re.I)
                    lane = int(mm.group(1)) if mm else None
            pages.append({"page": p.get("page"), "kind": p.get("kind"), "note": p.get("note") or "", "heats": heats, "lane": lane,
                          "printed": {"stamp": tag["stamp"], "page": tag["page"], "kind": tag.get("kind", "")} if tag else None})
        out.append({**{k: s.get(k) for k in ("id", "name", "ext", "bytes", "source", "received", "status", "error", "model", "read_at", "drive_at", "drive_err", "watch_fill")},
                    "qr_pages": len(qr),
                    "pages": pages})
    return out[::-1]                       # newest first
