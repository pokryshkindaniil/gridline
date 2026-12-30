import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from gridline_shared import SessionType, classify_session_type
from gridline_sources import RawSchedule, SourceError, SourceFetchFailure, SourceOutcome, get_source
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


WEC_2027_SLUG = "6-hours-of-imola-2027"
WEC_2027_CAL = "https://www.fiawec.com/en/race/calendar/5044"


def _wec_2027_doc():
    src = get_source("fia_wec")
    return (src.fixture_dir / "2027" / f"race_{WEC_2027_SLUG}.html").read_text(encoding="utf-8")


def _wec_2027_raw(doc=None, *, fetch_errors=None, extra_docs=None):
    src = get_source("fia_wec")
    docs = {f"race_{WEC_2027_SLUG}.html": _wec_2027_doc() if doc is None else doc}
    docs.update(extra_docs or {})
    return src, RawSchedule(
        src.official_url, datetime.now(UTC), docs, fetch_errors=fetch_errors or {},
    )


def test_wec_2027_calendar_404_on_valid_race_page_awaits_publication():
    src, raw = _wec_2027_raw(
        fetch_errors={f"race_{WEC_2027_SLUG}.ics": SourceFetchFailure(WEC_2027_CAL, "GET failed: HTTP 404", 404)}
    )
    result = src.parse(raw)
    assert result.sessions == [] and result.issues == []
    assert result.outcome is SourceOutcome.AWAITING_PUBLICATION
    assert [(a.event, a.season_year) for a in result.awaiting] == [(WEC_2027_SLUG, 2027)]


def test_wec_2027_missing_calendar_link_or_non_404_is_an_issue_not_awaiting():
    src, raw = _wec_2027_raw()
    result = src.parse(raw)
    assert result.awaiting == [] and len(result.issues) == 1 and "no calendar" in result.issues[0].message
    assert result.outcome is SourceOutcome.FAILED

    src, raw = _wec_2027_raw(
        fetch_errors={f"race_{WEC_2027_SLUG}.ics": SourceFetchFailure(WEC_2027_CAL, "GET failed: HTTP 503", 503)}
    )
    result = src.parse(raw)
    assert result.awaiting == [] and len(result.issues) == 1 and "503" in result.issues[0].message
    assert result.outcome is SourceOutcome.FAILED


def test_wec_2027_calendar_404_with_invalid_race_page_is_not_awaiting():
    src, raw = _wec_2027_raw(
        doc="<html><body>maintenance</body></html>",
        fetch_errors={f"race_{WEC_2027_SLUG}.ics": SourceFetchFailure(WEC_2027_CAL, "GET failed: HTTP 404", 404)},
    )
    result = src.parse(raw)
    assert result.awaiting == [] and len(result.issues) == 1 and "JSON-LD" in result.issues[0].message
    assert result.outcome is SourceOutcome.FAILED


def test_wec_published_2026_and_awaiting_2027_mixed_is_partial():
    src = get_source("fia_wec")
    raw26 = src.load_fixture()
    _, raw27 = _wec_2027_raw(
        fetch_errors={f"race_{WEC_2027_SLUG}.ics": SourceFetchFailure(WEC_2027_CAL, "GET failed: HTTP 404", 404)}
    )
    docs = dict(raw26.documents)
    docs.update(raw27.documents)
    result = src.parse(RawSchedule(raw26.source_url, raw26.fetched_at, docs, fetch_errors=raw27.fetch_errors))
    assert len(result.sessions) == 71 and result.issues == []
    assert [(a.event, a.season_year) for a in result.awaiting] == [(WEC_2027_SLUG, 2027)]
    assert result.outcome is SourceOutcome.PARTIAL


def test_f1_2027_fixtures_parse_with_country_codes():
    src = get_source("formula1")
    fx = src.fixture_dir / "2027"
    docs = {
        f"https://www.formula1.com/en/racing/2027/{slug}": (fx / f"race_{slug}.html").read_text(encoding="utf-8")
        for slug in ("australia", "portugal", "turkey")
    }
    result = src.parse(RawSchedule(src.official_url, datetime.now(UTC), docs))
    assert result.issues == [] and result.awaiting == [] and result.outcome is SourceOutcome.SUCCESS
    assert len(result.sessions) == 15 and {s.season_year for s in result.sessions} == {2027}
    assert {s.event_external_id: (s.country_code, s.timezone) for s in result.sessions} == {
        "australia": ("AU", "Australia/Melbourne"),
        "portugal": ("PT", "Europe/Lisbon"),
        "turkey": ("TR", "Asia/Istanbul"),
    }


def test_f1_live_address_aliases_map_to_country_codes():
    src = get_source("formula1")
    sessions = src.parse(src.load_fixture()).sessions
    by_event = {}
    for s in sessions:
        by_event.setdefault(s.event_external_id, s.country_code)
    assert by_event["great-britain"] == "GB"
    assert by_event["las-vegas"] == "US"
    assert by_event["miami"] == "US"
    assert by_event["united-arab-emirates"] == "AE"
