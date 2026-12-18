from collections import defaultdict
from domain import models
from datetime import date, timedelta
from rentlive import in_memory
from rentlive import reader
from services import change_log


def can_move_in(
    resident: models.Resident,
    state: models.ResidentState,
    moved_in_residents: list[models.MovedInResident],
    today: date,
) -> tuple[bool, str | None]:
    """Determines if a resident can move in based on their status, move-in date,
    and other conditions.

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

    if resident.effective_status != models.LeaseStatus.CURRENT:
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

    if resident.move_out_date is not None and resident.move_out_date <= today:
        return False, "Resident has already moved out"

    if state.ever_moved_out:
        return False, (
            "Resident can't be automatically moved into a unit "
            "they've moved out of previously"
        )

    if any(
        moved_in_resident.lease_remote_id != resident.lease_remote_id
        for moved_in_resident in moved_in_residents
    ):
        return False, "Another resident has already moved in on this unit"

    return True, None


def can_move_out(
    resident: models.Resident, state: models.ResidentState, today: date
) -> tuple[bool, str | None]:
    """Determines if a resident can move out based on their status, move-out
    date, and other conditions.

    Args:
        resident (models.Resident): The resident to check.
        state (models.ResidentState): The current state of the resident.
        today (date): The current date in the property's local timezone for
            comparison.

    Returns:
        tuple[bool, str | None]: A tuple where the first element is a boolean
        indicating if the resident can move out, and the second element is an
        optional string providing the reason if they cannot move out.
    """

    if not state.moved_in:
        return False, "Resident has not moved in"

    if resident.effective_status == models.LeaseStatus.CURRENT:
        return False, "Resident is on a current lease"

    if not resident.move_out_date:
        return False, "Resident does not have a move-out date"

    if resident.move_out_date > today:
        return False, "Resident's move-out date is in the future"

    return True, None


class WorkflowService:
    """Service responsible for handling workflow decisions for residents."""

    def __init__(
        self,
        rentlive_client: in_memory.RentLiveClient,
        rentlive_reader: reader.RentLiveReader,
        change_recorder: change_log.ChangeRecorder,
    ):
        """Initializes the WorkflowService."""
        self._rentlive_client = rentlive_client
        self._rentlive_reader = rentlive_reader
        self._change_recorder = change_recorder

        self._workflow_decisions: dict[
            tuple[str, str, str, models.ChangeEventType],
            models.WorkflowDecision,
        ] = {}

    def find_conflicting_move_ins(
        self,
        property_id: str,
        residents: list[models.Resident],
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

            eligible, _ = can_move_in(resident, state, moved_in, today)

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

    def process_move_ins(
        self,
        property_id: str,
        property_model: models.Property,
        residents: list[models.Resident],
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

            eligible, reason = can_move_in(
                resident, state, moved_in_residents, today
            )

            if eligible and resident.unit_remote_id in conflicting_units:
                eligible = False
                reason = "Multiple eligible leases on the same unit"

            self._record_workflow_decision(
                property_id,
                resident,
                models.ChangeEventType.MOVED_IN,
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

            unit = self._rentlive_reader.get_unit(
                property_id, resident.unit_remote_id
            )
            self._change_recorder.record_workflow_change(
                run_id,
                property_model,
                resident,
                models.ChangeEventType.MOVED_IN,
                unit,
            )

        return count

    def process_move_outs(
        self,
        property_id: str,
        property_model: models.Property,
        residents: list[models.Resident],
        today: date,
        run_id: str,
    ) -> int:
        """Processes move-outs for residents."""
        count = 0

        for resident in residents:
            state = self._rentlive_client.get_resident_state(
                property_id, resident.unit_remote_id, resident.remote_id
            )

            eligible, reason = can_move_out(resident, state, today)

            self._record_workflow_decision(
                property_id,
                resident,
                models.ChangeEventType.MOVED_OUT,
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

            unit = self._rentlive_reader.get_unit(
                property_id, resident.unit_remote_id
            )
            self._change_recorder.record_workflow_change(
                run_id,
                property_model,
                resident,
                models.ChangeEventType.MOVED_OUT,
                unit,
            )

        return count

    def _record_workflow_decision(
        self,
        property_id: str,
        resident: models.Resident,
        action: models.ChangeEventType,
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

        self._workflow_decisions[key] = models.WorkflowDecision(
            eligible=eligible,
            reason=reason,
            run_id=run_id,
        )

    def get_workflow_decision(
        self,
        property_id: str,
        unit_remote_id: str,
        resident_remote_id: str,
        action: models.ChangeEventType,
    ) -> models.WorkflowDecision | None:
        """Return the latest stored decision for one resident and action."""
        return self._workflow_decisions.get(
            (property_id, unit_remote_id, resident_remote_id, action)
        )
