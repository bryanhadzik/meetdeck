"""Start meet-board's console core (core.py) inside MeetDeck: MeetDeck's own Python runs this
(python\\pythonw.exe app\\meetboard\\run_core.py) before the meet board itself. It keeps running through
updates of the meet board and MeetDeck; output goes to meet-board-core.log in the meet board's folder.
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "vendor")]
data = os.environ.setdefault("MEETBOARD_DATA", os.path.join(os.path.expanduser("~"), "Documents", "MeetDeck", "meet-board"))
os.makedirs(data, exist_ok=True)
if sys.stdout is None or "pythonw" in sys.executable.lower() or "server" in sys.executable.lower():
    log = open(os.path.join(data, "meet-board-core.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
os.chdir(data)
sys.argv = [os.path.join(HERE, "core.py")] + sys.argv[1:]
runpy.run_path(os.path.join(HERE, "core.py"), run_name="__main__")
