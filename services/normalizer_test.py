from copy import deepcopy
from datetime import date, datetime, timezone
from typing import Any, cast

import pytest

from domain.models import CustomerType, LeaseStatus, UnitStatus
from services.normalizer import NormalizationError, normalize


def customer(**overrides):
    value = {
        "id": 3001,
        "customerType": "Primary",
        "leaseCustomerStatus": None,
        "firstName": "Alice",
        "lastName": "Nguyen",
        "moveInDate": "10/18/2026",
        "moveOutDate": None,
        "addresses": {
            "address": {
                "email": "alice@example.com",
            }
        },
        "phone": {
            "phoneNumber": "555-0100",
        },
    }
    value.update(overrides)
    return value


def lease(**overrides):
    value = {
        "id": 9001,
        "unitId": 5001,
        "leaseIntervalStatus": "Current",
        "leaseIntervalId": 70012,
        "leaseIntervals": {
            "leaseInterval": [
                {
                    "id": 70011,
                    "startDate": "01/01/2026",
                    "endDate": "12/31/2026",
                },
                {
                    "id": 70012,
                    "startDate": "10/18/2026",
                    "endDate": "10/17/2027",
                },
            ]
        },
        "customers": {
            "customer": [customer()]
        },
    }
    value.update(overrides)
    return value


def snapshot(**overrides):
    value = {
        "meta": {
            "generated_at": "2026-10-29T06:30:00Z",
        },
        "property": {
            "id": 100,
            "name": "Harbor View Apartments",
            "timezone": "America/Los_Angeles",
        },
        "units": [
            {
                "id": 5001,
                "unitNumber": "101",
                "buildingName": "A",
                "floorplanName": "1x1",
                "unitStatus": "O1",
            }
        ],
        "leases": [lease()],
    }
    value.update(overrides)
    return value


def normalize_with_issues(value):
    issues: list[str] = []
    return normalize(value, issues), issues


def test_normalize_builds_property_and_parses_timezone_aware_timestamp():
    result, issues = normalize_with_issues(snapshot())

    assert issues == []
    assert result.property.remote_id == "100"
    assert result.property.name == "Harbor View Apartments"
    assert result.property.timezone == "America/Los_Angeles"
    assert result.generated_at == datetime(
        2026,
        10,
        29,
        6,
        30,
        tzinfo=timezone.utc,
    )
    assert result.generated_at.tzinfo is not None


@pytest.mark.parametrize(
    ("raw_status", "expected_status"),
    [
        ("O1", UnitStatus.OCCUPIED),
        ("O2", UnitStatus.OCCUPIED),
        ("V1", UnitStatus.VACANT),
        ("V2", UnitStatus.VACANT),
        ("M", UnitStatus.MODEL),
        ("C", UnitStatus.COMMON_AREA),
        ("O3", UnitStatus.DOWN),
        ("o1", UnitStatus.DOWN),
        ("", UnitStatus.DOWN),
        (None, UnitStatus.DOWN),
    ],
)
def test_normalize_maps_unit_status_and_preserves_raw_status(
    raw_status,
    expected_status,
):
    result, issues = normalize_with_issues(
        snapshot(
            units=[
                {
                    "id": 5001,
                    "unitNumber": "101",
                    "buildingName": "A",
                    "floorplanName": "1x1",
                    "unitStatus": raw_status,
                }
            ]
        )
    )

    assert issues == []
    assert result.units[0].raw_status == raw_status
    assert result.units[0].status == expected_status


def test_normalize_maps_unit_fields_and_empty_display_fields():
    result, issues = normalize_with_issues(
        snapshot(
            units=[
                {
                    "id": 5001,
                    "unitNumber": 101,
                    "buildingName": "",
                    "floorplanName": None,
                    "unitStatus": "V1",
                }
            ]
        )
    )

    assert issues == []
    unit = result.units[0]
    assert unit.remote_id == "5001"
    assert unit.property_id == "100"
    assert unit.number == "101"
    assert unit.building == ""
    assert unit.floorplan == ""


def test_normalize_accepts_one_identical_duplicate_unit():
    duplicate = snapshot()["units"][0]
    result, issues = normalize_with_issues(
        snapshot(units=[snapshot()["units"][0], duplicate])
    )

    assert issues == []
    assert len(result.units) == 1
    assert result.units[0].remote_id == "5001"


def test_normalize_rejects_and_flags_conflicting_duplicate_units():
    conflicting = snapshot()["units"][0]
    conflicting["unitNumber"] = "102"
    result, issues = normalize_with_issues(
        snapshot(units=[snapshot()["units"][0], conflicting])
    )

    assert result.units == []
    assert issues == [
        "Conflicting unit records for 5001",
        "Lease 9001 references unknown unit 5001",
    ]


def test_normalize_selects_interval_by_id_not_position():
    result, issues = normalize_with_issues(snapshot())

    assert issues == []
    normalized_lease = result.leases[0]
    assert normalized_lease.remote_id == "9001"
    assert normalized_lease.property_id == "100"
    assert normalized_lease.unit_remote_id == "5001"
    assert normalized_lease.status == LeaseStatus.CURRENT
    assert normalized_lease.start_date == date(2026, 10, 18)
    assert normalized_lease.end_date == date(2027, 10, 17)


def test_normalize_accepts_one_identical_duplicate_lease():
    duplicate = lease()
    result, issues = normalize_with_issues(
        snapshot(leases=[lease(), duplicate])
    )

    assert issues == []
    assert len(result.leases) == 1
    assert result.leases[0].remote_id == "9001"
    assert len(result.residents) == 1
    assert result.residents[0].lease_remote_id == "9001"


def test_normalize_rejects_and_flags_conflicting_duplicate_leases():
    conflicting = lease(unitId=5002)
    result, issues = normalize_with_issues(
        snapshot(leases=[lease(), conflicting])
    )

    assert result.leases == []
    assert result.residents == []
    assert issues == ["Conflicting lease records for 9001"]


def test_normalize_customer_status_overrides_lease_status():
    result, issues = normalize_with_issues(
        snapshot(
            leases=[
                lease(
                    leaseIntervalStatus="Current",
                    customers={
                        "customer": [customer(leaseCustomerStatus="Past")]
                    },
                )
            ]
        )
    )

    assert issues == []
    assert result.residents[0].effective_status == LeaseStatus.PAST


def test_normalize_falls_back_to_lease_status_and_maps_notice_to_current():
    result, issues = normalize_with_issues(
        snapshot(
            leases=[
                lease(
                    leaseIntervalStatus="Notice",
                    customers={"customer": [customer(leaseCustomerStatus=None)]},
                )
            ]
        )
    )

    assert issues == []
    assert result.leases[0].status == LeaseStatus.NOTICE
    assert result.residents[0].effective_status == LeaseStatus.CURRENT


def test_normalize_supports_singleton_customer_and_case_insensitive_type():
    result, issues = normalize_with_issues(
        snapshot(
            leases=[
                lease(
                    customers={
                        "customer": customer(customerType="co-applicant")
                    }
                )
            ]
        )
    )

    assert issues == []
    resident = result.residents[0]
    assert resident.remote_id == "3001"
    assert resident.customer_type == CustomerType.CO_APPLICANT
    assert resident.is_lease_signer is True


def test_normalize_maps_resident_identity_dates_and_contact_details():
    result, issues = normalize_with_issues(snapshot())

    assert issues == []
    resident = result.residents[0]
    assert resident.remote_id == "3001"
    assert resident.property_id == "100"
    assert resident.unit_remote_id == "5001"
    assert resident.lease_remote_id == "9001"
    assert resident.first_name == "Alice"
    assert resident.last_name == "Nguyen"
    assert resident.move_in_date == date(2026, 10, 18)
    assert resident.move_out_date is None
    assert resident.email == "alice@example.com"
    assert resident.phone == "555-0100"


def test_normalize_supports_address_lists_and_direct_phone_number():
    result, issues = normalize_with_issues(
        snapshot(
            leases=[
                lease(
                    customers={
                        "customer": [
                            customer(
                                addresses={
                                    "address": [
                                        {"email": "first@example.com"},
                                        {"email": "second@example.com"},
                                    ]
                                },
                                phone=None,
                                phoneNumber="555-0111",
                            )
                        ]
                    }
                )
            ]
        )
    )

    assert issues == []
    assert result.residents[0].email == "first@example.com"
    assert result.residents[0].phone == "555-0111"


def test_normalize_allows_missing_optional_dates_and_contacts():
    result, issues = normalize_with_issues(
        snapshot(
            leases=[
                lease(
                    customers={
                        "customer": [
                            customer(
                                moveInDate=None,
                                moveOutDate="",
                                addresses=None,
                                phone=None,
                            )
                        ]
                    }
                )
            ]
        )
    )

    assert issues == []
    resident = result.residents[0]
    assert resident.move_in_date is None
    assert resident.move_out_date is None
    assert resident.email is None
    assert resident.phone is None


@pytest.mark.parametrize(
    "mutator",
    [
        lambda value: value.update(meta=None),
        lambda value: value.update(property=None),
        lambda value: value["meta"].update(generated_at="2026-10-29T06:30:00"),
        lambda value: value["meta"].update(generated_at="not-a-timestamp"),
        lambda value: value["property"].update(timezone=None),
    ],
)
def test_normalize_rejects_invalid_snapshot_metadata(mutator):
    value = snapshot()
    mutator(value)

    with pytest.raises(NormalizationError):
        normalize(value, [])


def test_normalize_rejects_non_object_snapshot():
    with pytest.raises(NormalizationError, match="Snapshot must be a JSON object"):
        normalize(cast(Any, []), [])


def test_normalize_reports_invalid_unit_status_type():
    value = snapshot()
    value["units"][0]["unitStatus"] = 1

    result, issues = normalize_with_issues(value)

    assert result.units == []
    assert issues == [
        "Skipping units[0]: units[0].unitStatus must be a string or null",
        "Lease 9001 references unknown unit 5001",
    ]


@pytest.mark.parametrize(
    "field",
    ["id", "unitId", "leaseIntervalId"],
)
def test_normalize_reports_missing_lease_identity_or_interval_reference(
    field,
):
    value = snapshot()
    if field == "leaseIntervalId":
        value["leases"][0][field] = 99999
    else:
        value["leases"][0][field] = None

    result, issues = normalize_with_issues(value)

    assert result.leases == []
    assert len(issues) == 1


def test_normalize_reports_missing_unit_id():
    value = snapshot()
    value["units"][0]["id"] = None

    result, issues = normalize_with_issues(value)

    assert result.units == []
    assert issues == [
        "units[0].id is required",
        "Lease 9001 references unknown unit 5001",
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("moveInDate", "10/18/2026x"),
        ("moveOutDate", "2026-10-18"),
    ],
)
def test_normalize_reports_malformed_resident_dates(field, value):
    snapshot_value = snapshot()
    snapshot_value["leases"][0]["customers"]["customer"][0][field] = value

    result, issues = normalize_with_issues(snapshot_value)

    assert result.residents == []
    assert len(issues) == 1
    assert "Invalid date" in issues[0]


def test_normalize_reports_unknown_lease_status():
    value = snapshot()
    value["leases"][0]["leaseIntervalStatus"] = "Unknown"

    result, issues = normalize_with_issues(value)

    assert result.leases == []
    assert len(issues) == 1
    assert "Unknown lease status" in issues[0]


def test_normalize_reports_unknown_customer_status():
    value = snapshot()
    value["leases"][0]["customers"]["customer"][0][
        "leaseCustomerStatus"
    ] = "Unknown"

    result, issues = normalize_with_issues(value)

    assert result.residents == []
    assert len(issues) == 1
    assert "Unknown lease status" in issues[0]


def test_normalize_reports_unknown_customer_type():
    value = snapshot()
    value["leases"][0]["customers"]["customer"][0]["customerType"] = "Visitor"

    result, issues = normalize_with_issues(value)

    assert result.residents == []
    assert len(issues) == 1
    assert "Unknown customer type" in issues[0]


def test_normalize_reports_missing_lease_unit_id_instead_of_inventing_association():
    value = snapshot()
    value["leases"][0]["unitId"] = None

    result, issues = normalize_with_issues(value)

    assert result.leases == []
    assert len(issues) == 1
    assert "unitId is required" in issues[0]


def test_normalize_does_not_mutate_raw_snapshot():
    value = snapshot()
    original = deepcopy(value)

    normalize(value, [])

    assert value == original
