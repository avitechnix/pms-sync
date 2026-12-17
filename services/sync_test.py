from datetime import date, datetime, timezone
from dataclasses import replace
from typing import Any, cast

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
from services.sync import SyncService


def resident(
    *,
    status: LeaseStatus,
    move_out_date: date | None,
    remote_id: str,
    lease_remote_id: str = "L1",
) -> Resident:
    return Resident(
        remote_id=remote_id,
        property_id="P1",
        unit_remote_id="U1",
        lease_remote_id=lease_remote_id,
        effective_status=status,
        move_in_date=None,
        move_out_date=move_out_date,
        first_name="Test",
        last_name="Resident",
        email=None,
        phone=None,
        customer_type=CustomerType.PRIMARY,
    )


def normalized_snapshot(**overrides) -> NormalizedSnapshot:
    value = dict(
        generated_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        property=Property("P1", "Test Property", "UTC"),
        units=[
            Unit("U1", "P1", "101", "A", "1x1", "O1", UnitStatus.OCCUPIED)
        ],
        leases=[Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None)],
        residents=[
            resident(
                status=LeaseStatus.CURRENT,
                move_out_date=None,
                remote_id="R1",
            )
        ],
    )
    value.update(overrides)
    return NormalizedSnapshot(**cast(dict[str, Any], value))


def sync_service() -> SyncService:
    return SyncService(cast(Any, None), cast(Any, None), cast(Any, None))


def test_validate_snapshot_accepts_valid_normalized_snapshot():
    sync_service()._validate_snapshot(normalized_snapshot())


def test_validate_snapshot_rejects_naive_generated_at():
    snapshot = normalized_snapshot(
        generated_at=datetime(2026, 12, 16, 12, 0)
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_unknown_timezone():
    snapshot = normalized_snapshot(
        property=Property("P1", "Test Property", "Not/A_Timezone")
    )

    with pytest.raises(ValueError, match="unknown property timezone"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_cross_property_unit():
    snapshot = normalized_snapshot(
        units=[
            Unit("U1", "P2", "101", "A", "1x1", "O1", UnitStatus.OCCUPIED)
        ]
    )

    with pytest.raises(ValueError, match="belongs to another property"):
        sync_service()._validate_snapshot(snapshot)


def test_validate_snapshot_rejects_resident_without_lease_id():
    snapshot = normalized_snapshot(
        residents=[replace(normalized_snapshot().residents[0], lease_remote_id="")]
    )

    with pytest.raises(ValueError, match="must have a lease ID"):
        sync_service()._validate_snapshot(snapshot)


def test_filter_old_past_residents_excludes_more_than_14_days_old():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    today = date(2026, 12, 16)

    residents = service._filter_old_past_residents(
        [
            resident(
                status=LeaseStatus.PAST,
                move_out_date=date(2026, 12, 1),
                remote_id="old",
            ),
            resident(
                status=LeaseStatus.PAST,
                move_out_date=date(2026, 12, 2),
                remote_id="boundary",
            ),
        ],
        today,
    )

    assert [item.remote_id for item in residents] == ["boundary"]


def test_filter_old_past_residents_retains_non_past_residents():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    today = date(2026, 12, 16)
    current = resident(
        status=LeaseStatus.CURRENT,
        move_out_date=date(2026, 11, 1),
        remote_id="current",
    )

    assert service._filter_old_past_residents([current], today) == [current]


def test_filter_old_past_residents_retains_past_resident_without_move_out_date():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    past_without_date = resident(
        status=LeaseStatus.PAST,
        move_out_date=None,
        remote_id="missing-date",
    )

    assert service._filter_old_past_residents(
        [past_without_date], date(2026, 12, 16)
    ) == [past_without_date]


def test_store_leases_and_memberships_preserves_multiple_lease_associations():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    leases = [
        Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None),
        Lease("L2", "P1", "U1", LeaseStatus.FUTURE, None, None),
    ]
    residents = [
        resident(
            status=LeaseStatus.CURRENT,
            move_out_date=None,
            remote_id="R1",
            lease_remote_id="L1",
        ),
        resident(
            status=LeaseStatus.CURRENT,
            move_out_date=None,
            remote_id="R1",
            lease_remote_id="L2",
        ),
    ]

    service._store_leases_and_memberships("P1", leases, residents)

    assert service.get_leases("P1", "U1") == leases
    assert service.get_lease_memberships("P1", "L1") == [residents[0]]
    assert service.get_lease_memberships("P1", "L2") == [residents[1]]


def test_store_leases_and_memberships_isolates_properties():
    service = SyncService(cast(Any, None), cast(Any, None), cast(Any, None))
    lease_p1 = Lease("L1", "P1", "U1", LeaseStatus.CURRENT, None, None)
    lease_p2 = Lease("L1", "P2", "U1", LeaseStatus.CURRENT, None, None)

    service._store_leases_and_memberships("P1", [lease_p1], [])
    service._store_leases_and_memberships("P2", [lease_p2], [])

    assert service.get_leases("P1") == [lease_p1]
    assert service.get_leases("P2") == [lease_p2]
