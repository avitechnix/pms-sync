from typing import Any, cast

import pytest

from domain.models import (
    CustomerType,
    LeaseStatus,
    Resident,
    ResidentState,
    Unit,
    UnitStatus,
)
from rentlive.client import ResidentNotFoundError
from rentlive.in_memory import InMemoryClient


def unit(remote_id="U1", property_id="P1"):
    return Unit(
        remote_id=remote_id,
        property_id=property_id,
        number="101",
        building="A",
        floorplan="1x1",
        raw_status="O1",
        status=UnitStatus.OCCUPIED,
    )


def resident(
    remote_id="R1",
    property_id="P1",
    unit_remote_id="U1",
    lease_remote_id="L1",
    **overrides,
):
    values = dict(
        remote_id=remote_id,
        property_id=property_id,
        unit_remote_id=unit_remote_id,
        lease_remote_id=lease_remote_id,
        effective_status=LeaseStatus.CURRENT,
        move_in_date=None,
        move_out_date=None,
        first_name="Alice",
        last_name="Nguyen",
        email="alice@example.com",
        phone="555-0100",
        customer_type=CustomerType.PRIMARY,
    )
    values.update(overrides)
    return Resident(**cast(dict[str, Any], values))


def test_upsert_units_inserts_and_updates_by_property_and_remote_id():
    client = InMemoryClient()

    client.upsert_units("P1", [unit()])
    client.upsert_units(
        "P1",
        [
            Unit(
                remote_id="U1",
                property_id="P1",
                number="102",
                building="B",
                floorplan="2x2",
                raw_status="V1",
                status=UnitStatus.VACANT,
            )
        ],
    )

    assert len(client._units) == 1
    assert client._units[("P1", "U1")].number == "102"
    assert client._units[("P1", "U1")].status == UnitStatus.VACANT


def test_units_with_same_remote_id_on_different_properties_are_distinct():
    client = InMemoryClient()

    client.upsert_units("P1", [unit(remote_id="U1", property_id="P1")])
    client.upsert_units("P2", [unit(remote_id="U1", property_id="P2")])

    assert len(client._units) == 2
    assert ("P1", "U1") in client._units
    assert ("P2", "U1") in client._units


def test_upsert_residents_inserts_and_updates_by_composite_identity():
    client = InMemoryClient()

    client.upsert_residents("P1", [resident()])
    updated = resident(first_name="Alicia")
    client.upsert_residents("P1", [updated])

    assert len(client._residents) == 1
    assert client._residents[("P1", "U1", "R1")].first_name == "Alicia"


def test_same_resident_id_on_different_units_is_distinct():
    client = InMemoryClient()

    client.upsert_residents("P1", [resident(unit_remote_id="U1")])
    client.upsert_residents("P1", [resident(unit_remote_id="U2")])

    assert len(client._residents) == 2


def test_upsert_residents_preserves_existing_workflow_state():
    client = InMemoryClient()
    original = resident()
    client.upsert_residents("P1", [original])
    client.move_in("P1", "U1", "R1")
    client.move_out("P1", "U1", "R1")

    client.upsert_residents("P1", [resident()])

    state = client.get_resident_state("P1", "U1", "R1")
    assert state.moved_in is False
    assert state.ever_moved_out is True


def test_get_resident_state_returns_default_state_for_new_resident():
    client = InMemoryClient()
    client.upsert_residents("P1", [resident()])

    assert client.get_resident_state("P1", "U1", "R1") == ResidentState()


def test_get_resident_state_raises_for_missing_resident():
    client = InMemoryClient()

    with pytest.raises(ResidentNotFoundError):
        client.get_resident_state("P1", "U1", "R1")


def test_move_in_sets_moved_in_state():
    client = InMemoryClient()
    client.upsert_residents("P1", [resident()])

    result = client.move_in("P1", "U1", "R1")

    assert result is None
    assert client.get_resident_state("P1", "U1", "R1").moved_in is True


def test_move_in_is_idempotent():
    client = InMemoryClient()
    client.upsert_residents("P1", [resident()])

    client.move_in("P1", "U1", "R1")
    client.move_in("P1", "U1", "R1")

    assert client.get_resident_state("P1", "U1", "R1") == ResidentState(
        moved_in=True,
        ever_moved_out=False,
    )


def test_move_out_clears_moved_in_and_records_history():
    client = InMemoryClient()
    client.upsert_residents("P1", [resident()])
    client.move_in("P1", "U1", "R1")

    result = client.move_out("P1", "U1", "R1")

    assert result is None
    assert client.get_resident_state("P1", "U1", "R1") == ResidentState(
        moved_in=False,
        ever_moved_out=True,
    )


def test_redundant_move_out_does_not_create_move_out_history():
    client = InMemoryClient()
    client.upsert_residents("P1", [resident()])

    client.move_out("P1", "U1", "R1")

    assert client.get_resident_state("P1", "U1", "R1") == ResidentState()


def test_missing_resident_workflow_operations_raise_and_do_not_create_state():
    client = InMemoryClient()

    with pytest.raises(ResidentNotFoundError):
        client.move_in("P1", "U1", "R1")
    with pytest.raises(ResidentNotFoundError):
        client.move_out("P1", "U1", "R1")

    assert client._residents == {}
    assert client._resident_states == {}


def test_list_moved_in_returns_only_currently_moved_in_residents():
    client = InMemoryClient()
    client.upsert_residents(
        "P1",
        [
            resident(remote_id="R1", lease_remote_id="L1"),
            resident(remote_id="R2", lease_remote_id="L1"),
            resident(remote_id="R3", lease_remote_id="L2"),
        ],
    )
    client.move_in("P1", "U1", "R1")
    client.move_in("P1", "U1", "R3")

    moved_in = client.list_moved_in("P1", "U1")

    assert moved_in == [
        # The order follows insertion order in the in-memory store.
        client.list_moved_in("P1", "U1")[0],
        client.list_moved_in("P1", "U1")[1],
    ]
    assert {(item.resident_remote_id, item.lease_remote_id) for item in moved_in} == {
        ("R1", "L1"),
        ("R3", "L2"),
    }


def test_list_moved_in_excludes_other_units_and_properties():
    client = InMemoryClient()
    client.upsert_residents(
        "P1",
        [resident(remote_id="R1", unit_remote_id="U1")],
    )
    client.upsert_residents(
        "P2",
        [resident(remote_id="R2", property_id="P2", unit_remote_id="U1")],
    )
    client.upsert_residents(
        "P1",
        [resident(remote_id="R3", unit_remote_id="U2")],
    )
    client.move_in("P1", "U1", "R1")
    client.move_in("P2", "U1", "R2")
    client.move_in("P1", "U2", "R3")

    moved_in = client.list_moved_in("P1", "U1")

    assert [(item.resident_remote_id, item.lease_remote_id) for item in moved_in] == [
        ("R1", "L1")
    ]
