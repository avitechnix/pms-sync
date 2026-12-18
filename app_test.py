from datetime import date, datetime, timezone
from unittest.mock import Mock, call, patch

from domain.models import (
    ChangeEventType,
    ChangeLogEntry,
    CustomerType,
    Lease,
    LeaseStatus,
    Property,
    Resident,
    ResidentState,
    SyncRun,
    Unit,
    UnitStatus,
    WorkflowDecision,
)
from services.change_log import ChangeLog
from app import app, main


def test_main_prints_changes_and_issue_count(capsys):
    summary = SyncRun(
        id="run-1",
        source="data.json",
        generated_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
        units_upserted=1,
        residents_upserted=2,
        move_ins=1,
        move_outs=0,
        skipped=1,
        flagged=2,
    )
    change = ChangeLogEntry(
        run_id="run-1",
        property_id="P1",
        recorded_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
        event_type=ChangeEventType.MOVED_IN,
        unit_remote_id="U1",
        resident_remote_id="R1",
        description="Resident moved in",
    )
    change_log_client = Mock(spec=ChangeLog)
    change_log_client.get_entries.return_value = [change]

    with (
        patch("app.change_log.ChangeLog", return_value=change_log_client),
        patch("app.sync.SyncService") as sync_service_class,
    ):
        sync_service_class.return_value.run.return_value = summary
        result = main(["data.json"])

    captured = capsys.readouterr()
    assert result == 0
    assert "Synchronization run run-1 completed" in captured.out
    assert "Data file: data.json" in captured.out
    assert "Issues encountered: 2" in captured.out
    assert "Changes made:" in captured.out
    assert "Moved in" in captured.out
    assert "resident=R1" in captured.out
    sync_service_class.return_value.run.assert_called_once_with("data.json")


def test_change_log_creation_entries_include_resident_and_unit_details():
    unit = Unit(
        "U1",
        "P1",
        "101",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )
    resident = Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.CURRENT,
        move_in_date=date(2026, 12, 16),
        move_out_date=None,
        first_name="Alice",
        last_name="Nguyen",
        email="alice@example.com",
        phone="555-0100",
        customer_type=CustomerType.PRIMARY,
    )
    state = Mock()
    state.rentlive_client.get_unit.return_value = unit
    state.rentlive_client.get_resident.return_value = resident
    state.sync_service.get_property.return_value = Property(
        "P1", "Test", "UTC"
    )
    state.change_log_client.get_entries.return_value = [
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(
                2026, 12, 16, 12, 1, tzinfo=timezone.utc
            ),
            event_type=ChangeEventType.RESIDENT_CREATED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Resident created",
        ),
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(
                2026, 12, 16, 12, 0, tzinfo=timezone.utc
            ),
            event_type=ChangeEventType.UNIT_CREATED,
            unit_remote_id="U1",
            description="Unit 101 created",
        ),
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/api/change-log/P1")

    assert response.status_code == 200
    resident_change, unit_change = response.get_json()["change_log"]
    assert resident_change["description"] == (
        "Resident created\n"
        "Resident details\n"
        "Property Id: P1\n"
        "Unit Remote Id: U1\n"
        "Remote Id: R1\n"
        "Lease Remote Id: L1\n"
        "Effective Status: Current\n"
        "Move In Date: 2026-12-16\n"
        "Move Out Date: None\n"
        "First Name: Alice\n"
        "Last Name: Nguyen\n"
        "Email: alice@example.com\n"
        "Phone: 555-0100\n"
        "Customer Type: Primary\n"
        "Unit details\n"
        "Property Id: P1\n"
        "Remote Id: U1\n"
        "Number: 101\n"
        "Building: A\n"
        "Floorplan: 1x1\n"
        "Raw Status: O1\n"
        "Status: Occupied"
    )
    assert unit_change["description"] == (
        "Unit 101 created\n"
        "Unit details\n"
        "Property Id: P1\n"
        "Remote Id: U1\n"
        "Number: 101\n"
        "Building: A\n"
        "Floorplan: 1x1\n"
        "Raw Status: O1\n"
        "Status: Occupied"
    )


def test_main_reports_synchronization_errors(capsys):
    with patch("app.sync.SyncService") as sync_service_class:
        sync_service_class.return_value.run.side_effect = ValueError(
            "invalid snapshot"
        )
        result = main(["bad.json"])

    captured = capsys.readouterr()
    assert result == 1
    assert "Synchronization failed: invalid snapshot" in captured.err


def test_main_runs_multiple_snapshots_in_order(capsys):
    first_summary = SyncRun(
        id="run-1",
        source="day1.json",
        generated_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
    )
    second_summary = SyncRun(
        id="run-2",
        source="day2.json",
        generated_at=datetime(2026, 12, 17, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 17, 12, 1, tzinfo=timezone.utc),
    )
    change_log_client = Mock(spec=ChangeLog)
    change_log_client.get_entries.return_value = []

    with (
        patch("app.change_log.ChangeLog", return_value=change_log_client),
        patch("app.sync.SyncService") as sync_service_class,
    ):
        sync_service_class.return_value.run.side_effect = [
            first_summary,
            second_summary,
        ]
        result = main(["day1.json", "day2.json"])

    captured = capsys.readouterr()
    assert result == 0
    assert sync_service_class.return_value.run.call_args_list == [
        call("day1.json"),
        call("day2.json"),
    ]
    assert "Data file: day1.json" in captured.out
    assert "Data file: day2.json" in captured.out
    assert captured.out.count("Synchronization run") == 2


def test_api_runs_returns_run_history():
    summary = SyncRun(
        id="run-1",
        source="candidates/data/day1.json",
        generated_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        ran_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
        units_upserted=17,
    )
    state = Mock()
    state.sync_service.get_sync_runs.return_value = [summary]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/api/runs")

    assert response.status_code == 200
    assert response.get_json()["runs"][0]["id"] == "run-1"
    assert response.get_json()["runs"][0]["units_upserted"] == 17


def test_api_runs_rejects_data_outside_candidate_directory():
    state = Mock()
    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().post(
            "/api/runs",
            json={"data_file": "../other.json"},
        )

    assert response.status_code == 400
    assert "candidates/data" in response.get_json()["error"]
    state.sync_service.run.assert_not_called()


def test_api_unit_detail_returns_unit_leases_and_change_log():
    unit = Unit(
        "U1",
        "P1",
        "101",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )
    state = Mock()
    state.rentlive_client.get_unit.return_value = unit
    state.rentlive_client.list_moved_in.return_value = []
    state.sync_service.get_property.return_value = Property(
        "P1", "Test", "UTC"
    )
    state.lease_store.get_leases.return_value = []
    state.change_log_client.get_entries.return_value = [
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(
                2026, 12, 16, 12, 1, tzinfo=timezone.utc
            ),
            event_type=ChangeEventType.FLAGGED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Relevant unit flag",
        )
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/api/units/P1/U1")

    assert response.status_code == 200
    assert response.get_json()["unit"]["raw_status"] == "O1"
    assert response.get_json()["unit"]["status"] == "Occupied"
    assert response.get_json()["change_log"][0]["description"] == (
        "Relevant unit flag"
    )


def test_api_unit_detail_explains_historical_unsynchronized_member():
    unit = Unit(
        "U1",
        "P1",
        "101",
        "A",
        "1x1",
        "O1",
        UnitStatus.OCCUPIED,
    )
    historical = Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.PAST,
        move_in_date=date(2026, 10, 1),
        move_out_date=date(2026, 10, 2),
        first_name="Historical",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )
    lease = Lease(
        "L1",
        "P1",
        "U1",
        LeaseStatus.PAST,
        date(2026, 10, 1),
        date(2026, 10, 2),
    )
    state = Mock()
    state.rentlive_client.get_unit.return_value = unit
    state.rentlive_client.get_resident.return_value = None
    state.rentlive_client.list_moved_in.return_value = []
    state.sync_service.get_property.return_value = Property(
        "P1", "Test", "UTC"
    )
    state.lease_store.get_leases.return_value = [lease]
    state.lease_store.get_lease_memberships.return_value = [historical]
    state.change_log_client.get_entries.return_value = []

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/api/units/P1/U1")

    assert response.status_code == 200
    member = response.get_json()["leases"][0]["residents"][0]
    assert member["remote_id"] == "R1"
    assert member["synchronized"] is False
    assert member["synchronization_reason"] == (
        "Historical lease member was not upserted into RentLive"
    )


def test_api_resident_detail_returns_workflow_rejection_reason():
    resident = Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.CURRENT,
        move_in_date=None,
        move_out_date=None,
        first_name="Alice",
        last_name="Nguyen",
        email="alice@example.com",
        phone="555-0100",
        customer_type=CustomerType.PRIMARY,
    )
    state = Mock()
    state.rentlive_client.get_resident.return_value = resident
    state.rentlive_client.get_resident_state.return_value = ResidentState()
    state.sync_service.get_property.return_value = Property(
        "P1", "Test", "UTC"
    )
    state.workflow_service.get_workflow_decision.side_effect = [
        WorkflowDecision(
            eligible=False,
            reason="Resident does not have a move-in date",
            run_id="run-1",
        ),
        WorkflowDecision(
            eligible=False,
            reason="Resident has not moved in",
            run_id="run-1",
        ),
    ]
    state.change_log_client.get_entries.return_value = [
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(
                2026, 12, 16, 12, 1, tzinfo=timezone.utc
            ),
            event_type=ChangeEventType.FLAGGED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Relevant resident flag",
        )
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get(
            "/api/residents/P1/U1/R1"
        )

    assert response.status_code == 200
    assert response.get_json()["moved_in"] is False
    assert response.get_json()["workflow_decisions"]["move_in"]["reason"] == (
        "Resident does not have a move-in date"
    )
    assert response.get_json()["change_log"][0]["description"] == (
        "Relevant resident flag"
    )
