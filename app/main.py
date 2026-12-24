import io
import os
import json
from urllib.parse import quote
import re
import secrets
import time
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

from hy3 import POOL_LANES, _list, checksum, clean_hy3, combine_plan, lane_plan, table_plan, table_has_open, parse_hy3, read_upload, seed_meet, validate

from paths import DATA_ROOT
import mbmanager
import threading
DATA = DATA_ROOT / "meets"
DATA.mkdir(parents=True, exist_ok=True)
STATIC = Path(__file__).parent / "static"
DEFAULT_RULES = {"max_individual": 2, "max_total": 4, "team_cap_per_event": 0, "meet_type": "regular"}

app = FastAPI(title="Swim Meet Entries")


# ---- locked meets: once the final results are sent, nothing about the meet changes until it's unlocked ----
# Changes are refused here, in one place, for every endpoint under /api/meets/{mid} - except the ones that only
# send, print, publish or keep paperwork (they don't change the meet's results), and the lock itself.
_LOCK_OK = ("/lock", "/send/", "/docs", "/db/print/", "/db/activity", "/meetboard/", "/backup", "/meetmobile",
            "/public/", "/db/video", "/db/exc-ack", "/scans")


import contextvars
_CONFIRM_PRINTED = contextvars.ContextVar("confirm_printed", default=False)


@app.middleware("http")
async def _printed_confirm(request: Request, call_next):
    """X-Confirm-Printed: the operator saw the "already printed" warning and went ahead."""
    _CONFIRM_PRINTED.set(request.headers.get("x-confirm-printed") == "1")
    return await call_next(request)


# ---- printed sheets: a change that makes a printed heat sheet / referee program / timer sheets / relay cards out of
# date asks first ("already printed" warning); once confirmed they're marked to reprint until they're printed again
PRINT_DOCS = {"heatsheet": ("heatsheet", "Heat sheets"), "referee": ("referee", "Referee program"),
              "referee3a": ("referee", "Referee program"), "referee3b": ("referee", "Referee program"),
              "timer": ("timer", "Timer sheets"), "timerqr": ("timer", "Timer sheets"),
              "lanes": ("lanes", "Lane assignments"), "relayslips": ("relayslips", "Relay cards")}
DOC_NAMES = {v[0]: v[1] for v in PRINT_DOCS.values()}


def _mark_printed(d, kind: str):
    if kind not in PRINT_DOCS:
        return
    mt = _meta(d)
    pd = dict(mt.get("printed_docs") or {})
    pd[PRINT_DOCS[kind][0]] = {"at": time.strftime("%Y-%m-%d %H:%M")}
    mt["printed_docs"] = pd
    _save(d, mt)


def _guard_printed(d, m, ptrs=None, relay=True):
    """Before a change to heats, lanes, swimmers or relays: if sheets showing it were printed (and aren't already
    marked to reprint), refuse with the warning unless the operator confirmed. ptrs: the events it touches (None =
    any); events already swum don't count - their paper is used. relay: it touches relays (relay cards)."""
    import reseed
    mt = _meta(d)
    pd = mt.get("printed_docs") or {}
    live = [k for k, v in pd.items() if not v.get("stale") and (k != "relayslips" or relay)]
    if not live:
        return
    if ptrs is not None:
        ptrs = [p for p in ptrs if not reseed.swum(m, p)]
        if not ptrs:
            return
    names = [DOC_NAMES.get(k, k) for k in live]
    txt = ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
    if not _CONFIRM_PRINTED.get():
        raise HTTPException(409, {"printed": f"{txt} {'have' if len(names) > 1 or txt.endswith('s') else 'has'} been printed. "
                                             f"Making this change will make the printed copies out of date, and they will need "
                                             f"to be reprinted.\n\nMake the change anyway?"})
    pd = dict(pd)
    for k in live:
        pd[k] = {**pd[k], "stale": time.strftime("%Y-%m-%d %H:%M")}
    mt["printed_docs"] = pd
    _save(d, mt)


def _op_scope(m, op, args):
    """(events the change touches or None for any, touches relays) for the printed-sheets warning."""
    evs = {v["ptr"]: v for v in m["events"]}
    try:
        if args.get("key"):
            e = meetdb.find(m, args["key"])
            return [e["event"]], e["kind"] == "R"
        if args.get("ptr") is not None:
            p = int(args["ptr"])
            return [p], (evs.get(p) or {}).get("ind_rel") == "R"
        if args.get("ath") is not None:
            a = int(args["ath"])
            es = [e for e in m["entries"] if (e["kind"] != "R" and e.get("ath") == a) or (e["kind"] == "R" and a in (e.get("legs") or []))]
            return sorted({e["event"] for e in es}), any(e["kind"] == "R" for e in es)
    except Exception:
        pass
    return None, True


DAY_KINDS = {"heatsheet", "psych", "referee", "referee3a", "referee3b", "timer", "timerqr", "relayslips", "relayblank", "awards"}


def _one_day(m, day: int) -> dict:
    """The meet cut down to one day's events (and their entries and sessions), for printing one day."""
    keep = {v["ptr"] for v in m["events"] if int(v.get("day") or 1) == day}
    out = dict(m)
    out["events"] = [v for v in m["events"] if v["ptr"] in keep]
    out["entries"] = [e for e in m["entries"] if e["event"] in keep]
    if m.get("sessions"):
        out["sessions"] = [dict(s, items=[it for it in s.get("items") or [] if it.get("event") in keep])
                           for s in m["sessions"] if any(it.get("event") in keep for it in s.get("items") or [])]
    return out


PRINT_GUARD_OPS = {"scratch", "scratch_athlete", "move", "seed", "add_entry", "delete", "legs", "insert_heat", "close_heats",
                   "exh", "exh_athlete", "athlete", "team"}


@app.middleware("http")
async def _settings_cors(request: Request, call_next):
    """meet-board's pages (port 5000) read MeetDeck's settings for the shared top bar (Experimental switches)."""
    resp = await call_next(request)
    if request.method == "GET" and request.url.path == "/api/settings":
        resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


@app.middleware("http")
async def _locked_meet_guard(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        m = re.match(r"^/api/meets/([a-z0-9]{8})(/.*)?$", request.url.path)
        if m:
            rest = m.group(2) or ""
            d = DATA / m.group(1)
            if not any(rest.startswith(p) for p in _LOCK_OK) and (d / "meta.json").exists():
                try:
                    lk = json.loads((d / "meta.json").read_text()).get("locked")
                except ValueError:
                    lk = None
                if lk:
                    from fastapi.responses import JSONResponse
                    return JSONResponse({"detail": "This meet is locked - the final results were sent. Unlock it on "
                                                   "Finish the meet to change anything."}, status_code=423)
    return await call_next(request)


@app.post("/api/meets/{mid}/lock")
def meet_lock(mid: str, body: dict):
    """Lock ({on: true}) or unlock ({on: false}) a meet. Locked: no changes to entries, seeding, times, DQs,
    scoring or setup until it's unlocked."""
    d = _dir(mid)
    meta = _meta(d)
    if body.get("on"):
        meta["locked"] = {"at": time.strftime("%Y-%m-%d %H:%M")}
    else:
        if meta.get("locked"):
            meta.setdefault("lock_log", []).append({"locked": meta["locked"].get("at"), "unlocked": time.strftime("%Y-%m-%d %H:%M")})
        meta.pop("locked", None)
    _save(d, meta)
    return {"locked": meta.get("locked")}


def _dir(mid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]{8}", mid):
        raise HTTPException(404)
    d = DATA / mid
    if not d.exists():
        raise HTTPException(404, "meet not found")
    return d


def _meta(d: Path) -> dict:
    return json.loads((d / "meta.json").read_text())


def _save(d: Path, meta: dict):
    (d / "meta.json").write_text(json.dumps(meta, indent=1))


SETTINGS = DATA.parent / "settings.json"


def season_of(date_str: str = "", ts: float | None = None) -> str:
    """High school swim season label, e.g. '2026-27' (a season starts in July)."""
    import datetime as _dt
    try:
        d = _dt.date.fromisoformat(date_str) if date_str else _dt.date.fromtimestamp(ts or time.time())
    except ValueError:
        d = _dt.date.today()
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y}-{(y + 1) % 100:02d}"


def _meet_season(m: dict) -> str:
    return season_of(m["date"]) if m.get("date") else (m.get("season") or season_of(ts=m.get("created")))


def _write_settings(st: dict):
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    os.replace(tmp, SETTINGS)        # all-or-nothing, so a crash can't leave an empty file


# The live stream player shown on the phone page while OBS is streaming (one setting: change it in Setup to switch platforms)
DEFAULT_STREAM_URL = "https://customer-1zhj64jhwa95o9th.cloudflarestream.com/1ffbfff5a9a1afdf13e1c17059eb5a65/iframe"


def _pool(st: dict) -> bool:
    """Experimental: Meet-board (Setup > Experimental), off unless turned on. The meet board (spectator TVs, screens,
    scoreboard overlay, video check) and the pool's own phone-results site as defaults."""
    return bool(st.get("exp_meetboard", False))


def _stream(st: dict) -> bool:
    """Experimental: Streaming (needs Meet-board), off unless turned on: the live stream, its overlay, race replays."""
    return _pool(st) and bool(st.get("exp_stream", False))


def _scoreboard(st: dict) -> bool:
    """Experimental: Scoreboard integration (needs Meet-board): meet-board reads the console's scoreboard feed, and
    MeetDeck cross-checks each heat against it. On unless turned off - the pool has used it all season."""
    return _pool(st) and bool(st.get("exp_scoreboard", True))


def _autotimes(st: dict) -> bool:
    """Scoreboard integration > Automatically get times, off unless turned on: when the scoreboard moves on to the
    next race, the meet page gets the finished heat's times from the console by itself."""
    return _scoreboard(st) and bool(st.get("exp_autotimes", False))


def _claude(st: dict) -> bool:
    """Experimental: Claude API - reading scanned sheets and watch photos with Claude. A PC that already has a key
    keeps it on; otherwise off unless turned on."""
    return bool(st.get("exp_claude", bool(st.get("claude_key"))))


def _ckey(st: dict) -> str:
    """The Claude API key, only while Claude API is turned on."""
    return (st.get("claude_key") or "") if _claude(st) else ""


def _music(st: dict) -> bool:
    """Experimental: Music (needs Meet-board), off unless turned on."""
    return _pool(st) and bool(st.get("exp_music", False))


def _pub_repo(st: dict) -> str:
    return st.get("public_repo") or (public_results.DEFAULT_REPO if _pool(st) else "")


def _pub_domain(st: dict) -> str:
    return st.get("public_domain", public_results.DEFAULT_DOMAIN if _pool(st) else "")


def _pub_md(st: dict) -> bool:
    """Phone results go to <name>.meetdeck.org (claimed in Setup) rather than a GitHub Pages site."""
    return bool(st.get("md_site") and st.get("md_key"))


def _pub_ready(st: dict) -> bool:
    return _pub_md(st) or bool(st.get("public_token"))


def _pub_url(st: dict) -> str:
    if _pub_md(st):
        return public_results.md_url(st["md_site"])
    repo, dom = _pub_repo(st), _pub_domain(st)
    return public_results.site_url(repo, dom) if (repo or dom) else ""


def _settings() -> dict:
    try:
        s = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    except ValueError:          # half-written file (PC switched off mid-save): start from defaults
        s = {}
    s.setdefault("season", season_of())
    if not s.get("stream_url") and _stream(s):
        s["stream_url"] = DEFAULT_STREAM_URL
    s.setdefault("time_tolerance", 0.30)   # seconds: pad / backup / timers differing by more than this is highlighted
    return s


def _hy3s(d: Path):
    return sorted(f for f in (d / "files").iterdir() if f.suffix.lower() == ".hy3")


def _parsed(d: Path):
    files = _hy3s(d)
    return [parse_hy3(f.read_bytes(), f.name) for f in files]


def _nice_date(s):
    import datetime
    try:
        d = datetime.date.fromisoformat(s)
        return f"{d:%A}, {d:%B} {d.day}"
    except Exception:
        return s


_SCR_CACHE = {}


def _db_scratched_ids(d: Path, entries: list, swimmers: dict) -> set:
    """Setup entries whose swim was scratched in the meet database (Run the meet / Changes at the table) before
    the meet started - Seeding leaves them out, so re-seeding closes the hole instead of keeping their lane."""
    db = _dbfile(d)
    if not db.exists():
        return set()
    try:
        mt = db.stat().st_mtime
        hit = _SCR_CACHE.get(str(db))
        if hit and hit[0] == mt:
            keys = hit[1]
        else:
            import dbsync
            m = meetdb.load(db)
            evno = {v["ptr"]: f"{v['no']}{v.get('ltr') or ''}" for v in m["events"]}
            abbr = {no: (t or {}).get("abbr", "") for no, t in m["teams"].items()}
            ath = {no: "%s|%s" % ((a["last"] or "").strip().lower(), (a["first"] or "").strip().lower()) for no, a in m["athletes"].items()}
            keys = set()
            for e in m["entries"]:
                if e["scr"]:
                    who = ath.get(e.get("ath"), "") if e["kind"] == "I" else "%s|%s" % (abbr.get(e.get("team"), ""), e.get("ltr") or "A")
                    keys.add((evno.get(e["event"], ""), who))
            _SCR_CACHE[str(db)] = (mt, keys)
        if not keys:
            return set()
        import dbsync
        out = set()
        for e in entries:
            if e["kind"] == "ind":
                k = (str(e["event_no"]), dbsync._who(swimmers, e["swimmers"][0])) if e["swimmers"] else None
            else:
                k = (str(e["event_no"]), "%s|%s" % (e["team"], e.get("relay") or "A"))
            if k in keys:
                out.add(e["id"])
        return out
    except Exception as x:
        print("scratched in database:", x)
        return set()


def _apply_seed_moves(moves: dict, entries: list, removed: set, seed_lanes: dict, combo_lanes: dict) -> set:
    """Hand moves made in the Seeding section, laid over the automatic seeding. A swimmer sitting in a
    moved-to spot (that wasn't moved by hand itself) is swapped into the mover's old spot."""
    by_id = {e["id"]: e for e in entries}
    moved = set()
    for eid, hl in moves.items():
        e = by_id.get(eid)
        if not e or eid in removed:
            continue
        pos = combo_lanes if eid in combo_lanes else seed_lanes
        old = tuple(pos.get(eid) or ())
        new = (int(hl[0]), int(hl[1]))
        if old == new:
            moved.add(eid)
            continue
        for oid, ohl in list({**seed_lanes, **combo_lanes}.items()):
            if oid != eid and tuple(ohl) == new and by_id.get(oid, {}).get("event_no") == e["event_no"] and oid not in moves:
                opos = combo_lanes if oid in combo_lanes else seed_lanes
                if old:
                    opos[oid] = old
                else:
                    opos.pop(oid, None)
        pos[eid] = new
        moved.add(eid)
    return moved


def _mark_acked(meta: dict, issues: list) -> list:
    """Rule-check problems accepted as is (Setup > Rule check > Accept as is): they stay listed, greyed, but don't count
    as problems anywhere (team board, checklist, coach messages). Keyed by the problem's text, so a problem that
    changes (another relay leg goes missing, a different event) shows up again."""
    ack = meta.get("issue_ack") or {}
    for i in issues:
        if i.get("msg") in ack:
            i["acked"] = ack[i["msg"]]
    return issues


def _state(d: Path) -> dict:
    meta = _meta(d)
    parsed = _parsed(d)
    teams, swimmers, entries, files = {}, {}, [], []
    for p in parsed:
        teams.update(p["teams"])
        swimmers.update(p["swimmers"])
        entries.extend(p["entries"])
        sc = _sidecar(d / "files" / p["source"])
        files.append({"name": p["source"], "teams": list(p["teams"]), "entries": len(p["entries"]),
                      "bad_checksums": p["bad_checksums"], "kind": sc.get("kind", "hy3"),
                      "kind_label": KIND_LABEL.get(sc.get("kind", "hy3"), ""), "original": sc.get("original", p["source"]),
                      "source": sc.get("source", "upload"), "received": sc.get("received", ""),
                      "warnings": sc.get("warnings", [])})
    entries.extend(_added_entries(meta, swimmers))
    _apply_legs(meta, entries)
    for e in entries:                       # Changes at the table: a swimmer marked exhibition (or not) for all their events
        if e["kind"] == "ind" and e["swimmers"] and e["swimmers"][0] in meta.get("exh", {}):
            e["exhibition"] = bool(meta["exh"][e["swimmers"][0]])
        elif e["kind"] == "relay" and e["id"] in meta.get("exh_relay", {}):     # a relay marked exhibition
            e["exhibition"] = bool(meta["exh_relay"][e["id"]])
    valid_ids = {e["id"] for e in entries}
    removed = set(meta.get("removed", [])) & valid_ids
    rules = {**DEFAULT_RULES, **meta.get("rules", {})}
    lanes = meta.get("lanes", {})
    # Teams with no swimmers (e.g. a stray parent-team block) don't get lanes.
    racing = [t for t in teams if any(s["team"] == t for s in swimmers.values())] or list(teams)
    # teams the meet expects but whose entries haven't come in yet still get their lanes (shown by name until then)
    exp_alias, waiting = _expected_split(meta, teams, racing)
    order = _lane_order(meta, racing + waiting, exp_alias)
    vrules = _champ_rules(meta, rules, len(order))
    issues = validate(swimmers, entries, removed, vrules, {c: t.get("name", c) for c, t in teams.items()})
    for t in teams:
        if t not in racing:
            n = sum(1 for e in entries if e["team"] == t and e["id"] not in removed)
            if n:
                issues.append({"level": "warn", "swimmer": None, "teams": [], "coach": "",
                               "entries": [e["id"] for e in entries if e["team"] == t and e["id"] not in removed],
                               "msg": f"{teams[t]['name']} ({t}) has {n} entr{'y' if n == 1 else 'ies'} but no swimmers - probably a stray; remove unless you want it in the meet"})
    lanes = {"order": order, "count": POOL_LANES, "first": 1}      # every pool we run is 8 lanes
    # same swimmer name on two different teams
    by_name: dict[str, set] = {}
    shown: dict[str, str] = {}
    for s_ in swimmers.values():
        k_ = f"{s_['first'].lower()} {s_['last'].lower()}"
        by_name.setdefault(k_, set()).add(s_["team"])
        shown.setdefault(k_, f"{s_['first']} {s_['last']}")
    for nm, tms in by_name.items():
        if len(tms) > 1:
            ids = [e["id"] for e in entries if e["id"] not in removed and any(
                f"{swimmers[k]['first'].lower()} {swimmers[k]['last'].lower()}" == nm for k in e["swimmers"] if k in swimmers)]
            issues.append({"level": "warn", "swimmer": None, "entries": ids, "teams": sorted(tms),
                           "coach": f"{shown[nm]} is entered for both {_list(sorted(teams[x].get('name', x) for x in tms))}. Please confirm which team they swim for.",
                           "msg": f"{shown[nm]} appears on {len(tms)} teams ({', '.join(sorted(tms))}) - same swimmer entered twice?"})
    _mark_acked(meta, issues)
    # per-team status board
    team_status = []
    act = [e for e in entries if e["id"] not in removed]
    for code, t in teams.items():
        sw = [x for x in swimmers.values() if x["team"] == code]
        te = [e for e in act if e["team"] == code]
        tids = {e["id"] for e in entries if e["team"] == code}
        tsw = {x["key"] for x in sw}
        ti_all = [i for i in issues if (set(i["entries"]) & tids) or (i.get("swimmer") in tsw)]
        ti = [i for i in ti_all if not i.get("acked")]
        f = next((f for f in files if code in f["teams"]), {})
        team_status.append({"code": code, "name": t.get("name", code), "girls": sum(x["gender"] in "FWG" for x in sw),
                            "boys": sum(x["gender"] not in "FWG" for x in sw),
                            "individual": sum(e["kind"] == "ind" for e in te), "relays": sum(e["kind"] == "relay" for e in te),
                            "removed": sum(1 for e in entries if e["team"] == code and e["id"] in removed),
                            "errors": sum(i["level"] == "error" for i in ti), "warnings": sum(i["level"] == "warn" for i in ti),
                            "accepted": len(ti_all) - len(ti),
                            "file": f.get("name", ""), "original": f.get("original", ""), "kind_label": f.get("kind_label", ""),
                            "received": f.get("received", ""), "parse_warnings": len(f.get("warnings", []))})
    coach_msgs = []
    for ts in team_status:
        code = ts["code"]
        mine = [i for i in issues if code in i.get("teams", []) and i.get("coach") and not i.get("acked")]
        notes = [w for f in files if code in f["teams"] for w in f.get("warnings", [])
                 if not w.startswith("line") or "read as" not in w]
        if not mine and not notes:
            continue
        lines = [f"Hi Coach,", "",
                 f"Thanks for sending {ts['name']}'s entries for {meta['name']}" + (f" on {_nice_date(meta.get('date'))}" if meta.get("date") else "") + ".",
                 "Before I can finish the meet, please take a look at the following and send back a corrected entry file (or just reply with the changes):", ""]
        n = 0
        for i in sorted(mine, key=lambda x: x["level"] != "error"):
            n += 1
            lines.append(f"{n}. {i['coach']}")
        if notes:
            lines += ["", "A few things from your entry list I'd like you to double-check:"]
            lines += [f"- {re.sub(r'^line \d+: ', '', w)}" for w in notes]
        lines += ["", "Thanks!"]
        coach_msgs.append({"team": code, "name": ts["name"], "count": len(mine) + len(notes),
                           "errors": sum(i["level"] == "error" for i in mine), "text": "\n".join(lines)})
    expected = []
    for ex in meta.get("expected_teams", []):
        hit = next((ts["code"] for ts in team_status if ex.lower() in (ts["code"].lower(), ts["name"].lower())
                    or ex.lower() in ts["name"].lower()), None)
        expected.append({"name": ex, "received": hit})
    for e in entries:
        e["removed"] = e["id"] in removed
        e.pop("lines", None)
    combos, combo_lanes = combine_plan(entries, removed, int(lanes["count"]), int(lanes["first"]),
                                       meta.get("combine_low", "F"), set(meta.get("combine", [])))
    for c in combos:
        if c["selected"] and not c["fits"]:
            issues.append({"level": "error", "swimmer": None, "entries": [], "teams": [], "coach": "",
                           "msg": f"Combined {c['label']} no longer fits in one heat ({c.get('why', '')}) - it will be seeded normally"})
    plan, seed_why = _team_lanes(meta, order)
    for e in entries:                       # option: exhibition swimmers go after every scoring swimmer when seeding
        e["exh_last"] = bool(meta.get("seed_exh_last")) and bool(e.get("exhibition"))
    seed_out = removed | _db_scratched_ids(d, entries, swimmers)   # scratched at the table: no lane in Seeding either
    preseed = meta.get("preseed", bool(meta.get("seed_moves")))   # seeded only after "Seed heats" is clicked
    min_heat = 3          # fixed: every heat gets at least 3 swimmers
    seed_lanes, seed_info = ({}, [])
    if preseed and order:
        if plan:
            seed_lanes, seed_info = seed_meet(entries, seed_out, plan, min_heat, skip=set(combo_lanes),
                                              strict=False)
        else:                       # seeded meet (NFHS 5-3): by time only, no team lanes
            seed_lanes, seed_info = _standard_seed_meet(entries, seed_out, min_heat, set(combo_lanes))
    seed_moved = _apply_seed_moves(meta.get("seed_moves", {}), entries, seed_out, seed_lanes, combo_lanes)
    lane_cost = None            # team lanes that leave lanes open: heats that costs against seeding by time
    if plan and order and len(plan) < POOL_LANES:
        try:
            _, by_team = (seed_lanes, seed_info) if (preseed and seed_info) else seed_meet(
                entries, seed_out, plan, min_heat, skip=set(combo_lanes), strict=False)
            _, by_time = _standard_seed_meet(entries, seed_out, min_heat, set(combo_lanes))
            tm = {x["event_no"]: len(x["heats"]) for x in by_time}
            lane_cost = {"open": [n for n in range(1, POOL_LANES + 1) if not any(p["lane"] == n for p in plan)],
                         "team_heats": sum(len(x["heats"]) for x in by_team), "time_heats": sum(tm.values()),
                         "events": [{"no": x["event_no"], "event": x["event"], "team": len(x["heats"]), "time": tm.get(x["event_no"], 0)}
                                    for x in by_team if len(x["heats"]) > tm.get(x["event_no"], 0)]}
        except Exception as x:
            print("lane cost:", x)
    nt, started, db_teams = len(order), False, []
    if _dbfile(d).exists():
        try:
            mdb = meetdb.load(_dbfile(d))
            db_teams = [{"name": t["name"], "code": t["abbr"], "short": t.get("short", ""), "email": t.get("email", "")}
                        for t in mdb["teams"].values()]
            started = _meet_started(mdb)
            nt = nt or _db_teams(mdb)           # meet opened from a Meet Manager file: count its teams
        except Exception:
            pass
    host = next((h for h in _hosts() if h["id"] == meta.get("host", "THS")), None) or {"id": "THS", "team_codes": [], "short": "?"}
    st_lanes = {"order": order}
    auto_rt = _record_team({"lanes": st_lanes}, host, {})
    return {"id": d.name, "name": meta["name"], "kind": "invitational" if meta.get("kind") == "championship" else meta.get("kind", "dual"),
            "championship": _is_champ(meta, nt), "test": _is_test(meta), "started": started, "time_seeded": not plan,
            "strict_lanes": False, "seed_why": seed_why, "lane_mode": meta.get("lane_mode", "teams"), "lane_draw": meta.get("lane_draw"),
            "lane_choice": table_has_open(order, POOL_LANES), "changes_done": meta.get("changes_done") or {}, "kinds": MEET_KINDS, "date": meta.get("date", ""), "start_time": meta.get("start_time", ""), "location": meta.get("location", ""), "season": _meet_season(meta), "rules": rules,
            "store": _store(d), "imported_drive": meta.get("imported_drive", []),
            "run": meta.get("run", {}), "ended": meta.get("ended", ""), "locked": meta.get("locked"), "contacts": meta.get("contacts", {}),
            "coach_emails": _coach_emails(list(teams.values()) + db_teams, files),
            "drive_uploads": meta.get("drive_uploads", []),
            "has_db": (d / "db" / "meet.mdb").exists(),
            "host": host["id"], "host_name": host.get("name", ""),
            "record_team": meta.get("record_team"), "record_team_auto": auto_rt,
            "files": files, "teams": teams, "swimmers": swimmers, "entries": entries,
            "issues": issues, "lanes": lanes,
            "combos": combos, "combine_low": meta.get("combine_low", "F"),
            "team_status": team_status, "expected_teams": expected, "coach_msgs": coach_msgs,
            "combo_lanes": {k: list(v) for k, v in combo_lanes.items()},
            "preseed": preseed, "min_heat": min_heat, "seed_info": seed_info, "seed_exh_last": bool(meta.get("seed_exh_last")),
            "seed_lanes": {k: list(v) for k, v in seed_lanes.items()}, "seed_moved": sorted(seed_moved),
            "lane_plan": plan or [], "lane_cost": lane_cost}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meets")
def list_meets():
    out = []
    for d in sorted(DATA.iterdir(), reverse=True):
        if (d / "meta.json").exists():
            m = _meta(d)
            out.append({"id": d.name, "name": m["name"], "date": m.get("date", ""), "host": m.get("host", "THS"),
                        "season": _meet_season(m),
                        "created": m.get("created", 0), "test": _is_test(m),
                        "files": len(_hy3s(d))})
    return sorted(out, key=lambda m: m["created"], reverse=True)


@app.get("/api/settings")
def get_settings():
    st = _settings()
    cur = season_of()
    y = int(cur[:4])
    seasons = {f"{y + i}-{(y + i + 1) % 100:02d}" for i in (-1, 0, 1)} | {m["season"] for m in list_meets()} | {st["season"]}
    pub = {k: v for k, v in st.items() if k not in ("drive_token", "public_token", "claude_key", "meetmobile_token", "drive_oauth", "md_key")}
    pub["drive_google"] = _drive_google_pub(st)
    ck = st.get("claude_key") or ""
    pub["claude_key_set"], pub["claude_key_end"] = bool(ck), ck[-4:] if ck else ""
    pub["public_repo"] = _pub_repo(st)
    pub["public_token_set"] = bool(st.get("public_token"))
    pub["md_on"] = _pub_md(st)
    pub["public_domain"] = _pub_domain(st)
    pub["public_url"] = _pub_url(st)
    pub["pool_features"] = pub["exp_meetboard"] = _pool(st)
    pub["exp_stream"], pub["exp_music"] = _stream(st), _music(st)
    pub["exp_scoreboard"], pub["exp_autotimes"] = _scoreboard(st), _autotimes(st)
    pub["exp_claude"] = _claude(st)
    pub["meetboard_local"] = mbmanager.available()
    return {**pub, "current": cur, "seasons": sorted(seasons, reverse=True), "drive_write": _drive_can_write(st)}


# ---- phone results at <name>.meetdeck.org ----
@app.get("/api/public/md/check")
def md_check(name: str = ""):
    try:
        return public_results.md_check(name.strip().lower())
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.post("/api/public/md/claim")
def md_claim(body: dict):
    st = _settings()
    if _pub_md(st):
        raise HTTPException(400, f"This MeetDeck already publishes to {public_results.md_url(st['md_site'])}")
    try:
        r = public_results.md_claim(str(body.get("name") or "").strip().lower(), str(body.get("school") or ""),
                                    (Path(__file__).parent / "VERSION").read_text().strip() if (Path(__file__).parent / "VERSION").exists() else "")
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    st = _settings()
    st.update(md_site=r["name"], md_key=r["key"], md_claimed=time.strftime("%Y-%m-%d %H:%M"))
    st.setdefault("public_auto", True)
    _write_settings(st)
    return get_settings()


@app.get("/api/public/qr")
def public_qr():
    """The phone results address as a QR code (SVG) for Setup."""
    url = _pub_url(_settings())
    if not url:
        return {"url": "", "qr": ""}
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.graphics import renderSVG
    w = QrCodeWidget(url)
    b = w.getBounds()
    dr = Drawing(160, 160, transform=[160. / (b[2] - b[0]), 0, 0, 160. / (b[3] - b[1]), 0, 0])
    dr.add(w)
    return {"url": url, "qr": renderSVG.drawToString(dr)}


@app.post("/api/public/md/forget")
def md_forget():
    """Stop publishing to the claimed name on this PC (the name stays reserved; its key is gone from here)."""
    st = _settings()
    for k in ("md_site", "md_key", "md_claimed"):
        st.pop(k, None)
    _write_settings(st)
    return get_settings()


@app.post("/api/claude/test")
def claude_test():
    """Check the saved Claude API key with a tiny request."""
    import claude_api
    try:
        return claude_api.test(_settings().get("claude_key") or "")
    except claude_api.ClaudeError as e:
        raise HTTPException(400, str(e))


@app.put("/api/settings")
def put_settings(body: dict):
    st = _settings()
    if re.fullmatch(r"\d{4}-\d{2}", body.get("season", "")):
        st["season"] = body["season"]
    if "drive_folder" in body:
        import drive as _d
        got = _d.parse_link(body["drive_folder"] or "")
        if body["drive_folder"] and (not got or got[0] != "folder"):
            raise HTTPException(400, "That isn't a Google Drive folder link")
        st["drive_folder"] = got[1] if got else ""
    if "time_tolerance" in body:
        try:
            v = round(float(body["time_tolerance"]), 2)
        except (TypeError, ValueError):
            raise HTTPException(400, "Enter the tolerance in seconds, e.g. 0.30")
        if not 0 < v <= 5:
            raise HTTPException(400, "Pick a tolerance between 0.01 and 5 seconds")
        st["time_tolerance"] = v
    if "meetboard_url" in body:
        import meetboard as _mb
        try:
            st["meetboard_url"] = _mb.normalize_url(body["meetboard_url"] or "")
        except ValueError as e:
            raise HTTPException(400, str(e))
    if "meetboard_auto" in body:
        st["meetboard_auto"] = bool(body["meetboard_auto"])
    if "pool_features" in body and "exp_meetboard" not in body:
        body["exp_meetboard"] = body["pool_features"]
    mb_turned = None
    for k in ("exp_meetboard", "exp_stream", "exp_music", "exp_scoreboard", "exp_autotimes", "exp_claude"):
        if k in body:
            if k == "exp_meetboard" and bool(body[k]) != _pool(st):
                mb_turned = bool(body[k])
            st[k] = bool(body[k])
    st.pop("pool_features", None)
    if mb_turned and not st.get("meetboard_url") and mbmanager.available():
        st["meetboard_url"] = mbmanager.LOCAL_URL         # the meet-board MeetDeck runs on this PC
    if "public_repo" in body:
        r = (body["public_repo"] or "").strip().removeprefix("https://github.com/").strip("/")
        if r and not re.fullmatch(r"[\w.-]+/[\w.-]+", r):
            raise HTTPException(400, "The repository looks like owner/name, e.g. bryanhadzik/swim-results")
        st["public_repo"] = r
    if "claude_key" in body:                # typed in on this computer; never sent back to the page
        k = (body["claude_key"] or "").strip()
        if k and not re.fullmatch(r"sk-ant-[A-Za-z0-9_-]{20,}", k):
            raise HTTPException(400, "That doesn't look like a Claude API key (they start with sk-ant-)")
        if k:
            st["claude_key"] = k
        elif body.get("claude_key_clear"):
            st.pop("claude_key", None)
    if "public_token" in body and body["public_token"] != "":
        st["public_token"] = (body["public_token"] or "").strip()
    if "public_domain" in body:
        dom = (body["public_domain"] or "").strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
        if dom and not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom):
            raise HTTPException(400, "Enter just the address, e.g. swim.example.org")
        st["public_domain"] = dom
    if "public_auto" in body:
        st["public_auto"] = bool(body["public_auto"])
    if "debug_tools" in body:
        st["debug_tools"] = bool(body["debug_tools"])
    if "stream_url" in body:             # the stream player's address (blank = the default Cloudflare Stream player)
        su = str(body["stream_url"] or "").strip()
        if su and not re.fullmatch(r"https://[^\s\"'<>]+", su):
            raise HTTPException(400, "Enter the stream player's https:// address")
        st["stream_url"] = su or DEFAULT_STREAM_URL
    if "goatcounter" in body:
        # GoatCounter site code for the phone page's visit stats: "prattswim" or its whole address
        gc = (body["goatcounter"] or "").strip().lower().removeprefix("https://").removeprefix("http://").split(".goatcounter.com")[0].strip("/")
        if gc and not re.fullmatch(r"[a-z0-9-]{2,50}", gc):
            raise HTTPException(400, "Enter the GoatCounter code, e.g. prattswim (from prattswim.goatcounter.com)")
        st["goatcounter"] = gc
    if "backup_drive" in body:
        st["backup_drive"] = bool(body["backup_drive"])
    if "drive_token" in body:            # write-only: the token in an Apps Script deployed from another MeetDeck copy
        tok = str(body["drive_token"] or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", tok):
            raise HTTPException(400, "That doesn't look like a MeetDeck Drive token")
        st["drive_token"] = tok
    if "drive_url" in body:
        u = (body["drive_url"] or "").strip()
        if u and not re.match(r"https://script\.google\.com/(?:a/macros/[\w.-]+|macros)/s/[\w-]+/exec", u):
            raise HTTPException(400, "Paste the web app URL from Apps Script (it ends in /exec)")
        st["drive_url"] = u
    _write_settings(st)
    if mb_turned is not None and mbmanager.available():      # Experimental > Meet-board: start or stop this PC's meet-board
        threading.Thread(target=mbmanager.start if mb_turned else mbmanager.stop_all, daemon=True).start()
    return get_settings()


@app.post("/api/meets")
def create_meet(body: dict):
    mid = secrets.token_hex(4)
    d = DATA / mid
    (d / "files").mkdir(parents=True)
    _save(d, {"name": body.get("name") or "Untitled meet", "date": body.get("date", ""),
              "host": body.get("host") or "THS", "season": body.get("season") or _settings()["season"],
              "created": time.time(), "removed": [], "rules": DEFAULT_RULES})
    return {"id": mid}


@app.get("/api/meets/{mid}")
def get_meet(mid: str):
    return _state(_dir(mid))


@app.delete("/api/meets/{mid}")
def delete_meet(mid: str):
    """The meet is backed up first (kept under Setup → Backups, and copied to Google Drive when that's set up)."""
    import shutil as _sh
    d = _dir(mid)
    info = _bk_make(d, "delete")
    _sh.rmtree(d)
    threading.Thread(target=_bk_to_drive, args=(info,), daemon=True).start()
    return {"ok": True, "backup": info["file"]}


KIND_LABEL = {"hy3": "Team Manager export (.hy3)", "sdif": "Team Manager/SDIF (.cl2/.sd3)",
              "docx": "Word entry list", "text": "Typed entry list", "paste": "Pasted entry list"}


def _sidecar(f: Path) -> dict:
    j = f.with_name(f.name + ".json")
    return json.loads(j.read_text()) if j.exists() else {"kind": "hy3", "original": f.name, "warnings": []}


def _master_events(hid: str) -> list[dict]:
    m = _read_master(hid)
    if not m.get("loaded"):
        raise HTTPException(400, "The host school has no master file yet - it's needed to number events in Word/SDIF entries")
    return m["events"]


def ingest(d: Path, filename: str, data: bytes, source: str = "upload", kind_hint: str | None = None) -> dict:
    """Add one received file (any supported format) to a meet. Returns {added, replaced, skipped, warnings}."""
    from importers import detect, docx_text, parse_entry_list, parse_sdif, to_hy3
    out = {"added": [], "replaced": [], "skipped": [], "warnings": []}
    try:
        found = [(kind_hint, filename, data)] if kind_hint else detect(filename, data)
    except zipfile.BadZipFile:
        found = []
    if any(k == "hy3" for k, _, _ in found):     # a Team Manager zip often carries the same entries twice
        found = [x for x in found if x[0] != "sdif"]
    if not found:
        out["skipped"].append(f"{filename}: not an entry file I can read (.hy3, .zip, .cl2, .sd3, .docx or .txt)")
        _keep_as_doc(d, filename, data, out)
        return out
    meta = _meta(d)
    hst = next((h for h in _hosts() if h["id"] == meta.get("host", "THS")), None) or {}
    host_team = {"name": hst.get("name") or meta.get("host", "THS"), "code": (hst.get("team_codes") or [""])[0]}
    orig_dir = d / "originals"
    orig_dir.mkdir(exist_ok=True)
    orig_name = re.sub(r"[^A-Za-z0-9._ &-]", "_", filename)
    (orig_dir / orig_name).write_bytes(data)
    for kind, name, content in found:
        warnings: list[str] = []
        if kind == "hy3":
            hy3 = content
        else:
            try:
                if kind == "sdif":
                    parsed = parse_sdif(content)
                elif kind == "docx":
                    parsed = parse_entry_list(docx_text(content), default_team=host_team)
                else:   # "text" / "paste"
                    parsed = parse_entry_list(content.decode("utf-8", errors="replace"), default_team=host_team)
            except Exception as e:  # unreadable file: report, don't crash the upload
                out["skipped"].append(f"{name}: couldn't read it ({e})")
                continue
            warnings = parsed["warnings"]
            if not parsed["teams"] or not any(t["swimmers"] for t in parsed["teams"]):
                out["skipped"].append(f"{name}: no teams/swimmers found" + (f" - {warnings[0]}" if warnings else ""))
                continue
            hy3, w2 = to_hy3(parsed, _master_events(meta.get("host", "THS")), meta["name"])
            warnings += w2
        safe = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name).stem if kind != "hy3" else name)
        if kind != "hy3":
            safe = f"{safe} ({kind}).hy3"
        new_teams = set(parse_hy3(hy3, safe)["teams"])
        if not new_teams:
            out["skipped"].append(f"{name}: no team (C1) record found")
            continue
        for old in _hy3s(d):     # a revised file from the same team replaces the old one
            if old.name != safe and set(parse_hy3(old.read_bytes(), old.name)["teams"]) & new_teams:
                _archive(d, old, "replaced by " + safe)
                out["replaced"].append(old.name)
        if (d / "files" / safe).exists():
            _archive(d, d / "files" / safe, "replaced by a newer copy")
        (d / "files" / safe).write_bytes(hy3)
        (d / "files" / (safe + ".json")).write_text(json.dumps({
            "kind": kind, "original": name, "original_file": orig_name, "source": source,
            "received": time.strftime("%Y-%m-%d %H:%M"),
            "warnings": warnings}))
        out["added"].append(safe)
        out["warnings"] += [f"{name}: {w}" for w in warnings]
    if not out["added"] and kind_hint != "paste":
        (orig_dir / orig_name).unlink(missing_ok=True)
        _keep_as_doc(d, filename, data, out)
    if out["added"] and _dbfile(d).exists():   # new entries go straight into the meet database (new teams too)
        try:
            if not _meet_started(meetdb.load(_dbfile(d))):
                msg = _sync_db(d)
                if msg:
                    out["synced"] = msg
        except Exception as x:
            print("sync after upload:", x)
    return out


def _keep_as_doc(d: Path, filename: str, data: bytes, out: dict):
    """A file that isn't an entry list (meet invite, results...) is kept under Documents instead."""
    (d / "docs").mkdir(exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._ &()-]", "_", Path(filename).name) or "file"
    (d / "docs" / name).write_bytes(data)
    out["skipped"].append(f"{filename}: kept under Meet files > Documents")


@app.post("/api/meets/{mid}/upload")
async def upload(mid: str, files: list[UploadFile] = File(...)):
    d = _dir(mid)
    res = {"added": [], "replaced": [], "skipped": [], "warnings": []}
    for uf in files:
        r = ingest(d, uf.filename or "upload", await uf.read())
        for k in res:
            res[k] += r[k]
    return res


@app.post("/api/meets/{mid}/paste")
def paste(mid: str, body: dict):
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "nothing pasted")
    name = re.sub(r"[^A-Za-z0-9 _-]", "", body.get("name") or "") or f"pasted-{time.strftime('%H%M%S')}"
    return ingest(_dir(mid), name + ".txt", text.encode(), source="paste", kind_hint="paste")


@app.delete("/api/meets/{mid}/files/{name}")
def delete_file(mid: str, name: str):
    """Take an entry file out of the meet. It goes to the archive, where it can be restored."""
    d = _dir(mid)
    f = d / "files" / Path(name).name
    if f.exists():
        _archive(d, f, "removed")
    return {"ok": True}


# ---- meet file management ----------------------------------------------------
AREAS = {"originals": "originals", "archive": "archive", "backups": "backups", "docs": "docs"}


def _archive(d: Path, f: Path, why: str):
    a = d / "archive"
    a.mkdir(exist_ok=True)
    side = _sidecar(f)
    dest = a / f"{time.strftime('%Y%m%d-%H%M%S')}__{f.name}"
    f.rename(dest)
    f.with_name(f.name + ".json").unlink(missing_ok=True)
    dest.with_name(dest.name + ".json").write_text(json.dumps({**side, "archived": time.strftime("%Y-%m-%d %H:%M"), "why": why}))


def _orig_for(d: Path, side: dict) -> str:
    if side.get("original_file") and (d / "originals" / side["original_file"]).exists():
        return side["original_file"]
    want = re.sub(r"[^A-Za-z0-9._ &-]", "_", side.get("original", ""))
    od = d / "originals"
    if want and (od / want).exists():
        return want
    stem = Path(want).stem.lower()
    for f in sorted(od.iterdir()) if od.exists() else []:
        if stem and Path(f.name).stem.lower().rstrip("_1") .startswith(stem[:20]):
            return f.name
    return ""


def _store(d: Path) -> dict:
    def ls(area):
        p = d / area
        return sorted((f for f in p.iterdir() if f.is_file() and not f.name.endswith(".json")), key=lambda f: -f.stat().st_mtime) if p.exists() else []
    stamp = lambda f: time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime))
    entry = []
    for f in _hy3s(d):
        side = _sidecar(f)
        try:
            teams = list(parse_hy3(f.read_bytes(), f.name)["teams"])
        except Exception:
            teams = []
        entry.append({"name": f.name, "teams": teams, "kind": KIND_LABEL.get(side.get("kind", "hy3"), side.get("kind")),
                      "original": side.get("original", f.name), "original_file": _orig_for(d, side),
                      "source": side.get("source", "upload"), "received": side.get("received") or stamp(f),
                      "size": f.stat().st_size})
    archived = []
    for f in ls("archive"):
        j = f.with_name(f.name + ".json")
        side = json.loads(j.read_text()) if j.exists() else {}
        try:
            teams = list(parse_hy3(f.read_bytes(), f.name)["teams"])
        except Exception:
            teams = []
        archived.append({"name": f.name, "shown": f.name.split("__", 1)[-1], "teams": teams,
                         "kind": KIND_LABEL.get(side.get("kind", "hy3"), ""), "original_file": _orig_for(d, side),
                         "archived": side.get("archived") or stamp(f), "why": side.get("why", ""),
                         "received": side.get("received", "")})
    simple = lambda area: [{"name": f.name, "size": f.stat().st_size, "when": stamp(f)} for f in ls(area)]
    return {"entry": entry, "archived": archived, "backups": simple("backups"), "docs": simple("docs"),
            "originals": simple("originals")}


def _area_file(d: Path, area: str, name: str) -> Path:
    if area not in AREAS:
        raise HTTPException(404)
    f = d / AREAS[area] / Path(name).name
    if not f.is_file():
        raise HTTPException(404, "file not found")
    return f


@app.get("/api/meets/{mid}/store/{area}/{name}")
def store_download(mid: str, area: str, name: str):
    f = _area_file(_dir(mid), area, name)
    shown = f.name.split("__", 1)[-1] if area == "archive" else f.name
    return FileResponse(f, filename=shown)


@app.delete("/api/meets/{mid}/store/{area}/{name}")
def store_delete(mid: str, area: str, name: str):
    """Permanent delete - only offered for archived files, backups and documents."""
    if area == "originals":
        raise HTTPException(400, "originals are kept")
    f = _area_file(_dir(mid), area, name)
    f.unlink()
    f.with_name(f.name + ".json").unlink(missing_ok=True)
    return {"ok": True}


@app.post("/api/meets/{mid}/archive/{name}/restore")
def archive_restore(mid: str, name: str):
    d = _dir(mid)
    f = _area_file(d, "archive", name)
    shown = f.name.split("__", 1)[-1]
    teams = set(parse_hy3(f.read_bytes(), shown)["teams"])
    for cur in _hy3s(d):     # whatever the restored file replaces goes to the archive
        if cur.name == shown or set(parse_hy3(cur.read_bytes(), cur.name)["teams"]) & teams:
            _archive(d, cur, "replaced by restored " + shown)
    j = f.with_name(f.name + ".json")
    side = json.loads(j.read_text()) if j.exists() else {}
    for k in ("archived", "why"):
        side.pop(k, None)
    f.rename(d / "files" / shown)
    (d / "files" / (shown + ".json")).write_text(json.dumps(side))
    j.unlink(missing_ok=True)
    return {"ok": True, "restored": shown}


@app.post("/api/meets/{mid}/docs")
async def docs_upload(mid: str, files: list[UploadFile] = File(...)):
    d = _dir(mid)
    (d / "docs").mkdir(exist_ok=True)
    saved = []
    for uf in files:
        name = re.sub(r"[^A-Za-z0-9._ &()-]", "_", uf.filename or "document")
        (d / "docs" / name).write_bytes(await uf.read())
        saved.append(name)
    return {"saved": saved}


@app.get("/api/meets/{mid}/export")
def export_all(mid: str):
    """Everything for the meet in one zip: checked entry files, originals, documents, latest backup."""
    d = _dir(mid)
    meta = _meta(d)
    removed = set(meta.get("removed", []))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in _hy3s(d):
            z.writestr(f"entry files (checked)/{f.name}", _clean_file(d, f, removed))
        for area, folder in (("originals", "as received"), ("docs", "documents")):
            p = d / area
            for f in sorted(p.iterdir()) if p.exists() else []:
                if f.is_file():
                    z.write(f, f"{folder}/{f.name}")
        bk = sorted((d / "backups").glob("*.zip"), key=lambda f: f.stat().st_mtime) if (d / "backups").exists() else []
        if bk:
            z.write(bk[-1], f"meet manager backup/{bk[-1].name}")
        z.writestr("meet.json", json.dumps(meta, indent=1))
    safe = re.sub(r"[^A-Za-z0-9 _-]", "", meta["name"]) or "meet"
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{safe} - all files.zip"'})


# ---- Google Drive ------------------------------------------------------------
import drive as drive_mod
import drive_oauth  # noqa: E402


def _drive_import(d: Path, kind: str, fid: str, name: str = "") -> dict:
    fn, data = drive_mod.fetch(kind, fid, name)
    r = ingest(d, fn, data, source=f"Google Drive: {fn}"[:200])
    meta = _meta(d)
    meta["imported_drive"] = sorted(set(meta.get("imported_drive", [])) | {fid})
    _save(d, meta)
    return r


@app.post("/api/meets/{mid}/drive")
def drive_link(mid: str, body: dict):
    """A pasted Drive link: files and Google Docs/Sheets are imported; folders are listed to pick from."""
    d = _dir(mid)
    got = drive_mod.parse_link(body.get("url", ""))
    if not got:
        raise HTTPException(400, "That doesn't look like a Google Drive link")
    kind, fid = got
    try:
        if kind == "folder":
            done = set(_meta(d).get("imported_drive", []))
            items = drive_mod.list_folder(fid)
            for it in items:
                it["importable"] = drive_mod.importable(it)
                it["imported"] = it["id"] in done
            return {"folder": fid, "items": items}
        return _drive_import(d, kind, fid)
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't open it: {e}. Ask the coach to set sharing to 'Anyone with the link', or download it and drop it in.")


@app.post("/api/meets/{mid}/drive/import")
def drive_import(mid: str, body: dict):
    d = _dir(mid)
    res = {"added": [], "replaced": [], "skipped": [], "warnings": []}
    for it in body.get("items", []):
        try:
            r = _drive_import(d, it.get("kind", "file"), it["id"], it.get("name", ""))
        except drive_mod.NotShared as e:
            r = {"added": [], "replaced": [], "skipped": [f"{it.get('name', it['id'])}: {e}"], "warnings": []}
        for k in res:
            res[k] += r[k]
    return res


@app.post("/api/meets/{mid}/seed-move")
def seed_move(mid: str, body: dict):
    """Move an entry to heat/lane in the seeding (swap if someone in the same event is there).
    body: {id, heat, lane} | {reset: true} | {reset_event: "<event no>"}"""
    d = _dir(mid)
    meta = _meta(d)
    moves = meta.get("seed_moves", {})
    if body.get("reset"):
        moves = {}
    elif body.get("reset_event"):
        st = _state(d)
        ids = {e["id"] for e in st["entries"] if e["event_no"] == str(body["reset_event"])}
        moves = {k: v for k, v in moves.items() if k not in ids}
    else:
        st = _state(d)
        pos = {**st.get("seed_lanes", {}), **st["combo_lanes"]}
        eid, heat, lane = body["id"], int(body["heat"]), int(body["lane"])
        if not 1 <= lane <= POOL_LANES or heat < 1:
            raise HTTPException(400, "No such heat or lane")
        e = next((x for x in st["entries"] if x["id"] == eid), None)
        if not e:
            raise HTTPException(404, "Entry not found")
        old = pos.get(eid)
        other = next((x["id"] for x in st["entries"] if x["id"] != eid and x["event_no"] == e["event_no"] and not x["removed"]
                      and tuple(pos.get(x["id"]) or ()) == (heat, lane)), None)
        moves[eid] = [heat, lane]
        if other:
            if old:
                moves[other] = list(old)
            else:
                moves.pop(other, None)
    meta["seed_moves"] = moves
    _save(d, meta)
    try:
        _push_seeding(d, only_unplaced=False)
    except Exception as x:
        print("seeding to db:", x)
    return _state(d)


@app.put("/api/meets/{mid}/state")
def put_state(mid: str, body: dict):
    d = _dir(mid)
    meta = _meta(d)
    if (("strict_lanes" in body and bool(body["strict_lanes"]) != bool(meta.get("strict_lanes")))
            or ("lane_mode" in body and body["lane_mode"] != meta.get("lane_mode", "teams"))) and (d / "db" / "meet.mdb").exists() \
            and not body.get("force"):       # force: the operator overrode the lock on a started meet
        if _meet_started(meetdb.load(d / "db" / "meet.mdb")):
            raise HTTPException(409, "The meet has started, so the heats can't be re-seeded now.")
    before = json.loads(json.dumps(meta))
    body = {k: v for k, v in body.items() if k != "force"}
    for k in ("removed", "rules", "lanes", "name", "date", "location", "host", "combine", "combine_low", "expected_teams", "preseed", "min_heat", "strict_lanes", "seed_exh_last",
              "run", "ended", "contacts", "session_break", "kind", "championship", "lane_mode", "lane_draw", "test"):
        if k in body:
            meta[k] = body[k]
    if "championship" in body and bool(body["championship"]) != bool(before.get("championship")) and _dbfile(d).exists():
        info = _dbinfo(d)                      # scoring follows championship rules until a race has been scored
        sc = info.get("scoring") or {}
        if sc.get("method") and not sc.get("events") and (sc["method"] in meetdb.CHAMP_METHODS) != bool(body["championship"]):
            sc.pop("method", None)
            info["scoring"] = sc
            (_dbdir(d) / "info.json").write_text(json.dumps(info))
    if "start_time" in body:                   # meet start time: kept here and in the database's first session
        v = str(body["start_time"] or "").strip()
        if v:
            try:
                secs = meetdb.parse_hhmm(v)
            except ValueError as e:
                raise HTTPException(400, str(e))
            v = "%02d:%02d" % (secs // 3600, secs % 3600 // 60)
            if _dbfile(d).exists():
                _db_start_time(d, v)
        meta["start_time"] = v
    if _dbfile(d).exists() and any(k in body for k in ("name", "date", "location")):
        _db_header(d, {k: body[k] for k in ("name", "date", "location") if k in body})
    if "record_team" in body:
        if body["record_team"] is None:
            meta.pop("record_team", None)   # back to automatic
        else:
            meta["record_team"] = body["record_team"]
    changed = [k for k in set(before) | set(meta) if before.get(k) != meta.get(k) and k not in ("run",)]
    if changed:
        _setup_history_push(d, before, changed)
    _save(d, meta)
    if set(changed) & {"preseed", "min_heat", "strict_lanes", "seed_exh_last", "lane_mode", "lane_draw", "lanes", "combine", "combine_low", "removed", "seed_moves"}:
        try:                                    # seeding changed: the meet database follows (until the meet starts)
            _push_seeding(d, only_unplaced=False)
        except Exception as x:
            print("seeding to db:", x)
    return _state(d)


def _date_gap(d: Path, m: dict) -> dict | None:
    """Set up meet's date and the meet database's start date disagree (the heat sheets, timeline, meet-board and
    exports all use the database's). None when they match or the meet has no date in Set up meet."""
    want = str(_meta(d).get("date") or "").strip()
    have = (m.get("meet") or {}).get("start") or ""
    return {"setup": want, "db": have} if want and want != have else None


@app.post("/api/meets/{mid}/db/sync-date")
def db_sync_date(mid: str):
    """Put Set up meet's date into the meet database (the yellow 'dates don't match' warning's button)."""
    d = _dir(mid)
    if not _dbfile(d).exists():
        raise HTTPException(400, "This meet has no database yet")
    want = str(_meta(d).get("date") or "").strip()
    if not want:
        raise HTTPException(400, "Set the meet's date in Set up meet first")
    _db_header(d, {"date": want})
    return {"ok": True, "date_gap": _date_gap(d, meetdb.load(_dbfile(d)))}


def _db_header(d: Path, f: dict):
    """Keep the meet database's header (name, start date, location) in step with Set up meet - heat sheets, the
    timeline and exports read the database. A new start date moves the end date with it, so a two-day meet stays two days."""
    import datetime as _dt
    db = _dbfile(d)
    try:
        m = meetdb.load(db)
        mt, fields = m["meet"], {}
        for k, mk in (("name", "name"), ("location", "location")):
            v = str(f.get(k) or "").strip()
            if k in f and v and v != (mt.get(mk) or "").strip():
                fields[mk] = v
        v = str(f.get("date") or "").strip()
        if v and v != mt.get("start"):
            fields["start"] = v
            try:
                span = (_dt.date.fromisoformat(mt.get("end") or mt["start"]) - _dt.date.fromisoformat(mt["start"])).days
            except (ValueError, KeyError, TypeError):
                span = 0
            fields["end"] = (_dt.date.fromisoformat(v) + _dt.timedelta(days=max(span, 0))).isoformat()
        if fields:
            ops, msg = meetdb.op_meet(m, fields)
            if ops:
                _snapshot(d, "before: " + msg)
                meetdb.apply(db, ops)
                _dblog(d, msg)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:              # an older Access 97 meet file the server can only read: keep MeetDeck's copy
        if not ("NonWritable" in str(e) and _jet3(db)):
            raise HTTPException(500, f"Database change failed: {e}")
        print("meet header to db:", e)


def _db_start_time(d: Path, hhmm: str):
    """Give the meet database's first session this start time (Session report, heat sheet times, meet-board)."""
    db = _dbfile(d)
    try:
        m = meetdb.load(db)
        ops, msg = meetdb.start_time_ops(m, hhmm)
        if ops:
            _snapshot(d, "before: Meet header: " + msg)
            meetdb.apply(db, ops)
            _dblog(d, "Meet header: " + msg)
    except ValueError as e:
        raise HTTPException(400, str(e))


SETUP_LABELS = {"start_time": "start time", "removed": "removed entries", "rules": "rules", "lanes": "lane order", "name": "meet name", "date": "date",
                "location": "location", "host": "host school", "combine": "combined heats", "combine_low": "combined heats",
                "expected_teams": "teams expected", "preseed": "seeding", "min_heat": "seeding", "strict_lanes": "strict team lanes", "ended": "meet ended",
                "contacts": "contacts", "session_break": "session break", "record_team": "record team", "kind": "meet type", "championship": "championship rules", "test": "test meet", "lane_mode": "lane assignments", "lane_draw": "lane draw"}


def _setup_history_push(d: Path, before: dict, changed: list):
    f = d / "setup_history.json"
    h = json.loads(f.read_text()) if f.exists() else []
    label = ", ".join(sorted({SETUP_LABELS.get(k, k) for k in changed}))
    h.append({"when": time.strftime("%H:%M:%S"), "label": label, "meta": before})
    f.write_text(json.dumps(h[-40:]))


@app.get("/api/meets/{mid}/undo")
def setup_undo_info(mid: str):
    f = _dir(mid) / "setup_history.json"
    h = json.loads(f.read_text()) if f.exists() else []
    return {"can": bool(h), "label": h[-1]["label"] if h else ""}


@app.post("/api/meets/{mid}/undo")
def setup_undo(mid: str):
    """Put the meet setup back the way it was before the last change on the setup page."""
    d = _dir(mid)
    f = d / "setup_history.json"
    h = json.loads(f.read_text()) if f.exists() else []
    if not h:
        raise HTTPException(400, "Nothing to undo")
    last = h.pop()
    _save(d, last["meta"])
    f.write_text(json.dumps(h))
    return {**_state(d), "undone": last["label"]}


def _clean_file(d: Path, f: Path, removed: set[str]) -> bytes:
    data = f.read_bytes()
    p = parse_hy3(data, f.name)
    meta = _meta(d)
    over = meta.get("legs", {})
    sw = {k: v for q in _parsed(d) for k, v in q["swimmers"].items()} if over else {}
    lines = data.splitlines(keepends=True)
    eol = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
    drop, repl = set(), {}
    ins: dict[int, list[bytes]] = {}
    for e in p["entries"]:
        if e["id"] in removed:
            drop.update(e["lines"])
        elif e["kind"] == "relay" and e["id"] in over:      # relay legs changed here: new F3 line
            legs = {int(k): v for k, v in over[e["id"]].items() if v}
            f3 = [i for i in e["lines"] if lines[i][:2] == b"F3"]
            new = _f3_line(legs, sw, e["gender"]).encode("latin-1") + eol
            if f3:
                repl[f3[0]] = new
                drop.update(f3[1:])
            else:
                ins.setdefault(e["lines"][0], []).append(new)
    adds = [a for a in meta.get("added", []) if a["file"] == f.name and a["id"] not in removed]
    if not adds and not repl and not ins:
        return clean_hy3(data, drop)
    for a in adds:
        al = list(a["lines"])
        if a["id"] in over:
            legs = {int(k): v for k, v in over[a["id"]].items() if v}
            al = [al[0], _f3_line(legs, sw, al[0][13:14])]
        ins.setdefault(_insert_at(lines, a), []).extend(l.encode("latin-1") + eol for l in al)
    out = []
    for i, l in enumerate(lines):
        if i not in drop:
            out.append(repl.get(i, l))
        out.extend(ins.get(i, []))
    return b"".join(out)


# ---- relay legs changed here (meta["legs"]: entry id -> {"1": swimmer key or "", ...}) ----
def _apply_legs(meta: dict, entries: list[dict]):
    over = meta.get("legs", {})
    for e in entries:
        o = over.get(e["id"])
        if e["kind"] == "relay" and o is not None:
            e["legs"] = {int(k): v for k, v in sorted(o.items(), key=lambda kv: int(kv[0])) if v}
            e["swimmers"] = [v for k, v in e["legs"].items() if k <= 4]
            e["legs_changed"] = True


def _f3_line(legs: dict, swimmers: dict, gender: str) -> str:
    """Team Manager F3 line (relay swimmers): 13-column slots of sex, meet id, 5 letters of the last name, round, leg."""
    body = "F3"
    for leg in sorted(legs):
        s = swimmers.get(legs[leg])
        if not s:
            continue
        body += (s.get("gender") or gender or " ")[:1] + s["meet_id"].rjust(5)[:5] + s["last"][:5].ljust(5) + "F" + str(leg)
    return _hline(body)


@app.put("/api/meets/{mid}/relay-legs")
def put_relay_legs(mid: str, body: dict):
    """body: {id, legs: [swimmer key or "", ... 4 legs, in swimming order]}. Same call reorders a relay."""
    d = _dir(mid)
    st = _state(d)
    e = next((x for x in st["entries"] if x["id"] == body.get("id") and x["kind"] == "relay"), None)
    if not e:
        raise HTTPException(400, "Unknown relay")
    legs = [str(k or "") for k in (body.get("legs") or [])][:4]
    for k in legs:
        if k and k not in st["swimmers"]:
            raise HTTPException(400, "Unknown swimmer")
    meta = _meta(d)
    meta.setdefault("legs", {})[e["id"]] = {str(i + 1): k for i, k in enumerate(legs)}
    _save(d, meta)
    return _state(d)


# ---- Changes at the table, straight on the meet database (meets opened from Meet Manager, or already built) ----
def _tv_key(ath) -> str:
    return f"A:{ath}"


def _table_view(d: Path) -> dict:
    """The meet database in the same shape the Changes at the table panel uses for entry files,
    with the same rule check, so the panel works the same either way."""
    m = meetdb.load(_dbfile(d))
    meta = _meta(d)
    rules = {**DEFAULT_RULES, **meta.get("rules", {})}
    abbr = {}
    for no, t in sorted(m["teams"].items()):
        a = t["abbr"] or str(no)
        abbr[no] = a if a not in abbr.values() else f"{a}{no}"
    teams = {abbr[no]: {"code": abbr[no], "name": t["name"] or t["abbr"], "no": no} for no, t in m["teams"].items()}
    swimmers = {_tv_key(n): {"key": _tv_key(n), "first": a["first"], "last": a["last"], "pref": a.get("pref", ""),
                             "gender": "F" if a["sex"] in ("F", "W", "G") else "M", "class": a.get("yr", ""), "age": a.get("age"),
                             "team": abbr.get(a["team"], str(a["team"])), "meet_id": str(n)} for n, a in m["athletes"].items()}
    evs = {v["ptr"]: v for v in m["events"]}
    evno = lambda v: f"{v['no']}{v.get('ltr') or ''}"
    entries = []
    for e in m["entries"]:
        v = evs.get(e["event"])
        if not v:
            continue
        base = {"id": e["key"], "event_no": evno(v), "event": v["label"], "gender": v["gender"], "removed": bool(e["scr"]),
                "seed": e["seed"], "seed_fmt": meetdb.fmt_time(e["seed"]) or "NT", "team": abbr.get(e["team"], ""),
                "exhibition": bool(e.get("exh")), "heat": e["heat"], "lane": e["lane"], "has_result": bool(e["time"] or (e["stat"] or "").strip())}
        if e["kind"] == "I":
            entries.append({**base, "kind": "ind", "swimmers": [_tv_key(e["ath"])], "legs": {}})
        else:
            legs = {i + 1: _tv_key(a) for i, a in enumerate(e["legs"]) if a}
            entries.append({**base, "kind": "relay", "relay": e["ltr"] or "A", "legs": legs,
                            "swimmers": [legs[i] for i in sorted(legs) if i <= 4], "legs_changed": False})
    removed = {e["id"] for e in entries if e["removed"]}
    order = [abbr[no] for no in sorted(m["teams"]) if any(s["team"] == abbr[no] for s in swimmers.values())]
    issues = _mark_acked(meta, validate(swimmers, entries, removed, _champ_rules(meta, rules, len(order)), {c: t["name"] for c, t in teams.items()}))
    events = [{"no": evno(v), "name": v["label"], "gender": v["gender"], "kind": "relay" if v["ind_rel"] == "R" else "ind", "ptr": v["ptr"]}
              for v in m["events"]]
    return {"id": d.name, "source": "db", "teams": teams, "swimmers": swimmers, "entries": entries, "issues": issues,
            "rules": rules, "lanes": {"order": order}, "events": events}


def _fill_details(d: Path, m: dict) -> dict:
    """Birth dates, initials, preferred names and member IDs the coaches' entry files have but the meet database
    doesn't: Team Manager matches swimmers on them when a coach imports the results. Only blanks are filled. A locked
    meet (or a file that can't be written) gets them in the export only. Returns the meet to export."""
    import dbsync
    try:
        fill = dbsync.missing_details(_state(d), m)
        if not fill:
            return m
    except Exception as x:          # never block an export over this
        print("swimmer details:", x)
        return m
    if _meta(d).get("locked") or _jet3(_dbfile(d)):
        return dbsync.with_details(m, fill)
    try:
        _snapshot(d, "before: filling in swimmer details")
        meetdb.apply(_dbfile(d), dbsync.detail_ops(fill))
        _dblog(d, f"Filled in birth dates, initials or member IDs from the entry files for {len(fill)} swimmer(s)")
        return meetdb.load(_dbfile(d))
    except Exception as x:          # couldn't write them: the export still gets them
        print("swimmer details:", x)
        return dbsync.with_details(m, fill)


def _sync_db(d: Path) -> str | None:
    """A database built from the team entries picks up what changed in the entries since (see dbsync)."""
    import dbsync
    info = _dbinfo(d)
    if info.get("source") != "built from the team entries" or _jet3(_dbfile(d)):
        return None
    st = _state(d)
    msg = None
    try:
        m = meetdb.load(_dbfile(d))
        new_teams = dbsync.missing_teams(st, m)    # a team whose entries came in after the database was built
        p = dbsync.plan(st, m, info.get("entries_base"))
        if new_teams or dbsync.count(p):
            _snapshot(d, "before: bringing in entry changes")
            done = dbsync.add_teams(_dbfile(d), new_teams)
            if new_teams:                          # plan again now the teams are there (their entries were skipped)
                p = dbsync.plan(st, meetdb.load(_dbfile(d)),
                                dbsync.base_without_teams(info.get("entries_base"), st, {t.get("code") for t in new_teams}))
            done += dbsync.apply(_dbfile(d), p)
            if done:
                msg = "Brought the latest entry changes into the meet database: " + ", ".join(done)
                _dblog(d, msg)
        _fill_details(d, meetdb.load(_dbfile(d)) if msg else m)
    except Exception as x:          # never block the table over a sync problem
        print("db sync:", x)
        return None
    info = _dbinfo(d)
    info["entries_base"] = dbsync.baseline(dbsync.entry_sigs(st))
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    try:                                   # new entries (and a database built before seeding) get their heats; when
        placed = _push_seeding(d, only_unplaced=not msg)   # entries came in, Seeding re-did the heats: follow it
    except Exception as x:
        print("seeding to db:", x)
        placed = None
    return "; ".join(x for x in (msg, placed) if x) or None


def _fix_lane_clashes(d: Path) -> str | None:
    """Re-seed (in the meet database) any unswum event that has two swimmers in one lane."""
    import reseed
    db = _dbfile(d)
    m = meetdb.load(db)
    if _meet_started(m):
        return None
    order, lanes, skip = _reseed_ctx(d, m)
    redo = sorted({c["ptr"] for c in reseed.lane_clashes(m)} - set(skip))
    redo = [p for p in redo if not reseed.swum(m, p)]
    rops = [o for p in redo for o in reseed.ops(m, p, order, lanes)[0]]
    if not rops:
        return None
    evno = {v["ptr"]: f"{v['no']}{v.get('ltr') or ''}" for v in m["events"]}
    nos = ", ".join("#" + evno.get(p, str(p)) for p in redo)
    _snapshot(d, "before: re-seeded " + nos)
    meetdb.apply(db, rops)
    _dblog(d, f"Re-seeded {nos} in the meet database (two swimmers shared a lane)")
    return f"re-seeded {nos}"


def _push_seeding(d: Path, ptrs=None, only_unplaced=True) -> str | None:
    """Put the heats and lanes from Setup > Seeding into the meet database.
    only_unplaced: just the entries with no heat or lane yet (e.g. added by the entries sync, or a database built
    before Seed heats was clicked). Otherwise every entry of the given events (all when ptrs is None) moves to its
    Seeding heat and lane. Events that have results are never touched; neither is a meet that has started."""
    import dbsync, reseed
    db = _dbfile(d)
    if not db.exists() or _jet3(db):
        return None
    m = meetdb.load(db)
    if _meet_started(m):
        return None
    st = _state(d)
    if not st.get("preseed"):
        return None
    cl = {**st.get("seed_lanes", {}), **st.get("combo_lanes", {})}
    sw = st["swimmers"]
    want = {}                                   # (event no, who | team|ltr) -> (heat, lane)
    for e in st["entries"]:
        if e.get("removed") or e["id"] not in cl:
            continue
        if e["kind"] == "ind":
            if e["swimmers"]:
                want[(str(e["event_no"]), dbsync._who(sw, e["swimmers"][0]))] = tuple(cl[e["id"]])
        else:
            want[(str(e["event_no"]), "%s|%s" % (e["team"], e.get("relay") or "A"))] = tuple(cl[e["id"]])
    evno = {v["ptr"]: f"{v['no']}{v.get('ltr') or ''}" for v in m["events"]}
    abbr = {no: (t or {}).get("abbr", "") for no, t in m["teams"].items()}
    ath = {no: "%s|%s" % ((a["last"] or "").strip().lower(), (a["first"] or "").strip().lower()) for no, a in m["athletes"].items()}
    ops, moved, events, odd = [], 0, set(), set()
    for v in m["events"]:
        ptr = v["ptr"]
        if (ptrs is not None and ptr not in ptrs) or reseed.swum(m, ptr):
            continue
        act = [e for e in m["entries"] if e["event"] == ptr and not e["scr"]]
        key = lambda e: (evno[ptr], ath.get(e.get("ath"), "") if e["kind"] == "I" else "%s|%s" % (abbr.get(e.get("team"), ""), e.get("ltr") or "A"))
        todo = [e for e in act if key(e) in want and (not only_unplaced or not e.get("heat") or not e.get("lane"))]
        if not only_unplaced and any(key(e) not in want for e in act):
            odd.add(ptr)        # a swimmer the Seeding doesn't have (added in the database): can't follow Seeding exactly
        movers = {e["key"] for e in todo}
        taken = {(e["heat"], e["lane"]) for e in act if e["key"] not in movers and e.get("heat") and e.get("lane")}
        for e in todo:                          # already in place first: their lanes are spoken for
            if (e.get("heat"), e.get("lane")) == want[key(e)]:
                taken.add(want[key(e)])
        for e in todo:
            hl = want[key(e)]
            if (e.get("heat"), e.get("lane")) == hl:
                continue
            if hl in taken:                     # someone else is there: Seeding can't be followed exactly here
                odd.add(ptr)
                continue
            taken.add(hl)
            ops.append({"op": "update", "table": meetdb._table(e), "match": meetdb._match(e), "set": {"Fin_heat": hl[0], "Fin_lane": hl[1]}})
            moved += 1
            events.add(ptr)
    if not ops and not odd:
        return _fix_lane_clashes(d)
    msg = f"Heats and lanes from Seeding put into the meet database: {moved} entr{'ies' if moved != 1 else 'y'} in {len(events)} event{'s' if len(events) != 1 else ''}"
    if ops:
        _snapshot(d, "before: " + msg)
        meetdb.apply(db, ops)
        _dblog(d, msg)
    else:
        msg = ""
    m = meetdb.load(db)
    # Seeding and the database must never disagree: an event that couldn't follow Seeding exactly (a swimmer only the
    # database has, or two left in one lane) is re-seeded in the database, so the heats shown and printed are one set
    order, lanes_, skip = _reseed_ctx(d, m)
    redo = sorted(p for p in (odd | {c["ptr"] for c in reseed.lane_clashes(m)}) if p not in skip and not reseed.swum(m, p))
    if redo:
        rops = []
        for p in redo:
            rops += reseed.ops(m, p, order, lanes_)[0]
        if rops:
            nos = ", ".join("#" + evno.get(p, str(p)) for p in redo)
            _snapshot(d, "before: re-seeded " + nos)
            meetdb.apply(db, rops)
            _dblog(d, f"Re-seeded {nos} in the meet database (Seeding didn't have every swimmer, or two shared a lane)")
            msg = "; ".join(x for x in (msg, f"re-seeded {nos}") if x)
            events |= set(redo)
            m = meetdb.load(db)
    if not msg:
        return None
    info = _dbinfo(d)
    base = info.get("seed_base") or {}
    for ptr in events:                          # these heats count as seeded (no re-seed prompt)
        base[str(ptr)] = reseed.sig(m, ptr)
    info["seed_base"] = base
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    return msg


def _meet_started(m: dict) -> bool:
    """The first race has been swum (a time is on record). From then on NFHS rules apply to changes:
    a declared false start for one event, or a scratch (pulled from the rest of the meet)."""
    return any(e.get("time") for e in m["entries"])


STARTED_MSG = ("The meet has started, so changes at the table are closed. In Run the meet use DFS (declared false start) "
               "to take a swimmer out of one event, or Pull from meet to scratch them from the rest of the meet.")


@app.get("/api/meets/{mid}/table")
def table_view(mid: str):
    d = _dir(mid)
    if not _dbfile(d).exists():
        raise HTTPException(400, "No meet database yet")
    started = _meet_started(meetdb.load(_dbfile(d)))
    msg = None if started else _sync_db(d)      # entry files no longer change the meet once it's under way
    return {**_table_view(d), "synced": msg, "started": started}


def _db_apply(d: Path, ops: list, msg: str):
    db = _dbfile(d)
    if not ops:
        return
    _snapshot(d, "before: " + msg)
    try:
        meetdb.apply(db, ops)
    except RuntimeError as e:
        if "NonWritable" in str(e) and _jet3(db):
            raise HTTPException(400, "This meet file is in Meet Manager's older Access 97 format, which MeetDeck can only read on the "
                                     "server. Open the meet in the MeetDeck Windows app to change it (or save it in Meet Manager 8 format).")
        raise HTTPException(500, f"Database change failed: {e}")
    _dblog(d, msg)


@app.post("/api/meets/{mid}/table/op")
def table_op(mid: str, body: dict):
    """Changes at the table on the meet database. op: event {swimmer, event_no, on, seed} | legs {id, legs}
    | pull {swimmer} | relay_scratch {id, on} | relay_exh {id, on} | add_relay {event_no, team, seed}."""
    d = _dir(mid)
    if not _dbfile(d).exists():
        raise HTTPException(400, "No meet database yet")
    m = meetdb.load(_dbfile(d))
    if _meet_started(m):
        raise HTTPException(409, STARTED_MSG)
    evno = lambda v: f"{v['no']}{v.get('ltr') or ''}"
    ath_of = lambda k: int(str(k).split(":", 1)[1])
    def ptr_of(no):
        v = next((v for v in m["events"] if evno(v) == str(no)), None)
        if not v:
            raise HTTPException(400, f"No event {no} in the meet database")
        return v["ptr"]
    op = body.get("op")
    try:
        if op == "event":
            ptr, ath = ptr_of(body["event_no"]), ath_of(body["swimmer"])
            e = next((x for x in m["entries"] if x["kind"] == "I" and x["event"] == ptr and x["ath"] == ath), None)
            if body.get("on"):
                if e and e["scr"]:
                    ops, msg = meetdb.op_scratch(m, e["key"], False)
                elif e:
                    ops, msg = [], ""
                else:
                    ops, msg = meetdb.op_add_entry(m, ptr, ath=ath, seed=body.get("seed") or "")
            else:
                ops, msg = meetdb.op_scratch(m, e["key"], True) if e and not e["scr"] else ([], "")
        elif op == "legs":
            ops, msg = meetdb.op_legs(m, body["id"], [ath_of(k) if k else None for k in (list(body.get("legs") or []) + [None] * 4)[:4]])
        elif op == "pull":
            ops, msg = meetdb.op_scratch_athlete(m, ath_of(body["swimmer"]), True)
        elif op == "exh":
            ops, msg = meetdb.op_exh_athlete(m, ath_of(body["swimmer"]), bool(body.get("on")))
        elif op == "relay_scratch":
            ops, msg = meetdb.op_scratch(m, body["id"], bool(body.get("on")))
        elif op == "relay_exh":
            ops, msg = meetdb.op_exh(m, body["id"], bool(body.get("on")))
        elif op == "add_relay":
            ptr = ptr_of(body["event_no"])
            team = next((no for no, t in m["teams"].items() if t["abbr"] == body.get("team") or f"{t['abbr']}{no}" == body.get("team")), None)
            if team is None:
                raise HTTPException(400, "Unknown team")
            taken = {x["ltr"] for x in m["entries"] if x["kind"] == "R" and x["event"] == ptr and x["team"] == team}
            ltr = next((c for c in "ABCDEFGH" if c not in taken), None)
            if not ltr:
                raise HTTPException(400, "That team already has relays A-H in this event")
            ops, msg = meetdb.op_add_entry(m, ptr, team=team, ltr=ltr, seed=body.get("seed") or "")
        else:
            raise HTTPException(400, "unknown change")
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e).strip("'"))
    _db_apply(d, ops, msg)
    if ops:
        _close_new_empty_heats(d, _dbfile(d), m)      # Set up meet: a scratch that empties a heat removes it
    return _table_view(d)


@app.post("/api/meets/{mid}/issue-ack")
def issue_ack(mid: str, body: dict):
    """Accept a rule-check problem as is (on), or bring it back (off). Entries only have to be right by the time the
    race starts - e.g. a coach who will hand in a relay change at the meet. body: {msg, on}."""
    d = _dir(mid)
    msg = str(body.get("msg") or "").strip()
    if not msg:
        raise HTTPException(400, "Which problem?")
    meta = _meta(d)
    ack = dict(meta.get("issue_ack") or {})
    if body.get("on", True):
        ack[msg] = datetime.now().strftime("%Y-%m-%d %H:%M")
    else:
        ack.pop(msg, None)
    meta["issue_ack"] = ack
    _save(d, meta)
    return _state(d)


@app.post("/api/meets/{mid}/exhibition")
def set_exhibition(mid: str, body: dict):
    """Changes at the table (entry files): a swimmer swims exhibition in all their individual events, or not;
    or {relay: id, on}: one relay swims exhibition. Goes into the meet database as Meet Manager's exhibition flag
    on each entry when it's built."""
    d = _dir(mid)
    if body.get("relay"):
        rid = str(body["relay"])
        if not any(e["id"] == rid and e["kind"] == "relay" for e in _state(d)["entries"]):
            raise HTTPException(400, "Unknown relay")
        meta = _meta(d)
        meta.setdefault("exh_relay", {})[rid] = bool(body.get("on"))
        _save(d, meta)
        return _state(d)
    key = body.get("swimmer", "")
    if key not in _state(d)["swimmers"]:
        raise HTTPException(400, "Unknown swimmer")
    meta = _meta(d)
    meta.setdefault("exh", {})[key] = bool(body.get("on"))
    _save(d, meta)
    return _state(d)


@app.post("/api/meets/{mid}/pull-swimmer")
def pull_swimmer(mid: str, body: dict):
    """A coach pulls a swimmer: drop their individual events and take them off every relay leg."""
    d = _dir(mid)
    key = body.get("swimmer", "")
    st = _state(d)
    if key not in st["swimmers"]:
        raise HTTPException(400, "Unknown swimmer")
    meta = _meta(d)
    removed = set(meta.get("removed", []))
    added = {a["id"] for a in meta.get("added", [])}
    for e in st["entries"]:
        if e["kind"] == "ind" and key in e["swimmers"]:
            if e["id"] in added:
                meta["added"] = [a for a in meta["added"] if a["id"] != e["id"]]
            else:
                removed.add(e["id"])
        elif e["kind"] == "relay" and key in e["legs"].values():
            legs = {str(i): ("" if e["legs"].get(i) == key else e["legs"].get(i, "")) for i in range(1, 5)}
            meta.setdefault("legs", {})[e["id"]] = legs
    meta["removed"] = sorted(removed)
    _save(d, meta)
    return _state(d)


# ---- entries added here (kept in meta, never written into the coach's file) ----
def _hline(body: str) -> str:
    b = body.ljust(128)[:128]
    return b + checksum(b.encode("latin-1")).decode()


def _put(line: str, col: int, val: str) -> str:
    """Overwrite 1-based column `col` with val."""
    line = line.ljust(128)
    return line[:col - 1] + val + line[col - 1 + len(val):]


def _added_entries(meta: dict, swimmers: dict) -> list[dict]:
    by_mid = {(s["team"], s["meet_id"]): k for k, s in swimmers.items()}
    out = []
    for a in meta.get("added", []):
        mini = "\r\n".join([_hline("C1" + a["team"].ljust(5))] + a["lines"]).encode("latin-1") + b"\r\n"
        p = parse_hy3(mini, a["file"])
        if not p["entries"]:
            continue
        e = p["entries"][0]
        fix = lambda k: by_mid.get((a["team"], k.split("|")[-1]), k)
        e["swimmers"] = [fix(k) for k in e["swimmers"]]
        e["legs"] = {leg: fix(k) for leg, k in e["legs"].items()}
        e.update(id=a["id"], added=True, lines=[])
        out.append(e)
    return out


def _insert_at(lines: list[bytes], a: dict) -> int:
    """Index of the line the added entry goes after: end of the swimmer's block (individual) or of the team block (relay)."""
    rt = lambda i: lines[i][:2]
    c1 = next((i for i in range(len(lines)) if rt(i) == b"C1" and lines[i][2:7].decode("latin-1").strip() == a["team"]), None)
    if c1 is None:
        return len(lines) - 1
    end = c1
    while end + 1 < len(lines) and rt(end + 1) not in (b"C1", b"Z0"):
        end += 1
    if a["kind"] == "relay":
        return end
    for i in range(c1, end + 1):
        if rt(i) == b"D1" and lines[i][3:8].decode("latin-1").strip() == a["mid"]:
            j = i
            while j + 1 <= end and rt(j + 1) not in (b"D1", b"F1", b"C1") and lines[j + 1][:1] in b"DEGH":
                j += 1
            return j
    return end


def _parse_time(v) -> float:
    try:
        return meetdb.parse_time(v)
    except ValueError as e:
        raise HTTPException(400, f"{e} - use 1:05.32, 65.32, 10532 or NT")


@app.post("/api/meets/{mid}/entries")
def add_entry(mid: str, body: dict):
    """body: {event_no, seed, exh, swimmer: key} for an individual swim, or {event_no, seed, team, relay} for a relay."""
    d = _dir(mid)
    meta = _meta(d)
    files = _hy3s(d)
    parsed = [(f, f.read_bytes()) for f in files]
    ps = [(f, data, parse_hy3(data, f.name)) for f, data in parsed]
    st = _state(d)
    ev = str(body.get("event_no", "")).strip()
    seed = _parse_time(body.get("seed"))
    relay = not body.get("swimmer")
    # template: an existing entry line for this event (same file first) so the event fields match exactly
    cands = []
    for f, data, p in ps:
        raw = data.splitlines()
        for e in p["entries"]:
            if e["event_no"] == ev and (e["kind"] == "relay") == relay:
                cands.append((f.name, raw[e["lines"][0]].decode("latin-1"), e))
    if not cands:
        raise HTTPException(400, f"No team has entered event {ev}, so I don't know its details")
    if relay:
        team = body.get("team", "")
        if team not in st["teams"]:
            raise HTTPException(400, "Unknown team")
        fname = st["teams"][team].get("source") or cands[0][0]
        taken = {e.get("relay") for e in st["entries"] if e["team"] == team and e["event_no"] == ev and e["kind"] == "relay" and not e["removed"]}
        letter = (body.get("relay") or next((c for c in "ABCDEFGH" if c not in taken), "")).upper()[:1]
        if not letter or letter in taken:
            raise HTTPException(400, f"{team} already has relay {letter or 'A-H'} in event {ev}")
        tpl = next((c for c in cands if c[0] == fname), cands[0])[1]
        line = _put(_put(tpl, 3, team.ljust(5)[:5]), 8, letter)
        lines_ = [line, _hline("F3")]
        rec = {"kind": "relay", "team": team, "mid": "", "label": f"{team} {letter}"}
    else:
        key = body["swimmer"]
        s = st["swimmers"].get(key)
        if not s:
            raise HTTPException(400, "Unknown swimmer")
        if any(e["event_no"] == ev and key in e["swimmers"] and e["kind"] == "ind" and not e["removed"] for e in st["entries"]):
            raise HTTPException(400, f"{s['first']} {s['last']} is already in event {ev}")
        evg = cands[0][2]["gender"]
        if evg in "FMWB" and s["gender"] and {"W": "F", "B": "M"}.get(evg, evg) != s["gender"]:
            raise HTTPException(400, f"Event {ev} is {cands[0][2]['event']}")
        fname = key.split("|")[0] if "|" in key else cands[0][0]
        tpl = next((c for c in cands if c[0] == fname), cands[0])[1]
        line = _put(tpl, 3, s["gender"][:1] or tpl[2])
        line = _put(line, 4, s["meet_id"].rjust(5)[:5])
        line = _put(line, 9, s["last"][:5].ljust(5))
        line = _put(line, 84, "X" if body.get("exh") else " ")
        lines_ = [line]
        team = s["team"]
        rec = {"kind": "ind", "team": team, "mid": s["meet_id"], "label": f"{s['first']} {s['last']}"}
    for i, l in enumerate(lines_[:1]):
        l = _put(l, 43, f"{seed:8.2f}")
        l = _put(l, 52, f"{seed:8.2f}")
        lines_[0] = _hline(l)
    n = max([int(a["id"].split("-")[1]) for a in meta.get("added", [])] + [0]) + 1
    meta.setdefault("added", []).append({"id": f"add-{n}", "file": fname, "lines": lines_, "event_no": ev,
                                         "when": time.strftime("%Y-%m-%d %H:%M"), **rec})
    _save(d, meta)
    return _state(d)


@app.delete("/api/meets/{mid}/entries/{aid}")
def delete_added(mid: str, aid: str):
    d = _dir(mid)
    meta = _meta(d)
    meta["added"] = [a for a in meta.get("added", []) if a["id"] != aid]
    meta["removed"] = [r for r in meta.get("removed", []) if r != aid]
    _save(d, meta)
    return _state(d)


def _zip_one(name: str, content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, content)
    return buf.getvalue()


@app.get("/api/meets/{mid}/download/{name}")
def download_one(mid: str, name: str):
    d = _dir(mid)
    f = d / "files" / Path(name).name
    if not f.exists():
        raise HTTPException(404)
    content = _clean_file(d, f, set(_meta(d).get("removed", [])))
    zname = f.stem + " (checked).zip"
    return Response(_zip_one(f.name, content), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{zname}"'})


@app.get("/api/meets/{mid}/download-all")
def download_all(mid: str):
    d = _dir(mid)
    meta = _meta(d)
    removed = set(meta.get("removed", []))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for f in _hy3s(d):
            z.writestr(f.stem + " (checked).zip", _zip_one(f.name, _clean_file(d, f, removed)))
    safe = re.sub(r"[^A-Za-z0-9 _-]", "", meta["name"]) or "meet"
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{safe} - MM entry files.zip"'})


# ---- Meet Manager database (restore-ready backup) -----------------------------
import shutil
import subprocess
import tempfile
from datetime import datetime
import meetdb

MMDB = Path(os.environ.get("MMDB_DIR", "/opt/mmdb"))
HOSTS_DIR = DATA_ROOT / "hosts"
HOSTS_DIR.mkdir(parents=True, exist_ok=True)
HOSTS_FILE = DATA_ROOT / "hosts.json"
DEFAULT_HOSTS = [
    {"id": "THS", "name": "Tooele High School", "short": "Tooele", "team_codes": ["TOOEL", "TOOE"], "team_tags": [3]},
    {"id": "SHS", "name": "Stansbury High School", "short": "Stansbury", "team_codes": ["SHS", "STAN", "STANS"], "team_tags": []},
    {"id": "GHS", "name": "Grantsville High School", "short": "Grantsville", "team_codes": ["GHS", "GRANT"], "team_tags": []},
    {"id": "DPHS", "name": "Deseret Peak High School", "short": "Deseret Peak", "team_codes": ["DPHS", "DPEAK", "DP", "DESE"], "team_tags": []},
]


# Team codes that belong to another school in the state Team Manager list
# (utahswimcoach.com): THS is Timpanogos, GRAN is Granger.
_NOT_OURS = {"THS": {"THS"}, "GHS": {"GRAN"}}


def _hosts() -> list[dict]:
    if not HOSTS_FILE.exists():
        HOSTS_FILE.write_text(json.dumps(DEFAULT_HOSTS, indent=1))
    hs = json.loads(HOSTS_FILE.read_text())
    changed = False
    for h in hs:
        bad = _NOT_OURS.get(h.get("id"), set())
        codes = [c for c in h.get("team_codes", []) if c.upper() not in bad]
        if codes != h.get("team_codes", []):
            h["team_codes"] = codes
            changed = True
    if changed:
        HOSTS_FILE.write_text(json.dumps(hs, indent=1))
    return hs


def _host(hid: str) -> dict:
    h = next((h for h in _hosts() if h["id"] == hid), None)
    if not h:
        raise HTTPException(404, "unknown school")
    return h


def _save_host(h: dict):
    hs = [h if x["id"] == h["id"] else x for x in _hosts()]
    HOSTS_FILE.write_text(json.dumps(hs, indent=1))


def _mpath(hid: str) -> Path:
    d = HOSTS_DIR / hid
    d.mkdir(parents=True, exist_ok=True)
    return d / "master.zip"


# one-time migration: the single template from before becomes Tooele's master
_old = DATA_ROOT / "template" / "backup.zip"
if _old.exists() and not _mpath("THS").exists():
    shutil.copy(_old, _mpath("THS"))


def _unpack(z: Path):
    """(mdb_name, mdb_bytes, hybackup_text) of a Meet Manager backup zip."""
    with zipfile.ZipFile(z) as zf:
        mdb = next((n for n in zf.namelist() if n.lower().endswith(".mdb")), None)
        hyb = next((n for n in zf.namelist() if n.lower() == "hybackup.txt"), None)
        if not mdb:
            raise HTTPException(400, "That backup has no Meet Manager database (.mdb) inside")
        return mdb, zf.read(mdb), (zf.read(hyb).decode("latin-1") if hyb else "")


def _java(*args, timeout=120) -> str:
    """Meet Manager database tool: Builder.java on the server, the Python port (mdbjet) on Windows."""
    if meetdb.JET:
        import mdbjet
        try:
            if args[0] == "--read-master":
                return json.dumps(mdbjet.read_master(args[1]))
            if args[0] == "--write-master":
                return json.dumps(mdbjet.write_master(args[1], args[2]))
            return json.dumps(mdbjet.build(args[0], args[1], args[2]))
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(500, f"Meet Manager database tool failed: {type(e).__name__}: {e}")
    r = subprocess.run(["java", "-cp", f"{MMDB}/lib/*:{MMDB}", "Builder", *map(str, args)],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        lines = [l for l in r.stderr.strip().splitlines() if "WARN" not in l]
        raise HTTPException(500, "Meet Manager database tool failed: " + (lines[0] if lines else "?"))
    return r.stdout.strip().splitlines()[-1]


def _hybackup(tpl_text: str, mdb_name: str, size: int) -> str:
    t = (tpl_text.rstrip("\r\n") or "WIN-MM  8.0".ljust(28)).ljust(340)
    old_path = t[100:200].strip()
    folder = old_path.rsplit("\\", 1)[0] if "\\" in old_path else "C:\\Hy-Sport\\SwMM8"
    now = datetime.now()
    t = (t[:78] + now.strftime("%m/%d/%Y") + now.strftime("%I:%M:%S %p").ljust(12)
         + f"{folder}\\{mdb_name}".ljust(100)[:100] + str(size).ljust(140))
    return t[:340] + "\r\n"


def _pack(mdb_name: str, mdb: bytes, hyb: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("hybackup.txt", _hybackup(hyb, mdb_name, len(mdb)))
        z.writestr(mdb_name, mdb)
    return buf.getvalue()


def _stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9@&_ -]", "", name).strip().replace(" ", "")[:40] or "Meet"


def _read_master(hid: str) -> dict:
    z = _mpath(hid)
    if not z.exists():
        return {"loaded": False}
    name, data, hyb = _unpack(z)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "m.mdb"
        p.write_bytes(data)
        info = json.loads(_java("--read-master", p))
    for r in info["records"]:
        r["time"] = round(r["time"], 2)
    meta = json.loads((z.parent / "info.json").read_text()) if (z.parent / "info.json").exists() else {}
    return {"loaded": True, "mdb": name, "version": hyb[8:18].strip(), "licensee": hyb[28:78].strip(),
            "file": meta.get("file", f"Swmm8Bkup{Path(name).stem}-01.zip"), "updated": meta.get("updated", ""), **info}


def _write_master(hid: str, changes: dict, src: Path | None = None, note: str = "") -> dict:
    """Apply changes to a school's master (or to src, then store it as the master)."""
    z = src or _mpath(hid)
    name, data, hyb = _unpack(z)
    with tempfile.TemporaryDirectory() as tmp:
        p, c = Path(tmp) / "m.mdb", Path(tmp) / "c.json"
        p.write_bytes(data)
        c.write_text(json.dumps(changes))
        _java("--write-master", p, c)
        newname = name
        if changes.get("meet", {}).get("Meet_name1"):
            newname = _stem(changes["meet"]["Meet_name1"]) + ".mdb"
        packed = _pack(newname, p.read_bytes(), hyb)
    mp = _mpath(hid)
    if mp.exists():   # keep the previous version, just in case
        hist = mp.parent / "history"
        hist.mkdir(exist_ok=True)
        shutil.copy(mp, hist / f"master-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    mp.write_bytes(packed)
    (mp.parent / "info.json").write_text(json.dumps({"file": f"Swmm8Bkup{Path(newname).stem}-01.zip",
                                                     "updated": time.strftime("%Y-%m-%d %H:%M") + (f" ({note})" if note else "")}))
    return _read_master(hid)


@app.get("/api/hosts")
def list_hosts():
    out = []
    for h in _hosts():
        z = _mpath(h["id"])
        meta = json.loads((z.parent / "info.json").read_text()) if (z.parent / "info.json").exists() else {}
        out.append({**h, "has_master": z.exists(), "master_updated": meta.get("updated", "")})
    return out


@app.put("/api/hosts/{hid}")
def update_host(hid: str, body: dict):
    h = _host(hid)
    for k in ("name", "short"):
        if k in body:
            h[k] = str(body[k]).strip()
    if "team_codes" in body:
        h["team_codes"] = [c.strip().upper() for c in body["team_codes"] if c.strip()]
    if "team_tags" in body:
        h["team_tags"] = [int(x) for x in body["team_tags"]]
    _save_host(h)
    return h


@app.get("/api/hosts/{hid}/master")
def get_master(hid: str):
    return {"host": _host(hid), **_read_master(hid)}


@app.put("/api/hosts/{hid}/master")
def put_master(hid: str, body: dict):
    _host(hid)
    if not _mpath(hid).exists():
        raise HTTPException(400, "This school has no master yet")
    m = _write_master(hid, body, note="edited")
    return {"host": _host(hid), **m}


@app.post("/api/hosts/{hid}/master")
async def upload_master(hid: str, file: UploadFile = File(...), clean: str = "1"):
    """Upload a Meet Manager backup as this school's master. clean=1 strips teams/athletes/entries."""
    h = _host(hid)
    data = await file.read()
    try:
        zipfile.ZipFile(io.BytesIO(data)).testzip()
    except zipfile.BadZipFile:
        raise HTTPException(400, "Upload the Meet Manager backup .zip (File > Backup in Meet Manager)")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "up.zip"
        src.write_bytes(data)
        _unpack(src)
        changes = {"clear_people": clean == "1"}
        if clean == "1":
            changes["meet"] = {"Meet_name1": f"{h['short']} HS Home Meet - MASTER"}
        m = _write_master(hid, changes, src=src, note=f"uploaded {file.filename}")
    return {"host": h, **m}


@app.post("/api/hosts/{hid}/master/clone")
def clone_master(hid: str, body: dict):
    """Start a school's master from another school's: same events/scoring/settings, its own (empty) records."""
    h, src = _host(hid), _host(body.get("from", "THS"))
    if not _mpath(src["id"]).exists():
        raise HTTPException(400, f"{src['name']} has no master to copy")
    changes = {"clear_people": True,
               "meet": {"Meet_name1": f"{h['short']} HS Home Meet - MASTER", "Meet_location": body.get("location", ""),
                        "Meet_addr1": "", "Meet_city": body.get("city", ""), "Meet_zip": ""},
               "tags": [{"tag_ptr": 1, "order": 1, "name": f"{h['id']} Record"[:12], "flag": "$"},
                        {"tag_ptr": 2, "order": 2, "name": "Pool Record", "flag": "@"}],
               "records": []}
    m = _write_master(hid, changes, src=_mpath(src["id"]), note=f"copied from {src['short']}")
    h["team_tags"] = [1]
    _save_host(h)
    return {"host": h, **m}


@app.get("/api/hosts/{hid}/master/download")
def download_master(hid: str):
    z = _mpath(hid)
    if not z.exists():
        raise HTTPException(404, "no master")
    name, _, _ = _unpack(z)
    return Response(z.read_bytes(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="Swmm8Bkup{Path(name).stem}-01.zip"'})


def _program_records(d: Path) -> list:
    """Records for the meet program: the meet database's own records if it has any, else the host
    school's master (its school record and the pool record, e.g. "GHS Record" and "PAC Record").
    -> [{name, order, gender, dist, stroke, indrel, time, holder, year, team, relay_names}]"""
    out = []
    try:
        t = meetdb.read(_dbfile(d), ["Records", "RecordTags"])
        tags = {r["tag_ptr"]: r for r in t.get("RecordTags", {}).get("rows", [])}
        for r in t.get("Records", {}).get("rows", []):
            tg = tags.get(r.get("tag_ptr")) or {}
            tm = r.get("Record_Time") or r.get("Record_time") or 0
            if not tm:
                continue
            if (r.get("Record_course") or "Y").strip() not in ("Y", ""):
                continue                      # short course yards only (our pool)
            relay = (r.get("tag_indrel") or "I").strip() == "R"
            out.append({"tag_ptr": r.get("tag_ptr"), "name": (tg.get("tag_name") or "").strip(), "order": tg.get("tag_order") or 99,
                        "gender": (r.get("tag_gender") or "").strip(), "dist": r.get("tag_dist"),
                        "stroke": (r.get("tag_stroke") or "").strip(), "indrel": "R" if relay else "I",
                        "time": tm, "holder": "" if relay else (r.get("Record_Holder") or "").strip(),
                        "year": r.get("Record_year") or "", "team": (r.get("Record_Holder") or "").strip() if relay else "",
                        "relay_names": (r.get("Relay_Names") or "").strip()})
    except Exception as x:
        print("meet program records (database):", x)
    if out:
        return _team_rec_names(d, out, "name")
    info = _read_master(_meta(d).get("host", "THS"))
    tags = {t["tag_ptr"]: t for t in info.get("tags") or []}
    for r in info.get("records") or []:
        tg = tags.get(r.get("tag_ptr")) or {}
        out.append({**r, "name": tg.get("name", ""), "order": tg.get("order") or 99})
    return _team_rec_names(d, out, "name")


def _team_rec_names(d: Path, recs: list, key: str) -> list:
    """A school's own records (its team tags, e.g. "Varsity Rec") say whose they are: "Tooele Varsity Rec"."""
    host = next((h for h in _hosts() if h["id"] == _meta(d).get("host", "THS")), None) or {}
    who = (host.get("short") or host.get("name") or "").strip()
    tags = set(host.get("team_tags") or [])
    for r in recs:
        if who and r.get("tag_ptr") in tags and who.lower() not in (r.get(key) or "").lower():
            r[key] = f"{who} {r.get(key) or 'Record'}"
    return recs


def _records_broken(d: Path, m: dict, scored_only: bool = True) -> list:
    """Swims that beat (or tie) a record on the meet's record list - Meet Manager flags these as they happen.
    Team records (e.g. "Varsity Rec") only count for their team; a tag can leave out exhibition swims.
    -> [{key, event, no, label, tag, flag, old, old_who, old_year, time, who, team, tie}]"""
    recs = []
    try:
        t = meetdb.read(_dbfile(d), ["Records", "RecordTags"])
        tags = {r["tag_ptr"]: r for r in t.get("RecordTags", {}).get("rows", [])}
        for r in t.get("Records", {}).get("rows", []):
            tg = tags.get(r.get("tag_ptr")) or {}
            tm = r.get("Record_Time") or r.get("Record_time") or 0
            if not tm or (r.get("Record_course") or "Y").strip() not in ("Y", ""):
                continue
            relay = (r.get("tag_indrel") or "I").strip() == "R"
            recs.append({"tag_ptr": r.get("tag_ptr"), "tag": (tg.get("tag_name") or "Record").strip(), "flag": (tg.get("tag_flag") or "").strip(),
                         "order": tg.get("tag_order") or 99, "team_no": tg.get("team_no") or 0,
                         "exh": tg.get("allow_exh") is not False, "gender": (r.get("tag_gender") or "").strip(),
                         "dist": r.get("tag_dist"), "stroke": (r.get("tag_stroke") or "").strip(), "indrel": "R" if relay else "I",
                         "time": round(tm, 2), "who": ((r.get("Relay_Names") or "").strip() or (r.get("Record_Holder") or "").strip()),
                         "year": r.get("Record_year") or ""})
    except Exception as x:
        print("records broken:", x)
    if not recs:                      # no records in the database: the host school's list (its team tags count for it only)
        meta = _meta(d)
        host = next((h for h in _hosts() if h["id"] == meta.get("host", "THS")), None) or {}
        codes = {c.upper() for c in host.get("team_codes") or []}
        host_nos = [no for no, tm in m["teams"].items() if (tm.get("abbr") or "").upper() in codes]
        team_tags = set(host.get("team_tags") or [])
        for r in _program_records(d):
            recs.append({**r, "tag": r.get("name") or "Record", "flag": "", "exh": True, "who": r.get("holder") or r.get("relay_names") or "",
                         "team_no": (host_nos[0] if len(host_nos) == 1 else -1) if r.get("tag_ptr") in team_tags else 0})
    meta_ = _meta(d)                  # a host school's own records (team tags) count only for that school's swimmers -
    host_ = next((h for h in _hosts() if h["id"] == meta_.get("host", "THS")), None) or {}   # the team number in the
    codes_ = {c.upper() for c in host_.get("team_codes") or []}                                # database file can point
    nos_ = [no for no, tm in m["teams"].items() if (tm.get("abbr") or "").upper() in codes_]   # at another team
    for r in recs:
        if r.get("tag_ptr") in set(host_.get("team_tags") or []):
            r["team_no"] = nos_[0] if len(nos_) == 1 else -1
    sexof = lambda g: {"G": "F", "W": "F", "B": "M"}.get((g or "").upper()[:1], (g or "").upper()[:1])
    out = []
    for v in m["events"]:
        mine = [r for r in recs if sexof(r["gender"]) == sexof(v.get("gender")) and int(r["dist"] or 0) == int(v["dist"] or 0)
                and r["stroke"] == v["stroke"] and r["indrel"] == (v.get("ind_rel") or "I")]
        if not mine:
            continue
        ents = [e for e in m["entries"] if e["event"] == v["ptr"] and not e["scr"] and e["time"] and not (e["stat"] or "").strip()]
        for r in mine:
            ok = [e for e in ents if (r["exh"] or not e["exh"]) and (not r["team_no"] or e["team"] == r["team_no"])]
            if not ok:
                continue
            best = min(ok, key=lambda e: e["time"])
            if best["time"] > r["time"] + 1e-6:
                continue
            tm_ = m["teams"].get(best["team"], {})
            if best["kind"] == "I":
                a = m["athletes"].get(best.get("ath"), {})
                e_name = f"{a.get('first', '')} {a.get('last', '')}".strip()
                holder, rnames = e_name, ""
            else:
                e_name = f"{tm_.get('abbr', '')} {best.get('ltr') or ''}".strip()
                holder = tm_.get("name") or tm_.get("abbr") or ""
                legs = [m["athletes"].get(x) for x in (best.get("legs") or []) if x]
                rnames = ", ".join(f"{(l.get('first') or '')[:1]}.{l.get('last') or ''}" for l in legs if l)
            out.append({"key": best["key"], "event": v["ptr"], "no": v["no"], "label": v["label"], "tag": r["tag"], "flag": r["flag"],
                        "order": r.get("order") or 99, "old": r["time"], "old_who": r.get("who") or "", "old_year": r.get("year") or "",
                        "time": best["time"], "who": e_name, "team": m["teams"].get(best["team"], {}).get("abbr", ""),
                        "tie": abs(best["time"] - r["time"]) < 1e-6,
                        "tag_ptr": r.get("tag_ptr"), "rec": {"gender": r["gender"], "indrel": r["indrel"], "dist": int(r["dist"] or 0),
                                                            "stroke": r["stroke"], "holder": holder[:30], "relay_names": rnames[:50],
                                                            "school": "" if best["kind"] != "I" else (tm_.get("short") or tm_.get("name") or tm_.get("abbr") or "")[:16]}})
    _team_rec_names(d, out, "tag")
    saved = {(x["key"], x["tag_ptr"]): x for x in _meta(d).get("records_saved") or []}
    for o in out:
        o["saved"] = bool(saved.get((o["key"], o["tag_ptr"])))
    # only once the event is scored (and unchanged since): a wrong time (an early pad) mustn't show as a record
    if not scored_only:
        return sorted(out, key=lambda x: (x["no"], x["order"]))
    try:
        sigs = (_dbinfo(d).get("scoring") or {}).get("sigs") or {}
        ok = {v["ptr"] for v in m["events"] if sigs.get(str(v["ptr"])) and sigs.get(str(v["ptr"])) == meetdb.event_sig(m, v["ptr"])}
        out = [x for x in out if x["event"] in ok]
    except Exception as x:
        print("records scored check:", x)
    return sorted(out, key=lambda x: (x["no"], x["order"]))


def _is_test(meta: dict) -> bool:
    """A test meet: its records aren't saved to the schools' record lists. Set in Set up meet; a meet named
    "Test..." is one until that box is unchecked."""
    if "test" in meta:
        return bool(meta["test"])
    return bool(re.search(r"\btest\b", meta.get("name") or "", re.I))


def _rec_match(a: dict, b: dict) -> bool:
    sx = lambda g: {"G": "F", "W": "F", "B": "M"}.get((g or "").upper()[:1], (g or "").upper()[:1])
    return (sx(a["gender"]) == sx(b["gender"]) and (a["indrel"] or "I") == (b["indrel"] or "I")
            and int(a["dist"] or 0) == int(b["dist"] or 0) and (a["stroke"] or "") == (b["stroke"] or ""))


@app.post("/api/meets/{mid}/records/save")
def records_save(mid: str, body: dict):
    """Put a record broken in this meet into the host school's record list (its master meet file). A record kept
    by more than one school under the same name (the pool record, e.g. "PAC Record") is updated in each of them."""
    import datetime as _dt
    d = _dir(mid)
    meta = _meta(d)
    if _is_test(meta):
        raise HTTPException(400, "This is a test meet - its records aren't saved. Uncheck Test meet in Set up meet first.")
    m = meetdb.load(_dbfile(d))
    r = next((x for x in _records_broken(d, m) if x["key"] == body.get("key") and x["tag_ptr"] == body.get("tag_ptr")), None)
    if not r:
        raise HTTPException(404, "That record isn't broken in this meet any more")
    hid = meta.get("host", "THS")
    host = _host(hid)
    targets = [(hid, r["tag_ptr"])]
    if r["tag_ptr"] not in (host.get("team_tags") or []):          # a school's own record stays with that school
        for h in _hosts():
            if h["id"] == hid or not _mpath(h["id"]).exists():
                continue
            t = next((t for t in _read_master(h["id"]).get("tags") or [] if (t.get("name") or "").strip().lower() == r["tag"].lower()
                      and t["tag_ptr"] not in (h.get("team_tags") or [])), None)
            if t:
                targets.append((h["id"], t["tag_ptr"]))
    try:
        day = _dt.date.fromisoformat(m["meet"].get("start") or "")
    except ValueError:
        day = _dt.date.today()
    rec = {k: v for k, v in r["rec"].items() if k != "school"}
    new = {**rec, "team": "", "time": round(r["time"], 2), "year": day.year, "month": day.month, "day": day.day, "course": "Y"}
    undo, names = [], []
    for h_id, ptr in targets:
        info = _read_master(h_id)
        if not info.get("loaded"):
            continue
        recs = [dict(x) for x in info.get("records") or []]
        old = next((x for x in recs if x["tag_ptr"] == ptr and _rec_match(x, new)), None)
        if old and old["time"] and old["time"] < new["time"] - 1e-6:
            continue                                                 # that list already has a faster time
        if old:
            recs.remove(old)
        team_tag = ptr in (_host(h_id).get("team_tags") or [])       # the school's own record: no school name needed
        recs.append({**new, "tag_ptr": ptr, "team": "" if team_tag else r["rec"].get("school", "")})
        _write_master(h_id, {"records": recs}, note=f"{r['tag']} from {meta['name']}")
        undo.append({"host": h_id, "tag_ptr": ptr, "prev": old})
        names.append(_host(h_id).get("short") or h_id)
    if not undo:
        raise HTTPException(400, "Every record list already has this time or a faster one")
    meta.setdefault("records_saved", []).append({"key": r["key"], "tag_ptr": r["tag_ptr"], "tag": r["tag"], "time": new["time"],
                                                 "when": time.strftime("%Y-%m-%d %H:%M"), "undo": undo})
    _save(d, meta)
    _dblog(d, f"Saved {r['tag']}: #{r['no']} {r['label']} {r['who']} {new['time']:.2f} to {', '.join(names)} records", kind="change")
    return {"ok": True, "schools": names}


@app.post("/api/meets/{mid}/records/undo")
def records_undo(mid: str, body: dict):
    """Take a saved record back out of the school record lists, putting back what was there before."""
    d = _dir(mid)
    meta = _meta(d)
    saved = meta.get("records_saved") or []
    it = next((x for x in saved if x["key"] == body.get("key") and x["tag_ptr"] == body.get("tag_ptr")), None)
    if not it:
        raise HTTPException(404, "Nothing saved for that record")
    for u in it["undo"]:
        info = _read_master(u["host"])
        if not info.get("loaded"):
            continue
        recs = [dict(x) for x in info.get("records") or []]
        mine = next((x for x in recs if x["tag_ptr"] == u["tag_ptr"] and abs(x["time"] - it["time"]) < 1e-6
                     and (not u["prev"] or _rec_match(x, u["prev"]))), None)
        if not mine:
            continue                                                 # changed since: leave it alone
        recs.remove(mine)
        if u["prev"]:
            recs.append(u["prev"])
        _write_master(u["host"], {"records": recs}, note=f"undid {it['tag']} from {meta['name']}")
    meta["records_saved"] = [x for x in saved if x is not it]
    _save(d, meta)
    _dblog(d, f"Took the saved {it['tag']} ({it['time']:.2f}) back out of the record lists", kind="change")
    return {"ok": True}


def _record_team(st: dict, host: dict, meta: dict) -> str:
    if "record_team" in meta:
        return meta["record_team"]
    racing = st["lanes"]["order"]
    match = [t for t in racing if t.upper() in host["team_codes"]]
    return match[0] if len(match) == 1 else ""   # none/several (e.g. intrasquad): records count for everyone


def _spec(d: Path) -> dict:
    st = _state(d)
    meta = _meta(d)
    host = _host(meta.get("host", "THS"))
    active = [e for e in st["entries"] if not e["removed"]]
    used_teams = {e["team"] for e in active} | {s["team"] for s in st["swimmers"].values()}
    teams = [t for t in st["teams"].values() if t["code"] in used_teams]
    spec_teams = [{"key": t["code"], "abbr": t["code"], "name": t.get("name", ""), "short": t.get("short", ""),
                   "lsc": t.get("lsc", ""), "addr1": t.get("addr1", ""), "addr2": t.get("addr2", ""),
                   "city": t.get("city", ""), "state": t.get("state", ""), "zip": t.get("zip", ""),
                   "country": t.get("country", "USA"), "phone": t.get("phone", ""), "email": t.get("email", "")}
                  for t in teams]
    sw = sorted(st["swimmers"].values(), key=lambda s: (s["team"], s["last"], s["first"]))
    athletes = [{"key": s["key"], "team": s["team"], "last": s["last"], "first": s["first"],
                 "initial": s.get("initial", ""), "pref": s.get("pref", ""), "sex": s["gender"],
                 "class": s.get("class", ""), "age": s.get("age") or 0, "dob": s.get("dob", ""),
                 "reg": s.get("reg", "")} for s in sw]

    def who(e):
        s = st["swimmers"].get(e["swimmers"][0]) if e["swimmers"] else None
        return f"{s['first']} {s['last']}" if s else e["team"]

    common = lambda e: {"event_no": int(e["event_no"] or 0), "gender": e["gender"], "distance": int(e["distance"] or 0),
                        "stroke": e["stroke"], "seed": e["seed"] or 0, "course": e.get("course", "Y"),
                        "conv_seed": e.get("conv_seed") or 0, "conv_course": e.get("conv_course", "Y"),
                        "label": e["event"]}
    cl = {**st.get("seed_lanes", {}), **st["combo_lanes"]}
    pos = lambda e: ({"heat": cl[e["id"]][0], "lane": cl[e["id"]][1]} if e["id"] in cl else {})
    entries = [{**common(e), **pos(e), "athlete": e["swimmers"][0], "exh": e["exhibition"], "who": who(e)}
               for e in active if e["kind"] == "ind"]
    relays = [{**common(e), **pos(e), "team": e["team"], "letter": e.get("relay", "A"),
               "legs": {str(k): v for k, v in e["legs"].items()}, "exh": bool(e.get("exhibition"))} for e in active if e["kind"] == "relay"]
    notes = {}
    for c in st["combos"]:
        if c["selected"] and c["fits"]:
            for mine, other in ((c["girls_event"], c["boys_event"]), (c["boys_event"], c["girls_event"])):
                notes[mine] = f"Swims with Ev {other}: G ln {c['girls_lanes']}, B ln {c['boys_lanes']}"[:36]
    pool = POOL_ADDR.get((st.get("location") or "").strip().lower(), {})
    return {"meet": {"name": st["name"], "date": st["date"], "location": st.get("location", ""), **pool},
            "teams": spec_teams, "athletes": athletes, "entries": entries, "relays": relays,
            "scoring_teams": st["lanes"]["order"],
            "lanes": {"count": int(st["lanes"]["count"]), "plan": st["lane_plan"]},
            "team_tags": host.get("team_tags", []), "record_team": _record_team(st, host, meta),
            "event_notes": notes}


def build_mm(d: Path) -> tuple[bytes, str, dict]:
    meta = _meta(d)
    host = _host(meta.get("host", "THS"))
    z = _mpath(host["id"])
    if not z.exists():
        raise HTTPException(400, f"{host['name']} has no master meet file yet - set one up under Schools")
    _, tpl_bytes, hyb = _unpack(z)
    db_stem = _stem(meta["name"])
    mdb_name = f"{db_stem}.mdb"
    with tempfile.TemporaryDirectory() as tmp:
        tp = Path(tmp)
        (tp / "tpl.mdb").write_bytes(tpl_bytes)
        (tp / "spec.json").write_text(json.dumps(_spec(d)))
        report = json.loads(_java(tp / "tpl.mdb", tp / "spec.json", tp / "out.mdb"))
        out = (tp / "out.mdb").read_bytes()
    return _pack(mdb_name, out, hyb), f"Swmm8Bkup{db_stem}-01.zip", {**report, "host": host["short"]}


@app.get("/api/meets/{mid}/mm-report")
def mm_report(mid: str):
    _, name, report = build_mm(_dir(mid))
    return {**report, "file": name}


@app.get("/api/meets/{mid}/mm-backup")
def mm_backup(mid: str):
    d = _dir(mid)
    data, name, report = build_mm(d)
    bk = d / "backups"
    bk.mkdir(exist_ok=True)
    (bk / f"{time.strftime('%Y-%m-%d %H%M')} {name}").write_bytes(data)
    for old in sorted(bk.glob("*.zip"), key=lambda f: f.stat().st_mtime)[:-15]:   # keep the 15 newest
        old.unlink()
    _drive_upload_async(d, name, data)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Build-Report": json.dumps(report)[:4000]})


# ---- Gmail was removed (2026-11-14): MeetDeck no longer reads or drafts mail ----------
def _forget_gmail():
    """Drop any Gmail address / app password an older version saved."""
    try:
        st = _settings()
        if "gmail_user" in st or "gmail_app_password" in st:
            st.pop("gmail_user", None); st.pop("gmail_app_password", None)
            _write_settings(st)
    except Exception:
        pass
    import shutil as _sh2
    _sh2.rmtree(DATA_ROOT / "gmail-cache", ignore_errors=True)


_forget_gmail()


# ---- Google Drive folder: setup, inventory, organize, backups -------------------
import threading

INV_FILE = DATA.parent / "drive-inventory.json"
INV_STATE = {"running": False, "done": 0, "current": "", "error": ""}


def _read_mdb_meet(data: bytes) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "m.mdb"
        p.write_bytes(data)
        info = json.loads(_java("--read-master", p))
    m = info.get("meet", {})
    return {"meet": m.get("Meet_name1"), "start": m.get("Meet_start")}


def _drive_cfg(write=False) -> dict:
    st = _settings()
    if not st.get("drive_folder"):
        raise HTTPException(400, "Set the Google Drive folder on the Setup page first")
    if write and not st.get("drive_url"):
        raise HTTPException(400, "Organizing the folder needs the Drive script (Setup page > Drive write access > advanced)")
    return st


def _drive_can_write(st: dict) -> bool:
    """Backups and scans can be filed into Drive: signed in with Google and a folder picked, or the Apps Script."""
    o = st.get("drive_oauth") or {}
    return bool(o.get("refresh") and o.get("folder")) or bool(st.get("drive_folder") and st.get("drive_url"))


def _drive_upload(st: dict, path: list, name: str, data: bytes, mime: str = "application/zip") -> dict:
    o = st.get("drive_oauth") or {}
    if o.get("refresh") and o.get("folder"):            # signed in with Google: straight to the Drive API
        return drive_oauth.upload(drive_oauth.access_token(o["refresh"]), o["folder"], path, name, data, mime)
    if len(data) > 35_000_000:          # the Drive script takes about 50 MB of request, and a file goes up base64'd (+33%)
        raise RuntimeError(f"{len(data) / 1e6:.0f} MB is too big for the Drive script - sign in with Google on the Setup "
                           "page (Drive write access) and big backups go straight to Drive")
    return drive_mod.upload(st["drive_url"], st["drive_token"], path, name, data, mime)


def _drive_google_pub(st: dict) -> dict:
    o = st.get("drive_oauth") or {}
    return {"available": drive_oauth.configured(), "signed_in": bool(o.get("refresh")), "email": o.get("email", ""),
            "folder": o.get("folder", ""), "folder_name": o.get("folder_name", "")}


# ---- Sign in with Google (device code) + pick the folder ----
G_SIGNIN = {"state": "", "code": "", "url": "", "msg": "", "until": 0.0, "n": 0}


def _g_poll(device_code: str, interval: int, until: float, n: int):
    while time.time() < until and G_SIGNIN["n"] == n:
        time.sleep(interval)
        try:
            r = drive_oauth.poll(device_code)
        except Exception as e:
            G_SIGNIN.update(state="error", msg=str(e))
            return
        if r.get("pending"):
            continue
        if r.get("slow"):
            interval += 5
            continue
        if G_SIGNIN["n"] != n:
            return
        if r.get("denied"):
            G_SIGNIN.update(state="error", msg=r["denied"])
            return
        st = _settings()
        o = {"refresh": r.get("refresh_token", ""), "email": "", "when": time.strftime("%Y-%m-%d %H:%M")}
        try:
            o["email"] = drive_oauth.about(r["access_token"]).get("emailAddress", "")
        except Exception:
            pass
        old = st.get("drive_oauth") or {}
        if old.get("email") and old.get("email") == o["email"]:
            o.update(folder=old.get("folder", ""), folder_name=old.get("folder_name", ""))   # same account: keep its folder
        st["drive_oauth"] = o
        _write_settings(st)
        G_SIGNIN.update(state="done", msg=o["email"])
        return
    if G_SIGNIN["n"] == n:
        G_SIGNIN.update(state="error", msg="The code ran out - start again")


@app.post("/api/drive/google/start")
def drive_google_start():
    try:
        r = drive_oauth.start()
    except drive_oauth.DriveError as e:
        raise HTTPException(400, str(e))
    G_SIGNIN["n"] += 1
    until = time.time() + int(r.get("expires_in", 1800))
    G_SIGNIN.update(state="waiting", code=r["user_code"], url=r.get("verification_url") or "https://www.google.com/device", msg="", until=until)
    threading.Thread(target=_g_poll, args=(r["device_code"], int(r.get("interval", 5)), until, G_SIGNIN["n"]), daemon=True).start()
    return {k: G_SIGNIN[k] for k in ("state", "code", "url", "msg")}


@app.get("/api/drive/google/status")
def drive_google_status():
    return {**{k: G_SIGNIN[k] for k in ("state", "code", "url", "msg")}, **_drive_google_pub(_settings())}


@app.post("/api/drive/google/cancel")
def drive_google_cancel():
    G_SIGNIN["n"] += 1
    G_SIGNIN.update(state="", code="", msg="")
    return {"ok": True}


@app.get("/api/drive/google/picker")
def drive_google_picker():
    """What the page's Google folder picker needs: a short-lived drive.file token, the API key and the app number."""
    o = _settings().get("drive_oauth") or {}
    if not o.get("refresh"):
        raise HTTPException(400, "Sign in with Google first")
    try:
        tok = drive_oauth.access_token(o["refresh"])
    except drive_oauth.DriveError as e:
        raise HTTPException(400, str(e))
    return {"token": tok, "key": drive_oauth.API_KEY, "app": drive_oauth.APP_ID}


@app.post("/api/drive/google/folder")
def drive_google_folder(body: dict):
    st = _settings()
    o = st.get("drive_oauth") or {}
    fid = str(body.get("id") or "").strip()
    if not o.get("refresh") or not re.fullmatch(r"[A-Za-z0-9_-]{10,}", fid):
        raise HTTPException(400, "Sign in with Google and pick a folder")
    try:
        f = drive_oauth.folder_info(drive_oauth.access_token(o["refresh"]), fid)
    except drive_oauth.DriveError as e:
        raise HTTPException(400, str(e))
    if f.get("mimeType") != drive_oauth.FOLDER:
        raise HTTPException(400, "That's a file - pick a folder")
    if not (f.get("capabilities") or {}).get("canAddChildren"):
        raise HTTPException(400, f"Your account can't add files to \"{f.get('name')}\" - pick a folder you own or can edit")
    o.update(folder=fid, folder_name=f.get("name", ""))
    st["drive_oauth"] = o
    if not st.get("drive_folder"):         # nothing saved for reading yet: the same folder
        st["drive_folder"] = fid
    _write_settings(st)
    return _drive_google_pub(st)


@app.post("/api/drive/google/signout")
def drive_google_signout():
    st = _settings()
    o = st.pop("drive_oauth", None) or {}
    if o.get("refresh"):
        drive_oauth.revoke(o["refresh"])
    _write_settings(st)
    return _drive_google_pub(st)


@app.get("/api/drive/script")
def drive_script():
    st = _drive_cfg()
    if not st.get("drive_token"):
        st["drive_token"] = secrets.token_urlsafe(24)
        _write_settings(st)
    return {"script": drive_mod.script_for(st["drive_folder"], st["drive_token"])}


@app.post("/api/drive/test")
def drive_test():
    st = _settings()
    o = st.get("drive_oauth") or {}
    try:
        if o.get("refresh") and o.get("folder"):
            f = drive_oauth.folder_info(drive_oauth.access_token(o["refresh"]), o["folder"])
            return {"ok": True, "name": f.get("name", "")}
        st = _drive_cfg(write=True)
        return drive_mod.bridge(st["drive_url"], st.get("drive_token", ""), "ping")
    except Exception as e:
        raise HTTPException(502, f"Drive script check failed: {e}")


@app.get("/api/drive/folder")
def drive_folder():
    st = _drive_cfg()
    try:
        items = drive_mod.list_folder(st["drive_folder"])
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't open the folder: {e}")
    return {"id": st["drive_folder"], "items": items}


def _run_inventory(root: str):
    INV_STATE.update(running=True, done=0, current="", error="")
    try:
        inv = drive_mod.inventory(root, _read_mdb_meet, lambda n, p: INV_STATE.update(done=n, current=p))
        INV_FILE.write_text(json.dumps({"root": root, "when": time.strftime("%Y-%m-%d %H:%M"), "items": inv}, indent=1))
    except Exception as e:
        INV_STATE["error"] = str(e)
    finally:
        INV_STATE["running"] = False


@app.post("/api/drive/inventory")
def drive_inventory_start():
    st = _drive_cfg()
    if not INV_STATE["running"]:
        threading.Thread(target=_run_inventory, args=(st["drive_folder"],), daemon=True).start()
        INV_STATE["running"] = True
    return INV_STATE


@app.get("/api/drive/plan")
def drive_plan():
    st = _drive_cfg()
    inv = json.loads(INV_FILE.read_text()) if INV_FILE.exists() else None
    if inv and inv.get("root") != st["drive_folder"]:
        inv = None
    return {"scan": INV_STATE, "when": inv and inv["when"], "files": inv and len([i for i in inv["items"] if i["kind"] != "folder"]),
            **(drive_mod.plan(inv["items"]) if inv else {"meets": [], "moves": [], "unsorted": []})}


@app.post("/api/drive/organize")
def drive_organize():
    st = _drive_cfg(write=True)
    p = drive_plan()
    done, failed = [], []
    for mv in p["moves"]:
        try:
            drive_mod.bridge(st["drive_url"], st["drive_token"], "move", id=mv["id"], folder=mv["folder"], path=mv["to"])
            done.append(mv)
        except Exception as e:
            failed.append({**mv, "error": str(e)})
    if done:
        threading.Thread(target=_run_inventory, args=(st["drive_folder"],), daemon=True).start()
        INV_STATE["running"] = True
    return {"moved": len(done), "failed": failed}


def _meet_drive_path(meta: dict) -> list:
    date = meta.get("date") or time.strftime("%Y-%m-%d")
    return [_meet_season(meta), f"{date} {drive_mod.tidy_name(meta['name'])}"]


def _drive_upload_async(d: Path, name: str, data: bytes):
    st = _settings()
    if not _drive_can_write(st):
        return
    meta = _meta(d)
    if meta.get("no_drive"):
        return
    path = _meet_drive_path(meta)
    def go():
        try:
            _drive_upload(st, path, name, data)
            res = {"file": name, "folder": "/".join(path), "when": time.strftime("%Y-%m-%d %H:%M"), "ok": True}
        except Exception as e:
            res = {"file": name, "folder": "/".join(path), "when": time.strftime("%Y-%m-%d %H:%M"), "ok": False, "error": str(e)}
        m = _meta(d)
        m["drive_uploads"] = (m.get("drive_uploads", []) + [res])[-10:]
        _save(d, m)
    threading.Thread(target=go, daemon=True).start()


@app.get("/api/meets/{mid}/drive-files")
def meet_drive_files(mid: str):
    """Entry files in the saved Drive folder, this meet's folder first."""
    d = _dir(mid)
    meta = _meta(d)
    st = _drive_cfg()
    try:
        items = list(drive_mod.walk(st["drive_folder"]))
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't open the Drive folder: {e}")
    want = "/".join(_meet_drive_path(meta))
    key = re.sub(r"[^a-z0-9]", "", meta["name"].lower())
    done = set(meta.get("imported_drive", []))
    out = []
    for it in items:
        if it["kind"] == "folder" or not drive_mod.importable(it):
            continue
        low = it["name"].lower()
        if low.startswith(("swmm8bkup", "meet results", "merge meet results", "hybackup")) or low.endswith(".mdb") or "meetdeck backup" in low:
            continue
        flat = re.sub(r"[^a-z0-9]", "", it["path"].lower())
        it["mine"] = it["path"].lstrip("/").startswith(want) or (len(key) >= 6 and key in flat)
        it["imported"] = it["id"] in done
        out.append(it)
    out.sort(key=lambda i: (not i["mine"], i["path"].lower()))
    return {"meet_folder": want, "files": out}


# ---- the meet's working Meet Manager database (edit, correct, later run the meet) --------
import gzip
import meetdb


@app.on_event("startup")
def _start_mmdb():
    threading.Thread(target=meetdb.start, daemon=True).start()


def _dbdir(d: Path) -> Path:
    p = d / "db"
    p.mkdir(exist_ok=True)
    return p


def _dbfile(d: Path) -> Path:
    return _dbdir(d) / "meet.mdb"


def _dbinfo(d: Path) -> dict:
    f = _dbdir(d) / "info.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _dblog(d: Path, msg: str, kind: str = "change"):
    with open(_dbdir(d) / "log.jsonl", "a") as f:
        f.write(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "msg": msg}) + "\n")


def _snapshot(d: Path, label: str):
    """Keep a compressed copy before every change (undo / history). Newest 60 kept."""
    db = _dbfile(d)
    if not db.exists():
        return
    meetdb.close(db)
    vd = _dbdir(d) / "versions"
    vd.mkdir(exist_ok=True)
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.mdb.gz"
    with gzip.open(vd / name, "wb", compresslevel=5) as g:
        g.write(db.read_bytes())
    (vd / (name + ".txt")).write_text(label)
    for old in sorted(vd.glob("*.mdb.gz"))[:-60]:
        old.unlink()
        old.with_name(old.name + ".txt").unlink(missing_ok=True)


def _install_db(d: Path, mdb_name: str, mdb: bytes, hyb: str, source: str):
    if _dbfile(d).exists():
        _snapshot(d, f"before replacing the database ({source})")
    meetdb.close(_dbfile(d))
    _dbfile(d).write_bytes(mdb)
    (_dbdir(d) / "info.json").write_text(json.dumps({"mdb_name": mdb_name, "hyb": hyb, "source": source,
                                                      "created": time.strftime("%Y-%m-%d %H:%M")}))
    _dblog(d, f"Database loaded: {source}", "load")
    _adopt_scoring(d)


def _adopt_scoring(d: Path):
    """A meet that Meet Manager already scored: mark the races that have points as scored, with the scoring
    method whose points match the file best, so the Scores tab and the Scored badges show right away."""
    info = _dbinfo(d)
    if info.get("scoring") or info.get("adopted"):
        return
    info["adopted"] = True
    try:
        m = meetdb.load(_dbfile(d))
        done = sorted({e["event"] for e in m["entries"] if e["points"] and not e["scr"]})
        if done:
            have = {(meetdb._table(e), repr(sorted(meetdb._match(e).items()))): e["points"] or 0 for e in m["entries"]}
            mm = m["meet"].get("mm_scoring") or {}
            fastest = bool(mm.get("fastest_heat"))
            def limits(k):   # Meet Manager's own "max scorers per team" (0 = no limit) wins over the method's
                c = meetdb.SCORING[k]
                return (mm.get("ind_max", c["ind_max"]), mm.get("rel_max", c["rel_max"])) if mm else (c["ind_max"], c["rel_max"])
            def misses(k):
                ops, scored, _, _ = meetdb.score_events(m, k, *limits(k), set(done), False, fastest)
                bad = sum(1 for o in ops if abs(o["set"]["Ev_score"] - have.get((o["table"], repr(sorted(o["match"].items()))), 0)) > 0.001)
                return bad + 100 * len(set(done) - set(scored))
            default = meetdb.default_scoring(m, _score_kind(d, m))
            method = min(meetdb.SCORING, key=lambda k: (misses(k), k != default))
            cfg = meetdb.SCORING[method]
            im, rm = limits(method)
            summary = {"method": method, "method_name": cfg["name"], "ind_max": im, "rel_max": rm, "fastest": fastest,
                       "events": done, "sigs": {str(p): meetdb.event_sig(m, p) for p in done}, "skipped": [],
                       "when": time.strftime("%Y-%m-%d %H:%M"), "from_file": True}
            summary["host_teams"] = _host_team_nos(d, m)
            summary.update(meetdb.score_totals(m, summary))
            info["scoring"] = summary
            _dblog(d, f"{len(done)} race(s) were already scored in Meet Manager - kept their points", "score")
    except Exception as x:   # never block opening a meet over this
        print("adopt scoring:", x)
    (_dbdir(d) / "info.json").write_text(json.dumps(info))


@app.get("/api/meets/{mid}/db")
def db_get(mid: str):
    d = _dir(mid)
    info = _dbinfo(d)
    if not _dbfile(d).exists():
        try:
            can = bool(_state(d)["entries"])          # team entries are in: the database can be built from them
        except Exception:
            can = False
        return {"exists": False, "meet": _meta(d)["name"], "can_build": can}
    if not info.get("scoring") and not info.get("adopted"):
        _adopt_scoring(d)
        info = _dbinfo(d)
    m = meetdb.load(_dbfile(d))
    logf = _dbdir(d) / "log.jsonl"
    log = [json.loads(l) for l in logf.read_text().splitlines()[-200:]] if logf.exists() else []
    vd = _dbdir(d) / "versions"
    versions = sorted(vd.glob("*.mdb.gz"), reverse=True) if vd.exists() else []
    scoring = info.get("scoring") or {}
    gap = _meta(d).get("session_break")
    gap = gap if isinstance(gap, int) else None
    try:
        import heatsheet
        tl = [{"no": s["no"], "name": s["name"], "day": s["day"], "start": s["start"], "finish": s["finish"], "heats": s["heats"], "clash": s.get("clash")}
              for s in heatsheet.timeline(m, gap)]
    except Exception:
        tl = []
    try:
        rs = _reseed_view(d, m)
    except Exception as x:
        print("reseed view:", x)
        rs = {"events": [], "teams": []}
    try:                                   # teams in meet setup that the database doesn't have (sync can't add teams)
        have = {(t.get("abbr") or "").upper() for t in m["teams"].values()}
        missing = [t for t in _state(d)["lanes"]["order"] if t.upper() not in have]
    except Exception:
        missing = []
    try:
        broken = _records_broken(d, m)
    except Exception as x:
        print("records broken:", x)
        broken = []
    return {"exists": True, "started": _meet_started(m), "records_broken": broken, "test": _is_test(_meta(d)), "missing_teams": missing, "championship": _is_champ(_meta(d), _db_teams(m)), "reseed": rs, "session_break": gap, "timeline": tl, "info": {k: v for k, v in info.items() if k not in ("hyb", "scoring", "scoring_stack")}, "meet_name": _meta(d)["name"],
            "model": meetdb.json_safe(m), "rules": {**DEFAULT_RULES, **_meta(d).get("rules", {})}, "watch_ask": _meta(d).get("watch_ask") or [], "printed_docs": _meta(d).get("printed_docs") or {}, "exc_ack": _meta(d).get("exc_ack") or {}, "locked": _meta(d).get("locked"), "phone_watches": _meta(d).get("phone_watches") or {}, "meetboard_url": (_settings().get("meetboard_url") or "") if _pool(_settings()) else "", "video": (_meta(d).get("video") or {}) if _pool(_settings()) else {}, "time_ok": _meta(d).get("time_ok") or {}, "record_watch": _record_watch(d, m), "problems": meetdb.check(m), "date_gap": _date_gap(d, m), "log": log[::-1],
            "races": meetdb.race_numbers(m, info.get("races")), "race_overrides": info.get("races") or {},
            "scoring": scoring, "event_sigs": {str(v["ptr"]): meetdb.event_sig(m, v["ptr"]) for v in m["events"]},
            "scoring_methods": {k: {"name": c["name"], "ind_max": c["ind_max"], "rel_max": c["rel_max"]} for k, c in meetdb.SCORING.items()},
            "scoring_default": scoring.get("method") or meetdb.default_scoring(m, _score_kind(d, m)),
            "versions": [{"id": v.name, "label": (v.with_name(v.name + ".txt").read_text() if v.with_name(v.name + ".txt").exists() else ""),
                          "when": datetime.strptime(v.name[:15], "%Y%m%d-%H%M%S").strftime("%Y-%m-%d %H:%M:%S")} for v in versions[:30]]}


@app.post("/api/meets/{mid}/db/create")
def db_create(mid: str):
    """Build the database from the checked entries (same file as the step 5 download)."""
    d = _dir(mid)
    data, name, report = build_mm(d)
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "b.zip").write_bytes(data)
        mdb_name, mdb, hyb = _unpack(Path(tmp) / "b.zip")
    _install_db(d, mdb_name, mdb, hyb, "built from the team entries")
    if _meta(d).get("start_time"):
        try:
            _db_start_time(d, _meta(d)["start_time"])
        except HTTPException:
            pass
    import dbsync                      # what the entries looked like when built; later changes get synced in
    info = _dbinfo(d)
    info["entries_base"] = dbsync.baseline(dbsync.entry_sigs(_state(d)))
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    return db_get(mid)


def _import_backup(d: Path, data: bytes, label: str):
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "b.zip").write_bytes(data)
        try:
            mdb_name, mdb, hyb = _unpack(Path(tmp) / "b.zip")
        except zipfile.BadZipFile:
            raise HTTPException(400, "That isn't a Meet Manager backup (.zip)")
    _install_db(d, mdb_name, mdb, hyb, label)


@app.post("/api/open-meet-file")
async def open_meet_file(file: UploadFile = File(...)):
    """Open an existing Meet Manager meet (Swmm8Bkup....zip or .mdb) as a new MeetDeck meet:
    name, date and location come from the file; the database is ready on Run the meet."""
    data = await file.read()
    if data[:2] == b"PK":
        try:
            if bk_mod.MANIFEST in zipfile.ZipFile(io.BytesIO(data)).namelist():      # a MeetDeck backup, not Meet Manager
                return _bk_restore(data, "copy", f"uploaded {file.filename}")
        except zipfile.BadZipFile:
            pass
    return _open_meet(Path(file.filename or "meet").name, data, f"opened {Path(file.filename or 'meet').name}")


@app.get("/api/drive/meet-files")
def drive_meet_files():
    """Meet Manager backups (Swmm8Bkup....zip) and databases (.mdb) anywhere in the Drive folder."""
    st = _drive_cfg()
    try:
        items = [it for it in drive_mod.walk(st["drive_folder"]) if it["kind"] != "folder"
                 and ((it["name"].lower().startswith("swmm8bkup") and it["name"].lower().endswith(".zip")) or it["name"].lower().endswith(".mdb"))]
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't open the Drive folder: {e}")
    opened = {}
    for d in DATA.iterdir():
        if (d / "meta.json").exists():
            m = _meta(d)
            if m.get("drive_file"):
                opened[m["drive_file"]] = {"id": d.name, "name": m.get("name", "")}
    inv = json.loads(INV_FILE.read_text()) if INV_FILE.exists() else {}
    label = {i["id"]: i.get("meet") for i in inv.get("items", []) if i.get("meet")}
    for it in items:
        it["folder"] = it["path"].rsplit("/", 1)[0].lstrip("/") or "(top folder)"
        it["meet"] = label.get(it["id"])
        it["opened"] = opened.get(it["id"])
    items.sort(key=lambda i: (i["folder"].lower(), i["name"].lower()), reverse=True)
    return {"files": items}


@app.post("/api/open-meet-drive")
def open_meet_drive(body: dict):
    try:
        fn, data = drive_mod.fetch("file", body["id"], body.get("name", ""))
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't download it from Drive: {e}")
    r = _open_meet(fn or body.get("name") or "meet", data, f"Google Drive: {fn}")
    d = DATA / r["id"]
    meta = _meta(d)
    meta["drive_file"] = body["id"]
    _save(d, meta)
    return r


def _open_meet(fn: str, data: bytes, source: str) -> dict:
    mid = secrets.token_hex(4)
    d = DATA / mid
    (d / "files").mkdir(parents=True)
    _save(d, {"name": Path(fn).stem, "date": "", "host": "THS", "season": _settings()["season"], "created": time.time(),
              "removed": [], "rules": DEFAULT_RULES, "opened_file": fn})
    try:
        if fn.lower().endswith(".mdb"):
            _install_db(d, fn, data, "", source)
        else:
            _import_backup(d, data, source)
        mm = meetdb.load(_dbfile(d))["meet"]
    except HTTPException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, f"Couldn't open {fn} as a Meet Manager meet: {e}")
    meta = _meta(d)
    meta.update(name=mm.get("name") or meta["name"], date=mm.get("start") or "", location=mm.get("location") or "")
    if meta["date"]:
        meta["season"] = season_of(meta["date"])
    host = next((h["id"] for h in _hosts() for t in meetdb.load(_dbfile(d))["teams"].values()
                 if t["abbr"].upper() in [c.upper() for c in h.get("team_codes", [])]), None)
    if host:
        meta["host"] = host
    _save(d, meta)
    return {"id": mid, "name": meta["name"], "date": meta["date"], "season": meta["season"]}


@app.post("/api/meets/{mid}/db/import")
async def db_import(mid: str, file: UploadFile = File(...)):
    d = _dir(mid)
    data = await file.read()
    if (file.filename or "").lower().endswith(".mdb"):
        _install_db(d, Path(file.filename).name, data, "", f"uploaded {file.filename}")
    else:
        _import_backup(d, data, f"uploaded {file.filename}")
    return db_get(mid)


@app.get("/api/meets/{mid}/db/drive-backups")
def db_drive_backups(mid: str):
    d = _dir(mid)
    st = _drive_cfg()
    want = "/".join(_meet_drive_path(_meta(d)))
    items = [it for it in drive_mod.walk(st["drive_folder"]) if it["kind"] == "file"
             and (it["name"].lower().startswith("swmm8bkup") or it["name"].lower().endswith(".mdb"))]
    for it in items:
        it["mine"] = it["path"].lstrip("/").startswith(want)
    items.sort(key=lambda i: (not i["mine"], i["path"].lower()))
    return {"meet_folder": want, "files": items}


@app.post("/api/meets/{mid}/db/import-drive")
def db_import_drive(mid: str, body: dict):
    d = _dir(mid)
    fn, data = drive_mod.fetch("file", body["id"], body.get("name", ""))
    if fn.lower().endswith(".mdb"):
        _install_db(d, fn, data, "", f"Google Drive: {fn}")
    else:
        _import_backup(d, data, f"Google Drive: {fn}")
    return db_get(mid)


OPS = {"dfs": meetdb.op_dfs, "scratch": meetdb.op_scratch, "scratch_athlete": meetdb.op_scratch_athlete, "move": meetdb.op_move,
       "seed": meetdb.op_seed, "result": meetdb.op_result, "delete": meetdb.op_delete, "add_entry": meetdb.op_add_entry,
       "athlete": meetdb.op_athlete, "add_athlete": meetdb.op_add_athlete, "team": meetdb.op_team, "legs": meetdb.op_legs,
       "heat_results": meetdb.op_heat_results, "watches": meetdb.op_watches, "dq": meetdb.op_dq, "undq": meetdb.op_undq, "meet": meetdb.op_meet,
       "insert_heat": meetdb.op_insert_heat, "close_heats": meetdb.op_close_heats,
       "exh": meetdb.op_exh, "exh_athlete": meetdb.op_exh_athlete,
       "session": meetdb.op_session, "session_event": meetdb.op_session_event, "add_session": meetdb.op_add_session,
       "delete_session": meetdb.op_delete_session}


def _meetinfo(mid: str) -> dict:
    """Set up meet > Meet info & sessions: the meet header and Meet Manager's sessions (which events, which day,
    start times) with the projected timeline."""
    import datetime as _dt
    import heatsheet
    d = _dir(mid)
    if not _dbfile(d).exists():
        return {"has_db": False}
    m = meetdb.load(_dbfile(d))
    gap = _meta(d).get("session_break")
    gap = gap if isinstance(gap, int) else None
    tl = {s["no"]: s for s in heatsheet.timeline(m, gap)}
    evs = {v["ptr"]: v for v in m["events"]}
    days = meetdb._meet_days(m)
    try:
        d0 = _dt.date.fromisoformat(m["meet"]["start"])
        dates = [(d0 + _dt.timedelta(days=i)).isoformat() for i in range(max(days, max([s["day"] for s in m["sessions"]] or [1])))]
    except (ValueError, TypeError):
        dates = []
    sess = []
    for s in m["sessions"]:
        t = tl.get(s["no"]) or {}
        sess.append({"ptr": s["ptr"], "no": s["no"], "name": s["name"], "day": s["day"], "start": s["start"],
                     "shown_start": t.get("start", s["start"]), "finish": t.get("finish"), "clash": t.get("clash"),
                     "heats": t.get("heats", 0), "interval": s["interval"], "back": s["back"],
                     "events": [{"ptr": it["event"], "no": evs[it["event"]]["no"], "label": evs[it["event"]]["label"], "rnd": it["rnd"]}
                                for it in s["items"] if it["event"] in evs]})
    return {"has_db": True, "started": _meet_started(m), "meet": m["meet"], "sessions": sess, "days": days, "dates": dates,
            "session_break": gap, "date_gap": _date_gap(d, m)}


@app.get("/api/meets/{mid}/meetinfo")
def meetinfo_get(mid: str):
    return _meetinfo(mid)


@app.post("/api/meets/{mid}/meetinfo/op")
def meetinfo_op(mid: str, body: dict):
    """A change from Set up meet > Meet info & sessions (meet header or sessions), same rules and undo as Run the meet."""
    if body.get("op") not in ("meet", "session", "session_event", "add_session", "delete_session"):
        raise HTTPException(400, "unknown change")
    db_op(mid, body)
    return _meetinfo(mid)


_DQR = {}


@app.get("/api/dqrules")
def dq_rules():
    """Each DQ code's NFHS rule, with the Rules Book's own wording and printed page, when the Rules Book
    is in this computer's rules library (it isn't shipped with MeetDeck)."""
    import dqrules
    f = rules_mod.rules_book()
    if not f:
        return {"book": None, "codes": {}}
    key = (f.name, f.stat().st_mtime)
    if _DQR.get("key") != key:
        codes = {}
        for code, refs in dqrules.CODE_RULES.items():
            out = []
            for ref, phrase in refs:
                r = rules_mod.rule_text(ref, phrase)
                if r:
                    out.append(r)
            codes[code] = {"rules": out, "note": dqrules.NOTES.get(code, "")}
        _DQR.update(key=key, data={"book": f.name, "codes": codes})
    return _DQR["data"]


@app.get("/api/dqcodes")
def dq_codes():
    import dqcodes
    return {"groups": dqcodes.GROUPS, "codes": dqcodes.CODES, "no_time": sorted(dqcodes.NO_TIME), "aliases": dqcodes.ALIASES}


def _jet3(db: Path) -> bool:
    """Access 97 (Jet 3) file: Jackcess on the server can read it but not write it."""
    try:
        with open(db, "rb") as f:
            return f.read(0x15)[0x14] == 0
    except Exception:
        return False


# ---- last-minute changes: re-seeding and each team's "done" -----------------------------------------
CHAMP_TEAMS = 4       # 4+ teams: championship scoring by default (championship rules stay optional)


def _n_teams(meta: dict, n: int) -> int:
    return max(int(n or 0), len(meta.get("expected_teams") or []))


def _is_champ(meta: dict, n_teams: int) -> bool:
    """One switch for championship rules: seeding by time, entry caps and the no-show rule follow it.
    The meet's setting (the checkbox, or picking championship scoring in a 2-3 team meet), else on for an invitational."""
    if meta.get("championship") is not None:
        return bool(meta["championship"])
    return meta.get("kind") in ("invitational", "championship")


def _db_teams(m: dict) -> int:
    return len({e["team"] for e in m["entries"] if not e["scr"]}) or len(m.get("teams") or {})


def _champ_rules(meta: dict, rules: dict, n_teams: int = 0) -> dict:
    """Championship meet rules (NFHS 3-1-1): 4 entries per team in an individual event, 1 relay per event."""
    if not _is_champ(meta, n_teams):
        return rules
    return {**rules, "championship": True, "team_cap_per_event": rules.get("team_cap_per_event") or 4}


def _score_kind(d: Path, m: dict | None = None) -> str:
    meta = _meta(d)
    n = _db_teams(m) if m else 0
    return "championship" if _is_champ(meta, n) else "dual"


def _team_lanes(meta: dict, order: list):
    """NFHS 5-3 lane assignments for this meet -> (plan or None when seeded by time, why it's seeded)."""
    if _is_champ(meta, len(order)):
        return None, "championship"
    if len(order) > 5 or (len(order) > 2 and not hy3_table(order)):
        return None, "teams"                 # more than five teams (or a count the table seeds) must be seeded
    if len(order) >= 2 and meta.get("lane_mode") == "seed":
        return None, "chosen"                # meet management chose to seed by time instead of team lanes
    return table_plan(order, POOL_LANES, 1), ""


def hy3_table(order):
    return table_plan(order, POOL_LANES, 1)




# Meet Mobile won't take a meet without a postal code (or with an old age-up date), so built meets get the pool's
# address when the master has none.
POOL_ADDR = {"pratt aquatic center": {"addr1": "55 N 200 W", "city": "Tooele", "state": "UT", "zip": "84074"}}


def _host_team_nos(d: Path, m: dict) -> list:
    """The host school's team number(s) in the meet database (for double-dual scoring)."""
    h = next((h for h in _hosts() if h["id"] == _meta(d).get("host", "THS")), None) or {}
    codes = {c.upper() for c in h.get("team_codes") or []}
    return [no for no, t in m["teams"].items() if (t or {}).get("abbr", "").upper() in codes]


def _standard_seed_meet(entries, removed, min_heat, skip):
    """Invitational seeding: every event by seed time only (fastest heat last, fastest in the middle lanes)."""
    import reseed
    by_ev = {}
    for e in entries:
        if e["id"] not in removed and e["id"] not in skip:
            by_ev.setdefault(e["event_no"], []).append(e)
    lanes, info = {}, []
    for evn in sorted(by_ev, key=lambda x: int(x or 0)):
        res = reseed.standard_seed(by_ev[evn], list(range(1, POOL_LANES + 1)), min_heat)
        lanes.update(res)
        counts = {}
        for h, _ in res.values():
            counts[h] = counts.get(h, 0) + 1
        info.append({"event_no": evn, "event": by_ev[evn][0]["event"], "entries": len(by_ev[evn]),
                     "heats": [counts[h] for h in sorted(counts)], "moved": 0})
    return lanes, info


def _expected_split(meta: dict, teams: dict, racing: list):
    """Expected teams (Setup) -> ({expected name: team code} for teams whose entries are in, [names still to come])."""
    alias, waiting = {}, []
    for ex in meta.get("expected_teams") or []:
        x = str(ex).strip()
        if not x:
            continue
        lx = x.lower()
        hit = next((c for c in racing if lx in (c.lower(), (teams.get(c) or {}).get("name", "").lower())
                    or lx in (teams.get(c) or {}).get("name", "").lower()), None)
        if hit:
            alias[x] = hit
        elif x not in waiting:
            waiting.append(x)
    return alias, waiting


def _lane_order(meta: dict, codes: list, alias: dict | None = None) -> list:
    """Teams in lane order: the saved order, else the host team first (home team takes the odd lanes).
    alias: an expected team's name (saved in the order before its entries came in) -> its team code now."""
    saved = [(alias or {}).get(t, t) for t in (meta.get("lanes") or {}).get("order") or []]
    saved = [t for i, t in enumerate(saved) if t not in saved[:i]]
    order = [t for t in saved if t in codes] + [t for t in codes if t not in saved]
    if not saved:
        h = next((h for h in _hosts() if h["id"] == meta.get("host", "THS")), None) or {}
        hc = set(h.get("team_codes") or [])
        hn = [n.lower() for n in (h.get("name"), h.get("short")) if n]
        hc |= {t for t in codes if t.lower() in hn or any(t.lower() in n or n in t.lower() for n in hn)}
        order = [t for t in order if t in hc] + [t for t in order if t not in hc]
    return order


MEET_KINDS = {"dual": "Regular season (dual / double dual)", "invitational": "Invitational (multi-team)"}


def _reseed_ctx(d: Path, m: dict):
    import reseed
    meta = _meta(d)
    m["_exh_last"] = bool(meta.get("seed_exh_last"))        # read by reseed when it orders the swimmers
    codes = [(t or {}).get("abbr") for t in m["teams"].values() if (t or {}).get("abbr")]
    alias, _ = _expected_split(meta, {(t or {}).get("abbr"): {"name": (t or {}).get("name", "")} for t in m["teams"].values()}, codes)
    order = _lane_order(meta, codes, alias)
    if _team_lanes(meta, order)[0] is None:
        order = reseed.Std(order)
    lanes = list(range(1, int(m["meet"].get("lanes") or 8) + 1))
    combined = set(meta.get("combine") or [])
    skip = {v["ptr"] for v in m["events"]
            if f"{'relay' if v.get('ind_rel') == 'R' else 'ind'}-{v.get('dist')}-{v.get('stroke')}" in combined}
    return order, lanes, skip


def _reseed_view(d: Path, m: dict) -> dict:
    import reseed
    info = _dbinfo(d)
    base = info.get("seed_base")
    if base is None:                      # first look: the database as built/imported counts as seeded
        info["seed_base"] = {str(v["ptr"]): reseed.sig(m, v["ptr"]) for v in m["events"]}
        (_dbdir(d) / "info.json").write_text(json.dumps(info))
        base = info["seed_base"]
    order, lanes, skip = _reseed_ctx(d, m)
    try:
        evs = reseed.review(m, base, order, lanes, skip)
    except Exception as x:
        print("reseed review:", x)
        evs = []
    done = _meta(d).get("changes_done") or {}
    teams = [{"code": t.get("abbr", ""), "name": t.get("name", ""), "done": done.get(t.get("abbr", ""), "")}
             for _, t in sorted(m["teams"].items()) if any(e["team"] == _ for e in m["entries"])
             or any((m["athletes"].get(e.get("ath")) or {}).get("team") == _ for e in m["entries"])]
    return {"events": evs, "teams": teams}


@app.post("/api/meets/{mid}/db/reseed")
def db_reseed(mid: str, body: dict):
    """Re-seed the given events (ptrs) - never one that has results."""
    import reseed
    d = _dir(mid)
    db = _dbfile(d)
    m = meetdb.load(db)
    order, lanes, skip = _reseed_ctx(d, m)
    ptrs = [int(p) for p in body.get("ptrs") or []]
    _guard_printed(d, m, ptrs, any(v.get("ind_rel") == "R" for v in m["events"] if v["ptr"] in ptrs))
    all_ops, done, moved = [], [], 0
    for v in m["events"]:
        if v["ptr"] not in ptrs or v["ptr"] in skip or reseed.swum(m, v["ptr"]):
            continue
        o, n = reseed.ops(m, v["ptr"], order, lanes)
        all_ops += o
        moved += n
        done.append(f"#{v['no']}")
    if not done:
        raise HTTPException(400, "Nothing to re-seed (events with results are never re-seeded)")
    msg = f"Re-seeded {', '.join(done)} ({moved} swimmer{'s' if moved != 1 else ''} moved)"
    _snapshot(d, "before: " + msg)
    meetdb.apply(db, all_ops)
    _dblog(d, msg)
    m = meetdb.load(db)
    info = _dbinfo(d)
    base = info.get("seed_base") or {}
    for v in m["events"]:
        if v["ptr"] in ptrs:
            base[str(v["ptr"])] = reseed.sig(m, v["ptr"])
    info["seed_base"] = base
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    return db_get(mid)


@app.post("/api/meets/{mid}/db/apply-seeding")
def db_apply_seeding(mid: str, body: dict):
    """Use the heats and lanes from Setup > Seeding for these events (ptrs; all when left out)."""
    d = _dir(mid)
    if not _state(d).get("preseed"):
        raise HTTPException(400, "The heats aren't seeded yet: open Set up meet > Seeding and click Seed heats")
    if _meet_started(meetdb.load(_dbfile(d))):
        raise HTTPException(409, STARTED_MSG)
    ptrs = body.get("ptrs")
    _guard_printed(d, meetdb.load(_dbfile(d)), [int(x) for x in ptrs] if ptrs else None)
    msg = _push_seeding(d, [int(x) for x in ptrs] if ptrs else None, only_unplaced=False)
    out = db_get(mid)
    out["applied"] = msg or "Already matches Seeding"
    return out


@app.post("/api/meets/{mid}/db/reseed/ok")
def db_reseed_ok(mid: str, body: dict):
    """Leave an event as it is: its current heats count as seeded."""
    import reseed
    d = _dir(mid)
    m = meetdb.load(_dbfile(d))
    info = _dbinfo(d)
    base = info.get("seed_base") or {}
    for p in body.get("ptrs") or []:
        base[str(int(p))] = reseed.sig(m, int(p))
    info["seed_base"] = base
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    return db_get(mid)


@app.post("/api/meets/{mid}/db/changes_done")
def db_changes_done(mid: str, body: dict):
    """A team's coach is done with last-minute changes (or not)."""
    d = _dir(mid)
    meta = _meta(d)
    done = meta.get("changes_done") or {}
    t = str(body.get("team") or "")
    if body.get("done", True):
        done[t] = time.strftime("%H:%M")
    else:
        done.pop(t, None)
    meta["changes_done"] = done
    _save(d, meta)
    return db_get(mid)


@app.get("/api/meets/{mid}/db/watch-sheet")
def db_watch_sheet(mid: str):
    """The last printed Watches needed sheet (entry keys in its order), for typing the watch times back in."""
    d = _dir(mid)
    mt = _meta(d)
    ws, ask = mt.get("watch_sheet") or {}, list(mt.get("watch_ask") or [])
    auto, m = [], None
    try:                                    # record swims always need watch times
        m = meetdb.load(_dbfile(d)) if _dbfile(d).exists() else None
        rec = _record_watch(d, m) if m else []
        if m:                               # and every lane whose pad and button disagree (or has no pad) - by itself
            import heatsheet
            auto = [r["key"] for r in heatsheet.watches_needed(m, float(_settings().get("time_tolerance") or 0.30),
                                                                 ok=set(mt.get("time_ok") or {}))]
    except Exception as x:
        print("watch sheet:", x)
        rec = []
    # a record swim stays on the list only until its watch times are in: entering them is the confirmation, so
    # "Done with this sheet" takes it away for good
    if m:
        has_w = {e["key"] for e in m["entries"] if (e.get("watch") or 0) > 0 or (e.get("watch2") or 0) > 0 or (e.get("watch3") or 0) > 0}
        ask += [k for k in rec if k not in ask and k not in has_w]
    else:
        ask += [k for k in rec if k not in ask]
    keys = ws.get("keys", [])
    keys = keys + [k for k in auto if k not in keys]
    return {"printed": ws.get("printed", "") or ("" if not ask else "-"), "keys": keys + [k for k in ask if k not in keys], "asked": ask, "record": rec}


def _record_watch(d: Path, m: dict) -> list:
    """Swims that would break a record: the timers' watch times are always collected to make sure it's real."""
    try:
        return list(dict.fromkeys(r["key"] for r in _records_broken(d, m, scored_only=False)))
    except Exception as x:
        print("record watch:", x)
        return []


@app.post("/api/meets/{mid}/db/time-ok")
def db_time_ok(mid: str, body: dict):
    """Accept the pad or the backup button for a lane: it becomes the official time, the lane stops being marked
    amber and comes off the Watches needed list. use=None takes the acceptance away."""
    d = _dir(mid)
    key, use = body.get("key"), body.get("use")
    mt = _meta(d)
    ok = dict(mt.get("time_ok") or {})
    if use in ("pad", "backup", "watch"):
        db = _dbfile(d)
        m = meetdb.load(db)
        e = meetdb.find(m, key)
        ops, msg = meetdb.op_watches(m, key, meetdb.fmt_time(e.get("watch")) or "", meetdb.fmt_time(e.get("watch2")) or "",
                                     float(_settings().get("time_tolerance") or 0.30), use=use)
        _snapshot(d, "before: " + msg)
        meetdb.apply(db, ops)
        ok[key] = use
        if use == "watch" and key not in (mt.get("watch_ask") or []):     # on the next Watches needed print
            mt["watch_ask"] = list(mt.get("watch_ask") or []) + [key]
        _dblog(d, f"Using the {'pad' if use == 'pad' else 'backup button' if use == 'backup' else 'timers'}: " + msg.split(": ", 1)[0].replace("Watches for ", "")
                  + " - official " + (msg.split("official ", 1)[1] if "official " in msg else ""))
    else:
        if ok.pop(key, None) == "watch":
            mt["watch_ask"] = [k for k in (mt.get("watch_ask") or []) if k != key]
    mt["time_ok"] = ok
    _save(d, mt)
    _public_auto(mid)
    return db_get(mid)


@app.post("/api/meets/{mid}/db/video")
def db_video(mid: str, body: dict):
    """Video verify: touch times read off the pool camera, per lane - a reference only. They are shown beside the
    other times and never change an official time, a place or a score.
    body: {"entries": {key: {"t": seconds, "conf": "good"|"rough", "note": text}}, "replace": bool, "source": text}"""
    d = _dir(mid)
    mt = _meta(d)
    cur = {} if body.get("replace") else dict(mt.get("video") or {})
    for k, v in (body.get("entries") or {}).items():
        if v is None:
            cur.pop(str(k), None)
            continue
        try:
            t = round(float(v.get("t") or 0), 2)
        except (TypeError, ValueError):
            raise HTTPException(400, f"bad time for {k}")
        cur[str(k)] = {"t": t, "conf": "good" if v.get("conf") == "good" else "rough",
                       "note": str(v.get("note") or "")[:300], "src": str(body.get("source") or "")[:80]}
    mt["video"] = cur
    _save(d, mt)
    return {"ok": True, "lanes": len(cur)}


def _meet_days(m: dict, meta: dict) -> list:
    """The meet's dates (YYYY-MM-DD) from its start to its end, at most 7 days."""
    import datetime as _dt
    mm = m.get("meet") or {}
    first = str(mm.get("start") or meta.get("date") or "")[:10]
    try:
        a = _dt.date.fromisoformat(first)
    except ValueError:
        return [first] if first else []
    try:
        b = _dt.date.fromisoformat(str(mm.get("end") or "")[:10])
    except ValueError:
        b = a
    n = max(0, min((b - a).days, 6))
    return [(a + _dt.timedelta(days=i)).isoformat() for i in range(n + 1)]


@app.post("/api/meets/{mid}/db/video/sync")
def db_video_sync(mid: str):
    """Pull the video times from meet-board for every day of this meet: each lane's detected touch, or the touch marked
    by hand on meet-board's video page (Set touch here) - the hand mark wins. A reference only, like any video time."""
    d = _dir(mid)
    url = _settings().get("meetboard_url")
    if not url or not _dbfile(d).exists():
        return {"changed": 0}
    m = meetdb.load(_dbfile(d))
    clips = []
    try:
        for date in _meet_days(m, _meta(d)):          # every day of the meet, not just the first
            clips += meetboard.video_times(url, date)
    except (OSError, RuntimeError) as e:
        return {"changed": 0, "error": str(getattr(e, "reason", e))}
    evno = {v["ptr"]: v["no"] for v in m["events"]}
    keys = {(evno.get(e["event"]), e.get("heat"), e.get("lane")): e["key"] for e in m["entries"]
            if e.get("heat") and e.get("lane") and not e.get("scr")}
    latest = {}
    for c in clips:                                   # a heat recorded twice: the later recording
        k = (c.get("event"), c.get("heat"))
        if k not in latest or (c.get("rec_start") or 0) > (latest[k].get("rec_start") or 0):
            latest[k] = c
    mt = _meta(d)
    cur = dict(mt.get("video") or {})
    changed = 0
    for (ev, ht), c in latest.items():
        good_start = c.get("start_src") in ("strobe", "set by hand")
        for lane, r in (c.get("lanes") or {}).items():
            key = keys.get((ev, ht, int(lane)))
            if not key:
                continue
            hand = r.get("src") == "mark"
            v = {"t": round(float(r["t"]), 2), "conf": "good" if hand or good_start else "rough",
                 "note": "marked by hand on the video page" if hand else ("" if good_start else "start lined up from the lanes (no strobe flash)"),
                 "src": "meet-board"}
            if cur.get(key) != v:
                cur[key] = v
                changed += 1
    if changed:
        mt = _meta(d)
        mt["video"] = cur
        _save(d, mt)
    return {"changed": changed}


@app.post("/api/meets/{mid}/db/exc-ack")
def db_exc_ack(mid: str, body: dict):
    """Exceptions view: mark a lane's odd-looking times as checked (on) or bring it back (off). sig is the lane's
    times when it was checked - if any of them change later, the lane shows up again."""
    d = _dir(mid)
    mt = _meta(d)
    ack = dict(mt.get("exc_ack") or {})
    key = str(body.get("key") or "")
    if not key:
        raise HTTPException(400, "key missing")
    if body.get("on"):
        ack[key] = str(body.get("sig") or "")
    else:
        ack.pop(key, None)
    mt["exc_ack"] = ack
    _save(d, mt)
    return db_get(mid)


@app.post("/api/meets/{mid}/db/watch-ask")
def db_watch_ask(mid: str, body: dict):
    """Put a lane on (or take it off) the Watches needed list by hand - a time that looks wrong even though
    pad and buttons agree. It's listed until watch times are entered, or the list is taken away."""
    d = _dir(mid)
    mt = _meta(d)
    ask = [k for k in mt.get("watch_ask", []) if k != body.get("key")]
    if body.get("on"):
        ask.append(body.get("key"))
    mt["watch_ask"] = ask
    _save(d, mt)
    return db_watch_sheet(mid)


@app.delete("/api/meets/{mid}/db/watch-sheet")
def db_watch_sheet_clear(mid: str):
    d = _dir(mid)
    mt = _meta(d)
    mt.pop("watch_sheet", None)
    mt.pop("watch_ask", None)
    _save(d, mt)
    return {"printed": "", "keys": []}


def _empty_heats(m) -> dict:
    """{event ptr: set of empty heat numbers below that event's last used heat}"""
    used = {}
    for e in m["entries"]:
        if e["heat"] and not e["scr"]:
            used.setdefault(e["event"], set()).add(e["heat"])
    return {p: set(range(1, max(h) + 1)) - h for p, h in used.items() if set(range(1, max(h) + 1)) - h}


def _close_new_empty_heats(d: Path, db: Path, before):
    """Taking the last swimmer out of a heat removes that heat: later unswum heats move up a number.
    Only heats this change emptied - an empty heat opened on purpose (Add heat) stays."""
    try:
        old = _empty_heats(before)
        m = meetdb.load(db)
        for ptr, gaps in _empty_heats(m).items():
            if not gaps - old.get(ptr, set()):
                continue
            try:
                ops, msg = meetdb.op_close_heats(m, ptr)
            except ValueError:          # a later heat has been swum - leave it
                continue
            if ops:
                meetdb.apply(db, ops)
                _dblog(d, msg)
    except Exception as x:
        print("close empty heats:", x)


@app.post("/api/meets/{mid}/db/op")
def db_op(mid: str, body: dict):
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    fn = OPS.get(body.get("op"))
    if not fn:
        raise HTTPException(400, "unknown change")
    m = meetdb.load(db)
    args = dict(body.get("args", {}))
    if body.get("op") in PRINT_GUARD_OPS:
        _guard_printed(d, m, *_op_scope(m, body.get("op"), args))
    raw = args.pop("raw", None)            # the console's whole reply for a heat, kept beside the meet
    if raw and body.get("op") == "heat_results":    # times straight from the console: never into a scored event
        sig = ((_dbinfo(d).get("scoring") or {}).get("sigs") or {}).get(str(args.get("ptr")))
        if sig:
            raise HTTPException(409, "This event has been scored, so its times aren't taken from the console again "
                                     "(the console's race numbers start over each day). Unscore it first to pull them again.")
    if body.get("op") == "heat_results" and isinstance(raw, dict) and not raw.get("saved"):
        args["console"] = True              # straight from the console: its places count (no place = no pad touch)
    try:
        ops, msg = fn(m, **args)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e).strip("'"))
    if not ops:
        return db_get(mid)
    _snapshot(d, "before: " + msg)
    try:
        meetdb.apply(db, ops)
    except RuntimeError as e:
        if "NonWritable" in str(e) and _jet3(db):
            raise HTTPException(400, "This meet file is in Meet Manager's older Access 97 format, which MeetDeck can only read on the "
                                     "server. Open the meet in the MeetDeck Windows app to change it (or save it in Meet Manager 8 format).")
        raise HTTPException(500, f"Database change failed: {e}")
    _dblog(d, msg)
    if body.get("op") == "heat_results" and meetdb.NOPAD_KEYS:     # pad time not used: on the Watches needed list
        mt = _meta(d)
        mt["watch_ask"] = list(dict.fromkeys(list(mt.get("watch_ask") or []) + list(meetdb.NOPAD_KEYS)))
        _save(d, mt)
    # on Set up meet (renumber), a heat emptied by a change is removed; on Run meet it stays, so heat numbers
    # on sheets already printed still match
    if body.get("renumber") and body.get("op") in ("scratch", "scratch_athlete", "delete", "move", "dfs"):
        _close_new_empty_heats(d, db, m)
    if raw and body.get("op") == "heat_results":
        try:
            cdir = _dbdir(d) / "console"
            cdir.mkdir(exist_ok=True)
            (cdir / f"ev{int(args['ptr'])}-heat{int(args['heat'])}-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(
                json.dumps({"saved": time.strftime("%Y-%m-%d %H:%M:%S"), "applied": args.get("lanes"), "console": raw}, indent=1))
        except Exception as x:
            print("console copy:", x)
    if body.get("op") == "meet":            # keep the meet list (name / date / location) in step with the database
        f = body.get("args", {}).get("fields", {})
        meta = _meta(d)
        for k, mk in (("name", "name"), ("start", "date"), ("location", "location"), ("start_time", "start_time")):
            if k in f and str(f[k]).strip():
                meta[mk] = str(f[k]).strip()
        _save(d, meta)
    return db_get(mid)


@app.post("/api/meets/{mid}/db/race")
def db_race(mid: str, body: dict):
    """Set (or clear) a heat's console race number; later heats count up from it."""
    d = _dir(mid)
    ptr, heat = int(body["ptr"]), int(body["heat"])
    info = _dbinfo(d)
    ov = info.get("races") or {}
    k = f"{ptr}:{heat}"
    r = body.get("race")
    if r in (None, "", 0, "0"):
        ov.pop(k, None)
        msg = "back to automatic"
    else:
        try:
            r = int(r)
        except ValueError:
            raise HTTPException(400, "Race number must be a whole number")
        if not 1 <= r <= 999:
            raise HTTPException(400, "Race number must be 1-999")
        ov[k] = r
        msg = f"set to {r}"
    info["races"] = ov
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    m = meetdb.load(_dbfile(d))
    _dblog(d, f"Race number for {meetdb.ev_label(m, ptr)} heat {heat} {msg}")
    return db_get(mid)


@app.post("/api/meets/{mid}/db/timers")
def db_timers(mid: str, body: dict):
    """How many hand timers work each lane (1 or 2) - shapes the Timers column."""
    d = _dir(mid)
    n = int(body.get("timers") or 1)
    if n not in (1, 2):
        raise HTTPException(400, "Timers must be 1 or 2")
    info = _dbinfo(d)
    info["timers"] = n
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    _dblog(d, f"Timers per lane set to {n}")
    return db_get(mid)


@app.post("/api/meets/{mid}/db/score")
def db_score(mid: str, body: dict):
    """Score one race (body.events = [ptr]) or every finished race (body.all), with the meet's scoring settings.
    Saving new settings rescoring everything already scored, so totals stay consistent."""
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    info = _dbinfo(d)
    prev = info.get("scoring") or {}
    m = meetdb.load(db)
    method = body.get("method") or prev.get("method") or meetdb.default_scoring(m, _score_kind(d, m))
    if method not in meetdb.SCORING:
        raise HTTPException(400, "Unknown scoring method")
    meta = _meta(d)
    if body.get("method") and bool(meta.get("championship")) != (method in meetdb.CHAMP_METHODS) and _n_teams(meta, _db_teams(m)) < CHAMP_TEAMS:
        meta["championship"] = method in meetdb.CHAMP_METHODS      # championship scoring = championship rules (seeding by time, entry caps)
        _save(d, meta)
        _dblog(d, "Championship rules " + ("on" if meta["championship"] else "off") + " to match the scoring")
    cfg = meetdb.SCORING[method]
    ind_max = int(body["ind_max"]) if body.get("ind_max") is not None else prev.get("ind_max", cfg["ind_max"]) if prev.get("method") == method else cfg["ind_max"]
    rel_max = int(body["rel_max"]) if body.get("rel_max") is not None else prev.get("rel_max", cfg["rel_max"]) if prev.get("method") == method else cfg["rel_max"]
    fastest = bool(body["fastest"]) if body.get("fastest") is not None else bool(prev.get("fastest"))
    same = prev.get("method") == method and prev.get("ind_max") == ind_max and prev.get("rel_max") == rel_max and bool(prev.get("fastest")) == fastest
    kept = set(prev.get("events", [])) if same else set()
    if body.get("all"):
        targets = None
    else:
        targets = {int(x) for x in body.get("events", [])} | (set(prev.get("events", [])) if not same else set())
    if targets is not None and not targets and not body.get("settings_only"):
        raise HTTPException(400, "Pick an event to score")
    ops, scored, skipped, sigs = ([], [], [], {})
    if targets is None or targets:
        ops, scored, skipped, sigs = meetdb.score_events(m, method, ind_max, rel_max, targets, True, fastest)
    asked = {int(x) for x in body.get("events", [])}
    if asked and not (asked & set(scored)):
        raise HTTPException(400, "That event isn't finished yet - every lane needs a time, DQ or no-show" + (f": {skipped[0]}" if skipped else ""))
    if body.get("all") and not scored and not body.get("settings_only"):
        raise HTTPException(400, "No events are fully timed yet - finish entering times, DQs and no-shows first")
    labels = [f"#{v['no']}" for v in m["events"] if v["ptr"] in scored]
    if body.get("settings_only") and not scored:
        msg = f"Scoring set to {cfg['name'].split(' (')[0]}"
    elif len(scored) == 1:
        v = next(v for v in m["events"] if v["ptr"] == scored[0])
        msg = f"Scored #{v['no']} {v['label']}"
    else:
        msg = f"Scored {len(scored)} event(s) ({', '.join(labels[:12])}{'...' if len(labels) > 12 else ''})"
    if not same and prev.get("method"):
        msg += f" - scoring changed to {cfg['name'].split(' (')[0]}"
    _snapshot(d, "before: " + msg)
    if ops:
        meetdb.apply(db, ops)
    summary = {"method": method, "method_name": cfg["name"], "ind_max": ind_max, "rel_max": rel_max, "fastest": fastest,
               "events": sorted(kept | set(scored)), "sigs": {**(prev.get("sigs", {}) if same else {}), **sigs},
               "skipped": skipped if body.get("all") else [], "when": time.strftime("%Y-%m-%d %H:%M")}
    m_now = meetdb.load(db)
    summary["host_teams"] = _host_team_nos(d, m_now)
    summary.update(meetdb.score_totals(m_now, summary))
    info = _dbinfo(d)
    info["scoring_stack"] = (info.get("scoring_stack", []) + [prev])[-40:]   # for undo
    info["scoring"] = summary
    rows = dict(info.get("score_rows") or {}) if same else {}
    raw = _event_raw(db, set(scored)) if scored else {}
    for p in scored:
        rows[str(p)] = {"at": time.strftime("%Y-%m-%d %H:%M"), "rows": meetdb.event_rows(m_now, p), "raw": raw.get(p, {})}
    info["score_rows"] = {k: v for k, v in rows.items() if int(k) in set(summary["events"])}
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    _dblog(d, msg, "score")
    _public_auto(mid)
    return db_get(mid)


def _who(m, e) -> str:
    if e.get("kind") == "R":
        t = m["teams"].get(e["team"]) or {}
        return f'{t.get("abbr") or t.get("name") or "?"} "{e.get("ltr") or ""}" relay'
    a = m["athletes"].get(e.get("ath")) or {}
    return f'{a.get("first", "")} {a.get("last", "")}'.strip() or "?"


def _row_txt(r) -> str:
    t, stat, scr, exh, dq = r
    if scr:
        return "scratched"
    bits = [meetdb.fmt_time(t) if t else "no time"]
    if stat == "R":
        bits = ["no-show"]
    elif stat in ("Q", "D", "F"):
        bits.append("DQ" + (f" {dq}" if dq else ""))
    if exh:
        bits.append("exhibition")
    return ", ".join(bits)


# the columns that make an event's result: put back as they were when it was scored (undo the changes since)
RESULT_COLS = ["Fin_Time", "Fin_stat", "Fin_dqcode", "Fin_dqcodeSecond", "fin_dqofficial", "fin_adjuststat", "Scr_stat",
               "Fin_exh", "Pre_exh", "Fin_back1", "Fin_back2", "Fin_back3", "Fin_pad", "Fin_watch1", "Sem_watch1",
               "Pre_watch1", "Fin_heat", "Fin_lane", "Fin_place", "Fin_heatplace", "Fin_ptsplace", "Ev_score"]


def _event_raw(db, ptrs: set) -> dict:
    """{event ptr: {entry key: {column: value}}} - the result columns of those events' entries, straight from the database."""
    t = meetdb.read(db, ["Entry", "Relay"])
    out = {}
    for tab, pre in (("Entry", "E"), ("Relay", "R")):
        for r in t[tab]["rows"]:
            p = r.get("Event_ptr")
            if p not in ptrs:
                continue
            key = f"E:{p}:{r.get('Ath_no')}" if pre == "E" else f"R:{r.get('Relay_no')}"
            out.setdefault(p, {})[key] = {c: r.get(c) for c in RESULT_COLS if c in r}
    return out


def _raw_at_scoring(d: Path, ptr: int):
    """The event as it was scored: kept at scoring time, or found in the database versions (newest first)."""
    snap = (_dbinfo(d).get("score_rows") or {}).get(str(ptr)) or {}
    if snap.get("raw"):
        return snap["raw"]
    sig = ((_dbinfo(d).get("scoring") or {}).get("sigs") or {}).get(str(ptr))
    vd = _dbdir(d) / "versions"
    if not sig or not vd.exists():
        return None
    tmp = _dbdir(d) / "undo-scan.mdb"
    try:
        for v in sorted(vd.glob("*.mdb.gz"), reverse=True):
            tmp.write_bytes(gzip.decompress(v.read_bytes()))
            try:
                if meetdb.event_sig(meetdb.load(tmp), ptr) == sig:
                    return _event_raw(tmp, {ptr}).get(ptr) or None
            finally:
                meetdb.close(tmp)
    finally:
        tmp.unlink(missing_ok=True)
    return None


@app.post("/api/meets/{mid}/db/unchange/{ptr}")
def db_unchange(mid: str, ptr: int):
    """Rescore is red: put the event's times, DQs and scratches back the way they were when it was scored."""
    d = _dir(mid)
    db = _dbfile(d)
    m = meetdb.load(db)
    v = next((x for x in m["events"] if x["ptr"] == ptr), None)
    if not v:
        raise HTTPException(404)
    raw = _raw_at_scoring(d, ptr)
    if not raw:
        raise HTTPException(409, "MeetDeck doesn't have a copy of this event from when it was scored (the database versions "
                                 "from then are gone), so it can't be put back. Fix it by hand, or Rescore it.")
    now = _event_raw(db, {ptr}).get(ptr, {})
    if set(raw) != set(now):
        added = len(set(now) - set(raw)); gone = len(set(raw) - set(now))
        raise HTTPException(409, f"Swimmers were {'added to' if added else 'removed from'} #{v['no']} since it was scored, "
                                 "so it can't simply be put back. Fix it by hand, or Rescore it.")
    ops = []
    for k, cols in raw.items():
        diff = {c: val for c, val in cols.items() if now[k].get(c) != val}
        if diff:
            e = meetdb.find(m, k)
            ops.append({"op": "update", "table": meetdb._table(e), "match": meetdb._match(e), "set": diff})
    if not ops:
        return db_get(mid)
    msg = f"Undid the changes to #{v['no']} {v['label']} since it was scored ({len(ops)} swim(s) put back)"
    _snapshot(d, "before: " + msg)
    meetdb.apply(db, ops)
    _dblog(d, msg)
    _public_auto(mid)
    return db_get(mid)


@app.get("/api/meets/{mid}/db/stale-why/{ptr}")
def db_stale_why(mid: str, ptr: int):
    """Why an event needs rescoring: what changed in it since it was scored."""
    d = _dir(mid)
    m = meetdb.load(_dbfile(d))
    v = next((x for x in m["events"] if x["ptr"] == ptr), None)
    if not v:
        raise HTTPException(404)
    info = _dbinfo(d)
    snap = (info.get("score_rows") or {}).get(str(ptr))
    lines = []
    if snap:
        old, new = snap["rows"], meetdb.event_rows(m, ptr)
        ents = {e["key"]: e for e in m["entries"]}
        for k in sorted(set(old) | set(new), key=lambda k: ((ents.get(k) or {}).get("heat") or 0, (ents.get(k) or {}).get("lane") or 0)):
            a, b = old.get(k), new.get(k)
            if a == b:
                continue
            e = ents.get(k)
            who = _who(m, e) if e else "an entry now removed"
            where = f' (H{e.get("heat")} L{e.get("lane")})' if e and e.get("heat") else ""
            if a is None:
                lines.append(f"{who}{where}: added ({_row_txt(b)})")
            elif b is None:
                lines.append(f"{who}: removed (was {_row_txt(a)})")
            else:
                lines.append(f"{who}{where}: {_row_txt(a)} -> {_row_txt(b)}")
        head = f"Changed since it was scored at {snap['at']}:"
    else:       # scored before MeetDeck kept the scored rows: name the logged changes since its last scoring
        logf = _dbdir(d) / "log.jsonl"
        log = [json.loads(x) for x in logf.read_text().splitlines() if x.strip()] if logf.exists() else []
        tag = f"#{v['no']} {v['label']}"
        last = max((i for i, l in enumerate(log) if l.get("kind") == "score" and l["msg"].startswith("Scored")
                    and v["no"] in [int(x) for x in re.findall(r"#(\d+)", l["msg"])]), default=-1)
        for l in log[last + 1:]:
            if l.get("kind") in ("change", "scan") and tag in l["msg"]:
                lines.append(f'{l["when"][11:16]}  {l["msg"]}')
        head = (f"Changed since it was scored ({log[last]['when'][5:16]}):" if last >= 0 else "Changes logged:")
    if not lines:
        lines = ["(nothing logged - a time or DQ was changed some other way)"]
    if len(lines) > 25:
        lines = lines[:25] + [f"... and {len(lines) - 25} more"]
    return {"ptr": ptr, "text": head + "\n" + "\n".join(lines)}


@app.post("/api/meets/{mid}/db/unscore")
def db_unscore(mid: str, body: dict):
    """Take scored events back out of the scoring: their points come off and the team totals drop them."""
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    info = _dbinfo(d)
    prev = info.get("scoring") or {}
    ptrs = {int(x) for x in body.get("events", [])}
    if not ptrs:
        raise HTTPException(400, "Pick an event to unscore")
    m = meetdb.load(db)
    ops = [{"op": "update", "table": meetdb._table(e), "match": meetdb._match(e),       # 999 = non-scoring swimmer: keep
            "set": {"Ev_score": 0, **({} if e.get("nonscoring") else {"Fin_ptsplace": 0})}}
           for e in m["entries"] if e["event"] in ptrs and ((e.get("points") or 0) or ((e.get("ptsplace") or 0) and not e.get("nonscoring")))]
    labels = [f"#{v['no']} {v['label']}" for v in m["events"] if v["ptr"] in ptrs]
    msg = "Unscored " + ", ".join(labels)
    _snapshot(d, "before: " + msg)
    if ops:
        meetdb.apply(db, ops)
    summary = {**prev, "events": [p for p in prev.get("events", []) if p not in ptrs],
               "sigs": {k: v for k, v in (prev.get("sigs") or {}).items() if int(k) not in ptrs}}
    m_now = meetdb.load(db)
    summary.update(meetdb.score_totals(m_now, summary))
    info = _dbinfo(d)
    info["scoring_stack"] = (info.get("scoring_stack", []) + [prev])[-40:]
    info["scoring"] = summary
    (_dbdir(d) / "info.json").write_text(json.dumps(info))
    _dblog(d, msg, "score")
    _public_auto(mid)
    return db_get(mid)


@app.post("/api/meets/{mid}/db/undo")
def db_undo(mid: str, body: dict | None = None):
    d = _dir(mid)
    vd = _dbdir(d) / "versions"
    versions = sorted(vd.glob("*.mdb.gz")) if vd.exists() else []
    vid = (body or {}).get("id")
    v = next((x for x in versions if x.name == vid), None) if vid else (versions[-1] if versions else None)
    if not v:
        raise HTTPException(400, "Nothing to undo")
    label = v.with_name(v.name + ".txt").read_text() if v.with_name(v.name + ".txt").exists() else ""
    meetdb.close(_dbfile(d))
    if vid:      # going back to an older version: keep the current one so this can be undone too
        _snapshot(d, "before restoring an earlier version")
    _dbfile(d).write_bytes(gzip.decompress(v.read_bytes()))
    if label.startswith(("before: Scored", "before: Scoring set")):   # undoing scoring: put the earlier summary back
        info = _dbinfo(d)
        stack = info.get("scoring_stack", [])
        back = stack.pop() if stack else {}
        info["scoring_stack"] = stack
        if back:
            info["scoring"] = back
        else:
            info.pop("scoring", None)
        (_dbdir(d) / "info.json").write_text(json.dumps(info))
    if not vid:
        v.unlink()
        v.with_name(v.name + ".txt").unlink(missing_ok=True)
    _dblog(d, ("Undid: " + label.replace("before: ", "")) if not vid else f"Restored version from {v.name[:15]}", "undo")
    return db_get(mid)


def _mm_event_status(d: Path, info: dict):
    """Write what Meet Manager itself would have stored after running the meet:
    - event status (Run screen): events MeetDeck scored show as Scored ('S'), not Seeded ('1');
    - each result's timing letter (fin_adjuststat): A = final from the buttons/timers, K = touchpad kept with
      no button agreeing (e.g. no backup press). Results reviewed in MeetDeck but left without a letter
      show as '?' (needs adjusting) in Meet Manager's Run screen."""
    import results as results_mod_
    db = _dbfile(d)
    ops = []
    try:
        scored = {int(p) for p in ((info.get("scoring") or {}).get("events") or [])}
        if scored:
            rows = meetdb.read(db, ["Event"])["Event"]["rows"]
            ops += [{"op": "update", "table": "Event", "match": {"Event_ptr": r["Event_ptr"]}, "set": {"Event_stat": "S"}}
                    for r in rows if r["Event_ptr"] in scored and (r.get("Event_stat") or "").strip() != "S"]
        m = meetdb.load(db)
        for e in m["entries"]:
            if e["adj"] is not None or not e["time"] or e["stat"] in ("R", "F"):
                continue
            code = results_mod_.time_code({k: v for k, v in e.items() if k != "adj"})
            if code in ("A", "K"):
                ops.append({"op": "update", "table": meetdb._table(e), "match": meetdb._match(e), "set": {"fin_adjuststat": code}})
        if ops:
            meetdb.apply(db, ops)
    except Exception as e:
        print("Meet Manager status sync:", e)


@app.get("/api/meets/{mid}/db/backup")
def db_backup(mid: str):
    """The working database as a Meet Manager backup (File > Restore)."""
    d = _dir(mid)
    info = _dbinfo(d)
    _mm_event_status(d, info)
    _fill_details(d, meetdb.load(_dbfile(d)))
    meetdb.close(_dbfile(d))
    mdb = _dbfile(d).read_bytes()
    name = info.get("mdb_name") or f"{_stem(_meta(d)['name'])}.mdb"
    hyb = info.get("hyb") or _hyb_default()
    data = _pack(name, mdb, hyb)
    zname = f"Swmm8Bkup{Path(name).stem}-{time.strftime('%m%d-%H%M')}.zip"
    _activity(d, "backup")
    bk = d / "backups"
    bk.mkdir(exist_ok=True)
    (bk / f"{time.strftime('%Y-%m-%d %H%M')} {zname}").write_bytes(data)
    _drive_upload_async(d, zname, data)
    _dblog(d, f"Downloaded Meet Manager backup {zname}", "export")
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{zname}"'})


def _hyb_default() -> str:
    for h in _hosts():
        z = _mpath(h["id"])
        if z.exists():
            return _unpack(z)[2]
    return ""


import results as results_mod


@app.get("/api/meets/{mid}/db/export/{fmt}")
def db_export(mid: str, fmt: str, team: str | None = None):
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    _mm_event_status(d, _dbinfo(d))
    m = meetdb.load(db)
    _activity(d, f"export_{fmt}")
    if fmt == "hy3":
        m = _fill_details(d, m)
        info = _dbinfo(d)
        tq, team = team, None
        if tq not in (None, ""):
            team = int(tq)
            if team not in m["teams"]:
                raise HTTPException(400, "That team isn't in this meet")
        # Meet Manager numbers its exports -001, -002 ... (per team for one-team exports)
        counts = info.setdefault("result_exports_team", {})
        seq = (int(counts.get(str(team), 0)) if team is not None else int(info.get("result_exports", 0))) + 1
        # the licensee goes in the .hy3 header; a meet opened from a bare .mdb borrows it from another meet
        data, name = results_mod.hy3_zip(m, db, (info.get("hyb") or "")[28:78].strip() or _any_licensee(), seq, team)
        if team is not None:
            counts[str(team)] = seq
        else:
            info["result_exports"] = seq
        (_dbdir(d) / "info.json").write_text(json.dumps(info))
        _dblog(d, f"Exported results for Team Manager ({name})", "export")
        return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})
    if fmt == "csv":
        return Response(results_mod.results_csv(m), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{_stem(m["meet"]["name"])} results.csv"'})
    if fmt == "html":
        return Response(results_mod.results_html(m, _dbinfo(d).get("scoring")), media_type="text/html")
    raise HTTPException(404)


# ---- public phone results (GitHub Pages) ----
import public_results  # noqa: E402
import utahswimcoach  # noqa: E402

_usc = utahswimcoach.Store(DATA_ROOT)
_usc.refresh()


def _usc_nightly():
    """During the high school season (Nov through Feb) pull utahswimcoach.com's lists every night: from 4 AM on,
    once per day, retrying every half hour until it works (the pool's internet is off overnight)."""
    import datetime as _dt
    while True:
        try:
            now = _dt.datetime.now()
            in_season = now.month in (11, 12, 1, 2)
            got = _usc.data.get("fetched_at") or ""
            if in_season and now.hour >= 4 and not got.startswith(now.date().isoformat()) and _settings().get("usc_on", True):
                _usc.refresh(force=True)
        except Exception as e:
            print("utahswimcoach nightly:", e)
        time.sleep(1800)


threading.Thread(target=_usc_nightly, daemon=True).start()


@app.get("/api/statecoach")
def statecoach_status():
    return {**_usc.status(), "on": _settings().get("usc_on", True)}


@app.post("/api/statecoach")
def statecoach_set(body: dict):
    if "on" in body:
        st = _settings()
        st["usc_on"] = bool(body["on"])
        _write_settings(st)
    if body.get("refresh"):
        _usc.refresh(force=True, wait=bool(body.get("wait")))
    return statecoach_status()


def _stream_link() -> dict | None:
    """The meet's live stream for the phone page: the player address (the stream_url setting) and whether
    OBS is streaming right now (from the meet-board). Off when the meet-board has streaming turned off."""
    st = _settings()
    if not _stream(st) or not st.get("stream_url"):
        return None                          # no stream on this PC's phone page
    out = {"url": st["stream_url"], "live": False}
    url = st.get("meetboard_url")
    if not url:
        return out
    try:
        import urllib.request
        with urllib.request.urlopen(url.rstrip("/") + "/api/stream_link", timeout=3) as r:
            j = json.loads(r.read())
        if j.get("off"):
            return {"off": True}             # meet-board: streaming turned off - no stream on the page
        out["live"] = bool(j.get("live"))
    except Exception:
        pass
    return out


def _doc_sig(doc: dict, drop=()) -> str:
    """What a page shows, as a short hash (times and the like that change on every build left out)."""
    import hashlib
    return hashlib.sha1(json.dumps({k: v for k, v in doc.items() if k not in drop}, sort_keys=True, default=str).encode()).hexdigest()[:16]


PUB_VOLATILE = ("updated", "stream", "stats", "state_src")


POOL_REC = re.compile(r"\bPAC\b|pratt", re.I)        # the pool record (Pratt Aquatic Center) - the one the phone page shows


def _public_records(d: Path, m: dict) -> dict:
    """{event ptr: {lines: [{tag, time, who, year}], broken: {entry key: "New pool record"}}} for the phone results page."""
    sexof = lambda g: {"G": "F", "W": "F", "B": "M"}.get((g or "").upper()[:1], (g or "").upper()[:1])
    recs = [r for r in _program_records(d) if POOL_REC.search(r.get("name") or "")]
    out = {}
    for v in m["events"]:
        mine = [r for r in recs if sexof(r["gender"]) == sexof(v.get("gender")) and int(r["dist"] or 0) == int(v["dist"] or 0)
                and r["stroke"] == v["stroke"] and r["indrel"] == (v.get("ind_rel") or "I")]
        if mine:
            r = min(mine, key=lambda r: r["time"])
            who = r.get("holder") or (r.get("team") + (f" ({r['relay_names']})" if r.get("relay_names") else "") if r.get("team") else r.get("relay_names") or "")
            out[v["ptr"]] = {"lines": [{"tag": "Pratt Aquatic Center record", "time": round(r["time"], 2), "who": who,
                                        "year": str(r.get("year") or "")}], "broken": {}}
    for b in _records_broken(d, m):
        if POOL_REC.search(b.get("tag") or ""):
            out.setdefault(b["event"], {"lines": [], "broken": {}})["broken"][b["key"]] = \
                "Ties the Pratt Aquatic Center record" if b.get("tie") else "New Pratt Aquatic Center record"
    return out


def _public_doc(mid: str, stream: bool = True) -> dict:
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No meet database yet - open Run the meet first")
    _usc.refresh()
    m_ = meetdb.load(db)
    sc_ = _dbinfo(d).get("scoring") or {}
    sigs_ = sc_.get("sigs") or {}           # results go out once an event is scored (and unchanged since)
    only = {v["ptr"] for v in m_["events"] if sigs_.get(str(v["ptr"])) and sigs_.get(str(v["ptr"])) == meetdb.event_sig(m_, v["ptr"])}
    try:
        sp_ = results_mod.splits(db)
    except Exception as x:                 # splits are extra: the page still goes out without them
        print("public splits:", x)
        sp_ = None
    try:
        recs_ = _public_records(d, m_)
    except Exception as x:                 # records are extra too
        print("public records:", x)
        recs_ = None
    doc = public_results.build(m_, sc_, _usc if _settings().get("usc_on", True) else None, only=only, splits=sp_, recs=recs_)
    if stream:
        doc["stream"] = _stream_link()
        if doc["stream"] and doc["stream"].get("live"):          # the recording being made right now (replays from it
            cur = [v for v in _videos() if time.time() - v["last"] < 90]   # can't use startTime until it's finished)
            if cur:
                doc["stream"]["video"] = max(cur, key=lambda v: v["last"])["uid"]
    try:
        rp = _replays(_settings(), meetdb.load(db)["meet"])
    except Exception as x:
        print("replays:", x)
        rp = {}
    # keep the replay links found so far: meet-board down or restarted (its log missing) mustn't wipe them
    mt_ = _meta(d)
    kept = {tuple(k.split("|", 1)[:1] + [int(k.split("|", 1)[1])]): v for k, v in (mt_.get("replays") or {}).items()}
    if rp:
        merged = {**kept, **rp}
        if merged != kept:
            mt_["replays"] = {f"{k[0]}|{k[1]}": v for k, v in merged.items()}
            _save(d, mt_)
        rp = merged
    else:
        rp = kept
    for ev in doc["events"]:
        w = {str(h): rp[(str(ev["no"]), h)] for h in sorted({r.get("heat") for r in ev["rows"] if r.get("heat")}) if (str(ev["no"]), h) in rp}
        if w:
            ev["watch"] = w
    if _settings().get("goatcounter"):
        doc["stats"] = {"goatcounter": _settings()["goatcounter"]}
    doc["meet"]["id"] = mid
    name = (_meta(d).get("name") or "").strip()
    if name:                         # MeetDeck's name for the meet wins over the one typed in Meet Manager
        doc["meet"]["name"] = name
    return doc


def _public_job(mid: str, top: bool = True, full: bool = False):
    st = _settings()
    if not _pub_ready(st):
        raise RuntimeError("Turn on phone results in Setup > Phone results first")
    doc = _public_doc(mid)
    if not _pub_md(st) and not _pub_repo(st):
        raise RuntimeError("Add your GitHub repository in Setup > Phone results first")
    meta = _meta(_dir(mid))
    arch = None
    if not _is_test(meta):                  # a copy that stays at its own address for coaches (test meets: none)
        slug = meta.get("pub_slug") or _pub_slug(meta)
        adoc = json.loads(json.dumps(doc))
        adoc["archive"] = True
        if adoc.get("stream"):              # keep where the recordings are (race replays), but no live player
            adoc["stream"] = {"url": adoc["stream"].get("url"), "live": False, "off": True}
        arch = (slug, adoc)
    if not top and not arch:
        raise RuntimeError("A test meet doesn't get a kept copy")
    if _pub_md(st):
        out = public_results.md_publish(doc, st["md_site"], st["md_key"], archive=arch, top=top, full=full)
    else:
        out = public_results.publish(doc, _pub_repo(st), st["public_token"], _pub_domain(st), archive=arch, top=top)
    if not top:
        meta = _meta(_dir(mid))
        meta["pub_slug"], meta["archive_url"] = arch[0], out.get("archive_url")
        _save(_dir(mid), meta)
        _dblog(_dir(mid), f"Kept a copy of the phone results at {out.get('archive_url')}", "export")
        return out
    meta = _meta(_dir(mid))                 # what went out, so Run the meet can say when the page is behind
    if arch:
        meta["pub_slug"], meta["archive_url"] = arch[0], out.get("archive_url")
    meta["pub_sig"] = _doc_sig(doc, PUB_VOLATILE)
    _save(_dir(mid), meta)
    sent = f", {out['sent']} changed file{'s' if out['sent'] != 1 else ''} sent" if "sent" in out else ""
    _dblog(_dir(mid), f"Published phone results ({sum(1 for e in doc['events'] if e['rows'])} events{sent}) to {out['url']}", "export")
    return out


def _pub_slug(meta: dict) -> str:
    """The meet's permanent folder on the phone site: 2026-11-20-south-region-invite (fixed after the first publish,
    so the coaches' link survives a rename)."""
    name = re.sub(r"[^a-z0-9]+", "-", (meta.get("name") or "meet").lower()).strip("-")[:48] or "meet"
    return f"{meta.get('date') or time.strftime('%Y-%m-%d')}-{name}"


def _public_auto(mid: str):
    _mm_auto(mid)
    st = _settings()
    if st.get("public_auto") and _pub_ready(st):
        try:
            public_results.PUBLISHER.request(mid, lambda: _public_job(mid))
        except Exception as x:
            print("public results:", x)


# ---- Meet Mobile (Active Network): Meet Manager's Meet Mobile upload, done by MeetDeck ----------------
import meetmobile  # noqa: E402

MM_LOCK = threading.Lock()


def _mm_get(d: Path) -> dict:
    return dict(_dbinfo(d).get("meetmobile") or {})


def _mm_put(d: Path, mm: dict):
    info = _dbinfo(d)
    info["meetmobile"] = mm
    (_dbdir(d) / "info.json").write_text(json.dumps(info))


MM_LICENSE = "Tooele High School"    # the Meet Manager license Meet Mobile knows - every meet goes out under it for now


def _mm_license(d: Path) -> str:
    """Always the Tooele license (whoever hosts): Meet Mobile only accepts a license it has, and the app token is
    Tooele's. The host school's name is not used here."""
    return MM_LICENSE


def _mm_build(d: Path):
    """Everything Meet Manager sends, made from the meet database: (model, base files, event file maker)."""
    import heatsheet
    db = _dbfile(d)
    m = meetdb.load(db)
    raw = meetdb.read(db, ["Meet", "Records", "RecordTags"])
    est = {}
    try:
        evno = {v["no"]: v["ptr"] for v in m["events"]}
        for s in heatsheet.timeline(m):
            for r in s["rows"]:
                if r["no"] in evno:
                    est[evno[r["no"]]] = heatsheet._clock(int(r.get("t0") or r["start"]) // 60 * 60)
    except Exception as x:
        print("meet mobile timeline:", x)
    meet_row = (raw.get("Meet", {}).get("rows") or [{}])[0]
    base = {"meet": meetmobile.meet_data(m, meet_row, _mm_license(d), est),
            "ppl": meetmobile.ppl_file(m),
            "std": meetmobile.std_file(m, raw.get("Records", {}).get("rows", []), raw.get("RecordTags", {}).get("rows", []))}
    sp = results_mod.splits(db)
    course = {1: "L", 2: "S", 3: "Y"}.get(m["meet"].get("course") or 3, "Y")
    return m, base, (lambda v: meetmobile.hyi_file(m, v, sp, course))


def _mm_scored(d: Path) -> set:
    return set((_dbinfo(d).get("scoring") or {}).get("events") or [])


def _meet_header_fix(d: Path) -> str:
    """Meet Mobile (and Meet Manager's upload) refuse a meet with an old age-up date or no zip: set the age-up date
    to the meet's start date, and at a pool we know, fill its address where it's blank. Returns what changed."""
    db = _dbfile(d)
    if not db.exists():
        return ""
    m = meetdb.load(db)
    mt = m["meet"]
    f = {}
    if mt.get("start") and (mt.get("calc_date") or "") != mt["start"]:
        f["calc_date"] = mt["start"]
    pool = POOL_ADDR.get((mt.get("location") or _meta(d).get("location") or "").strip().lower(), {})
    for k in ("addr1", "city", "state", "zip"):
        if pool.get(k) and not (mt.get(k) or "").strip():
            f[k] = pool[k]
    if not f:
        return ""
    ops, msg = meetdb.op_meet(m, f)
    if ops:
        _snapshot(d, "before: " + msg)
        meetdb.apply(db, ops)
        _dblog(d, msg + " (for Meet Mobile)")
    return msg


def _meet_header_fix_all():
    """At start-up: today's and upcoming meets get the age-up date / pool address fix."""
    today = time.strftime("%Y-%m-%d")
    for d in DATA.iterdir():
        try:
            if (d / "meta.json").exists() and (_meta(d).get("date") or "") >= today and _dbfile(d).exists():
                msg = _meet_header_fix(d)
                if msg:
                    print(d.name, msg)
        except Exception as x:
            print("meet header fix:", d.name, x)


threading.Thread(target=lambda: (time.sleep(20), _meet_header_fix_all()), daemon=True).start()


def _mm_publish(mid: str, base: bool = False, events=None, only_changed: bool = True) -> dict:
    """Send the meet to Meet Mobile: the meet, teams, athletes and records (base), then each scored event's
    results. Events whose results didn't change since they were sent are skipped."""
    d = _dir(mid)
    st = _settings()
    token = (st.get("meetmobile_token") or "").strip()
    if not token:
        raise HTTPException(400, "Set up Meet Mobile first (the app token from Meet Manager)")
    with MM_LOCK:
        try:
            _meet_header_fix(d)
        except Exception as x:
            print("meet header fix:", x)
        mm = _mm_get(d)
        m, files, hyi = _mm_build(d)
        sig = meetmobile.signature(files["meet"].replace(time.strftime("%m/%d/%Y"), "") + files["ppl"] + files["std"])
        try:
            if base or not mm.get("meet_id") or mm.get("base_sig") != sig:
                lic = _mm_license(d)
                agency = meetmobile.check_agency(token, lic).get("agency")
                mid_active = meetmobile.upload_meet(token, mm.get("meet_id") or "", files["meet"], agency)
                if not mid_active or not str(mid_active).strip().isdigit():
                    raise RuntimeError("Meet Mobile didn't give the meet a number")
                mm["meet_id"] = str(mid_active).strip()
                meetmobile.upload_file(token, mm["meet_id"], "savePplFile", files["ppl"])
                meetmobile.upload_file(token, mm["meet_id"], "saveStdFile", files["std"])
                meetmobile.upload_file(token, mm["meet_id"], "saveStdFile", meetmobile.NO_STANDARDS)
                mm.update(base_sig=sig, base_at=time.strftime("%Y-%m-%d %H:%M"), base_err="")
                _dblog(d, f"Meet Mobile: published the meet (Meet Mobile meet {mm['meet_id']})", "export")
        except Exception as x:
            mm["base_err"] = str(x)
            _mm_put(d, mm)
            raise HTTPException(502, f"Meet Mobile: {x}")
        want = set(events) if events is not None else _mm_scored(d)
        sent = mm.setdefault("events", {})
        done, failed = [], []
        for v in m["events"]:
            if v["ptr"] not in want:
                continue
            text = hyi(v)
            if not text.strip():
                continue
            s = meetmobile.signature(text)
            if only_changed and sent.get(str(v["ptr"]), {}).get("sig") == s:
                continue
            try:
                meetmobile.upload_file(token, mm["meet_id"], "saveHyiFileSync", text)
                sent[str(v["ptr"])] = {"sig": s, "at": time.strftime("%Y-%m-%d %H:%M"), "err": ""}
                done.append(v["no"])
            except Exception as x:
                sent[str(v["ptr"])] = {**sent.get(str(v["ptr"]), {}), "err": str(x), "tried": time.strftime("%Y-%m-%d %H:%M")}
                failed.append(v["no"])
        _mm_put(d, mm)
        if done:
            _dblog(d, f"Meet Mobile: sent results for event{'s' if len(done) > 1 else ''} {', '.join(map(str, done))}", "export")
        return {"sent": done, "failed": failed}


def _mm_status(mid: str) -> dict:
    d = _dir(mid)
    st = _settings()
    mm = _mm_get(d)
    out = {"configured": bool(st.get("meetmobile_token")), "license": _mm_license(d), "meet_id": mm.get("meet_id", ""),
           "auto": bool(mm.get("auto")), "base_at": mm.get("base_at", ""), "base_err": mm.get("base_err", ""), "events": []}
    if not _dbfile(d).exists():
        return out
    try:
        m, _, hyi = _mm_build(d)
    except Exception as x:
        out["error"] = str(x)
        return out
    scored, sent = _mm_scored(d), mm.get("events") or {}
    for v in m["events"]:
        r = sent.get(str(v["ptr"]), {})
        state = "none"
        if v["ptr"] in scored:
            cur = meetmobile.signature(hyi(v))
            state = "err" if r.get("err") else ("sent" if r.get("sig") == cur else ("changed" if r.get("sig") else "waiting"))
        elif r.get("sig"):
            state = "sent"
        out["events"].append({"ptr": v["ptr"], "no": v["no"], "label": v["label"], "state": state, "at": r.get("at", ""), "err": r.get("err", "")})
    return out


def _mm_auto(mid: str):
    """After scoring: send the events that changed, in the background (if this meet's automatic upload is on)."""
    try:
        d = _dir(mid)
        if not (_mm_get(d).get("auto") and _mm_get(d).get("meet_id") and _settings().get("meetmobile_token")):
            return
    except Exception:
        return

    def job():
        time.sleep(3)
        try:
            _mm_publish(mid)
        except Exception as x:
            print("meet mobile:", x)
    threading.Thread(target=job, daemon=True).start()


@app.get("/api/meets/{mid}/meetmobile")
def mm_status(mid: str):
    return _mm_status(mid)


@app.post("/api/meetmobile/settings")
def mm_settings(body: dict):
    """{token, license}: the Meet Manager license name and app token (kept only on this PC)."""
    st = _settings()
    if "token" in body:
        st["meetmobile_token"] = (body.get("token") or "").strip()
    if "license" in body:
        st["meetmobile_license"] = (body.get("license") or "").strip()
    _write_settings(st)
    return {"configured": bool(st.get("meetmobile_token")), "license": st.get("meetmobile_license", "")}


@app.post("/api/meets/{mid}/meetmobile")
def mm_action(mid: str, body: dict):
    """{action: start | results | event, ptr?, auto?}"""
    d = _dir(mid)
    if "auto" in body:
        mm = _mm_get(d)
        mm["auto"] = bool(body["auto"])
        _mm_put(d, mm)
    if "meet_id" in body:          # link this meet to one already on Meet Mobile (e.g. published from Meet Manager)
        v = str(body.get("meet_id") or "").strip()
        if v and not v.isdigit():
            raise HTTPException(400, "The Meet Mobile meet number is digits only")
        mm = _mm_get(d)
        if v != mm.get("meet_id", ""):
            mm.update(meet_id=v, events={}, base_sig="", base_at="")
        _mm_put(d, mm)
    a = body.get("action")
    res = {}
    if a == "start":
        res = _mm_publish(mid, base=True, events=_mm_scored(d))
    elif a == "results":
        res = _mm_publish(mid, events=_mm_scored(d), only_changed=not body.get("all"))
    elif a == "event":
        res = _mm_publish(mid, events={int(body["ptr"])}, only_changed=False)
    return {**_mm_status(mid), "result": res}


# ---- race replays: each finished heat links to its moment in the stream recording ----
REPLAY_LEAD = 10            # seconds before the start beep: swimmers on the blocks


def _videos_file() -> Path:
    return DATA / "stream_videos.json"


def _videos() -> list:
    try:
        return json.loads(_videos_file().read_text())
    except (OSError, ValueError):
        return []


def _lifecycle_url(player: str) -> str | None:
    """https://customer-x.cloudflarestream.com/<input>/iframe -> .../<input>/lifecycle (public, no key needed)."""
    m = re.match(r"(https://customer-[\w-]+\.cloudflarestream\.com/[\w-]+)(?:/iframe)?/?$", player or "")
    return m.group(1) + "/lifecycle" if m else None


def _note_video(st: dict):
    """While the stream is live, note the recording's video id and when it was first and last seen."""
    url = _lifecycle_url(st.get("stream_url") or "")
    if not url:
        return
    import urllib.request
    try:                       # Cloudflare turns away Python's default user agent (403), so look like the updater
        req = urllib.request.Request(url, headers={"User-Agent": "MeetDeck"})
        with urllib.request.urlopen(req, timeout=8, context=updater._ctx()) as r:
            j = json.loads(r.read())
    except Exception as x:
        print("stream lifecycle:", x)
        return
    uid = j.get("videoUID")
    if not (j.get("live") and uid):
        return
    vs, now = _videos(), round(time.time(), 1)
    v = next((x for x in vs if x["uid"] == uid), None)
    if v:
        v["last"] = now
    else:
        vs.append({"uid": uid, "first": now, "last": now})
    vs = [x for x in vs if now - x["last"] < 400 * 86400][-500:]
    tmp = _videos_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(vs))
    os.replace(tmp, _videos_file())


_SLOG = {"at": 0, "val": None}


def _stream_log(st: dict) -> dict | None:
    """meet-board's stream / race-start log (cached 20 s)."""
    if time.time() - _SLOG["at"] < 20:
        return _SLOG["val"]
    val = None
    try:
        import urllib.request
        with urllib.request.urlopen(st["meetboard_url"].rstrip("/") + "/api/stream/log", timeout=3) as r:
            val = json.loads(r.read())
    except Exception:
        val = None
    _SLOG.update(at=time.time(), val=val)
    return val


def _replays(st: dict, meet: dict) -> dict:
    """{(event no, heat): [video id, seconds into the recording]} for this meet's races that were streamed."""
    import datetime as _dt
    if not (_stream(st) and st.get("meetboard_url") and _lifecycle_url(st.get("stream_url") or "")):
        return {}
    log, vids = _stream_log(st), _videos()
    if not log or not vids:
        return {}
    try:
        d0 = _dt.date.fromisoformat(meet.get("start") or "")
        d1 = _dt.date.fromisoformat(meet.get("end") or meet.get("start") or "")
    except ValueError:
        return {}
    out = {}
    for r in log.get("races") or []:
        day = _dt.datetime.fromtimestamp(r["t"]).date()
        if not d0 <= day <= d1:
            continue
        streams = log.get("streams") or []
        if not any(x["start"] - 5 <= r["t"] <= x.get("end", x["start"]) + 5 for x in streams):
            continue                                 # not streamed (before OBS went live, or after it stopped)
        # the Cloudflare recordings that were going while this race swam. Usually one per broadcast. A dropped
        # connection that lasts longer than the live input's reconnect window starts a new one mid-broadcast, so a
        # race goes with the newest recording that had started by then; a short drop (OBS reconnecting in a few
        # seconds) keeps recording into the same one even though OBS counts it as a new stream.
        mine = sorted((x for x in vids if x["first"] - 120 <= r["t"] <= x.get("last", x["first"]) + 60),
                      key=lambda x: x["first"])
        if not mine:
            continue
        before = [x for x in mine if x["first"] <= r["t"] + 5]
        v = before[-1] if before else mine[0]
        # a recording that began with a broadcast is timed from the broadcast's start (the video id is only polled
        # every 10 s); one that began mid-broadcast from when it was first seen, so its replays start a few seconds
        # early rather than late
        s0 = min((x for x in streams if abs(x["start"] - v["first"]) <= 120), key=lambda x: abs(x["start"] - v["first"]),
                 default=None)
        start = s0["start"] if s0 else v["first"] - 10
        try:
            heat = int(r["heat"])
        except (TypeError, ValueError):
            continue
        out[(str(r["event"]).strip(), heat)] = [v["uid"], max(0, int(r["t"] - start - REPLAY_LEAD))]
    return out


def _stream_watch():
    """Re-publish the phone page when OBS starts or stops streaming, so the player shows up (or goes away)
    without waiting for the next scored race. Uses the meet published most recently (or the one on the site)."""
    prev = None
    while True:
        time.sleep(30)
        try:
            st = _settings()
            if not (_stream(st) and st.get("public_auto") and _pub_ready(st) and st.get("meetboard_url")):
                prev = None
                continue
            s = _stream_link() or {}
            now = bool(s.get("live")) and not s.get("off")
            if prev is not None and now != prev:
                last = public_results.PUBLISHER.last
                mid = max(last, key=last.get) if last and time.time() - max(last.values()) < 12 * 3600 else None
                if not mid:
                    url = _pub_url(st)
                    mid = (public_results.live_meet(url) or {}).get("id") if url else None
                if mid and _dir(mid).exists():
                    print("stream", "started" if now else "stopped", "- publishing phone results")
                    _public_auto(mid)
            prev = now
        except Exception as x:
            print("stream watch:", x)


def _video_watch():
    """Every 10 s: which Cloudflare recording the broadcast is going into (race replay links)."""
    while True:
        time.sleep(10)
        try:
            st = _settings()
            if _stream(st) and st.get("stream_url"):
                _note_video(st)
        except Exception as x:
            print("video watch:", x)


def _pub_watch():
    """Every 45 s: if the meet on the phone page has changed (scored results, heats, scratches, entries), publish it -
    no Publish button needed. Unscored results never go out, so entering times doesn't publish anything."""
    while True:
        time.sleep(45)
        try:
            st = _settings()
            if not (st.get("public_auto") and _pub_ready(st)):
                continue
            last = public_results.PUBLISHER.last
            mid = max(last, key=last.get) if last and time.time() - max(last.values()) < 12 * 3600 else None
            if not mid:                     # after a restart: the meet the phone page is showing
                url = _pub_url(st)
                mid = (public_results.live_meet(url) or {}).get("id") if url else None
            if not mid or mid in RESTORING or not _dir(mid).exists() or not _dbfile(_dir(mid)).exists():
                continue
            sent = _meta(_dir(mid)).get("pub_sig")
            if sent and _doc_sig(_public_doc(mid, stream=False), PUB_VOLATILE) != sent:
                print("phone results changed - publishing")
                _public_auto(mid)
        except Exception as x:
            print("pub watch:", x)


threading.Thread(target=_pub_watch, daemon=True).start()
threading.Thread(target=_stream_watch, daemon=True).start()
threading.Thread(target=_video_watch, daemon=True).start()


@app.get("/api/meets/{mid}/public/results.json")
def public_preview_json(mid: str):
    return _public_doc(mid)


@app.get("/api/meets/{mid}/public/")
def public_preview_page(mid: str):
    return Response(public_results.PAGE.read_text(encoding="utf-8"), media_type="text/html")


@app.post("/api/meets/{mid}/public/archive")
def public_archive(mid: str):
    """Write (or refresh) this meet's kept copy at m/<date-name>/ without changing the top page - for past meets."""
    _public_doc(mid)
    try:
        return _public_job(mid, top=False)
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.post("/api/meets/{mid}/public/publish")
def public_publish(mid: str):
    _public_doc(mid)                                      # fail early when there is no database
    out = public_results.PUBLISHER.request(mid, lambda: _public_job(mid), force=True)
    if out.get("ok") is False:
        raise HTTPException(502, out["error"])
    return out


@app.get("/api/meets/{mid}/public/status")
def public_status(mid: str):
    st = _settings()
    t = public_results.PUBLISHER.timer.get(mid)
    url = _pub_url(st)
    live = public_results.live_meet(url) if url else None
    mine = None
    if live and not live.get("id"):          # published before meets carried an id: compare names
        try:
            mine = (meetdb.load(_dbfile(_dir(mid)))["meet"] or {}).get("name", "")
        except Exception:
            mine = None
    last = public_results.PUBLISHER.status.get(mid) or {}
    just = last.get("ok") and time.time() - last.get("ts", 0) < 180     # GitHub is still deploying it
    other = not just and bool(live) and (live.get("id") != mid if live.get("id") else (mine is not None and live.get("name", "") != mine))
    changed = False
    sent = _meta(_dir(mid)).get("pub_sig")
    if sent and not other and not t:
        try:
            changed = _doc_sig(_public_doc(mid, stream=False), PUB_VOLATILE) != sent
        except HTTPException:
            pass
    return {"last": public_results.PUBLISHER.status.get(mid), "queued": bool(t), "auto": bool(st.get("public_auto")),
            "token": _pub_ready(st), "url": url, "live": live, "other_meet": other, "changed": changed,
            "archive_url": _meta(_dir(mid)).get("archive_url"), "test": _is_test(_meta(_dir(mid)))}


# ---- rules library ----
import rules as rules_mod


@app.get("/api/rules")
def rules_list():
    return {"docs": rules_mod.listing()}


@app.get("/api/rules/search")
def rules_search(q: str = ""):
    return {"q": q, "hits": rules_mod.search(q)}


@app.post("/api/rules")
async def rules_upload(file: UploadFile = File(...)):
    name = re.sub(r'[\\/:*?"<>|]', "-", Path(file.filename or "rules.pdf").name)
    low = name.lower()
    if not low.endswith((".pdf", ".htm", ".html")):
        raise HTTPException(400, "Rules documents must be PDFs or saved web pages (.htm / .html)")
    data = await file.read()
    if low.endswith(".pdf") and not data.startswith(b"%PDF"):
        raise HTTPException(400, "That file isn't a PDF")
    if not low.endswith(".pdf") and b"<" not in data[:4096]:
        raise HTTPException(400, "That file isn't a web page")
    rules_mod.RULES.mkdir(parents=True, exist_ok=True)
    (rules_mod.RULES / name).write_bytes(data)
    return {"docs": rules_mod.listing()}


@app.post("/api/rules/rename")
def rules_rename(body: dict):
    """Rename a document in the rules library (its search index files go with it)."""
    src = rules_mod.RULES / Path(str(body.get("from") or "")).name
    new = re.sub(r'[\\/:*?"<>|]', "-", Path(str(body.get("to") or "")).name).strip()
    if not src.exists() or not new:
        raise HTTPException(404, "No such document")
    if Path(new).suffix.lower() != src.suffix.lower():
        new += src.suffix
    dst = rules_mod.RULES / new
    if dst.exists():
        raise HTTPException(400, "A document with that name already exists")
    for c in list(src.parent.glob(src.name + ".*json")):
        c.rename(src.parent / (new + c.name[len(src.name):]))
    src.rename(dst)
    _DQR.clear()
    return {"docs": rules_mod.listing()}


@app.delete("/api/rules/{name}")
def rules_delete(name: str):
    f = rules_mod.RULES / Path(name).name
    if f.exists():
        f.unlink()
    for c in list(f.parent.glob(f.name + ".*json")):
        if c.exists():
            c.unlink()
    return {"docs": rules_mod.listing()}


@app.get("/api/rules/file/{name}")
def rules_file(name: str):
    f = rules_mod.RULES / Path(name).name
    if not f.exists():
        raise HTTPException(404)
    if rules_mod.is_html(f):            # served without its scripts, and not allowed to run any
        return Response(rules_mod.html_served(f), media_type="text/html; charset=utf-8",
                        headers={"Content-Security-Policy": "script-src 'none'; object-src 'none'; base-uri 'none'"})
    return FileResponse(f, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{f.name}"'})


@app.get("/rules/view/{name}")
def rules_view(name: str, page: int = 1):
    """A rules-library document opened at a page, as a normal page (the AO training links use this)."""
    import html as _h
    f = rules_mod.RULES / Path(name).name
    title = _h.escape(Path(name).stem)
    if not f.exists():
        body = (f"<div style='max-width:620px;margin:60px auto;font:15px/1.5 system-ui,sans-serif;padding:0 16px'>"
                f"<h2 style='margin:0 0 8px'>{title}</h2><p>This computer's Rules library doesn't have this document yet, so the "
                f"slide can't be shown here.</p><p>Add the PDF on MeetDeck's <a href='/#rules'>Rules</a> tab (Add document) and this link "
                f"will open it at the right page. The short summary in the AO training box still applies.</p></div>")
        return Response(f"<!doctype html><meta charset='utf-8'><title>{title}</title>{body}", media_type="text/html", status_code=404)
    src = f"/api/rules/file/{quote(f.name)}#{'mdk-' if rules_mod.is_html(f) else 'page='}{max(1, int(page))}"
    return Response(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} - page {int(page)}</title><style>html,body{{margin:0;height:100%;font:14px system-ui,sans-serif}}
.bar{{display:flex;gap:12px;align-items:center;padding:8px 14px;background:#0b6fa4;color:#fff}}.bar a{{color:#fff}}
iframe{{border:0;width:100%;height:calc(100% - 38px)}}</style>
<div class="bar"><b>{title}</b><span>page {int(page)}</span><span style="flex:1"></span><a href="{src}" target="_blank">Open the PDF</a><a href="/#rules">Rules library</a></div>
<iframe src="{src}"></iframe>""", media_type="text/html")


FONT_NAMES = {"cambria.ttc", "cambriab.ttf"}


@app.get("/api/settings/font")
def font_get():
    import heatsheet
    return heatsheet.font_status()


@app.post("/api/settings/font")
async def font_upload(file: UploadFile = File(...)):
    """Add Cambria (from C:\\Windows\\Fonts on a Windows PC) so printed reports use Meet Manager's exact font."""
    import heatsheet
    name = Path(file.filename or "").name.lower()
    if name not in FONT_NAMES:
        raise HTTPException(400, "Expected cambria.ttc or cambriab.ttf from C:\\Windows\\Fonts")
    data = await file.read()
    if len(data) > 30_000_000 or data[:4] not in (b"ttcf", b"\x00\x01\x00\x00", b"true", b"OTTO"):
        raise HTTPException(400, "That doesn't look like a font file")
    d = Path(heatsheet.FONT_DIR)
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data)
    return heatsheet.font_status()


def _report_header(d: Path) -> str:
    """Top-left line on printed reports: the host school's name (Meet Manager prints its licensee there,
    which is whoever's copy built the master - e.g. Tooele - even at another school's meet)."""
    try:
        h = next((h for h in _hosts() if h["id"] == _meta(d).get("host", "THS")), None)
        if h and h.get("name"):
            return h["name"]
    except Exception:
        pass
    return (_dbinfo(d).get("hyb") or "")[28:78].strip() or _any_licensee()


def _any_licensee() -> str:
    """Meet Manager licence name from another meet's backup, for meets opened from a bare .mdb."""
    for f in sorted(DATA.glob("*/db/info.json"), key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            lic = (json.loads(f.read_text()).get("hyb") or "")[28:78].strip()
            if lic:
                return lic
        except Exception:
            pass
    try:
        return (_hyb_default() or "")[28:78].strip()        # the host's master Meet Manager backup
    except Exception:
        return ""


def _lanes_info(d: Path) -> dict:
    """What the lane-assignment sheet needs, from the meet setup (NFHS 5-3)."""
    st = _state(d)
    order = st["lanes"]["order"]
    n = len(order)
    why = st.get("seed_why") or ""
    if why == "championship":
        text = "Championship rules: every event is seeded by time, fastest swimmers in the middle lanes (Rule 5-3-3, Table 5-2). Teams don't get their own lanes."
    elif why == "chosen":
        text = ("Seeded by time instead of team lanes: every event is seeded by seed time, fastest swimmers in the middle lanes "
                "(Table 5-2). Teams don't get their own lanes.")
    elif why:
        text = f"With {n} teams the meet is seeded by time (Rule 5-3-2: meets with more than five teams are seeded, and Table 5-1 has no team lanes for this many teams in 8 lanes)."
    elif n == 2:
        text = "Dual meet: one team swims the odd lanes and the other the even lanes. The visiting team chooses which (Rule 5-3-1)."
    elif n == 3:
        text = ("Why lanes 7 and 8 are empty: 8 lanes don't divide evenly among 3 teams, so Table 5-1 gives each team two lanes "
                "(1-4, 2-5, 3-6) and leaves 7 and 8 open. That keeps every team's lanes equal. Rule 5-3-2 lets meet management seed "
                "by time instead, which fills all 8 lanes but means teams no longer swim in their own lanes.")
    elif n == 4:
        text = "With 4 teams, Table 5-1 gives each team two lanes (1-5, 2-6, 3-7, 4-8)."
    else:
        text = ""
    rules = [r for r in (rules_mod.rule_text("5-3-1", "In dual meets"), rules_mod.rule_text("5-3-2", "non-championship multi-team")) if r]
    draw = st.get("lane_draw") or {}
    draw_txt = ""
    if draw.get("order") == order and draw.get("when"):
        plan = st.get("lane_plan") or []
        draw_txt = draw["when"] + " - " + "; ".join(
            f"{t}: {' & '.join(str(p['lane']) for p in plan if p['team'] == t)}" for t in order)
    meta = _meta(d)
    return {"meet": meta.get("name", ""), "date": meta.get("date", ""), "teams": [(t, (st["teams"].get(t) or {}).get("name", t)) for t in order],
            "plan": st.get("lane_plan") or [], "lanes": st["lanes"].get("count", 8), "seeded": bool(st.get("time_seeded")),
            "champ": why == "championship", "why": text, "draw": draw_txt, "rules": rules}


@app.get("/api/meets/{mid}/lanes.pdf")
def lanes_sheet(mid: str):
    import heatsheet
    d = _dir(mid)
    info = _lanes_info(d)
    name = f"{_stem(info['meet'] or 'meet')} lane assignments.pdf"
    return Response(heatsheet.lanes_pdf(info), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


def _two_copies(official: bytes, reference: bytes) -> bytes:
    """The referee program: the official copy, then the reference copy, in one PDF (one print job)."""
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    for b in (official, reference):
        for pg in PdfReader(io.BytesIO(b)).pages:
            w.add_page(pg)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _no_lane_clashes(m):
    """Printouts show one swimmer per lane: refuse to print while two share a lane, rather than leave one off."""
    import reseed
    cl = reseed.lane_clashes(m)
    if cl:
        def who(k):
            e = next((x for x in m["entries"] if x["key"] == k), None) or {}
            a = m["athletes"].get(e.get("ath")) or m["athletes"].get(str(e.get("ath"))) or {}
            t = m["teams"].get(e.get("team")) or {}
            return f"{a.get('first', '')} {a.get('last', '')}".strip() if e.get("kind") == "I" else f"{t.get('abbr', '?')} {e.get('ltr', '')}"
        raise HTTPException(400, "Not printed - two swimmers share a lane, so one would be left off: " + "; ".join(
            f"event {c['no']} heat {c['heat']} lane {c['lane']} ({', '.join(who(k) for k in c['keys'])})" for c in cl[:4])
            + (f" and {len(cl) - 4} more" if len(cl) > 4 else "") + ". Re-seed the event or move one of them in Set up meet > Seeding, then print again.")


@app.get("/api/meets/{mid}/db/report/{kind}.pdf")
def db_report(mid: str, kind: str, download: int = 0, lane: int = 0, team: int = 0, sort: str = "team", event: int = 0, n: int = 3, day: int = 0,
              skip: int = 0, events: str = "", mark: int = 0):
    """Printable reports laid out like Meet Manager's: heatsheet (Meet Program), referee program, timer sheets.
    day: a multi-day meet - only that day's events (0 = every day)."""
    import heatsheet
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        raise HTTPException(400, "No database yet")
    m = meetdb.load(db)
    licensee = _report_header(d)
    if day and kind in DAY_KINDS:
        m = _one_day(m, int(day))
        if not m["events"]:
            raise HTTPException(400, f"No events on day {day}")
    if kind in ("heatsheet", "referee2", "referee3a", "referee3b", "referee3c", "timer", "timerqr", "psych", "timeline", "timeline-big", "softtouch", "relayslips"):
        _no_lane_clashes(m)
    if kind == "heatsheet":
        try:
            m["records"] = _program_records(d)
        except Exception as x:
            print("heat sheet records:", x)
        gap = _meta(d).get("session_break")
        pdf, label = heatsheet.heat_sheet_pdf(m, licensee, gap_min=gap if isinstance(gap, int) else None), "heat sheet"
    elif kind == "referee":
        _no_lane_clashes(m)
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        # two copies: the referee's official one (QR kind R - its scans are checked against the meet) and one for
        # reference only (QR kind RX - its scans are kept but never raise anything)
        pdf = _two_copies(heatsheet.referee_pdf(m, licensee, tag=f"MD1|{d.name}|R|{stamp}", layout=layout, copy="official"),
                          heatsheet.referee_pdf(m, licensee, tag=f"MD1|{d.name}|RX|{stamp}", copy="reference"))
        label = "referee program"
        scans.save_print(d, stamp, {"kind": kind, "pages": layout})
    elif kind == "qrsign":
        st = _settings()
        url = _pub_url(st)
        if not url:
            raise HTTPException(400, "Set up Phone results first (Setup > Phone results) - the sign points to that page")
        pdf, label = heatsheet.qr_sign_pdf(m, url, stream=bool(_stream(st))), "results sign"
    elif kind == "referee2":
        pdf, label = heatsheet.referee2_pdf(m, licensee), "referee program"
    elif kind in ("referee3a", "referee3b", "referee3c"):
        import referee3
        v = kind[-1].upper()
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = _two_copies(referee3.referee3_pdf(m, licensee, v, tag=f"MD1|{d.name}|R|{stamp}", layout=layout, copy="official"),
                          referee3.referee3_pdf(m, licensee, v, tag=f"MD1|{d.name}|RX|{stamp}", copy="reference"))
        label = f"referee program {v} - {referee3.VARIANTS[v][5]}"
        scans.save_print(d, stamp, {"kind": kind, "pages": layout})
    elif kind in ("results", "results-splits"):
        try:
            m["records_broken"] = _records_broken(d, m)
        except Exception as x:
            print("results records:", x)
        m["score_limits"] = _dbinfo(d).get("scoring") or {}
        pdf, label = heatsheet.results_pdf(m, db, licensee, splits=kind == "results-splits"), "results"
    elif kind == "psych":
        import reports
        try:
            m["records"] = _program_records(d)
        except Exception as x:
            print("psych records:", x)
        pdf, label = reports.psych_pdf(m, licensee), "psych sheet"
    elif kind == "dq":
        import reports
        pdf, label = reports.dq_summary_pdf(m, licensee), "DQ summary"
    elif kind == "scores":
        import reports
        sc = _dbinfo(d).get("scoring") or {}
        if sc.get("method"):
            sc = {**sc, "host_teams": sc.get("host_teams") or _host_team_nos(d, m)}
        pdf, label = reports.team_scores_pdf(m, sc, licensee=licensee), "team scores"
    elif kind == "timeline":
        gap = _meta(d).get("session_break")
        pdf, label = heatsheet.timeline_pdf(m, licensee, gap_min=gap if isinstance(gap, int) else None), "timeline"
    elif kind == "timeline-big":
        gap = _meta(d).get("session_break")
        pdf, label = heatsheet.timeline_big_pdf(m, licensee, gap_min=gap if isinstance(gap, int) else None), "timeline (big)"
    elif kind == "softtouch":
        pdf, label = heatsheet.softtouch_pdf(m, licensee), "soft touch backup times"
    elif kind == "watches":
        tol = float(_settings().get("time_tolerance") or 0.30)
        ask, rec, ok = set(_meta(d).get("watch_ask") or []), set(_record_watch(d, m)), set(_meta(d).get("time_ok") or {})
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = heatsheet.watches_pdf(m, tol, licensee, ask=ask, rec=rec, ok=ok, tag=f"MD1|{d.name}|W|{stamp}", layout=layout)
        label = "watches needed"
        scans.save_print(d, stamp, {"kind": kind, "pages": layout})
        rows = heatsheet.watches_needed(m, tol, ask=ask, rec=rec, ok=ok)
        if rows:                       # the Enter watch times box lists the sheet as printed
            mt = _meta(d)
            mt["watch_sheet"] = {"printed": time.strftime("%I:%M %p").lstrip("0"), "keys": [r["key"] for r in rows]}
            _save(d, mt)
    elif kind == "timer":
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = heatsheet.timer_pdf(m, licensee, lane=lane or None, tag=f"MD1|{d.name}|T|{stamp}", layout=layout)
        label = "timer sheets" + (f" lane {lane}" if lane else "")
        scans.save_print(d, stamp, {"kind": kind, "pages": layout})
    elif kind == "timerqr":
        base = _timer_phone_url(d)
        qr = lambda ln: base + ("&" if "?" in base else "?") + f"lane={ln}"
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = heatsheet.timer_pdf(m, licensee, lane=lane or None, qr=qr, tag=f"MD1|{d.name}|T|{stamp}", layout=layout)
        label = "timer sheets with QR" + (f" lane {lane}" if lane else "")
        scans.save_print(d, stamp, {"kind": kind, "pages": layout})
    elif kind == "lanes":
        pdf, label = heatsheet.lanes_pdf(_lanes_info(d)), "lane assignments"
    elif kind == "dqcodes":
        pdf, label = heatsheet.dqcodes_pdf(), "DQ codes"
    elif kind == "relayslips":
        import relayslips
        if not relayslips.relay_entries(m, team, sort, day)[1]:
            raise HTTPException(400, "No relay entries yet" + (f" on day {day}" if day else "") + " - print Blank relay slips instead")
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = relayslips.relay_slips_pdf(m, team=team, sort=sort, day=day, tag=f"MD1|{d.name}|S|{stamp}", layout=layout)
        scans.save_print(d, stamp, {"kind": kind, "slips": layout})
        tm = (m["teams"].get(team) or {}).get("abbr") if team else ""
        label = "relay slips" + (f" {tm}" if tm else "") + (f" day {day}" if day else "")
    elif kind == "relayblank":
        import relayslips
        stamp, layout = time.strftime("%y%m%d%H%M%S"), {}
        pdf = relayslips.blank_slips_pdf(m, event=event, per_event=n, tag=f"MD1|{d.name}|S|{stamp}", layout=layout)
        label = "blank relay slips"
        scans.save_print(d, stamp, {"kind": kind, "slips": layout})
    elif kind == "awards":             # Avery 5160 award labels: top 12 individual, top 3 relays
        import awards
        try:
            sigs = (_dbinfo(d).get("scoring") or {}).get("sigs") or {}
            scored = {v["ptr"] for v in m["events"] if sigs.get(str(v["ptr"])) and sigs.get(str(v["ptr"])) == meetdb.event_sig(m, v["ptr"])}
            if events:                  # the Awards tab: just the events checked there
                pick = {int(x) for x in str(events).split(",") if x.strip().isdigit()}
                scored = scored & pick
                if not scored:
                    raise ValueError("None of the checked events is scored - score them first (Score event)")
            pdf = awards.awards_pdf(m, event=event, skip=skip, scored=scored)
        except ValueError as x:
            raise HTTPException(400, str(x))
        v = next((v for v in m["events"] if v["ptr"] == event), None)
        label = "award labels" + (f" event {v['no']}{v.get('ltr') or ''}" if v else "")
    elif kind == "awardstest":
        import awards
        pdf, label = awards.test_pdf(m), "award labels TEST sheet"
    else:
        raise HTTPException(404)
    name = f"{_stem(m['meet']['name'])} {label}.pdf"
    _activity(d, f"print_{kind}")
    if mark:                            # printed (or saved as a PDF to print) - not a Preview
        _mark_printed(d, kind)
    disp = "attachment" if download else "inline"
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'{disp}; filename="{name}"',
                                                                 "Cache-Control": "no-store"})   # a reprint is always made fresh


# ---- direct printing: straight to the Windows printer, no browser or print dialog ---------
import printing  # noqa: E402


@app.get("/api/printers")
def printers_list():
    st = _settings()
    ps = printing.printers()
    return {"available": printing.available(), "printers": ps, "chosen": st.get("print_printer") or ""}


@app.get("/api/meets/{mid}/awards")
def awards_list(mid: str):
    """The Awards tab: every event with placed swims - its labels, whether it's scored, and whether its labels
    were printed (and if the results changed since)."""
    import awards
    d = _dir(mid)
    db = _dbfile(d)
    if not db.exists():
        return {"events": []}
    m = meetdb.load(db)
    sigs = (_dbinfo(d).get("scoring") or {}).get("sigs") or {}
    printed = _meta(d).get("awards_printed") or {}
    out = []
    for v in sorted(m["events"], key=lambda v: (v.get("order") or (99, v["no"]), v["no"])):
        rows = awards.labels(m, v["ptr"])
        if not rows:
            continue
        sig = meetdb.event_sig(m, v["ptr"])
        pr = printed.get(str(v["ptr"])) or {}
        out.append({"ptr": v["ptr"], "no": f"{v['no']}{v.get('ltr') or ''}", "label": rows[0]["event"],
                    "scored": bool(sigs.get(str(v["ptr"]))) and sigs.get(str(v["ptr"])) == sig,
                    "printed": pr.get("at"), "changed": bool(pr.get("at")) and pr.get("sig") != sig, "labels": rows})
    return {"events": out}


@app.post("/api/meets/{mid}/awards/printed")
def awards_printed(mid: str, body: dict):
    """{ptrs: [...], on}: mark events' award labels as printed (or not)."""
    d = _dir(mid)
    m = meetdb.load(_dbfile(d))
    mt = _meta(d)
    pr = dict(mt.get("awards_printed") or {})
    for p in body.get("ptrs") or []:
        if body.get("on"):
            pr[str(int(p))] = {"at": time.strftime("%Y-%m-%d %H:%M"), "sig": meetdb.event_sig(m, int(p))}
        else:
            pr.pop(str(int(p)), None)
    mt["awards_printed"] = pr
    _save(d, mt)
    return awards_list(mid)


@app.post("/api/meets/{mid}/db/print/{kind}")
def db_print(mid: str, kind: str, body: dict):
    """Print a report straight to the printer: {copies, printer, lane}. The printer choice is remembered."""
    copies = max(1, min(50, int(body.get("copies") or 1)))
    printer = (body.get("printer") or "").strip()
    st = _settings()
    if printer != st.get("print_printer", ""):
        st["print_printer"] = printer
        _write_settings(st)
    r = db_report(mid, kind, 0, int(body.get("lane") or 0), team=int(body.get("team") or 0), sort=str(body.get("sort") or "team"),
                  event=int(body.get("event") or 0), n=int(body.get("n") or 3), day=int(body.get("day") or 0),
                  skip=int(body.get("skip") or 0), events=str(body.get("events") or ""), mark=1)
    name = re.search(r'filename="([^"]+)"', r.headers.get("content-disposition", ""))
    try:
        out = printing.print_pdf(r.body, printer, copies, name.group(1)[:-4] if name else kind)
    except Exception as e:
        raise HTTPException(400, str(e))
    _dblog(_dir(mid), f"Printed {name.group(1)[:-4] if name else kind} x{copies} on {out['printer']}", "print")
    return out


# ---- send results: every file that goes out after the meet ---------------------------------
def _fmr(d: Path):
    """The signed Final Meet Report the user added to the meet's documents (scan / photo / PDF)."""
    docs = sorted((d / "docs").iterdir(), key=lambda f: -f.stat().st_mtime) if (d / "docs").exists() else []
    return next((f for f in docs if re.search(r"final|meet.?report|fmr", f.name, re.I)), None)


def _activity(d: Path, key: str):
    """Remember when the operator did something (printed a report, downloaded the backup...) for the checklist."""
    try:
        info = _dbinfo(d)
        info.setdefault("activity", {})[key] = time.strftime("%Y-%m-%d %H:%M")
        (_dbdir(d) / "info.json").write_text(json.dumps(info))
    except Exception:
        pass


@app.post("/api/meets/{mid}/db/activity")
def db_activity(mid: str, body: dict):
    key = str(body.get("key") or "")
    if key not in ("console", "gettimes"):
        raise HTTPException(400, "unknown activity")
    _activity(_dir(mid), key)
    return {"ok": True}


@app.get("/api/meets/{mid}/operator")
def operator_status(mid: str):
    """What the computer operator has done for this meet, worked out from the meet itself."""
    d = _dir(mid)
    meta = _meta(d)
    out = {"has_db": _dbfile(d).exists(), "sent": meta.get("sent", {}), "ended": meta.get("ended", "")}
    if not out["has_db"]:
        return out
    info = _dbinfo(d)
    m = meetdb.load(_dbfile(d))
    act = [e for e in m["entries"] if not e["scr"]]
    with_entries = {e["event"] for e in act}
    sc = info.get("scoring") or {}
    sigs = sc.get("sigs") or {}
    done_ev = [p for p in with_entries if all(e["time"] or (e["stat"] or "").strip() in ("Q", "F", "D", "R")
                                               for e in act if e["event"] == p and e["heat"])]
    scored = [p for p in sc.get("events", []) if p in with_entries]
    stale = [p for p in scored if sigs.get(str(p)) and sigs.get(str(p)) != meetdb.event_sig(m, p)]
    out.update({
        "activity": info.get("activity", {}), "timers": info.get("timers"), "created": info.get("created", ""),
        "source": info.get("source", ""),
        "entries": len(act), "unseeded": sum(1 for e in act if not e["heat"] or not e["lane"]),
        "scratches": sum(1 for e in m["entries"] if e["scr"]),
        "events": len(with_entries), "events_done": len(done_ev),
        "events_started": sum(1 for p in with_entries if any(e["time"] or (e["stat"] or "").strip() for e in act if e["event"] == p)),
        "scored": len(scored) - len(stale), "stale": len(stale),
        "dqs": sum(1 for e in act if (e["stat"] or "").strip() in ("Q", "F", "D")),
        "noshows": sum(1 for e in act if (e["stat"] or "").strip() == "R"),
    })
    return out


@app.get("/api/meets/{mid}/send")
def send_status(mid: str):
    d = _dir(mid)
    meta = _meta(d)
    out = {"has_db": _dbfile(d).exists(), "sent": meta.get("sent", {}), "fmr": None,
           "docs": [f.name for f in sorted((d / "docs").iterdir())] if (d / "docs").exists() else []}
    f = _fmr(d)
    if f:
        out["fmr"] = f.name
    if out["has_db"]:
        m = meetdb.load(_dbfile(d))
        evs = {}
        for e in m["entries"]:
            if e["scr"]:
                continue
            v = evs.setdefault(e["event"], [0, 0])
            v[0] += 1
            v[1] += bool(e["time"] or (e["stat"] or "").strip())
        out["events"] = {"total": len(evs), "done": sum(1 for a, b in evs.values() if a and b == a),
                         "started": sum(1 for a, b in evs.values() if b)}
        out["dqs"] = sum(1 for e in m["entries"] if (e["stat"] or "").strip() in ("Q", "F", "D"))
        out["teams"] = [{"no": t["no"], "name": t.get("name") or t.get("abbr"), "abbr": t.get("abbr") or ""}
                        for t in sorted(m["teams"].values(), key=lambda t: t.get("name") or "")
                        if any(e["team"] == t["no"] and not e["scr"] for e in m["entries"])]
    return out


@app.post("/api/meets/{mid}/send/mark")
def send_mark(mid: str, body: dict):
    d = _dir(mid)
    meta = _meta(d)
    sent = meta.setdefault("sent", {})
    if body.get("on"):
        sent[body["item"]] = time.strftime("%Y-%m-%d %H:%M")
    else:
        sent.pop(body["item"], None)
    _save(d, meta)
    return {"sent": sent}


# ---- meet-board (spectator TVs + stream overlay at the pool) ----------------
import meetboard


@app.get("/api/install")
def install_info():
    """Where this Windows MeetDeck runs from, and whether it still has to move to its install folder
    (%LOCALAPPDATA%\\Programs\\MeetDeck): it moves by itself unless that would lock phones out (Windows Firewall)."""
    f = DATA_ROOT / "move_pending.txt"
    lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    return {"root": str(mbmanager.ROOT), "windows": mbmanager.available(),
            "move_pending": bool(lines) and mbmanager.available(), "to": lines[1] if len(lines) > 1 else ""}


@app.post("/api/install/move")
def install_move():
    """Move to the install folder now (MeetDeck restarts). Phones and other laptops can't reach MeetDeck afterwards
    until an administrator allows it through Windows Firewall."""
    if not mbmanager.available():
        raise HTTPException(400, "Only the Windows MeetDeck installs itself")
    (DATA_ROOT / "move_force.txt").write_text("1")
    threading.Thread(target=updater.restart, args=(1.0,), daemon=True).start()
    return {"ok": True}


@app.get("/api/meetboard/local")
def meetboard_local():
    """This PC's meet-board (Experimental > Meet-board): installed, running, starting/downloading, last error."""
    return mbmanager.status()


@app.post("/api/meetboard/local/start")
def meetboard_local_start():
    if not mbmanager.available():
        raise HTTPException(400, "Only the Windows MeetDeck runs meet-board")
    threading.Thread(target=mbmanager.start, daemon=True).start()
    return mbmanager.status()


def _meetboard_doc(mid: str) -> dict:
    d = _dir(mid)
    if not _dbfile(d).exists():
        raise HTTPException(400, "No meet database yet - open Run the meet first")
    import updater as _up
    doc = meetboard.startlist(meetdb.load(_dbfile(d)), f"MeetDeck {_up.version()}", _usc if _settings().get("usc_on", True) else None)
    doc["meet"]["id"] = mid          # meet-board echoes it back, so MeetDeck can tell the board has another meet
    name = (_meta(d).get("name") or "").strip()
    if name:                         # MeetDeck's name for the meet wins over the one typed in Meet Manager
        doc["meet"]["name"] = name
    return doc


@app.get("/api/meets/{mid}/meetboard.json")
def meetboard_json(mid: str):
    """The start lists in meet-board's format. The database page posts this to the meet-board from the
    browser (the timing laptop is on the pool network even when MeetDeck runs on the server)."""
    doc = _meetboard_doc(mid)
    return {**doc, "summary": meetboard.summary(doc), "sig": _doc_sig(doc)}


@app.post("/api/meets/{mid}/meetboard/sent")
def meetboard_sent(mid: str, body: dict):
    """The browser sent these start lists to the meet board: remember what went out."""
    d = _dir(mid)
    meta = _meta(d)
    meta["mb_sig"] = str(body.get("sig") or "")[:32]
    _save(d, meta)
    return {"ok": True}


@app.get("/api/meets/{mid}/meetboard/changed")
def meetboard_changed(mid: str):
    """Whether the start lists changed since they were last sent to the meet board."""
    sent = _meta(_dir(mid)).get("mb_sig")
    try:
        now = _doc_sig(_meetboard_doc(mid))
    except HTTPException:
        return {"changed": False}
    return {"changed": bool(sent) and sent != now, "sent": bool(sent)}


@app.post("/api/meets/{mid}/meetboard/send")
def meetboard_send(mid: str):
    """Send from MeetDeck itself - used when the browser can't reach the meet-board directly."""
    url = _settings().get("meetboard_url")
    if not url:
        raise HTTPException(400, "Set the meet-board address in Setup first")
    doc = _meetboard_doc(mid)
    if not doc.get("events"):
        raise HTTPException(400, "No event has heats yet, so there's nothing to send. Seed the heats first (Run the meet: "
                                 "the yellow Not seeded note on an event), then send again.")
    try:
        got = meetboard.send(url, doc)
    except OSError as e:
        raise HTTPException(502, f"Can't reach the meet-board at {url} ({getattr(e, 'reason', e)})")
    except RuntimeError as e:
        raise HTTPException(502, f"meet-board: {e}")
    meta = _meta(_dir(mid))
    meta["mb_sig"] = _doc_sig(doc)
    _save(_dir(mid), meta)
    return {**got, "summary": meetboard.summary(doc), "via": "server"}


_CC = {"at": 0.0, "heats": None, "live": None, "err": None}


@app.get("/api/meets/{mid}/console_check")
def console_check(mid: str):
    """Cross-check each heat against what meet-board saw the console show (times and places). Read-only."""
    d = _dir(mid)
    st = _settings()
    url = st.get("meetboard_url")
    if not _scoreboard(st):
        return {"heats": {}, "off": True}
    if not url:
        return {"heats": {}, "error": "no meet-board set up"}
    auto = _autotimes(st)
    if time.time() - _CC["at"] > (3 if auto else 8):       # automatic times: notice the next race sooner
        try:
            heats, live = meetboard.console_results(url, with_live=True)
            _CC.update(heats=heats, live=live, err=None)
        except (OSError, RuntimeError) as e:
            _CC.update(heats=None, live=None, err=str(getattr(e, "reason", e)))
        _CC["at"] = time.time()
    if _CC["heats"] is None:
        return {"heats": {}, "error": _CC["err"], "autotimes": auto}
    return {"heats": meetboard.console_check(meetdb.load(_dbfile(d)), _CC["heats"]), "live": _CC["live"],
            "autotimes": auto}


@app.post("/api/meetboard/test")
def meetboard_test(body: dict):
    try:
        url = meetboard.normalize_url(body.get("url") or _settings().get("meetboard_url") or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not url:
        raise HTTPException(400, "Enter the meet-board address first")
    try:
        return {"url": url, **meetboard.ping(url)}
    except OSError as e:
        raise HTTPException(502, f"Can't reach {url} from MeetDeck ({getattr(e, 'reason', e)})")
    except RuntimeError as e:
        raise HTTPException(502, str(e))


@app.get("/api/meets/{mid}/send/{group}.zip")
def send_zip(mid: str, group: str):
    """All the files for one recipient in a zip: coaches (initial results), final (48-hour email),
    keep (season records)."""
    d = _dir(mid)
    if not _dbfile(d).exists():
        raise HTTPException(400, "No meet database yet - open Run the meet first")
    import heatsheet
    m = _fill_details(d, meetdb.load(_dbfile(d)))
    lic = (_dbinfo(d).get("hyb") or "")[28:78].strip() or _any_licensee()
    stem = _stem(m["meet"]["name"])
    m["score_limits"] = _dbinfo(d).get("scoring") or {}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if group in ("coaches", "final", "keep"):
            z.writestr(f"{stem} results.pdf", heatsheet.results_pdf(m, _dbfile(d), _report_header(d)))
        if group in ("coaches", "final"):
            data, name = results_mod.hy3_zip(m, _dbfile(d), lic, int(_dbinfo(d).get("result_exports", 0)) or 1)
            for n in zipfile.ZipFile(io.BytesIO(data)).namelist():
                z.writestr(n, zipfile.ZipFile(io.BytesIO(data)).read(n))
        if group == "teams":        # each team's own Team Manager results zip, all in one download
            counts = _dbinfo(d).get("result_exports_team") or {}
            for t in sorted(m["teams"].values(), key=lambda t: t.get("name") or ""):
                if not any(e["team"] == t["no"] and not e["scr"] for e in m["entries"]):
                    continue
                data, name = results_mod.hy3_zip(m, _dbfile(d), lic, int(counts.get(str(t["no"]), 0)) or 1, t["no"])
                tn = re.sub(r'[^A-Za-z0-9 ._-]', '', t.get("name") or t.get("abbr") or str(t["no"])).strip()
                z.writestr(name if t.get("name", "") in name else f"{tn} - {name}", data)
        if group == "final":
            f = _fmr(d)
            if f:
                z.write(f, f.name)
        if group in ("final", "keep"):     # Utah Top 50 also wants the Meet Manager backup
            r = db_backup(mid)
            z.writestr(r.headers["content-disposition"].split('filename="')[1].rstrip('"'), r.body)
        if group == "keep":
            if (_dbdir(d) / "log.jsonl").exists():
                lines = [json.loads(x) for x in (_dbdir(d) / "log.jsonl").read_text().splitlines() if x.strip()]
                z.writestr(f"{stem} change log.txt", "\r\n".join(f"{l['when']}  {l['msg']}" for l in lines))
            for f in (d / "docs").iterdir() if (d / "docs").exists() else []:
                z.write(f, f"documents/{f.name}")
    label = {"coaches": "results for coaches", "final": "final results (48-hour)", "keep": "meet records",
             "teams": "Team Manager results by team"}.get(group, group)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{stem} {label}.zip"'})


TIMING = Path(__file__).parent / "timing"


import updater


# ---- contacts: swim coaches and meet officials ---------------------------------------------
CONTACTS = DATA_ROOT / "contacts.json"
ROLES = ["Head coach", "Assistant coach", "Athletic director", "Meet referee", "Administrative official", "Starter",
         "Stroke & turn judge", "Timer", "Announcer", "Other"]


def _contacts() -> list:
    try:
        return json.loads(CONTACTS.read_text()) if CONTACTS.exists() else []
    except ValueError:
        return []


def _save_contacts(cs: list):
    tmp = CONTACTS.with_suffix(".tmp")
    tmp.write_text(json.dumps(cs, indent=1))
    os.replace(tmp, CONTACTS)


_SCHOOL_SUFFIX = re.compile(r"\s+(swim(ming)?(\s*(&|and)\s*div(e|ing))?(\s+team)?|swim\s+team)$", re.I)
_SCHOOL_WORD = re.compile(r"\b(high|school|academy|prep|hs|college|district)\b", re.I)


def _school_key(x: str) -> str:
    x = re.sub(r"[^a-z0-9 ]", " ", (x or "").lower())
    x = re.sub(r"\b(high school|high|school|hs|swim team|swimming|swim)\b", " ", x)
    return " ".join(x.split())


def _coach_emails(teams: list, files: list | None = None) -> list:
    """Coach emails for a meet: the teams' emails (entry files and the meet database), who sent the entry files,
    and coaches in Contacts whose school is one of the meet's teams ("Ben Lomond" matches "Ben Lomond High School")."""
    hosts = _hosts()
    keys = {k for t in teams for k in (_school_key(t.get("name")), _school_key(t.get("short")), _school_key(_school_of(t, hosts))) if k}
    codes = {(t.get("code") or "").upper() for t in teams if t.get("code")}
    src = [t.get("email", "") for t in teams] + [f.get("source", "") for f in files or []]
    for c in _contacts():
        if "coach" not in (c.get("role") or "").lower():
            continue
        sk = _school_key(c.get("school"))
        if sk and (sk in keys or (c.get("school") or "").upper() in codes):
            src.append(c.get("email", ""))
    return sorted({e.lower() for x in src for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", x or "")})


def _school_of(team: dict, hosts: list | None = None) -> str:
    """A meet team's school name: the Schools-tab name when its team code matches, else the name minus "Swim Team"/"Swimming"."""
    code = (team.get("code") or "").upper()
    for h in hosts if hosts is not None else _hosts():
        if code and code in [c.upper() for c in h.get("team_codes", [])]:
            return h.get("name", "")
    return _SCHOOL_SUFFIX.sub("", (team.get("name") or "").strip())


def _schools() -> list:
    """Schools for the contacts picker: the Schools tab, every school seen in a meet, and any school already on a contact.
    Intrasquad teams (Purple, White, Stansbury Blue...) are left out."""
    hosts = _hosts()
    names = {h.get("name", "") for h in hosts} | {c.get("school", "") for c in _contacts()}
    for d in DATA.iterdir():
        if (d / "meta.json").exists() and (d / "files").exists():
            try:
                for p in _parsed(d):
                    names |= {n for n in (_school_of(t, hosts) for t in p["teams"].values()) if _SCHOOL_WORD.search(n)}
            except Exception:
                pass
    return sorted({n.strip() for n in names if n and n.strip()}, key=str.lower)


@app.get("/api/contacts")
def contacts_list():
    return {"contacts": _contacts(), "roles": ROLES, "schools": _schools()}


@app.post("/api/contacts")
def contacts_save(body: dict):
    """Add or change one contact ({id?, name, role, school, email, phone, notes}), or several ({contacts: [...]})."""
    cs = _contacts()
    items = body.get("contacts") or [body]
    out = []
    for c in items:
        c = {k: (str(c.get(k) or "")).strip() for k in ("id", "name", "role", "school", "email", "phone", "notes", "source")}
        if not (c["name"] or c["email"] or c["phone"]):
            raise HTTPException(400, "A contact needs a name, an email or a phone number")
        c["updated"] = time.strftime("%Y-%m-%d")
        old = next((x for x in cs if x["id"] == c["id"]), None) if c["id"] else None
        if old:
            old.update({k: v for k, v in c.items() if k != "source" or v})
            out.append(old)
        else:
            c["id"] = secrets.token_hex(4)
            c["added"] = c["updated"]
            cs.append(c)
            out.append(c)
    cs.sort(key=lambda x: (x.get("school", "").lower(), x.get("role", "") != "Head coach", x.get("name", "").lower()))
    _save_contacts(cs)
    return {"contacts": cs, "saved": out}


@app.delete("/api/contacts/{cid}")
def contacts_delete(cid: str):
    cs = [c for c in _contacts() if c["id"] != cid]
    _save_contacts(cs)
    return {"contacts": cs}


def _looks_like_person(s: str, school: str) -> bool:
    w = s.split()
    return 2 <= len(w) <= 4 and not re.search(r"\d|school|high|swim|team|club|academy|box|street|road|drive|ave\b", s, re.I) \
        and s.lower() != (school or "").lower() and all(x[:1].isupper() for x in w if x[:1].isalpha())


@app.get("/api/contacts/suggest")
def contacts_suggest():
    """Coaches found in your meets - entry files (team contact lines) and Meet Manager team records -
    that aren't in Contacts yet."""
    have_email = {c["email"].lower() for c in _contacts() if c.get("email")}
    have_name = {(c.get("name", "").lower(), c.get("school", "").lower()) for c in _contacts()}
    found = {}

    def add(name, school, email, phone, where, role="Head coach"):
        email = (email or "").strip()
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", email)
        email = m.group(0).lower() if m else ""
        name = (name or "").strip()
        if not (email or name):
            return
        if (email and email in have_email) or (name and (name.lower(), school.lower()) in have_name):
            return
        key = email or f"{name.lower()}|{school.lower()}"
        f = found.setdefault(key, {"name": "", "role": role, "school": school, "email": email, "phone": "", "seen": []})
        f["name"] = f["name"] or name
        f["phone"] = f["phone"] or (phone or "").strip()
        if where not in f["seen"]:
            f["seen"].append(where)

    for d in sorted(DATA.iterdir()):
        if not (d / "meta.json").exists():
            continue
        meet = _meta(d).get("name", d.name)
        if (d / "files").exists():
            for p in _parsed(d):
                for t in p["teams"].values():
                    who = t.get("addr1", "") if _looks_like_person(t.get("addr1", ""), t.get("name", "")) else ""
                    add(who, t.get("name", ""), t.get("email"), t.get("phone"), meet)
                    for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", t.get("source", "") or ""):
                        add("", t.get("name", ""), e, "", meet)
        if _dbfile(d).exists():
            try:
                for t in meetdb.load(_dbfile(d))["teams"].values():
                    head = t.get("head") or (t.get("addr1") if _looks_like_person(t.get("addr1", ""), t["name"]) else "")
                    add(head, t["name"], t.get("email"), t.get("day_tel") or t.get("cell"), meet)
                    if t.get("asst") and t.get("asst") != head:
                        add(t["asst"], t["name"], "", "", meet, "Assistant coach")
            except Exception:
                pass
    return {"suggestions": sorted(found.values(), key=lambda f: (f["school"].lower(), f["name"].lower()))}


@app.get("/api/version")
def app_version():
    return {"version": updater.version(), "windows": updater.supported()}


@app.get("/api/update")
def update_check(fresh: int = 0):
    return updater.check(bool(fresh))


@app.post("/api/update/install")
def update_install(force: int = 0):
    try:
        return updater.install()
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Update failed: {e}")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(STATIC / "meetdeck.ico")


@app.get("/static/{name}")
def static_file(name: str):
    f = STATIC / Path(name).name
    if not f.is_file() or f.suffix not in (".js", ".css", ".png", ".ico", ".svg"):
        raise HTTPException(404)
    return FileResponse(f)


@app.get("/logos/")
def logos_index():
    f = DATA_ROOT / "logos" / "index.html"
    if not f.exists():
        raise HTTPException(404, "No logos yet")
    return FileResponse(f)


@app.get("/logos/logos.zip")
def logos_zip():
    d = DATA_ROOT / "logos"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(d.glob("*.png")) + [d / "schools.json"]:
            if f.exists():
                z.write(f, f.name)
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="Utah 3A-4A logos.zip"'})


@app.get("/logos/{name}")
def logo_file(name: str):
    f = DATA_ROOT / "logos" / Path(name).name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)


@app.get("/download/MeetDeck-Windows.zip")
def windows_app():
    """The stand-alone Windows version (built by windows/build.sh into data/downloads)."""
    f = DATA_ROOT / "downloads" / "MeetDeck-Windows.zip"
    if not f.exists():
        raise HTTPException(404, "The Windows version hasn't been built yet")
    return FileResponse(f, filename="MeetDeck-Windows.zip", media_type="application/zip")


# ---- timing bridge through this server ----
# The bridge (in the Windows app, or timing\bridge.py) only listens on 127.0.0.1:8766 of the computer the
# console is plugged into. A browser on another computer can't reach that, so the page talks to it through
# here: /api/bridge/<path> -> http://127.0.0.1:8766/<path> on the MeetDeck computer.
BRIDGE_LOCAL = os.environ.get("MEETDECK_BRIDGE", "http://127.0.0.1:8766").rstrip("/")
_BRIDGE_PATHS = {"status", "races", "race", "meet", "log", "sequence", "debug",
                 "connect", "disconnect", "download", "sim/load", "ping", "listen", "probe", "files", "file", "reconnect"}


def _bridge_call(method: str, path: str, query: str, body: bytes) -> tuple[int, bytes]:
    import urllib.error
    import urllib.request
    url = f"{BRIDGE_LOCAL}/{path}" + (f"?{query}" if query else "")
    req = urllib.request.Request(url, data=body if method == "POST" else None, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:      # probes and listens take a while
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return 502, json.dumps({"error": f"The timing bridge isn't running on the MeetDeck computer ({e})",
                                "no_bridge": True}).encode()


@app.api_route("/api/bridge/{path:path}", methods=["GET", "POST"])
async def bridge_proxy(path: str, request: Request):
    if path not in _BRIDGE_PATHS:
        raise HTTPException(404)
    from starlette.concurrency import run_in_threadpool
    body = await request.body() if request.method == "POST" else b""
    code, data = await run_in_threadpool(_bridge_call, request.method, path, request.url.query, body)
    return Response(data, status_code=code, media_type="application/json")


@app.get("/timing/bridge.zip")
def bridge_zip():
    """Everything the timing laptop needs (Python + pyserial)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("cts.py", "sim.py", "bridge.py", "emulator.py", "README.txt"):
            if (TIMING / f).exists():
                z.write(TIMING / f, f"timing-bridge/{f}")
        z.writestr("timing-bridge/start-bridge.bat", "@echo off\r\ncd /d %~dp0\r\npython -m pip install --quiet pyserial\r\npython bridge.py\r\npause\r\n")
        z.writestr("timing-bridge/start-simulator.bat", "@echo off\r\ncd /d %~dp0\r\npython bridge.py --sim\r\npause\r\n")
        z.writestr("timing-bridge/start-emulator.bat",
                   "@echo off\r\ncd /d %~dp0\r\npython -m pip install --quiet pyserial\r\npython emulator.py --list\r\n"
                   "echo.\r\nset /p P=COM port the EMULATOR uses (Meet Manager gets the other end), e.g. COM6: \r\n"
                   "python emulator.py %P%\r\npause\r\n")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="timing-bridge.zip"'})


# ---- timer phones: each lane's timers type their watch times on a phone (pool wifi) instead of paper ----
# A phone picks its lane (and is Timer 1, 2 or 3 on it) and enters each heat's watch time. The time goes straight
# into that lane's Timer box like typing it on the run page - the phone's latest time wins.
# Every phone time is kept beside the meet (phone_watches) and logged.

def _timer_pin(d: Path) -> str:
    meta = _meta(d)
    if not meta.get("timer_pin"):
        meta["timer_pin"] = "%04d" % secrets.randbelow(10000)
        _save(d, meta)
    return meta["timer_pin"]


def _timer_meet(mid: str, pin: str = "") -> Path:
    d = _dir(mid)                       # no PIN: anyone on the pool wifi picks a lane
    if not _dbfile(d).exists():
        raise HTTPException(400, "This meet has no meet database yet")
    return d


def _lan_ip() -> str:
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


# ---- other devices: phones, other laptops and the meet board's TVs reaching this PC ----------
import sys  # noqa: E402
import winfw  # noqa: E402


def _listening_lan() -> bool:
    """Is this MeetDeck listening on the network right now (not only 127.0.0.1)?"""
    import socket
    ip = _lan_ip()
    if ip.startswith("127."):
        return False
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((ip, int(os.environ.get("MEETDECK_PORT", "8001")))) == 0


@app.get("/api/remote")
def remote_status():
    """Setup > Other devices: whether it's on, whether MeetDeck is listening for them yet (it restarts to switch),
    and whether Windows Firewall lets them in."""
    st = _settings()
    on, port = winfw.remote_on(st), int(os.environ.get("MEETDECK_PORT", "8001"))
    fw = winfw.lets_in(Path(sys.executable), fresh=True) if winfw.is_windows() and on else None
    return {"windows": winfw.is_windows(), "on": on, "listening": _listening_lan(), "firewall": fw,
            "fixed": bool(os.environ.get("MEETDECK_HOST")), "url": f"http://{_lan_ip()}:{port}/"}


@app.post("/api/remote")
def remote_set(body: dict):
    """Turn Other devices on or off. On: MeetDeck's Windows Firewall rule (one administrator prompt on this PC's
    screen, when it isn't there yet). Either way MeetDeck (and meet-board) restart to listen the new way."""
    if not winfw.is_windows():
        raise HTTPException(400, "Only the Windows version of MeetDeck has this setting")
    if os.environ.get("MEETDECK_HOST"):
        raise HTTPException(400, "MEETDECK_HOST in Documents\\MeetDeck\\meetdeck.env decides this - remove that line first")
    on = bool(body.get("on"))
    st = _settings()
    st["allow_remote"] = on
    _write_settings(st)
    asked = False
    if on and winfw.lets_in(Path(sys.executable), fresh=True) is not True:
        asked = winfw.allow(Path(sys.executable))
    if mbmanager.available() and mbmanager.running():
        threading.Thread(target=lambda: (mbmanager.stop_all(), mbmanager.autostart(SETTINGS)), daemon=True).start()
    threading.Thread(target=updater.restart, args=(3.0,), daemon=True).start()
    return {"ok": True, "on": on, "firewall_asked": asked}


@app.get("/api/timer")
def timer_meets(meet: str = ""):
    """The meets a timer phone can pick (newest first, with a meet database, plus `meet` - the one its link names);
    `current`: that one, else today's, else the newest."""
    out = []
    for d in DATA.iterdir():
        if (d / "meta.json").exists() and _dbfile(d).exists():
            m = _meta(d)
            out.append({"id": d.name, "name": m.get("name", ""), "date": m.get("date", ""), "created": m.get("created", 0)})
    out.sort(key=lambda x: (x["date"], x["created"]), reverse=True)
    today = time.strftime("%Y-%m-%d")
    cur = next((x["id"] for x in out if x["date"] == today), out[0]["id"] if out else None)
    top = out[:12]
    named = next((x for x in out if x["id"] == meet), None)
    if named:
        cur = meet
        if named not in top:
            top.insert(0, named)
    return {"meets": top, "current": cur}


_TIMER_SEEN = {}            # (meet, lane) -> {device: (timer slot, last seen)}: spots two phones on one lane as the same timer


@app.get("/api/timer/{mid}/lane/{lane}")
def timer_lane(mid: str, lane: int, pin: str = "", device: str = "", slot: int = 0):
    """Every heat with a swimmer in `lane`, in swim order, with the times the timers have in, and the heat in the
    water now (from meet-board)."""
    d = _timer_meet(mid, pin)
    m = meetdb.load(_dbfile(d))
    meta = _meta(d)
    phone = meta.get("phone_watches") or {}
    evs = {v["ptr"]: v for v in m["events"]}
    rows = []
    for e in m["entries"]:
        if e.get("lane") != lane or not e.get("heat") or e.get("scr"):
            continue
        v = evs.get(e["event"]) or {}
        rows.append({"key": e["key"], "evno": v.get("no"), "event": meetdb.ev_label(m, e["event"]), "heat": e["heat"],
                     "who": meetdb.who(m, e), "watch": e.get("watch") or 0, "watch2": e.get("watch2") or 0, "watch3": e.get("watch3") or 0,
                     "time": e.get("time") or 0, "stat": (e.get("stat") or "").strip(), "phone": phone.get(e["key"]) or {},
                     "order": (list(v.get("order") or [99, v.get("no") or 0]), e["heat"])})
    # heats with nobody in this lane still show, so the timer can follow along heat by heat
    have = {(r["evno"], r["heat"]) for r in rows}
    seen = set()
    for e in m["entries"]:
        if not e.get("heat") or e.get("scr"):
            continue
        v = evs.get(e["event"]) or {}
        k = (v.get("no"), e["heat"])
        if k in have or k in seen:
            continue
        seen.add(k)
        rows.append({"key": "", "empty": True, "evno": v.get("no"), "event": meetdb.ev_label(m, e["event"]), "heat": e["heat"],
                     "who": "", "watch": 0, "watch2": 0, "watch3": 0, "time": 0, "stat": "", "phone": {},
                     "order": (list(v.get("order") or [99, v.get("no") or 0]), e["heat"])})
    rows.sort(key=lambda r: r["order"])
    for r in rows:
        r.pop("order", None)
    now = None
    url = _settings().get("meetboard_url")
    if url:
        try:
            code, body = meetboard._req(url.rstrip("/") + "/api/now", timeout=2)
            if code == 200:
                now = body
        except Exception:
            pass
    given, slot, clash = slot if slot in (1, 2, 3) else 0, None, None
    if device:                          # the first phone on a lane is its Timer 1, the second Timer 2
        dev = re.sub(r"[^A-Za-z0-9]", "", device)[:40]
        ln = meta.setdefault("timer_devices", {}).setdefault(str(lane), {})
        if dev not in ln:
            taken = set(ln.values())
            ln[dev] = given or next((k for k in (1, 2, 3) if k not in taken), 1)
            _save(d, meta)
        slot = given or ln[dev]
        seen = _TIMER_SEEN.setdefault((d.name, lane), {})
        nowt = time.time()
        seen[dev] = (slot, nowt)
        # another phone on this lane, active in the last 3 minutes, set to the same timer
        if any(o != dev and s2 == slot and nowt - t2 < 180 for o, (s2, t2) in seen.items()):
            clash = slot
    return {"meet": meta.get("name", ""), "lane": lane, "rows": rows, "now": now, "locked": bool(meta.get("locked")), "slot": slot,
            "clash": clash}


@app.get("/api/meets/{mid}/phone-stamp")
def phone_stamp(mid: str):
    """Changes whenever a timer's phone sends a time - the run page checks this to refresh."""
    pw = _meta(_dir(mid)).get("phone_watches") or {}
    vs = [v for x in pw.values() for v in x.values() if isinstance(v, dict)]
    last = max((max(v.get("at", ""), v.get("photo_at", "")) for v in vs), default="")
    return {"stamp": f"{sum(len(x) for x in pw.values())}|{sum(len(v.get('photos') or []) for v in vs)}|{last}"}


@app.post("/api/timer/{mid}/time")
def timer_time(mid: str, body: dict):
    """A timer phone's watch time: {pin, key, slot: 1|2, t: "1:05.32" or "" to clear, lane}."""
    d = _timer_meet(mid, body.get("pin"))
    meta = _meta(d)
    if meta.get("locked"):
        raise HTTPException(423, "This meet is locked - the final results were sent.")
    key, slot = str(body.get("key") or ""), int(body.get("slot") or 1)
    if slot not in (1, 2, 3):
        raise HTTPException(400, "Timer must be 1, 2 or 3")
    raw = str(body.get("t") or "").strip()
    try:
        t = meetdb.parse_time(raw) if raw else 0
    except ValueError:
        raise HTTPException(400, f"\"{raw}\" isn't a time")
    if t and not (5 <= t < 3600):
        raise HTTPException(400, "That time doesn't look right")
    m = meetdb.load(_dbfile(d))
    try:
        e = meetdb.find(m, key)
    except KeyError:
        raise HTTPException(404, "No such swim")
    pw = meta.setdefault("phone_watches", {}).setdefault(key, {})
    dev = re.sub(r"[^A-Za-z0-9]", "", str(body.get("device") or ""))[:40]
    old = pw.get(str(slot)) or {}
    if dev and old.get("t") and old.get("dev") and old["dev"] != dev and not body.get("force") and abs(old["t"] - t) >= 0.005:
        raise HTTPException(409, f"Another phone already saved Timer {slot}'s time for this swim ({meetdb.fmt_time(old['t'])}). "
                                 f"If you're a different timer, tap Timer {slot} at the top to switch, then save. "
                                 f"Tap Save again to replace it anyway.")
    pw[str(slot)] = {"t": t, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "lane": body.get("lane"), "dev": dev,
                     **{k: old[k] for k in ("photos", "reads", "photo_at") if k in old}}     # keep the watch photos
    _save(d, meta)
    field = {1: "watch", 2: "watch2", 3: "watch3"}[slot]
    have = float(e.get(field) or 0)
    if have and abs(have - t) < 0.005:
        return {"ok": True, "status": "same", "note": "Matches the time already in."}
    if not t and not have:
        return {"ok": True, "status": "cleared"}
    w = {1: float(e.get("watch") or 0), 2: float(e.get("watch2") or 0), 3: float(e.get("watch3") or 0)}
    w[slot] = t
    st = _settings()
    args = {"key": key, "t1_s": meetdb.fmt_time(w[1]) if w[1] else "", "t2_s": meetdb.fmt_time(w[2]) if w[2] else "",
            "t3_s": meetdb.fmt_time(w[3]) if w[3] else "", "keep_slots": True, "tol": float(st.get("time_tolerance") or 0.30)}
    use = (meta.get("time_ok") or {}).get(key)
    if use in ("pad", "backup", "watch"):
        args["use"] = use
    ops, msg = meetdb.op_watches(m, **args)
    _snapshot(d, "before: " + msg)
    meetdb.apply(_dbfile(d), ops)
    _dblog(d, msg + f" - from timer {slot}'s phone, lane {body.get('lane') or e.get('lane')}")
    return {"ok": True, "status": "saved"}


@app.post("/api/timer/{mid}/noshow")
def timer_noshow(mid: str, body: dict):
    """A timer marks their lane's swimmer as a no show (or takes it back): {key, on, slot, lane}."""
    d = _timer_meet(mid, body.get("pin"))
    meta = _meta(d)
    if meta.get("locked"):
        raise HTTPException(423, "This meet is locked - the final results were sent.")
    key, on = str(body.get("key") or ""), bool(body.get("on"))
    m = meetdb.load(_dbfile(d))
    try:
        e = meetdb.find(m, key)
    except KeyError:
        raise HTTPException(404, "No such swim")
    stat = (e.get("stat") or "").strip()
    src = f" - from timer {body.get('slot') or '?'}'s phone, lane {body.get('lane') or e.get('lane')}"
    if on:
        if stat == "R":
            return {"ok": True, "status": "same"}
        if e.get("time") or stat:
            raise HTTPException(409, "The table already has a result for this swim - tell the timing table.")
        ops, msg = meetdb.op_result(m, key, time_s="", stat="R")
    else:
        if stat != "R":
            return {"ok": True, "status": "same"}
        ops, msg = meetdb.op_result(m, key, time_s="", stat="")
        msg = f"No show taken back for {meetdb.who(m, e)} in {meetdb.ev_label(m, e['event'])}"
    meta.setdefault("phone_watches", {}).setdefault(key, {})["ns"] = {"on": on, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                                     "slot": body.get("slot")}
    _save(d, meta)                      # bumps the phone stamp so the run page refreshes
    _snapshot(d, "before: " + msg)
    meetdb.apply(_dbfile(d), ops)
    _dblog(d, msg + src)
    return {"ok": True, "status": "saved"}


WATCH_SYSTEM = ("You read swim-meet stopwatches from phone photos. Report the main stopped time on the display "
                "(the big digits), not the time of day, a date, a lap counter or memory number. Stopwatches show "
                "minutes:seconds.hundredths; the hundredths are often smaller digits at the right, and the colon or "
                "apostrophe may be faint (1'02\"34 means 1:02.34; 0 02 81 means 0:02.81). If a split and a total are "
                "both shown, give the total. Never guess a digit you can't see.\n"
                "Answer with exactly one line and nothing else:\n"
                "TIME m:ss.hh            (when every digit is clear; write it with : and . like 1:02.34)\n"
                "TIME m:ss.hh UNSURE why (when you can read it but a digit is doubtful)\n"
                "NONE why                (when there is no readable stopwatch time)")


def _read_watch(img):
    """Read the time off a photo of a stopwatch with Claude (if a Claude API key is set up). Returns
    (seconds or None, note). The timer always checks it on the phone before saving."""
    import base64
    import claude_api
    key = _ckey(_settings())
    if not key:
        return None, "no Claude key"
    im = img.copy(); im.thumbnail((1280, 1280))
    buf = io.BytesIO(); im.save(buf, "JPEG", quality=85)
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(buf.getvalue()).decode()}},
               {"type": "text", "text": "What time does this stopwatch show?"}]
    r = claude_api.call(key, content, max_tokens=2000, system=WATCH_SYSTEM, timeout=40)   # room for the model to think on a hard photo
    text = (r.get("text") or "").strip()
    try:
        with open(DATA_ROOT / "watch_reads.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + (text.replace("\n", " | ")[:300] or "(empty)")
                    + f"  [{r.get('model')} out={(r.get('usage') or {}).get('output_tokens')} {r.get('ms')}ms]\n")
    except OSError:
        pass
    # TIME <digits however they're separated: 1:02.34, 1'02"34, 0 06 76, 0:06 76> [UNSURE why]
    m = re.search(r"TIME\s*[:=]?\s*([0-9][0-9 :.'’\"”]*[0-9])(?:\s+UNSURE\s*(.*))?", text, re.I)
    if not m:      # answered in a sentence: take a clear m:ss.hh out of it, but flag it for checking
        m3 = re.search(r"\b(\d{1,2}:\d{2}\.\d{2})\b", text)
        if m3 and not re.search(r"\bNONE\b", text):
            try:
                return meetdb.parse_time(m3.group(1)), "check every digit"
            except ValueError:
                pass
        m2 = re.search(r"NONE\s*(.*)", text, re.I)
        return None, (m2.group(1).strip(" -:") if m2 else "couldn't read it")[:100] or "couldn't read it"
    digits = re.sub(r"\D", "", m.group(1))
    if not 3 <= len(digits) <= 6:
        return None, f"read '{m.group(1).strip()}'"
    raw = digits          # last two are hundredths, two before seconds, the rest minutes
    try:
        sec = meetdb.parse_time(raw)
    except ValueError:
        return None, f"read '{m.group(1).strip()}'"
    if not (1 <= sec < 3600):
        return None, f"read '{m.group(1).strip()}' - doesn't look like a swim time"
    unsure = m.group(2) is not None
    return sec, ((m.group(2) or "").strip(" -:")[:100] or "not sure of every digit") if unsure else ""


@app.get("/api/watch-reads")
def watch_reads(n: int = 30):
    """The last few raw answers from reading watch photos (for checking a misread)."""
    try:
        lines = (DATA_ROOT / "watch_reads.log").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    return {"lines": lines[-max(1, min(n, 200)):]}


@app.post("/api/timer/{mid}/photo")
async def timer_photo(mid: str, pin: str = Form(""), key: str = Form(""), slot: int = Form(1), lane: str = Form(""),
                      file: UploadFile = File(...), auto: int = Form(0), device: str = Form("")):
    """A timer phone's photo of the stopwatch: kept with the swim (the record, in place of the paper sheet), and
    read if it can be. auto=1 (the phone already moved on to the next heat): a clear reading is saved as this timer's
    watch time right here; an unsure one waits on the phone for the timer to check."""
    d = _timer_meet(mid, pin)
    if slot not in (1, 2, 3):
        raise HTTPException(400, "Timer must be 1, 2 or 3")
    data = await file.read()
    if len(data) > 25_000_000:
        raise HTTPException(400, "Photo too big")
    from PIL import Image, ImageOps
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    except Exception:
        raise HTTPException(400, "That isn't a photo")
    img.thumbnail((1600, 1600))
    pdir = d / "timer_photos"
    pdir.mkdir(exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_-]", "_", key) + f"-t{slot}-{time.strftime('%H%M%S')}.jpg"
    img.save(pdir / name, "JPEG", quality=82)
    meta = _meta(d)
    pw = meta.setdefault("phone_watches", {}).setdefault(key, {}).setdefault(str(slot), {})
    pw.setdefault("photos", []).append(name)
    pw["photo_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save(d, meta)
    import asyncio
    try:
        read, note = await asyncio.to_thread(_read_watch, img)
    except Exception as e:
        read, note = None, str(e)[:120]
    if read:
        meta = _meta(d)
        pw = meta.setdefault("phone_watches", {}).setdefault(key, {}).setdefault(str(slot), {})
        pw.setdefault("reads", {})[name] = {"read": round(read, 2), "note": note}
        _save(d, meta)
    saved, why = False, ""
    if auto and read and not note:
        try:
            e = meetdb.find(meetdb.load(_dbfile(d)), key)
            if (e.get("stat") or "").strip() == "R":
                why = "marked no show"
            else:
                r = timer_time(mid, {"pin": pin, "key": key, "slot": slot, "t": meetdb.fmt_time(read), "lane": lane,
                                     "device": device})
                saved = r.get("status") in ("saved", "same")
        except HTTPException as x:          # locked meet, another phone's time for this timer, ...
            why = str(x.detail)
        except Exception as x:
            why = str(x)[:120]
    return {"ok": True, "photo": name, "read": meetdb.fmt_time(read) if read else None, "note": note,
            "saved": saved, "not_saved": why}


@app.get("/api/meets/{mid}/timer_photo/{name}")
def timer_photo_get(mid: str, name: str):
    f = _dir(mid) / "timer_photos" / Path(name).name
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="image/jpeg")


def _timer_phone_url(d: Path) -> str:
    """The link a timer's phone opens: the internet link while it's on (the trycloudflare address changes whenever
    MeetDeck restarts), otherwise the pool wifi address."""
    if TUNNEL["url"]:
        return f"{TUNNEL['url']}/t/{_timer_token(d)}"
    port = int(os.environ.get("MEETDECK_PORT", "8001"))
    return f"http://{_lan_ip()}:{port}/timer?meet={d.name}"


# ---- scanned paper: a folder the scanner saves into, brought into the meet and read by Claude ----
import scans  # noqa: E402

SCAN_SEEN = DATA.parent / "scan_seen.json"


def _scan_state(mid: str) -> dict:
    st = _settings()
    return {"folder": st.get("scan_folder") or "", "receiving": st.get("scan_meet") == mid,
            "other_meet": st.get("scan_meet") if st.get("scan_meet") not in (None, "", mid) else "",
            "folder_ok": bool(st.get("scan_folder")) and Path(st["scan_folder"]).is_dir(),
            "key_set": bool(_ckey(st)), "on": _claude(st), "auto_read": st.get("scan_auto_read", True)}


@app.get("/api/meets/{mid}/scans")
def scans_list(mid: str):
    d = _dir(mid)
    db = _dbfile(d)
    idx = scans.load(d)
    m = meetdb.load(db) if db.exists() else {"events": [], "entries": [], "athletes": {}, "teams": {}}
    meets = []
    for x in DATA.iterdir() if DATA.is_dir() else []:
        try:
            mt = _meta(x)
            meets.append({"id": x.name, "name": mt.get("name", x.name), "date": mt.get("date", "")})
        except Exception:
            pass
    meets.sort(key=lambda x: x["date"], reverse=True)
    return {**_scan_state(mid), "scans": scans.check(m, idx, d), "meets": meets[:20]}


@app.post("/api/meets/{mid}/scans/setup")
def scans_setup(mid: str, body: dict):
    """{folder?, receive?, auto_read?}: the scanner's folder (on this PC), and whether new scans come to this meet."""
    _dir(mid)
    st = _settings()
    if "folder" in body:
        f = (body.get("folder") or "").strip().strip('"')
        if f and not Path(f).is_dir():
            raise HTTPException(400, f"There's no folder {f} on this computer")
        if f != st.get("scan_folder"):
            st["scan_folder"] = f
            st["scan_since"] = time.time() - 60         # only files saved from now on (and the last minute)
    if "receive" in body:
        st["scan_meet"] = mid if body["receive"] else ("" if st.get("scan_meet") == mid else st.get("scan_meet", ""))
    if "auto_read" in body:
        st["scan_auto_read"] = bool(body["auto_read"])
    _write_settings(st)
    return _scan_state(mid)


@app.post("/api/meets/{mid}/scans/upload")
async def scans_upload(mid: str, file: UploadFile = File(...)):
    d = _dir(mid)
    data = await file.read()
    try:
        rec = scans.add(d, data, file.filename or "scan.pdf", "upload")
    except ValueError as e:
        raise HTTPException(400, str(e))
    st = _settings()
    if _ckey(st) and st.get("scan_auto_read", True):
        scans.read_async(d, rec["id"], st["claude_key"], st.get("claude_model") or "")
    return scans_list(mid)


@app.post("/api/meets/{mid}/scans/orient")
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


@app.post("/api/meets/{mid}/scans/crop")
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


@app.post("/api/meets/{mid}/scans/{sid}/read")
def scans_read(mid: str, sid: str):
    d = _dir(mid)
    key = _ckey(_settings())
    if not key:
        raise HTTPException(400, "Turn on Claude API under Setup > Experimental and add the key first")
    if not any(s["id"] == sid for s in scans.load(d)["scans"]):
        raise HTTPException(404, "No such scan")
    scans.update(d, lambda idx: [x.update(status="reading", error="") for x in idx["scans"] if x["id"] == sid])
    scans.read_async(d, sid, key, _settings().get("claude_model") or "")
    return scans_list(mid)


@app.get("/api/meets/{mid}/scans/{sid}/file")
def scans_file(mid: str, sid: str):
    d = _dir(mid)
    rec = next((s for s in scans.load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        raise HTTPException(404)
    return FileResponse(scans.path_of(d, rec), media_type=scans.EXTS.get(rec["ext"], "application/octet-stream"),
                        headers={"Content-Disposition": f'inline; filename="{rec["name"]}"'})


_SCAN_PNG = {}


@app.get("/api/meets/{mid}/scans/{sid}/page/{n}.png")
def scans_page_png(mid: str, sid: str, n: int):
    """One page of a scan as a PNG (PDF scans rendered), for the preview that marks a heat or lane on it."""
    from fastapi.responses import Response
    d = _dir(mid)
    rec = next((s for s in scans.load(d)["scans"] if s["id"] == sid), None)
    if not rec:
        raise HTTPException(404)
    k = (mid, sid, int(n), json.dumps([rec.get("turned"), rec.get("cropped")], sort_keys=True))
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
    return Response(_SCAN_PNG[k], media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.post("/api/meets/{mid}/scans/mark")
def scans_mark(mid: str, body: dict):
    """{item, state: "applied" | "dismissed" | ""}: what the operator did with a DQ the referee wrote."""
    d = _dir(mid)
    item, state = str(body.get("item") or ""), str(body.get("state") or "")
    if state not in ("applied", "dismissed", ""):
        raise HTTPException(400, "bad state")

    def fn(idx):
        if state:
            idx["marks"][item] = state
        else:
            idx["marks"].pop(item, None)
    scans.update(d, fn)
    if state:
        _dblog(d, (f"Scanned finish order {item.split(':', 2)[2].rsplit(':', 1)[0]} {state}" if item.endswith(":order")
                   else f"Scanned referee DQ {item.split(':', 2)[2]} {state}"), "scan")
    return scans_list(mid)


def _scan_to_drive(d: Path, sid: str):
    """Back a scan up to the meet's Google Drive folder, in a Scans subfolder (once, under the name it was given)."""
    st = _settings()
    if not _drive_can_write(st) or _meta(d).get("no_drive"):
        return
    rec = next((x for x in scans.load(d)["scans"] if x["id"] == sid), None)
    if not rec or rec.get("drive_at") or rec.get("status") != "done":
        return
    data = scans.path_of(d, rec).read_bytes()
    path = _meet_drive_path(_meta(d)) + ["Scans"]
    try:
        _drive_upload(st, path, rec["name"], data,
                         mime=scans.EXTS.get(rec["ext"], "application/octet-stream"))
        scans.update(d, lambda idx: [x.update(drive_at=time.strftime("%Y-%m-%d %H:%M"), drive_err="") for x in idx["scans"] if x["id"] == sid])
    except Exception as e:
        scans.update(d, lambda idx: [x.update(drive_err=str(e)[:200]) for x in idx["scans"] if x["id"] == sid])
        print("scan to drive:", e)


WATCH_FAR = 2.0     # a scanned watch time further than this from the pad / button is taken as a misread, not entered


def _scan_watches(d: Path, sid: str):
    """A read timer sheet: put each written watch time into that swim's Timer 1/2/3 box - only boxes that are still
    empty, never over a time already in (typed, from a phone or an earlier scan). Times far from the pad and button
    are left out as likely misreads. What happened to each is kept on the scan for the Scans tab."""
    rec = next((x for x in scans.load(d)["scans"] if x["id"] == sid), None)
    if not rec or rec.get("status") != "done" or not _dbfile(d).exists():
        return
    pages = [p for p in rec.get("pages") or [] if p.get("kind") == "timer"]
    if not pages:
        return
    m = meetdb.load(_dbfile(d))
    evs = {v["ptr"]: v for v in m["events"]}
    out, locked = [], bool(_meta(d).get("locked"))
    for p in pages:
        t = (rec.get("qr") or {}).get(str(p.get("page"))) or {}
        lay = (scans.load_print(d, t["stamp"]).get("pages") or {}).get(str(t.get("page"))) if t else None
        for h in p.get("heats") or []:
            for w in h.get("watches") or []:
                lane, key = w.get("lane"), None
                for x in lay or []:
                    if x.get("event") == h.get("event") and x.get("heat") == h.get("heat"):
                        key = (x.get("lanes") or {}).get(str(lane)) or key
                if not key:
                    key = next((e["key"] for e in m["entries"] if (evs.get(e["event"]) or {}).get("no") == h.get("event")
                                and e.get("heat") == h.get("heat") and e.get("lane") == lane and not e.get("scr")), None)
                base = {"event": h.get("event"), "heat": h.get("heat"), "lane": lane}
                for slot, raw in enumerate((w.get("times") or [])[:3], 1):
                    raw = (raw or "").strip()
                    if not raw:
                        continue
                    r = dict(base, slot=slot, raw=raw, unsure=bool(w.get("unsure")))
                    try:
                        clean = re.sub(r"[^0-9:.]", "", raw.replace(",", "."))
                        sec_ok = all(int(x) < 60 for x in re.findall(r":(\d{2})", clean))
                        tv = meetdb.parse_time(clean) if sec_ok else 0
                    except ValueError:
                        tv = 0
                    if not (5 <= tv < 3600):
                        out.append(dict(r, status="unreadable")); continue
                    r["t"] = round(tv, 2)
                    if not key:
                        out.append(dict(r, status="no swimmer")); continue
                    m = meetdb.load(_dbfile(d))
                    try:
                        e = meetdb.find(m, key)
                    except KeyError:
                        out.append(dict(r, status="no swimmer")); continue
                    r["key"] = key
                    field = {1: "watch", 2: "watch2", 3: "watch3"}[slot]
                    have = float(e.get(field) or 0)
                    if have:
                        out.append(dict(r, status="same" if abs(have - tv) < 0.005 else "differs", have=have)); continue
                    refs = [float(x) for x in (e.get("pad"), e.get("backup")) if x and float(x) > 0]
                    if not refs:                # no pad or button: check it against the other timers instead
                        others = []
                        for k2, r2 in enumerate((w.get("times") or [])[:3], 1):
                            if k2 != slot and (r2 or "").strip():
                                try:
                                    others.append(meetdb.parse_time(re.sub(r"[^0-9:.]", "", r2.replace(",", "."))))
                                except ValueError:
                                    pass
                        refs = [x for x in others + [float(e.get(f) or 0) for f in ("watch", "watch2", "watch3")] if 5 <= x < 3600]
                    if refs and min(abs(tv - x) for x in refs) > WATCH_FAR:
                        out.append(dict(r, status="far")); continue
                    if (e.get("stat") or "").strip() == "R":
                        out.append(dict(r, status="no show")); continue
                    if locked:
                        out.append(dict(r, status="locked")); continue
                    wv = {1: float(e.get("watch") or 0), 2: float(e.get("watch2") or 0), 3: float(e.get("watch3") or 0)}
                    wv[slot] = tv
                    args = {"key": key, "t1_s": meetdb.fmt_time(wv[1]) if wv[1] else "", "t2_s": meetdb.fmt_time(wv[2]) if wv[2] else "",
                            "t3_s": meetdb.fmt_time(wv[3]) if wv[3] else "", "keep_slots": True,
                            "tol": float(_settings().get("time_tolerance") or 0.30)}
                    use = (_meta(d).get("time_ok") or {}).get(key)
                    if use in ("pad", "backup", "watch"):
                        args["use"] = use
                    ops, msg = meetdb.op_watches(m, **args)
                    _snapshot(d, "before: " + msg)
                    meetdb.apply(_dbfile(d), ops)
                    _dblog(d, msg + f" - Timer {slot} from the scanned timer sheet", "scan")
                    out.append(dict(r, status="entered"))
    scans.update(d, lambda idx: [x.update(watch_fill=out, watch_at=time.strftime("%Y-%m-%d %H:%M:%S")) for x in idx["scans"] if x["id"] == sid])


_SCAN_WATCH_LOCK = threading.Lock()


def _scan_after_read(d: Path, sid: str):
    try:
        with _SCAN_WATCH_LOCK:          # one sheet at a time into the meet database
            _scan_watches(d, sid)
    except Exception as x:
        print("scan watches:", x)
    _scan_to_drive(d, sid)


scans.ON_READ = lambda d, sid: threading.Thread(target=_scan_after_read, args=(d, sid), daemon=True).start()


def _scan_drive_backfill():
    """Scans read before Drive backup existed: send each once."""
    for md in DATA.iterdir():
        try:
            if (md / "scans" / "index.json").exists():
                for rec in scans.load(md)["scans"]:
                    if rec.get("status") == "done" and not rec.get("drive_at") and not rec.get("drive_err"):
                        _scan_to_drive(md, rec["id"])
        except Exception as x:
            print("scan drive backfill:", md, x)


def _scan_tidy_old(folder: str):
    """Scans brought in before files were tidied: move them from the scanner's root folder into their meet's
    subfolder and rename them to what they are (once, at start-up)."""
    for md in DATA.iterdir():
        try:
            idx = scans.load(md) if (md / "scans" / "index.json").exists() else None
        except Exception:
            idx = None
        if not idx:
            continue
        mm = _meta(md)
        for rec in idx["scans"]:
            f = Path(folder) / (rec.get("name") or "")
            if rec.get("source") != "folder" or rec.get("src_path") or not f.is_file():
                continue
            try:
                sub = Path(folder) / scans.safe_name(f"{mm.get('date', '')} {mm.get('name', '')}".strip(), 80)
                sub.mkdir(exist_ok=True)
                dest = sub / f.name
                shutil.move(str(f), str(dest))
                scans.update(md, lambda ix, rid=rec["id"], p=str(dest): [x.update(src_path=p) for x in ix["scans"] if x["id"] == rid])
                scans.tidy(md, rec["id"])
            except Exception as x:
                print("scan tidy old:", f, x)


_TODAY_MEET = {"at": 0.0, "day": "", "mid": None}


def _today_meet():
    """The one (non-test) meet dated today, or None (none, or more than one). Looked up at most once a minute."""
    day = time.strftime("%Y-%m-%d")
    if _TODAY_MEET["day"] == day and time.time() - _TODAY_MEET["at"] < 60:
        return _TODAY_MEET["mid"]
    found = []
    for d in DATA.iterdir() if DATA.is_dir() else []:
        try:
            meta = _meta(d)
        except Exception:
            continue
        if meta.get("date") == day and not _is_test(meta):
            found.append(d.name)
    _TODAY_MEET.update(at=time.time(), day=day, mid=found[0] if len(found) == 1 else None)
    return _TODAY_MEET["mid"]


def _scan_receiver(st: dict):
    """The meet new scans without a MeetDeck QR go to. "Receive scans" is set per meet and easily left on an earlier
    meet: when it points at a meet that isn't today's and one meet is dated today, today's meet takes over (and the
    setting moves with it, so the Scans panel shows it)."""
    mid = st.get("scan_meet") or ""
    today = _today_meet()
    if today and mid != today:
        try:
            old = _meta(_dir(mid)) if mid else {}
        except HTTPException:
            old = {}
        if old.get("date") != time.strftime("%Y-%m-%d"):
            st2 = _settings()
            st2["scan_meet"] = today
            _write_settings(st2)
            _dblog(_dir(today), "Scans now come to this meet (today's meet)"
                   + (f" - they were set to go to {old.get('name') or mid}" if mid else ""), "scan")
            return today
    return mid


@app.post("/api/meets/{mid}/scans/{sid}/move")
def scans_move(mid: str, sid: str, body: dict):
    """{to: meet id}: a scan that came into the wrong meet goes to the right one (and is read again there)."""
    d, to = _dir(mid), _dir(str(body.get("to") or ""))
    if to == d:
        return scans_list(mid)
    rec = next((x for x in scans.load(d)["scans"] if x["id"] == sid), None)
    if not rec:
        raise HTTPException(404, "No such scan")
    data = scans.path_of(d, rec).read_bytes()
    new = scans.add(to, data, rec.get("original_name") or rec["name"], rec.get("source") or "folder")
    if rec.get("src_path"):
        scans.update(to, lambda idx, rid=new["id"], p=rec["src_path"]: [x.update(src_path=p) for x in idx["scans"] if x["id"] == rid])
    scans.update(d, lambda idx: idx["scans"].__setitem__(slice(None), [x for x in idx["scans"] if x["id"] != sid]))
    try:
        scans.path_of(d, rec).unlink()
        (d / "scans" / f"{rec['id']}.orig{rec['ext']}").unlink(missing_ok=True)      # the sideways original, if turned
    except OSError:
        pass
    _dblog(d, f"Scan {rec['name']} moved to {_meta(to).get('name', to.name)}", "scan")
    _dblog(to, f"Scan received: {rec.get('original_name') or rec['name']} (moved from {_meta(d).get('name', d.name)})", "scan")
    st = _settings()
    if _ckey(st) and st.get("scan_auto_read", True):
        scans.read_async(to, new["id"], st["claude_key"], st.get("claude_model") or "")
    return scans_list(mid)


def _scan_watch():
    """Every few seconds: new files in the scanner's folder go into the meet set to receive them (copied - the
    scanner's own files are left alone), and are read if the Claude key is set."""
    import time as _t
    sizes, tidied = {}, False
    while True:
        _t.sleep(4)
        try:
            st = _settings()
            folder = st.get("scan_folder")
            mid = _scan_receiver(st) if folder else st.get("scan_meet")
            if not tidied:
                tidied = True
                if folder and Path(folder).is_dir():
                    _scan_tidy_old(folder)
                threading.Thread(target=_scan_drive_backfill, daemon=True).start()
            if not folder or not Path(folder).is_dir():
                continue
            try:
                d = _dir(mid) if mid else None       # no meet set to receive: only scans whose QR names their meet
            except HTTPException:
                d = None
            seen = json.loads(SCAN_SEEN.read_text()) if SCAN_SEEN.exists() else {}
            since = float(st.get("scan_since") or 0)
            changed = False
            for f in sorted(Path(folder).iterdir(), key=lambda p: p.stat().st_mtime):
                if not f.is_file() or f.suffix.lower() not in scans.EXTS or f.name.startswith("~"):
                    continue
                stt = f.stat()
                sig = f"{stt.st_size}:{int(stt.st_mtime)}"
                if seen.get(str(f)) == sig or stt.st_mtime < since:
                    continue
                if sizes.get(str(f)) != stt.st_size or _t.time() - stt.st_mtime < 3:   # still being written
                    sizes[str(f)] = stt.st_size
                    continue
                try:
                    data = f.read_bytes()
                    to = d
                    qm = scans.meet_of(data, f.name)          # the printout's QR says which meet it's from
                    if qm and qm != mid and (DATA / qm).is_dir():
                        to = DATA / qm
                    if to is None:
                        seen[str(f)] = sig
                        changed = True
                        continue
                    rec = scans.add(to, data, f.name, "folder")
                    # out of the scanner's root folder: into a subfolder for its meet (renamed once it's read)
                    try:
                        mm = _meta(to)
                        sub = Path(folder) / scans.safe_name(f"{mm.get('date', '')} {mm.get('name', '')}".strip(), 80)
                        sub.mkdir(exist_ok=True)
                        dest = sub / f.name
                        k = 2
                        while dest.exists():
                            dest = sub / f"{f.stem} {k}{f.suffix}"
                            k += 1
                        shutil.move(str(f), str(dest))
                        scans.update(to, lambda idx, rid=rec["id"], p=str(dest): [x.update(src_path=p) for x in idx["scans"] if x["id"] == rid])
                    except Exception as x:
                        print("scan move:", f, x)
                    _dblog(to, f"Scan received: {f.name}" + (" (matched to this meet by its QR code)" if to is not d else ""), "scan")
                    d_read = to
                    if _ckey(st) and st.get("scan_auto_read", True):
                        scans.read_async(d_read, rec["id"], st["claude_key"], st.get("claude_model") or "")
                except Exception as x:
                    print("scan import:", f, x)
                seen[str(f)] = sig
                changed = True
            if changed:
                SCAN_SEEN.write_text(json.dumps(seen))
        except Exception as x:
            print("scan watch:", x)


threading.Thread(target=_scan_watch, daemon=True).start()


@app.get("/api/timer-link")
def timer_link(request: Request, mid: str = ""):
    """For the run page: the address timers open on their phones, this meet's PIN, and a QR code (SVG)."""
    port = request.url.port or 8000
    lan = f"http://{_lan_ip()}:{port}/timer" + (f"?meet={mid}" if mid else "")
    public = f"{TUNNEL['url']}/t/{_timer_token(_dir(mid))}" if TUNNEL["url"] and mid else ""
    url = public or lan
    pin = ""
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    from reportlab.graphics import renderSVG
    w = QrCodeWidget(url)
    b = w.getBounds()
    dr = Drawing(220, 220, transform=[220. / (b[2] - b[0]), 0, 0, 220. / (b[3] - b[1]), 0, 0])
    dr.add(w)
    return {"url": url, "lan": lan, "public": public, "pin": pin, "qr": renderSVG.drawToString(dr),
            "tunnel": {"on": bool(_settings().get("timer_public")), "starting": TUNNEL["starting"], "error": TUNNEL["error"]}}


# ---- timer phones over the internet: a secret link per meet, through a Cloudflare tunnel ----
# Only the timer page and its three calls are reachable that way - a separate little web server on
# 127.0.0.1:8011 that the tunnel points at; the rest of MeetDeck never leaves the pool PC. The pool PC dials out to
# Cloudflare (nothing opened at the pool), and Cloudflare hands out a random https://….trycloudflare.com address
# each time the tunnel starts; the QR code on the run page always shows the current one.
from fastapi import FastAPI as _FastAPI
PUB_PORT = 8011
pub = _FastAPI(title="MeetDeck timer link", docs_url=None, redoc_url=None, openapi_url=None)
TUNNEL = {"proc": None, "url": "", "error": "", "starting": False}


def _timer_token(d: Path, new: bool = False) -> str:
    meta = _meta(d)
    if new or not meta.get("timer_token"):
        meta["timer_token"] = secrets.token_urlsafe(12)
        _save(d, meta)
    return meta["timer_token"]


def _token_meet(tok: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", tok or ""):
        raise HTTPException(404)
    for d in DATA.iterdir():
        try:
            if (d / "meta.json").exists() and _meta(d).get("timer_token") == tok:
                return d.name
        except ValueError:
            continue
    raise HTTPException(404, "This timer link has expired - scan the code at the timing table again")


@pub.get("/t/{tok}")
def pub_page(tok: str):
    _token_meet(tok)
    return FileResponse(STATIC / "timer.html", headers={"Cache-Control": "no-store"})


@pub.get("/t/{tok}/lane/{lane}")
def pub_lane(tok: str, lane: int, device: str = "", slot: int = 0):
    return timer_lane(_token_meet(tok), lane, device=device, slot=slot)


@pub.post("/t/{tok}/time")
def pub_time(tok: str, body: dict):
    return timer_time(_token_meet(tok), body)


@pub.post("/t/{tok}/noshow")
def pub_noshow(tok: str, body: dict):
    return timer_noshow(_token_meet(tok), body)


@pub.post("/t/{tok}/photo")
async def pub_photo(tok: str, key: str = Form(""), slot: int = Form(1), lane: str = Form(""), file: UploadFile = File(...),
                    auto: int = Form(0), device: str = Form("")):
    return await timer_photo(_token_meet(tok), "", key, slot, lane, file, auto, device)


def _pub_server():
    import uvicorn
    try:
        uvicorn.Server(uvicorn.Config(pub, host="127.0.0.1", port=PUB_PORT, log_level="warning")).run()
    except Exception as e:
        print("timer link server:", e)


def _cloudflared() -> Path | None:
    """cloudflared, downloaded once into MeetDeck's data folder (from Cloudflare's GitHub releases)."""
    import platform, urllib.request
    name = "cloudflared.exe" if os.name == "nt" else "cloudflared"
    f = DATA_ROOT / "bin" / name
    if f.exists():
        return f
    w = shutil.which("cloudflared")
    if w:
        return Path(w)
    asset = "cloudflared-windows-amd64.exe" if os.name == "nt" else (
        "cloudflared-linux-arm64" if platform.machine() in ("aarch64", "arm64") else "cloudflared-linux-amd64")
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".part")
    with urllib.request.urlopen("https://github.com/cloudflare/cloudflared/releases/latest/download/" + asset, timeout=60) as r, open(tmp, "wb") as o:
        shutil.copyfileobj(r, o)
    os.replace(tmp, f)
    if os.name != "nt":
        f.chmod(0o755)
    return f


def _tunnel_run():
    """Keep the tunnel up while it's switched on; note its address."""
    import subprocess
    while _settings().get("timer_public"):
        TUNNEL.update(starting=True, error="")
        try:
            exe = _cloudflared()
            p = subprocess.Popen([str(exe), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PUB_PORT}"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                                 creationflags=0x08000000 if os.name == "nt" else 0)
            TUNNEL["proc"] = p
            for line in p.stderr:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m and not TUNNEL["url"]:
                    TUNNEL.update(url=m.group(0), starting=False)
                if not _settings().get("timer_public"):
                    break
            p.kill()
        except Exception as e:
            TUNNEL["error"] = str(e)
        TUNNEL.update(proc=None, url="", starting=False)
        time.sleep(5)


def _tunnel_on():
    if TUNNEL.get("thread") and TUNNEL["thread"].is_alive():
        return
    TUNNEL["thread"] = threading.Thread(target=_tunnel_run, daemon=True)
    TUNNEL["thread"].start()


def _tunnel_strays():
    """Tunnels left running by an earlier MeetDeck (a restart or update ends MeetDeck without stopping its child):
    end every cloudflared started from MeetDeck's own copy, so they don't pile up."""
    if os.name != "nt":
        return
    import subprocess
    exe = str(DATA_ROOT / "bin" / "cloudflared.exe").replace("'", "''")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" | "
                        f"Where-Object {{ $_.ExecutablePath -eq '{exe}' }} | "
                        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                       capture_output=True, timeout=30, creationflags=0x08000000)
    except Exception as e:
        print("tunnel cleanup:", e)


def _tunnel_stop():
    p = TUNNEL.get("proc")
    if p:
        try:
            p.kill()
        except Exception:
            pass


updater.BEFORE_EXIT.append(_tunnel_stop)
# meet-board runs from app\meetboard: its Python holds files there open, so the update can't swap the app folder
# while it runs - stop it first (MeetDeck starts it again when it comes back up, if it's turned on)
updater.BEFORE_FULL_EXIT.append(mbmanager.stop_all)
updater.ON_PATCHED.append(mbmanager.after_update)


@app.on_event("startup")
def _timer_link_start():
    _tunnel_strays()
    threading.Thread(target=_pub_server, daemon=True).start()
    if _settings().get("timer_public"):
        _tunnel_on()


@app.post("/api/timer-public")
def timer_public(body: dict):
    """Switch the internet timer link on or off ({on}); {new_link: mid} makes a new secret link for a meet
    (the old one stops working)."""
    if "on" in body:
        st = _settings()
        st["timer_public"] = bool(body["on"])
        _write_settings(st)
        if st["timer_public"]:
            _tunnel_on()
        elif TUNNEL.get("proc"):
            try:
                TUNNEL["proc"].kill()
            except Exception:
                pass
    if body.get("new_link"):
        _timer_token(_dir(body["new_link"]), new=True)
    return {"on": bool(_settings().get("timer_public")), "url": TUNNEL["url"], "starting": TUNNEL["starting"], "error": TUNNEL["error"]}


@app.get("/timer")
def timer_page():
    return FileResponse(STATIC / "timer.html")


@app.get("/db")
def db_page():
    return FileResponse(STATIC / "db.html")


# ---- whole-meet backups (local + Google Drive) ---------------------------------
import backups as bk_mod

BK_ROOT = DATA_ROOT / "meet-backups"
BK_EVERY = 15 * 60          # automatic backup at most this often while a meet is being changed
BK_DRIVE_EVERY = 30 * 60    # and an automatic one goes to Drive at most this often per meet
BK_LOCK = threading.Lock()


def _version() -> str:
    try:
        return (Path(__file__).parent / "VERSION").read_text().strip()
    except OSError:
        return ""


def _bk_drive_state() -> str:
    st = _settings()
    if not st.get("backup_drive", True):
        return "off"
    return "ready" if _drive_can_write(st) else "no folder" if not st.get("drive_folder") else "read only"


def _bk_drive_copy(data: bytes, m: dict) -> bytes:
    """The copy of a backup that goes to Drive: the scanned sheets already filed in the meet's Drive Scans folder are
    left out (they are most of a big meet's backup - Region 12: 44 of 52 MB) and listed in scans/on_drive.json, so it
    fits what the Drive script can take. Restoring it brings them back from that folder (_scans_from_drive)."""
    try:
        zi = zipfile.ZipFile(io.BytesIO(data))
        idx = json.loads(zi.read("meet/scans/index.json")) if "meet/scans/index.json" in zi.namelist() else {}
    except (zipfile.BadZipFile, KeyError, ValueError):
        return data
    on = {}
    for s in idx.get("scans") or []:
        if s.get("drive_at") and s.get("id") and s.get("ext"):
            on[f"{s['id']}{s['ext']}"] = s.get("name") or ""
            on[f"{s['id']}.orig{s['ext']}"] = None            # the sideways original: comes back turned upright
    if not on:
        return data
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in zi.infolist():
            n = it.filename
            if n.startswith("meet/scans/") and n[len("meet/scans/"):] in on:
                continue
            zo.writestr(it, zi.read(n))
        zo.writestr("meet/scans/on_drive.json", json.dumps({
            "folder": _meet_drive_path(m) + ["Scans"],
            "files": {k: v for k, v in on.items() if v is not None}}, indent=1))
    return out.getvalue()


def _scans_from_drive(d: Path):
    """A meet restored from a Drive copy of its backup: put back its scanned sheets from the meet's Drive Scans folder
    (in the background; a sheet shows as missing until it's back)."""
    f = d / "scans" / "on_drive.json"
    try:
        od = json.loads(f.read_text())
    except (OSError, ValueError):
        return
    st = _settings()
    want = {k: v for k, v in (od.get("files") or {}).items() if v and not (d / "scans" / k).exists()}
    if not want or not st.get("drive_folder"):
        return
    folder = "/" + "/".join(od.get("folder") or [])
    try:
        have = {it["name"]: it for it in drive_mod.walk(st["drive_folder"])
                if it["kind"] == "file" and it["path"].rsplit("/", 1)[0] == folder}
    except Exception as e:
        print("scans from Drive:", e)
        return
    got = 0
    for stored, name in want.items():
        it = have.get(name)
        if not it:
            continue
        try:
            _, data = drive_mod.fetch("file", it["id"], name)
            (d / "scans" / stored).write_bytes(data)
            got += 1
        except Exception as e:
            print("scan from Drive:", name, e)
    if got == len(want):
        f.unlink(missing_ok=True)
    _dblog(d, f"{got} of {len(want)} scanned sheets brought back from Google Drive", "scan")


def _bk_to_drive(info: dict) -> dict:
    """Copy one backup into the meet's Drive folder: <season>/<date meet>/MeetDeck backups/."""
    st = _settings()
    if _bk_drive_state() != "ready":
        return info
    m = {"name": info.get("name") or "Meet", "date": info.get("date", ""), "season": info.get("season", ""), "created": info.get("made")}
    path = _meet_drive_path(m) + ["MeetDeck backups"]
    when = time.strftime("%Y-%m-%d %H:%M")
    try:
        data = _bk_drive_copy((BK_ROOT / info["file"]).read_bytes(), m)
        r = _drive_upload(st, path, info["file"], data)
        drive = {"ok": True, "when": when, "folder": "/".join(path), "id": r.get("id", "")}
    except Exception as e:
        drive = {"ok": False, "when": when, "tried": time.time(), "folder": "/".join(path), "error": str(e)[:300]}
    return bk_mod.update_info(BK_ROOT, info["file"], drive=drive)


def _bk_make(d: Path, reason: str, drive: str = "later") -> dict:
    """drive: 'now' uploads before returning, 'later' leaves it to the background loop, 'no' keeps it local."""
    with BK_LOCK:
        info = bk_mod.make(d, BK_ROOT, reason, _version())
    if drive == "now":
        info = _bk_to_drive(info)
    elif drive == "no":
        info = bk_mod.update_info(BK_ROOT, info["file"], drive={"skip": True})
    return info


def _bk_loop():
    """Every 5 minutes: back up meets that changed (at most every 15 min each), and copy pending backups to Drive
    (internet at the pool is off overnight, so failed copies are retried every 15 minutes)."""
    time.sleep(60)
    while True:
        try:
            have = bk_mod.listing(BK_ROOT)
            newest = {}
            for i in have:
                newest.setdefault(i["id"], i)
            for d in sorted(DATA.iterdir()) if DATA.exists() else []:
                if not (d / "meta.json").exists() or d.name.startswith("."):
                    continue
                last = newest.get(d.name)
                changed = bk_mod.last_change(d)
                if (not last or changed > last["made"] + 1) and time.time() - (last or {}).get("made", 0) >= BK_EVERY:
                    _bk_make(d, "auto")
            if _bk_drive_state() == "ready":
                have = bk_mod.listing(BK_ROOT)
                on_drive = {}
                for i in have:
                    if (i.get("drive") or {}).get("ok"):
                        on_drive[i["id"]] = max(on_drive.get(i["id"], 0), i["made"])
                seen = set()
                for i in have:                                   # newest first
                    dv = i.get("drive") or {}
                    first = i["id"] not in seen
                    seen.add(i["id"])
                    if dv.get("ok") or dv.get("skip") or time.time() - dv.get("tried", 0) < 15 * 60:
                        continue
                    if i["reason"] != "auto" or (first and i["made"] - on_drive.get(i["id"], 0) >= BK_DRIVE_EVERY):
                        r = _bk_to_drive(i)
                        if (r.get("drive") or {}).get("ok"):
                            on_drive[i["id"]] = max(on_drive.get(i["id"], 0), i["made"])
        except Exception as e:
            print("meet backups:", e)
        time.sleep(300)


threading.Thread(target=_bk_loop, daemon=True).start()


def _bk_row(i: dict) -> dict:
    return {**i, "why": bk_mod.REASONS.get(i.get("reason"), i.get("reason", "")),
            "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(i.get("made", 0))),
            "exists": (DATA / i.get("id", "x")).exists()}


@app.get("/api/backups")
def backups_list():
    names = {d.name: _meta(d).get("name", "") for d in DATA.iterdir() if (d / "meta.json").exists()} if DATA.exists() else {}
    return {"backups": [_bk_row(i) for i in bk_mod.listing(BK_ROOT)], "drive": _bk_drive_state(), "meets": names,
            "every_min": BK_EVERY // 60, "keep_auto": bk_mod.KEEP_AUTO}


@app.post("/api/meets/{mid}/backup")
def backup_now(mid: str):
    return _bk_row(_bk_make(_dir(mid), "manual", drive="now"))


@app.get("/api/backups/file/{name}")
def backup_download(name: str):
    try:
        p = bk_mod.check_name(BK_ROOT, name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "backup not found")
    return FileResponse(p, filename=name, media_type="application/zip")


@app.post("/api/backups/file/{name}/drive")
def backup_send_drive(name: str):
    if _bk_drive_state() != "ready":
        raise HTTPException(400, "Google Drive write access isn't set up yet (Setup → Google Drive folder and Drive write access)")
    try:
        bk_mod.check_name(BK_ROOT, name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "backup not found")
    r = _bk_to_drive(bk_mod.get_info(BK_ROOT, name))
    if not r["drive"].get("ok"):
        raise HTTPException(502, f"Couldn't copy it to Google Drive: {r['drive'].get('error')}")
    return _bk_row(r)


@app.delete("/api/backups/file/{name}")
def backup_delete(name: str):
    try:
        bk_mod.check_name(BK_ROOT, name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "backup not found")
    bk_mod.delete(BK_ROOT, name)
    return {"ok": True}


RESTORING = set()


def _bk_restore(data: bytes, mode: str, label: str) -> dict:
    """mode 'replace': the meet with the backup's id is backed up, then replaced. 'copy': restored as a new meet.
    A backup of a meet that no longer exists comes back under its own id either way."""
    import shutil as _sh
    try:
        man, _ = bk_mod.read(data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    mid = man.get("id") or ""
    cur = DATA / mid if re.fullmatch(r"[a-z0-9]{8}", mid or "") else None
    with BK_LOCK:
        if cur and cur.exists():
            if mode == "replace":
                with_bk = bk_mod.make(cur, BK_ROOT, "restore", _version())
                RESTORING.add(mid)          # the auto-publish / backup loops leave this meet alone meanwhile
                try:
                    # Windows: the open meet database can't be deleted - close it, then move the old folder aside in
                    # one step (never half-deleted), and only then unpack the backup
                    aside = DATA / f".old-{mid}-{int(time.time())}"
                    for i in range(20):
                        meetdb.close(_dbfile(cur))
                        try:
                            cur.rename(aside)
                            break
                        except OSError:
                            time.sleep(0.5)
                    else:
                        raise HTTPException(409, "The meet's files are in use - close it on any open page and try again")
                    new = bk_mod.restore(data, DATA, mid)
                    _sh.rmtree(aside, ignore_errors=True)
                finally:
                    RESTORING.discard(mid)
            else:
                with_bk = None
                new = bk_mod.restore(data, DATA, secrets.token_hex(4), rename=f"{man.get('name') or 'Meet'} (restored copy)")
        else:
            with_bk = None
            new = bk_mod.restore(data, DATA, mid or None)
    d = DATA / new
    meta = _meta(d)
    meta["restored"] = {"from": label, "made": man.get("made"), "when": time.time()}
    _save(d, meta)
    if (d / "scans" / "on_drive.json").exists():      # a Drive copy: its scanned sheets come back from Drive
        threading.Thread(target=_scans_from_drive, args=(d,), daemon=True).start()
    return {"id": new, "name": meta.get("name"), "replaced": bool(with_bk), "saved_first": with_bk and with_bk["file"]}


@app.post("/api/backups/file/{name}/restore")
def backup_restore(name: str, body: dict):
    try:
        p = bk_mod.check_name(BK_ROOT, name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "backup not found")
    return _bk_restore(p.read_bytes(), body.get("mode", "replace"), name)


@app.post("/api/backups/restore-upload")
async def backup_restore_upload(file: UploadFile = File(...), mode: str = "replace"):
    return _bk_restore(await file.read(), mode, f"uploaded {file.filename}")


@app.get("/api/backups/drive")
def backups_on_drive():
    st = _drive_cfg()
    try:
        items = [it for it in drive_mod.walk(st["drive_folder"]) if it["kind"] == "file" and bk_mod.is_backup_name(it["name"])]
    except drive_mod.NotShared as e:
        raise HTTPException(403, f"Couldn't open the Drive folder: {e}")
    items.sort(key=lambda i: i["name"].rsplit("MeetDeck backup", 1)[-1], reverse=True)
    return {"files": items}


@app.post("/api/backups/drive/restore")
def backup_restore_drive(body: dict):
    fn, data = drive_mod.fetch("file", body["id"], body.get("name", ""))
    return _bk_restore(data, body.get("mode", "replace"), f"Google Drive: {fn}")
