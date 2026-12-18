from dataclasses import replace
from datetime import date
from unittest.mock import Mock

import pytest

from domain.models import (
    ChangeEventType,
    CustomerType,
    LeaseStatus,
    Resident,
    ResidentState,
    Unit,
    UnitStatus,
)
from rentlive.in_memory import InMemoryClient
from services.change_log import ChangeRecorder
from services.rentlive_sync import RentLiveSync


def unit(
    *,
    remote_id="U1",
    status=UnitStatus.OCCUPIED,
    raw_status="O1",
) -> Unit:
    return Unit(
        remote_id,
        "P1",
        "101",
        "A",
        "1x1",
        raw_status,
        status,
    )


def resident(
    *,
    remote_id="R1",
    lease_remote_id="L1",
    status=LeaseStatus.CURRENT,
    move_out_date=None,
) -> Resident:
    return Resident(
        remote_id=remote_id,
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id=lease_remote_id,
        effective_status=status,
        move_in_date=None,
        move_out_date=move_out_date,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )


def sync_service() -> tuple[RentLiveSync, Mock, Mock]:
    client = Mock(spec=InMemoryClient)
    change_recorder = Mock(spec=ChangeRecorder)
    return RentLiveSync(client, change_recorder), client, change_recorder


def test_upsert_units_records_status_and_raw_code_changes():
    service, client, change_recorder = sync_service()
    original = unit()
    changed = unit(status=UnitStatus.VACANT, raw_status="V1")
    client.get_unit.return_value = original

    service.upsert_units("P1", [changed], "run-1")

    client.upsert_units.assert_called_once_with("P1", [changed])
    change_recorder.record_change_entry.assert_called_once_with(
        "run-1",
        "P1",
        ChangeEventType.UNIT_STATUS_CHANGED,
        unit_remote_id="U1",
        description="Status changed: Occupied -> Vacant; raw code: O1 -> V1",
    )


def test_upsert_units_records_only_changed_fields():
    service, client, change_recorder = sync_service()
    original = unit()
    changed = unit(raw_status="V1")
    client.get_unit.return_value = original

    service.upsert_units("P1", [changed], "run-1")

    change_recorder.record_change_entry.assert_called_once()
    call = change_recorder.record_change_entry.call_args
    assert call.args[2] == ChangeEventType.UNIT_UPDATED
    assert call.kwargs["description"] == "raw_status: O1 -> V1"


def test_upsert_residents_records_created_and_updated_records():
    service, client, change_recorder = sync_service()
    original = resident()
    changed = replace(original, email="updated@example.com")
    client.get_resident.side_effect = [None, original]

    service.upsert_residents(
        "P1", [resident(remote_id="R2"), changed], "run-1"
    )

    assert change_recorder.record_change_entry.call_count == 2
    created = change_recorder.record_change_entry.call_args_list[0]
    assert created.args[2] == ChangeEventType.RESIDENT_CREATED
    updated = change_recorder.record_change_entry.call_args_list[1]
    assert updated.args[2] == ChangeEventType.RESIDENT_UPDATED
    assert updated.kwargs["description"] == (
        "email: None -> updated@example.com"
    )
    client.upsert_residents.assert_called_once()


def test_resolve_resident_conflicts_deduplicates_and_flags():
    service, _, _ = sync_service()
    first = resident()
    conflicting = replace(first, first_name="Different")
    issues: list[str] = []

    resolved = service._resolve_resident_conflicts(
        [first, first, conflicting], issues
    )

    assert resolved == []
    assert issues == ["Conflicting resident records for ('P1', 'U1', 'R1')"]


def test_filter_old_past_residents_flags_moved_in_historical_resident():
    service, client, _ = sync_service()
    historical = resident(
        status=LeaseStatus.PAST,
        move_out_date=date(2026, 12, 1),
    )
    client.get_resident_state.return_value = ResidentState(moved_in=True)
    issues: list[str] = []

    filtered = service._filter_old_past_residents(
        [historical], date(2026, 12, 16), issues
    )

    assert filtered == []
    assert issues == [
        "Historical resident R1 on unit U1 is still moved in"
    ]


def test_filter_lease_reassignments_filters_moved_in_reassignment():
    service, client, _ = sync_service()
    existing = resident()
    reassigned = replace(existing, lease_remote_id="L2")
    client.get_resident.return_value = existing
    client.get_resident_state.return_value = ResidentState(moved_in=True)
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [reassigned], issues
    )

    assert filtered == []
    assert issues == [
        "Resident R1 on unit U1 is still moved in under lease L1, "
        "but is now associated with lease L2"
    ]


def test_prepare_residents_returns_filtered_residents():
    service, client, _ = sync_service()
    current = resident()
    old = resident(
        remote_id="R2",
        status=LeaseStatus.PAST,
        move_out_date=date(2026, 12, 1),
    )
    client.get_resident_state.return_value = ResidentState()
    issues: list[str] = []

    filtered = service.prepare_residents(
        "P1", [current, old], date(2026, 12, 16), issues
    )

    assert filtered == [current]
    assert issues == []
