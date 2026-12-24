"""Birth dates, initials, preferred names and member IDs must survive from a coach's entry file to the results files:
Team Manager matches swimmers on them. (All swimmers here are made up.)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import pytest  # noqa: E402

import dbsync  # noqa: E402
import importers  # noqa: E402
import meetdb  # noqa: E402
import results  # noqa: E402
from hy3 import parse_hy3  # noqa: E402

EVENTS = [{"no": 7, "gender": "F", "indrel": "I", "dist": 50, "stroke": "A"},
          {"no": 15, "gender": "F", "indrel": "R", "dist": 200, "stroke": "A"}]
SWIMMERS = [("Annabelle", "Testerton", "Q", "Annie", "2010-03-04", "TESTID12345678"), ("Beth", "Sample", "", "", "2011-12-31", ""),
            ("Cara", "Example", "Z", "", "", ""), ("Dana", "Madeup", "", "Dee", "2009-01-02", "")]


def entry_file():
    sw = {f"k{i}": {"first": f, "last": l, "gender": "F", "age": 15, "class": "SO", "initial": i_, "pref": p, "dob": b, "reg": r}
          for i, (f, l, i_, p, b, r) in enumerate(SWIMMERS)}
    team = {"code": "TST", "name": "Test High School", "lsc": "UT", "swimmers": sw,
            "entries": [{"swimmer": "k0", "gender": "F", "dist": 50, "stroke": "A", "seed": 30.0, "course": "Y"}],
            "relays": [{"gender": "F", "dist": 200, "stroke": "A", "letter": "A", "legs": list(sw), "seed": 130.0, "course": "Y"}]}
    data, warn = importers.to_hy3({"teams": [team]}, EVENTS, "Test Meet")
    assert not warn
    return data


def state(data, name="t.hy3"):
    p = parse_hy3(data, name)
    assert p["bad_checksums"] == 0
    return {"swimmers": p["swimmers"], "teams": p["teams"], "entries": [{**e, "removed": False} for e in p["entries"]]}


def meet(athletes=None, entries=None):
    return {"meet": {"name": "Test Meet", "location": "Pool", "start": "2026-12-26", "end": "2026-12-26"},
            "teams": {1: {"no": 1, "abbr": "TST", "name": "Test High School", "short": "Test", "lsc": "UT"}},
            "athletes": athletes or {},
            "events": [{"ptr": 70, "no": 7, "ltr": "", "ind_rel": "I", "gender": "F", "sex": "F", "dist": 50, "stroke": "A", "day": 1},
                       {"ptr": 150, "no": 15, "ltr": "", "ind_rel": "R", "gender": "F", "sex": "F", "dist": 200, "stroke": "A", "day": 1}],
            "entries": entries or []}


def model_athlete(no, row):
    """The database row as meetdb.load gives it back."""
    g = lambda k: row.get(k) or ""
    return {"no": no, "first": g("First_name"), "last": g("Last_name"), "pref": g("Pref_name"), "initial": g("Initial"),
            "sex": row["Ath_Sex"], "age": row["Ath_age"], "yr": g("Schl_yr"), "team": row["Team_no"], "birth": g("Birth_date"),
            "reg": g("Reg_no"), "comp": row["Comp_no"], "stat": "", "citizen": ""}


def ent(**kw):
    return {"seed": 30.0, "time": 29.5, "stat": "", "dq": "", "heat": 1, "lane": 4, "heatplace": 1, "place": 1, "points": 0,
            "backup": 0, "pad": 29.5, "scr": False, "exh": False, "adj": "", **kw}


def late_team_db():
    """A team whose entries came in after the database was built: its swimmers are added by the sync."""
    st, m = state(entry_file()), meet()
    p = dbsync.plan(st, m, {"ind": [], "rel": {}})
    assert len(p["add_ath"]) == 4
    aths = {}
    for i, a in enumerate(p["add_ath"], 1):
        ops, _ = meetdb.op_add_athlete(m, a)
        aths[i] = model_athlete(i, ops[0]["row"])
    return aths


def exports(aths, monkeypatch):
    monkeypatch.setattr(results, "splits", lambda db: {})
    no = {a["last"]: n for n, a in aths.items()}
    legs = [no[s[1]] for s in SWIMMERS]
    m = meet(aths, [ent(key="E", kind="I", event=70, ath=legs[0], team=1),
                    ent(key="R", kind="R", event=150, team=1, ltr="A", legs=legs, alts=[], time=125.0, relay=1)])
    return results.hy3(m, None), results.cl2(m, None)


def test_entry_file_to_results(monkeypatch):
    h, c = exports(late_team_db(), monkeypatch)
    got = {s["last"]: s for s in parse_hy3(h, "r.hy3")["swimmers"].values()}
    for first, last, initial, pref, dob, reg in SWIMMERS:
        s = got[last]
        assert (s["first"], s["initial"], s["pref"], s["dob"], s["reg"]) == (first, initial, pref, dob, reg)
    # the .cl2 carries the same: the individual swimmer (D0/D3) and each relay leg (F0)
    sw = {s["last"]: s for s in importers.parse_sdif(c)["teams"][0]["swimmers"].values()}
    for first, last, initial, pref, dob, reg in SWIMMERS:
        s = sw[last]
        assert (s["first"], s["initial"], s["pref"], s["dob"], s["reg"]) == (first, initial, pref, dob, reg)


def test_sdif_entries_keep_details(monkeypatch):
    _, c = exports(late_team_db(), monkeypatch)
    data, _ = importers.to_hy3(importers.parse_sdif(c), EVENTS)
    got = {s["last"]: s for s in state(data)["swimmers"].values()}
    for first, last, initial, pref, dob, reg in SWIMMERS:
        assert (got[last]["first"], got[last]["initial"], got[last]["pref"], got[last]["dob"], got[last]["reg"]) == (first, initial, pref, dob, reg)


def test_fills_only_blanks():
    st, aths = state(entry_file()), late_team_db()
    assert dbsync.missing_details(st, meet(aths)) == {}
    for a in aths.values():
        a.update(birth="", initial="", pref="", reg="")
    a0 = next(a for a in aths.values() if a["last"] == "Testerton")
    a0["pref"] = "Ann"                                       # changed at the table: kept
    fill = dbsync.missing_details(st, meet(aths))
    assert fill[a0["no"]] == {"birth": "2010-03-04", "initial": "Q", "reg": "TESTID12345678"}
    assert len(fill) == 4
    op = next(o for o in dbsync.detail_ops(fill) if o["match"]["Ath_no"] == a0["no"])
    assert op["set"] == {"Birth_date": "2010-03-04", "Initial": "Q", "Reg_no": "TESTID12345678"}
    done = dbsync.with_details(meet(aths), fill)
    assert dbsync.missing_details(st, done) == {} and a0["birth"] == ""


def test_same_name_twice_is_left_alone():
    st, aths = state(entry_file()), late_team_db()
    n = next(k for k, a in aths.items() if a["last"] == "Sample")
    aths[n]["birth"] = ""
    aths[9] = {**aths[n], "no": 9}
    assert dbsync.missing_details(st, meet(aths)) == {}


@pytest.mark.parametrize("full,want", [("Doe, Jane Q", ("Jane", "Doe", "Q")), ("Doe, Jane", ("Jane", "Doe", "")),
                                       ("Doe, Mary Ann", ("Mary Ann", "Doe", "")), ("Jane Doe", ("Jane", "Doe", ""))])
def test_split_initial(full, want):
    assert importers.split_initial(full) == want
