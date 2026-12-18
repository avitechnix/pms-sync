from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from domain import models
from rentlive import in_memory
from services import change_log
from services.change_log import (
    changed_fields,
    describe_changes,
    describe_record,
)


@dataclass(frozen=True)
class PendingChange:
    """A change that has not yet been committed to the change log."""

    event_type: models.ChangeEventType
    unit_remote_id: str
    description: str
    resident_remote_id: str | None = None


class RentLiveSync:
    """Responsible for for synchronizing unit and resident records with RentLive."""

    def __init__(
        self,
        rentlive_client: in_memory.InMemoryClient,
        change_recorder: change_log.ChangeRecorder,
    ):
        self._rentlive_client: in_memory.InMemoryClient = rentlive_client
        self._change_recorder: change_log.ChangeRecorder = change_recorder

    def upsert_units(
        self,
        property_id: str,
        units: list[models.Unit],
        run_id: str,
    ) -> None:
        """Upsert units and record changes after success."""
        changes: list[PendingChange] = []

        for unit in units:
            existing = self._rentlive_client.get_unit(
                property_id, unit.remote_id
            )

            if existing is None:
                changes.append(
                    PendingChange(
                        models.ChangeEventType.UNIT_CREATED,
                        unit.remote_id,
                        describe_record(f"Unit {unit.number} created", unit),
                    )
                )

            elif existing != unit:
                if existing.status != unit.status:
                    changes.append(
                        PendingChange(
                            models.ChangeEventType.UNIT_STATUS_CHANGED,
                            unit.remote_id,
                            (
                                f"Status changed: {existing.status.value} -> "
                                f"{unit.status.value}; raw code: "
                                f"{existing.raw_status} -> {unit.raw_status}"
                            ),
                        )
                    )

                fields_changed = changed_fields(existing, unit)
                fields_changed.pop("status", None)

                if existing.status != unit.status:
                    fields_changed.pop("raw_status", None)

                if fields_changed:
                    changes.append(
                        PendingChange(
                            models.ChangeEventType.UNIT_UPDATED,
                            unit.remote_id,
                            describe_changes(fields_changed),
                        )
                    )

        self._rentlive_client.upsert_units(property_id, units)
        self._record_pending_changes(property_id, run_id, changes)

    def upsert_residents(
        self,
        property_id: str,
        residents: list[models.Resident],
        run_id: str,
    ) -> None:
        """Upsert residents and record changes after success."""
        changes: list[PendingChange] = []

        for resident in residents:
            existing = self._rentlive_client.get_resident(
                property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )

            if existing is None:
                changes.append(
                    PendingChange(
                        models.ChangeEventType.RESIDENT_CREATED,
                        resident.unit_remote_id,
                        describe_record("Resident created", resident),
                        resident.remote_id,
                    )
                )

            elif existing != resident:
                changes.append(
                    PendingChange(
                        models.ChangeEventType.RESIDENT_UPDATED,
                        resident.unit_remote_id,
                        describe_changes(changed_fields(existing, resident)),
                        resident.remote_id,
                    )
                )

        self._rentlive_client.upsert_residents(property_id, residents)
        self._record_pending_changes(property_id, run_id, changes)

    def prepare_residents(
        self,
        property_id: str,
        residents: list[models.Resident],
        today: date,
        issues: list[str],
    ) -> list[models.Resident]:
        """Prepare residents for upsert by resolving conflicts and filtering lease reassignments."""
        resolved_residents = self._resolve_resident_conflicts(residents, issues)
        filtered_residents = self._filter_old_past_residents(
            resolved_residents, today, issues
        )
        return self._filter_lease_reassignments(
            property_id, filtered_residents, issues
        )

    def _resolve_resident_conflicts(
        self, residents: list[models.Resident], issues: list[str]
    ) -> list[models.Resident]:
        """Deduplicate residents and flag conflicting records."""
        grouped_residents: dict[tuple[str, str, str], list[models.Resident]] = (
            defaultdict(list)
        )

        resolved_residents: list[models.Resident] = []

        for resident in residents:
            key = (
                resident.property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )
            grouped_residents[key].append(resident)

        for key, group in grouped_residents.items():
            first = group[0]

            if all(resident == first for resident in group):
                resolved_residents.append(first)
            else:
                issues.append(f"Conflicting resident records for {key}")

        return resolved_residents

    def _filter_lease_reassignments(
        self,
        property_id: str,
        residents: list[models.Resident],
        issues: list[str],
    ) -> list[models.Resident]:
        """Filter and flag unexpected lease reassignments.

        If a currently moved-in resident is associated with a different
        lease in a new snapshot, preserve their existing RentLive record
        and flag the discrepancy for review.

        This prevents potentially incorrect Lakeside data from altering
        occupancy and allowing unintended move-ins.

        Args:
            property_id: The property's remote ID.
            residents: Residents to evaluate.
            issues: List to which detected conflicts are appended.

        Returns:
            Residents without conflicting lease reassignments.
        """

        filtered_residents: list[models.Resident] = []

        for resident in residents:
            existing = self._rentlive_client.get_resident(
                property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )

            if (
                existing is not None
                and existing.lease_remote_id != resident.lease_remote_id
            ):
                state = self._rentlive_client.get_resident_state(
                    property_id,
                    resident.unit_remote_id,
                    resident.remote_id,
                )

                if state.moved_in:
                    issues.append(
                        f"Resident {resident.remote_id} on unit "
                        f"{resident.unit_remote_id} is still moved in "
                        f"under lease {existing.lease_remote_id}, "
                        f"but is now associated with lease "
                        f"{resident.lease_remote_id}"
                    )
                    continue

            filtered_residents.append(resident)

        return filtered_residents

    def _filter_old_past_residents(
        self,
        residents: list[models.Resident],
        today: date,
        issues: list[str],
    ) -> list[models.Resident]:
        """Exclude historical past residents and flag active access."""
        filtered_residents: list[models.Resident] = []

        for resident in residents:
            if (
                resident.effective_status == models.LeaseStatus.PAST
                and resident.move_out_date is not None
                and resident.move_out_date < today - timedelta(days=14)
            ):
                try:
                    state = self._rentlive_client.get_resident_state(
                        resident.property_id,
                        resident.unit_remote_id,
                        resident.remote_id,
                    )
                except in_memory.ResidentNotFoundError:
                    continue

                if state.moved_in:
                    issues.append(
                        f"Historical resident {resident.remote_id} "
                        f"on unit {resident.unit_remote_id} "
                        "is still moved in"
                    )

                continue

            filtered_residents.append(resident)

        return filtered_residents

    def _record_pending_changes(
        self,
        property_id: str,
        run_id: str,
        changes: list[PendingChange],
    ) -> None:
        """Record changes after the corresponding upsert succeeds."""
        for change in changes:
            kwargs = {
                "unit_remote_id": change.unit_remote_id,
                "description": change.description,
            }

            if change.resident_remote_id is not None:
                kwargs["resident_remote_id"] = change.resident_remote_id

            self._change_recorder.record_change_entry(
                run_id,
                property_id,
                change.event_type,
                **kwargs,
            )
