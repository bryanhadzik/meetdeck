import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import meetboard  # noqa: E402


def test_session_starts_by_date():
    m = {"meet": {"start": "2026-12-18"}, "sessions": [
        {"no": 2, "day": 2, "start": 32400, "items": [1]},
        {"no": 1, "day": 1, "start": 54000, "items": [1]},
        {"no": 3, "day": 2, "start": 0, "items": [1]},          # no start time
        {"no": 4, "day": 1, "start": 60000, "items": []}]}      # no events
    assert meetboard.session_starts(m) == [{"date": "2026-12-18", "start": "15:00"}, {"date": "2026-12-19", "start": "09:00"}]
    assert meetboard.session_starts({"meet": {"start": ""}, "sessions": m["sessions"]}) == []
