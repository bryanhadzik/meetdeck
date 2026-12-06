"""This season's standings (utahswimcoach.com) sent with MeetDeck start lists."""
import pytest

import CTS_Scoreboard as C

DOC = {"format": "meetdeck-startlist", "version": 1, "state_src": {"name": "utahswimcoach.com", "as_of": "2026-11-10T09:00"},
       "events": [
           {"number": 3, "gender": "F", "distance": 50, "stroke": "A",
            "state_now": [{"cls": "4A", "line": 28.2, "spots": 32, "top": 25.1}],
            "heats": [{"heat": 1, "lanes": [
                {"lane": 4, "team": "STAN", "first": "Ava", "last": "Cox", "state": {"cls": "4A", "rank": 5, "sb": 25.5}},
                {"lane": 5, "team": "STAN", "first": "Mia", "last": "Lee"}]}]},
           {"number": 1, "gender": "F", "distance": 200, "stroke": "E", "relay": True,
            "heats": [{"heat": 1, "lanes": [{"lane": 3, "team": "GHS", "letter": "A", "state": {"cls": "3A", "rank": 2, "sb": 121.0}}]}]}]}


@pytest.fixture
def clean(monkeypatch):
    for k in ("usc_lanes", "usc_events", "usc_src", "usc_board"):
        monkeypatch.setitem(C.settings, k, C.settings.get(k))
    yield


def test_store_and_match(clean):
    C._store_usc(DOC)
    assert C._usc_lane(3, "STAN", "Ava Cox") == {"cls": "4A", "rank": 5, "sb": 25.5, "last": "Cox", "first": "Ava"}
    assert C._usc_lane(3, "STAN", "COX, AVA") is not None        # .scb name styles
    assert C._usc_lane(3, "STAN", "Mia Lee") is None
    assert C._usc_lane(3, "TOOEL", "Ava Cox") is None
    assert C._usc_lane(1, "GHS", 'Grantsville "A"')["rank"] == 2
    assert C._usc_lane(1, "GHS", 'Grantsville "B"') is None
    assert C._usc_event(3)[0]["line"] == 28.2 and C._usc_event(1) is None
    C.settings["usc_board"] = False
    assert C._usc_lane(3, "STAN", "Ava Cox") is None and C._usc_event(3) is None


def test_plain_start_list_clears_old_standings(clean):
    C._store_usc(DOC)
    C._store_usc({"events": [{"number": 3, "heats": []}]})
    assert C._usc_lane(3, "STAN", "Ava Cox") is None and C.settings["usc_src"] == {}


def test_startlist_get_echoes_the_meet(monkeypatch, clean):
    monkeypatch.setitem(C.settings, "schedule_meet", {"id": "abc123", "name": "Fremont @ Tooele", "date": "2026-11-12"})
    g = C.app.test_client().get("/api/startlists").get_json()
    assert g["meet"]["id"] == "abc123"


def test_brothers_in_the_same_event_get_their_own_season_best(clean):
    """Ryan Jewkes showed SEASON BEST at 1:04.46 against Eric Jewkes' 1:35.41 (same team, same event)."""
    doc = {"events": [{"number": 18, "heats": [
        {"heat": 1, "lanes": [{"lane": 6, "team": "GHS", "first": "Eric", "last": "Jewkes", "state": {"cls": "3A", "rank": 84, "sb": 95.41}}]},
        {"heat": 2, "lanes": [{"lane": 4, "team": "GHS", "first": "Ryan", "last": "Jewkes", "state": {"cls": "3A", "rank": 4, "sb": 63.29}}]}]}]}
    C._store_usc(doc)
    assert C._usc_lane(18, "GHS", "Ryan Jewkes")["sb"] == 63.29
    assert C._usc_lane(18, "GHS", "JEWKES, RYAN")["sb"] == 63.29
    assert C._usc_lane(18, "GHS", "Eric Jewkes")["sb"] == 95.41
    assert C._usc_lane(18, "GHS", "R Jewkes") is None          # can't tell which brother: no tag rather than a wrong one
