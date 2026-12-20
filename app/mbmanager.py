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
RUN_CORE = APP / "meetboard" / "run_core.py"   # the console core: owns the serial port and the screens (port 5000)
PORT = 5000
BACKEND_PORT = 5002                            # the meet board itself, behind the core
LINK_PORT = 5004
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


def _listening(port) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def running() -> bool:
    return _listening(PORT)


def core_running() -> bool:
    """The console core answers (asked over HTTP: a bare connection to its link port would look like a meet board)."""
    import urllib.request
    try:
        with urllib.request.urlopen(LOCAL_URL + "/_core/status", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _python():
    srv = ROOT / "python" / "MeetDeck Server.exe"
    return srv if srv.exists() else ROOT / "python" / "pythonw.exe"


def _launch(script, env, data):
    subprocess.Popen([str(_python()), "-X", "utf8", str(script)], cwd=str(data), env=env,
                     creationflags=_NOWIN | 0x00000200, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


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
            if RUN_CORE.exists():
                return _start_with_core()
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


def _env(data):
    try:
        st = json.loads((_data() / "settings.json").read_text())
    except (OSError, ValueError):
        st = {}
    import winfw          # this PC only, unless Setup > Other devices is on (then the TVs can connect)
    return dict(os.environ, MEETBOARD_DATA=str(data), MEETBOARD_HOST=winfw.host(st))


def _start_with_core():
    """The console core first (it stays up across updates), then the meet board behind it - restarted only when
    its code changed."""
    data = data_dir()
    data.mkdir(parents=True, exist_ok=True)
    if not core_running():
        if running():                         # a meet board from before the core holds port 5000: stop it
            stop()
            for _ in range(40):
                if not running():
                    break
                time.sleep(0.25)
        STATE["busy"] = "starting the console core"
        _launch(RUN_CORE, _env(data), data)
        for _ in range(60):
            if core_running() and running():
                break
            time.sleep(0.5)
        else:                                 # no core: run the meet board the old way (it takes port 5000 itself)
            print("meet-board: the console core didn't start - see meet-board-core.log; running without it")
            _ps("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe' OR Name='MeetDeck Server.exe'\" | "
                "Where-Object { $_.CommandLine -like '*meetboard*run_core.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
            _launch(RUN, _env(data), data)
            return
    if _listening(BACKEND_PORT) and _stamp() == _version():
        return
    if _listening(BACKEND_PORT):
        stop()                                # its code changed: restart just the meet board
        for _ in range(40):
            if not _listening(BACKEND_PORT):
                break
            time.sleep(0.25)
    STATE["busy"] = "starting meet-board"
    _launch(RUN, dict(_env(data), MEETBOARD_CORE="1", MEETBOARD_BACKEND_PORT=str(BACKEND_PORT)), data)
    for _ in range(120):
        if _listening(BACKEND_PORT):
            try:
                (data / "started_by.txt").write_text(_version())
            except OSError:
                pass
            return
        time.sleep(0.5)
    STATE["error"] = "it didn't answer - see meet-board.log in " + str(data)


def _version() -> str:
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
            print("meet-board pages_updated:", x)


def _stamp() -> str:
    """Which MeetDeck version started the meet-board that's running (meet-board lives on through updates)."""
    try:
        return (data_dir() / "started_by.txt").read_text().strip()
    except OSError:
        return ""


def stop_all():
    """Stop meet-board and its console core (Quit, or an update that swaps the whole program folder)."""
    stop()
    if not available():
        return
    _ps("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe' OR Name='MeetDeck Server.exe'\" | "
        "Where-Object { $_.CommandLine -like '*meetboard*run_core.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")


def stop():
    """Stop meet-board on this PC (Meet-board turned off, or its code changed). Its console core keeps running."""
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
