"""Start meet-board inside MeetDeck: MeetDeck's own Python runs this (python\\pythonw.exe app\\meetboard\\run.py)
when Setup > Experimental > Meet-board is on. MEETBOARD_DATA says where meet-board keeps its files; its Python packages
travel in app\\meetboard\\vendor (MeetDeck updates carry them). Output goes to meet-board.log there.
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "vendor")]
data = os.environ.setdefault("MEETBOARD_DATA", os.path.join(os.path.expanduser("~"), "Documents", "MeetDeck", "meet-board"))
os.makedirs(data, exist_ok=True)
if sys.stdout is None or "pythonw" in sys.executable.lower() or "server" in sys.executable.lower():
    log = open(os.path.join(data, "meet-board.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
os.chdir(data)
sys.argv = [os.path.join(HERE, "CTS_Scoreboard.py")] + sys.argv[1:]
runpy.run_path(os.path.join(HERE, "CTS_Scoreboard.py"), run_name="__main__")
