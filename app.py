import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request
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
    return value.isoformat()


def _serialize_property(property_model: Property) -> dict:
    return {
        "remote_id": property_model.remote_id,
        "name": property_model.name,
        "timezone": property_model.timezone,
    }


def _serialize_run(summary: SyncRun) -> dict:
    return {
        "id": summary.id,
        "source": summary.source,
        "generated_at": _serialize_datetime(summary.generated_at),
        "ran_at": _serialize_datetime(summary.ran_at),
        "units_upserted": summary.units_upserted,
        "residents_upserted": summary.residents_upserted,
        "move_ins": summary.move_ins,
        "move_outs": summary.move_outs,
        "skipped": summary.skipped,
        "flagged": summary.flagged,
    }


def _serialize_unit(unit: Unit) -> dict:
    return {
        "property_id": unit.property_id,
        "remote_id": unit.remote_id,
        "number": unit.number,
        "building": unit.building,
        "floorplan": unit.floorplan,
        "raw_status": unit.raw_status,
        "status": unit.status.value,
    }


def _serialize_resident(resident: Resident) -> dict:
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


def _serialize_lease(lease: Lease) -> dict:
    return {
        "remote_id": lease.remote_id,
        "property_id": lease.property_id,
        "unit_remote_id": lease.unit_remote_id,
        "status": lease.status.value,
        "start_date": (
            lease.start_date.isoformat() if lease.start_date else None
        ),
        "end_date": lease.end_date.isoformat() if lease.end_date else None,
    }


def _format_change_details(title: str, details: dict) -> str:
    lines = [title]
    for name, value in details.items():
        label = name.replace("_", " ").title()
        lines.append(f"{label}: {value}")
    return "\n".join(lines)


def _serialize_change(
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
                            _serialize_unit(unit),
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
                            _serialize_resident(resident),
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
                            _serialize_unit(unit),
                        ),
                    ]
                )

    return {
        "run_id": entry.run_id,
        "property_id": entry.property_id,
        "recorded_at": _serialize_datetime(entry.recorded_at),
        "event_type": entry.event_type.value,
        "unit_remote_id": entry.unit_remote_id,
        "resident_remote_id": entry.resident_remote_id,
        "description": description,
    }


def _change_entries(
    state: ApplicationState,
    property_id: str,
    unit_remote_id: str | None = None,
    resident_remote_id: str | None = None,
) -> list[ChangeLogEntry]:
    return [
        entry
        for entry in state.change_log_client.get_entries()
        if entry.property_id == property_id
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


def _resolve_snapshot_path(data_file: str) -> Path:
    candidate_directory = (
        Path(app.root_path) / "candidates" / "data"
    ).resolve()
    requested = Path(data_file)
    if not requested.is_absolute():
        requested = Path(app.root_path) / requested
    requested = requested.resolve()

    try:
        requested.relative_to(candidate_directory)
    except ValueError as error:
        raise ValueError("data file must be inside candidates/data") from error

    if not requested.is_file():
        raise OSError(f"data file not found: {data_file}")
    return requested


def _run_from_api(data_file: str) -> tuple[SyncRun, list[ChangeLogEntry]]:
    state = _get_state()
    snapshot_path = _resolve_snapshot_path(data_file)
    summary = state.sync_service.run(str(snapshot_path))
    changes = [
        entry
        for entry in state.change_log_client.get_entries()
        if entry.run_id == summary.id
    ]
    return summary, changes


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


@app.route("/api/snapshots")
def api_snapshots():
    snapshots = []
    for path in _candidate_snapshot_paths():
        snapshots.append(
            {
                "name": path.name,
                "path": str(path.relative_to(app.root_path)),
            }
        )
    return jsonify({"snapshots": snapshots})


@app.route("/api/runs", methods=["GET", "POST"])
def api_runs():
    state = _get_state()
    if request.method == "POST":
        payload = request.get_json(silent=True) or request.form
        data_file = payload.get("data_file")
        if not data_file:
            return jsonify({"error": "data_file is required"}), 400
        try:
            summary, changes = _run_from_api(data_file)
        except (OSError, ValueError, RentLiveError) as error:
            return jsonify({"error": str(error)}), 400
        return jsonify(
            {
                "run": _serialize_run(summary),
                "changes": [
                    _serialize_change(entry, state) for entry in changes
                ],
            }
        )

    return jsonify(
        {
            "runs": [
                _serialize_run(run)
                for run in state.sync_service.get_sync_runs()
            ]
        }
    )


@app.route("/api/properties")
def api_properties():
    state = _get_state()
    return jsonify(
        {
            "properties": [
                _serialize_property(property_model)
                for property_model in state.sync_service.get_properties()
            ]
        }
    )


@app.route("/api/units")
def api_units():
    state = _get_state()
    return jsonify(
        {
            "units": [
                _serialize_unit(unit)
                for unit in state.rentlive_client.list_units()
            ]
        }
    )


@app.route("/api/units/<property_id>/<unit_id>")
def api_unit_detail(property_id: str, unit_id: str):
    state = _get_state()
    unit = state.rentlive_client.get_unit(property_id, unit_id)
    if unit is None:
        return jsonify({"error": "unit not found"}), 404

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
                    "lease_remote_id": moved_in_record.lease_remote_id,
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
                    "synchronization_reason": (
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
            "unit": _serialize_unit(unit),
            "leases": lease_data,
            "moved_in": moved_in_residents,
            "change_log": [
                _serialize_change(entry, state)
                for entry in _change_entries(
                    state, property_id, unit_remote_id=unit_id
                )
            ],
        }
    )


@app.route("/api/residents/<property_id>/<unit_id>/<resident_id>")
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
        return jsonify({"error": "resident not found"}), 404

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
            "run_id": decision.run_id,
        }

    return jsonify(
        {
            "property": (
                _serialize_property(property_model) if property_model else None
            ),
            "resident": _serialize_resident(resident),
            "moved_in": resident_state.moved_in,
            "ever_moved_out": resident_state.ever_moved_out,
            "workflow_decisions": {
                "move_in": serialize_decision(move_in_decision),
                "move_out": serialize_decision(move_out_decision),
            },
            "change_log": [
                _serialize_change(entry, state)
                for entry in _change_entries(
                    state,
                    property_id,
                    unit_remote_id=unit_id,
                    resident_remote_id=resident_id,
                )
            ],
        }
    )


@app.route("/api/change-log/<property_id>")
def api_change_log(property_id: str):
    state = _get_state()
    property_model = state.sync_service.get_property(property_id)
    if property_model is None:
        return jsonify({"error": "property not found"}), 404
    return jsonify(
        {
            "property": _serialize_property(property_model),
            "change_log": [
                _serialize_change(entry, state)
                for entry in _change_entries(state, property_id)
            ],
        }
    )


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
