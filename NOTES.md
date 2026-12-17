# Implementation Notes

## Technology Choices

I chose Python and Flask because of my familiarity with Python
and the relatively lightweight requirements of the application.

The application uses in-memory storage rather than a database
to minimize setup requirements and prioritize synchronization
correctness, maintainability, and testing.

All synchronization runs must occur within the same running
application process. Restarting the application resets its state.

## Architecture

The application separates responsibilities into the following
components:

- Lakeside client: Fetches and decodes raw JSON snapshots.
- Normalizer: Translates Lakeside-specific data into domain
  models and handles malformed records.
- Sync service: Orchestrates synchronization and evaluates
  move-in and move-out eligibility.
- RentLive client: Stores units and residents, maintains
  workflow state, and executes move-in and move-out operations.
- Change log: Stores and retrieves historical synchronization
  events.
- Flask: Provides the application interface and exposes
  synchronization results.

The Lakeside and RentLive clients implement abstract interfaces,
allowing their implementations to be replaced without changing
the core synchronization logic.

Python exceptions are used in place of the error tuples defined
in the original Elixir contracts.

## Domain Model

The normalized domain model uses Python dataclasses to represent
properties, units, leases, residents, and synchronization
metadata.

Enumerations represent unit statuses, lease statuses, customer
types, and change event types.

Units are identified by:

    (property_id, unit_remote_id)

Residents are identified by:

    (property_id, unit_remote_id, resident_remote_id)

Composite dictionary keys were chosen to enforce identity
uniqueness and simplify upsert and lookup operations.

The same person on two different units is represented by two
independent RentLive resident records.

Resident workflow state is stored separately from normalized
resident data. This prevents subsequent PMS updates from
overwriting existing move-in or move-out history.

Lease membership is maintained separately from RentLive
resident identity so that multiple lease associations can be
represented without losing information.

## UI Data Sources

The application uses both the in-memory RentLive implementation
and application-owned storage to support the UI.

The frontend is server-rendered HTML with a small JavaScript layer
that calls Flask JSON APIs. This keeps the UI lightweight and lets
the browser use the same server-side state without a separate
frontend build or API service.

RentLive stores:

- Units
- Residents
- Resident workflow state

The synchronization service stores:

- Leases
- Lease memberships
- Synchronization run history
- Workflow eligibility decisions and rejection reasons

The separate ChangeLog component stores historical events.

Lease and membership data is maintained by the synchronization
service because the provided RentLive contract does not expose
operations for storing or retrieving leases.

The Flask application owns one shared `ApplicationState` instance.
It contains the ChangeLog, Lakeside file client, in-memory RentLive
client, and SyncService. UI run buttons and page APIs use this same
instance, so runs performed from the UI update the units,
residents, workflow decisions, change log, and run history visible
in the pages. Restarting the Flask process resets this state.

## Change Log

Change-log entries associate an event with a property, unit,
resident where applicable, and synchronization run.

Each synchronization run is assigned a UUID. All change-log
entries generated during that run reference the same UUID.

Change-log timestamps represent the actual time the event was
recorded, rather than the snapshot generation time.

Timestamps are stored in UTC and converted to the property's
timezone for display.

The change log is intended to record actual state changes
rather than every attempted operation.

Workflow eligibility decisions are maintained separately from
historical change-log entries. This allows property staff to
determine why a resident was not moved in or out without
generating redundant historical entries.

Every synchronization run is retained in the run history,
including runs that make no changes.

## Input Data Discrepancies

### Missing Unit Identifier

During processing of day1.json, lease 9017, located at index 6
of the leases array, was found to lack a valid unitId.

A unit identifier is required to establish the association
between a lease, its residents, and the corresponding RentLive
resident identities.

Initially, this caused normalization of the entire snapshot
to fail.

Normalization was changed to handle errors at the individual
lease level. Invalid leases are excluded, their validation
issues are collected, and processing continues for valid
records.

A second issue arose because resident normalization attempted
to retrieve the rejected lease from the normalized lease
dictionary, resulting in a KeyError.

Resident normalization was subsequently updated to skip
customers associated with leases that failed normalization.

No unit identifier is inferred or fabricated, and no access
workflow is executed using the rejected lease data.

This approach prevents a malformed individual record from
blocking synchronization of an otherwise valid snapshot.

### Multiple Lease Associations

RentLive identifies residents by property, unit, and resident
remote ID, rather than by lease ID.

Consequently, conflicting lease memberships can result in
multiple PMS records referring to the same RentLive resident.

Identical duplicate records can be deduplicated. Conflicting
records should be flagged for review and excluded from
automatic workflows rather than resolved arbitrarily.

Lease membership information is retained separately to avoid
losing the original PMS associations.

### Missing Residents in Full Snapshots

A resident's absence from a snapshot is not sufficient
evidence that their access should be revoked.

Automatic move-out requires explicit satisfaction of the
move-out eligibility rules.

This avoids accidentally locking a resident out because of
incomplete or inconsistent PMS data.

### Missing Dates

A missing move-in date prevents automatic move-in.

A missing move-out date prevents automatic move-out.

Lease interval dates are not substituted for missing resident
move-in or move-out dates.

### Historical Past Residents

Residents whose effective status is Past and whose move-out
date is more than 14 days before the property's local date
are excluded before upserting residents and evaluating
workflows.

The original normalized lease membership information is
retained separately for the unit detail view.

If an excluded resident is still marked as moved in by
RentLive, the safest approach is to flag the discrepancy
for manual review rather than automatically revoke access.

## Business Rule Interpretations and Design Decisions

### Property-Local Dates

The snapshot's generated_at timestamp is converted into the
property's IANA timezone before extracting the calendar date
used for eligibility decisions.

The system clock is not used to determine move-in or move-out
eligibility.

This ensures reproducible behavior regardless of when or where
a synchronization run is executed.

### Fourteen-Day Move-In Window

"Within the last 14 days, counting today" is interpreted as
today and the preceding 13 calendar days, inclusive.

A future move-in date or a move-in date exactly 14 days before
today is outside the permitted window.

The historical Past resident exclusion is a separate rule.
A move-out date exactly 14 days before today is not more
than 14 days old and therefore does not trigger exclusion.

### Effective Status

A resident's customer-level status takes precedence over
the lease status when present.

Otherwise, the lease status applies.

Notice is normalized to Current for workflow eligibility
purposes.

### Workflow Ordering

Move-outs are processed before move-ins.

This allows an eligible departing resident to release
occupancy before an incoming resident from a different
lease is evaluated during the same synchronization run.

Occupancy is retrieved from RentLive during move-in
evaluation so that decisions reflect the current workflow
state rather than stale PMS information.

### Workflow Responsibility

Move-in and move-out eligibility rules are evaluated by the
synchronization service.

The RentLive client executes the requested workflow and
updates resident workflow state.

This separation ensures that the business rules remain
independent of the underlying RentLive implementation.

### Redundant Workflow Requests

Redundant move-in and move-out requests are treated as no-ops
by the in-memory RentLive client.

The synchronization service also checks existing workflow
state before invoking these operations.

Resident workflow history is preserved across subsequent
upserts.

### Eligibility Decisions

An unsuccessful eligibility check is considered an expected
business outcome rather than an exception.

The synchronization service records the reason a workflow
was not performed.

Operational failures, such as attempting to retrieve or
modify a nonexistent RentLive resident, are represented
using exceptions.

### Snapshot Validation

Snapshot-level validation occurs before modifying RentLive
state.

Invalid property identifiers, timestamps, timezones, or
property associations are considered fatal validation
errors.

Recoverable record-level normalization errors are collected
separately so valid records can continue to be processed.

### Synchronization Statistics

The number of units and residents upserted represents the
number of records successfully submitted for upsert, including
records whose values did not change.

This preserves the original RentLive contract, which does
not return an upsert count.

Skipped records represent records intentionally excluded
from synchronization by business rules.

Flagged records represent records requiring review because
of malformed, incomplete, or conflicting data.

Routine unsuccessful workflow eligibility checks are not
counted as skipped records because the corresponding resident
may still have been successfully synchronized.

## Production Considerations

To support approximately 5,000 properties in production,
I would introduce the following improvements.

### Persistent Storage

Replace application-owned in-memory storage with a durable
database such as PostgreSQL.

Use composite primary keys, unique constraints, foreign
keys, and indexes to enforce data integrity and support
efficient property-scoped queries.

Persist synchronization history, change logs, workflow
decisions, and reconciliation metadata.

### External Service Integration

Replace the file-based Lakeside client with an HTTP client.

Replace the in-memory RentLive implementation with a client
that communicates with the actual RentLive service.

The existing interfaces allow these implementations to
change without substantially modifying synchronization
business logic.

### Concurrency

Allow synchronization of different properties to execute
concurrently while preventing overlapping synchronization
runs for the same property.

Use property-level locking or partitioned background jobs
to prevent race conditions involving resident state and
unit occupancy.

### Background Processing

Move synchronization execution into a durable background
job system.

Support scheduled execution, retries, exponential backoff,
failure reporting, and recovery from partially completed
synchronization runs.

### Workflow Idempotency and Reliability

Introduce durable idempotency keys for workflow operations.

Account for situations in which an external workflow
succeeds but its response is lost.

Implement reconciliation mechanisms to recover from
inconsistent or partially updated state.

### Snapshot Ordering

Track the most recently processed snapshot for each property
and detect stale or out-of-order snapshots.

Prevent historical snapshots from inadvertently overwriting
newer resident information.

### Observability

Introduce structured logging, metrics, distributed tracing,
and alerting.

Useful metrics would include:

- Synchronization duration
- Synchronization success and failure rates
- Units and residents processed
- Move-ins and move-outs
- Flagged records
- External service errors
- Workflow execution failures

### Security

Introduce authentication, authorization, and property-level
access isolation for the staff interface.

Protect resident contact information and avoid unnecessarily
including personal information in application logs.

### Scalability

Introduce indexed queries, pagination, batched external API
requests, and appropriate data retention policies.

Avoid repeatedly scanning all residents across all properties
when evaluating occupancy.

## Time Constraints and Future Work

The implementation prioritizes the synchronization service,
business-rule correctness, and separation of responsibilities
over production infrastructure and frontend styling.

Production-grade deployment, persistent storage, distributed
job execution, and comprehensive external service failure
recovery are outside the scope of this implementation.

Additional incomplete features and testing limitations should
be documented here based on the final submitted implementation.