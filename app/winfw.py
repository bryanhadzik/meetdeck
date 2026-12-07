"""Other devices (phones, other laptops, the meet board's TVs) reaching MeetDeck on a Windows PC.

Off by default: MeetDeck and meet-board listen on this PC only (127.0.0.1), and Windows never asks about the
firewall. Setup > Other devices turns it on: MeetDeck listens on the network (0.0.0.0) and adds its Windows
Firewall rule (one administrator prompt, private and work networks only)."""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # ...\MeetDeck
SERVER = ROOT / "python" / "MeetDeck Server.exe"
PYW = ROOT / "python" / "pythonw.exe"
_NOWIN = 0x08000000
_FW = {}


def is_windows() -> bool:
    return os.name == "nt"


def rules(fresh=False) -> dict | None:
    """Windows Firewall's enabled inbound rules by program: {program path (lower case): {"allow", "block"}}, plus
    "*off*" when the firewall is off. None: couldn't tell (or not Windows)."""
    if "rules" in _FW and not fresh:
        return _FW["rules"]
    out = None
    if is_windows():
        try:
            run = lambda *a: subprocess.run(["netsh", "advfirewall", *a], capture_output=True, text=True,
                                            creationflags=_NOWIN, timeout=20).stdout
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
        except Exception as e:
            print("firewall check:", e)
    _FW["rules"] = out
    return out


def lets_in(exe: Path, fresh=False) -> bool | None:
    """Does Windows Firewall let other devices reach this program? None: couldn't tell."""
    r = rules(fresh)
    if r is None:
        return None
    if "*off*" in r:
        return True
    acts = r.get(str(exe).lower(), set())
    return "allow" in acts and "block" not in acts


def remote_on(settings: dict) -> bool:
    """Should MeetDeck listen for other devices? MEETDECK_HOST in meetdeck.env wins; then Setup's setting. A PC set up
    before the setting existed keeps doing what it did: on where the firewall already lets MeetDeck in."""
    h = os.environ.get("MEETDECK_HOST")
    if h:
        return h != "127.0.0.1"
    if "allow_remote" in settings:
        return bool(settings["allow_remote"])
    if not is_windows():
        return True                    # the server / docker copy: other devices are the point
    return lets_in(SERVER) is True or lets_in(PYW) is True


def host(settings: dict) -> str:
    return "0.0.0.0" if remote_on(settings) else "127.0.0.1"


def allow(exe: Path | None = None) -> bool:
    """Add MeetDeck's Windows Firewall rule: one administrator prompt on this PC's screen (private and work networks
    only - not public Wi-Fi). Meet-board runs as the same program, so its TVs get in too."""
    if not is_windows():
        return False
    exe = str(exe or (SERVER if SERVER.exists() else Path(sys.executable)))
    try:
        import ctypes
        # every inbound rule for the program goes first: a cancelled first-start prompt leaves a Block rule
        # (often named after the program), and Block beats Allow
        cmd = (f'/c netsh advfirewall firewall delete rule name=all dir=in program="{exe}" & '
               f'netsh advfirewall firewall add rule name="MeetDeck" dir=in action=allow program="{exe}" '
               f'enable=yes profile=private,domain')
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", cmd, None, 0)
        _FW.pop("rules", None)
        return r > 32
    except Exception as e:
        print("firewall allow:", e)
        return False
