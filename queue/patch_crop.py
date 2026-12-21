A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('scans.py', [
('''def orient(d: Path, sid: str, key: str, model: str = "") -> dict:''',
'''def _content_box(im):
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


def orient(d: Path, sid: str, key: str, model: str = "") -> dict:'''),
('''            if turn:
                turn_pages(d, sid, turn)
        except Exception as x:
            print("scan turn:", x)''',
'''            if turn:
                turn_pages(d, sid, turn)
        except Exception as x:
            print("scan turn:", x)
        try:                       # a DQ slip on a letter-size scan: cut off the bare glass around it
            dq = [int(p["page"]) for p in pages if p.get("page") and p.get("kind") == "dq"]
            if dq:
                crop_pages(d, sid, dq)
        except Exception as x:
            print("scan crop:", x)'''),
])

patch('main.py', [
('''    k = (mid, sid, int(n), json.dumps(rec.get("turned") or {}, sort_keys=True))''',
'''    k = (mid, sid, int(n), json.dumps([rec.get("turned"), rec.get("cropped")], sort_keys=True))'''),
('''@app.post("/api/meets/{mid}/scans/{sid}/read")''',
'''@app.post("/api/meets/{mid}/scans/crop")
def scans_crop(mid: str, body: dict = None):
    """Cut the bare scanner glass off DQ slips already read (body {ids: [...]}, or every DQ slip not cropped yet)."""
    d = _dir(mid)
    ids = (body or {}).get("ids")
    out = []
    for s in scans.load(d)["scans"]:
        if (s["id"] in ids) if ids else (s.get("status") == "done" and not s.get("cropped")):
            dq = [int(p["page"]) for p in s.get("pages") or [] if p.get("kind") == "dq" and p.get("page")]
            if dq:
                try:
                    out.append({"id": s["id"], "name": s.get("name"), "cropped": scans.crop_pages(d, s["id"], dq)})
                except Exception as x:
                    out.append({"id": s["id"], "name": s.get("name"), "error": str(x)})
    return {"checked": len(out), "cropped": sum(1 for o in out if o.get("cropped")), "scans": out}


@app.post("/api/meets/{mid}/scans/{sid}/read")'''),
])
print("ok")
