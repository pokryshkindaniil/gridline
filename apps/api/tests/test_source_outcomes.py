"""Shared source outcome semantics, diagnostics and safety across publication states and rollover."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

from gridline_sources import (
    AwaitingPublication,
    EntryParseResult,
    ParsedDriver,
    ParsedEntry,
    ParseResult,
    SourceHttpError,
    SourceIssue,
    SourceOutcome,
)
from sqlalchemy import func, select

from app.models import Session, SessionChange, SourceRun
from app.sources.sync import sync_source
from tests.conftest import TestSession
from tests.helpers import FakeSource, make_sessions


def sessions_for(year: int, n: int, event: str = "e1"):
    base = datetime(year, 10, 1, 9, 0, tzinfo=UTC)
    return [
        replace(s, season_year=year, event_start_date=date(year, 10, 31), event_end_date=date(year, 11, 2))
        for s in make_sessions(n, event, base=base)
    ]


def pe(event: str = "e1", number: str = "1") -> ParsedEntry:
    return ParsedEntry(
        2026, event, number, "Team", (ParsedDriver("A", "One"),), "https://example.org/entries"
    )


async def run(src, db):
    return await sync_source(src, db_factory=TestSession)


def count(db, **where):
    stmt = select(func.count()).select_from(Session)
    for k, v in where.items():
        stmt = stmt.where(getattr(Session, k) == v)
    return db.scalar(stmt)


def latest_run(db) -> SourceRun:
    db.expire_all()
    return db.scalars(select(SourceRun).order_by(SourceRun.started_at.desc())).first()


def test_parse_result_outcomes():
    sessions = make_sessions(1)
    awaiting = AwaitingPublication("e2", "timetable not published", event="e2", season_year=2026)
    issue = SourceIssue("e2", "malformed page")

    assert ParseResult(sessions).outcome is SourceOutcome.SUCCESS
    assert ParseResult(sessions, [issue]).outcome is SourceOutcome.PARTIAL
    assert ParseResult(sessions, awaiting=[awaiting]).outcome is SourceOutcome.PARTIAL
    assert ParseResult(sessions, [issue], awaiting=[awaiting]).outcome is SourceOutcome.PARTIAL
    assert ParseResult([], awaiting=[awaiting]).outcome is SourceOutcome.AWAITING_PUBLICATION
    assert ParseResult([]).outcome is SourceOutcome.FAILED
    assert ParseResult([], [issue]).outcome is SourceOutcome.FAILED
    assert ParseResult([], [issue], awaiting=[awaiting]).outcome is SourceOutcome.FAILED


def test_entry_parse_result_outcomes():
    entry = pe()
    awaiting = AwaitingPublication("entry-lists", "not published", season_year=2026)
    issue = SourceIssue("e1", "malformed entry list")

    assert EntryParseResult([entry]).outcome is SourceOutcome.SUCCESS
    assert EntryParseResult([entry], [issue]).outcome is SourceOutcome.PARTIAL
    assert EntryParseResult([entry], awaiting=[awaiting]).outcome is SourceOutcome.PARTIAL
    assert EntryParseResult([], awaiting=[awaiting]).outcome is SourceOutcome.AWAITING_PUBLICATION
    assert EntryParseResult([], [issue]).outcome is SourceOutcome.FAILED
    assert EntryParseResult([], [issue], awaiting=[awaiting]).outcome is SourceOutcome.FAILED
    assert EntryParseResult([]).outcome is SourceOutcome.SUCCESS  # settled/no-op


async def test_awaiting_publication_preserves_existing_data_and_recovers(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 10))), db)
    assert count(db) == 10
    awaiting = AwaitingPublication("e1", "timetable shell is empty", event="e1", season_year=2026)

    res = await run(FakeSource(ParseResult([], awaiting=[awaiting])), db)
    assert res.status == "awaiting_publication" and res.awaiting == [awaiting] and res.error is None
    assert res.stats is None
    assert count(db) == 10 and count(db, status="cancelled") == 0
    row = latest_run(db)
    assert (row.status, row.records_seen, row.records_changed, row.issues, row.error) == (
        "awaiting_publication", 0, 0, 1, None
    )

    again = await run(FakeSource(ParseResult([], awaiting=[awaiting])), db)
    assert again.status == "awaiting_publication"
    assert count(db) == 10 and db.scalar(select(func.count()).select_from(SessionChange)) == 0

    recovered = await run(FakeSource(ParseResult(sessions_for(2026, 10))), db)
    assert recovered.status == "success" and recovered.stats.inserted == 0 and recovered.stats.cancelled == 0
    assert count(db) == 10 and count(db, status="cancelled") == 0


async def test_zero_sessions_with_issues_records_diagnostics(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 10))), db)
    issues = [SourceIssue("e1", "timetable container missing"), SourceIssue("e2", "malformed JSON-LD")]
    res = await run(FakeSource(ParseResult([], issues=issues)), db)
    assert res.status == "failed"
    assert "zero sessions" in res.error and "timetable container missing" in res.error
    assert "malformed JSON-LD" in res.error and "keeping existing data" in res.error
    row = latest_run(db)
    assert (row.status, row.issues) == ("failed", 2)
    assert "timetable container missing" in row.error and "malformed JSON-LD" in row.error
    assert count(db) == 10 and count(db, status="cancelled") == 0


async def test_mixed_publication_excludes_awaiting_event_from_baseline(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 2, "e1"))), db)
    await run(FakeSource(ParseResult(sessions_for(2026, 4, "e2"))), db)
    assert count(db) == 6

    awaiting = AwaitingPublication("e2", "timetable not published yet", event="e2", season_year=2026)
    res = await run(FakeSource(ParseResult(sessions_for(2026, 2, "e1"), awaiting=[awaiting])), db)
    # Without excluding awaiting events the baseline would be 6 and 2 sessions would trip the 50% guard.
    assert res.status == "partial" and res.stats.cancelled == 0 and res.awaiting == [awaiting]
    assert count(db) == 6 and count(db, status="cancelled") == 0
    assert db.scalar(select(func.count()).select_from(SessionChange)) == 0
    row = latest_run(db)
    assert (row.status, row.issues, row.error) == ("partial", 1, None)


async def test_partial_issues_and_awaiting_are_both_reported(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 4, "e1"))), db)
    issue = SourceIssue("e2", "markup changed")
    awaiting = AwaitingPublication("e3", "timetable shell is empty", event="e3", season_year=2026)
    res = await run(
        FakeSource(ParseResult(sessions_for(2026, 4, "e1"), [issue], awaiting=[awaiting])), db
    )
    assert res.status == "partial" and res.issues == ["e2: markup changed"] and res.awaiting == [awaiting]
    row = latest_run(db)
    assert (row.status, row.issues) == ("partial", 2)
    assert "e2: markup changed" in row.error and "e3" not in row.error


async def test_season_rollover_and_repeated_sync_are_stable(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 10, "e2026"))), db)
    first = await run(FakeSource(ParseResult(sessions_for(2027, 4, "e2027"))), db)
    assert first.status == "success" and first.stats.inserted == 4
    assert count(db) == 14 and count(db, status="cancelled") == 0

    repeated = await run(FakeSource(ParseResult(sessions_for(2027, 4, "e2027"))), db)
    assert repeated.status == "success" and repeated.stats.changed == 0
    assert count(db) == 14 and count(db, status="cancelled") == 0

    shrunk = await run(FakeSource(ParseResult(sessions_for(2027, 1, "e2027"))), db)
    assert shrunk.status == "failed" and "keeping existing data" in shrunk.error
    assert count(db) == 14 and count(db, status="cancelled") == 0

    awaiting = AwaitingPublication("e2027", "timetable not published yet", event="e2027", season_year=2027)
    waiting = await run(FakeSource(ParseResult([], awaiting=[awaiting])), db)
    assert waiting.status == "awaiting_publication"
    assert count(db) == 14 and count(db, status="cancelled") == 0

    recovered = await run(FakeSource(ParseResult(sessions_for(2027, 4, "e2027"))), db)
    assert recovered.status == "success" and recovered.stats.changed == 0
    assert count(db) == 14 and count(db, status="cancelled") == 0


async def test_genuine_upstream_failure_preserves_data_and_recovers(db, series):
    await run(FakeSource(ParseResult(sessions_for(2026, 10))), db)
    failed = await run(FakeSource(fetch_error=SourceHttpError("GET https://example.org failed: 503", status_code=503)), db)
    assert failed.status == "failed" and "503" in failed.error
    row = latest_run(db)
    assert row.status == "failed" and "503" in row.error
    assert count(db) == 10 and count(db, status="cancelled") == 0

    recovered = await run(FakeSource(ParseResult(sessions_for(2026, 10))), db)
    assert recovered.status == "success" and recovered.stats.changed == 0
    assert count(db) == 10 and count(db, status="cancelled") == 0


def test_cli_awaiting_publication_is_reported_without_failure(monkeypatch, capsys):
    from app.sources import sync as sync_mod

    awaiting = AwaitingPublication("e1", "timetable shell is empty", event="e1", season_year=2027)

    async def fake_run_sync(*args, **kwargs):
        return [
            sync_mod.SyncResult("gt_world_challenge", "awaiting_publication", awaiting=[awaiting]),
            sync_mod.SyncResult(
                "fia_wec", "partial", stats=type("S", (), {"seen": 2, "inserted": 0, "updated": 0, "cancelled": 0})(),
                issues=["e2: malformed page"], awaiting=[awaiting],
            ),
        ]

    monkeypatch.setattr(sync_mod, "run_sync", fake_run_sync)
    assert sync_mod.main(["all"]) == 0
    captured = capsys.readouterr()
    assert "AWAITING gt_world_challenge" in captured.out
    assert "awaiting publication: e1: timetable shell is empty" in captured.out
    assert "PARTIAL  fia_wec" in captured.out and "! e2: malformed page" in captured.out
