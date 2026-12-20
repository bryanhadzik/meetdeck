"""Phone results page: results.json shape, no history on publish, throttle."""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import public_results as pr


def meet():
    return {"meet": {"name": "Test Meet", "location": "Pool", "start": "2026-11-05"},
            "teams": {1: {"name": "Home High", "abbr": "HOME"}, 2: {"name": "Away High", "abbr": "AWAY"}},
            "athletes": {10: {"first": "Pat", "last": "Swimmer", "yr": "11", "team": 1}, 11: {"first": "Lee", "last": "Racer", "yr": "10", "team": 2}},
            "events": [{"ptr": 1, "no": 1, "label": "Girls 50 Free", "stroke": "A"}, {"ptr": 2, "no": 2, "label": "Boys 50 Free", "stroke": "A"}],
            "entries": [{"event": 1, "kind": "I", "ath": 10, "scr": False, "place": 1, "time": 27.5, "seed": 28.0, "stat": "", "points": 6, "dq": "", "legs": [], "exh": False},
                        {"event": 1, "kind": "I", "ath": 11, "scr": False, "place": 2, "time": 28.1, "seed": 0, "stat": "", "points": 4, "dq": "", "legs": [], "exh": False},
                        {"event": 2, "kind": "I", "ath": 11, "scr": False, "place": 0, "time": 0, "seed": 30.0, "stat": "", "points": 0, "dq": "", "legs": [], "exh": False}]}


def test_build():
    d = pr.build(meet(), {"teams": {"1": {"F": 6, "M": 0, "total": 6}, "2": {"F": 4, "M": 0, "total": 4}}, "events": [1]})
    assert d["meet"] == {"name": "Test Meet", "location": "Pool", "date": "Nov 5, 2026"}
    assert d["scores"][0] == {"name": "Home High", "F": 6, "M": 0, "total": 6}
    e1, e2 = d["events"]
    assert [r["name"] for r in e1["rows"]] == ["Swimmer, Pat", "Racer, Lee"] and e1["rows"][0]["team_name"] == "Home High"
    assert e1["sig"] and e2["rows"] == [] and d["latest"] == 1 and d["scored"] == 1


def test_files_and_url():
    f = pr.files({"meet": {"name": "x"}, "updated": "now"}, "swim.example.org")
    assert set(f) == {"index.html", "results.json", ".nojekyll", "robots.txt", "CNAME"} and f["CNAME"] == "swim.example.org\n"
    assert "Disallow: /" in f["robots.txt"] and 'name="robots" content="noindex' in f["index.html"]
    assert pr.site_url("bryanhadzik/swim-results") == "https://bryanhadzik.github.io/swim-results/" and pr.DEFAULT_DOMAIN == ""
    assert pr.site_url("a/b", "swim.example.org") == "https://swim.example.org/"


def test_publish_has_no_history(monkeypatch):
    calls = []
    def api(token, method, path, body=None):
        calls.append((method, path, body))
        return {"sha": "abc1234567"} if method == "POST" else {}
    monkeypatch.setattr(pr, "_api", api)
    pr.publish({"meet": {"name": "x"}, "updated": "t"}, "o/r", "tok")
    commit = next(b for m, p, b in calls if p.endswith("/git/commits"))
    assert commit["parents"] == []
    ref = next(b for m, p, b in calls if m == "PATCH")
    assert ref["force"] is True
    assert ("POST", "/repos/o/r/dispatches", {"event_type": "publish"}) in calls      # Actions deploy


def test_throttle(monkeypatch):
    monkeypatch.setattr(pr, "MIN_GAP", 0.3)
    p = pr.Publisher()
    runs = []
    t = time.time()
    q = p.request("m", lambda: time.sleep(0.2) or runs.append(1) or {"url": "u"})
    assert q["queued"] and time.time() - t < 0.1                  # in the background: the caller doesn't wait
    time.sleep(0.35)
    assert runs == [1] and p.status["m"]["ok"]
    q = p.request("m", lambda: runs.append(2) or {"url": "u"})
    assert q["queued"] and runs == [1]
    p.request("m", lambda: runs.append(3) or {"url": "u"})      # folds into the queued one
    time.sleep(0.6)
    assert runs == [1, 2]
    assert p.request("m", lambda: runs.append(4) or {"url": "u"}, force=True)["ok"] and runs[-1] == 4   # Publish button: now


def test_split_points():
    # Split table rows are numbered in 50s; the final lands at the event distance
    assert pr.split_points([(1, 28.2), (2, 59.48), (3, 92.09)], 126.27, 200) == [[50, 28.2], [100, 59.48], [150, 92.09], [200, 126.27]]
    assert pr.split_points([(3, 91.1)], 116.71, 200) == [[150, 91.1], [200, 116.71]]          # a button missed: gap kept
    assert pr.split_points([(1, 27.5)], 27.5, 50) == [] and pr.split_points([], 27.5, 50) == []   # a 50: nothing to show
    assert pr.split_points([(1, 30.0), (2, 61.0)], 61.0, 100) == [[50, 30.0], [100, 61.0]]    # final also filed as a split


def test_build_with_splits():
    m = meet()
    m["events"][0]["dist"] = 100
    for e, k in zip(m["entries"], ("E:1:10", "E:1:11", "E:2:11")):
        e["key"] = k
    m["entries"][0]["time"] = 61.0
    d = pr.build(m, {"events": [1]}, splits={"E:1:10": [(1, 30.0)], "E:1:11": []})
    r1, r2 = d["events"][0]["rows"]
    assert r1["sp"] == [[50, 30.0], [100, 61.0]] and "sp" not in r2
    assert "sp" not in pr.build(m, {"events": [1]})["events"][0]["rows"][0]          # no splits passed: same as before


def test_md_publish_sends_only_changed(monkeypatch):
    sent = []
    monkeypatch.setattr(pr, "_md", lambda path, body=None, **k: sent.append(body) or {"ok": True})
    pr._MD_SENT.clear()
    d = pr.build(meet(), {"events": [1]})
    adoc = dict(d, archive=True)
    out = pr.md_publish(d, "pratt", "k", archive=("2026-11-05-test", adoc))
    assert out["sent"] == 4 and set(sent[-1]["files"]) == {"index.html", "results.json", "m/2026-11-05-test/index.html", "m/2026-11-05-test/results.json"}
    assert sent[-1]["archive"]["slug"] == "2026-11-05-test"
    # rebuilt with nothing new (only the build time differs): nothing goes out, no request at all
    d2 = dict(d, updated="2030-01-01T00:00:00+00:00")
    n = len(sent)
    assert pr.md_publish(d2, "pratt", "k", archive=("2026-11-05-test", dict(d2, archive=True)))["sent"] == 0 and len(sent) == n
    # a result changes: the two results.json files go, the page and the kept-meet list don't
    d3 = dict(d, scored=99)
    assert pr.md_publish(d3, "pratt", "k", archive=("2026-11-05-test", dict(d3, archive=True)))["sent"] == 2
    assert set(sent[-1]["files"]) == {"results.json", "m/2026-11-05-test/results.json"} and sent[-1]["archive"]
    # a test meet (no kept copy): only the top results.json
    d4 = dict(d, scored=100)
    assert pr.md_publish(d4, "pratt", "k")["sent"] == 1 and set(sent[-1]["files"]) == {"results.json"} and "archive" not in sent[-1]
    # a failed send isn't remembered: the next publish tries again
    monkeypatch.setattr(pr, "_md", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    d5 = dict(d, scored=101)
    try:
        pr.md_publish(d5, "pratt", "k")
    except RuntimeError:
        pass
    monkeypatch.setattr(pr, "_md", lambda path, body=None, **k: sent.append(body) or {"ok": True})
    assert pr.md_publish(d5, "pratt", "k")["sent"] == 1
    # after MD_FULL_EVERY everything goes again (heals anything the site lost); full=True does it now
    assert pr.md_publish(d5, "pratt", "k", full=True)["sent"] == 2
    pr._MD_SENT["pratt"]["at"] -= pr.MD_FULL_EVERY + 1
    assert pr.md_publish(d5, "pratt", "k")["sent"] == 2
