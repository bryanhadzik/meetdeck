"""Referee program v3: DQ box, code box(es), infraction box per lane and an order-of-finish row per heat (v2's goals),
laid out to use no more paper than the original referee program.

Variants:
  A - landscape, one full-width column, every event starts a new page (heats spill onto the next page), big infraction box
  B - landscape, two heat columns, events flow into the next free column (fewest pages)
  C - portrait, one column, compact rows, events flow (closest to v1's look)
"""
import datetime as dt
import io

from reportlab.lib.pagesizes import letter, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from heatsheet import _blocks, _fonts, _name, event_title

VARIANTS = {
    #     page size        cols  packed  row   relay row  label
    "A": (landscape(letter), 1, False, 23.5, 44.0, "landscape, one event per page"),
    "B": (landscape(letter), 2, True, 15.5, 25.0, "landscape, events share pages"),
    "C": (letter, 1, True, 14.0, 23.0, "portrait, compact"),
}
# event title size, heat label size, heat label height
TEXT = {"A": (15.0, 13.0, 18.0)}
SCALE = {"A": 1.3}      # DQ A never fits more than two heats a page: everything drawn this much bigger to fill it
TEXT_DEFAULT = (10.5, 8.5, 12.0)
M = 18.0            # page margin
GUT = 18.0          # between columns
HEAD = 70.0         # first line under the page header
EV_H = 24.0         # event title + column labels
HEAT_LBL = 12.0
FIN_H = 18.0        # order of finish boxes
GAP = 10.0


class _Ref3:
    def __init__(self, m, licensee, printed, variant, tag=None):
        self.m, self.licensee, self.printed = m, licensee, printed
        self.tag = tag                  # "MD1|<meet>|R|<stamp>": a QR on every page so a scan can be matched to it
        self.layout = {}                # page -> [{event, heat, lanes: {lane: entry key}}] as printed
        self.size, self.ncols, self.packed, self.row_i, self.row_r, self.label = VARIANTS[variant]
        self.ev_size, self.heat_size, self.heat_lbl = TEXT.get(variant, TEXT_DEFAULT)
        self.k = k = SCALE.get(variant, 1.0)
        self.fin_h = FIN_H * k
        self.W, self.H = self.size
        self.reg, self.bold = _fonts()
        self.buf = io.BytesIO()
        self.c = canvas.Canvas(self.buf, pagesize=self.size)
        self.c.setTitle(f"{m['meet']['name']} - Referee Program")
        self.page, self.col, self.y = 0, 0, 0.0
        self.cw = (self.W - 2 * M - GUT * (self.ncols - 1)) / self.ncols
        self.bottom = self.H - 22.0
        wide = self.ncols == 1
        # x offsets inside a column
        self.x_lane = 10.0 * k
        self.x_name = 22.0 * k
        self.w_name = (150.0 if wide else 116.0) * k
        self.x_sch = self.x_name + self.w_name + 6.0
        self.w_sch = (64.0 if wide else 46.0) * k
        self.x_dq = self.x_sch + self.w_sch + 6.0
        self.x_code = self.x_dq + 16.0 * k
        self.w_code = (28.0 if wide else 26.0) * k

    # ---- drawing helpers (top measured from the top of the page) ----
    def fit(self, s, w, bold, size):
        f = self.bold if bold else self.reg
        s = s or ""
        while s and pdfmetrics.stringWidth(s, f, size) > w:
            if size > 6.5:
                size -= 0.25
            else:
                s = s[:-1]
        return s, size

    def text(self, x, top, s, bold=False, size=8.0, align="l", w=None):
        if w:
            s, size = self.fit(s, w, bold, size)
        self.c.setFont(self.bold if bold else self.reg, size)
        base = self.H - (top + size * 0.778)
        (self.c.drawRightString if align == "r" else self.c.drawCentredString if align == "c" else self.c.drawString)(x, base, s)

    def box(self, x, top, w, h, lw=0.7):
        self.c.setLineWidth(lw)
        self.c.rect(x, self.H - top - h, w, h, stroke=1, fill=0)

    # ---- pages and columns ----
    def stamp_qr(self):
        """Small QR in the top right corner: which meet, which printing, which page."""
        if not self.tag or not self.page:
            return
        from reportlab.graphics.barcode.qr import QrCodeWidget
        from reportlab.graphics.shapes import Drawing
        from reportlab.graphics import renderPDF
        sz = 40.0
        w = QrCodeWidget(f"{self.tag}|{self.page}", barLevel="M")
        b = w.getBounds()
        dr = Drawing(sz, sz, transform=[sz / (b[2] - b[0]), 0, 0, sz / (b[3] - b[1]), 0, 0])
        dr.add(w)
        renderPDF.draw(dr, self.c, self.W - M - sz + 4.0, self.H - 16.0 - sz)   # 16 pt: printers clip the top edge

    def new_page(self):
        if self.page:
            self.stamp_qr()
            self.c.showPage()
        self.page += 1
        self.col, self.y = 0, HEAD
        mt = self.m["meet"]
        self.text(M, 22.0, self.licensee, size=8.5)
        stamp = f"MeetDeck - {self.printed.strftime('%I:%M %p').lstrip('0')}  {self.printed.month}/{self.printed.day}/{self.printed.year}  Page {self.page}"
        self.text(self.W - M - (50.0 if self.tag else 0.0), 22.0, stamp, size=8.5, align="r")
        try:
            d = dt.date.fromisoformat(mt["start"])
            when = f"{d.month}/{d.day}/{d.year}"
            try:                              # a multi-day meet: "12/18/2026 to 12/19/2026"
                e_ = dt.date.fromisoformat(mt.get("end") or "")
                if e_ > d:
                    when += f" to {e_.month}/{e_.day}/{e_.year}"
            except Exception:
                pass
        except Exception:
            when = mt.get("start") or ""
        # the title gets the room between the licensee (left) and the printed stamp + QR (right) - never under them
        side = max(pdfmetrics.stringWidth(self.licensee or "", self.reg, 8.5),
                   pdfmetrics.stringWidth(stamp, self.reg, 8.5) + (50.0 if self.tag else 0.0)) + 12.0
        self.text(self.W / 2, 22.0, f"{mt['name']} - {when}" if when else mt["name"], bold=True, size=10.0, align="c",
                  w=self.W - 2 * M - 2 * side)
        from heatsheet import COPY_TITLE
        self.text(self.W / 2, 35.0, "Referee Program" + (f" - {COPY_TITLE[self.copy]}" if getattr(self, "copy", "") in COPY_TITLE else ""),
                  bold=True, size=10.0, align="c")
        self.c.setLineWidth(0.8)
        self.c.line(M, self.H - 52.0, self.W - M, self.H - 52.0)
        if self.ncols == 2:
            self.c.setLineWidth(0.5)
            x = M + self.cw + GUT / 2
            self.c.line(x, self.H - 58.0, x, self.H - self.bottom)

    def next_col(self):
        if self.col + 1 < self.ncols:
            self.col += 1
            self.y = HEAD
        else:
            self.new_page()

    @property
    def x0(self):
        return M + self.col * (self.cw + GUT)

    def ncodes(self, v):
        return 2 if (v.get("stroke") or "").upper() == "E" else 1

    def heat_h(self, lanes, relay):
        return self.heat_lbl + len(lanes) * (self.row_r if relay else self.row_i) + 4.0 + self.fin_h + GAP

    def ev_header(self, v, cont=False):
        x, y = self.x0, self.y
        no = f"{v['no']}{v.get('ltr') or ''}"
        title = f"Event {no}  " + event_title(v, self.m["meet"].get("course") or 3).split(" ", 1)[1] + ("  (continued)" if cont else "")
        self.text(x, y, title, bold=True, size=self.ev_size, w=self.cw)
        relay = v["ind_rel"] == "R"
        ly = y + self.ev_size + 3.5
        hs, k = 7.0 * self.k, self.k
        self.text(x + self.x_lane, ly, "Lane", bold=True, size=hs, align="c")
        self.text(x + self.x_name, ly, "Team" if relay else "Name", bold=True, size=hs)
        self.text(x + self.x_sch, ly, "Relay" if relay else "School", bold=True, size=hs)
        self.text(x + self.x_dq + 5.5 * k, ly, "DQ", bold=True, size=hs, align="c")
        self.text(x + self.x_code, ly, "Codes" if self.ncodes(v) == 2 else "Code", bold=True, size=hs)
        self.text(x + self.inf_x(v), ly, "Infraction", bold=True, size=hs)
        self.c.setLineWidth(0.8)
        self.c.line(x, self.H - (ly + 9.0 * k), x + self.cw, self.H - (ly + 9.0 * k))
        self.y += EV_H + (self.ev_size - 10.5) + 7.0 * (self.k - 1)

    def inf_x(self, v):
        return self.x_code + self.ncodes(v) * (self.w_code + 3.0) + 3.0

    def heat(self, v, hi, nheats, lanes):
        relay = v["ind_rel"] == "R"
        aths, teams = self.m["athletes"], self.m["teams"]
        x, rh, nc, xi = self.x0, (self.row_r if relay else self.row_i), self.ncodes(v), self.inf_x(v)
        self.text(x, self.y + 1.0, f"Heat {hi + 1} of {nheats}", bold=True, size=self.heat_size)
        # where it went on the page (points from the top left), so a scan of it can mark the heat and each lane
        ent = {"event": v["no"], "heat": hi + 1, "lanes": {str(ln + 1): e["key"] for ln, e in enumerate(lanes) if e},
               "fmt": 2, "y": round(self.y, 1), "x": round(x, 1), "w": round(self.cw, 1), "rh": round(rh, 1),
               "pw": round(self.W, 1), "ph": round(self.H, 1), "relay": relay, "ly": {}}
        self.layout.setdefault(self.page, []).append(ent)
        y = self.y + self.heat_lbl
        for j, e in enumerate(lanes):
            ent["ly"][str(j + 1)] = round(y, 1)
            bh = rh - 3.0
            self.c.setStrokeGray(0.8)
            self.c.setLineWidth(0.35)
            self.c.line(x, self.H - (y + rh), x + self.cw, self.H - (y + rh))
            self.c.setStrokeGray(0)
            sc = self.k
            self.text(x + self.x_lane, y + 2.5 * sc, str(j + 1), bold=True, size=9.5 * sc, align="c")
            self.box(x + self.x_dq, y + 2.0 * sc, 11.0 * sc, 11.0 * sc)
            for k in range(nc):
                self.box(x + self.x_code + k * (self.w_code + 3.0), y + 1.5, self.w_code, bh)
            self.box(x + xi, y + 1.5, self.cw - xi, bh)
            if e:
                if relay:
                    tm = teams.get(e["team"], {})
                    big = rh >= 30                      # roomier rows (DQ A): bigger legs, spaced to fit inside the row
                    ty, tsz = (2.5, 9.0 * sc) if big else (1.2, 8.5)
                    self.text(x + self.x_name, y + ty, tm.get("short") or tm.get("abbr") or tm.get("name") or "", size=tsz, w=self.w_name)
                    self.text(x + self.x_sch, y + ty, e.get("ltr") or "", size=tsz)
                    legs = [aths.get(a) for a in (e.get("legs") or [])[:4]] + [None] * 4
                    lw = (self.w_name + self.w_sch) / 2
                    # compact rows: team line, then two lines of swimmers, all inside the row and clear of its line
                    lsz, l0, lstep = (7.2 * sc, 9.0 + 6.0 * sc, 10.0 * sc) if big else (6.0, rh - 13.2, 6.2)
                    for k in range(4):
                        if legs[k]:
                            self.text(x + self.x_name + (k % 2) * lw, y + l0 + (k // 2) * lstep, f"{k + 1}) {_name(legs[k])}", size=lsz, w=lw - 3)
                else:
                    a_ = aths.get(e["ath"], {})
                    tm = teams.get(a_.get("team"), {})
                    self.text(x + self.x_name, y + 2.5 * sc, _name(a_), size=9.0 * sc, w=self.w_name)
                    self.text(x + self.x_sch, y + 3.0 * sc, tm.get("short") or tm.get("abbr") or tm.get("name") or "", size=7.5 * sc, w=self.w_sch)
            y += rh
        # order of finish: the referee writes the lane in each place's box
        y += 4.0
        sc = self.k
        self.text(x, y + 1.0, "Finish", bold=True, size=7.5 * sc)
        self.text(x, y + 9.5 * sc, "(lane)", size=6.0 * sc)
        n = len(lanes)
        bx = x + 30.0 * sc
        bw = min(30.0 * sc, (self.cw - 30.0 * sc) / max(n, 1) - 3.0)
        for k in range(n):
            self.box(bx + k * (bw + 3.0), y, bw, self.fin_h, lw=0.9)
            self.text(bx + k * (bw + 3.0) + 1.5, y + 1.2, ("1st", "2nd", "3rd")[k] if k < 3 else f"{k + 1}th", size=5.0 * self.k)
        ent["fy"], ent["h"] = round(y, 1), round(y + self.fin_h - ent["y"], 1)
        self.y = y + self.fin_h + GAP

    def render(self):
        for v, heats in _blocks(self.m):
            relay = v["ind_rel"] == "R"
            first = self.heat_h(heats[0], relay)
            if not self.page:
                self.new_page()
            elif not self.packed:
                self.new_page()
            elif self.y + EV_H + (self.ev_size - 10.5) + 7.0 * (self.k - 1) + first > self.bottom:
                self.next_col()
            elif relay:                         # a relay that fits a whole column isn't split: it starts a new one
                hdr = EV_H + (self.ev_size - 10.5) + 7.0 * (self.k - 1)
                whole = hdr + sum(self.heat_h(ln, relay) for ln in heats) - GAP
                if HEAD + whole <= self.bottom and self.y + whole > self.bottom:
                    self.next_col()
            self.ev_header(v)
            for hi, lanes in enumerate(heats):
                if self.y + self.heat_h(lanes, relay) - GAP > self.bottom:
                    self.next_col()
                    self.ev_header(v, cont=True)
                self.heat(v, hi, len(heats), lanes)
        if not self.page:
            self.new_page()
        self.stamp_qr()
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


def referee3_pdf(m, licensee="", variant="A", printed=None, tag=None, layout=None, copy="") -> bytes:
    """tag: QR prefix for each page; layout: a dict filled with what each page printed (for reading scans)."""
    if printed is None:
        try:
            from zoneinfo import ZoneInfo
            printed = dt.datetime.now(ZoneInfo("America/Denver"))
        except Exception:
            printed = dt.datetime.now()
    r = _Ref3(m, licensee, printed, variant, tag)
    r.copy = copy
    pdf = r.render()
    if layout is not None:
        layout.update(r.layout)
    return pdf
