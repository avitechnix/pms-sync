from datetime import date, datetime, timezone
from unittest.mock import Mock, patch

import pytest

from domain.models import (
    CustomerType,
    Lease,
    LeaseStatus,
    NormalizedSnapshot,
    Property,
    Resident,
    SyncRun,
    Unit,
    UnitStatus,
)
from lakeside.client import LakesideClient
from services.change_log import ChangeRecorder
from services.lease_store import LeaseStore
from services.rentlive_sync import RentLiveSync
from services.sync import SyncService
from services.workflows import WorkflowService


def resident() -> Resident:
    return Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.CURRENT,
        move_in_date=date(2026, 12, 16),
        move_out_date=None,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )


def snapshot() -> NormalizedSnapshot:
    return NormalizedSnapshot(
        generated_at=datetime(2026, 12, 16, 12, tzinfo=timezone.utc),
        property=Property("P1", "Test Property", "UTC"),
        units=[
            Unit(
                "U1",
                "P1",
                "101",
                "A",
                "1x1",
                "O1",
                UnitStatus.OCCUPIED,
            )
        ],
        leases=[
            Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None)
        ],
        residents=[resident()],
    )


def service_mocks() -> tuple[
    SyncService,
    Mock,
    Mock,
    Mock,
    Mock,
    Mock,
]:
    change_recorder = Mock(spec=ChangeRecorder)
    lakeside_client = Mock(spec=LakesideClient)
    lease_store = Mock(spec=LeaseStore)
    rentlive_sync = Mock(spec=RentLiveSync)
    workflow_service = Mock(spec=WorkflowService)
    service = SyncService(
        change_recorder,
        lakeside_client,
        lease_store,
        rentlive_sync,
        workflow_service,
    )
    return (
        service,
        change_recorder,
        lakeside_client,
        lease_store,
        rentlive_sync,
        workflow_service,
    )


def test_run_orchestrates_services_and_builds_summary():
    (
        service,
        change_recorder,
        lakeside_client,
        lease_store,
        rentlive_sync,
        workflow_service,
    ) = service_mocks()
    normalized = snapshot()
    filtered: list[Resident] = []
    lakeside_client.fetch_snapshot.return_value = {"source": "raw"}
    rentlive_sync.prepare_residents.return_value = filtered
    workflow_service.process_move_outs.return_value = 1
    workflow_service.find_conflicting_move_ins.return_value = {"U1"}
    workflow_service.process_move_ins.return_value = 2

    with (
        patch("services.sync.uuid4", return_value="run-1"),
        patch(
            "services.sync.normalizer.normalize",
            return_value=normalized,
        ) as normalize,
        patch("services.sync.validate_snapshot") as validate,
        patch(
            "services.sync.property_today",
            return_value=date(2026, 12, 16),
        ) as today,
    ):
        sync_run = service.run("source.json")

    normalize.assert_called_once()
    normalize_args = normalize.call_args.args
    assert normalize_args[0] == {"source": "raw"}
    assert normalize_args[1] == []
    validate.assert_called_once_with(normalized)
    lakeside_client.fetch_snapshot.assert_called_once_with("source.json")
    rentlive_sync.upsert_units.assert_called_once_with(
        "P1", normalized.units, "run-1"
    )
    rentlive_sync.prepare_residents.assert_called_once_with(
        "P1",
        normalized.residents,
        date(2026, 12, 16),
        normalize_args[1],
    )
    rentlive_sync.upsert_residents.assert_called_once_with(
        "P1", filtered, "run-1"
    )
    lease_store.store_leases_and_memberships.assert_called_once_with(
        normalized.property,
        normalized.leases,
        normalized.residents,
        "run-1",
        normalize_args[1],
    )
    workflow_service.process_move_outs.assert_called_once_with(
        "P1",
        normalized.property,
        filtered,
        date(2026, 12, 16),
        "run-1",
    )
    workflow_service.find_conflicting_move_ins.assert_called_once_with(
        "P1",
        filtered,
        date(2026, 12, 16),
        normalize_args[1],
    )
    workflow_service.process_move_ins.assert_called_once_with(
        "P1",
        normalized.property,
        filtered,
        date(2026, 12, 16),
        "run-1",
        {"U1"},
    )
    change_recorder.record_flagged_issues.assert_called_once_with(
        "P1", normalize_args[1], "run-1"
    )
    assert today.call_count == 4
    assert sync_run == SyncRun(
        id="run-1",
        source="source.json",
        generated_at=normalized.generated_at,
        ran_at=sync_run.ran_at,
        units_upserted=1,
        residents_upserted=0,
        move_ins=2,
        move_outs=1,
        skipped=1,
        flagged=0,
    )
    assert service.get_sync_runs() == [sync_run]
    assert service.get_property("P1") == normalized.property
    assert service.get_properties() == [normalized.property]


def test_run_rejects_invalid_snapshot_before_service_calls():
    (
        service,
        _,
        lakeside_client,
        lease_store,
        rentlive_sync,
        workflow_service,
    ) = service_mocks()
    normalized = snapshot()
    lakeside_client.fetch_snapshot.return_value = {"source": "raw"}

    with (
        patch(
            "services.sync.normalizer.normalize",
            return_value=normalized,
        ),
        patch(
            "services.sync.validate_snapshot",
            side_effect=ValueError("invalid snapshot"),
        ),
    ):
        with pytest.raises(ValueError, match="invalid snapshot"):
            service.run("source.json")

    rentlive_sync.upsert_units.assert_not_called()
    rentlive_sync.prepare_residents.assert_not_called()
    lease_store.store_leases_and_memberships.assert_not_called()
    workflow_service.process_move_outs.assert_not_called()


def test_get_sync_runs_returns_newest_first():
    service, _, _, _, _, _ = service_mocks()
    older = SyncRun(
        id="older",
        source="old",
        generated_at=datetime(2026, 12, 15, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    )
    newer = SyncRun(
        id="newer",
        source="new",
        generated_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 16, 12, tzinfo=timezone.utc),
    )

    service._finalize_run(older)
    service._finalize_run(newer)

    assert service.get_sync_runs() == [newer, older]


def test_get_property_returns_none_for_unknown_property():
    service, _, _, _, _, _ = service_mocks()

    assert service.get_property("missing") is None
