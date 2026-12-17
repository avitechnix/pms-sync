from datetime import datetime, timezone
from unittest.mock import Mock, call, patch

from domain.models import ChangeEventType, ChangeLogEntry, SyncRun
from services.change_log import ChangeLog
from app import main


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
