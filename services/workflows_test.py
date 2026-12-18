from datetime import date
from unittest.mock import Mock

from domain.models import (
    ChangeEventType,
    CustomerType,
    LeaseStatus,
    Property,
    Resident,
    ResidentState,
    Unit,
    UnitStatus,
)
from rentlive.in_memory import InMemoryClient
from rentlive.reader import RentLiveReader
from services.change_log import ChangeLog, ChangeRecorder
from services.workflows import (
    WorkflowService,
    can_move_in,
    can_move_out,
)


def resident(
    *,
    remote_id="R1",
    lease_remote_id="L1",
    status=LeaseStatus.CURRENT,
    move_in_date: date | None = date(2026, 12, 16),
    move_out_date=None,
) -> Resident:
    return Resident(
        remote_id=remote_id,
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id=lease_remote_id,
        effective_status=status,
        move_in_date=move_in_date,
        move_out_date=move_out_date,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )


def workflow_service() -> tuple[WorkflowService, Mock, Mock, Mock]:
    client = Mock(spec=InMemoryClient)
    reader = Mock(spec=RentLiveReader)
    reader.get_unit.return_value = None
    change_recorder = Mock(spec=ChangeRecorder)
    return (
        WorkflowService(client, reader, change_recorder),
        client,
        reader,
        change_recorder,
    )


def property_model() -> Property:
    return Property("P1", "Test Property", "UTC")


def test_can_move_in_accepts_eligible_resident():
    eligible, reason = can_move_in(
        resident(),
        ResidentState(),
        [],
        date(2026, 12, 16),
    )

    assert eligible is True
    assert reason is None


def test_can_move_in_rejects_non_signer():
    non_signer = resident()
    non_signer = Resident(
        **{
            **non_signer.__dict__,
            "customer_type": CustomerType.OCCUPANT,
        }
    )

    eligible, reason = can_move_in(
        non_signer,
        ResidentState(),
        [],
        date(2026, 12, 16),
    )

    assert eligible is False
    assert reason == "Resident is not a lease signer"


def test_can_move_out_accepts_past_resident():
    past = resident(
        status=LeaseStatus.PAST,
        move_in_date=None,
        move_out_date=date(2026, 12, 16),
    )

    eligible, reason = can_move_out(
        past, ResidentState(moved_in=True), date(2026, 12, 16)
    )

    assert eligible is True
    assert reason is None


def test_process_move_ins_records_decision_and_moves_in():
    service, client, _, change_recorder = workflow_service()
    client.get_resident_state.return_value = ResidentState()
    client.list_moved_in.return_value = []

    count = service.process_move_ins(
        "P1",
        property_model(),
        [resident()],
        date(2026, 12, 16),
        "run-1",
        set(),
    )

    assert count == 1
    client.move_in.assert_called_once_with("P1", "U1", "R1")
    change_recorder.record_workflow_change.assert_called_once_with(
        "run-1",
        property_model(),
        resident(),
        ChangeEventType.MOVED_IN,
        None,
    )
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_IN
    )
    assert decision is not None
    assert decision.eligible is True
    assert decision.reason is None
    assert decision.run_id == "run-1"


def test_find_conflicting_move_ins_flags_different_eligible_leases():
    service, client, _, _ = workflow_service()
    client.get_resident_state.return_value = ResidentState()
    client.list_moved_in.return_value = []
    first = resident(lease_remote_id="L1")
    second = resident(remote_id="R2", lease_remote_id="L2")
    issues: list[str] = []

    conflicting = service.find_conflicting_move_ins(
        "P1", [first, second], date(2026, 12, 16), issues
    )

    assert conflicting == {"U1"}
    assert issues == [
        "Unit U1 has eligible move-ins from conflicting leases: " "['L1', 'L2']"
    ]


def test_process_move_ins_marks_conflicting_unit_ineligible():
    service, client, _, change_recorder = workflow_service()
    client.get_resident_state.return_value = ResidentState()
    client.list_moved_in.return_value = []

    count = service.process_move_ins(
        "P1",
        property_model(),
        [resident()],
        date(2026, 12, 16),
        "run-1",
        {"U1"},
    )

    assert count == 0
    client.move_in.assert_not_called()
    change_recorder.record_workflow_change.assert_not_called()
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_IN
    )
    assert decision is not None
    assert decision.eligible is False
    assert decision.reason == "Multiple eligible leases on the same unit"


def test_process_move_outs_records_decision_and_moves_out():
    service, client, _, change_recorder = workflow_service()
    client.get_resident_state.return_value = ResidentState(moved_in=True)
    past = resident(
        status=LeaseStatus.PAST,
        move_in_date=None,
        move_out_date=date(2026, 12, 16),
    )

    count = service.process_move_outs(
        "P1",
        property_model(),
        [past],
        date(2026, 12, 16),
        "run-1",
    )

    assert count == 1
    client.move_out.assert_called_once_with("P1", "U1", "R1")
    change_recorder.record_workflow_change.assert_called_once_with(
        "run-1",
        property_model(),
        past,
        ChangeEventType.MOVED_OUT,
        None,
    )
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_OUT
    )
    assert decision is not None
    assert decision.eligible is True
    assert decision.reason is None


def test_move_in_change_log_entry_contains_resident_and_unit_details():
    change_log = ChangeLog()
    client = Mock(spec=InMemoryClient)
    reader = Mock(spec=RentLiveReader)
    client.get_resident_state.return_value = ResidentState()
    client.list_moved_in.return_value = []
    reader.get_unit.return_value = Unit(
        "U1",
        "P1",
        "101",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )
    service = WorkflowService(
        client, reader, ChangeRecorder(change_log)
    )

    service.process_move_ins(
        "P1",
        property_model(),
        [resident()],
        date(2026, 12, 16),
        "run-1",
        set(),
    )

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id == "R1"
    assert entry.description == (
        "Resident: Test Resident\n"
        "Property: Test Property\n"
        "Unit: 101\n"
        "Action: moved in"
    )


def test_move_out_change_log_entry_contains_resident_and_unit_details():
    change_log = ChangeLog()
    client = Mock(spec=InMemoryClient)
    reader = Mock(spec=RentLiveReader)
    client.get_resident_state.return_value = ResidentState(moved_in=True)
    reader.get_unit.return_value = Unit(
        "U1",
        "P1",
        "101",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )
    service = WorkflowService(
        client, reader, ChangeRecorder(change_log)
    )
    past = resident(
        status=LeaseStatus.PAST,
        move_in_date=None,
        move_out_date=date(2026, 12, 16),
    )

    service.process_move_outs(
        "P1",
        property_model(),
        [past],
        date(2026, 12, 16),
        "run-1",
    )

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id == "R1"
    assert entry.description == (
        "Resident: Test Resident\n"
        "Property: Test Property\n"
        "Unit: 101\n"
        "Action: moved out"
    )
