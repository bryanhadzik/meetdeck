"""Where things live, whether running from source, inside MeetDeck, or as a PyInstaller exe.

BUNDLE_DIR holds read-only resources shipped with the app (templates, static).
DATA_DIR holds files the app writes (settings.json, clips, music). Inside MeetDeck that is MEETBOARD_DATA (MeetDeck
sets it: Documents\\MeetDeck\\meet-board, or the folder an older meet-board.exe kept its files in), so updates -
which replace MeetDeck's app folder - never touch it. A PyInstaller exe keeps them next to meet-board.exe.
"""
import os
import sys

FROZEN = getattr(sys, 'frozen', False)

if FROZEN:
    BUNDLE_DIR = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    DATA_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = BUNDLE_DIR

IN_MEETDECK = bool(os.environ.get('MEETBOARD_DATA'))      # run by MeetDeck (Setup > Experimental > Meet-board)
if IN_MEETDECK:
    DATA_DIR = os.environ['MEETBOARD_DATA']
    os.makedirs(DATA_DIR, exist_ok=True)


def bundle_path(*parts):
    return os.path.join(BUNDLE_DIR, *parts)


def data_path(*parts):
    return os.path.join(DATA_DIR, *parts)
