from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum


class UnitStatus(str, Enum):
    OCCUPIED = "Occupied"
    VACANT = "Vacant"
    MODEL = "Model"
    COMMON_AREA = "Common Area"
    DOWN = "Down"


class LeaseStatus(str, Enum):
    APPLICANT = "Applicant"
    CANCELLED = "Cancelled"
    FUTURE = "Future"
    CURRENT = "Current"
    NOTICE = "Notice"
    PAST = "Past"


class CustomerType(str, Enum):
    PRIMARY = "Primary"
    CO_APPLICANT = "Co-Applicant"
    GUARANTOR = "Guarantor"
    OCCUPANT = "Occupant"


class ChangeEventType(str, Enum):
    UNIT_CREATED = "Unit created"
    UNIT_UPDATED = "Unit updated"
    UNIT_STATUS_CHANGED = "Unit status changed"
    RESIDENT_CREATED = "Resident created"
    RESIDENT_UPDATED = "Resident updated"
    LEASE_CHANGED = "Lease changed"
    MOVED_IN = "Moved in"
    MOVED_OUT = "Moved out"
    FLAGGED = "Flagged for review"


@dataclass(frozen=True)
class Property:
    remote_id: str
    name: str
    timezone: str


@dataclass(frozen=True)
class Unit:
    remote_id: str
    property_id: str
    number: str
    building: str
    floorplan: str
    raw_status: str | None
    status: UnitStatus


@dataclass(frozen=True)
class Lease:
    remote_id: str
    property_id: str
    unit_remote_id: str
    status: LeaseStatus
    start_date: date | None
    end_date: date | None


@dataclass(frozen=True)
class Resident:
    remote_id: str
    property_id: str
    unit_remote_id: str
    lease_remote_id: str
    effective_status: LeaseStatus
    move_in_date: date | None
    move_out_date: date | None
    first_name: str
    last_name: str
    email: str | None
    phone: str | None
    customer_type: CustomerType

    @property
    def is_lease_signer(self) -> bool:
        return self.customer_type in {
            CustomerType.PRIMARY,
            CustomerType.CO_APPLICANT,
        }


@dataclass(frozen=True)
class MovedInResident:
    resident_remote_id: str
    lease_remote_id: str


@dataclass
class ResidentState:
    moved_in: bool = False
    ever_moved_out: bool = False


@dataclass
class NormalizedSnapshot:
    generated_at: datetime
    property: Property
    units: list[Unit]
    leases: list[Lease]
    residents: list[Resident]


@dataclass
class SyncRun:
    id: str
    source: str
    generated_at: datetime
    ran_at: datetime
    units_upserted: int = 0
    residents_upserted: int = 0
    move_ins: int = 0
    move_outs: int = 0
    skipped: int = 0
    flagged: int = 0


@dataclass(frozen=True)
class ChangeLogEntry:
    run_id: str
    property_id: str
    recorded_at: datetime
    event_type: ChangeEventType
    unit_remote_id: str | None = None
    resident_remote_id: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class WorkflowDecision:
    eligible: bool
    reason: str | None
    run_id: str
