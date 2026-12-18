from datetime import datetime, timezone

from domain.models import (
    ChangeEventType,
    ChangeLogEntry,
    CustomerType,
    LeaseStatus,
    Property,
    Resident,
)
from services.change_log import (
    ChangeLog,
    ChangeRecorder,
    changed_fields,
    describe_changes,
)


def entry(
    *,
    run_id="run-1",
    property_id="P1",
    event_type=ChangeEventType.RESIDENT_CREATED,
    recorded_at=None,
    unit_remote_id=None,
    resident_remote_id=None,
    description=None,
):
    return ChangeLogEntry(
        run_id=run_id,
        property_id=property_id,
        recorded_at=recorded_at
        or datetime(2026, 12, 16, 16, 0, tzinfo=timezone.utc),
        event_type=event_type,
        unit_remote_id=unit_remote_id,
        resident_remote_id=resident_remote_id,
        description=description,
    )


def test_change_log_starts_empty():
    assert ChangeLog().get_entries() == []


def test_add_entry_returns_none_and_preserves_the_entry():
    change_log = ChangeLog()
    change = entry(
        event_type=ChangeEventType.MOVED_IN,
        unit_remote_id="U1",
        resident_remote_id="R1",
        description="Resident moved in successfully",
    )

    result = change_log.add_entry(change)

    assert result is None
    assert change_log.get_entries() == [change]


def test_entry_preserves_run_scope_and_recorded_timestamp():
    change_log = ChangeLog()
    change = entry(
        run_id="run-42",
        property_id="property-7",
        recorded_at=datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc),
        event_type=ChangeEventType.FLAGGED,
        description="Ambiguous lease association",
    )

    change_log.add_entry(change)

    result = change_log.get_entries()[0]
    assert result.run_id == "run-42"
    assert result.property_id == "property-7"
    assert result.recorded_at == datetime(
        2026, 12, 15, 23, 30, tzinfo=timezone.utc
    )
    assert result.event_type == ChangeEventType.FLAGGED
    assert result.description == "Ambiguous lease association"


def test_get_entries_returns_newest_entries_first():
    change_log = ChangeLog()
    older = entry(
        run_id="run-1",
        recorded_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
    )
    newer = entry(
        run_id="run-2",
        recorded_at=datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc),
    )

    change_log.add_entry(older)
    change_log.add_entry(newer)

    assert change_log.get_entries() == [newer, older]


def test_get_entries_returns_a_copy_and_cannot_mutate_log_storage():
    change_log = ChangeLog()
    change = entry()
    change_log.add_entry(change)

    result = change_log.get_entries()
    result.clear()

    assert change_log.get_entries() == [change]


def test_changed_fields_and_describe_changes_report_only_differences():
    original = Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.CURRENT,
        move_in_date=None,
        move_out_date=None,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )
    changed = Resident(
        **{
            **original.__dict__,
            "email": "updated@example.com",
        }
    )

    changes = changed_fields(original, changed)

    assert changes == {"email": (None, "updated@example.com")}
    assert describe_changes(changes) == (
        "email: None -> updated@example.com"
    )


def test_change_recorder_records_workflow_change_with_context():
    change_log = ChangeLog()
    recorder = ChangeRecorder(change_log)
    resident = Resident(
        remote_id="R1",
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id="L1",
        effective_status=LeaseStatus.CURRENT,
        move_in_date=None,
        move_out_date=None,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )

    recorder.record_workflow_change(
        "run-1",
        Property("P1", "Test Property", "UTC"),
        resident,
        ChangeEventType.MOVED_IN,
    )

    change = change_log.get_entries()[0]
    assert change.run_id == "run-1"
    assert change.property_id == "P1"
    assert change.unit_remote_id == "U1"
    assert change.resident_remote_id == "R1"
    assert change.event_type == ChangeEventType.MOVED_IN
    assert change.description == (
        "Resident: Test Resident\n"
        "Property: Test Property\n"
        "Unit: U1\n"
        "Action: moved in"
    )


def test_change_recorder_records_only_new_flagged_issues():
    change_log = ChangeLog()
    recorder = ChangeRecorder(change_log)

    recorder.record_flagged_issues(
        "P1", ["bad record"], "run-1"
    )
    recorder.record_flagged_issues(
        "P1", ["bad record"], "run-2"
    )
    recorder.record_flagged_issues(
        "P1", ["bad record", "new issue"], "run-3"
    )

    entries = change_log.get_entries()
    assert [item.run_id for item in entries] == ["run-3", "run-1"]
    assert entries[0].description == "new issue"
    assert entries[1].description == "bad record"
