from collections import defaultdict
from dataclasses import fields
import re
from typing import Any, cast
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

from domain.models import (
    ChangeLogEntry,
    ChangeEventType,
    Lease,
    LeaseStatus,
    MovedInResident,
    NormalizedSnapshot,
    Property,
    Resident,
    ResidentState,
    SyncRun,
    Unit,
    WorkflowDecision,
)
from services.change_log import ChangeLog
from lakeside.client import LakesideClient
from rentlive.client import RentLiveClient, ResidentNotFoundError
from services.normalizer import normalize
from uuid import uuid4


class SnapshotValidationError(ValueError):
    """Thrown when snapshot validation fails."""

    pass


class SyncService:
    """Service responsible for synchronizing data between Lakeside and RentLive."""

    def __init__(
        self,
        change_log: ChangeLog,
        lakeside_client: LakesideClient,
        rentlive_client: RentLiveClient,
    ):
        self._lakeside_client = lakeside_client
        self._rentlive_client = cast(Any, rentlive_client)
        self._change_log = change_log
        self._workflow_decisions: dict[
            tuple[str, str, str, str], WorkflowDecision
        ] = {}
        self._leases: dict[tuple[str, str], Lease] = {}
        self._lease_memberships: dict[tuple[str, str, str], Resident] = {}
        self._sync_runs: list[SyncRun] = []
        self._properties: dict[str, Property] = {}
        self._active_issues: dict[str, set[str]] = {}

    def run(self, source: str) -> SyncRun:
        """Runs the synchronization process.

        Args:
            source (str): The source from which to fetch the snapshot.

        Returns:
            SyncRun: An object containing details about the synchronization run.
        """
        run_id = str(uuid4())
        snapshot_dict = self._lakeside_client.fetch_snapshot(source)
        normalization_issues = []
        snapshot = normalize(snapshot_dict, normalization_issues)
        self._validate_snapshot(snapshot)
        self._properties[snapshot.property.remote_id] = snapshot.property

        self._upsert_units(snapshot.property.remote_id, snapshot.units, run_id)

        resolved_residents = self._resolve_resident_conflicts(
            snapshot.residents, normalization_issues
        )
        filtered_residents = self._filter_old_past_residents(
            resolved_residents,
            self._property_today(snapshot),
            normalization_issues,
        )
        filtered_residents = self._filter_lease_reassignments(
            snapshot.property.remote_id,
            filtered_residents,
            normalization_issues,
        )

        self._upsert_residents(
            snapshot.property.remote_id, filtered_residents, run_id
        )

        self._store_leases_and_memberships(
            snapshot.property.remote_id,
            snapshot.leases,
            snapshot.residents,
            run_id,
            normalization_issues,
        )

        count_move_outs = self._process_move_outs(
            snapshot.property.remote_id,
            filtered_residents,
            self._property_today(snapshot),
            run_id,
        )

        conflicting_units = self._find_conflicting_move_ins(
            snapshot.property.remote_id,
            filtered_residents,
            self._property_today(snapshot),
            normalization_issues,
        )

        count_move_ins = self._process_move_ins(
            snapshot.property.remote_id,
            filtered_residents,
            self._property_today(snapshot),
            run_id,
            conflicting_units,
        )

        self._record_flagged_issues(
            snapshot.property.remote_id,
            normalization_issues,
            run_id,
        )

        sync_run = SyncRun(
            id=run_id,
            source=source,
            generated_at=snapshot.generated_at,
            ran_at=datetime.now(timezone.utc),
            units_upserted=len(snapshot.units),
            residents_upserted=len(filtered_residents),
            move_ins=count_move_ins,
            move_outs=count_move_outs,
            skipped=len(resolved_residents) - len(filtered_residents),
            flagged=len(normalization_issues),
        )
        self._finalize_run(sync_run)

        return sync_run

    def _property_today(self, snapshot: NormalizedSnapshot) -> date:
        """Return the snapshot timestamp's date in the property's timezone."""
        return snapshot.generated_at.astimezone(
            ZoneInfo(snapshot.property.timezone)
        ).date()

    def can_move_in(
        self,
        resident: Resident,
        state: ResidentState,
        moved_in_residents: list[MovedInResident],
        today: date,
    ) -> tuple[bool, str | None]:
        """Determines if a resident can move in based on their status, move-in date, and other conditions.

        Args:
            resident (Resident): The resident to check.
            state (ResidentState): The current state of the resident.
            moved_in_residents (list[MovedInResident]): List of residents who have
                already moved in on the same unit.
            today (date): The current date in the property's local timezone for
                comparison.

        Returns:
            tuple[bool, str | None]: A tuple where the first element is a boolean
            indicating if the resident can move in, and the second element is an
            optional string providing the reason if they cannot move in.
        """

        if not resident.is_lease_signer:
            return False, "Resident is not a lease signer"

        if resident.effective_status != LeaseStatus.CURRENT:
            return False, "Resident is not on a current lease"

        if state.moved_in:
            return False, "Resident has already moved in"

        if resident.move_in_date is None:
            return False, "Resident does not have a move-in date"

        if not today - timedelta(days=13) <= resident.move_in_date <= today:
            return (
                False,
                "Resident's move-in date is not within the allowed range",
            )

        if (
            resident.move_out_date is not None
            and resident.move_out_date <= today
        ):
            return False, "Resident has already moved out"

        if state.ever_moved_out:
            return False, "Resident has ever moved out"

        if any(
            moved_in_resident.lease_remote_id != resident.lease_remote_id
            for moved_in_resident in moved_in_residents
        ):
            return False, "Another resident has already moved in on this unit"

        return True, None

    def can_move_out(
        self, resident: Resident, state: ResidentState, today: date
    ) -> tuple[bool, str | None]:
        """Determines if a resident can move out based on their status, move-out date, and other conditions.

        Args:
            resident (Resident): The resident to check.
            state (ResidentState): The current state of the resident.
            today (date): The current date in the property's local timezone for comparison.

        Returns:
            tuple[bool, str | None]: A tuple where the first element is a boolean
            indicating if the resident can move out, and the second element is an
            optional string providing the reason if they cannot move out.
        """

        if not state.moved_in:
            return False, "Resident has not moved in"

        if resident.effective_status == LeaseStatus.CURRENT:
            return False, "Resident is on a current lease"

        if not resident.move_out_date:
            return False, "Resident does not have a move-out date"

        if resident.move_out_date > today:
            return False, "Resident's move-out date is in the future"

        return True, None

    def _validate_snapshot(self, snapshot: NormalizedSnapshot) -> None:
        """Validate normalized identity, timestamp, timezone, and associations."""
        if not isinstance(snapshot, NormalizedSnapshot):
            raise SnapshotValidationError(
                "snapshot must be a NormalizedSnapshot"
            )

        property_id = snapshot.property.remote_id
        if not property_id:
            raise SnapshotValidationError(
                "snapshot property must have a remote ID"
            )
        if not snapshot.property.name:
            raise SnapshotValidationError("snapshot property must have a name")
        if not snapshot.property.timezone:
            raise SnapshotValidationError(
                "snapshot property must have a timezone"
            )

        if (
            snapshot.generated_at.tzinfo is None
            or snapshot.generated_at.utcoffset() is None
        ):
            raise SnapshotValidationError(
                "snapshot generated_at must be timezone-aware"
            )
        try:
            ZoneInfo(snapshot.property.timezone)
        except ZoneInfoNotFoundError as error:
            raise SnapshotValidationError(
                f"unknown property timezone: {snapshot.property.timezone}"
            ) from error

        for unit in snapshot.units:
            if not unit.remote_id:
                raise SnapshotValidationError("unit must have a remote ID")
            if unit.property_id != property_id:
                raise SnapshotValidationError(
                    f"unit {unit.remote_id} belongs to another property"
                )

        for lease in snapshot.leases:
            if not lease.remote_id:
                raise SnapshotValidationError("lease must have a remote ID")
            if lease.property_id != property_id:
                raise SnapshotValidationError(
                    f"lease {lease.remote_id} belongs to another property"
                )
            if not lease.unit_remote_id:
                raise SnapshotValidationError(
                    f"lease {lease.remote_id} must have a unit ID"
                )
        for resident in snapshot.residents:
            if not resident.remote_id:
                raise SnapshotValidationError("resident must have a remote ID")
            if resident.property_id != property_id:
                raise SnapshotValidationError(
                    f"resident {resident.remote_id} belongs to another property"
                )
            if not resident.unit_remote_id:
                raise SnapshotValidationError(
                    f"resident {resident.remote_id} must have a unit ID"
                )
            if not resident.lease_remote_id:
                raise SnapshotValidationError(
                    f"resident {resident.remote_id} must have a lease ID"
                )

    def _filter_old_past_residents(
        self,
        residents: list[Resident],
        today: date,
        issues: list[str],
    ) -> list[Resident]:
        """Exclude historical Past residents and flag active access."""
        filtered_residents: list[Resident] = []

        for resident in residents:
            if (
                resident.effective_status == LeaseStatus.PAST
                and resident.move_out_date is not None
                and resident.move_out_date < today - timedelta(days=14)
            ):
                try:
                    state = self._rentlive_client.get_resident_state(
                        resident.property_id,
                        resident.unit_remote_id,
                        resident.remote_id,
                    )
                except ResidentNotFoundError:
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

    def _upsert_units(
        self, property_id: str, units: list[Unit], run_id: str
    ) -> None:
        """Upserts units to RentLive."""
        for unit in units:
            existing = self._rentlive_client.get_unit(
                property_id, unit.remote_id
            )
            if existing is None:
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.UNIT_CREATED,
                    unit_remote_id=unit.remote_id,
                    description=f"Unit {unit.number} created",
                )
            elif existing != unit:
                if existing.status != unit.status:
                    self._record_change_entry(
                        run_id,
                        property_id,
                        ChangeEventType.UNIT_STATUS_CHANGED,
                        unit_remote_id=unit.remote_id,
                        description=(
                            "Status changed: "
                            f"{existing.status.value} -> {unit.status.value}; "
                            f"raw code: {existing.raw_status} -> "
                            f"{unit.raw_status}"
                        ),
                    )

                changed_fields = self._changed_fields(existing, unit)
                changed_fields.pop("status", None)
                if existing.status != unit.status:
                    changed_fields.pop("raw_status", None)
                if changed_fields:
                    self._record_change_entry(
                        run_id,
                        property_id,
                        ChangeEventType.UNIT_UPDATED,
                        unit_remote_id=unit.remote_id,
                        description=self._describe_changes(changed_fields),
                    )

        self._rentlive_client.upsert_units(property_id, units)

    def _upsert_residents(
        self,
        property_id: str,
        residents: list[Resident],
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
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.RESIDENT_CREATED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description="Resident created",
                )
            elif existing != resident:
                changed_fields = self._changed_fields(existing, resident)
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.RESIDENT_UPDATED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=self._describe_changes(changed_fields),
                )

        self._rentlive_client.upsert_residents(property_id, residents)

    def _store_leases_and_memberships(
        self,
        property_id: str,
        leases: list[Lease],
        residents: list[Resident],
        run_id: str,
        issues: list[str],
    ) -> None:
        """Store application-owned lease and lease-membership read data.

        Lease data is not part of the RentLive workflow contract. It is kept
        here for unit-detail views, resident associations, and change tracking.
        A membership is keyed by lease and resident so one resident can appear
        on multiple leases without one association overwriting another.
        """
        for lease in leases:
            existing = self._leases.get((property_id, lease.remote_id))
            if existing is None:
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=lease.unit_remote_id,
                    description=f"Lease {lease.remote_id} created",
                )
            elif existing != lease:
                changed_fields = self._changed_fields(existing, lease)
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=lease.unit_remote_id,
                    description=(
                        f"Lease {lease.remote_id} changed\n"
                        f"{self._describe_changes(changed_fields)}"
                    ),
                )
            self._leases[(property_id, lease.remote_id)] = lease

        resolved_memberships = self._resolve_membership_conflicts(
            residents, issues
        )

        for resident in resolved_memberships:
            membership_key = (
                property_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            existing = self._lease_memberships.get(membership_key)
            if existing is None:
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=self._describe_membership(
                        "added", property_id, resident
                    ),
                )
            elif existing != resident:
                changed_fields = self._changed_fields(existing, resident)
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=self._describe_membership(
                        "changed",
                        property_id,
                        resident,
                        changed_fields,
                    ),
                )
            self._lease_memberships[membership_key] = resident

        current_membership_keys = {
            (
                property_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            for resident in residents
        }
        current_lease_ids = {lease.remote_id for lease in leases}
        for membership_key, previous in list(self._lease_memberships.items()):
            stored_property_id, lease_id, _ = membership_key
            if (
                stored_property_id == property_id
                and lease_id in current_lease_ids
                and membership_key not in current_membership_keys
            ):
                self._record_change_entry(
                    run_id,
                    property_id,
                    ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=previous.unit_remote_id,
                    resident_remote_id=previous.remote_id,
                    description=self._describe_membership(
                        "removed", property_id, previous
                    ),
                )
                del self._lease_memberships[membership_key]

    def _resolve_membership_conflicts(
        self,
        residents: list[Resident],
        issues: list[str],
    ) -> list[Resident]:
        """Deduplicate identical lease memberships and flag conflicting records."""
        grouped_memberships: dict[tuple[str, str, str], list[Resident]] = (
            defaultdict(list)
        )

        resolved_memberships: list[Resident] = []

        for resident in residents:
            key = (
                resident.property_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            grouped_memberships[key].append(resident)

        for key, group in grouped_memberships.items():
            first = group[0]

            if all(resident == first for resident in group):
                resolved_memberships.append(first)
            else:
                issues.append(
                    f"Conflicting lease membership records for {key} "
                    f"on unit {first.unit_remote_id}"
                )

        return resolved_memberships

    def _describe_membership(
        self,
        action: str,
        property_id: str,
        resident: Resident,
        changed_fields: dict[str, tuple] | None = None,
    ) -> str:
        property_model = self._properties.get(property_id)
        property_name = property_model.name if property_model else property_id
        unit_number = resident.unit_remote_id
        get_unit = getattr(self._rentlive_client, "get_unit", None)
        if get_unit:
            unit = get_unit(property_id, resident.unit_remote_id)
            if unit:
                unit_number = unit.number

        lines = [
            f"Lease {resident.lease_remote_id} membership {action}",
            f"Resident: {resident.first_name} {resident.last_name}",
            f"Property: {property_name}",
            f"Unit: {unit_number}",
        ]
        if changed_fields:
            lines.append(self._describe_changes(changed_fields))
        return "\n".join(lines)

    @staticmethod
    def _changed_fields(old: object, new: object) -> dict[str, tuple]:
        changes = {}
        for field in fields(old):
            old_value = getattr(old, field.name)
            new_value = getattr(new, field.name)
            if old_value != new_value:
                changes[field.name] = (old_value, new_value)
        return changes

    @staticmethod
    def _describe_changes(changes: dict[str, tuple]) -> str:
        descriptions = []
        for name, (old, new) in changes.items():
            descriptions.append(
                f"{name}: {SyncService._display_value(old)} -> "
                f"{SyncService._display_value(new)}"
            )
        return ", ".join(descriptions)

    @staticmethod
    def _display_value(value: object) -> str:
        if hasattr(value, "value"):
            return str(value.value)
        if hasattr(value, "isoformat"):
            return str(value.isoformat())
        if value is None:
            return "None"
        return str(value)

    def _record_flagged_issues(
        self,
        property_id: str,
        issues: list[str],
        run_id: str,
    ) -> None:
        current = set(issues)
        previous = self._active_issues.get(property_id, set())
        for issue in sorted(current - previous):
            unit_remote_id, resident_remote_id = self._flagged_issue_identity(
                issue
            )
            self._record_change_entry(
                run_id,
                property_id,
                ChangeEventType.FLAGGED,
                unit_remote_id=unit_remote_id,
                resident_remote_id=resident_remote_id,
                description=issue,
            )
        self._active_issues[property_id] = current

    @staticmethod
    def _flagged_issue_identity(
        issue: str,
    ) -> tuple[str | None, str | None]:
        resident_unit = re.search(
            r"Resident (\S+) on unit (\S+)",
            issue,
            re.IGNORECASE,
        )
        if resident_unit:
            return resident_unit.group(2), resident_unit.group(1)

        resident_key = re.search(
            r"Conflicting resident records for "
            r"\('[^']+', '([^']+)', '([^']+)'\)",
            issue,
        )
        if resident_key:
            return resident_key.group(1), resident_key.group(2)

        membership_key = re.search(
            r"Conflicting lease membership records for "
            r"\('[^']+', '[^']+', '([^']+)'\) on unit ([^ ]+)",
            issue,
        )
        if membership_key:
            return membership_key.group(2), membership_key.group(1)

        unit = re.search(r"^Unit (\S+) has eligible move-ins", issue)
        if unit:
            return unit.group(1), None

        return None, None

    def get_leases(
        self, property_id: str, unit_remote_id: str | None = None
    ) -> list[Lease]:
        """Return stored leases, optionally limited to one unit."""
        return [
            lease
            for (stored_property_id, _), lease in self._leases.items()
            if stored_property_id == property_id
            and (
                unit_remote_id is None or lease.unit_remote_id == unit_remote_id
            )
        ]

    def get_lease_memberships(
        self, property_id: str, lease_remote_id: str
    ) -> list[Resident]:
        """Return residents associated with one stored lease."""
        return [
            resident
            for (
                stored_property_id,
                stored_lease_remote_id,
                _,
            ), resident in self._lease_memberships.items()
            if stored_property_id == property_id
            and stored_lease_remote_id == lease_remote_id
        ]

    def _find_conflicting_move_ins(
        self,
        property_id: str,
        residents: list[Resident],
        today: date,
        issues: list[str],
    ) -> set[str]:
        """Flag units with eligible move-ins from different leases."""
        eligible_leases: dict[str, set[str]] = defaultdict(set)

        for resident in residents:
            state = self._rentlive_client.get_resident_state(
                property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )

            moved_in = self._rentlive_client.list_moved_in(
                property_id, resident.unit_remote_id
            )

            eligible, _ = self.can_move_in(resident, state, moved_in, today)

            if eligible:
                eligible_leases[resident.unit_remote_id].add(
                    resident.lease_remote_id
                )

        conflicting_units: set[str] = set()

        for unit_id, lease_ids in eligible_leases.items():
            if len(lease_ids) > 1:
                conflicting_units.add(unit_id)
                issues.append(
                    f"Unit {unit_id} has eligible move-ins from "
                    f"conflicting leases: {sorted(lease_ids)}"
                )

        return conflicting_units

    def _process_move_ins(
        self,
        property_id: str,
        residents: list[Resident],
        today: date,
        run_id: str,
        conflicting_units: set[str],
    ) -> int:
        """Processes move-ins for residents."""
        count = 0

        for resident in residents:
            state = self._rentlive_client.get_resident_state(
                property_id, resident.unit_remote_id, resident.remote_id
            )

            moved_in_residents = self._rentlive_client.list_moved_in(
                property_id, resident.unit_remote_id
            )

            eligible, reason = self.can_move_in(
                resident, state, moved_in_residents, today
            )

            if eligible and resident.unit_remote_id in conflicting_units:
                eligible = False
                reason = "Multiple eligible leases on the same unit"

            self._record_workflow_decision(
                property_id,
                resident,
                ChangeEventType.MOVED_IN,
                eligible,
                reason,
                run_id,
            )

            if not eligible:
                continue

            self._rentlive_client.move_in(
                property_id, resident.unit_remote_id, resident.remote_id
            )
            count += 1

            self._record_change(
                run_id,
                property_id,
                resident,
                ChangeEventType.MOVED_IN,
                reason,
            )

        return count

    def _process_move_outs(
        self,
        property_id: str,
        residents: list[Resident],
        today: date,
        run_id: str,
    ) -> int:
        """Processes move-outs for residents."""
        count = 0

        for resident in residents:
            state = self._rentlive_client.get_resident_state(
                property_id, resident.unit_remote_id, resident.remote_id
            )

            eligible, reason = self.can_move_out(resident, state, today)

            self._record_workflow_decision(
                property_id,
                resident,
                ChangeEventType.MOVED_OUT,
                eligible,
                reason,
                run_id,
            )

            if not eligible:
                continue

            self._rentlive_client.move_out(
                property_id, resident.unit_remote_id, resident.remote_id
            )
            count += 1

            self._record_change(
                run_id,
                property_id,
                resident,
                ChangeEventType.MOVED_OUT,
                reason,
            )

        return count

    def _record_workflow_decision(
        self,
        property_id: str,
        resident: Resident,
        action: ChangeEventType,
        eligible: bool,
        reason: str | None,
        run_id: str,
    ) -> None:
        """Store the latest move-in and move-out decisions for each resident.

        Decisions are current read-model state, not change-log events. Replacing
        an existing value keeps repeated synchronization runs idempotent.
        """
        key = (
            property_id,
            resident.unit_remote_id,
            resident.remote_id,
            action,
        )

        self._workflow_decisions[key] = WorkflowDecision(
            eligible=eligible,
            reason=reason,
            run_id=run_id,
        )

    def _resolve_resident_conflicts(
        self, residents: list[Resident], issues: list[str]
    ) -> list[Resident]:
        """Deduplicate residents and flag conflicting records."""
        grouped_residents: dict[tuple[str, str, str], list[Resident]] = (
            defaultdict(list)
        )

        resolved_residents: list[Resident] = []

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
        residents: list[Resident],
        issues: list[str],
    ) -> list[Resident]:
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

        filtered_residents: list[Resident] = []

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

    def get_workflow_decision(
        self,
        property_id: str,
        unit_remote_id: str,
        resident_remote_id: str,
        action: str,
    ) -> WorkflowDecision | None:
        """Return the latest stored decision for one resident and action."""
        return self._workflow_decisions.get(
            (property_id, unit_remote_id, resident_remote_id, action)
        )

    def _record_change(
        self,
        run_id: str,
        property_id: str,
        resident: Resident,
        action: ChangeEventType,
        reason: str | None = None,
    ) -> None:
        """Records a change in the workflow for a resident."""
        property_model = self._properties.get(property_id)
        unit = self._rentlive_client.get_unit(
            property_id, resident.unit_remote_id
        )
        property_name = property_model.name if property_model else property_id
        unit_number = unit.number if unit else resident.unit_remote_id

        if action == ChangeEventType.MOVED_IN:
            action_text = "moved in"
        elif action == ChangeEventType.MOVED_OUT:
            action_text = "moved out"
        else:
            description = reason
            action_text = None

        if action_text:
            description = (
                f"Resident: {resident.first_name} {resident.last_name}\n"
                f"Property: {property_name}\n"
                f"Unit: {unit_number}\n"
                f"Action: {action_text}"
            )

        self._record_change_entry(
            run_id=run_id,
            property_id=property_id,
            event_type=action,
            unit_remote_id=resident.unit_remote_id,
            resident_remote_id=resident.remote_id,
            description=description,
        )

    def _record_change_entry(
        self,
        run_id: str,
        property_id: str,
        event_type: ChangeEventType,
        unit_remote_id: str | None = None,
        resident_remote_id: str | None = None,
        description: str | None = None,
    ) -> None:
        entry = ChangeLogEntry(
            run_id=run_id,
            property_id=property_id,
            resident_remote_id=resident_remote_id,
            unit_remote_id=unit_remote_id,
            event_type=event_type,
            description=description,
            recorded_at=datetime.now(timezone.utc),
        )
        self._change_log.add_entry(entry)

    def _finalize_run(self, sync_run: SyncRun) -> None:
        """Store the completed synchronization run."""
        self._sync_runs.append(sync_run)

    def get_sync_runs(self) -> list[SyncRun]:
        """Return synchronization runs newest first."""
        return list(reversed(self._sync_runs))

    def get_property(self, property_id: str) -> Property | None:
        """Return a normalized property by remote ID."""
        return self._properties.get(property_id)

    def get_properties(self) -> list[Property]:
        """Return normalized properties."""
        return list(self._properties.values())
