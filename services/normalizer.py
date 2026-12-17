from collections import defaultdict
from datetime import date, datetime
from typing import Any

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

UNIT_STATUS_MAPPING = {
    "O1": UnitStatus.OCCUPIED,
    "O2": UnitStatus.OCCUPIED,
    "V1": UnitStatus.VACANT,
    "V2": UnitStatus.VACANT,
    "M": UnitStatus.MODEL,
    "C": UnitStatus.COMMON_AREA,
}


class NormalizationError(ValueError):
    """Raised when a Lakeside record cannot be safely normalized."""


def normalize(
    raw_snapshot: dict[str, Any], normalization_issues: list[str]
) -> NormalizedSnapshot:
    """Convert one raw Lakeside snapshot into normalized domain objects."""
    if not isinstance(raw_snapshot, dict):
        raise NormalizationError("Snapshot must be a JSON object")

    meta = _mapping(raw_snapshot.get("meta"), "meta")
    property_data = _mapping(raw_snapshot.get("property"), "property")
    property_id = _required_id(property_data.get("id"), "property.id")

    property_model = Property(
        remote_id=property_id,
        name=_required_text(property_data.get("name"), "property.name"),
        timezone=_required_text(
            property_data.get("timezone"),
            "property.timezone",
        ),
    )

    generated_at = _parse_generated_at(meta.get("generated_at"))
    resolved_units = _resolve_unit_conflicts(
        raw_snapshot.get("units", []), normalization_issues
    )
    units = _normalize_units(resolved_units, property_id, normalization_issues)
    resolved_leases = _resolve_lease_conflicts(
        raw_snapshot.get("leases", []), normalization_issues
    )
    leases = _normalize_leases(
        resolved_leases, property_id, normalization_issues
    )

    valid_unit_ids = {unit.remote_id for unit in units}
    valid_leases: list[Lease] = []

    for lease in leases:
        if lease.unit_remote_id not in valid_unit_ids:
            normalization_issues.append(
                f"Lease {lease.remote_id} references "
                f"unknown unit {lease.unit_remote_id}"
            )
            continue

        valid_leases.append(lease)

    leases = valid_leases

    residents = _normalize_residents(
        resolved_leases,
        property_id,
        leases,
        normalization_issues,
    )

    return NormalizedSnapshot(
        generated_at=generated_at,
        property=property_model,
        units=units,
        leases=leases,
        residents=residents,
    )


def _normalize_units(
    raw_units: Any, property_id: str, normalization_issues: list[str]
) -> list[Unit]:
    units: list[Unit] = []
    for index, raw_unit in enumerate(_records(raw_units, "units")):
        try:
            unit = _mapping(raw_unit, f"units[{index}]")
            raw_status = unit.get("unitStatus")
            if raw_status is not None and not isinstance(raw_status, str):
                raise NormalizationError(
                    f"units[{index}].unitStatus must be a string or null"
                )

            units.append(
                Unit(
                    remote_id=_required_id(
                        unit.get("id"), f"units[{index}].id"
                    ),
                    property_id=property_id,
                    number=_required_text(
                        unit.get("unitNumber"),
                        f"units[{index}].unitNumber",
                    ),
                    building=_optional_text(unit.get("buildingName")) or "",
                    floorplan=_optional_text(unit.get("floorplanName")) or "",
                    raw_status=raw_status,
                    status=UNIT_STATUS_MAPPING.get(
                        raw_status or "", UnitStatus.DOWN
                    ),
                )
            )
        except NormalizationError as exc:
            normalization_issues.append(f"Skipping units[{index}]: {exc}")
    return units


def _normalize_leases(
    raw_leases: Any, property_id: str, normalization_issues: list[str]
) -> list[Lease]:
    leases: list[Lease] = []
    for index, raw_lease in enumerate(_records(raw_leases, "leases")):
        try:
            lease = _mapping(raw_lease, f"leases[{index}]")
            interval = _select_interval(lease, index)
            leases.append(
                Lease(
                    remote_id=_required_id(
                        lease.get("id"), f"leases[{index}].id"
                    ),
                    property_id=property_id,
                    unit_remote_id=_required_id(
                        lease.get("unitId"),
                        f"leases[{index}].unitId",
                    ),
                    status=_parse_lease_status(
                        lease.get("leaseIntervalStatus"),
                        f"leases[{index}].leaseIntervalStatus",
                    ),
                    start_date=_parse_date(
                        interval.get("startDate"),
                        f"leases[{index}].startDate",
                    ),
                    end_date=_parse_date(
                        interval.get("endDate"),
                        f"leases[{index}].endDate",
                    ),
                )
            )
        except NormalizationError as exc:
            normalization_issues.append(f"Skipping leases[{index}]: {exc}")

    return leases


def _resolve_lease_conflicts(
    raw_leases: Any,
    normalization_issues: list[str],
) -> list[dict]:
    """Deduplicate identical leases and flag conflicting records.

    Conflicting leases are excluded to prevent inconsistent
    resident associations and repeated lease change events.
    """
    grouped_leases: dict[str, list[dict]] = defaultdict(list)
    resolved_leases: list[dict] = []

    for index, raw_lease in enumerate(_records(raw_leases, "leases")):
        try:
            lease = _mapping(raw_lease, f"leases[{index}]")
            lease_id = _required_id(lease.get("id"), f"leases[{index}].id")
            grouped_leases[lease_id].append(lease)

        except NormalizationError as exc:
            normalization_issues.append(str(exc))

    for lease_id, group in grouped_leases.items():
        first = group[0]

        if all(lease == first for lease in group):
            resolved_leases.append(first)
        else:
            normalization_issues.append(
                f"Conflicting lease records for {lease_id}"
            )

    return resolved_leases


def _resolve_unit_conflicts(
    raw_units: Any,
    issues: list[str],
) -> list[dict]:
    """Deduplicate identical units and flag conflicting records."""
    grouped_units: dict[str, list[dict]] = defaultdict(list)
    resolved_units: list[dict] = []

    for index, raw_unit in enumerate(_records(raw_units, "units")):
        try:
            unit = _mapping(raw_unit, f"units[{index}]")
            unit_id = _required_id(unit.get("id"), f"units[{index}].id")
            grouped_units[unit_id].append(unit)
        except NormalizationError as exc:
            issues.append(str(exc))

    for unit_id, group in grouped_units.items():
        first = group[0]

        if all(unit == first for unit in group):
            resolved_units.append(first)
        else:
            issues.append(f"Conflicting unit records for {unit_id}")

    return resolved_units


def _normalize_residents(
    raw_leases: Any,
    property_id: str,
    leases: list[Lease],
    normalization_issues: list[str],
) -> list[Resident]:
    leases_by_id = {lease.remote_id: lease for lease in leases}
    residents: list[Resident] = []

    for lease_index, raw_lease in enumerate(_records(raw_leases, "leases")):
        try:
            lease = _mapping(raw_lease, f"leases[{lease_index}]")
        except NormalizationError as exc:
            normalization_issues.append(
                f"Skipping leases[{lease_index}]: {exc}"
            )
            continue

        lease_id_value = lease.get("id")
        if lease_id_value is None or (
            isinstance(lease_id_value, str) and not lease_id_value.strip()
        ):
            continue
        lease_id = str(lease_id_value)

        normalized_lease = leases_by_id.get(lease_id)
        if not normalized_lease:
            continue

        customers = _mapping_or_empty(
            lease.get("customers"),
            f"leases[{lease_index}].customers",
        )

        for customer_index, raw_customer in enumerate(
            _records(
                customers.get("customer", []),
                f"leases[{lease_index}].customers.customer",
            )
        ):
            try:
                customer = _mapping(
                    raw_customer,
                    f"leases[{lease_index}].customers.customer[{customer_index}]",
                )
                customer_path = f"leases[{lease_index}].customers.customer[{customer_index}]"
                residents.append(
                    Resident(
                        remote_id=_required_id(
                            customer.get("id"),
                            f"{customer_path}.id",
                        ),
                        property_id=property_id,
                        unit_remote_id=normalized_lease.unit_remote_id,
                        lease_remote_id=normalized_lease.remote_id,
                        effective_status=_effective_status(
                            customer.get("leaseCustomerStatus"),
                            lease.get("leaseIntervalStatus"),
                            f"{customer_path}.leaseCustomerStatus",
                        ),
                        move_in_date=_parse_date(
                            customer.get("moveInDate"),
                            f"{customer_path}.moveInDate",
                        ),
                        move_out_date=_parse_date(
                            customer.get("moveOutDate"),
                            f"{customer_path}.moveOutDate",
                        ),
                        first_name=_required_text(
                            customer.get("firstName"),
                            f"{customer_path}.firstName",
                        ),
                        last_name=_required_text(
                            customer.get("lastName"),
                            f"{customer_path}.lastName",
                        ),
                        email=_extract_email(customer),
                        phone=_extract_phone(customer),
                        customer_type=_parse_customer_type(
                            customer.get("customerType"),
                            f"{customer_path}.customerType",
                        ),
                    )
                )
            except NormalizationError as exc:
                normalization_issues.append(
                    f"Skipping residents[{customer_index}]: {exc}"
                )
    return residents


def _select_interval(lease: dict[str, Any], index: int) -> dict[str, Any]:
    intervals_container = _mapping_or_empty(
        lease.get("leaseIntervals"),
        f"leases[{index}].leaseIntervals",
    )
    intervals = _records(
        intervals_container.get("leaseInterval", []),
        f"leases[{index}].leaseIntervals.leaseInterval",
    )
    requested_id = lease.get("leaseIntervalId")
    for raw_interval in intervals:
        interval = _mapping(raw_interval, f"leases[{index}].leaseInterval")
        if interval.get("id") == requested_id:
            return interval
    raise NormalizationError(
        f"leases[{index}] has no interval matching leaseIntervalId={requested_id!r}"
    )


def _effective_status(
    customer_status: Any,
    lease_status: Any,
    path: str,
) -> LeaseStatus:
    raw_status = (
        customer_status if customer_status not in (None, "") else lease_status
    )
    status = _parse_lease_status(raw_status, path)
    return LeaseStatus.CURRENT if status == LeaseStatus.NOTICE else status


def _parse_generated_at(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise NormalizationError("meta.generated_at must be a non-empty string")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise NormalizationError(
            f"Invalid meta.generated_at: {value!r}"
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise NormalizationError("meta.generated_at must be timezone-aware")
    return parsed


def _parse_date(value: Any, path: str) -> date | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise NormalizationError(f"{path} must be a date string or null")
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except ValueError as error:
        raise NormalizationError(
            f"Invalid date at {path}: {value!r}"
        ) from error


def _parse_lease_status(value: Any, path: str) -> LeaseStatus:
    if not isinstance(value, str):
        raise NormalizationError(f"{path} must be a known lease status")
    try:
        return LeaseStatus(value.strip())
    except ValueError as error:
        raise NormalizationError(
            f"Unknown lease status at {path}: {value!r}"
        ) from error


def _parse_customer_type(value: Any, path: str) -> CustomerType:
    if not isinstance(value, str):
        raise NormalizationError(f"{path} must be a known customer type")
    normalized = value.strip().casefold()
    customer_types = {
        "primary": CustomerType.PRIMARY,
        "co-applicant": CustomerType.CO_APPLICANT,
        "guarantor": CustomerType.GUARANTOR,
        "occupant": CustomerType.OCCUPANT,
    }
    try:
        return customer_types[normalized]
    except KeyError as error:
        raise NormalizationError(
            f"Unknown customer type at {path}: {value!r}"
        ) from error


def _extract_email(customer: dict[str, Any]) -> str | None:
    addresses = _mapping_or_empty(customer.get("addresses"), "addresses")
    address = _first_record(addresses.get("address"))
    return _optional_text(address.get("email")) if address else None


def _extract_phone(customer: dict[str, Any]) -> str | None:
    phone = customer.get("phone")
    if isinstance(phone, dict):
        phone = phone.get("phoneNumber")
    if phone is None:
        phone = customer.get("phoneNumber")
    return _optional_text(phone)


def _records(value: Any, path: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    raise NormalizationError(f"{path} must be an object, array, or null")


def _first_record(value: Any) -> dict[str, Any] | None:
    records = _records(value, "nested record")
    return _mapping(records[0], "nested record") if records else None


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise NormalizationError(f"{path} must be an object")
    return value


def _mapping_or_empty(value: Any, path: str) -> dict[str, Any]:
    if value is None:
        return {}
    return _mapping(value, path)


def _required_id(value: Any, path: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise NormalizationError(f"{path} is required")
    return str(value)


def _required_text(value: Any, path: str) -> str:
    text = _optional_text(value)
    if text is None:
        raise NormalizationError(f"{path} is required")
    return text


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    return value.strip() or None
