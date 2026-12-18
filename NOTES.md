# Implementation Notes

## Technology Choices

I chose Python and Flask because of my familiarity with the stack and the
relatively lightweight requirements of the exercise. The implementation uses
in-memory storage to minimize setup requirements and prioritize correctness,
maintainability, and testing over production infrastructure and UI styling.

All synchronization runs must use the same running application process.
Restarting the application clears its state. Snapshots should be processed in
order (day 1, day 2, day 3); repeating the same snapshot sequentially is safe.

## Architecture

`SyncService` coordinates the synchronization rather than implementing every
part of it. Responsibilities are separated as follows:

| Component | Responsibility |
| --- | --- |
| `LakesideClient` / `LakesideFileClient` | Fetch and decode raw JSON snapshots. |
| `normalizer.py` | Translate PMS records into domain models; report and isolate recoverable data issues. |
| `validation.py` | Validate snapshot-level integrity and derive the property-local date. |
| `SyncService` | Orchestrate the sync and own property records and completed run history. |
| `RentLiveSync` | Resolve resident conflicts, apply synchronization filters, compare records, and upsert units and residents. |
| `LeaseStore` | Maintain application-owned leases and lease memberships, reconcile membership changes, and record lease events. |
| `WorkflowService` | Evaluate candidates, detect competing leases, execute eligible workflows, and retain the latest eligibility decisions. |
| `ChangeRecorder` | Construct change events and track active issues for deduplication. |
| `ChangeLog` | Store and retrieve historical change events. |
| `InMemoryClient` | Implement RentLive operations and store units, residents, and workflow state. |
| Flask / JavaScript | Serve a versioned JSON API and render the staff UI. |

The Lakeside and RentLive contracts are represented by abstract classes.
Python exceptions represent operational failures instead of the original
Elixir error tuples. The file client only fetches and decodes JSON; it does
not normalize records or apply business rules.

Services receive their dependencies through constructor injection. The pure
`can_move_in` and `can_move_out` functions can be tested without constructing
clients. This separation makes it easier to change a single rule or replace a
storage or transport implementation.

The required `RentLiveClient` contract remains unchanged. An application-defined
`RentLiveReader` interface exposes additional unit and resident reads needed by
the UI and change tracking. The in-memory client implements both interfaces
using the same underlying state. Some services still depend on the concrete
in-memory client; completing the abstraction would be a useful follow-up. A
real RentLive integration would require supported read endpoints or a separate
application-owned read model; these additional methods are not assumed to exist
in the supplied external contract.

## Domain Model

Python dataclasses represent properties, units, leases, residents,
resident workflow state, normalized snapshots, sync runs, workflow decisions,
and change log entries. Enumerations represent unit statuses, lease statuses,
customer types, and change event types. Remote IDs are normalized to strings;
calendar dates and timestamps are represented by Python date/datetime objects.

| Entity | Identity |
| --- | --- |
| Property | Property ID |
| Unit | Property ID, unit ID |
| RentLive resident / resident state | Property ID, unit ID, resident ID |
| Lease | Property ID, lease ID |
| Lease membership | Property ID, lease ID, resident ID |
| Workflow decision | Property ID, unit ID, resident ID, action |
| Sync run | Generated UUID |

Composite dictionary keys simplify lookups, prevent duplicate identities, and
isolate records belonging to different properties. Lease membership is a
separate relationship from RentLive resident identity: a change in lease does
not create a new RentLive resident on the same unit. A person on two different
units is represented by two independent RentLive residents.

Workflow state is separate from PMS resident data, so ordinary upserts do not
reset `moved_in` or `ever_moved_out`. Both flags are needed to distinguish a
resident who has never moved in from one who has previously moved out.

## Synchronization Sequence

1. Fetch, normalize, and validate the snapshot before modifying RentLive.
2. Store property metadata and upsert accepted units.
3. Deduplicate residents, exclude historical Past residents, and filter unsafe
   lease reassignments; then upsert the accepted residents.
4. Reconcile application-owned leases and memberships from the normalized
   snapshot (not the filtered RentLive resident collection).
5. Process eligible move-outs.
6. Detect competing eligible leases on each unit, then process move-ins.
7. Record newly active flags and store the completed run summary.

Move-outs precede move-ins so that a legitimate lease transition can complete
within a single run. Move-in decisions consult current RentLive occupancy,
not inferred occupancy based on the PMS unit status or lease alone.

## UI Data Sources and Change Log

The UI reads from both the RentLive fake and application-owned data over the
Flask JSON API (`/v1/...`). One shared application state serves the run buttons,
unit and resident pages, and property change feed. `SyncService` owns properties
and completed runs; `LeaseStore` owns leases and memberships; `WorkflowService`
owns current eligibility decisions; `ChangeRecorder` owns active issues; and
`ChangeLog` holds historical events. Leases are application-owned because the
RentLive contract provides no lease storage or retrieval operations.

Each run receives a UUID. Change events reference that run, contain the time the
event was recorded in UTC, and are shown newest first in the property's timezone.
Workflow eligibility uses snapshot time rather than the audit timestamp.

Change log entries are emitted only when records or workflow state change or a
new issue becomes active. Unit and resident changes are compared against their
previous values; creation events capture their details at recording time instead
of retrieving current values when displayed. Pending unit and resident events
are collected before an upsert and appended only after the upsert returns
success. Move-in/out events are recorded after the corresponding workflow call
succeeds. Lease and membership events reflect application-owned record changes.

Current workflow decisions are maintained separately from historical events, so
routine unsuccessful eligibility checks do not generate duplicate timeline
entries. Active issue strings are deduplicated per property across runs; if an
issue disappears and later reappears, a new flagged event may be recorded.
Where reliable unit/resident identifiers can be extracted from an issue, they
are included in the event; otherwise the event remains property-level.

The unit-detail UI compares each incoming lease member with the stored RentLive
resident. It distinguishes missing residents, differing lease associations, and
differing versions of resident data without incorrectly assuming every excluded
resident is historical. An unsynchronized membership is still visible in the
lease roster, even when it does not link to a matching RentLive resident.

Every successful completed run is retained, including no-op runs. A failed run
is currently reported as an error rather than persisted as a run summary (see
Known Limitations).

## Data Discrepancies and Policy Decisions

The following decisions are intentionally conservative because incorrect access
changes could lock a resident out of their home or grant access incorrectly.

### Normalization and Identity

- **Missing unit ID:** Day 1 lease 9017 (index 6) has no valid `unitId`.
  The lease and its customers are excluded and an issue is reported. No unit
  identifier is fabricated.

- **Unknown or rejected unit:** Lease 9015 references unit 5099, which is not in
  the accepted units collection. The lease and its customers are excluded and
  flagged. A rejected unit cannot be used as a target for automatic access.

- **Duplicate units:** Day 1 unit 103 (ID 5003) appears twice with identical
  attributes. Identical records are collapsed; conflicting records with the
  same ID are excluded and flagged rather than chosen arbitrarily.

- **Duplicate leases:** Identical lease records are collapsed. Conflicting
  leases with the same ID are flagged and rejected before customer normalization
  so residents are derived from the same accepted leases.

- **Duplicate residents:** Identical normalized records sharing a RentLive
  identity are collapsed. Conflicting records are flagged and omitted from
  RentLive updates and workflows.

- **Duplicate memberships:** Memberships are resolved independently using
  property, lease, and resident IDs. Conflicting memberships are not updated;
  previously stored memberships are preserved. Removal checks use the original
  normalized collection, so a conflicting record is not mistaken for a removal.

- **Unexpected status codes:** Unit status mapping is case-sensitive; lowercase,
  missing, empty, and unknown codes map to `Down` unless explicitly mapped by
  the specification. The original Lakeside code is preserved for display.

- **Missing metadata:** Empty/missing building and floorplan names are retained
  as empty strings. They do not affect identity or access eligibility; the
  unit is still synchronized and is not flagged solely for missing metadata.

- **Fatal versus recoverable validation:** Invalid snapshot-level identity,
  timestamp, timezone, or inconsistent property associations cause validation
  to fail before RentLive changes are made. Recoverable malformed individual
  records are flagged and excluded while other records continue.

### Dates and Statuses

- **Property-local date:** Convert the UTC `generated_at` timestamp to the
  property's IANA timezone before extracting the calendar date. The system
  clock is not used for workflow eligibility, making runs reproducible.

- **Move-in window:** Today and the preceding 13 calendar days are included.
  A move-in date exactly 14 days before today or after today is ineligible.

- **Historical Past threshold:** A Past resident is excluded only when their
  move-out date is strictly more than 14 days old. Exactly 14 days ago remains
  eligible for synchronization, subject to the other rules.

- **Effective status:** Customer-level status takes precedence when present;
  otherwise the lease status applies. Notice is treated as Current.

- **Missing occupancy dates:** Missing move-in dates prevent move-in; missing
  move-out dates prevent move-out. Lease interval dates are not substituted for
  personal occupancy dates.

### Access and Lease Reconciliation

- **Lease signers:** Only Primary and Co-Applicant customers may be moved in.
  Guarantors and occupants may be synchronized as records but do not receive
  automatic move-ins.

- **Historical Past residents:** Exclude them from RentLive upserts and automatic
  workflows, but retain normalized lease memberships for the UI. If an excluded
  resident still has active access, flag this discrepancy rather than revoke
  access automatically.

- **Missing residents in full snapshots:** Absence alone is not evidence of a
  move-out. Existing access is preserved unless explicit move-out rules are met.

- **Missing leases:** Retain previously stored leases absent from a later
  snapshot as historical data. Missing leases do not trigger automatic move-outs.
  Membership removals are evaluated only for leases present in the accepted
  normalized snapshot. For example, Day 3 contains no leases; the application
  does not interpret this as a mass move-out.

- **Memberships versus RentLive filtering:** Membership reconciliation uses the
  unfiltered normalized collection because exclusion from RentLive does not
  mean an individual has left a Lakeside lease.

- **Lease reassignments:** If an existing moved-in resident appears under a
  different lease on the same unit, flag the discrepancy and preserve the
  existing RentLive record and workflow state. It could be a renewal or an
  erroneous lease ID. A reassignment is allowed if not currently moved in, but
  `ever_moved_out` remains unchanged.

- **Multiple units:** The same person may have independent resident state on
  multiple units. The specification does not require moving out of one unit
  before moving into another, so no additional cross-unit rule is imposed.

- **Competing leases:** After move-outs, group eligible move-in candidates by
  unit and lease. If candidates from multiple distinct leases are eligible
  on the same unit, flag the unit and defer all competing move-ins rather
  than allowing snapshot ordering to decide who gets access. Roommates on the
  same lease may move in together.

- **Redundant workflows:** `WorkflowService` checks current state before calling
  a workflow; the fake also treats redundant move-in/out requests as no-ops.
  A resident who has previously moved out of a unit is never automatically
  moved into that unit again, even if their lease changes.

- **Eligibility versus errors:** An ordinary failed eligibility check is a
  business outcome with a reason, not an exception. Operational failures such
  as a missing RentLive resident are represented by exceptions.

## Synchronization Statistics and Verification

Upsert counts represent the number of accepted records submitted for upsert,
including unchanged records. The supplied RentLive methods do not return
counts. Skipped counts represent normalized resident records removed during
resident preparation, including duplicates/conflicts and filtering. Flagged
counts represent detected issues, not necessarily unique affected records.
Routine workflow ineligibility does not count as a skipped upsert.

Run the automated tests from the repository root:

```bash
python -m pytest
```

At the latest review, commit `b574670`, all 129 tests passed. A separate
verification using Flask's test client processed the three supplied snapshots
in order, executing each twice within one application instance:

| Snapshot | Units upserted | Residents upserted | Move-ins | Move-outs | New change log entries |
| --- | ---: | ---: | ---: | ---: | ---: |
| Day 1 | 16 | 17 | 8 | 0 | 78 |
| Day 1 repeated | 16 | 17 | 0 | 0 | 0 |
| Day 2 | 16 | 16 | 4 | 3 | 52 |
| Day 2 repeated | 16 | 16 | 0 | 0 | 0 |
| Day 3 | 16 | 0 | 0 | 0 | 0 |
| Day 3 repeated | 16 | 0 | 0 | 0 | 0 |

All six sync requests and 60 GET requests passed that verification. A
simulated failed unit upsert produced zero creation events, and retrying it
successfully produced exactly 16 unit creation events. Service modules also
import independently. Browser-level UI testing is not comprehensive; the
backend endpoints and JavaScript syntax have been checked.

## Known Limitations and Work Deferred Due to Time

The following issues remain in the current implementation. The standard
sequential snapshot sequence works, but the guarantees do not extend to every
failure or concurrency scenario.

### Overlapping Runs (High Priority)

Shared mutable state is not protected by synchronization locking. A controlled
test of two simultaneous Day 1 requests stored 16 unique units but recorded
32 unit creation events. A concurrent workflow check and execution could also
race.

For this exercise, run one snapshot at a time. I would add a nonblocking run
lock, return HTTP 409 for an overlapping request, and disable all run buttons
during a sync.

### Failed and Partially Completed Run History (Medium Priority)

A run summary is currently recorded only on successful completion. When an
operational error occurs after earlier operations succeed, their effects
and log entries remain, but the run ID is absent from run history.

A simulated failure on the second move-in confirmed this (one successful
move-in and a missing run summary).

I would persist every attempted run with a success/failure status and failure
reason, explicitly represent unknown counts for interrupted operations, and
support reconciliation on retry. A failed run must not be assumed to have
rolled back its earlier changes.

### Non-JSON HTTP Errors (Medium Priority)

The frontend assumes every response contains JSON. An HTML error from Flask
or a proxy can mask the HTTP problem with a JSON parsing exception.

I would validate the response content type and report its HTTP status before
attempting to decode JSON.

### Additional Deferred Work

- Persistent storage
- Durable background jobs and workflow idempotency keys
- Comprehensive external-service failure recovery
- Enforcement of snapshot ordering
- Structured validation issues
- Exact per-record exclusion reasons
- A staff review queue
- Historical versus active lease distinction
- Reconciliation of incomplete or partially rejected membership rosters
- Comprehensive browser-based testing
- Completion of the RentLive dependency abstraction

Buffering change events until a successful upsert avoids reporting a failed
batch as successful, but it is not a distributed transaction. A real external
service could partially apply a batch or succeed before its response is lost;
those cases require reconciliation. The current fake has synchronous in-memory
operations and does not model all external failure modes.

## Production Considerations for 5,000 Properties

### Persistence and Integrity

Use PostgreSQL for application-owned state, run history, workflow decisions,
flags, and append-only change data. Enforce composite identities with unique
constraints, foreign keys, and indexes.

Use efficient indexed occupancy reads rather than scanning all residents.

### External Integration

Replace the file client with an HTTP client and implement the real RentLive
contract.

Complete the read abstraction or maintain a durable local projection of
acknowledged records. Batch API calls subject to service limits.

### Scheduling and Concurrency

Schedule nightly jobs through a durable queue, partition work by property,
and apply per-property locks or equivalent serialization.

Different properties can run concurrently; snapshots for one property must
not overlap.

Persist the latest accepted snapshot timestamp and reject stale or
out-of-order snapshots while allowing safe retries.

### Retries and Recovery

Use bounded exponential backoff, durable checkpoints, stable workflow
idempotency keys, and retries/reconciliation against actual RentLive state.

Persist failure details and link every event to an existing run. Handle
ambiguous outcomes where a remote command succeeds but its response is lost.

Coordinate local writes and events transactionally where possible, and use
an outbox/reconciliation strategy for external calls.

### Review and Structured Issues

Use stable, typed issues containing property, unit, resident, and lease
identifiers and descriptions instead of parsing strings with regular
expressions.

Provide a manual review queue for ambiguous records, lease conflicts, and
historical residents who retain access.

Distinguish records absent from a snapshot from records rejected due to bad
data before reconciling lease membership removals.

### Security

Authenticate staff, apply authorization and property-level isolation, protect
resident contact information, limit sensitive log data, and implement
retention policies for records and audit history.

### Observability and Scale

Add structured logs, metrics, traces, and alerts for job duration,
success/failure rates, processing counts, workflow failures, external service
errors, and unresolved flags.

Use pagination, indexing, capacity limits, monitoring, and retention policies
to accommodate the full property portfolio.

The priority throughout is to keep access decisions conservative and the
synchronization logic understandable and testable, rather than guessing when
PMS data is ambiguous.