from datetime import date, datetime, timezone
from unittest.mock import Mock, call, patch

import pytest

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
from app import app, create_application_state, main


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
    state.sync_service.get_property.return_value = Property("P1", "Test", "UTC")
    state.change_log_client.get_entries.return_value = [
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
            event_type=ChangeEventType.RESIDENT_CREATED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Resident created",
        ),
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
            event_type=ChangeEventType.UNIT_CREATED,
            unit_remote_id="U1",
            description="Unit 101 created",
        ),
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/v1/properties/P1/changes")

    assert response.status_code == 200
    resident_change, unit_change = response.get_json()["changes"]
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
        response = app.test_client().get("/v1/runs")

    assert response.status_code == 200
    assert response.get_json()["runs"][0]["name"] == "runs/run-1"
    assert response.get_json()["runs"][0]["unitsUpserted"] == 17


def test_api_runs_rejects_data_outside_candidate_directory():
    state = Mock()
    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().post(
            "/v1/runs",
            json={"snapshot": "snapshots/../other"},
        )

    assert response.status_code == 400
    assert response.get_json()["error"]["status"] == "INVALID_ARGUMENT"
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
    state.sync_service.get_property.return_value = Property("P1", "Test", "UTC")
    state.lease_store.get_leases.return_value = []
    state.change_log_client.get_entries.return_value = [
        ChangeLogEntry(
            run_id="run-1",
            property_id="P1",
            recorded_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
            event_type=ChangeEventType.FLAGGED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Relevant unit flag",
        )
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/v1/properties/P1/units/U1")

    assert response.status_code == 200
    assert response.get_json()["rawStatus"] == "O1"
    assert response.get_json()["status"] == "Occupied"
    assert response.get_json()["changes"][0]["description"] == (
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
    state.sync_service.get_property.return_value = Property("P1", "Test", "UTC")
    state.lease_store.get_leases.return_value = [lease]
    state.lease_store.get_lease_memberships.return_value = [historical]
    state.change_log_client.get_entries.return_value = []

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get("/v1/properties/P1/units/U1")

    assert response.status_code == 200
    member = response.get_json()["leases"][0]["residents"][0]
    assert member["remoteId"] == "R1"
    assert member["synchronized"] is False
    assert member["synchronizationReason"] == (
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
    state.sync_service.get_property.return_value = Property("P1", "Test", "UTC")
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
            recorded_at=datetime(2026, 12, 16, 12, 1, tzinfo=timezone.utc),
            event_type=ChangeEventType.FLAGGED,
            unit_remote_id="U1",
            resident_remote_id="R1",
            description="Relevant resident flag",
        )
    ]

    with patch.dict(app.extensions, {"sync_state": state}):
        response = app.test_client().get(
            "/v1/properties/P1/units/U1/residents/R1"
        )

    assert response.status_code == 200
    assert response.get_json()["movedIn"] is False
    assert response.get_json()["workflowDecisions"]["moveIn"]["reason"] == (
        "Resident does not have a move-in date"
    )
    assert response.get_json()["changes"][0]["description"] == (
        "Relevant resident flag"
    )


@pytest.fixture
def client():
    with patch.dict(app.extensions, {"sync_state": create_application_state()}):
        yield app.test_client()


def test_create_run_and_follow_resource_names(client):
    snapshot = client.get("/v1/snapshots").json["snapshots"][0]
    assert snapshot == {"name": "snapshots/day1", "displayName": "day1.json"}
    assert client.get("/v1/" + snapshot["name"]).json == snapshot

    response = client.post("/v1/runs", json={"snapshot": snapshot["name"]})
    assert response.status_code == 200
    run = response.json
    assert run["name"].startswith("runs/")
    assert run["snapshot"] == snapshot["name"]
    assert run["generatedAt"].endswith("Z")
    assert client.get("/v1/" + run["name"]).json == run
    assert run["changes"][0]["run"] == run["name"]

    prop = client.get("/v1/properties").json["properties"][0]
    assert prop["displayName"] == "Harbor View Apartments"
    assert client.get("/v1/" + prop["name"]).json == prop
    parent = "/v1/" + prop["name"]
    units = client.get(parent + "/units").json["units"]
    assert client.get("/v1/properties/-/units").json["units"] == units
    unit = client.get("/v1/" + units[0]["name"]).json
    assert unit["name"] == "properties/100/units/5001"
    residents = client.get("/v1/" + unit["name"] + "/residents").json[
        "residents"
    ]
    resident = client.get("/v1/" + residents[0]["name"]).json
    assert resident["name"].startswith(unit["name"] + "/residents/")
    assert resident["firstName"] == "Alice"
    change = client.get(parent + "/changes").json["changes"][0]
    assert change == run["changes"][0]
    assert client.get("/v1/" + change["name"]).json == change


def test_page_tokens_track_changes_across_runs_and_allow_size_changes(client):
    path = "/v1/properties/100/changes"
    changes = client.post("/v1/runs", json={"snapshot": "snapshots/day1"}).json[
        "changes"
    ]
    first = client.get(path, query_string={"pageSize": 0}).json
    assert first["changes"] == changes[:50]
    token = first["nextPageToken"]
    assert (
        client.get("/v1/runs", query_string={"pageToken": token}).status_code
        == 400
    )
    assert (
        client.post("/v1/runs", json={"snapshot": "snapshots/day2"}).status_code
        == 200
    )
    rest = client.get(
        path, query_string={"pageSize": 5000, "pageToken": token}
    ).json
    assert "nextPageToken" not in rest
    assert [c["name"] for c in rest["changes"]] == [
        c["name"] for c in changes[50:]
    ]


@pytest.mark.parametrize(
    "query",
    ["pageSize=-1", "pageSize=abc", "pageToken=bad", "pageSize=1&pageSize=2"],
)
def test_invalid_pagination(client, query):
    response = client.get("/v1/snapshots?" + query)
    assert response.status_code == 400
    assert response.json["error"]["status"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        {"snapshot": 1},
        {"snapshot": "day1.json"},
        {"snapshot": "snapshots/.."},
    ],
)
def test_create_run_requires_snapshot_resource_name(client, payload):
    response = client.post("/v1/runs", json=payload)
    assert response.status_code == 400
    assert response.json["error"]["status"] == "INVALID_ARGUMENT"
    assert client.get("/v1/runs").json == {"runs": []}


@pytest.mark.parametrize(
    "path",
    [
        "runs/unknown",
        "snapshots/missing",
        "properties/P1/units",
        "properties/P1/units/U1",
        "properties/P1/units/U1/residents/R1",
        "properties/P1/changes",
        "unknown",
    ],
)
def test_not_found_error_format(client, path):
    response = client.get("/v1/" + path)
    assert response.status_code == 404
    error = response.json["error"]
    assert error["code"] == 404
    assert error["status"] == "NOT_FOUND"
    assert error["message"]
    info = error["details"][0]
    assert info["@type"] == "type.googleapis.com/google.rpc.ErrorInfo"
    assert info["reason"]
    assert info["domain"] == "pms-sync"
