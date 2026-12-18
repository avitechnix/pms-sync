import enum
import re

from dataclasses import fields
from datetime import date, datetime, timezone
from domain import models


def changed_fields(
    old: models.Unit | models.Resident | models.Lease,
    new: models.Unit | models.Resident | models.Lease,
) -> dict[str, tuple[object, object]]:
    """Return the changed fields between two domain records."""
    changes: dict[str, tuple[object, object]] = {}

    for field in fields(old):
        old_value = getattr(old, field.name)
        new_value = getattr(new, field.name)

        if old_value != new_value:
            changes[field.name] = (old_value, new_value)

    return changes


def describe_changes(
    changes: dict[str, tuple[object, object]],
) -> str:
    """Return a human-readable description of changed fields."""
    descriptions = []

    for name, (old, new) in changes.items():
        descriptions.append(
            f"{name}: {_display_value(old)} -> " f"{_display_value(new)}"
        )

    return ", ".join(descriptions)


def describe_record(
    title: str,
    record: models.Unit | models.Resident | models.Lease,
) -> str:
    """Capture a human-readable description of a domain record."""
    lines = [title]

    for field in fields(record):
        label = field.name.replace("_", " ").title()
        value = getattr(record, field.name)
        lines.append(f"{label}: {_display_value(value)}")

    return "\n".join(lines)


def _display_value(value: object) -> str:
    """Format domain values for display in the change log."""
    if isinstance(value, enum.Enum):
        return str(value.value)

    if isinstance(value, date):
        return value.isoformat()

    return str(value)


class ChangeLog:
    """Class to manage change log entries."""

    def __init__(self):
        self.entries: list[models.ChangeLogEntry] = []

    def add_entry(self, entry: models.ChangeLogEntry) -> None:
        self.entries.append(entry)

    def get_entries(self) -> list[models.ChangeLogEntry]:
        return list(reversed(self.entries))


class ChangeRecorder:
    """Class to record changes in the system."""

    def __init__(self, change_log: ChangeLog):
        self._change_log = change_log
        self._active_issues: dict[str, set[str]] = {}

    def record_workflow_change(
        self,
        run_id: str,
        property_model: models.Property,
        resident: models.Resident,
        action: models.ChangeEventType,
        unit: models.Unit | None = None,
    ) -> None:
        """Record a successful resident move-in or move-out."""

        unit_number = unit.number if unit else resident.unit_remote_id

        if action == models.ChangeEventType.MOVED_IN:
            action_text = "moved in"
        elif action == models.ChangeEventType.MOVED_OUT:
            action_text = "moved out"
        else:
            raise ValueError(f"Unsupported workflow action: {action}")

        description = (
            f"Resident: {resident.first_name} {resident.last_name}\n"
            f"Property: {property_model.name}\n"
            f"Unit: {unit_number}\n"
            f"Action: {action_text}"
        )

        self.record_change_entry(
            run_id=run_id,
            property_id=property_model.remote_id,
            event_type=action,
            unit_remote_id=resident.unit_remote_id,
            resident_remote_id=resident.remote_id,
            description=description,
        )

    def record_change_entry(
        self,
        run_id: str,
        property_id: str,
        event_type: models.ChangeEventType,
        unit_remote_id: str | None = None,
        resident_remote_id: str | None = None,
        description: str | None = None,
    ) -> None:
        """Construct and store a change log entry."""
        entry = models.ChangeLogEntry(
            run_id=run_id,
            property_id=property_id,
            resident_remote_id=resident_remote_id,
            unit_remote_id=unit_remote_id,
            event_type=event_type,
            description=description,
            recorded_at=datetime.now(timezone.utc),
        )

        self._change_log.add_entry(entry)

    def record_flagged_issues(
        self,
        property_id: str,
        issues: list[str],
        run_id: str,
    ) -> None:
        """Record newly identified issues without duplicating entries."""
        current = set(issues)
        previous = self._active_issues.get(property_id, set())

        for issue in sorted(current - previous):
            unit_remote_id, resident_remote_id = self._flagged_issue_identity(
                issue
            )

            self.record_change_entry(
                run_id=run_id,
                property_id=property_id,
                event_type=models.ChangeEventType.FLAGGED,
                unit_remote_id=unit_remote_id,
                resident_remote_id=resident_remote_id,
                description=issue,
            )

        self._active_issues[property_id] = current

    @staticmethod
    def _flagged_issue_identity(
        issue: str,
    ) -> tuple[str | None, str | None]:
        resident_unit = re.search(
            r"Resident (\S+) on unit (\S+)",
            issue,
            re.IGNORECASE,
        )
        if resident_unit:
            return resident_unit.group(2), resident_unit.group(1)

        resident_key = re.search(
            r"Conflicting resident records for "
            r"\('[^']+', '([^']+)', '([^']+)'\)",
            issue,
        )
        if resident_key:
            return resident_key.group(1), resident_key.group(2)

        membership_key = re.search(
            r"Conflicting lease membership records for "
            r"\('[^']+', '[^']+', '([^']+)'\) on unit ([^ ]+)",
            issue,
        )
        if membership_key:
            return membership_key.group(2), membership_key.group(1)

        unit = re.search(r"^Unit (\S+) has eligible move-ins", issue)
        if unit:
            return unit.group(1), None

        return None, None
