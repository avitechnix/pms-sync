from dataclasses import replace
from unittest.mock import Mock

from domain.models import (
    CustomerType,
    Lease,
    LeaseStatus,
    Property,
    Resident,
    Unit,
    UnitStatus,
)
from rentlive.in_memory import InMemoryClient
from services.change_log import ChangeRecorder
from services.lease_store import LeaseStore


def resident(
    *,
    remote_id="R1",
    lease_remote_id="L1",
    status=LeaseStatus.CURRENT,
) -> Resident:
    return Resident(
        remote_id=remote_id,
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id=lease_remote_id,
        effective_status=status,
        move_in_date=None,
        move_out_date=None,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )


def property_model() -> Property:
    return Property("P1", "Test Property", "UTC")


def store_service() -> tuple[LeaseStore, Mock, Mock]:
    change_recorder = Mock(spec=ChangeRecorder)
    rentlive_client = Mock(spec=InMemoryClient)
    rentlive_client.get_unit.return_value = None
    return (
        LeaseStore(change_recorder, rentlive_client),
        change_recorder,
        rentlive_client,
    )


def test_store_preserves_multiple_lease_associations():
    store, _, _ = store_service()
    leases = [
        Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None),
        Lease("L2", "P1", "U1", LeaseStatus.FUTURE, None, None),
    ]
    residents = [
        resident(lease_remote_id="L1"),
        resident(lease_remote_id="L2"),
    ]

    store.store_leases_and_memberships(
        property_model(), leases, residents, "run-1", []
    )

    assert store.get_leases("P1", "U1") == leases
    assert store.get_lease_memberships("P1", "L1") == [residents[0]]
    assert store.get_lease_memberships("P1", "L2") == [residents[1]]


def test_store_isolates_properties_and_units():
    store, _, _ = store_service()
    lease_p1 = Lease(
        "L1", "P1", "U1", LeaseStatus.CURRENT, None, None
    )
    lease_p2 = Lease(
        "L1", "P2", "U1", LeaseStatus.CURRENT, None, None
    )

    store.store_leases_and_memberships(
        property_model(), [lease_p1], [], "run-1", []
    )
    store.store_leases_and_memberships(
        Property("P2", "Other Property", "UTC"),
        [lease_p2],
        [],
        "run-2",
        [],
    )

    assert store.get_leases("P1") == [lease_p1]
    assert store.get_leases("P2") == [lease_p2]


def test_resolve_membership_conflicts_deduplicates_and_flags():
    store, _, _ = store_service()
    original = resident()
    conflicting = replace(original, effective_status=LeaseStatus.PAST)
    issues: list[str] = []

    resolved = store._resolve_membership_conflicts(
        [original, original, conflicting], issues
    )

    assert resolved == []
    assert issues == [
        "Conflicting lease membership records for "
        "('P1', 'L1', 'R1') on unit U1"
    ]


def test_store_records_changed_membership_fields():
    store, change_recorder, _ = store_service()
    original = resident()
    changed = replace(original, effective_status=LeaseStatus.PAST)

    store.store_leases_and_memberships(
        property_model(), [], [original], "run-1", []
    )
    store.store_leases_and_memberships(
        property_model(), [], [changed], "run-2", []
    )

    changed_call = change_recorder.record_change_entry.call_args_list[-1]
    assert changed_call.args[2].value == "Lease changed"
    assert changed_call.kwargs["description"] == (
        "Lease L1 membership changed\n"
        "Resident: Test Resident\n"
        "Property: Test Property\n"
        "Unit: U1\n"
        "effective_status: Current -> Past"
    )


def test_store_records_removed_membership_with_unit_number():
    store, change_recorder, rentlive_client = store_service()
    member = resident()
    lease = Lease(
        "L1", "P1", "U1", LeaseStatus.CURRENT, None, None
    )
    rentlive_client.get_unit.return_value = Unit(
        "U1",
        "P1",
        "123",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )

    store.store_leases_and_memberships(
        property_model(), [lease], [member], "run-1", []
    )
    store.store_leases_and_memberships(
        property_model(), [lease], [], "run-2", []
    )

    removed_call = change_recorder.record_change_entry.call_args_list[-1]
    assert removed_call.kwargs["description"] == (
        "Lease L1 membership removed\n"
        "Resident: Test Resident\n"
        "Property: Test Property\n"
        "Unit: 123"
    )
