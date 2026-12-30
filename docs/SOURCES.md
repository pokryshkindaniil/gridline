# Sources and provenance

GRIDLINE uses official championship or organizer sources. Each stored schedule or entry record carries its source name and URL where available. The UI exposes verification time and source health rather than hiding stale data.

## Source outcomes

Every schedule and entry-list parse reports a shared outcome (`SourceOutcome`):

| Outcome | Meaning | Stored data |
| --- | --- | --- |
| `success` | Official data was fetched and parsed (or an entry-list run had genuinely nothing to do because all events were settled). | Applied normally. |
| `partial` | Some events/sessions/entries were ingested, while others had a genuine issue or await publication. | Only parsed events are touched; quarantined/awaiting events keep existing rows and IDs. |
| `awaiting_publication` | A valid official page provides source-specific evidence that data is not published yet. Not a failure. | No rows written; existing rows/IDs preserved; no cancellations. |
| `failed` | Genuine upstream, parser, or unexpected-empty failure. | No rows written; existing rows/IDs preserved. |

`SourceRun.status` records `awaiting_publication` (migration 0010 widens the column). The sync CLI prints `AWAITING ...` and exits 0 for awaiting runs; partial runs exit 0 with issue/awaiting details; failed runs exit 1 and include the parser issue summary in `SourceRun.error` and `SourceRun.issues`. `/api/sources/health` reports fresh awaiting runs as `awaiting_publication` (not stale/failing); an awaiting run older than `SOURCE_HEALTHY_MAX_AGE_MINUTES` becomes `stale`; a latest genuine failure still wins.

### Evidence required for awaiting publication

An adapter must only emit `AwaitingPublication(scope, reason, event, season_year)` from concrete evidence on a valid upstream page. An arbitrary empty response, HTTP 404, parser exception or markup failure is never enough on its own.

| Source | Awaiting evidence | Still a failure / issue |
| --- | --- | --- |
| Formula 1 schedule | Currently parses the published 2027 race pages; no schedule awaiting path. | Missing/invalid JSON-LD, timezone/offset disagreement, page fetch errors. |
| Formula 1 roster | Official driver standings table has the expected `Pos. / Driver / Nationality / Team` header and no driver rows (zero rows or the official `No results available` placeholder). | Standings 404/503, missing table, unexpected columns, or rows with enough cells but no parseable driver link/name. Fetching stops after teams + standings while awaiting, so prior-year team/driver/race pages are not imported into the new season. |
| FIA WEC schedule | A valid race page (SportsEvent JSON-LD parsed) whose linked official calendar endpoint (`/en/race/calendar/<id>`) returns HTTP 404. Race HTML is preserved; the ICS failure is stored separately in `RawSchedule.fetch_errors`. | Missing calendar link, non-404 calendar error, malformed/empty ICS, invalid race page, race page fetch error. |
| FIA WEC entries | Valid Grid page for the selected season whose race selector contains only the empty `SEASON` placeholder option (no race grids published). | Missing component/props/season/selector, zero options, unreadable options, race grid/car/driver fetch errors. |
| GTWC schedule | Valid event page (SportsEvent JSON-LD, mapped country) with a `.timetable` section present but empty (no `.timetable__container` and no table inside). | Missing `.timetable`, table without the expected container, unknown country, malformed JSON-LD/times, event-page HTTP errors. |
| GTWC entries | Official entry-list index rows that say `Not available` (no link). Rows are mapped to calendar events by circuit; unmatched rows produce a season-level scope. Test Days rows are ignored, and an unavailable row for an event whose list is already published is not reported. All unavailable -> awaiting; mixed -> partial. | Index/calendar missing or markup changed, published list fetch/parse errors, unknown entry-list slug. |
| IMSA | Fixture-only; no live awaiting state. | N/A. |

### Safety and reconciliation

- Unpublished/awaiting events are never treated as empty events: existing sessions, entries, stable identifiers and calendar UIDs are preserved; no rows are deleted or cancelled.
- `apply_parsed_sessions` only touches events present in the parsed result; a partial parse leaves missing/awaiting events untouched. `apply_parsed_entries` only applies parsed events/teams.
- The schedule shrink guard compares per season against stored sessions and excludes stored sessions belonging to events reported as awaiting, so mixed publication states do not trip false safety failures.
- Entry-list shrink guards and fixture/live provenance rules remain per event/season.
- Repeated syncs while awaiting are idempotent. When the source publishes, the next sync updates/inserts in place with the same identifiers.

### Season rollover (2026 -> 2027)

- A new season's parsed sessions are checked against stored sessions for that season, not the previous season's count. Existing prior-season rows are never deleted or cancelled during rollover.
- Mixed years in one parse are handled per event/season; existing prior-season rows are left as stored.
- The 2027 pre-season states are explicit: GTWC 2027 event pages have empty timetable shells (awaiting), WEC 2027 race pages link calendar endpoints returning 404 (awaiting), F1 2027 schedules parse while the 2027 standings table is empty (awaiting roster), and GTWC/WEC 2027 entry lists are unpublished (awaiting).
- See [Deployment](DEPLOYMENT.md) for the production rollover runbook and verification steps.

## Formula 1

The Formula 1 adapter reads the season index and individual race pages from formula1.com. Session times come from `SportsEvent` JSON-LD; embedded page data supplies the IANA timezone and offset used for validation. The season roster also comes from formula1.com.

Likely failures include markup changes, unavailable race pages, and previously unseen timezone aliases. Affected events are quarantined instead of replacing valid data. Live address aliases (for example `Great Britain`, `Portugal`, `Türkiye`, `Abu Dhabi`, `Las Vegas`, `Miami`) are mapped to ISO country codes; the 2027 pre-season roster reports the empty standings table as awaiting publication rather than importing prior-year team pages.

## FIA WEC

The WEC adapter follows season and race pages to official calendar files. ICS UIDs provide stable session identity. Local times use the published `TZID`; UTC-only files use a maintained circuit timezone map.

The official ICS file is authoritative when page timestamps disagree. Missing calendar links, invalid calendar data, and unknown circuit timezones quarantine the event. A valid race page whose linked calendar endpoint returns HTTP 404 is reported as awaiting publication, with the race HTML preserved and the calendar failure kept separate.

Entry lists come from the official event pages. A valid Grid page for a season with no published race options reports awaiting publication; older settled events with live entry data are not fetched on every cycle.

## GT World Challenge Europe

The GTWC Europe adapter reads official SRO calendar and event timetable pages. It compares local and GMT columns and maps venue countries to IANA timezones. Entry lists also come from official SRO pages.

Markup changes and unmapped countries fail loudly. Hungary (`HU` / `Europe/Budapest`) is mapped for 2027, and comma-prefixed venue strings such as `, Germany` keep the circuit name empty instead of fabricating one. Valid event pages with an empty `.timetable` shell report awaiting publication. Entry-list index rows marked `Not available` report awaiting publication (or partial availability when other lists are published). Test and prologue events remain classified as test sessions.

## IMSA

IMSA remains fixture-only and is not visible in the public product. The available official pages and PDFs are not a dependable or clearly permitted automated source: access varies behind a managed challenge, and the applicable terms restrict automated collection and redistribution.

The adapter, fixtures, tests, and data model remain in the repository for future work. Public support requires written permission or a suitable official feed. Development fixtures are labeled as synthetic data and cannot be loaded in production mode.

## Fixtures

F1, WEC, and GTWC fixtures are trimmed captures of official pages. Fixture mode is intended for deterministic tests and local development. Source labels distinguish fixtures from live data throughout the application.

Refresh scripts live under `packages/sources/scripts` and `scripts/`. Review captured data before committing it, and do not include credentials or personal data.

## Adding a source

A new public source should provide:

- stable event and session identifiers
- explicit timezone information or a maintainable circuit mapping
- clear permission for automated use and redistribution
- parser fixtures and failure-mode tests, including mixed publication states and season rollover
- explicit awaiting-publication evidence when a valid official page exists but data is not published yet (never inferred from arbitrary empty responses, 404s or parser failures)
- provenance labels and health reporting

Adapters should remain pure: fetching and parsing belong in `packages/sources`; database writes belong in `apps/api`.
