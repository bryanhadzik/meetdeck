"""meet-board on this PC, run by MeetDeck (Setup > Experimental > Meet-board).

meet-board is part of MeetDeck: its code is app\\meetboard (with its Python packages in app\\meetboard\\vendor), MeetDeck's
own Python runs it (app\\meetboard\\run.py) on port 5000, and MeetDeck's updates update it. MeetDeck starts it when
Meet-board is turned on and stops it on Quit.

Its files (settings, team colors, music, video clips) live outside the program folder, so updates never touch them:
Documents\\MeetDeck\\meet-board - or, on a PC that ran the separate meet-board.exe before, the folder that program kept
them in (remembered in meetboard.json in MeetDeck's data folder). The old meet-board.exe is stopped for good the first
time MeetDeck runs meet-board itself.
Windows only; elsewhere (the Docker server) nothing here does anything.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent           # the MeetDeck folder (app\.. )
APP = Path(__file__).resolve().parent
RUN = APP / "meetboard" / "run.py"
PORT = 5000
LOCAL_URL = f"http://127.0.0.1:{PORT}"
_NOWIN = 0x08000000                                       # CREATE_NO_WINDOW
_lock = threading.Lock()
STATE = {"busy": "", "error": ""}


def _data() -> Path:
    return Path(os.environ.get("MEETDECK_DATA") or (Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents" / "MeetDeck"))


def available() -> bool:
    """This is a Windows MeetDeck install with meet-board in it."""
    return sys.platform == "win32" and (ROOT / "python").exists() and RUN.exists()


def enabled(st: dict) -> bool:
    """Setup > Experimental > Meet-board - off unless turned on."""
    return bool(st.get("exp_meetboard", False))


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
    """The meet board MeetDeck talks to is on this PC (or not set yet) - so this PC runs it. A MeetDeck that uses a
    meet-board on another computer (a laptop next to the pool PC) doesn't start one of its own."""
    url = (st.get("meetboard_url") or "").strip()
    if not url:
        return True
    host = (urllib.parse.urlparse(url if "//" in url else "http://" + url).hostname or "").lower()
    return host in _own_ips()


def _remembered() -> dict:
    try:
        return json.loads((_data() / "meetboard.json").read_text())
    except (OSError, ValueError):
        return {}


def data_dir() -> Path:
    """Where meet-board keeps its files on this PC."""
    r = _remembered()
    for k in ("data", "exe"):
        p = Path(r.get(k) or "")
        if k == "exe":
            p = p.parent
        if str(p) not in ("", ".") and (p / "settings.json").exists():
            return p
    old = ROOT / "meet-board"                  # MeetDeck 2026.12.06 downloaded meet-board.exe into the program folder
    if (old / "settings.json").exists():
        return old
    return _data() / "meet-board"


def running() -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _ps(cmd: str) -> str:
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                              creationflags=_NOWIN, timeout=40).stdout
    except Exception:
        return ""


def _old_exes() -> list:
    """The separate meet-board.exe programs running on this PC (from before meet-board was part of MeetDeck)."""
    out = _ps("Get-CimInstance Win32_Process -Filter \"Name='meet-board.exe'\" | ForEach-Object { $_.ExecutablePath }")
    return sorted({ln.strip() for ln in out.splitlines() if ln.strip()})


def _retire_old():
    """An older meet-board.exe is running: remember its folder (settings, clips, music stay there and MeetDeck's
    meet-board uses them), stop it, and take its start-at-login shortcut away so it doesn't come back."""
    exes = _old_exes()
    if exes:
        if not _remembered():
            (_data() / "meetboard.json").write_text(json.dumps({"data": str(Path(exes[0]).parent), "exe": exes[0],
                                                                "at": time.strftime("%Y-%m-%d %H:%M")}))
            print("meet-board: using the files of", exes[0])
        for _ in range(20):                          # until it's gone and port 5000 is free for MeetDeck's
            subprocess.run(["taskkill", "/F", "/T", "/IM", "meet-board.exe"], capture_output=True, creationflags=_NOWIN, timeout=30)
            time.sleep(1)
            if not _old_exes() and not running():
                break
        time.sleep(1)
    try:
        startup = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        for lnk in startup.glob("meet-board*.lnk"):
            lnk.unlink()
            print("meet-board: removed", lnk)
    except (OSError, KeyError):
        pass


def start():
    """Run meet-board. Nothing to do when MeetDeck's meet-board is already running."""
    if not available():
        return
    with _lock:
        STATE["error"] = ""
        try:
            _retire_old()
            if running():
                if _stamp() == _version():
                    return
                stop()                       # still the meet-board from before MeetDeck's update: start the new one
                time.sleep(1.5)
            STATE["busy"] = "starting meet-board"
            data = data_dir()
            data.mkdir(parents=True, exist_ok=True)
            try:
                st = json.loads((_data() / "settings.json").read_text())
            except (OSError, ValueError):
                st = {}
            import winfw          # this PC only, unless Setup > Other devices is on (then the TVs can connect)
            env = dict(os.environ, MEETBOARD_DATA=str(data), MEETBOARD_HOST=winfw.host(st))
            # no window; it lives on after MeetDeck restarts for an update (Quit, or turning it off, stops it)
            # "MeetDeck Server.exe" (pythonw under MeetDeck's name: the Windows Firewall rule that lets phones in to
            # MeetDeck lets the meet board's TVs in too) when this install has it, else pythonw.exe
            srv = ROOT / "python" / "MeetDeck Server.exe"
            py = srv if srv.exists() else ROOT / "python" / "pythonw.exe"
            subprocess.Popen([str(py), "-X", "utf8", str(RUN)], cwd=str(data), env=env,
                             creationflags=_NOWIN | 0x00000200, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            for _ in range(120):
                if running():
                    try:
                        (data / "started_by.txt").write_text(_version())
                    except OSError:
                        pass
                    break
                time.sleep(0.5)
            else:
                STATE["error"] = "it didn't answer - see meet-board.log in " + str(data)
        except Exception as e:
            STATE["error"] = str(e)
            print("meet-board start:", e)
        finally:
            STATE["busy"] = ""


def _version() -> str:
    try:
        return (APP / "VERSION").read_text().strip()
    except OSError:
        return ""


def _stamp() -> str:
    """Which MeetDeck version started the meet-board that's running (meet-board lives on through updates)."""
    try:
        return (data_dir() / "started_by.txt").read_text().strip()
    except OSError:
        return ""


def stop():
    """Stop meet-board on this PC (Quit MeetDeck, or Meet-board turned off)."""
    if not available():
        return
    _ps("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe' OR Name='MeetDeck Server.exe'\" | "
        "Where-Object { $_.CommandLine -like '*meetboard*run.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    try:
        subprocess.run(["taskkill", "/F", "/T", "/IM", "meet-board.exe"], capture_output=True, creationflags=_NOWIN, timeout=30)
    except Exception:
        pass


def status() -> dict:
    ok = available()
    return {"available": ok, "running": running() if ok else False, "data": str(data_dir()) if ok else "",
            "installed": ok, **STATE}


def autostart(settings_file: Path):
    """At MeetDeck's start: run meet-board when it's turned on and belongs on this PC."""
    try:
        st = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    except (OSError, ValueError):
        st = {}
    if available() and enabled(st) and runs_here(st):
        threading.Thread(target=start, daemon=True).start()
