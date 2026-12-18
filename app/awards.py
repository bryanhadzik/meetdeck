"""Award labels on Avery 5160 / 8160 sheets (30 labels: 3 across, 10 down, 2-5/8" x 1").

awards_pdf(m, event=0, skip=0): (event = the event's ptr) one label per placed swim - top 12 individual, top 3 relays - in event order,
packed onto the sheet. event=N prints just that event. skip=K leaves the first K labels of the first sheet empty
(a sheet that's partly used). test_pdf(): one sheet with every label numbered, to check the printer
lines up before printing on the real stickers.
Print at 100% (no "fit to page") - MeetDeck's direct print already does.
"""
import datetime as dt
import io
import re

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

import meetdb

IN = 72.0
PAGE_W, PAGE_H = letter
COLS, ROWS = 3, 10
PER_SHEET = COLS * ROWS
LBL_W, LBL_H = 2.625 * IN, 1.0 * IN
LEFT, TOP = 0.1875 * IN, 0.5 * IN
PITCH_X, PITCH_Y = 2.75 * IN, 1.0 * IN
PAD = 0.1 * IN
TOP_IND, TOP_REL = 12, 3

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
    """Short school name for a label: "Tooele High School Swimming" -> "Tooele", "Bear River High School (UT)" -> "Bear River"."""
    n = (t or {}).get("name") or (t or {}).get("abbr") or ""
    n = re.sub(r"\s*\((UT|Utah)\)", "", n)
    n = re.sub(r"\s+(Swim(ming)?( (and|&) Dive| Team)?|Aquatics)$", "", n, flags=re.I)
    n = re.sub(r"\s+(High School|H\.?S\.?)$", "", n, flags=re.I)
    return n.strip()


def swum(m, v) -> bool:
    """Every heat of the event is done: each swimmer still in it has a time or a status (DQ, no-show...).
    Awards only print for finished events - places can still change while heats are left to swim."""
    ents = [e for e in m["entries"] if e["event"] == v["ptr"] and not e["scr"]]
    done = lambda e: e["time"] or (e["stat"] or "").strip()
    heats = {e.get("heat") or 0 for e in ents}
    # a heat counts as swum once any lane in it has a result (a no-show nobody marked doesn't hold the event back)
    return bool(ents) and all(any(done(e) for e in ents if (e.get("heat") or 0) == h) for h in heats)


def placed(m, v) -> list:
    """[(place, entry)] for the swims that get an award: no exhibition, DQ or scratch; ties share a place.
    Nothing for an event that hasn't been swum to the end."""
    if not swum(m, v):
        return []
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


def events_with_awards(m) -> list:
    """[{no, event, count}] for events that have placed swims, in event order (the Print menu's event list)."""
    course = m["meet"].get("course") or 3
    out = []
    for v in sorted(m["events"], key=lambda v: (v.get("order") or (99, v["no"]), v["no"])):
        n = len(placed(m, v))
        if n:
            out.append({"no": v["no"], "event": event_label(v, course), "count": n})
    return out


def labels(m, event: int = 0, scored=None) -> list:
    """Everything that goes on the labels, in event order: dicts with no, event, place, who, school, legs, time."""
    course = m["meet"].get("course") or 3
    aths, teams = m["athletes"], m["teams"]
    nm = lambda a: f"{a.get('pref') or a.get('first', '')} {a.get('last', '')}".strip() if a else ""
    out = []
    for v in sorted(m["events"], key=lambda v: (v.get("order") or (99, v["no"]), v["no"])):
        if event and v["ptr"] != event:       # event = the event's ptr, like the other Print menu rows
            continue
        if scored is not None and v["ptr"] not in scored:   # only events scored (Score event) since their last change
            continue
        relay = v.get("ind_rel") == "R"
        for place, e in placed(m, v):
            if relay:
                t = teams.get(e["team"], {})
                who = f"{_school(t)} {e.get('ltr') or ''}".strip() + " Relay"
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
    return LEFT + col * PITCH_X, PAGE_H - TOP - row * PITCH_Y      # label's left and top edges, PDF coordinates


def _fit(c, text, font, size, width, min_size=5.5):
    while size > min_size and c.stringWidth(text, font, size) > width:
        size -= 0.25
    while c.stringWidth(text, font, size) > width and len(text) > 1:
        text = text[:-2] + "…"
    return text, size


def _line(c, x, y, text, font, size, w, right=None):
    t, s = _fit(c, text, font, size, w)
    c.setFont(font, s)
    c.drawString(x, y, t)


def _draw(c, L, x, y_top, meet_line):
    w = LBL_W - 2 * PAD
    x0, top = x + PAD, y_top - PAD
    c.setFillGray(0.35)
    _line(c, x0, top - 5.5, meet_line, "Helvetica", 6.5, w)
    c.setFillGray(0)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(x0, top - 21, ordinal(L["place"]) + " Place")
    c.setFont("Helvetica-Bold", 12)
    c.drawRightString(x0 + w, top - 21, L["time"])
    _line(c, x0, top - 32, f"Event {L['no']}  {L['event']}", "Helvetica-Bold", 8.5, w)
    if L["legs"]:
        _line(c, x0, top - 42.5, L["who"], "Helvetica-Bold", 9, w)
        legs = L["legs"]
        _line(c, x0, top - 50.5, ", ".join(legs[:2]), "Helvetica", 7, w)
        if len(legs) > 2:
            _line(c, x0, top - 58, ", ".join(legs[2:]), "Helvetica", 7, w)
    else:
        _line(c, x0, top - 45, L["who"], "Helvetica-Bold", 10.5, w)
        if L["school"]:
            _line(c, x0, top - 55.5, L["school"], "Helvetica", 8.5, w)


def _meet_line(mt) -> str:
    s = mt.get("name") or ""
    try:
        d = dt.date.fromisoformat(mt.get("start") or "")
        s += f"  -  {d.month}/{d.day}/{d.year}"
    except Exception:
        pass
    return s


def awards_pdf(m, event: int = 0, skip: int = 0, rows=None, scored=None) -> bytes:
    rows = labels(m, event, scored) if rows is None else rows
    if not rows:
        raise ValueError("That event isn't scored yet - its awards print once it's swum to the end and scored (Score event)" if event
                         else "No event is scored yet - awards print for events that are swum to the end and scored (Score event)")
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setTitle(f"{m['meet'].get('name', '')} - award labels")
    ml = _meet_line(m["meet"])
    i = max(0, min(PER_SHEET - 1, int(skip or 0)))
    for L in rows:
        if i and i % PER_SHEET == 0:
            c.showPage()
        _draw(c, L, *_slot(i), ml)
        i += 1
    c.showPage()
    c.save()
    return buf.getvalue()


def test_pdf(m=None) -> bytes:
    """One Avery 5160 sheet with only each label's number in its middle (no names or times): print it on plain paper
    and hold it over a sticker sheet against the light - every number should sit in the middle of its label."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setTitle("Award labels - test sheet (Avery 5160)")
    for i in range(PER_SHEET):
        x, y_top = _slot(i)
        c.setFont("Helvetica-Bold", 16)
        c.drawCentredString(x + LBL_W / 2, y_top - LBL_H / 2 - 5.5, f"Label {i + 1}")
    c.setFont("Helvetica", 7)
    c.drawCentredString(PAGE_W / 2, 0.22 * IN, "TEST SHEET - Avery 5160. Print on plain paper at 100% (no fit to page). Hold it over a sticker sheet "
                                               "against the light: each number should sit in the middle of its label.")
    c.showPage()
    c.save()
    return buf.getvalue()
