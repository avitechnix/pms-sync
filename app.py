import argparse
import hmac
import re
import secrets
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from domain.models import (
    ChangeEventType,
    ChangeLogEntry,
    Lease,
    Property,
    Resident,
    SyncRun,
    Unit,
)
from lakeside import file_client
from rentlive import in_memory
from rentlive.client import RentLiveError
from services import change_log

# Keep the reorganized service modules importable by their legacy names.
sys.modules["change_log"] = change_log

from services import workflows

sys.modules["workflows"] = workflows

from services import lease_store
from services import rentlive_sync

sys.modules["rentlive_sync"] = rentlive_sync

from services import sync

app = Flask(__name__)


@dataclass
class ApplicationState:
    change_log_client: change_log.ChangeLog
    lakeside_client: file_client.LakesideFileClient
    rentlive_client: in_memory.InMemoryClient
    sync_service: sync.SyncService
    lease_store: lease_store.LeaseStore
    workflow_service: workflows.WorkflowService


def create_application_state() -> ApplicationState:
    """Create one shared in-memory application state."""
    change_log_client = change_log.ChangeLog()
    lakeside_client = file_client.LakesideFileClient()
    rentlive_client = in_memory.InMemoryClient()
    change_recorder = change_log.ChangeRecorder(change_log_client)
    lease_store_service = lease_store.LeaseStore(
        change_recorder, rentlive_client
    )
    rentlive_sync_service = rentlive_sync.RentLiveSync(
        rentlive_client, change_recorder
    )
    workflow_service = workflows.WorkflowService(
        rentlive_client, rentlive_client, change_recorder
    )
    sync_service = sync.SyncService(
        change_recorder,
        lakeside_client,
        lease_store_service,
        rentlive_sync_service,
        workflow_service,
    )
    return ApplicationState(
        change_log_client,
        lakeside_client,
        rentlive_client,
        sync_service,
        lease_store_service,
        workflow_service,
    )


application_state = create_application_state()
app.extensions["sync_state"] = application_state


def _get_state() -> ApplicationState:
    return app.extensions["sync_state"]


def _serialize_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _serialize_property(property_model: Property) -> dict:
    return {
        "remoteId": property_model.remote_id,
        "name": f"properties/{property_model.remote_id}",
        "displayName": property_model.name,
        "timezone": property_model.timezone,
    }


def _serialize_run(summary: SyncRun) -> dict:
    return {
        "name": f"runs/{summary.id}",
        "snapshot": f"snapshots/{Path(summary.source).stem}",
        "generatedAt": _serialize_datetime(summary.generated_at),
        "ranAt": _serialize_datetime(summary.ran_at),
        "unitsUpserted": summary.units_upserted,
        "residentsUpserted": summary.residents_upserted,
        "moveIns": summary.move_ins,
        "moveOuts": summary.move_outs,
        "skipped": summary.skipped,
        "flagged": summary.flagged,
    }


def _unit_fields(unit: Unit) -> dict:
    return {
        "property_id": unit.property_id,
        "remote_id": unit.remote_id,
        "number": unit.number,
        "building": unit.building,
        "floorplan": unit.floorplan,
        "raw_status": unit.raw_status,
        "status": unit.status.value,
    }


def _resident_fields(resident: Resident) -> dict:
    return {
        "property_id": resident.property_id,
        "unit_remote_id": resident.unit_remote_id,
        "remote_id": resident.remote_id,
        "lease_remote_id": resident.lease_remote_id,
        "effective_status": resident.effective_status.value,
        "move_in_date": (
            resident.move_in_date.isoformat() if resident.move_in_date else None
        ),
        "move_out_date": (
            resident.move_out_date.isoformat()
            if resident.move_out_date
            else None
        ),
        "first_name": resident.first_name,
        "last_name": resident.last_name,
        "email": resident.email,
        "phone": resident.phone,
        "customer_type": resident.customer_type.value,
    }


def _json_fields(fields: dict) -> dict:
    """Convert the fields used for human-readable log details to JSON keys."""
    result = {}
    for key, value in fields.items():
        first, *rest = key.split("_")
        result[first + "".join(word.capitalize() for word in rest)] = value
    return result


def _serialize_unit(unit: Unit) -> dict:
    return {
        "name": f"properties/{unit.property_id}/units/{unit.remote_id}",
        **_json_fields(_unit_fields(unit)),
    }


def _serialize_resident(resident: Resident) -> dict:
    return {
        "name": (
            f"properties/{resident.property_id}/units/{resident.unit_remote_id}"
            f"/residents/{resident.remote_id}"
        ),
        **_json_fields(_resident_fields(resident)),
    }


def _serialize_lease(lease: Lease) -> dict:
    return {
        "remoteId": lease.remote_id,
        "propertyId": lease.property_id,
        "unitRemoteId": lease.unit_remote_id,
        "status": lease.status.value,
        "startDate": (
            lease.start_date.isoformat() if lease.start_date else None
        ),
        "endDate": lease.end_date.isoformat() if lease.end_date else None,
    }


def _format_change_details(title: str, details: dict) -> str:
    lines = [title]
    for name, value in details.items():
        label = name.replace("_", " ").title()
        lines.append(f"{label}: {value}")
    return "\n".join(lines)


def _serialize_change(
    change_id: int,
    entry: ChangeLogEntry,
    state: ApplicationState,
) -> dict:
    description = entry.description or ""

    if entry.event_type == ChangeEventType.UNIT_CREATED:
        if entry.unit_remote_id is not None:
            unit = state.rentlive_client.get_unit(
                entry.property_id,
                entry.unit_remote_id,
            )
            if unit is not None:
                description = "\n".join(
                    [
                        description,
                        _format_change_details(
                            "Unit details",
                            _unit_fields(unit),
                        ),
                    ]
                )

    if entry.event_type == ChangeEventType.RESIDENT_CREATED:
        if (
            entry.unit_remote_id is not None
            and entry.resident_remote_id is not None
        ):
            resident = state.rentlive_client.get_resident(
                entry.property_id,
                entry.unit_remote_id,
                entry.resident_remote_id,
            )
            if resident is not None:
                description = "\n".join(
                    [
                        description,
                        _format_change_details(
                            "Resident details",
                            _resident_fields(resident),
                        ),
                    ]
                )

        if entry.unit_remote_id is not None:
            unit = state.rentlive_client.get_unit(
                entry.property_id,
                entry.unit_remote_id,
            )
            if unit is not None:
                description = "\n".join(
                    [
                        description,
                        _format_change_details(
                            "Unit details",
                            _unit_fields(unit),
                        ),
                    ]
                )

    return {
        "name": f"properties/{entry.property_id}/changes/{change_id}",
        "run": f"runs/{entry.run_id}",
        "propertyId": entry.property_id,
        "recordedAt": _serialize_datetime(entry.recorded_at),
        "eventType": entry.event_type.value,
        "unitRemoteId": entry.unit_remote_id,
        "residentRemoteId": entry.resident_remote_id,
        "description": description,
    }


def _change_entries(
    state: ApplicationState,
    property_id: str | None = None,
    *,
    run_id: str | None = None,
    unit_remote_id: str | None = None,
    resident_remote_id: str | None = None,
) -> list[tuple[int, ChangeLogEntry]]:
    # The log is append-only and returned newest first. Number from the oldest
    # before filtering so names remain stable across runs and detail views.
    entries = state.change_log_client.get_entries()
    return [
        (len(entries) - index, entry)
        for index, entry in enumerate(entries)
        if (property_id is None or entry.property_id == property_id)
        and (run_id is None or entry.run_id == run_id)
        and (unit_remote_id is None or entry.unit_remote_id == unit_remote_id)
        and (
            resident_remote_id is None
            or entry.resident_remote_id == resident_remote_id
        )
    ]


def _candidate_snapshot_paths() -> list[Path]:
    directory = Path(app.root_path) / "candidates" / "data"
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"))


def _snapshots() -> dict[str, Path]:
    return {
        f"snapshots/{path.stem}": path
        for path in _candidate_snapshot_paths()
        if path.is_file() and not path.is_symlink()
    }


def _serialize_snapshot(path: Path) -> dict:
    return {"name": f"snapshots/{path.stem}", "displayName": path.name}


def _error(code: int, status: str, message: str, reason: str, **metadata: str):
    return (
        jsonify(
            error={
                "code": code,
                "status": status,
                "message": message,
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "domain": "pms-sync",
                        "reason": reason,
                        "metadata": metadata,
                    }
                ],
            }
        ),
        code,
    )


def _not_found(resource: str):
    return _error(
        404,
        "NOT_FOUND",
        f"{resource} not found.",
        f"{resource.upper()}_NOT_FOUND",
    )


@app.errorhandler(HTTPException)
def http_error(error):
    if not request.path.startswith("/v1/"):
        return error
    status = {404: "NOT_FOUND", 405: "UNIMPLEMENTED", 500: "INTERNAL"}.get(
        error.code, "INVALID_ARGUMENT"
    )
    response = error.get_response()
    body, _ = _error(
        error.code,
        status,
        error.description,
        error.name.upper().replace(" ", "_"),
    )
    response.data = body.data
    response.content_type = body.content_type
    return response


# Cursors live as long as the in-memory service. Bind them to both the
# collection and the last resource so new runs do not shift later pages.
_PAGE_KEY = secrets.token_bytes(32)


def _page(collection, items, serialize, *, identity=None):
    """List 50 resources by default, up to 1000 per request."""
    args = request.args
    if any(
        k not in {"pageSize", "pageToken"} or len(args.getlist(k)) != 1
        for k in args
    ):
        return _error(
            400,
            "INVALID_ARGUMENT",
            "Expected pageSize and pageToken only once.",
            "INVALID_QUERY",
        )
    size = args.get("pageSize", "0")
    if not size.isascii() or not size.isdecimal() or len(size) > 10:
        return _error(
            400,
            "INVALID_ARGUMENT",
            "pageSize must be a nonnegative integer.",
            "INVALID_PAGE_SIZE",
        )
    limit = min(int(size) or 50, 1000)
    token = args.get("pageToken")

    def cursor(item):
        key = identity(item) if identity else serialize(item)["name"]
        return hmac.digest(
            _PAGE_KEY, f"{request.path}:{key}".encode(), "sha256"
        ).hex()

    start = 0
    if token:
        for start, item in enumerate(items, 1):
            if cursor(item) == token:
                break
        else:
            return _error(
                400,
                "INVALID_ARGUMENT",
                "Invalid pageToken.",
                "INVALID_PAGE_TOKEN",
            )
    page = items[start : start + limit]
    result: dict[str, object] = {collection: [serialize(item) for item in page]}
    if start + limit < len(items):
        result["nextPageToken"] = cursor(page[-1])
    return jsonify(result)


@app.route("/")
def home_page():
    return render_template("runs.html")


@app.route("/units")
def units_page():
    return render_template("units.html")


@app.route("/units/<property_id>/<unit_id>")
def unit_page(property_id: str, unit_id: str):
    return render_template(
        "unit_detail.html",
        property_id=property_id,
        unit_id=unit_id,
    )


@app.route("/residents/<property_id>/<unit_id>/<resident_id>")
def resident_page(
    property_id: str,
    unit_id: str,
    resident_id: str,
):
    return render_template(
        "resident_detail.html",
        property_id=property_id,
        unit_id=unit_id,
        resident_id=resident_id,
    )


@app.route("/change-log/<property_id>")
def change_log_page(property_id: str):
    return render_template(
        "change_log.html",
        property_id=property_id,
    )


@app.get("/v1/snapshots")
def api_snapshots():
    return _page("snapshots", list(_snapshots().values()), _serialize_snapshot)


@app.get("/v1/snapshots/<snapshot_id>")
def api_snapshot(snapshot_id: str):
    path = _snapshots().get(f"snapshots/{snapshot_id}")
    return (
        jsonify(_serialize_snapshot(path)) if path else _not_found("Snapshot")
    )


@app.post("/v1/runs")
def api_create_run():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or set(payload) != {"snapshot"}:
        return _error(
            400,
            "INVALID_ARGUMENT",
            "Provide a JSON object with a snapshot field.",
            "INVALID_RUN",
        )
    snapshot = payload["snapshot"]
    if (
        not isinstance(snapshot, str)
        or not re.fullmatch(r"snapshots/[^/\\]+", snapshot)
        or snapshot in {"snapshots/.", "snapshots/.."}
    ):
        return _error(
            400,
            "INVALID_ARGUMENT",
            "Expected snapshots/{snapshot}.",
            "INVALID_SNAPSHOT_NAME",
        )
    path = _snapshots().get(snapshot)
    if path is None:
        return _not_found("Snapshot")
    try:
        summary = _get_state().sync_service.run(str(path.resolve()))
    except ValueError as error:
        return _error(
            400,
            "INVALID_ARGUMENT",
            str(error),
            "INVALID_SNAPSHOT",
            detail=str(error),
        )
    except RentLiveError as error:
        return _error(
            409, "ABORTED", str(error), "SYNC_ABORTED", detail=str(error)
        )
    except OSError:
        return _error(
            500, "INTERNAL", "Could not read snapshot.", "SNAPSHOT_READ_FAILED"
        )
    return jsonify(_run_detail(summary))


def _run_detail(summary: SyncRun):
    state = _get_state()
    return {
        **_serialize_run(summary),
        "changes": [
            _serialize_change(number, entry, state)
            for number, entry in _change_entries(state, run_id=summary.id)
        ],
    }


@app.get("/v1/runs")
def api_runs():
    return _page(
        "runs", _get_state().sync_service.get_sync_runs(), _serialize_run
    )


@app.get("/v1/runs/<run_id>")
def api_run(run_id: str):
    for run in _get_state().sync_service.get_sync_runs():
        if run.id == run_id:
            return jsonify(_run_detail(run))
    return _not_found("Run")


@app.get("/v1/properties")
def api_properties():
    return _page(
        "properties",
        _get_state().sync_service.get_properties(),
        _serialize_property,
    )


@app.get("/v1/properties/<property_id>")
def api_property(property_id: str):
    model = _get_state().sync_service.get_property(property_id)
    return (
        jsonify(_serialize_property(model)) if model else _not_found("Property")
    )


@app.get("/v1/properties/<property_id>/units")
def api_units(property_id: str):
    state = _get_state()
    if (
        property_id != "-"
        and state.sync_service.get_property(property_id) is None
    ):
        return _not_found("Property")
    units = state.rentlive_client.list_units(
        None if property_id == "-" else property_id
    )
    return _page("units", units, _serialize_unit)


@app.get("/v1/properties/<property_id>/units/<unit_id>")
def api_unit_detail(property_id: str, unit_id: str):
    state = _get_state()
    unit = state.rentlive_client.get_unit(property_id, unit_id)
    if unit is None:
        return _not_found("Unit")

    property_model = state.sync_service.get_property(property_id)
    leases = state.lease_store.get_leases(property_id, unit_id)
    moved_in = state.rentlive_client.list_moved_in(property_id, unit_id)
    moved_in_residents = []
    for moved_in_record in moved_in:
        resident = state.rentlive_client.get_resident(
            property_id,
            unit_id,
            moved_in_record.resident_remote_id,
        )
        if resident is not None:
            moved_in_residents.append(
                {
                    "resident": _serialize_resident(resident),
                    "leaseRemoteId": moved_in_record.lease_remote_id,
                }
            )

    lease_data = []
    for lease in leases:
        lease_members = []
        for resident in state.lease_store.get_lease_memberships(
            property_id, lease.remote_id
        ):
            rentlive_resident = state.rentlive_client.get_resident(
                property_id,
                resident.unit_remote_id,
                resident.remote_id,
            )
            lease_members.append(
                {
                    **_serialize_resident(resident),
                    "synchronized": rentlive_resident is not None,
                    "synchronizationReason": (
                        None
                        if rentlive_resident is not None
                        else (
                            "Historical lease member was not upserted "
                            "into RentLive"
                        )
                    ),
                }
            )
        lease_data.append(
            {
                **_serialize_lease(lease),
                "residents": lease_members,
            }
        )

    return jsonify(
        {
            "property": (
                _serialize_property(property_model) if property_model else None
            ),
            **_serialize_unit(unit),
            "leases": lease_data,
            "movedIn": moved_in_residents,
            "changes": [
                _serialize_change(change_id, entry, state)
                for change_id, entry in _change_entries(
                    state, property_id, unit_remote_id=unit_id
                )
            ],
        }
    )


@app.get("/v1/properties/<property_id>/units/<unit_id>/residents")
def api_residents(property_id: str, unit_id: str):
    client = _get_state().rentlive_client
    if client.get_unit(property_id, unit_id) is None:
        return _not_found("Unit")
    return _page(
        "residents",
        client.list_residents(property_id, unit_id),
        _serialize_resident,
    )


@app.get("/v1/properties/<property_id>/units/<unit_id>/residents/<resident_id>")
def api_resident_detail(
    property_id: str,
    unit_id: str,
    resident_id: str,
):
    state = _get_state()
    resident = state.rentlive_client.get_resident(
        property_id, unit_id, resident_id
    )
    if resident is None:
        return _not_found("Resident")

    property_model = state.sync_service.get_property(property_id)
    resident_state = state.rentlive_client.get_resident_state(
        property_id, unit_id, resident_id
    )
    move_in_decision = state.workflow_service.get_workflow_decision(
        property_id,
        unit_id,
        resident_id,
        ChangeEventType.MOVED_IN,
    )
    move_out_decision = state.workflow_service.get_workflow_decision(
        property_id,
        unit_id,
        resident_id,
        ChangeEventType.MOVED_OUT,
    )

    def serialize_decision(decision):
        if decision is None:
            return None
        return {
            "eligible": decision.eligible,
            "reason": decision.reason,
            "run": f"runs/{decision.run_id}",
        }

    return jsonify(
        {
            "property": (
                _serialize_property(property_model) if property_model else None
            ),
            **_serialize_resident(resident),
            "movedIn": resident_state.moved_in,
            "everMovedOut": resident_state.ever_moved_out,
            "workflowDecisions": {
                "moveIn": serialize_decision(move_in_decision),
                "moveOut": serialize_decision(move_out_decision),
            },
            "changes": [
                _serialize_change(change_id, entry, state)
                for change_id, entry in _change_entries(
                    state,
                    property_id,
                    unit_remote_id=unit_id,
                    resident_remote_id=resident_id,
                )
            ],
        }
    )


@app.get("/v1/properties/<property_id>/changes")
def api_changes(property_id: str):
    state = _get_state()
    if state.sync_service.get_property(property_id) is None:
        return _not_found("Property")
    return _page(
        "changes",
        _change_entries(state, property_id),
        lambda pair: _serialize_change(pair[0], pair[1], state),
        identity=lambda pair: pair[0],
    )


@app.get("/v1/properties/<property_id>/changes/<change_id>")
def api_change(property_id: str, change_id: str):
    state = _get_state()
    for number, entry in _change_entries(state, property_id):
        if str(number) == change_id:
            return jsonify(_serialize_change(number, entry, state))
    return _not_found("Change")


def run_synchronizations(
    data_files: Sequence[str],
    state: ApplicationState | None = None,
) -> list[tuple[SyncRun, list[ChangeLogEntry]]]:
    """Run snapshots in order with shared synchronization state."""
    state = state or create_application_state()

    summaries = [state.sync_service.run(data_file) for data_file in data_files]
    entries = state.change_log_client.get_entries()
    return [
        (
            summary,
            [entry for entry in entries if entry.run_id == summary.id],
        )
        for summary in summaries
    ]


def run_synchronization(
    data_file: str,
    state: ApplicationState | None = None,
) -> tuple[SyncRun, list[ChangeLogEntry]]:
    """Run one synchronization and return its summary and changes."""
    return run_synchronizations([data_file], state)[0]


def _print_change(entry: ChangeLogEntry) -> None:
    details = [
        f"property={entry.property_id}",
        f"unit={entry.unit_remote_id}",
        f"resident={entry.resident_remote_id}",
    ]
    if entry.description:
        details.append(f"description={entry.description}")
    print(
        f"- {entry.recorded_at.isoformat()} "
        f"{entry.event_type.value}: {', '.join(details)}"
    )


def _print_summary(
    summary: SyncRun,
    changes: list[ChangeLogEntry],
) -> None:
    print(f"Synchronization run {summary.id} completed")
    print(f"Data file: {summary.source}")
    print(
        "Units upserted: "
        f"{summary.units_upserted}, residents upserted: "
        f"{summary.residents_upserted}"
    )
    print(
        f"Move-ins: {summary.move_ins}, move-outs: {summary.move_outs}, "
        f"skipped: {summary.skipped}"
    )
    print(f"Issues encountered: {summary.flagged}")

    if changes:
        print("Changes made:")
        for entry in changes:
            _print_change(entry)
    else:
        print("Changes made: none")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the synchronization command-line interface."""
    parser = argparse.ArgumentParser(
        description="Synchronize one or more Lakeside JSON data files."
    )
    parser.add_argument(
        "data_files",
        nargs="+",
        help="Paths to Lakeside JSON data files, in run order",
    )
    args = parser.parse_args(argv)

    try:
        results = run_synchronizations(args.data_files)
    except (OSError, ValueError, RentLiveError) as error:
        print(f"Synchronization failed: {error}", file=sys.stderr)
        return 1

    for summary, changes in results:
        _print_summary(summary, changes)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
