# Project instructions

## Project overview

- This is a small Python/Flask property-management synchronization service.
- `app.py` is the Flask demo entry point. It creates the Lakeside file
  client, the in-memory RentLive client, and `SyncService`.
- `domain/models.py` contains the shared immutable dataclasses and enums.
- `services/normalizer.py` converts raw Lakeside JSON dictionaries into
  normalized domain objects.
- `services/sync.py` validates snapshots and coordinates unit/resident
  upserts and move-in/move-out workflows.
- `lakeside/` and `rentlive/` contain abstract client contracts and concrete
  implementations. Keep implementations behind these contracts.
- `services/change_log.py` stores change-log entries in memory.

## Development conventions

- Use Python 3.10+ syntax and existing type hints. Keep domain objects
  immutable when the existing model is frozen.
- Keep application boundaries explicit: raw dictionaries stay in
  `services/normalizer.py`, while `SyncService` works with domain objects.
- Preserve composite identities. Property IDs, unit IDs, lease IDs, and
  resident IDs must remain scoped consistently; do not collapse different
  properties or units to a single remote ID.
- Raise `NormalizationError` for malformed required Lakeside fields or
  invalid associations. Do not silently skip malformed records or invent
  associations.
- Preserve the current public client interfaces unless a task explicitly
  changes the contract. Add concrete behavior through the existing
  `LakesideClient` and `RentLiveClient` abstractions.
- Keep workflow date logic timezone-aware. Use the property's timezone
  when deriving "today" from a snapshot timestamp.
- Keep changes surgical and maintain existing behavior unless the task
  explicitly requests a behavior change.

## Tests and validation

- Run tests from the repository root with `python -m pytest`.
- For a focused change, run the relevant `_test.py` file first, for example
  `python -m pytest services/normalizer_test.py`.
- Add or update focused pytest cases for behavior changes. Tests are
  colocated with the modules they cover and use `test_<behavior>` names.
- Report pre-existing test failures separately from failures introduced by
  the current change.
- Keep Python lines within 80 columns. The repository's Black configuration
  is in `pyproject.toml`, and the VS Code Python formatter is configured to
  use Black.
