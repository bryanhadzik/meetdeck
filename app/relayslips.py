"""Relay declaration slips ("relay cards"): one slip per relay entry, three to a letter page, laid out like
Meet Manager's relay cards (the sample Braxton sent from the 2026 Thanksgiving Invitational).

Each slip: meet name and the day's date; event (no heat or lane - those can change after printing); team and relay letter, seed time; four numbered
swimmer lines in swim order with the lead-off marked (strokes for medley relays); the T1/T2/T3/official time line.
Declared swimmers are printed; anything not declared is a blank line for the coach. Blank slips (no team) can be
printed per event for the box at the table."""
import datetime as dt
import io

from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

import meetdb

PAGE_W, PAGE_H = letter
SLIP_H = PAGE_H / 3            # three slips a page, cut on the dashed lines
LM, RM = 31.0, PAGE_W - 31.0   # margins measured off the sample (Courier 12, 48 pt left at 110 dpi)
RX = 415.0                     # right column: Heat / Lane / Seed Time
SZ = 12.0
F, FB, FI = "Courier", "Courier-Bold", "Courier-Oblique"
SEX = {"F": "Women", "W": "Women", "G": "Women", "M": "Men", "B": "Men", "X": "Mixed"}
UNIT = {1: "Meter", 2: "Meter", 3: "Yard"}
STROKE = {"A": "Freestyle", "B": "Backstroke", "C": "Breaststroke", "D": "Butterfly", "E": "Medley"}
MEDLEY_LEGS = ("Backstroke", "Breaststroke", "Butterfly", "Freestyle")


def event_line(v, course=3):
    """'Event 16  Men 200 Yard Freestyle Relay - Finals' (Meet Manager's relay card wording)."""
    what = "Medley Relay" if v["stroke"] == "E" else f"{STROKE.get(v['stroke'], v['stroke'])} Relay"
    g = SEX.get(v.get("gender") or v.get("sex"), v.get("gender") or "")
    return f"Event {v['no']}{v.get('ltr') or ''}  {g} {v['dist']} {UNIT.get(course, 'Yard')} {what} - Finals"


def _day_date(m, v):
    """M/D/YYYY of the day the event swims (day 1 = meet start), with the weekday: 'Fri 12/18/2026'."""
    try:
        d = dt.date.fromisoformat(m["meet"]["start"]) + dt.timedelta(days=max(0, int(v.get("day") or 1) - 1))
        return f"{d.strftime('%a')} {d.month}/{d.day}/{d.year}"
    except Exception:
        return m["meet"].get("start") or ""


def _fit(s, font, size, w):
    s = s or ""
    if pdfmetrics.stringWidth(s, font, size) <= w:
        return s, size
    sz = size * w / pdfmetrics.stringWidth(s, font, size)
    if sz >= size * 0.8:
        return s, sz
    sz = size * 0.8
    while s and pdfmetrics.stringWidth(s, font, sz) > w:
        s = s[:-1]
    return s.rstrip(" ,"), sz


class _Slips:
    def __init__(self, m, title):
        self.m = m
        self.buf = io.BytesIO()
        self.c = canvas.Canvas(self.buf, pagesize=letter)
        self.c.setTitle(title)
        self.n = 0
        self.tag, self.layout = None, {}    # tag: QR identifier "MD1|meet|S|stamp" - each slip gets "|<slip no>"

    def text(self, x, top, s, font=F, size=SZ, align="l", w=None):
        if w:
            s, size = _fit(s, font, size, w)
        self.c.setFont(font, size)
        y = PAGE_H - top - size * 0.75
        (self.c.drawRightString if align == "r" else self.c.drawCentredString if align == "c" else self.c.drawString)(x, y, s)

    def line(self, x0, x1, top, w=0.8):
        self.c.setLineWidth(w)
        self.c.line(x0, PAGE_H - top, x1, PAGE_H - top)

    def blank(self, x, top, label, width, value=""):
        """'Heat: ____' with the value written on the line when it's known."""
        self.text(x, top, label)
        x1 = x + pdfmetrics.stringWidth(label + " ", F, SZ)
        if value:
            self.text(x1, top, value)
        else:
            self.line(x1, x1 + width, top + SZ * 0.95)

    def slip(self, v, team="", ltr="", seed=None, heat=0, lane=0, legs=None, key=""):
        """One slip. team "" = blank team line; legs = 4 printed names (None/"" = blank line)."""
        if self.n and self.n % 3 == 0:
            self.c.showPage()
        k = self.n % 3
        self.n += 1
        t0 = k * SLIP_H
        if k:                                    # cut line between slips
            self.c.saveState()
            self.c.setDash(3, 3)
            self.c.setStrokeGray(0.55)
            self.line(14, PAGE_W - 14, t0, 0.5)
            self.c.restoreState()
        mt = self.m["meet"]
        course = int(mt.get("course") or 3)
        y = t0 + 26
        if self.tag:                             # its own QR code: the slips are cut apart, so each one says what it is
            from heatsheet import draw_id_qr
            draw_id_qr(self.c, f"{self.tag}|{self.n}", PAGE_W - 14.0 - 40.0, t0 + 10.0, PAGE_H, sz=40.0)
            self.layout[str(self.n)] = {"event": v["no"], "ptr": v["ptr"], "key": key, "team": team, "ltr": ltr}
        self.text(PAGE_W / 2, y, f"{mt['name']} - {_day_date(self.m, v)}", FB, align="c", w=RM - LM - (110 if self.tag else 0))
        y += 30
        self.text(LM, y, event_line(v, course), w=RM - LM)
        # no heat or lane on the slip: they can change after printing (re-seeds, scratches), so a slip never disagrees
        y += 24
        if team:
            self.text(LM, y, f"{team} - {ltr}", FB, w=RX - LM - 12)
            self.text(RX, y, "Seed Time: " + (seed or "NT"))
        else:
            self.blank(LM, y, "Team:", 250)
            self.blank(LM + 330, y, "Relay:", 24)
            self.blank(RX + 84, y, "Seed:", 36)
        y += 30
        medley = v["stroke"] == "E"
        legs = list(legs or [])[:4] + [None] * (4 - len(legs or []))
        for i, who in enumerate(legs):
            self.text(LM, y, f"{i + 1})")
            if who:
                self.text(LM + 36, y, who, w=330)
            else:
                self.line(LM + 36, LM + 330, y + SZ * 0.95)
            tag = MEDLEY_LEGS[i] if medley else ""
            if i == 0:
                self.text(RX, y, "LEAD-OFF", FB, size=11)
                if tag:
                    self.text(RX + 62, y, f"/ {tag}", FI, size=10)
            elif tag:
                self.text(RX, y, tag, FI, size=10)
            y += 21
        y += 9

    def done(self):
        if not self.n:
            self.text(PAGE_W / 2, 200, "No relay events in this meet", FB, align="c")
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


def _name(m, ath):
    a = m["athletes"].get(ath) if ath else None
    if not a:
        return ""
    g = a.get("grade") or a.get("yr") or ""
    return f"{a.get('last', '')}, {a.get('first', '')}" + (f"  {g}" if g else "")


def relay_entries(m, team=0, sort="team", day=0):
    """The relay entries a print covers, in print order (scratched relays are left out). day: only that day's
    events of a multi-day meet (0 = every day)."""
    evs = {v["ptr"]: v for v in m["events"] if v["ind_rel"] == "R" and (not day or (v.get("day") or 1) == day)}
    ord_ = {p: i for i, p in enumerate(sorted(evs, key=lambda p: (evs[p]["order"], evs[p]["no"])))}
    tname = lambda e: (m["teams"].get(e["team"]) or {}).get("name") or ""
    out = [e for e in m["entries"] if e["kind"] == "R" and e["event"] in evs and not e["scr"] and (not team or e["team"] == team)]
    if sort == "event":
        out.sort(key=lambda e: (ord_[e["event"]], e["heat"] or 99, e["lane"] or 99, tname(e), e.get("ltr") or ""))
    else:
        out.sort(key=lambda e: (tname(e).lower(), ord_[e["event"]], e.get("ltr") or ""))
    return evs, out


def relay_slips_pdf(m, team=0, sort="team", day=0, tag=None, layout=None) -> bytes:
    evs, ents = relay_entries(m, team, sort, day)
    p = _Slips(m, f"{m['meet']['name']} - Relay slips")
    p.tag = tag
    last = None
    for e in ents:
        if sort != "event" and last is not None and e["team"] != last:
            while p.n % 3:                       # by team: each team starts on its own page (a stack per coach)
                p.n += 1
        last = e["team"]
        tm = m["teams"].get(e["team"]) or {}
        name = tm.get("name") or tm.get("short") or tm.get("abbr") or ""
        seed = meetdb.fmt_time(e["seed"]) or "NT"
        if e.get("exh"):
            seed = "X" + seed
        p.slip(evs[e["event"]], name, e.get("ltr") or "A", seed, e.get("heat") or 0, e.get("lane") or 0,
               [_name(m, a) for a in (e.get("legs") or [])], key=e["key"])
    if layout is not None:
        layout.update(p.layout)
    return p.done()


def blank_slips_pdf(m, event=0, per_event=3, tag=None, layout=None) -> bytes:
    """per_event blank slips (no team) for each relay event, or just one event (its Event_ptr)."""
    per_event = max(1, min(60, int(per_event or 3)))
    evs = sorted((v for v in m["events"] if v["ind_rel"] == "R" and (not event or v["ptr"] == event)),
                 key=lambda v: (v["order"], v["no"]))
    p = _Slips(m, f"{m['meet']['name']} - Blank relay slips")
    p.tag = tag
    for v in evs:
        if p.n % 3:                              # each event starts on its own page
            while p.n % 3:
                p.n += 1
        for _ in range(per_event):
            p.slip(v)
    if layout is not None:
        layout.update(p.layout)
    return p.done()
