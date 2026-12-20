A = '/home/bryan/claude/swimmeet/app/'

def patch(fn, pairs):
    p = A + fn
    s = open(p).read()
    for old, new in pairs:
        assert s.count(old) == 1, (fn, old[:120])
        s = s.replace(old, new)
    open(p, 'w').write(s)

patch('updater.py', [
('''"""Updates for MeetDeck for Windows, from GitHub releases of bryanhadzik/meetdeck.

A release carries one asset, meetdeck-app-<version>.zip: the contents of the app folder (code only,
never meet data). Installing unpacks it next to the running app as `app.new`; start.py (in the
MeetDeck folder) swaps it in on the next start, keeping the previous version as `app.old`.
"""''',
'''"""Updates for MeetDeck for Windows, from GitHub releases of bryanhadzik/meetdeck.

A release carries one asset, meetdeck-app-<version>.zip: the contents of the app folder (code only,
never meet data). Installing unpacks it next to the running app as `app.new` and compares it file by file:

- only pages changed (HTML, JS, CSS, pictures): the files are copied in and nothing restarts - the meet board's
  screens reload themselves between races;
- MeetDeck's Python changed: the files are copied in and only MeetDeck restarts (the meet board, the console feed,
  the scoreboards and the stream overlay keep running);
- the meet board's Python changed: only the meet board restarts (the console core keeps the console's serial port
  and the screens' connections, see meetboard/core.py);
- Python packages, the launcher or the console core changed: the old way - the whole app folder is swapped in by
  start.py on a restart of everything, keeping the previous version as `app.old`.
"""'''),
('''def install() -> dict:
    """Download the newest release into app.new, then restart MeetDeck onto it."""''',
'''PAGE_EXT = (".html", ".htm", ".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
            ".ttf", ".md", ".txt", ".map")
# the console core (meetboard/core.py and what it imports) runs all meet long and is only restarted by a full update
CORE_FILES = {"meetboard/core.py", "meetboard/cts_signal.py", "meetboard/cts_decode.py", "meetboard/run_core.py"}


def _manifest(root: Path) -> dict:
    """{relative path: sha256} of a program folder (no caches, no VERSION)."""
    out = {}
    for p in root.rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        if rel == "VERSION":
            continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def kind(rel: str) -> str:
    """What a changed file needs: page (nothing restarts), meetdeck / meetboard (that one restarts), full (everything)."""
    low = rel.lower()
    parts = low.split("/")
    if rel in CORE_FILES or "vendor" in parts or low.endswith((".pyd", ".dll", ".exe")):
        return "full"
    page = low.endswith(PAGE_EXT) and not low.endswith(".py")
    mb = parts[0] == "meetboard"
    if page:
        return "mbpage" if mb else "page"
    return "meetboard" if mb else "meetdeck"


def plan(old: dict, new: dict) -> dict:
    changed = sorted(k for k in new if old.get(k) != new[k])
    removed = sorted(k for k in old if k not in new)
    kinds = {kind(k) for k in changed + removed}
    return {"changed": changed, "removed": removed, "kinds": sorted(kinds)}


def _patch_in(new: Path, p: dict):
    """Copy the changed files into the running app folder one by one (each replaced in one step), keeping the old
    ones in app.old so the update can be undone by hand."""
    old = ROOT / "app.old"
    shutil.rmtree(old, ignore_errors=True)
    for rel in p["changed"] + p["removed"]:
        src = APP / rel
        if src.exists():
            (old / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, old / rel)
    old.mkdir(parents=True, exist_ok=True)
    (old / "UPDATE.txt").write_text(json.dumps({"from": version(), "changed": p["changed"], "removed": p["removed"]}, indent=1))
    for rel in p["changed"]:
        dst = APP / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".updating")
        shutil.copy2(new / rel, tmp)
        os.replace(tmp, dst)
    for rel in p["removed"]:
        try:
            (APP / rel).unlink()
        except OSError:
            pass


ON_PATCHED = []         # (kinds) -> None: MeetDeck restarts the meet board or tells its screens about new pages


def install() -> dict:
    """Download the newest release and put it in place, restarting only what has to."""'''),
('''        new = ROOT / "app.new"
        shutil.rmtree(new, ignore_errors=True)
        z.extractall(new)
        (new / "VERSION").write_text(lt["version"])
        STATE["msg"] = "Restarting"
        threading.Thread(target=restart, daemon=True).start()
        return {"ok": True, "version": lt["version"]}''',
'''        new = ROOT / "app.new"
        shutil.rmtree(new, ignore_errors=True)
        z.extractall(new)
        (new / "VERSION").write_text(lt["version"])
        p = plan(_manifest(APP), _manifest(new))
        if "full" in p["kinds"] or os.environ.get("MEETDECK_FULL_UPDATE"):
            STATE["msg"] = "Restarting"
            threading.Thread(target=restart, daemon=True).start()
            return {"ok": True, "version": lt["version"], "restart": "everything", "files": len(p["changed"]) + len(p["removed"])}
        _patch_in(new, p)
        (APP / "VERSION").write_text(lt["version"])
        shutil.rmtree(new, ignore_errors=True)
        for fn in ON_PATCHED:
            try:
                fn(p["kinds"])
            except Exception as x:
                print("update: after patching:", x)
        what = "meetdeck" if "meetdeck" in p["kinds"] else "meetboard" if "meetboard" in p["kinds"] else "nothing"
        if what == "meetdeck":         # the meet board restarts too if its code changed (MeetDeck's start sees it)
            STATE["msg"] = "Restarting"
            threading.Thread(target=restart, kwargs={"full": False}, daemon=True).start()
        return {"ok": True, "version": lt["version"], "restart": what, "files": len(p["changed"]) + len(p["removed"]),
                "kinds": p["kinds"]}'''),
('''BEFORE_EXIT = []        # things to stop before MeetDeck exits for a restart (its child programs)


def restart(delay=1.0):
    """Start a fresh MeetDeck (start.py swaps app.new in once this one has exited), then exit."""
    time.sleep(delay)
    for fn in BEFORE_EXIT:''',
'''BEFORE_EXIT = []        # things to stop before MeetDeck exits for a restart (its child programs)
BEFORE_FULL_EXIT = []   # ...and before a restart that swaps the whole app folder (the meet board runs from it)


def restart(delay=1.0, full=True):
    """Start a fresh MeetDeck (start.py swaps app.new in once this one has exited), then exit."""
    time.sleep(delay)
    for fn in BEFORE_EXIT + (BEFORE_FULL_EXIT if full else []):'''),
])

patch('main.py', [
('''updater.BEFORE_EXIT.append(mbmanager.stop)''',
'''updater.BEFORE_FULL_EXIT.append(mbmanager.stop_all)
updater.ON_PATCHED.append(mbmanager.after_update)'''),
])

patch('mbmanager.py', [
('''def _version() -> str:
    try:
        return (APP / "VERSION").read_text().strip()
    except OSError:
        return ""''',
'''def _version() -> str:
    """Which meet-board code this is: a fingerprint of its Python files (not MeetDeck's version, so an update that
    doesn't change the meet board's code doesn't restart it)."""
    import hashlib
    h = hashlib.sha1()
    for p in sorted((APP / "meetboard").glob("*.py")):
        try:
            h.update(p.name.encode() + b"|" + p.read_bytes())
        except OSError:
            pass
    return "code-" + h.hexdigest()[:12]


def after_update(kinds):
    """An update was copied in (updater.ON_PATCHED): restart the meet board if its code changed, else tell its screens
    about new page files (they reload between races)."""
    if not (available() and running()):
        return
    if "meetboard" in kinds and "meetdeck" not in kinds:     # (a MeetDeck restart starts it again by itself)
        threading.Thread(target=start, daemon=True).start()
    elif "mbpage" in kinds:
        try:
            import urllib.request
            urllib.request.urlopen(urllib.request.Request(LOCAL_URL + "/api/pages_updated", data=b"", method="POST"), timeout=5)
        except Exception as x:
            print("meet-board pages_updated:", x)'''),
('''def stop():
    """Stop meet-board on this PC (Quit MeetDeck, or Meet-board turned off)."""''',
'''def stop_all():
    """Stop meet-board and its console core (Quit, or an update that swaps the whole program folder)."""
    stop()
    if not available():
        return
    _ps("Get-CimInstance Win32_Process -Filter \\"Name='pythonw.exe' OR Name='python.exe' OR Name='MeetDeck Server.exe'\\" | "
        "Where-Object { $_.CommandLine -like '*meetboard*run_core.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")


def stop():
    """Stop meet-board on this PC (Meet-board turned off, or its code changed). Its console core keeps running."""'''),
])
print("ok")
