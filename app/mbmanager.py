"""meet-board on this PC, run by MeetDeck (Setup > Experimental > Meet-board).

MeetDeck.exe is the one program people start: when Meet-board is turned on it also starts meet-board.exe (and stops
it on Quit). A new install downloads meet-board.exe from its GitHub releases into <MeetDeck folder>\\meet-board, where
meet-board keeps its own settings and updates itself. A PC that already runs a meet-board.exe somewhere else (the
pool's) keeps using that one: MeetDeck remembers its path (meetboard.json in the data folder) and starts it from there.
Windows only; elsewhere (the Docker server) nothing here does anything.
"""
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent           # the MeetDeck folder (app\.. )
APP = Path(__file__).resolve().parent
REPO = "bryanhadzik/meet-board"
PORT = 5000
LOCAL_URL = f"http://127.0.0.1:{PORT}"
_NOWIN = 0x08000000                                       # CREATE_NO_WINDOW
_lock = threading.Lock()
STATE = {"busy": "", "error": ""}


def _data() -> Path:
    return Path(os.environ.get("MEETDECK_DATA") or (Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents" / "MeetDeck"))


def available() -> bool:
    """This is a Windows MeetDeck install (the one that can run meet-board)."""
    return sys.platform == "win32" and (ROOT / "python").exists()


def enabled(st: dict) -> bool:
    """Setup > Experimental > Meet-board (PCs that had "Pool features", or a meet board set up, start with it on)."""
    return bool(st.get("exp_meetboard", st.get("pool_features", bool(st.get("meetboard_url")))))


def _own_ips() -> set:
    ips = {"127.0.0.1", "localhost", "::1"}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
        ips.add(socket.gethostname().lower())
    except OSError:
        pass
    return ips


def runs_here(st: dict) -> bool:
    """The meet board MeetDeck talks to is on this PC (or not set yet) - so this PC should run it. A MeetDeck that
    uses a meet-board on another computer (a laptop next to the pool PC) doesn't start one of its own."""
    url = (st.get("meetboard_url") or "").strip()
    if not url:
        return True
    host = (urllib.parse.urlparse(url if "//" in url else "http://" + url).hostname or "").lower()
    return host in _own_ips()


def _adopted_file() -> Path:
    return _data() / "meetboard.json"


def exe_path() -> Path:
    """The meet-board.exe this PC runs: the one it already had (remembered), else MeetDeck's own copy."""
    try:
        p = Path(json.loads(_adopted_file().read_text()).get("exe") or "")
        if p.name.lower() == "meet-board.exe" and p.exists():
            return p
    except (OSError, ValueError):
        pass
    return ROOT / "meet-board" / "meet-board.exe"


def running() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _procs() -> list:
    """Full paths of the meet-board.exe programs running on this PC."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process -Filter \"Name='meet-board.exe'\" | ForEach-Object { $_.ExecutablePath }"],
                           capture_output=True, text=True, creationflags=_NOWIN, timeout=30)
        return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    except Exception:
        return []


def adopt():
    """A meet-board already running from somewhere else (installed before MeetDeck ran it): remember where, so
    MeetDeck starts that one - with its settings, clips and music - instead of downloading another."""
    if exe_path() != ROOT / "meet-board" / "meet-board.exe":
        return
    for p in _procs():
        q = Path(p)
        # PyInstaller's inner process runs from the same exe path; anything not MeetDeck's own copy is the PC's
        if q.exists() and q.resolve() != (ROOT / "meet-board" / "meet-board.exe").resolve():
            _adopted_file().write_text(json.dumps({"exe": str(q), "at": time.strftime("%Y-%m-%d %H:%M")}))
            return


def _ctx():
    ca = APP / "cacert.pem"
    return ssl.create_default_context(cafile=str(ca)) if ca.exists() else ssl.create_default_context()


def download():
    """The newest meet-board.exe from its GitHub releases into <MeetDeck folder>\\meet-board."""
    dst = ROOT / "meet-board" / "meet-board.exe"
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "MeetDeck"})
    with urllib.request.urlopen(req, timeout=30, context=_ctx()) as r:
        rel = json.load(r)
    asset = next((a for a in rel.get("assets", []) if a.get("name") == "meet-board.exe"), None)
    if not asset:
        raise RuntimeError("the newest meet-board release has no meet-board.exe")
    part = dst.with_suffix(".part")
    STATE["busy"] = "downloading meet-board %s" % rel.get("tag_name", "")
    with urllib.request.urlopen(urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "MeetDeck"}),
                                timeout=60, context=_ctx()) as r, open(part, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    if asset.get("size") and part.stat().st_size != asset["size"]:
        part.unlink(missing_ok=True)
        raise RuntimeError("meet-board download was cut short - try again")
    os.replace(part, dst)


def start():
    """Run meet-board (downloading it the first time). Nothing to do when it's already running."""
    if not available():
        return
    with _lock:
        STATE["error"] = ""
        try:
            if running():
                adopt()
                return
            exe = exe_path()
            if not exe.exists():
                download()
            STATE["busy"] = "starting meet-board"
            # no console window; it lives on after MeetDeck restarts for an update (Quit stops it)
            subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=_NOWIN | 0x00000200,   # + new process group
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            for _ in range(120):
                if running():
                    break
                time.sleep(0.5)
        except Exception as e:
            STATE["error"] = str(e)
            print("meet-board start:", e)
        finally:
            STATE["busy"] = ""


def stop():
    """Stop meet-board on this PC (Quit MeetDeck, or Meet-board turned off)."""
    if not available():
        return
    try:
        subprocess.run(["taskkill", "/F", "/T", "/IM", "meet-board.exe"], capture_output=True, creationflags=_NOWIN, timeout=30)
    except Exception as e:
        print("meet-board stop:", e)


def status() -> dict:
    return {"available": available(), "running": running() if available() else False, "exe": str(exe_path()),
            "installed": exe_path().exists() if available() else False, **STATE}


def autostart(settings_file: Path):
    """At MeetDeck's start: run meet-board when it's turned on and belongs on this PC."""
    try:
        st = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    except (OSError, ValueError):
        st = {}
    if available() and enabled(st) and runs_here(st):
        threading.Thread(target=start, daemon=True).start()
