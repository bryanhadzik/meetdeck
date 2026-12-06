# Inside MeetDeck, meet-board is part of it and has MeetDeck's version (app\\VERSION, one folder up).
# A standalone build overwrites this file with its own release version.
import os as _os

__version__ = "0.0.0-dev"
try:
    with open(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "VERSION")) as _f:
        __version__ = _f.read().strip() or __version__
except OSError:
    pass
