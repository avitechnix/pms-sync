import argparse
import sys
from collections.abc import Sequence

from flask import Flask
from domain.models import ChangeLogEntry, SyncRun
from lakeside import file_client
from rentlive import in_memory
from rentlive.client import RentLiveError
from services import change_log
from services import sync

app = Flask(__name__)


@app.route("/")
def home_page():
    change_log_client = change_log.ChangeLog()
    lakeside_client = file_client.LakesideFileClient()
    rentlive_client = in_memory.InMemoryClient()
    sync_service = sync.SyncService(
        change_log_client, lakeside_client, rentlive_client
    )
    summary = sync_service.run("/workspaces/pms-sync/candidates/data/day1.json")
    return (
        f"<p>Summary for Run ID: {summary.id}</p>"
        f"<p>Move-ins: {summary.move_ins}</p><p>Move-outs: {summary.move_outs}</p>"
        f"<p>Skipped: {summary.skipped}</p><p>Flagged: {summary.flagged}</p>"
    )


def run_synchronizations(
    data_files: Sequence[str],
) -> list[tuple[SyncRun, list[ChangeLogEntry]]]:
    """Run snapshots in order with shared synchronization state."""
    change_log_client = change_log.ChangeLog()
    sync_service = sync.SyncService(
        change_log_client,
        file_client.LakesideFileClient(),
        in_memory.InMemoryClient(),
    )

    summaries = [sync_service.run(data_file) for data_file in data_files]
    entries = change_log_client.get_entries()
    return [
        (
            summary,
            [entry for entry in entries if entry.run_id == summary.id],
        )
        for summary in summaries
    ]


def run_synchronization(
    data_file: str,
) -> tuple[SyncRun, list[ChangeLogEntry]]:
    """Run one synchronization and return its summary and changes."""
    return run_synchronizations([data_file])[0]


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
