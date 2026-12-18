from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from domain.models import (
    CustomerType,
    Lease,
    LeaseStatus,
    NormalizedSnapshot,
    Property,
    Resident,
    Unit,
    UnitStatus,
)
from services.validation import (
    SnapshotValidationError,
    property_today,
    validate_snapshot,
)


def snapshot() -> NormalizedSnapshot:
    return NormalizedSnapshot(
        generated_at=datetime(
            2026,
            12,
            16,
            23,
            30,
            tzinfo=timezone.utc,
        ),
        property=Property("P1", "Test Property", "America/New_York"),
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
        residents=[
            Resident(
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
        ],
    )


def test_property_today_uses_property_timezone():
    assert property_today(snapshot()) == date(2026, 12, 16)


def test_validate_snapshot_accepts_valid_snapshot():
    validate_snapshot(snapshot())


@pytest.mark.parametrize(
    ("snapshot_value", "message"),
    [
        (
            replace(snapshot(), generated_at=datetime(2026, 12, 16)),
            "timezone-aware",
        ),
        (
            replace(
                snapshot(),
                property=Property(
                    "P1", "Test Property", "Not/A_Timezone"
                ),
            ),
            "unknown property timezone",
        ),
        (
            replace(
                snapshot(),
                units=[
                    replace(snapshot().units[0], property_id="P2")
                ],
            ),
            "belongs to another property",
        ),
        (
            replace(
                snapshot(),
                residents=[
                    replace(
                        snapshot().residents[0],
                        lease_remote_id="",
                    )
                ],
            ),
            "must have a lease ID",
        ),
    ],
)
def test_validate_snapshot_rejects_invalid_snapshot(
    snapshot_value,
    message,
):
    with pytest.raises(SnapshotValidationError, match=message):
        validate_snapshot(snapshot_value)


def test_validate_snapshot_rejects_non_snapshot_value():
    with pytest.raises(SnapshotValidationError, match="NormalizedSnapshot"):
        validate_snapshot(object())  # pyright: ignore[reportArgumentType]
