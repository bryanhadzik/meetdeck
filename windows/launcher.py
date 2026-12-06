"""MeetDeck for Windows: runs the MeetDeck server on this PC and opens it in the browser.

MeetDeck.exe is the one program to start. It also runs meet-board when Setup > Experimental > Meet-board is on
(app\\mbmanager.py), and Quit stops both.

- The program lives in %LOCALAPPDATA%\\Programs\\MeetDeck (MeetDeck-Setup.exe puts it there; no administrator
  needed). A copy unzipped somewhere else moves itself there once, on its first start after an update.
- Data lives in Documents\\MeetDeck (first run copies the starter data that ships with the app).
- The timing-console bridge runs inside the app, so the console just plugs into this laptop.
- A tray icon (bottom-right) has Open MeetDeck, Open meet board, Open data folder and Quit.
"""
import os
import re
import subprocess
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import mbmanager            # app\mbmanager.py: meet-board on this PC (Setup > Experimental)

ROOT = Path(__file__).resolve().parent.parent          # ...\MeetDeck
APP = ROOT / "app"
DATA = Path(os.environ.get("MEETDECK_DATA") or (Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Documents" / "MeetDeck"))
PORT = int(os.environ.get("MEETDECK_PORT", "8001"))
BRIDGE_PORT = 8766
HOME = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "Programs" / "MeetDeck"   # install folder
# what a MeetDeck install is made of (an old unzipped copy may share its folder with the data: Documents\MeetDeck)
PROGRAM = ("python", "app", "seed", "start.py", "MeetDeck.exe", "README.txt", "MeetDeck.bat", "MeetDeck (show log).bat",
           "CTS console emulator.bat", "Uninstall MeetDeck.exe")
URL = f"http://127.0.0.1:{PORT}/"
# the Python that runs the server: "MeetDeck Server.exe" (pythonw.exe under MeetDeck's name and icon, so Windows
# Firewall and Task Manager say MeetDeck, not Python - source windows/launcher-exe/server.c), or pythonw.exe
SERVER = ROOT / "python" / "MeetDeck Server.exe"
PYW = ROOT / "python" / "pythonw.exe"

DATA.mkdir(parents=True, exist_ok=True)
LOG = open(DATA / "meetdeck.log", "a", encoding="utf-8", buffering=1)
if sys.stdout is None or "pythonw" in sys.executable.lower() or "meetdeck server" in sys.executable.lower():
    sys.stdout = sys.stderr = LOG


def log(msg):
    LOG.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def first_run():
    """Copy the starter data (host schools' master meets, rules library, settings) on first start."""
    seed = ROOT / "seed"
    if not seed.exists():
        return
    for item in seed.iterdir():
        dst = DATA / item.name
        if dst.exists():
            continue
        if item.is_dir():
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)
        log(f"seeded {item.name}")


def load_env():
    """Optional settings file Documents\\MeetDeck\\meetdeck.env (KEY=value lines), e.g. MEETDECK_PORT."""
    f = DATA / "meetdeck.env"
    if not f.exists():
        f.write_text("# MeetDeck settings - KEY=value, one per line. Restart MeetDeck after changing.\n"
                     , encoding="utf-8")
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def fonts():
    """Meet Manager prints in Cambria, which every Windows PC already has."""
    mine = DATA / "fonts"
    if (mine / "cambria.ttc").exists() and (mine / "cambriab.ttf").exists():
        return str(mine)
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    return str(win) if (win / "cambria.ttc").exists() else str(mine)


def running() -> bool:
    try:
        with urllib.request.urlopen(URL + "api/settings", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def port_free(p) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", p)) != 0


def shortcut():
    """Desktop + Start menu shortcuts: MeetDeck (MeetDeck.exe, the one program to start). The old separate
    "MeetDeck Launcher" shortcuts go away - MeetDeck.exe does it all now."""
    try:
        exe = ROOT / "MeetDeck.exe"
        if not exe.exists():
            return
        for folder in (Path(os.environ["USERPROFILE"]) / "Desktop",
                       Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"):
            if not folder.exists():
                continue
            old = folder / "MeetDeck Launcher.lnk"
            if old.exists():
                old.unlink()
            lnk = folder / "MeetDeck.lnk"
            if lnk.exists() and str(exe).lower() == _lnk_target(lnk).strip().lower() and not _lnk_args(lnk).strip():
                continue
            ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');$s.TargetPath='{exe}';$s.Arguments='';"
                  f"$s.WorkingDirectory='{ROOT}';$s.IconLocation='{exe},0';$s.Description='MeetDeck';$s.Save()")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=0x08000000, timeout=30)
    except Exception:
        log("shortcut: " + traceback.format_exc())


def _lnk_target(lnk) -> str:
    try:
        import subprocess
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').TargetPath"],
                           capture_output=True, text=True, creationflags=0x08000000, timeout=20)
        return r.stdout
    except Exception:
        return ""


def launcher_exe():
    """Copy app/tools/MeetDeck.exe (updates bring it) to the MeetDeck folder when it's new or changed."""
    try:
        for name, dst in (("MeetDeck.exe", ROOT / "MeetDeck.exe"), ("Uninstall MeetDeck.exe", ROOT / "Uninstall MeetDeck.exe"),
                          ("MeetDeck Server.exe", SERVER)):
            src = APP / "tools" / name
            if src.exists() and dst.parent.exists() and (not dst.exists() or dst.read_bytes() != src.read_bytes()):
                try:
                    shutil.copy2(src, dst)
                except OSError:          # in use (MeetDeck is running as it): next start
                    log(f"launcher exe: {name} is in use, not replaced")
    except Exception:
        log("launcher exe: " + traceback.format_exc())


def _lnk_args(lnk) -> str:
    try:
        import subprocess
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').Arguments"],
                           capture_output=True, text=True, creationflags=0x08000000, timeout=20)
        return r.stdout
    except Exception:
        return ""


def refresh_start():
    """An update may bring a newer start.py (and the launcher); keep the MeetDeck folder's copies current."""
    try:
        src, dst = APP / "start.py", ROOT / "start.py"
        if src.exists() and (not dst.exists() or src.read_bytes() != dst.read_bytes()):
            shutil.copy2(src, dst)
        for old in ("MeetDeck Launcher.cmd", "MeetDeck Launcher.exe"):       # one program now: MeetDeck.exe
            try:
                (ROOT / old).unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:
        log("start.py: " + traceback.format_exc())


def start_bridge():
    """The CTS timing-console bridge (same as timing\\bridge.py, inside the app)."""
    if not port_free(BRIDGE_PORT):
        return
    try:
        sys.path.insert(0, str(APP / "timing"))
        import bridge
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", BRIDGE_PORT), bridge.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        if hasattr(bridge, "start_auto"):
            bridge.start_auto()        # connects to the console's remembered port by itself
        log("timing bridge on 8766")
    except Exception:
        log("bridge: " + traceback.format_exc())


def serve():
    import uvicorn
    sys.path.insert(0, str(APP))
    os.chdir(ROOT)
    import main  # noqa: F401  (MeetDeck server)
    # every network card (0.0.0.0), so phones / other laptops on the same network can open it at
    # http://<this PC's IP>:8001 - MEETDECK_HOST=127.0.0.1 in meetdeck.env keeps it to this PC only
    uvicorn.run(main.app, host=os.environ.get("MEETDECK_HOST", "0.0.0.0"), port=PORT, log_level="warning", log_config=None)


def lan_urls() -> list:
    """http://<ip>:8001/ for this PC's network addresses (not loopback / link-local)."""
    ips = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:   # the address used to reach the network
            s.connect(("192.0.2.1", 9))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.add(ip)
    except OSError:
        pass
    ips = sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))
    return [f"http://{ip}:{PORT}/" for ip in ips]


_FW = {}


def fw_rules() -> dict | None:
    """Windows Firewall's enabled inbound rules by program: {program path (lower case): {"allow", "block"}}, plus
    "*off*" when the firewall is off. None: couldn't tell. Read once per start (netsh takes a moment)."""
    if "rules" in _FW:
        return _FW["rules"]
    out = None
    try:
        run = lambda *a: subprocess.run(["netsh", "advfirewall", *a], capture_output=True, text=True,
                                        creationflags=0x08000000, timeout=20).stdout
        prof = run("show", "currentprofile")
        txt = run("firewall", "show", "rule", "name=all", "dir=in", "verbose")
        if "Rule Name" in txt:
            out = {}
            if re.search(r"^State\s+OFF\s*$", prof, re.M | re.I):
                out["*off*"] = {"allow"}
            for blk in txt.split("Rule Name:")[1:]:
                f = dict((k.strip().lower(), v.strip()) for k, _, v in (ln.partition(":") for ln in blk.splitlines()) if _)
                prog, act = (f.get("program") or "").lower(), f.get("action", "").lower()
                if prog and f.get("enabled", "").lower() == "yes" and act in ("allow", "block"):
                    out.setdefault(prog, set()).add(act)
    except Exception:
        log("firewall check: " + traceback.format_exc())
    _FW["rules"] = out
    return out


def lets_in(exe: Path) -> bool | None:
    """Does Windows Firewall let other devices reach this program? None: couldn't tell."""
    r = fw_rules()
    if r is None:
        return None
    if "*off*" in r:
        return True
    acts = r.get(str(exe).lower(), set())
    return "allow" in acts and "block" not in acts


def lan_open() -> bool | None:
    """Can phones / other laptops reach MeetDeck through Windows Firewall? True: an inbound Allow rule for the
    program running MeetDeck (or the firewall is off). False: none, or a Block rule - typical when the first-start
    firewall prompt needed an administrator and was cancelled. None: couldn't tell."""
    return lets_in(Path(sys.executable))


def server_exe() -> Path:
    """Which program should run MeetDeck: "MeetDeck Server.exe" - except where Windows Firewall already lets
    pythonw.exe in and not it yet (a PC set up before it existed): keep phones working, stay on pythonw.exe."""
    if not SERVER.exists():
        return PYW
    if os.environ.get("MEETDECK_HOST", "0.0.0.0") != "127.0.0.1" and lets_in(PYW) is True and lets_in(SERVER) is not True:
        return PYW
    return SERVER


def switch_exe():
    """Running on the wrong one of pythonw.exe / MeetDeck Server.exe: start again on the right one (once)."""
    if os.name != "nt" or os.environ.get("MEETDECK_SWITCHED") or "--console" in sys.argv:
        return
    me = Path(sys.executable)
    if me.name.lower() not in ("pythonw.exe", "meetdeck server.exe"):
        return
    want = server_exe()
    if not want.exists() or want.resolve() == me.resolve():
        return
    log(f"starting on {want.name} instead of {me.name}")
    os.environ["MEETDECK_SWITCHED"] = "1"
    subprocess.Popen([str(want), "-X", "utf8", str(ROOT / "start.py"), *sys.argv[1:]], cwd=str(ROOT), creationflags=0x08000000)
    os._exit(0)


def allow_lan():
    """Tray > Let other devices connect: one administrator prompt adds MeetDeck's Windows Firewall rule
    (private and work networks only - not public Wi-Fi)."""
    try:
        import ctypes
        exe = sys.executable
        cmd = (f'/c netsh advfirewall firewall delete rule name="MeetDeck" program="{exe}" & '
               f'netsh advfirewall firewall add rule name="MeetDeck" dir=in action=allow program="{exe}" '
               f'enable=yes profile=private,domain')
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", cmd, None, 0)
        log(f"firewall allow asked ({r})")
    except Exception:
        log("firewall allow: " + traceback.format_exc())


def tray(stop):
    try:
        import pystray
        from PIL import Image, ImageDraw
        ico = APP / "static" / "meetdeck.png"
        if ico.exists():
            img = Image.open(ico)
        else:
            img = Image.new("RGB", (64, 64), (31, 111, 235))
            ImageDraw.Draw(img).text((14, 20), "MD", fill="white")
        lan = os.environ.get("MEETDECK_HOST", "0.0.0.0") != "127.0.0.1"
        ok = lan_open() if lan else False
        if lan and ok is False:      # the firewall keeps other devices out: don't offer an address that won't work
            log("Windows Firewall has no Allow rule for MeetDeck: only this PC can open it")
            others = [pystray.MenuItem("Only this PC can open MeetDeck (Windows Firewall blocks other devices)", None, enabled=False),
                      pystray.MenuItem("Let other devices connect... (asks for an administrator, then restart MeetDeck)",
                                       lambda: allow_lan())]
        else:
            others = [pystray.MenuItem(f"Other devices: {u}", (lambda u: lambda: webbrowser.open(u))(u))
                      for u in (lan_urls() if lan else [])]
        st = _settings()
        mb = mbmanager.enabled(st) and mbmanager.runs_here(st)
        tools = APP / "tools" / "MeetDeck-Launcher.ps1"
        menu = pystray.Menu(pystray.MenuItem("Open MeetDeck", lambda: webbrowser.open(URL), default=True),
                            *others,
                            *([pystray.MenuItem("Open meet board", lambda: webbrowser.open(mbmanager.LOCAL_URL))] if mb else []),
                            pystray.MenuItem("Open data folder", lambda: os.startfile(DATA)),
                            *([pystray.MenuItem("Console tools (testing)...", lambda: subprocess.Popen(
                                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(tools)],
                                creationflags=0x08000000))] if st.get("debug_tools") and tools.exists() else []),
                            pystray.MenuItem("Quit MeetDeck" + (" and meet board" if mb else ""),
                                             lambda icon: (icon.stop(), mbmanager.stop() if mb else None, stop())))
        pystray.Icon("MeetDeck", img, "MeetDeck", menu).run()
    except Exception:
        log("tray: " + traceback.format_exc())
        while True:
            time.sleep(3600)


def _settings() -> dict:
    try:
        import json
        return json.loads((DATA / "settings.json").read_text())
    except Exception:
        return {}


def moved_to():
    """This folder is an old copy that moved to the install folder: where it went (None otherwise)."""
    f = ROOT / "MOVED.txt"
    if not f.exists():
        return None
    for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("MOVED:"):
            p = Path(line[6:].strip())
            if (p / "start.py").exists():
                return p
    return None


def run_from(home: Path):
    """Start the MeetDeck in `home` (same arguments) and leave this one."""
    subprocess.Popen([str(home / "python" / "pythonw.exe"), "-X", "utf8", str(home / "start.py"), *sys.argv[1:]],
                     cwd=str(home), creationflags=0x08000000)
    os._exit(0)


def move_home(force=False) -> bool:
    r"""An unzipped copy (Documents, Desktop...) moves to %LOCALAPPDATA%\Programs\MeetDeck - where MeetDeck-Setup.exe
    installs - once, on its first start after an update: the program files are copied there, this folder gets a
    MOVED.txt pointing at it (its MeetDeck.exe forwards), and the shortcuts follow. The data stays in
    Documents\MeetDeck. Not when it would cut phones and other laptops off: Windows Firewall lets in this copy's
    Python by its path, and allowing the new one needs an administrator (Setup offers a Move button then)."""
    try:
        if ROOT.resolve() == HOME.resolve() or os.environ.get("MEETDECK_NO_MOVE") or not (ROOT / "python").exists():
            return False
        if not force and os.environ.get("MEETDECK_HOST", "0.0.0.0") != "127.0.0.1" and lan_open() is True:
            (DATA / "move_pending.txt").write_text(f"{ROOT}\n{HOME}\n", encoding="utf-8")
            log(f"not moving to {HOME}: Windows Firewall lets phones in to this copy only (an administrator has to allow the new one)")
            return False
        def ver(p):
            try:
                return tuple(int(x) for x in re.findall(r"\d+", (p / "app" / "VERSION").read_text()))
            except (OSError, ValueError):
                return ()
        newer_there = (HOME / "start.py").exists() and ver(HOME) >= ver(ROOT)     # installed with Setup already
        log(f"moving MeetDeck {ROOT} -> {HOME}" + (" (already installed there)" if newer_there else ""))
        HOME.mkdir(parents=True, exist_ok=True)
        for name in () if newer_there else PROGRAM:
            src, dst = ROOT / name, HOME / name
            if not src.exists():
                continue
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, dst)
        (ROOT / "MOVED.txt").write_text(
            f"MeetDeck moved to its install folder on {time.strftime('%Y-%m-%d %H:%M')}.\r\n"
            f"MOVED: {HOME}\r\n\r\nStart MeetDeck from the desktop or Start menu shortcut. This folder's program files\r\n"
            "(python, app, MeetDeck.exe...) aren't used any more and can be deleted. Your meets and settings are in\r\n"
            "Documents\\MeetDeck - keep those.\r\n", encoding="utf-8", newline="")
        (DATA / "move_pending.txt").unlink(missing_ok=True)
        register_uninstall(HOME)
        return True
    except Exception:
        log("move: " + traceback.format_exc())
        return False


def register_uninstall(home: Path):
    """The Apps & features entry (per user, no administrator)."""
    try:
        import winreg
        ver = (home / "app" / "VERSION").read_text().strip() if (home / "app" / "VERSION").exists() else ""
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck") as k:
            for n, v in (("DisplayName", "MeetDeck"), ("DisplayVersion", ver), ("Publisher", "MeetDeck"),
                         ("InstallLocation", str(home)), ("DisplayIcon", str(home / "MeetDeck.exe")),
                         ("UninstallString", f'"{home / "Uninstall MeetDeck.exe"}"')):
                winreg.SetValueEx(k, n, 0, winreg.REG_SZ, v)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        log("uninstall entry: " + traceback.format_exc())


def main():
    if "--restart" in sys.argv:          # the MeetDeck that asked for the restart is still exiting
        for _ in range(60):
            if not running():
                break
            time.sleep(0.25)
    home = moved_to()
    if home:                            # an old copy: MeetDeck lives in the install folder now
        run_from(home)
    if running():                      # already open: just show it
        webbrowser.open(URL)
        return
    force = DATA / "move_force.txt"            # Setup > "Move now" (phones may need an administrator afterwards)
    if move_home(force=force.exists()):
        force.unlink(missing_ok=True)
        run_from(HOME)
    force.unlink(missing_ok=True)
    launcher_exe()
    switch_exe()
    log(f"starting MeetDeck ({Path(sys.executable).name})")
    first_run()
    load_env()
    os.environ["MEETDECK_DATA"] = str(DATA)
    os.environ.setdefault("FONT_DIR", fonts())
    if (APP / "cacert.pem").exists():   # HTTPS (Gmail, Google Drive, updates) also trusts the standard CA list
        os.environ.setdefault("SSL_CERT_FILE", str(APP / "cacert.pem"))
    os.environ.pop("TZ", None)     # Windows' C runtime misreads Olson names as UTC; the PC's own clock is right
    refresh_start()
    shortcut()
    start_bridge()
    threading.Thread(target=lambda: _guard(serve), daemon=True).start()
    for _ in range(120):
        if running():
            break
        time.sleep(0.25)
    mbmanager.autostart(DATA / "settings.json")        # meet-board too, when it's turned on (Setup > Experimental)
    if "--no-browser" not in sys.argv and "--restart" not in sys.argv:   # after an update the page reloads itself
        webbrowser.open(URL)
    tray(lambda: os._exit(0))
    os._exit(0)


def _guard(fn):
    try:
        fn()
    except Exception:
        log(traceback.format_exc())


if __name__ == "__main__":
    main()
