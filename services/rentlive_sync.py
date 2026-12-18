import workflows

from change_log import ChangeRecorder
from collections import defaultdict
from datetime import date, timedelta
from domain import models
from rentlive import in_memory
from services.change_log import (
    changed_fields,
    describe_changes,
    describe_record,
)


class RentLiveSync:
    """Responsible for for synchronizing unit and resident records with RentLive."""

    def __init__(
        self,
        rentlive_client: in_memory.InMemoryClient,
        change_recorder: ChangeRecorder,
    ):
        self._rentlive_client: in_memory.InMemoryClient = rentlive_client
        self._change_recorder: ChangeRecorder = change_recorder

    def upsert_units(
        self, property_id: str, units: list[models.Unit], run_id: str
    ) -> None:
        """Upserts units to RentLive."""
        for unit in units:
            existing = self._rentlive_client.get_unit(
                property_id, unit.remote_id
            )
            if existing is None:
                self._change_recorder.record_change_entry(
                    run_id,
                    property_id,
                    models.ChangeEventType.UNIT_CREATED,
                    unit_remote_id=unit.remote_id,
                    description=describe_record(
                        f"Unit {unit.number} created", unit
                    ),
                )
            elif existing != unit:
                if existing.status != unit.status:
                    self._change_recorder.record_change_entry(
                        run_id,
                        property_id,
                        models.ChangeEventType.UNIT_STATUS_CHANGED,
                        unit_remote_id=unit.remote_id,
                        description=(
                            "Status changed: "
                            f"{existing.status.value} -> {unit.status.value}; "
                            f"raw code: {existing.raw_status} -> "
                            f"{unit.raw_status}"
                        ),
                    )

                fields_changed = changed_fields(existing, unit)
                fields_changed.pop("status", None)
                if existing.status != unit.status:
                    fields_changed.pop("raw_status", None)
                if fields_changed:
                    self._change_recorder.record_change_entry(
                        run_id,
                        property_id,
                        models.ChangeEventType.UNIT_UPDATED,
                        unit_remote_id=unit.remote_id,
                        description=describe_changes(fields_changed),
                    )

        self._rentlive_client.upsert_units(property_id, units)

    def upsert_residents(
        self,
        property_id: str,
        residents: list[models.Resident],
        run_id: str,
    ) -> None:
        """Upserts residents to RentLive."""
        for resident in residents:
            existing = self._rentlive_client.get_resident(
                property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )
            if existing is None:
                self._change_recorder.record_change_entry(
                    run_id,
                    property_id,
                    workflows.models.ChangeEventType.RESIDENT_CREATED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=describe_record(
                        "Resident created", resident
                    ),
                )
            elif existing != resident:
                fields_changed = changed_fields(existing, resident)
                self._change_recorder.record_change_entry(
                    run_id,
                    property_id,
                    models.ChangeEventType.RESIDENT_UPDATED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=describe_changes(fields_changed),
                )

        self._rentlive_client.upsert_residents(property_id, residents)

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
