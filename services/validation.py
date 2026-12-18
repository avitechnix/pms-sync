import zoneinfo

from datetime import date
from domain import models


class SnapshotValidationError(ValueError):
    """Thrown when snapshot validation fails."""

    pass


def property_today(snapshot: models.NormalizedSnapshot) -> date:
    """Return the snapshot timestamp's date in the property's timezone."""
    return snapshot.generated_at.astimezone(
        zoneinfo.ZoneInfo(snapshot.property.timezone)
    ).date()


def validate_snapshot(snapshot: models.NormalizedSnapshot) -> None:
    """Validate normalized identity, timestamp, timezone, and associations."""
    if not isinstance(snapshot, models.NormalizedSnapshot):
        raise SnapshotValidationError("snapshot must be a NormalizedSnapshot")

    property_id = snapshot.property.remote_id
    if not property_id:
        raise SnapshotValidationError("snapshot property must have a remote ID")
    if not snapshot.property.name:
        raise SnapshotValidationError("snapshot property must have a name")
    if not snapshot.property.timezone:
        raise SnapshotValidationError("snapshot property must have a timezone")

    if (
        snapshot.generated_at.tzinfo is None
        or snapshot.generated_at.utcoffset() is None
    ):
        raise SnapshotValidationError(
            "snapshot generated_at must be timezone-aware"
        )
    try:
        zoneinfo.ZoneInfo(snapshot.property.timezone)
    except zoneinfo.ZoneInfoNotFoundError as error:
        raise SnapshotValidationError(
            f"unknown property timezone: {snapshot.property.timezone}"
        ) from error

    for unit in snapshot.units:
        if not unit.remote_id:
            raise SnapshotValidationError("unit must have a remote ID")
        if unit.property_id != property_id:
            raise SnapshotValidationError(
                f"unit {unit.remote_id} belongs to another property"
            )
        if not unit.property_id:
            raise SnapshotValidationError(
                f"unit {unit.remote_id} must have a property ID"
            )

    for lease in snapshot.leases:
        if not lease.remote_id:
            raise SnapshotValidationError("lease must have a remote ID")
        if lease.property_id != property_id:
            raise SnapshotValidationError(
                f"lease {lease.remote_id} belongs to another property"
            )
        if not lease.unit_remote_id:
            raise SnapshotValidationError(
                f"lease {lease.remote_id} must have a unit ID"
            )
    for resident in snapshot.residents:
        if not resident.remote_id:
            raise SnapshotValidationError("resident must have a remote ID")
        if resident.property_id != property_id:
            raise SnapshotValidationError(
                f"resident {resident.remote_id} belongs to another property"
            )
        if not resident.unit_remote_id:
            raise SnapshotValidationError(
                f"resident {resident.remote_id} must have a unit ID"
            )
        if not resident.lease_remote_id:
            raise SnapshotValidationError(
                f"resident {resident.remote_id} must have a lease ID"
            )
