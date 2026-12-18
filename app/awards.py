"""Award labels on Avery 5160 / 8160 sheets (30 labels: 3 across, 10 down, 2-5/8" x 1").

awards_pdf(m, event=0, skip=0): one label per placed swimmer - top 16 individual, top 8 relays - in event order,
packed onto the sheet. event=N prints just that event. skip=K leaves the first K labels of the first sheet empty
(a sheet that's partly used). test_pdf(): one sheet with every label outlined and numbered, to check the printer
lines up before printing on the real stickers.
Print at 100% (no "fit to page") - MeetDeck's Print now already does.
"""
import io

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

import meetdb

IN = 72.0
PAGE_W, PAGE_H = letter
COLS, ROWS = 3, 10
LBL_W, LBL_H = 2.625 * IN, 1.0 * IN
LEFT, TOP = 0.1875 * IN, 0.5 * IN
PITCH_X, PITCH_Y = 2.75 * IN, 1.0 * IN
PAD = 0.09 * IN
TOP_IND, TOP_REL = 16, 8

SEX = {"F": "Women", "W": "Women", "G": "Women", "M": "Men", "B": "Men", "X": "Mixed"}
STROKE = {"A": "Freestyle", "B": "Backstroke", "C": "Breaststroke", "D": "Butterfly", "E": "IM"}
UNIT = {1: "M", 2: "M", 3: ""}


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def event_label(v, course=3) -> str:
    relay = v.get("ind_rel") == "R"
    stroke = ("Medley Relay" if v.get("stroke") == "E" else "Freestyle Relay") if relay else STROKE.get(v.get("stroke"), v.get("stroke") or "")
    sex = SEX.get((v.get("gender") or "").upper(), "")
    return " ".join(x for x in (sex, f"{v.get('dist') or ''}{UNIT.get(course, '')}", stroke) if x)


def _school(t: dict) -> str:
    n = (t or {}).get("name") or (t or {}).get("abbr") or ""
    for suf in (" High School", " HS", " H.S."):
        if n.endswith(suf):
            n = n[: -len(suf)]
    return n


def placed(m, v) -> list:
    """[(place, entry)] for the swims that get an award: no exhibition, DQ or scratch; ties share a place."""
    ents = [e for e in m["entries"] if e["event"] == v["ptr"] and not e["scr"]]
    fin = sorted((e for e in ents if e["time"] and not (e["stat"] or "").strip() and not e.get("exh")), key=lambda e: e["time"])
    top = TOP_REL if v.get("ind_rel") == "R" else TOP_IND
    out, place, prev = [], 0, None
    for i, e in enumerate(fin):
        if prev is None or abs(e["time"] - prev) > 0.001:
            place = i + 1
        prev = e["time"]
        if place > top:
            break
        out.append((place, e))
    return out


def labels(m, event: int = 0) -> list:
    """Everything that goes on the labels, in event order: dicts with event, place, who, school, legs, time."""
    course = m["meet"].get("course") or 3
    aths, teams = m["athletes"], m["teams"]
    nm = lambda a: f"{a.get('pref') or a.get('first', '')} {a.get('last', '')}".strip() if a else ""
    out = []
    for v in sorted(m["events"], key=lambda v: (v.get("order") or (99, v["no"]), v["no"])):
        if event and v["no"] != event:
            continue
        relay = v.get("ind_rel") == "R"
        for place, e in placed(m, v):
            if relay:
                t = teams.get(e["team"], {})
                who = f"{_school(t)} {e.get('ltr') or ''}".strip()
                legs = [nm(aths.get(x)) for x in (e.get("legs") or [])[:4] if x]
                school = ""
            else:
                a = aths.get(e["ath"], {})
                who, legs, school = nm(a), [], _school(teams.get(a.get("team"), {}))
            out.append({"no": v["no"], "event": event_label(v, course), "place": place, "who": who, "school": school,
                        "legs": legs, "time": meetdb.fmt_time(e["time"])})
    return out


def _slot(i):
    col, row = i % COLS, (i // COLS) % ROWS
    x = LEFT + col * PITCH_X
    y_top = PAGE_H - TOP - row * PITCH_Y           # label's top edge in PDF coordinates
    return x, y_top


def _fit(c, text, font, size, width, min_size=5.5):
    while size > min_size and c.stringWidth(text, font, size) > width:
        size -= 0.25
    while c.stringWidth(text, font, size) > width and len(text) > 1:
        text = text[:-2] + "…"
    return text, size


def _draw(c, L, x, y_top, meet_line):
    w = LBL_W - 2 * PAD
    x0 = x + PAD
    # line 1: meet name (small)
    t, s = _fit(c, meet_line, "Helvetica", 6.5, w)
    c.setFont("Helvetica", s)
    c.drawString(x0, y_top - PAD - 6, t)
    # line 2: place (big, left) and time (right)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(x0, y_top - PAD - 22, ordinal(L["place"]) + " Place")
    c.setFont("Helvetica-Bold", 11)
    c.drawRightString(x0 + w, y_top - PAD - 21, L["time"])
    # line 3: event
    t, s = _fit(c, f"Event {L['no']}  {L['event']}", "Helvetica-Bold", 8.5, w)
    c.setFont("Helvetica-Bold", s)
    c.drawString(x0, y_top - PAD - 33, t)
    # line 4 (+5): swimmer and school, or relay team and its legs
    if L["legs"]:
        t, s = _fit(c, L["who"], "Helvetica-Bold", 9, w)
        c.setFont("Helvetica-Bold", s)
        c.drawString(x0, y_top - PAD - 44, t)
        t, s = _fit(c, ", ".join(L["legs"]), "Helvetica", 6.5, w)
        c.setFont("Helvetica", s)
        c.drawString(x0, y_top - PAD - 53, t)
    else:
        line = L["who"] + (f"  -  {L['school']}" if L["school"] else "")
        t, s = _fit(c, line, "Helvetica-Bold", 9.5, w)
        c.setFont("Helvetica-Bold", s)
        c.drawString(x0, y_top - PAD - 46, t)


def awards_pdf(m, event: int = 0, skip: int = 0) -> bytes:
    rows = labels(m, event)
    if not rows:
        raise ValueError(("Event %d has" % event if event else "This meet has") + " no placed swims yet - nothing to print")
    mt = m["meet"]
    meet_line = mt.get("name") or ""
    try:
        import datetime as dt
        d = dt.date.fromisoformat(mt.get("start") or "")
        meet_line += f"  -  {d.month}/{d.day}/{d.year}"
    except Exception:
        pass
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setTitle(f"{mt.get('name', '')} - award labels")
    i = max(0, min(COLS * ROWS - 1, int(skip or 0)))
    for L in rows:
        if i and i % (COLS * ROWS) == 0:
            c.showPage()
        _draw(c, L, *_slot(i), meet_line)
        i += 1
    c.showPage()
    c.save()
    return buf.getvalue()


def test_pdf(m=None) -> bytes:
    """One Avery 5160 sheet: every label outlined, numbered and filled with a sample award, to hold up to the
    stickers (or print on plain paper and lay over a sticker sheet) before the real print."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setTitle("Award labels - test sheet (Avery 5160)")
    meet = ((m or {}).get("meet") or {}).get("name") or "Test meet"
    sample = {"no": 4, "event": "Women 200 Freestyle", "place": 1, "who": "Sample Swimmer", "school": "Tooele",
              "legs": [], "time": "2:01.45"}
    for i in range(COLS * ROWS):
        x, y_top = _slot(i)
        c.setLineWidth(0.5)
        c.setDash(2, 2)
        c.roundRect(x, y_top - LBL_H, LBL_W, LBL_H, 0.07 * IN, stroke=1, fill=0)
        c.setDash()
        c.setFont("Helvetica", 6)
        c.drawRightString(x + LBL_W - PAD, y_top - LBL_H + PAD - 1, f"#{i + 1}  row {i // COLS + 1} col {i % COLS + 1}")
        _draw(c, {**sample, "place": (i % 16) + 1}, x, y_top, f"{meet} - TEST")
    c.setFont("Helvetica", 7)
    c.drawCentredString(PAGE_W / 2, 0.2 * IN, "TEST - Avery 5160. Print on plain paper at 100% (no fit to page), lay it over a sticker sheet and hold to the light: the dashed boxes should match the labels.")
    c.showPage()
    c.save()
    return buf.getvalue()
