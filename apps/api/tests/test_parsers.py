import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from gridline_shared import SessionType, classify_session_type
from gridline_sources import RawSchedule, SourceError, SourceOutcome, get_source
from gridline_sources.gt_world_challenge.parser import _offset, _venue


def _parse(source_id: str):
    src = get_source(source_id)
    result = src.parse(src.load_fixture())
    assert result.issues == [], result.issues
    return result.sessions


@pytest.mark.parametrize("name,expected", [
    ("Free Practice 1", SessionType.PRACTICE), ("Practice 3", SessionType.PRACTICE),
    ("Qualifying 1 - Group A", SessionType.QUALIFYING), ("Hyperpole", SessionType.QUALIFYING),
    ("Sprint Qualifying", SessionType.QUALIFYING), ("Sprint", SessionType.SPRINT),
    ("Race 2", SessionType.RACE), ("Main Race", SessionType.RACE), ("Warm-up", SessionType.WARMUP),
    ("Bronze Test", SessionType.TEST), ("Pit Lane Walk", SessionType.OTHER),
])
def test_classify(name, expected):
    assert classify_session_type(name) == expected


def test_gtwc_barcelona_times_are_utc_and_timezone_is_circuit_local():
    sessions = [s for s in _parse("gt_world_challenge") if s.event_external_id == "e254"]
    race1 = next(s for s in sessions if s.external_id == "race-1")
    assert race1.start_at == datetime(2026, 10, 3, 12, 0, tzinfo=UTC)  # 14:00 local CEST, GMT column 12:00
    assert race1.timezone == "Europe/Madrid"
    assert race1.start_at.astimezone(ZoneInfo("Europe/Madrid")).hour == 14
    assert race1.session_type == SessionType.RACE
    assert race1.circuit_name == "Circuit de Barcelona - Catalunya"
    assert {"qualifying-1-group-a", "free-practice-1", "race-2"} <= {s.external_id for s in sessions}


def test_gtwc_offset_across_midnight():
    assert _offset((0, 30), (23, 30)).total_seconds() == 3600  # local is after GMT's previous day
    assert _offset((14, 0), (12, 0)).total_seconds() == 7200


def test_session_identity_contains_no_time():
    for sid in ("formula1", "gt_world_challenge", "fia_wec", "imsa"):
        for s in _parse(sid):
            assert not re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}|\d{2}h\d{2}", s.external_id), s.external_id
            assert s.start_at.tzinfo is not None


def test_session_identities_unique_per_event():
    for sid in ("formula1", "gt_world_challenge", "fia_wec", "imsa"):
        parsed = _parse(sid)
        keys = [(p.season_year, p.event_external_id, p.external_id) for p in parsed]
        assert len(keys) == len(set(keys))


def test_f1_official_sprint_weekend():
    sg = [s for s in _parse("formula1") if s.event_external_id == "singapore"]
    kinds = {s.external_id: s.session_type for s in sg}
    assert kinds["sprint"] == SessionType.SPRINT
    assert kinds["sprint-qualifying"] == SessionType.QUALIFYING
    assert kinds["race"] == SessionType.RACE
    race = next(s for s in sg if s.external_id == "race")
    assert race.start_at == datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
    assert race.timezone == "Asia/Singapore" and race.event_name == "Singapore Grand Prix"
    assert race.start_at.astimezone(ZoneInfo(race.timezone)).hour == 20


def test_wec_official_ics_times_and_cancellations():
    fuji = [s for s in _parse("fia_wec") if s.event_external_id == "6-hours-of-fuji-2026"]
    race = next(s for s in fuji if s.session_name == "Race")
    assert race.timezone == "Asia/Tokyo" and race.start_at == datetime(2026, 9, 27, 2, 0, tzinfo=UTC)
    assert race.external_id == "session-7830"  # source-provided stable id
    cancelled = {s.session_name for s in fuji if s.status.value == "cancelled"}
    assert "Qualifying - HYPERCAR" in cancelled and "Race" not in cancelled


def test_wec_utc_ics_uses_maintained_circuit_timezone():
    lm = [s for s in _parse("fia_wec") if s.event_external_id == "24-hours-of-le-mans-2026"]
    assert {s.timezone for s in lm} == {"Europe/Paris"}
    race = next(s for s in lm if s.session_name == "Race")
    assert race.start_at == datetime(2026, 6, 13, 16, 0, tzinfo=UTC)


def test_only_imsa_is_fixture_only_and_flagged_synthetic():
    assert get_source("formula1").live and get_source("fia_wec").live and get_source("gt_world_challenge").live
    imsa = get_source("imsa")
    assert not imsa.live and "synthetic" in imsa.fixture_label
    assert imsa.display_name(imsa.load_fixture()).endswith("(synthetic dev fixture)")


GTWC_2027 = {"259": "circuit-paul-ricard", "263": "nürburgring", "266": "imola", "267": "Budapest"}


def _gtwc_2027_raw():
    src = get_source("gt_world_challenge")
    fx = src.fixture_dir / "2027"
    docs = {
        f"https://www.gt-world-challenge-europe.com/event/{eid}/{slug}": (fx / f"event_{eid}.html").read_text(encoding="utf-8")
        for eid, slug in GTWC_2027.items()
    }
    return src, RawSchedule(src.official_url, datetime.now(UTC), docs)


def test_gtwc_2027_empty_timetable_shells_await_publication():
    src, raw = _gtwc_2027_raw()
    result = src.parse(raw)
    assert result.sessions == [] and result.issues == []
    assert result.outcome is SourceOutcome.AWAITING_PUBLICATION
    assert {a.event for a in result.awaiting} == {"e259", "e263", "e266", "e267"}
    assert all(a.season_year == 2027 for a in result.awaiting)


def test_gtwc_venue_parsing_handles_missing_circuit_and_hungary():
    assert _venue(", Germany") == (None, "DE", "Europe/Berlin")
    assert _venue("Hungaroring, Hungary") == ("Hungaroring", "HU", "Europe/Budapest")
    with pytest.raises(SourceError, match="country"):
        _venue("Nowhere, Atlantis")


def test_gtwc_2027_missing_timetable_shell_is_an_issue_not_awaiting():
    src, raw = _gtwc_2027_raw()
    docs = dict(raw.documents)
    first = next(iter(docs))
    docs[first] = docs[first].replace('<div class="timetable">', '<div class="timetableX">')
    result = src.parse(RawSchedule(raw.source_url, raw.fetched_at, docs))
    assert len(result.awaiting) == 3 and len(result.issues) == 1 and "no timetable" in result.issues[0].message
    assert result.sessions == [] and result.outcome is SourceOutcome.FAILED  # genuine issue wins over awaiting


def test_gtwc_2027_table_without_container_is_an_issue_not_awaiting():
    src, raw = _gtwc_2027_raw()
    docs = dict(raw.documents)
    first = next(iter(docs))
    docs = {first: docs[first].replace('<div class="timetable">', '<div class="timetable"><table></table>')}
    result = src.parse(RawSchedule(raw.source_url, raw.fetched_at, docs))
    assert result.awaiting == [] and len(result.issues) == 1 and "no timetable" in result.issues[0].message
    assert result.outcome is SourceOutcome.FAILED


def test_gtwc_published_and_awaiting_events_mixed_is_partial():
    src = get_source("gt_world_challenge")
    raw26 = src.load_fixture()
    _, raw27 = _gtwc_2027_raw()
    docs = {
        "https://www.gt-world-challenge-europe.com/event/254/barcelona": raw26.documents["event_254.html"],
        "https://www.gt-world-challenge-europe.com/event/259/circuit-paul-ricard": raw27.documents[
            "https://www.gt-world-challenge-europe.com/event/259/circuit-paul-ricard"
        ],
    }
    result = src.parse(RawSchedule(raw26.source_url, raw26.fetched_at, docs))
    assert result.sessions and {s.event_external_id for s in result.sessions} == {"e254"}
    assert [a.event for a in result.awaiting] == ["e259"] and result.issues == []
    assert result.outcome is SourceOutcome.PARTIAL
