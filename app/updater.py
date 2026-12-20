"""Updates for MeetDeck for Windows, from GitHub releases of bryanhadzik/meetdeck.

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
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO = os.environ.get("MEETDECK_REPO", "bryanhadzik/meetdeck")
APP = Path(__file__).resolve().parent            # ...\MeetDeck\app
ROOT = APP.parent                                # ...\MeetDeck
UA = {"User-Agent": "MeetDeck-updater", "Accept": "application/vnd.github+json"}
STATE = {"busy": False, "msg": ""}


def version() -> str:
    f = APP / "VERSION"
    return f.read_text().strip() if f.exists() else "dev"


def supported() -> bool:
    """Only the stand-alone Windows app updates itself (the server is updated from plex)."""
    return os.name == "nt" and (ROOT / "start.py").exists()


def writable() -> bool:
    """Whether this user can change the MeetDeck folder (no: it's under Program Files or another protected
    place, so updates can't be unpacked there without administrator rights)."""
    try:
        t = ROOT / ".meetdeck-write-test"
        t.write_text("x")
        t.unlink()
        return True
    except OSError:
        return False


NOT_WRITABLE = ("MeetDeck is in a folder this Windows account can't change ({root}), so updates can't install "
                "there without administrator rights. Quit MeetDeck (tray icon > Quit), move the whole MeetDeck "
                "folder to your Documents or Desktop, and start it from there. Your meets are in Documents\\MeetDeck "
                "and aren't affected.")


def _key(v: str):
    """Sort key for versions. Builds before 1.0 were dated (2026.11.10.6); release numbers (1.0, 1.0.1, 1.1)
    come after every dated build."""
    nums = [int(x) for x in re.findall(r"\d+", v or "")] or [0]
    return [0] + nums if nums[0] >= 2000 else [1] + nums


def _ctx():
    """Windows' certificate store plus the standard CA list shipped with the app (cacert.pem):
    in the background (pythonw) Windows' store alone can be missing GitHub's issuer."""
    import ssl
    ctx = ssl.create_default_context()
    pem = APP / "cacert.pem"
    if pem.exists():
        ctx.load_verify_locations(cafile=str(pem))
    return ctx


def _get(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout, context=_ctx()) as r:
        return r.read()


def latest() -> dict:
    rel = json.loads(_get(f"https://api.github.com/repos/{REPO}/releases/latest"))
    asset = next((a for a in rel.get("assets", []) if a["name"].startswith("meetdeck-app-") and a["name"].endswith(".zip")), None)
    tag = (rel.get("tag_name") or "").lstrip("v")
    return {"version": tag, "name": rel.get("name") or tag, "notes": rel.get("body") or "",
            "published": (rel.get("published_at") or "")[:10], "url": asset and asset["browser_download_url"],
            "digest": asset and asset.get("digest"), "size": asset and asset.get("size"), "page": rel.get("html_url")}


_CACHE = {"at": 0, "val": None}


def check(fresh=False) -> dict:
    """Asks GitHub at most every 30 minutes unless asked fresh (Check for updates button)."""
    cur = version()
    out = {"current": cur, "supported": supported(), "repo": REPO, "pending": (ROOT / "app.new").exists()}
    if out["supported"] and not writable():
        out["writable"] = False
        out["fix"] = NOT_WRITABLE.format(root=ROOT)
    try:
        if fresh or not _CACHE["val"] or time.time() - _CACHE["at"] > 1800:
            _CACHE.update(val=latest(), at=time.time())
        lt = _CACHE["val"]
    except urllib.error.HTTPError as e:
        out["error"] = "No updates published yet" if e.code == 404 else f"GitHub said {e.code}"
        return out
    except Exception as e:
        out["error"] = f"Couldn't reach GitHub - offline? ({getattr(e, 'reason', e)})"
        return out
    out["latest"] = lt
    out["available"] = bool(lt["url"]) and _key(lt["version"]) > _key(cur)
    return out


PAGE_EXT = (".html", ".htm", ".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
            ".ttf", ".md", ".txt", ".map")
# the console core (meetboard/core.py and what it imports) runs all meet long and is only restarted by a full update
CORE_FILES = {"meetboard/core.py", "meetboard/cts_signal.py", "meetboard/https_server.py", "meetboard/run_core.py"}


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
    """Download the newest release and put it in place, restarting only what has to."""
    if not supported():
        raise RuntimeError("Updates install only in MeetDeck for Windows")
    if STATE["busy"]:
        raise RuntimeError("An update is already running")
    if not writable():
        raise RuntimeError(NOT_WRITABLE.format(root=ROOT))
    STATE.update(busy=True, msg="Downloading")
    try:
        lt = latest()
        if not lt["url"]:
            raise RuntimeError("The newest release has no MeetDeck app file")
        data = _get(lt["url"], timeout=300)
        if lt.get("digest", "").startswith("sha256:") and hashlib.sha256(data).hexdigest() != lt["digest"][7:]:
            raise RuntimeError("Download didn't match GitHub's checksum - try again")
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        if "main.py" not in names or "launcher.py" not in names or any(n.startswith(("/", "\\")) or ".." in n for n in names):
            raise RuntimeError("That release file isn't a MeetDeck app")
        new = ROOT / "app.new"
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
                "kinds": p["kinds"]}
    finally:
        STATE["busy"] = False


BEFORE_EXIT = []        # things to stop before MeetDeck exits for a restart (its child programs)
BEFORE_FULL_EXIT = []   # ...and before a restart that swaps the whole app folder (the meet board runs from it)


def restart(delay=1.0, full=True):
    """Start a fresh MeetDeck (start.py swaps app.new in once this one has exited), then exit."""
    time.sleep(delay)
    for fn in BEFORE_EXIT + (BEFORE_FULL_EXIT if full else []):
        try:
            fn()
        except Exception:
            pass
    # the new MeetDeck starts on "MeetDeck Server.exe" (so Windows Firewall sees MeetDeck, not Python, and its
    # rule still applies), else pythonw.exe; and decides for itself which one to stay on (MEETDECK_SWITCHED would
    # stop it: it's inherited from this process)
    srv, pyw = ROOT / "python" / "MeetDeck Server.exe", ROOT / "python" / "pythonw.exe"
    exe = str(srv if srv.exists() else pyw if pyw.exists() else sys.executable)
    env = {k: v for k, v in os.environ.items() if k != "MEETDECK_SWITCHED"}
    subprocess.Popen([exe, "-X", "utf8", str(ROOT / "start.py"), "--restart"], cwd=str(ROOT), env=env,
                     creationflags=0x00000008 | 0x00000200)     # DETACHED_PROCESS | NEW_PROCESS_GROUP
    time.sleep(0.5)
    os._exit(0)
