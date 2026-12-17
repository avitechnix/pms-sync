from datetime import date, datetime, timezone
from dataclasses import replace
from typing import Any, cast
from unittest.mock import Mock, patch

import pytest

from domain.models import (
    ChangeEventType,
    CustomerType,
    Lease,
    LeaseStatus,
    NormalizedSnapshot,
    Property,
    Resident,
    ResidentState,
    SyncRun,
    Unit,
    UnitStatus,
)
from lakeside.client import LakesideClient
from rentlive.client import RentLiveClient
from rentlive.in_memory import InMemoryClient
from services.change_log import ChangeLog
from services.sync import SyncService


def resident(
    *,
    status: LeaseStatus,
    move_out_date: date | None,
    remote_id: str,
    lease_remote_id: str = "L1",
    move_in_date: date | None = None,
    customer_type: CustomerType = CustomerType.PRIMARY,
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
        customer_type=customer_type,
    )


def normalized_snapshot(**overrides) -> NormalizedSnapshot:
    value = dict(
        generated_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        property=Property("P1", "Test Property", "UTC"),
        units=[
            Unit("U1", "P1", "101", "A", "1x1", "O1", UnitStatus.OCCUPIED)
        ],
        leases=[Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None)],
        residents=[
            resident(
                status=LeaseStatus.CURRENT,
                move_out_date=None,
                remote_id="R1",
            )
        ],
    )
    value.update(overrides)
    return NormalizedSnapshot(**cast(dict[str, Any], value))


def sync_service() -> SyncService:
    return SyncService(cast(Any, None), cast(Any, None), cast(Any, None))


def mock_sync_service() -> tuple[
    SyncService, Mock, Mock, Mock
]:
    change_log = Mock(spec=ChangeLog)
    lakeside_client = Mock(spec=LakesideClient)
    rentlive_client = Mock(spec=RentLiveClient)
    rentlive_client.get_unit = Mock(return_value=None)
    rentlive_client.get_resident = Mock(return_value=None)
    service = SyncService(
        change_log,
        lakeside_client,
        rentlive_client,
    )
    return service, change_log, lakeside_client, rentlive_client


def test_validate_snapshot_accepts_valid_normalized_snapshot():
    sync_service()._validate_snapshot(normalized_snapshot())


def test_validate_snapshot_rejects_naive_generated_at():
    snapshot = normalized_snapshot(
        generated_at=datetime(2026, 12, 16, 12, 0)
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_unknown_timezone():
    snapshot = normalized_snapshot(
        property=Property("P1", "Test Property", "Not/A_Timezone")
    )

    with pytest.raises(ValueError, match="unknown property timezone"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_cross_property_unit():
    snapshot = normalized_snapshot(
        units=[
            Unit("U1", "P2", "101", "A", "1x1", "O1", UnitStatus.OCCUPIED)
        ]
    )

    with pytest.raises(ValueError, match="belongs to another property"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_resident_without_lease_id():
    snapshot = normalized_snapshot(
        residents=[replace(normalized_snapshot().residents[0], lease_remote_id="")]
    )

    with pytest.raises(ValueError, match="must have a lease ID"):
        sync_service()._validate_snapshot(snapshot)


def test_filter_old_past_residents_excludes_more_than_14_days_old():
    service, _, _, rentlive_client = mock_sync_service()
    rentlive_client.get_resident_state.return_value = ResidentState()
    today = date(2026, 12, 16)
    issues: list[str] = []

    residents = service._filter_old_past_residents(
        [
            resident(
                status=LeaseStatus.PAST,
                move_out_date=date(2026, 12, 1),
                remote_id="old",
            ),
            resident(
                status=LeaseStatus.PAST,
                move_out_date=date(2026, 12, 2),
                remote_id="boundary",
            ),
            resident(
                status=LeaseStatus.PAST,
                move_out_date=date(2026, 12, 3),
                remote_id="recent",
            ),
        ],
        today,
        issues,
    )

    assert [item.remote_id for item in residents] == [
        "boundary",
        "recent",
    ]
    assert issues == []


def test_filter_old_past_residents_retains_non_past_residents():
    service = sync_service()
    today = date(2026, 12, 16)
    current = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=date(2026, 11, 1),
        remote_id="current",
    )

    assert service._filter_old_past_residents(
        [current], today, []
    ) == [current]


def test_filter_old_past_residents_retains_past_resident_without_move_out_date():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    past_without_date = resident(
        status=LeaseStatus.PAST,
        move_out_date=None,
        remote_id="missing-date",
    )

    assert service._filter_old_past_residents(
        [past_without_date], date(2026, 12, 16), []
    ) == [past_without_date]


def test_filter_old_past_residents_flags_moved_in_historical_resident():
    service, _, _, rentlive_client = mock_sync_service()
    rentlive_client.get_resident_state.return_value = ResidentState(
        moved_in=True
    )
    historical = resident(
        status=LeaseStatus.PAST,
        move_out_date=date(2026, 12, 1),
        remote_id="R1",
    )
    issues: list[str] = []

    filtered = service._filter_old_past_residents(
        [historical], date(2026, 12, 16), issues
    )

    assert filtered == []
    assert issues == [
        "Historical resident R1 on unit U1 is still moved in"
    ]


def test_store_leases_and_memberships_preserves_multiple_lease_associations():
    service = SyncService(
        ChangeLog(), cast(Any, None), cast(Any, None)
    )
    leases = [
        Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None),
        Lease("L2", "P1", "U1", LeaseStatus.FUTURE, None, None),
    ]
    residents = [
        resident(
            status=LeaseStatus.CURRENT,
            move_out_date=None,
            remote_id="R1",
            lease_remote_id="L1",
        ),
        resident(
            status=LeaseStatus.CURRENT,
            move_out_date=None,
            remote_id="R1",
            lease_remote_id="L2",
        ),
    ]

    service._store_leases_and_memberships(
        "P1", leases, residents, "run-1", []
    )

    assert service.get_leases("P1", "U1") == leases
    assert service.get_lease_memberships("P1", "L1") == [residents[0]]
    assert service.get_lease_memberships("P1", "L2") == [residents[1]]


def test_store_leases_and_memberships_isolates_properties():
    service = SyncService(
        ChangeLog(), cast(Any, None), cast(Any, None)
    )
    lease_p1 = Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None)
    lease_p2 = Lease("L1", "P2", "U1", LeaseStatus.CURRENT, None, None)

    service._store_leases_and_memberships(
        "P1", [lease_p1], [], "run-1", []
    )
    service._store_leases_and_memberships(
        "P2", [lease_p2], [], "run-1", []
    )

    assert service.get_leases("P1") == [lease_p1]
    assert service.get_leases("P2") == [lease_p2]


def test_resolve_resident_conflicts_deduplicates_equal_records():
    service = sync_service()
    duplicate = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
    )
    issues: list[str] = []

    resolved = service._resolve_resident_conflicts(
        [duplicate, duplicate], issues
    )

    assert resolved == [duplicate]
    assert issues == []


def test_resolve_resident_conflicts_reports_and_removes_conflicts():
    service = sync_service()
    first = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
    )
    conflicting = replace(first, first_name="Different")
    issues: list[str] = []

    resolved = service._resolve_resident_conflicts(
        [first, conflicting], issues
    )

    assert resolved == []
    assert issues == [
        "Conflicting resident records for ('P1', 'U1', 'R1')"
    ]


def test_resolve_membership_conflicts_deduplicates_equal_records():
    service = sync_service()
    duplicate = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    issues: list[str] = []

    resolved = service._resolve_membership_conflicts(
        [duplicate, duplicate], issues
    )

    assert resolved == [duplicate]
    assert issues == []


def test_resolve_membership_conflicts_flags_conflicting_records():
    service = sync_service()
    original = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    conflicting = replace(
        original, effective_status=LeaseStatus.PAST
    )
    issues: list[str] = []

    resolved = service._resolve_membership_conflicts(
        [original, conflicting], issues
    )

    assert resolved == []
    assert issues == [
        "Conflicting lease membership records for "
        "('P1', 'L1', 'R1') on unit U1"
    ]


def test_filter_lease_reassignments_keeps_same_lease():
    service, _, _, rentlive_client = mock_sync_service()
    current = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    rentlive_client.get_resident.return_value = current
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [current], issues
    )

    assert filtered == [current]
    assert issues == []
    rentlive_client.get_resident_state.assert_not_called()


def test_filter_lease_reassignments_keeps_new_resident():
    service, _, _, rentlive_client = mock_sync_service()
    current = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    rentlive_client.get_resident.return_value = None
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [current], issues
    )

    assert filtered == [current]
    assert issues == []
    rentlive_client.get_resident_state.assert_not_called()


def test_filter_lease_reassignments_keeps_reassignment_when_not_moved_in():
    service, _, _, rentlive_client = mock_sync_service()
    existing = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    reassigned = replace(existing, lease_remote_id="L2")
    rentlive_client.get_resident.return_value = existing
    rentlive_client.get_resident_state.return_value = ResidentState(
        moved_in=False
    )
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [reassigned], issues
    )

    assert filtered == [reassigned]
    assert issues == []


def test_filter_lease_reassignments_filters_moved_in_reassignment():
    service, _, _, rentlive_client = mock_sync_service()
    existing = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    reassigned = replace(existing, lease_remote_id="L2")
    rentlive_client.get_resident.return_value = existing
    rentlive_client.get_resident_state.return_value = ResidentState(
        moved_in=True
    )
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [reassigned], issues
    )

    assert filtered == []
    assert issues == [
        "Resident R1 on unit U1 is still moved in under lease L1, "
        "but is now associated with lease L2"
    ]


def test_filter_lease_reassignments_keeps_valid_and_filters_invalid():
    service, _, _, rentlive_client = mock_sync_service()
    valid = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    reassigned = replace(valid, remote_id="R2", lease_remote_id="L2")
    rentlive_client.get_resident.side_effect = [valid, valid]
    rentlive_client.get_resident_state.return_value = ResidentState(
        moved_in=True
    )
    issues: list[str] = []

    filtered = service._filter_lease_reassignments(
        "P1", [valid, reassigned], issues
    )

    assert filtered == [valid]
    assert len(issues) == 1
    assert "R2" in issues[0]
    assert "L2" in issues[0]


def test_filter_lease_reassignments_propagates_state_error():
    service, _, _, rentlive_client = mock_sync_service()
    existing = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    reassigned = replace(existing, lease_remote_id="L2")
    rentlive_client.get_resident.return_value = existing
    rentlive_client.get_resident_state.side_effect = RuntimeError(
        "state unavailable"
    )
    issues: list[str] = []

    with pytest.raises(RuntimeError, match="state unavailable"):
        service._filter_lease_reassignments(
            "P1", [reassigned], issues
        )

    assert issues == []


def test_filter_lease_reassignments_propagates_lookup_error():
    service, _, _, rentlive_client = mock_sync_service()
    current = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
    )
    rentlive_client.get_resident.side_effect = RuntimeError(
        "resident lookup unavailable"
    )
    issues: list[str] = []

    with pytest.raises(RuntimeError, match="resident lookup unavailable"):
        service._filter_lease_reassignments(
            "P1", [current], issues
        )

    assert issues == []


def test_run_validates_and_orchestrates_a_happy_snapshot():
    service, change_log, lakeside_client, rentlive_client = (
        mock_sync_service()
    )
    current_resident = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
    )
    old_past_resident = resident(
        status=LeaseStatus.PAST,
        move_out_date=date(2026, 12, 1),
        remote_id="R2",
    )
    snapshot = normalized_snapshot(
        residents=[current_resident, old_past_resident]
    )
    lakeside_client.fetch_snapshot.return_value = {"source": "raw"}
    rentlive_client.get_resident_state.return_value = ResidentState()
    rentlive_client.list_moved_in.return_value = []

    with patch("services.sync.normalize", return_value=snapshot) as normalize:
        sync_run = service.run("source.json")

    normalize.assert_called_once_with({"source": "raw"}, [])
    lakeside_client.fetch_snapshot.assert_called_once_with("source.json")
    rentlive_client.upsert_units.assert_called_once_with(
        "P1", snapshot.units
    )
    rentlive_client.upsert_residents.assert_called_once_with(
        "P1", [current_resident]
    )
    assert service.get_leases("P1") == snapshot.leases
    assert service.get_lease_memberships("P1", "L1") == [
        current_resident,
        old_past_resident,
    ]
    assert sync_run.source == "source.json"
    assert sync_run.generated_at == snapshot.generated_at
    assert sync_run.units_upserted == 1
    assert sync_run.residents_upserted == 1
    assert sync_run.move_ins == 0
    assert sync_run.move_outs == 0
    assert sync_run.skipped == 1
    assert sync_run.flagged == 0
    assert change_log.add_entry.call_count == 5


def test_run_rejects_invalid_snapshot_before_upserts():
    service, _, lakeside_client, rentlive_client = mock_sync_service()
    invalid_snapshot = normalized_snapshot(
        generated_at=datetime(2026, 12, 16, 12, 0)
    )
    lakeside_client.fetch_snapshot.return_value = {"source": "raw"}

    with patch("services.sync.normalize", return_value=invalid_snapshot):
        with pytest.raises(ValueError, match="timezone-aware"):
            service.run("source.json")

    lakeside_client.fetch_snapshot.assert_called_once_with("source.json")
    rentlive_client.upsert_units.assert_not_called()
    rentlive_client.upsert_residents.assert_not_called()


def test_upsert_units_and_residents_forward_data():
    service, _, _, rentlive_client = mock_sync_service()
    snapshot = normalized_snapshot()

    service._upsert_units("P1", snapshot.units, "run-1")
    service._upsert_residents(
        "P1", snapshot.residents, "run-1"
    )

    rentlive_client.upsert_units.assert_called_once_with(
        "P1", snapshot.units
    )
    rentlive_client.upsert_residents.assert_called_once_with(
        "P1", snapshot.residents
    )


@pytest.mark.parametrize(
    ("helper_name", "client_method", "args"),
    [
        (
            "_upsert_units",
            "upsert_units",
            ("P1", normalized_snapshot().units),
        ),
        (
            "_upsert_residents",
            "upsert_residents",
            ("P1", normalized_snapshot().residents),
        ),
    ],
)
def test_upsert_helpers_propagate_client_errors(
    helper_name,
    client_method,
    args,
):
    service, _, _, rentlive_client = mock_sync_service()
    getattr(rentlive_client, client_method).side_effect = RuntimeError(
        "client failed"
    )

    with pytest.raises(RuntimeError, match="client failed"):
        getattr(service, helper_name)(*args, "run-1")


def test_process_move_ins_records_happy_decision_and_change():
    service, change_log, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    moving_in = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        move_in_date=today,
    )
    rentlive_client.get_resident_state.return_value = ResidentState()
    rentlive_client.list_moved_in.return_value = []

    count = service._process_move_ins(
        "P1", [moving_in], today, "run-1", set()
    )

    assert count == 1
    rentlive_client.move_in.assert_called_once_with("P1", "U1", "R1")
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_IN
    )
    assert decision is not None
    assert decision.eligible is True
    assert decision.reason is None
    assert decision.run_id == "run-1"
    change = change_log.add_entry.call_args.args[0]
    assert change.run_id == "run-1"
    assert change.property_id == "P1"
    assert change.unit_remote_id == "U1"
    assert change.resident_remote_id == "R1"
    assert change.event_type == ChangeEventType.MOVED_IN
    assert change.description == (
        "Resident: Test Resident\n"
        "Property: P1\n"
        "Unit: U1\n"
        "Action: moved in"
    )


def test_process_move_ins_records_ineligible_decision_without_change():
    service, change_log, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    past_resident = resident(
        status=LeaseStatus.PAST,
        move_out_date=today,
        remote_id="R1",
    )
    rentlive_client.get_resident_state.return_value = ResidentState()
    rentlive_client.list_moved_in.return_value = []

    count = service._process_move_ins(
        "P1", [past_resident], today, "run-1", set()
    )

    assert count == 0
    rentlive_client.move_in.assert_not_called()
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_IN
    )
    assert decision is not None
    assert decision.eligible is False
    assert decision.reason == "Resident is not on a current lease"
    change_log.add_entry.assert_not_called()


def test_process_move_ins_propagates_resident_state_error():
    service, change_log, _, rentlive_client = mock_sync_service()
    rentlive_client.get_resident_state.side_effect = RuntimeError(
        "state unavailable"
    )

    with pytest.raises(RuntimeError, match="state unavailable"):
        service._process_move_ins(
            "P1",
            [
                resident(
                    status=LeaseStatus.CURRENT,
                    move_out_date=None,
                    remote_id="R1",
                )
            ],
            date(2026, 12, 16),
            "run-1",
            set(),
        )

    change_log.add_entry.assert_not_called()


def test_conflicting_eligible_move_ins_are_flagged():
    service, _, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    first = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
        move_in_date=today,
    )
    second = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R2",
        lease_remote_id="L2",
        move_in_date=today,
    )
    rentlive_client.get_resident_state.return_value = ResidentState()
    rentlive_client.list_moved_in.return_value = []
    issues: list[str] = []

    conflicting_units = service._find_conflicting_move_ins(
        "P1", [first, second], today, issues
    )

    assert conflicting_units == {"U1"}
    assert issues == [
        "Unit U1 has eligible move-ins from conflicting leases: "
        "['L1', 'L2']"
    ]


def test_conflicting_eligible_move_ins_are_marked_ineligible():
    service, change_log, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    first = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
        lease_remote_id="L1",
        move_in_date=today,
    )
    second = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R2",
        lease_remote_id="L2",
        move_in_date=today,
    )
    rentlive_client.get_resident_state.return_value = ResidentState()
    rentlive_client.list_moved_in.return_value = []

    count = service._process_move_ins(
        "P1", [first, second], today, "run-1", {"U1"}
    )

    assert count == 0
    rentlive_client.move_in.assert_not_called()
    for resident_remote_id in ("R1", "R2"):
        decision = service.get_workflow_decision(
            "P1",
            "U1",
            resident_remote_id,
            ChangeEventType.MOVED_IN,
        )
        assert decision is not None
        assert decision.eligible is False
        assert decision.reason == (
            "Multiple eligible leases on the same unit"
        )
    change_log.add_entry.assert_not_called()


def test_process_move_outs_records_happy_decision_and_change():
    service, change_log, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    moving_out = resident(
        status=LeaseStatus.PAST,
        move_out_date=today,
        remote_id="R1",
    )
    rentlive_client.get_resident_state.return_value = ResidentState(
        moved_in=True
    )

    count = service._process_move_outs(
        "P1", [moving_out], today, "run-1"
    )

    assert count == 1
    rentlive_client.move_out.assert_called_once_with("P1", "U1", "R1")
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_OUT
    )
    assert decision is not None
    assert decision.eligible is True
    assert decision.reason is None
    assert decision.run_id == "run-1"
    change = change_log.add_entry.call_args.args[0]
    assert change.event_type == ChangeEventType.MOVED_OUT
    assert change.resident_remote_id == "R1"
    assert change.description == (
        "Resident: Test Resident\n"
        "Property: P1\n"
        "Unit: U1\n"
        "Action: moved out"
    )


def test_process_move_outs_records_ineligible_decision_without_change():
    service, change_log, _, rentlive_client = mock_sync_service()
    today = date(2026, 12, 16)
    resident_not_moved_in = resident(
        status=LeaseStatus.PAST,
        move_out_date=today,
        remote_id="R1",
    )
    rentlive_client.get_resident_state.return_value = ResidentState()

    count = service._process_move_outs(
        "P1", [resident_not_moved_in], today, "run-1"
    )

    assert count == 0
    rentlive_client.move_out.assert_not_called()
    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_OUT
    )
    assert decision is not None
    assert decision.eligible is False
    assert decision.reason == "Resident has not moved in"
    change_log.add_entry.assert_not_called()


def test_process_move_outs_propagates_resident_state_error():
    service, change_log, _, rentlive_client = mock_sync_service()
    rentlive_client.get_resident_state.side_effect = RuntimeError(
        "state unavailable"
    )

    with pytest.raises(RuntimeError, match="state unavailable"):
        service._process_move_outs(
            "P1",
            [
                resident(
                    status=LeaseStatus.PAST,
                    move_out_date=date(2026, 12, 16),
                    remote_id="R1",
                )
            ],
            date(2026, 12, 16),
            "run-1",
        )

    change_log.add_entry.assert_not_called()


def test_workflow_decision_is_replaced_and_missing_returns_none():
    service = sync_service()
    resident_value = normalized_snapshot().residents[0]

    service._record_workflow_decision(
        "P1",
        resident_value,
        ChangeEventType.MOVED_IN,
        True,
        None,
        "run-1",
    )
    service._record_workflow_decision(
        "P1",
        resident_value,
        ChangeEventType.MOVED_IN,
        False,
        "Not eligible",
        "run-2",
    )

    decision = service.get_workflow_decision(
        "P1", "U1", "R1", ChangeEventType.MOVED_IN
    )
    assert decision is not None
    assert decision.eligible is False
    assert decision.reason == "Not eligible"
    assert decision.run_id == "run-2"
    assert (
        service.get_workflow_decision(
            "P1", "U1", "R1", ChangeEventType.MOVED_OUT
        )
        is None
    )


def test_record_change_propagates_change_log_error():
    service, change_log, _, _ = mock_sync_service()
    change_log.add_entry.side_effect = RuntimeError("log unavailable")

    with pytest.raises(RuntimeError, match="log unavailable"):
        service._record_change(
            "run-1",
            "P1",
            normalized_snapshot().residents[0],
            ChangeEventType.MOVED_IN,
        )


def test_finalize_run_stores_completed_run():
    service = sync_service()
    run = SyncRun(
        id="run-1",
        source="source.json",
        generated_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
    )

    service._finalize_run(cast(Any, run))

    assert service._sync_runs == [run]


def test_same_snapshot_twice_does_not_add_change_log_entries():
    change_log = ChangeLog()
    lakeside_client = Mock(spec=LakesideClient)
    lakeside_client.fetch_snapshot.return_value = {"source": "raw"}
    service = SyncService(
        change_log,
        lakeside_client,
        InMemoryClient(),
    )
    snapshot = normalized_snapshot()

    with patch("services.sync.normalize", return_value=snapshot):
        service.run("source.json")
        first_entries = change_log.get_entries()
        service.run("source.json")

    assert len(first_entries) == 4
    assert change_log.get_entries() == first_entries


def test_raw_unit_code_change_is_recorded_without_status_change():
    change_log = ChangeLog()
    rentlive_client = InMemoryClient()
    service = SyncService(
        change_log,
        cast(Any, None),
        rentlive_client,
    )
    original = normalized_snapshot().units[0]
    changed = replace(original, raw_status="V1")

    service._upsert_units("P1", [original], "run-1")
    service._upsert_units("P1", [changed], "run-2")
    service._upsert_units("P1", [changed], "run-3")

    entries = change_log.get_entries()
    assert [entry.event_type for entry in entries] == [
        ChangeEventType.UNIT_UPDATED,
        ChangeEventType.UNIT_CREATED,
    ]
    assert "raw_status" in entries[0].description


def test_resident_update_records_only_changed_fields():
    change_log = ChangeLog()
    rentlive_client = InMemoryClient()
    service = SyncService(
        change_log,
        cast(Any, None),
        rentlive_client,
    )
    original = normalized_snapshot().residents[0]
    changed = replace(original, email="updated@example.com")

    service._upsert_residents("P1", [original], "run-1")
    service._upsert_residents("P1", [changed], "run-2")
    service._upsert_residents("P1", [changed], "run-3")

    entries = change_log.get_entries()
    assert [entry.event_type for entry in entries] == [
        ChangeEventType.RESIDENT_UPDATED,
        ChangeEventType.RESIDENT_CREATED,
    ]
    assert "email" in entries[0].description


def test_lease_change_records_only_changed_fields():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    original = Lease(
        "L1", "P1", "U1", LeaseStatus.CURRENT, None, None
    )
    changed = replace(original, status=LeaseStatus.PAST)

    service._store_leases_and_memberships(
        "P1", [original], [], "run-1", []
    )
    service._store_leases_and_memberships(
        "P1", [changed], [], "run-2", []
    )
    service._store_leases_and_memberships(
        "P1", [changed], [], "run-3", []
    )

    entries = change_log.get_entries()
    assert [entry.event_type for entry in entries] == [
        ChangeEventType.LEASE_CHANGED,
        ChangeEventType.LEASE_CHANGED,
    ]
    assert entries[0].description == (
        "Lease L1 changed\nstatus: Current -> Past"
    )


def test_membership_change_records_only_changed_fields():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    original = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
    )
    changed = replace(original, effective_status=LeaseStatus.PAST)

    service._store_leases_and_memberships(
        "P1", [], [original], "run-1", []
    )
    service._store_leases_and_memberships(
        "P1", [], [changed], "run-2", []
    )
    service._store_leases_and_memberships(
        "P1", [], [changed], "run-3", []
    )

    entries = change_log.get_entries()
    assert [entry.event_type for entry in entries] == [
        ChangeEventType.LEASE_CHANGED,
        ChangeEventType.LEASE_CHANGED,
    ]
    assert entries[0].description == (
        "Lease L1 membership changed\n"
        "Resident: Test Resident\n"
        "Property: P1\n"
        "Unit: U1\n"
        "effective_status: Current -> Past"
    )


def test_membership_add_and_remove_include_resident_property_and_unit():
    change_log = ChangeLog()
    rentlive_client = Mock(spec=RentLiveClient)
    rentlive_client.get_unit = Mock(
        return_value=Unit(
            "U1",
            "P1",
            "123",
            "A",
            "1x1",
            "O1",
            UnitStatus.OCCUPIED,
        )
    )
    service = SyncService(
        change_log,
        cast(Any, None),
        rentlive_client,
    )
    service._properties["P1"] = Property(
        "P1", "Harbor View Apartments", "UTC"
    )
    lease = Lease(
        "L1", "P1", "U1", LeaseStatus.CURRENT, None, None
    )
    member = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=None,
        remote_id="R1",
    )

    service._store_leases_and_memberships(
        "P1", [lease], [member], "run-1", []
    )
    service._store_leases_and_memberships(
        "P1", [lease], [], "run-2", []
    )

    entries = change_log.get_entries()
    assert entries[0].description == (
        "Lease L1 membership removed\n"
        "Resident: Test Resident\n"
        "Property: Harbor View Apartments\n"
        "Unit: 123"
    )
    assert entries[1].description == (
        "Lease L1 membership added\n"
        "Resident: Test Resident\n"
        "Property: Harbor View Apartments\n"
        "Unit: 123"
    )


def test_flagged_issue_is_recorded_only_when_it_changes():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )

    service._record_flagged_issues("P1", ["bad record"], "run-1")
    service._record_flagged_issues("P1", ["bad record"], "run-2")
    service._record_flagged_issues("P1", [], "run-3")
    service._record_flagged_issues("P1", ["bad record"], "run-4")

    entries = change_log.get_entries()
    assert [entry.run_id for entry in entries] == ["run-4", "run-1"]


def test_flagged_resident_issue_populates_unit_and_resident():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    issue = (
        "Resident R1 on unit U1 is still moved in under lease L1, "
        "but is now associated with lease L2"
    )

    service._record_flagged_issues("P1", [issue], "run-1")

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id == "R1"
    assert entry.event_type == ChangeEventType.FLAGGED


def test_flagged_resident_issue_matches_case_insensitively():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    issue = "resident R1 on unit U1 is still moved in"

    service._record_flagged_issues("P1", [issue], "run-1")

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id == "R1"


def test_flagged_unit_issue_populates_unit_only():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    issue = (
        "Unit U1 has eligible move-ins from conflicting leases: "
        "['L1', 'L2']"
    )

    service._record_flagged_issues("P1", [issue], "run-1")

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id is None


def test_flagged_conflicting_membership_populates_unit_and_resident():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )
    issue = (
        "Conflicting lease membership records for "
        "('P1', 'L1', 'R1') on unit U1"
    )

    service._record_flagged_issues("P1", [issue], "run-1")

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id == "U1"
    assert entry.resident_remote_id == "R1"


def test_property_level_flag_has_no_unit_or_resident():
    change_log = ChangeLog()
    service = SyncService(
        change_log,
        cast(Any, None),
        cast(Any, None),
    )

    service._record_flagged_issues("P1", ["bad record"], "run-1")

    entry = change_log.get_entries()[0]
    assert entry.unit_remote_id is None
    assert entry.resident_remote_id is None
