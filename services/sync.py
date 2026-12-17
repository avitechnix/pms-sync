from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

from domain.models import (
    ChangeLogEntry,
    ChangeEventType,
    Lease,
    LeaseStatus,
    MovedInResident,
    NormalizedSnapshot,
    Resident,
    ResidentState,
    SyncRun,
    Unit,
    WorkflowDecision,
)
from services.change_log import ChangeLog
from lakeside.client import LakesideClient
from rentlive.client import RentLiveClient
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
        self._rentlive_client = rentlive_client
        self._change_log = change_log
        self._workflow_decisions: dict[
            tuple[str, str, str, str], WorkflowDecision
        ] = {}
        self._leases: dict[tuple[str, str], Lease] = {}
        self._lease_memberships: dict[tuple[str, str, str], Resident] = {}
        self._sync_runs: list[SyncRun] = []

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

        self._upsert_units(snapshot.property.remote_id, snapshot.units)

        resolved_residents = self._resolve_resident_conflicts(
            snapshot.residents, normalization_issues
        )
        filtered_residents = self._filter_old_past_residents(
            resolved_residents, self._property_today(snapshot)
        )
        self._upsert_residents(snapshot.property.remote_id, filtered_residents)

        self._store_leases_and_memberships(
            snapshot.property.remote_id, snapshot.leases, filtered_residents
        )

        count_move_outs = self._process_move_outs(
            snapshot.property.remote_id,
            filtered_residents,
            self._property_today(snapshot),
            run_id,
        )

        count_move_ins = self._process_move_ins(
            snapshot.property.remote_id,
            filtered_residents,
            self._property_today(snapshot),
            run_id,
        )

        sync_run = SyncRun(
            id=run_id,
            source=source,
            generated_at=snapshot.generated_at,
            ran_at=datetime.now(),
            units_upserted=len(snapshot.units),
            residents_upserted=len(snapshot.residents),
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
        self, residents: list[Resident], today: date
    ) -> list[Resident]:
        """Exclude Past residents moved out more than 14 days before today.

        Args:
            residents (list[Resident]): The list of residents to filter.
            today (date): The current date in the property's local timezone for comparison.

        Returns:
            list[Resident]: A filtered list of residents.
        """
        return [
            resident
            for resident in residents
            if not (
                resident.effective_status == LeaseStatus.PAST
                and resident.move_out_date is not None
                and resident.move_out_date < today - timedelta(days=14)
            )
        ]

    def _upsert_units(self, property_id: str, units: list[Unit]) -> None:
        """Upserts units to RentLive."""
        self._rentlive_client.upsert_units(property_id, units)

    def _upsert_residents(
        self, property_id: str, residents: list[Resident]
    ) -> None:
        """Upserts residents to RentLive."""
        self._rentlive_client.upsert_residents(property_id, residents)

    def _store_leases_and_memberships(
        self, property_id: str, leases: list[Lease], residents: list[Resident]
    ) -> None:
        """Store application-owned lease and lease-membership read data.

        Lease data is not part of the RentLive workflow contract. It is kept
        here for unit-detail views, resident associations, and change tracking.
        A membership is keyed by lease and resident so one resident can appear
        on multiple leases without one association overwriting another.
        """
        for lease in leases:
            self._leases[(property_id, lease.remote_id)] = lease

        for resident in residents:
            membership_key = (
                property_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            self._lease_memberships[membership_key] = resident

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

    def _process_move_ins(
        self,
        property_id: str,
        residents: list[Resident],
        today: date,
        run_id: str,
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
    ) -> None:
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
        grouped_residents: dict[
            tuple[str, str, str], list[Resident]
        ] = defaultdict(list)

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
        entry = ChangeLogEntry(
            run_id=run_id,
            property_id=property_id,
            resident_remote_id=resident.remote_id,
            unit_remote_id=resident.unit_remote_id,
            event_type=action,
            description=reason,
            recorded_at=datetime.now(),
        )
        self._change_log.add_entry(entry)

    def _finalize_run(self, sync_run: SyncRun) -> None:
        """Store the completed synchronization run."""
        self._sync_runs.append(sync_run)
