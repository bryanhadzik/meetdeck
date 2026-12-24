"""Keep a meet database built from the team entries in step with later changes to those entries.

The database is a copy made when it was built ("built from the team entries"). Coaches' files keep
changing afterwards (new files, removed entries, relay swimmers), and Changes at the table also edits
the database directly. So the sync only carries over what changed in the *entries* since the last
sync (a baseline kept in the database's info.json), never undoing changes made at the table:
  - an entry added in the files       -> added to the database (the swimmer too, if they're new)
  - an entry removed from the files   -> scratched in the database (only if it has no result yet)
  - a relay's swimmers changed        -> the database relay gets the new swimmers
Without a baseline (databases built before this existed) only additions are carried over.
"""
from __future__ import annotations

import meetdb


def _who(sw: dict, key: str) -> str:
    s = sw.get(key) or {}
    return "%s|%s" % ((s.get("last") or "").strip().lower(), (s.get("first") or "").strip().lower())


def entry_sigs(st: dict) -> dict:
    """{"ind": {sig: {...}}, "rel": {sig: {...}}} for the active entries in the files."""
    sw = st["swimmers"]
    ind, rel = {}, {}
    for e in st["entries"]:
        if e.get("removed"):
            continue
        if e["kind"] == "ind":
            if not e["swimmers"]:
                continue
            k = e["swimmers"][0]
            ind["%s|%s" % (e["event_no"], _who(sw, k))] = {"event_no": str(e["event_no"]), "swimmer": k, "seed": e.get("seed") or 0}
        else:
            legs = e.get("legs") or {}
            lk = [legs.get(i) or legs.get(str(i)) or "" for i in range(1, 5)]
            rel["%s|%s|%s" % (e["event_no"], e["team"], e.get("relay") or "A")] = {
                "event_no": str(e["event_no"]), "team": e["team"], "ltr": e.get("relay") or "A", "seed": e.get("seed") or 0,
                "legs": [_who(sw, k) if k else "" for k in lk], "leg_keys": lk}
    return {"ind": ind, "rel": rel}


def baseline(sigs: dict) -> dict:
    return {"ind": sorted(sigs["ind"]), "rel": {k: v["legs"] for k, v in sigs["rel"].items()}}


def plan(st: dict, m: dict, base: dict | None) -> dict:
    """What to change in the database: {"add_ath": [...], "add_ind": [...], "scr": [keys], "add_rel": [...], "legs": [...]}"""
    sigs = entry_sigs(st)
    sw = st["swimmers"]
    evno = lambda v: f"{v['no']}{v.get('ltr') or ''}"
    ptr = {evno(v): v["ptr"] for v in m["events"]}
    ath = {}
    for no, a in m["athletes"].items():
        ath.setdefault("%s|%s" % ((a["last"] or "").strip().lower(), (a["first"] or "").strip().lower()), no)
    team_no = {}
    for no, t in m["teams"].items():
        team_no.setdefault(t["abbr"], no)
        team_no.setdefault(f"{t['abbr']}{no}", no)
    db_ind = {(e["event"], e["ath"]): e for e in m["entries"] if e["kind"] == "I"}
    db_rel = {(e["event"], e["team"], e["ltr"] or "A"): e for e in m["entries"] if e["kind"] == "R"}
    out = {"add_ath": [], "add_ind": [], "scr": [], "add_rel": [], "legs": [], "skipped": []}
    base_ind = set(base["ind"]) if base else None
    base_rel = base["rel"] if base else None

    def need_ath(key):
        w = _who(sw, key)
        if w in ath or w in [x["who"] for x in out["add_ath"]]:
            return
        s = sw.get(key) or {}
        t = team_no.get(s.get("team"))
        if t is None:
            out["skipped"].append(f"{s.get('first')} {s.get('last')}: team {s.get('team')} isn't in the meet database")
            return
        out["add_ath"].append({"who": w, "first": s.get("first", ""), "last": s.get("last", ""), "sex": "F" if s.get("gender") == "F" else "M",
                               "team": t, "age": s.get("age") or 0, "yr": s.get("class") or "", "pref": s.get("pref") or "",
                               "initial": s.get("initial") or "", "birth": s.get("dob") or "", "reg": s.get("reg") or ""})

    # individual entries added in the files (all of them when there's no baseline)
    for sig, x in sigs["ind"].items():
        if base_ind is not None and sig in base_ind:
            continue
        p = ptr.get(x["event_no"])
        if p is None:
            out["skipped"].append(f"event {x['event_no']} isn't in the meet database")
            continue
        a = ath.get(_who(sw, x["swimmer"]))
        e = db_ind.get((p, a)) if a is not None else None
        if e and not e["scr"]:
            continue
        if e and e["scr"]:
            if base_ind is not None:        # re-entered in the files since the last sync; without a baseline a
                out["scr"].append((e["key"], False))   # scratch in the database may be a change made at the table
            continue
        if a is None:
            need_ath(x["swimmer"])
        out["add_ind"].append({"ptr": p, "who": _who(sw, x["swimmer"]), "seed": x["seed"]})
    # relays added, or whose swimmers changed
    for sig, x in sigs["rel"].items():
        p, t = ptr.get(x["event_no"]), team_no.get(x["team"])
        if p is None or t is None:
            out["skipped"].append(f"relay {x['event_no']} {x['team']} {x['ltr']}: not in the meet database")
            continue
        e = db_rel.get((p, t, x["ltr"]))
        new = base_rel is None and e is None or (base_rel is not None and sig not in base_rel)
        changed = base_rel is not None and sig in base_rel and base_rel[sig] != x["legs"]
        for k in x["leg_keys"]:
            if k and (new or changed) and _who(sw, k) not in ath:
                need_ath(k)
        if e is None and (new or changed):
            out["add_rel"].append({"ptr": p, "team": t, "ltr": x["ltr"], "seed": x["seed"], "legs": x["legs"]})
        elif e is not None and (new or changed):
            if e["scr"]:
                out["scr"].append((e["key"], False))
            out["legs"].append({"ptr": p, "team": t, "ltr": x["ltr"], "legs": x["legs"]})
    # removed from the files since the last sync
    if base_ind is not None:
        for sig in base_ind - set(sigs["ind"]):
            no, who = sig.split("|", 1)
            p, a = ptr.get(no), ath.get(who)
            e = db_ind.get((p, a))
            if e and not e["scr"] and not (e["time"] or (e["stat"] or "").strip()):
                out["scr"].append((e["key"], True))
    if base_rel is not None:
        for sig in set(base_rel) - set(sigs["rel"]):
            no, team, ltr = sig.split("|", 2)
            e = db_rel.get((ptr.get(no), team_no.get(team), ltr))
            if e and not e["scr"] and not (e["time"] or (e["stat"] or "").strip()):
                out["scr"].append((e["key"], True))
    return out


DETAILS = {"birth": "dob", "initial": "initial", "pref": "pref", "reg": "reg"}      # database model -> entry file


def missing_details(st: dict, m: dict) -> dict:
    """{athlete number: {detail: value}} for details the entry files have and the database leaves blank. Swimmers are
    matched by team and full name; two swimmers with the same name on one team are left alone."""
    code = {no: {(t["abbr"] or "").upper(), f"{t['abbr']}{no}".upper()} for no, t in m["teams"].items()}
    mine, theirs = {}, {}
    for no, a in m["athletes"].items():
        k = "%s|%s" % ((a["last"] or "").strip().lower(), (a["first"] or "").strip().lower())
        for c in code.get(a["team"], ()):
            mine.setdefault((c, k), []).append(no)
    for key, s in st["swimmers"].items():
        theirs.setdefault(((s.get("team") or "").upper(), _who(st["swimmers"], key)), []).append(s)
    out = {}
    for k, ss in theirs.items():
        if len(ss) != 1 or len(mine.get(k, ())) != 1:
            continue
        a = m["athletes"][mine[k][0]]
        new = {f: ss[0][src] for f, src in DETAILS.items() if ss[0].get(src) and not a.get(f)}
        if new:
            out[a["no"]] = new
    return out


def detail_ops(fill: dict) -> list:
    cols = {"birth": "Birth_date", "initial": "Initial", "pref": "Pref_name", "reg": "Reg_no"}
    return [{"op": "update", "table": "Athlete", "match": {"Ath_no": no}, "set": {cols[k]: v for k, v in f.items()}}
            for no, f in fill.items()]


def with_details(m: dict, fill: dict) -> dict:
    return {**m, "athletes": {no: {**a, **fill.get(no, {})} for no, a in m["athletes"].items()}}


def missing_teams(st: dict, m: dict) -> list:
    """Teams in the entry files that the meet database doesn't have yet (a team's entries came in after the
    database was built) -> their entry-file team records."""
    have = {(t["abbr"] or "").upper() for t in m["teams"].values()} | {f"{t['abbr']}{no}".upper() for no, t in m["teams"].items()}
    used = {s.get("team") for s in st["swimmers"].values()} | {e.get("team") for e in st["entries"] if not e.get("removed")}
    return [t for code, t in (st.get("teams") or {}).items() if code in used and code.upper() not in have]


def add_teams(db, teams: list) -> list[str]:
    """Add teams to the meet database, each a copy of the first team's row (so every column Meet Manager
    expects is filled) with this team's name, code and address."""
    if not teams:
        return []
    rows = meetdb.read(db, ["Team"])["Team"]["rows"]
    tmpl = dict(rows[0]) if rows else {}
    nxt = max([r["Team_no"] for r in rows] + [0]) + 1
    ops = []
    for t in teams:
        r = {k: v for k, v in tmpl.items() if v is not None}
        for k in ("Team_head", "Team_asst", "Team_email", "Team_daytele", "Team_evetele", "Team_cell", "Team_faxtele",
                  "Team_addr1", "Team_addr2", "Team_city", "Team_statenew", "Team_zip", "Team_short", "Team_altabbr", "Team_altname"):
            r.pop(k, None)
        r.update({"Team_no": nxt, "Team_abbr": (t.get("code") or "")[:5], "Team_name": (t.get("name") or t.get("code") or "")[:30],
                  "Team_lsc": (t.get("lsc") or "")[:2] or None, "Team_cntry": t.get("country") or "USA"})
        for k, col, n in (("short", "Team_short", 16), ("addr1", "Team_addr1", 30), ("addr2", "Team_addr2", 30),
                          ("city", "Team_city", 30), ("state", "Team_statenew", 3), ("zip", "Team_zip", 10),
                          ("phone", "Team_daytele", 20), ("email", "Team_email", 36)):
            if t.get(k):
                r[col] = str(t[k])[:n]
        ops.append({"op": "insert", "table": "Team", "row": r})
        nxt += 1
    meetdb.apply(db, ops)
    return [f"{len(teams)} new team(s) ({', '.join(t.get('code') or '' for t in teams)})"]


def base_without_teams(base: dict | None, st: dict, codes: set) -> dict | None:
    """The last-synced baseline minus the given teams' entries, so they count as new and are added."""
    if not base:
        return base
    whos = {_who(st["swimmers"], k) for k, sw in st["swimmers"].items() if sw.get("team") in codes}
    return {"ind": [g for g in base["ind"] if g.split("|", 1)[1] not in whos],
            "rel": {k: v for k, v in base["rel"].items() if k.split("|")[1] not in codes}}


def count(p: dict) -> int:
    return len(p["add_ind"]) + len(p["scr"]) + len(p["add_rel"]) + len(p["legs"])


def apply(db, p: dict) -> list[str]:
    """Carry the plan into the database (athletes first, then entries, then relay swimmers). Returns what changed."""
    done = []
    m = meetdb.load(db)
    if p["add_ath"]:
        ops = []
        for a in p["add_ath"]:
            o, _ = meetdb.op_add_athlete(m, a)
            ops += o
        meetdb.apply(db, ops)
        done.append(f"{len(p['add_ath'])} new swimmer(s)")
        m = meetdb.load(db)
    ath = {}
    for no, a in m["athletes"].items():
        ath.setdefault("%s|%s" % ((a["last"] or "").strip().lower(), (a["first"] or "").strip().lower()), no)
    ops, n_add, n_scr, n_unscr = [], 0, 0, 0
    for x in p["add_ind"]:
        a = ath.get(x["who"])
        if a is None:
            continue
        o, _ = meetdb.op_add_entry(m, x["ptr"], ath=a, seed=meetdb.fmt_time(x["seed"]) if x["seed"] else "")
        ops += o
        n_add += 1
    for key, on in p["scr"]:
        o, _ = meetdb.op_scratch(m, key, on)
        ops += o
        n_scr += on
        n_unscr += not on
    for x in p["add_rel"]:
        taken = {e["ltr"] for e in m["entries"] if e["kind"] == "R" and e["event"] == x["ptr"] and e["team"] == x["team"]}
        ltr = x["ltr"] if x["ltr"] not in taken else next((c for c in "ABCDEFGH" if c not in taken), None)
        if not ltr:
            continue
        o, _ = meetdb.op_add_entry(m, x["ptr"], team=x["team"], ltr=ltr,
                                   seed=meetdb.fmt_time(x["seed"]) if x["seed"] else "")
        ops += o
        x["ltr"] = ltr
        n_add += 1
    if ops:
        meetdb.apply(db, ops)
        m = meetdb.load(db)
    if n_add:
        done.append(f"{n_add} entr{'y' if n_add == 1 else 'ies'} added")
    if n_scr:
        done.append(f"{n_scr} scratched")
    if n_unscr:
        done.append(f"{n_unscr} put back")
    ops, n_legs = [], 0
    for x in p["add_rel"] + p["legs"]:
        if not any(x["legs"]):
            continue
        e = next((e for e in m["entries"] if e["kind"] == "R" and e["event"] == x["ptr"] and e["team"] == x["team"]
                  and (e["ltr"] or "A") == x["ltr"]), None)
        if not e:
            continue
        o, _ = meetdb.op_legs(m, e["key"], [ath.get(w) if w else None for w in x["legs"]])
        ops += o
        n_legs += 1
    if ops:
        meetdb.apply(db, ops)
        done.append(f"swimmers on {n_legs} relay(s)")
    return done
