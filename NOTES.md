# Implementation Notes

## Technology Choices

I chose Python and Flask because of my familiarity with Python and the
relatively lightweight requirements of the application.

The application uses in-memory storage rather than a database to minimize
setup requirements and prioritize synchronization correctness,
maintainability, and testing.

All synchronization runs must occur within the same running application
process. Restarting the application resets its state.

## Architecture

The application separates responsibilities into the following components:

- **Lakeside client:** Fetches and decodes raw JSON snapshots.
- **Normalizer:** Translates Lakeside-specific data into domain models and
  handles malformed records.
- **Sync service:** Orchestrates synchronization and evaluates workflow
  eligibility.
- **RentLive client:** Stores units and residents, maintains workflow state,
  and executes move-in and move-out operations.
- **Change log:** Stores and retrieves historical synchronization events.
- **Flask:** Provides the web interface and JSON API.

The Lakeside and RentLive clients implement abstract interfaces.
Python exceptions are used in place of the error tuples defined in the
original Elixir contracts.

## Domain Model

Python dataclasses represent properties, units, leases, residents,
resident workflow state, synchronization runs, workflow decisions, and
change-log entries.

Enumerations represent unit statuses, lease statuses, customer types,
and change event types.

The following composite identifiers are used:

| Entity | Identifier |
| --- | --- |
| Unit | Property ID, unit ID |
| Resident | Property ID, unit ID, resident ID |
| Lease | Property ID, lease ID |
| Lease membership | Property ID, lease ID, resident ID |
| Workflow decision | Property ID, unit ID, resident ID, action |

Composite dictionary keys simplify lookups, enforce identity uniqueness,
and isolate records belonging to different properties.

Resident workflow state is stored separately from normalized resident
data so that subsequent PMS updates do not overwrite move-in or
move-out history.

A resident's lease membership is maintained separately from their
RentLive identity. This allows the application to represent multiple
lease associations without overwriting the original PMS information.

## UI Data Sources

The UI reads from both the in-memory RentLive implementation and
application-owned storage through Flask JSON APIs.

RentLive stores:

- Units
- Residents
- Resident workflow state

The synchronization service stores:

- Properties
- Leases
- Lease memberships
- Synchronization run history
- Workflow eligibility decisions
- Active synchronization issues

The ChangeLog component stores historical synchronization events.

Lease information is maintained separately because the RentLive contract
does not expose operations for storing or retrieving leases.

The Flask application owns a shared application state instance so that
synchronization runs and UI requests operate on the same data.

## Change Log

Each synchronization run receives a UUID. All change-log entries
generated during that run reference the same UUID.

Event timestamps represent the time the event was recorded, rather than
the snapshot generation time. Timestamps are stored in UTC and converted
to the property's timezone for display.

Change-log entries are generated only when a record or workflow state
changes, or when a new issue requiring review is encountered.

Workflow eligibility decisions are stored separately from the historical
change log. This allows staff to see why a workflow was not performed
without creating redundant historical events.

Every completed synchronization run is retained, including runs that
produce no changes.

## Input Data Discrepancies

### Missing Unit Identifier

In day1.json, lease 9017, located at index 6 of the leases array,
does not contain a valid unitId.

An invalid lease cannot safely be associated with a RentLive unit or
resident.

The normalizer excludes the invalid lease, records an issue, and
continues processing valid records.

Customers associated with rejected leases are also excluded from
normalization. No unit identifier is inferred or fabricated.

This prevents an individual malformed lease from causing the entire
snapshot to fail or triggering an incorrect access workflow.

### Duplicate Unit Records

In day1.json, unit 103, with remote ID 5003, appears twice with identical
attributes.

Without deduplication, both records can generate unit-created events
before the batch upsert executes, despite RentLive ultimately storing
only one unit.

Identical unit records are treated as a single logical record.
Conflicting records with the same unit identity should be excluded
and flagged for review rather than resolved arbitrarily.

This also prevents inflated unit upsert counts and redundant
change-log entries.

### Unexpected Unit Status Codes

The input includes unexpected unit status values, including lowercase
codes, empty strings, null values, and unrecognized codes.

The mapping is case-sensitive, and unrecognized values map to Down,
consistent with the exercise's specified mapping.

The original Lakeside status code is retained for display and auditing.

### Duplicate and Conflicting Lease Records

Multiple records may refer to the same lease identifier.

Identical lease records are deduplicated. Conflicting records with the
same lease identifier are flagged and excluded from normalization.

Lease conflicts are resolved before normalizing both leases and their
customers. This ensures that resident associations are derived from
the same accepted lease records.

Arbitrarily accepting one conflicting lease could produce incorrect
resident associations, incorrect workflow decisions, or repeated
lease-change events.

### Duplicate and Conflicting Resident Records

RentLive identifies a resident by property, unit, and resident ID,
rather than lease ID.

Consequently, multiple PMS records can refer to the same RentLive
resident.

Identical resident records are deduplicated. Conflicting records are
excluded from RentLive synchronization and flagged for review.

No automatic access workflow is executed for an ambiguous resident
identity.

### Duplicate and Conflicting Lease Memberships

Lease memberships are deduplicated independently of RentLive residents.

Memberships are identified by property ID, lease ID, and resident ID.

Identical memberships are deduplicated. Conflicting memberships are
flagged and excluded from updates rather than allowing one record to
overwrite another arbitrarily.

Previously stored memberships are preserved when their incoming
records conflict.

Membership removal detection uses the original normalized resident
collection rather than the deduplicated collection. This prevents a
conflicting membership from being incorrectly interpreted as removed
from a lease.

## Business Rule Interpretations and Design Decisions

### Property-Local Dates

The snapshot's generated_at timestamp is converted into the property's
IANA timezone before extracting the calendar date used for eligibility
decisions.

The system clock is not used to determine workflow eligibility. This
ensures reproducible results regardless of when or where a snapshot is
processed.

### Fourteen-Day Move-In Window

"Within the last 14 days, counting today" is interpreted as today and
the preceding 13 calendar days, inclusive.

A move-in date exactly 14 days before today is outside the permitted
window, as is any future move-in date.

The historical Past resident exclusion is a separate rule. A move-out
date exactly 14 days before today is not more than 14 days old and
therefore does not trigger exclusion.

### Effective Status

A resident's customer-level status takes precedence over the lease
status when present. Otherwise, the lease status applies.

Notice is treated as Current for workflow eligibility.

### Missing Dates

A missing move-in date prevents automatic move-in.

A missing move-out date prevents automatic move-out.

Lease interval dates are not substituted for missing resident move-in
or move-out dates because they do not necessarily represent an
individual resident's occupancy dates.

### Historical Past Residents

Residents whose effective status is Past and whose move-out date is
more than 14 days before the property's local date are excluded from
RentLive upserts and automatic workflows.

Their normalized lease memberships are retained separately for the
unit-detail view.

If an excluded resident is still marked as moved in by RentLive, the
discrepancy is flagged for manual review.

Access is not automatically revoked because the exercise explicitly
excludes these residents from synchronization, and an unexpected
historical record may indicate inaccurate PMS data.

### Missing Residents in Full Snapshots

A resident's absence from a snapshot is not considered sufficient
evidence that their access should be revoked.

An automatic move-out requires explicit satisfaction of the move-out
eligibility rules.

This avoids accidentally locking residents out because of incomplete
or inconsistent PMS data.

### Missing Leases

Previously stored leases that are absent from subsequent snapshots
are retained as historical information.

A missing lease does not independently trigger an automatic move-out.

Membership removal is evaluated for leases that are present in the
current normalized snapshot.

For production, I would distinguish historical leases from leases
currently reported by the PMS and account for incomplete membership
data before reconciling removals.

### Lease Memberships and Workflow Filtering

The collection of normalized residents used to maintain lease
memberships is intentionally separate from the collection of residents
eligible for RentLive synchronization.

A resident excluded from RentLive synchronization is not necessarily
absent from their Lakeside lease.

Using the filtered collection for membership reconciliation could
incorrectly remove otherwise valid lease associations.

The original normalized resident collection is therefore used for
membership reconciliation, subject to membership conflict resolution.

### Lease Reassignment of Moved-In Residents

The PMS may associate an existing resident with a different lease on
the same unit in a subsequent snapshot.

This could represent a legitimate lease renewal or inaccurate PMS
data. The exercise does not define how an existing moved-in resident
should be reassigned.

If the resident is currently moved in, the incoming reassignment is
flagged for review and excluded from RentLive updates and workflows.

The existing RentLive resident record and its workflow state are
preserved.

Automatically replacing the resident's lease identifier could cause
RentLive to incorrectly interpret the unit as occupied by the new
lease, potentially allowing unrelated residents to move in.

A lease reassignment is permitted when the resident is not currently
moved in, but their existing workflow history is preserved.

### Residents Associated With Multiple Units

The same person on two different units is represented by two
independent RentLive resident records.

Move-in and move-out eligibility is evaluated independently for each
unit.

The exercise does not require a resident to move out of one unit
before moving into another. No additional cross-unit restriction is
imposed.

### Multiple Eligible Leases on the Same Unit

A snapshot may contain eligible residents from two or more different
leases associated with an otherwise unoccupied unit.

Processing these residents sequentially without first detecting the
conflict would allow the first eligible lease encountered to occupy
the unit.

The result would depend on the ordering of records in the snapshot,
rather than an explicit business rule.

After processing move-outs and before executing move-ins, the sync
service identifies eligible move-in candidates and groups their
lease identifiers by unit.

If more than one distinct lease has eligible move-in candidates on
the same unit, the unit is flagged and all competing move-ins are
deferred.

Multiple eligible residents belonging to the same lease are not
considered a conflict.

### Leases Referencing Nonexistent Units

Lease 9015 references unit 5099, which is not present in the
property's units collection.

After normalizing units and leases, the normalizer validates
that each lease references an accepted unit.

Leases referencing unknown or rejected units are flagged and
excluded, along with their associated residents. This prevents
automatic move-ins from being triggered for nonexistent units.

### Workflow Ordering

Move-outs are processed before move-ins.

This allows an eligible departing resident to release occupancy before
an incoming resident from another lease is evaluated during the same
synchronization run.

Occupancy is retrieved from RentLive during move-in evaluation so that
decisions reflect actual workflow state rather than inferred PMS
occupancy.

### Workflow Responsibility

Move-in and move-out eligibility rules are evaluated by the
synchronization service.

The RentLive client executes the requested workflows and maintains
resident workflow state.

This separates business policy from the implementation details of
the external service.

### Redundant Workflow Requests

Redundant move-in and move-out requests are treated as no-ops by the
in-memory RentLive client.

The synchronization service also checks resident workflow state
before invoking these operations.

The ever_moved_out flag is preserved across subsequent upserts,
preventing residents who have previously moved out of a unit from
being automatically moved in again.

### Eligibility Decisions

An unsuccessful eligibility check is an expected business outcome
rather than an exception.

The synchronization service records the reason a workflow was not
performed.

Operational failures, such as attempting to modify a nonexistent
RentLive resident, are represented using exceptions.

### Residents Excluded From Synchronization

Lease members who have not been upserted into RentLive may still
appear in unit-detail views.

The UI distinguishes these lease members from synchronized RentLive
residents and avoids providing resident-detail links for records
that do not exist in RentLive.

### Repeated Flags

Unresolved issues are tracked independently for each property.

An issue that remains present across repeated synchronization runs
does not generate additional historical change-log entries.

If the issue disappears and subsequently reappears, a new flagged
event can be recorded.

Where a flag can be associated with a particular unit or resident,
its identifiers are included in the change-log entry.

Issues without a reliable unit or resident association remain
property-level events.

### Snapshot Validation

Snapshot-level validation occurs before modifying RentLive state.

Invalid property identifiers, timestamps, timezones, and inconsistent
property associations are treated as fatal validation errors.

Recoverable record-level normalization errors are collected separately
so valid records can continue to be processed.

### Synchronization Statistics

Unit and resident upsert counts represent the number of accepted
records submitted for upsert, including records whose values did not
change.

This preserves the original RentLive contract, which does not return
an upsert count.

Skipped records represent residents excluded by synchronization
filters.

Flagged counts represent detected issues requiring review. Multiple
issues may refer to the same underlying record.

Routine unsuccessful workflow eligibility checks are not counted as
skipped records because the resident may still have been successfully
synchronized.

## Production Considerations

To support approximately 5,000 properties, I would introduce the
following improvements.

### Persistent Storage

Replace application-owned in-memory storage with PostgreSQL.

Use composite primary keys, unique constraints, foreign keys, and
indexes to enforce data integrity and support efficient queries.

Persist synchronization history, change logs, workflow decisions,
and reconciliation metadata.

### External Service Integration

Replace the file-based Lakeside client with an HTTP client and
introduce a RentLive client that communicates with the actual
RentLive service.

Introduce a dedicated read model or repository abstraction for data
required by the UI and change-detection logic that is not exposed
by the original RentLive contract.

### Concurrency

Allow different properties to synchronize concurrently while
preventing overlapping synchronization runs for the same property.

Use property-level locking or partitioned background jobs to
prevent race conditions involving resident state and unit occupancy.

### Background Processing

Execute synchronization through a durable background job system.

Support scheduled execution, retries, exponential backoff, failure
reporting, and recovery from partially completed runs.

### Workflow Idempotency and Reliability

Introduce durable idempotency keys for external workflow operations.

Account for situations where an external workflow succeeds but its
response is lost.

Implement reconciliation mechanisms to recover from partially
completed or inconsistent state.

Ensure audit events accurately reflect successful operations rather
than recording changes before external operations succeed.

### Snapshot Ordering

Track the most recently processed snapshot for each property.

Detect and reject stale or out-of-order snapshots to prevent
historical data from overwriting more recent information.

### Structured Validation Issues

Replace string-based issue reporting with a structured issue model
containing:

- Issue type
- Property identifier
- Optional unit identifier
- Optional resident identifier
- Optional lease identifier
- Human-readable description

This would eliminate the need to extract identifiers from issue
descriptions when generating change-log entries.

Stable issue identities would also improve deduplication, filtering,
and reporting.

### Manual Review and Reconciliation

Introduce a review queue for ambiguous PMS records, conflicting
leases, unexpected lease reassignments, and historical residents
who still have access.

Allow authorized property staff to resolve discrepancies explicitly
rather than silently choosing between conflicting records.

Distinguish between missing records and records rejected during
normalization to prevent inaccurate membership-removal events.

### Observability

Introduce structured logging, metrics, distributed tracing, and
alerting.

Useful metrics include:

- Synchronization duration
- Synchronization success and failure rates
- Units and residents processed
- Move-ins and move-outs
- Flagged records
- External service errors
- Workflow execution failures
- Age of unresolved issues

### Security

Introduce authentication, authorization, and property-level access
isolation for the staff interface.

Protect resident contact information and avoid unnecessarily
including personal information in application logs.

### Scalability

Introduce indexed queries, pagination, batched external API requests,
and appropriate data retention policies.

Avoid repeatedly scanning all stored residents when evaluating unit
occupancy.

## Time Constraints and Future Work

The implementation prioritizes synchronization correctness,
conservative workflow decisions, separation of responsibilities,
idempotency, and automated testing over frontend styling and
production infrastructure.

The following improvements are outside the scope of the current
implementation:

- Persistent database storage
- Production deployment infrastructure
- Distributed background job execution
- Comprehensive external service failure recovery
- Durable workflow idempotency keys
- Manual conflict resolution through the UI
- Structured validation issue models
- Fully enforced snapshot ordering
- Comprehensive browser-based testing
- More detailed tracking of individual record exclusion reasons
- Reconciliation of incomplete or partially rejected lease rosters

Given the potential consequences of incorrect access changes,
ambiguous records are handled conservatively rather than allowing
the synchronization service to make assumptions about a resident's
right to occupy a unit.