"""Public, phone-friendly live results.

MeetDeck builds results.json from the meet database and publishes it, with the page in
static/public-results.html, to a public GitHub Pages site (default: bryanhadzik/swim-results).
Each publish replaces the gh-pages branch with a single fresh commit (no history), so the site
only ever holds the current meet's results.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import results as results_mod
import utahswimcoach as usc

PAGE = Path(__file__).parent / "static" / "public-results.html"
BRANCH = "gh-pages"
DEFAULT_REPO = "bryanhadzik/swim-results"
MIN_GAP = 45           # a GitHub Actions deploy takes ~30-40 s; changes inside the gap go out together after it
DEFAULT_DOMAIN = ""            # GitHub Pages sites: no custom address unless one is typed in


def _date(s: str) -> str:
    try:
        d = datetime.date.fromisoformat(str(s)[:10])
        return f"{d:%b} {d.day}, {d.year}"
    except Exception:
        return str(s or "")


def _ev_key(v) -> str | None:
    """utahswimcoach key for a MeetDeck event (girls/women -> F); None for mixed or odd events."""
    g = (v.get("gender") or v.get("sex") or "").upper()
    sex = "F" if g in ("F", "W", "G") else "M" if g in ("M", "B") else ""
    if not sex or not v.get("dist") or not v.get("stroke"):
        return None
    return usc.key(sex, v["dist"], v["stroke"], v.get("ind_rel") == "R")


def state_row(store, k, r) -> dict | None:
    """This season's standing for one result row: {cls, rank, sb, now, best} (times in seconds)."""
    if not store or not k:
        return None
    w = r.get("who") or {}
    relay = k.endswith("|R")
    if relay and (w.get("ltr") or "A") != "A":
        return None                                   # the site only lists each school's best relay
    st = store.standing(k, w.get("school", ""), "" if relay else w.get("last", ""), "" if relay else (w.get("first") or w.get("pref", "")))
    if not st:
        return None
    st["spots"] = usc.STATE_SPOTS[relay]
    t = r.get("time_v") if r.get("time_v") and not str(r.get("result", "")).startswith(("DQ", "NS")) else None
    if t:
        mine = store.find_row(k, st["cls"], w.get("school", ""), "" if relay else w.get("last", ""), "" if relay else (w.get("first") or w.get("pref", "")))
        if not st.get("sb") or t < st["sb"]:
            st["now"] = store.rank_of(k, st["cls"], t, exclude=mine)
            st["best"] = bool(st.get("sb"))                # faster than this season's listed best
    return st


def split_points(sp: list, final: float, dist: int) -> list:
    """[(Split_no, cumulative)] from the Split table (numbered in 50s) -> [[distance, cumulative], ...] ending with the
    final time at the event distance. Empty when there's nothing beyond the final (a 50, or no splits recorded)."""
    pts = [[int(n) * 50, round(float(t), 2)] for n, t in sp or [] if n and t]
    if not pts:
        return []
    if final:
        end = dist or (pts[-1][0] + 50)
        pts = [p for p in pts if p[0] < end and p[1] < final - 0.001]
        pts.append([end, round(float(final), 2)])
    return pts if len(pts) >= 2 else []


def build(m: dict, scoring: dict | None = None, store=None, only: set | None = None, splits: dict | None = None,
          recs: dict | None = None) -> dict:
    """results.json for the public page: meet, team scores and every event's results so far.
    only = the events whose results may go out (scored ones); the rest show their heats as if not swum yet.
    splits = results.splits(db): each finisher's splits go out as "sp" [[distance, cumulative], ...]."""
    meet = m["meet"]
    teams = m["teams"]
    names = {t.get("abbr", ""): t.get("name", "") for t in teams.values()}
    events, latest = [], None
    with_rows = {v["ptr"]: rows for v, rows in results_mod._rows(m)}
    for v in m["events"]:
        every = with_rows.get(v["ptr"], [])
        rows = [r for r in every if r["place"] or r["result"]] if only is None or v["ptr"] in only else []
        k = _ev_key(v) if store else None
        out = []
        for r in rows:
            seed = r["seed"] if r["seed"] != "NT" else ""
            ok = r["time_v"] and r["seed_v"] and not r["result"].startswith(("DQ", "NS"))
            out.append({"place": r["place"], "name": r["name"], "yr": r["yr"], "team": r["team"], "team_name": names.get(r["team"], ""),
                        "result": r["result"], "points": r["points"], "legs": r["legs"], "dqtxt": r["dqtxt"], "exh": bool(r["exh"]),
                        "seed": seed, "drop": round(r["seed_v"] - r["time_v"], 2) if ok else None,   # + = faster than seed
                        "heat": r.get("heat") or 0,
                        "st": state_row(store, k, r)})
            nr = ((recs or {}).get(v["ptr"]) or {}).get("broken", {}).get(r.get("key"))
            if nr:
                out[-1]["rec"] = nr
            sp = split_points(splits.get(r.get("key"), []), r["time_v"], v.get("dist") or 0) \
                if splits and r["time_v"] and not r["result"].startswith(("DQ", "NS")) else []
            if sp:
                out[-1]["sp"] = sp
                if r.get("nlegs"):
                    out[-1]["nlegs"] = r["nlegs"]
        sig = hashlib.sha1(json.dumps(out, sort_keys=True).encode()).hexdigest()[:10] if out else ""
        if out:
            latest = v["no"]
        lines = []
        if k and out:
            classes = []
            for r in out:
                c = (r["st"] or {}).get("cls")
                if c and c not in classes:
                    classes.append(c)
            lines = [x for x in (store.event_line(k, c) for c in classes) if x]
        ev = {"no": v["no"], "label": v["label"], "rows": out, "sig": sig, "state": lines}
        if (recs or {}).get(v["ptr"], {}).get("lines"):
            ev["recs"] = recs[v["ptr"]]["lines"]
        if not out:
            # not swum yet: who's in each heat and lane (seeded entries only)
            heats = {}
            for r in sorted(every, key=lambda r: (r["heat"], r["lane"])):
                if not r["heat"] or not r["lane"]:
                    continue
                heats.setdefault(r["heat"], []).append({
                    "lane": r["lane"], "name": r["name"], "yr": r["yr"], "team": r["team"], "team_name": names.get(r["team"], ""),
                    "seed": r["seed"] if r["seed"] != "NT" else "", "legs": r["legs"], "exh": bool(r["exh"]),
                    "st": state_row(store, k, dict(r, time_v=0))})
            ev["heats"] = [{"heat": h, "lanes": ls} for h, ls in sorted(heats.items())]
        events.append(ev)
    scores = []
    sc = scoring or {}
    if sc.get("pairs"):
        many = len(sc["pairs"]) > 1
        for p in sc["pairs"]:
            a, b = teams.get(p["a"], {}), teams.get(p["b"], {})
            for t, o, pts in ((a, b, p["a_pts"]), (b, a, p["b_pts"])):
                scores.append({"name": t.get("name", "") + (f" (vs {o.get('abbr', '')})" if many else ""),
                               "F": round(pts["F"], 1), "M": round(pts["M"], 1), "total": round(pts["F"] + pts["M"], 1)})
    elif sc.get("teams"):
        for t, v in sorted(sc["teams"].items(), key=lambda x: -x[1]["total"]):
            scores.append({"name": teams.get(int(t), {}).get("name", ""), "F": round(v["F"], 1), "M": round(v["M"], 1),
                           "total": round(v["total"], 1)})
    for s in scores:
        for k in ("F", "M", "total"):
            s[k] = int(s[k]) if float(s[k]).is_integer() else s[k]
    return {"meet": {"name": meet.get("name", ""), "location": meet.get("location", ""), "date": _date(meet.get("start"))},
            "updated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "scored": len(sc.get("events") or []) or sum(1 for e in events if e["rows"]),
            "latest": latest, "scores": scores, "events": events,
            "state_src": ({"name": "utahswimcoach.com", "url": "https://utahswimcoach.com/", "season": store.data.get("season", ""),
                           "as_of": store.data.get("fetched_at", "")} if store and store.data else None)}


# ---- GitHub ----------------------------------------------------------------------
_LIVE = {}


def live_meet(url: str, ttl: int = 60) -> dict | None:
    """Which meet the public page shows right now: {id, name, date, updated} from its results.json
    (cached a minute). None when it can't be read (no internet, nothing published yet)."""
    now = time.time()
    hit = _LIVE.get(url)
    if hit and now - hit[0] < ttl:
        return hit[1]
    out = None
    # https first; plain http while GitHub is still issuing a custom domain's certificate
    for base in dict.fromkeys([url, url.replace("https://", "http://", 1)]):
        try:
            req = urllib.request.Request(base.rstrip("/") + f"/results.json?t={int(now)}", headers={"Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=6) as r:
                d = json.loads(r.read().decode("utf-8"))
            m = d.get("meet") or {}
            out = {"id": m.get("id", ""), "name": m.get("name", ""), "date": m.get("date", ""), "updated": d.get("updated", "")}
            break
        except Exception:
            out = None
    _LIVE[url] = (now, out)
    return out


def _api(token: str, method: str, path: str, body=None):
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "User-Agent": "MeetDeck", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        if e.code == 401:
            raise RuntimeError("GitHub didn't accept the token (expired or mistyped?)")
        if e.code in (403, 404):
            raise RuntimeError(f"GitHub refused ({e.code}): the token needs Contents read/write on this repository. {detail}")
        raise RuntimeError(f"GitHub error {e.code}: {detail}")


def site_url(repo: str, domain: str = "") -> str:
    if domain:
        return "https://" + domain.strip().strip("/").removeprefix("https://").removeprefix("http://") + "/"
    owner, name = repo.split("/", 1)
    return f"https://{owner.lower()}.github.io/{name}/"


def files(doc: dict, domain: str = "") -> dict:
    f = {"index.html": PAGE.read_text(encoding="utf-8"), "results.json": json.dumps(doc, separators=(",", ":")),
         ".nojekyll": "", "robots.txt": "User-agent: *\nDisallow: /\n"}
    if domain:
        f["CNAME"] = domain.strip().removeprefix("https://").removeprefix("http://").strip("/") + "\n"
    return f


def publish(doc: dict, repo: str, token: str, domain: str = "", archive: tuple | None = None, top: bool = True) -> dict:
    """One new commit with the page and these results at the top of the site. archive=(slug, doc) also writes
    m/<slug>/ - a copy of this meet that stays put when the next meet takes over the top page. Earlier meets'
    m/ folders are kept (the new tree is built on the old one)."""
    fl = files(doc, domain)
    if archive:
        slug, adoc = archive
        fl[f"m/{slug}/index.html"] = fl["index.html"]
        fl[f"m/{slug}/results.json"] = json.dumps(adoc, separators=(",", ":"))
        idx = []                            # m/index.json: every kept meet, newest first (the page's meet picker)
        try:
            import base64
            got = _api(token, "GET", f"/repos/{repo}/contents/m/index.json?ref={BRANCH}")
            idx = json.loads(base64.b64decode(got["content"]).decode())
        except (RuntimeError, KeyError, TypeError, ValueError):
            idx = []
        m_ = adoc.get("meet") or {}
        idx = [x for x in idx if x.get("slug") != slug and not (m_.get("id") and x.get("id") == m_.get("id"))]
        idx.append({"slug": slug, "id": m_.get("id", ""), "name": m_.get("name", ""), "date": m_.get("date", ""), "iso": slug[:10]})
        fl["m/index.json"] = json.dumps(sorted(idx, key=lambda x: x.get("iso", ""), reverse=True), separators=(",", ":"))
        if not top:                         # only the kept copy: the top page keeps showing whatever it shows
            fl = {k: v for k, v in fl.items() if k.startswith("m/")}
    body = {"tree": [{"path": p, "mode": "100644", "type": "blob", "content": c} for p, c in fl.items()]}
    try:                                    # keep what's there (the m/ archive); a brand-new site has nothing yet
        head = _api(token, "GET", f"/repos/{repo}/git/refs/heads/{BRANCH}")
        body["base_tree"] = _api(token, "GET", f"/repos/{repo}/git/commits/{head['object']['sha']}")["tree"]["sha"]
    except (RuntimeError, KeyError, TypeError):
        pass
    try:
        tree = _api(token, "POST", f"/repos/{repo}/git/trees", body)
    except RuntimeError as e:
        if "empty" not in str(e).lower():
            raise
        # a brand-new repository has no commits, and the git API needs one: add a README first
        import base64
        _api(token, "PUT", f"/repos/{repo}/contents/README.md",
             {"message": "Start", "content": base64.b64encode(b"Live swim meet results, published by MeetDeck to the gh-pages branch.\n").decode()})
        tree = _api(token, "POST", f"/repos/{repo}/git/trees", body)
    if not top and "base_tree" not in body:
        raise RuntimeError("Publish a meet to the phone page first")
    commit = _api(token, "POST", f"/repos/{repo}/git/commits",
                  {"message": f"Results {doc['meet']['name']} {doc['updated']}", "tree": tree["sha"], "parents": []})
    try:
        _api(token, "PATCH", f"/repos/{repo}/git/refs/heads/{BRANCH}", {"sha": commit["sha"], "force": True})
    except RuntimeError as e:
        if "422" not in str(e) and "404" not in str(e):
            raise
        _api(token, "POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": commit["sha"]})
    _ensure_pages(repo, token, domain)
    _api(token, "POST", f"/repos/{repo}/dispatches", {"event_type": "publish"})
    out = {"url": site_url(repo, domain), "commit": commit["sha"][:7], "updated": doc["updated"]}
    if archive:
        out["archive_url"] = out["url"].rstrip("/") + f"/m/{archive[0]}/"
    return out


# ---- meetdeck.org: MeetDeck's own results host (<name>.meetdeck.org) -----------------------------------------
# One Cloudflare Worker serves every school's page (source: github.com/bryanhadzik/meetdeck-sites). A MeetDeck
# claims a name once and gets a publish key; nobody makes a GitHub account or adds DNS.
MD_HOST = "meetdeck.org"
MD_API = os.environ.get("MEETDECK_SITES_API") or "https://" + MD_HOST + "/api/"   # env: testing against a local copy


def _app_key() -> str:
    """MeetDeck's app key for meetdeck.org (app/meetdeck_app.json, kept out of git and put in the builds)."""
    k = os.environ.get("MEETDECK_APP_KEY", "")
    if not k:
        try:
            k = json.loads((Path(__file__).resolve().parent / "meetdeck_app.json").read_text()).get("app_key", "")
        except (OSError, ValueError):
            k = ""
    return k


def _md(path: str, body=None, key: str = "", site: str = "", timeout=60) -> dict:
    h = {"User-Agent": "MeetDeck", "Content-Type": "application/json"}
    if path == "claim" and _app_key():
        h["X-MeetDeck-App"] = _app_key()        # meetdeck.org only lets MeetDeck itself set up a site
    if key:
        h.update({"Authorization": "Bearer " + key, "X-MeetDeck-Site": site})
    req = urllib.request.Request(MD_API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or f"error {e.code}"
        except ValueError:
            msg = f"error {e.code}"
        raise RuntimeError(msg)
    except urllib.error.URLError as e:
        raise RuntimeError(f"Couldn't reach {MD_HOST} - is the internet on? ({e.reason})")


def md_url(site: str) -> str:
    return f"https://{site}.{MD_HOST}/"


def md_check(name: str) -> dict:
    return _md("check?" + urllib.parse.urlencode({"name": name}))


def md_claim(name: str, school: str = "", version: str = "") -> dict:
    """{name, url, key}: the address is live as soon as this returns."""
    return _md("claim", {"name": name, "school": school, "version": version})


# What meetdeck.org holds for each site, as this run of MeetDeck sent it: {site: {"at": time, "files": {path: hash}}}.
# A publish sends only the files whose content changed, so a meet day stays far under Cloudflare's daily KV
# write allowance. In memory only: after a restart, and every MD_FULL_EVERY seconds, everything goes out again.
_MD_SENT: dict = {}
MD_FULL_EVERY = 2 * 3600


def _md_hash(path: str, text: str) -> str:
    """A file's content, for 'has it changed?'. results.json leaves out its build time ("updated"), which differs
    on every build even when the results don't."""
    if path.endswith("results.json"):
        try:
            d = json.loads(text)
            d.pop("updated", None)
            text = json.dumps(d, sort_keys=True, separators=(",", ":"))
        except ValueError:
            pass
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def md_publish(doc: dict, site: str, key: str, archive: tuple | None = None, top: bool = True, full: bool = False) -> dict:
    fl = {k: v for k, v in files(doc).items() if k in ("index.html", "results.json")}
    allf = dict(fl) if top else {}
    meta = None
    if archive:
        slug, adoc = archive
        allf[f"m/{slug}/index.html"] = fl["index.html"]
        allf[f"m/{slug}/results.json"] = json.dumps(adoc, separators=(",", ":"))
        m_ = adoc.get("meet") or {}
        meta = {"slug": slug, "id": m_.get("id", ""), "name": m_.get("name", ""), "date": m_.get("date", ""), "iso": slug[:10]}
    hashes = {p: _md_hash(p, v) for p, v in allf.items()}
    held = _MD_SENT.get(site)
    if full or not held or time.time() - held["at"] > MD_FULL_EVERY:
        held = {"at": time.time(), "files": {}}
    send = {p: v for p, v in allf.items() if held["files"].get(p) != hashes[p]}
    out = {"url": md_url(site), "commit": "", "updated": doc["updated"], "sent": len(send)}
    if send:
        body = {"files": send}
        if meta and any(p.startswith("m/") for p in send):     # the kept meets' list changes only with the copy
            body["archive"] = meta
        _md("publish", body, key=key, site=site, timeout=120)
        held["files"].update({p: hashes[p] for p in send})
    _MD_SENT[site] = held
    if archive:
        out["archive_url"] = out["url"] + f"m/{archive[0]}/"
    return out


def _ensure_pages(repo: str, token: str, domain: str):
    try:
        _api(token, "GET", f"/repos/{repo}/pages")
    except RuntimeError:
        try:
            _api(token, "POST", f"/repos/{repo}/pages", {"build_type": "workflow"})
        except RuntimeError:
            pass        # a token without Pages permission: turn Pages on (Source: GitHub Actions) in the repo settings


# ---- throttled auto-publish --------------------------------------------------------
class Publisher:
    """At most one publish every MIN_GAP seconds; changes in between go out together at the end of the gap."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = threading.Lock()
        self.last = {}            # meet id -> time of last publish
        self.timer = {}
        self.status = {}          # meet id -> {ok, at, url | error}

    def request(self, mid: str, job, force=False):
        """force (the Publish button): publish now and return the result. Otherwise it happens in the background -
        whoever asked carries on straight away (scoring, accepting a time) and never waits on GitHub."""
        with self.lock:
            wait = 0 if force else max(0, self.last.get(mid, 0) + MIN_GAP - time.time())
            if mid in self.timer and not force:
                return {"queued": True, "in": round(wait)}
            if mid in self.timer:
                self.timer.pop(mid).cancel()
            if not force:
                t = threading.Timer(wait, self._timed, (mid, job))
                t.daemon = True
                self.timer[mid] = t
                t.start()
                return {"queued": True, "in": round(wait)}
        return self._run(mid, job)

    def _timed(self, mid, job):
        with self.lock:
            self.timer.pop(mid, None)
        self._run(mid, job)

    def _run(self, mid, job):
        with self.running:              # one publish at a time; requests meanwhile don't wait for it
            self.last[mid] = time.time()
            try:
                out = job()
                self.status[mid] = {"ok": True, "at": time.strftime("%H:%M:%S"), "ts": time.time(), **out}
            except Exception as e:
                self.status[mid] = {"ok": False, "at": time.strftime("%H:%M:%S"), "error": str(e)}
            return self.status[mid]


PUBLISHER = Publisher()
