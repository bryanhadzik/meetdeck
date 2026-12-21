import main


def test_meet_days_covers_every_day():
    assert main._meet_days({"meet": {"start": "2026-12-18", "end": "2026-12-19"}}, {}) == ["2026-12-18", "2026-12-19"]
    assert main._meet_days({"meet": {"start": "2026-12-18", "end": ""}}, {}) == ["2026-12-18"]
    assert main._meet_days({"meet": {}}, {"date": "2026-11-20"}) == ["2026-11-20"]
    assert len(main._meet_days({"meet": {"start": "2026-12-01", "end": "2026-12-31"}}, {})) == 7
    assert main._meet_days({"meet": {"start": "2026-12-19", "end": "2026-12-18"}}, {}) == ["2026-12-19"]
