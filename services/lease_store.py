from collections import defaultdict
from domain import models
from rentlive.reader import RentLiveReader
from services import change_log
from services.change_log import changed_fields, describe_changes


class LeaseStore:
    """Store and manage lease and lease-membership data for a property."""

    def __init__(
        self,
        change_recorder: change_log.ChangeRecorder,
        rentlive_reader: RentLiveReader,
    ):
        self._leases: dict[tuple[str, str], models.Lease] = {}
        self._lease_memberships: dict[tuple[str, str, str], models.Resident] = (
            {}
        )
        self._change_recorder = change_recorder
        self._rentlive_reader = rentlive_reader

    def store_leases_and_memberships(
        self,
        property_model: models.Property,
        leases: list[models.Lease],
        residents: list[models.Resident],
        run_id: str,
        issues: list[str],
    ) -> None:
        """Store application-owned lease and lease-membership read data.

        Lease data is not part of the RentLive workflow contract. It is kept
        here for unit-detail views, resident associations, and change tracking.
        A membership is keyed by lease and resident so one resident can appear
        on multiple leases without one association overwriting another.
        """
        for lease in leases:
            existing = self._leases.get(
                (property_model.remote_id, lease.remote_id)
            )
            if existing is None:
                self._change_recorder.record_change_entry(
                    run_id,
                    property_model.remote_id,
                    models.ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=lease.unit_remote_id,
                    description=f"Lease {lease.remote_id} created",
                )
            elif existing != lease:
                fields_changed = changed_fields(existing, lease)
                self._change_recorder.record_change_entry(
                    run_id,
                    property_model.remote_id,
                    models.ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=lease.unit_remote_id,
                    description=(
                        f"Lease {lease.remote_id} changed\n"
                        f"{describe_changes(fields_changed)}"
                    ),
                )
            self._leases[(property_model.remote_id, lease.remote_id)] = lease

        resolved_memberships = self._resolve_membership_conflicts(
            residents, issues
        )

        for resident in resolved_memberships:
            membership_key = (
                property_model.remote_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            existing = self._lease_memberships.get(membership_key)
            if existing is None:
                self._change_recorder.record_change_entry(
                    run_id,
                    property_model.remote_id,
                    models.ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=self._describe_membership(
                        "added", property_model, resident
                    ),
                )
            elif existing != resident:
                fields_changed = changed_fields(existing, resident)
                self._change_recorder.record_change_entry(
                    run_id,
                    property_model.remote_id,
                    models.ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=resident.unit_remote_id,
                    resident_remote_id=resident.remote_id,
                    description=self._describe_membership(
                        "changed",
                        property_model,
                        resident,
                        fields_changed,
                    ),
                )
            self._lease_memberships[membership_key] = resident

        current_membership_keys = {
            (
                property_model.remote_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            for resident in residents
        }
        current_lease_ids = {lease.remote_id for lease in leases}
        for membership_key, previous in list(self._lease_memberships.items()):
            stored_property_id, lease_id, _ = membership_key
            if (
                stored_property_id == property_model.remote_id
                and lease_id in current_lease_ids
                and membership_key not in current_membership_keys
            ):
                self._change_recorder.record_change_entry(
                    run_id,
                    property_model.remote_id,
                    models.ChangeEventType.LEASE_CHANGED,
                    unit_remote_id=previous.unit_remote_id,
                    resident_remote_id=previous.remote_id,
                    description=self._describe_membership(
                        "removed", property_model, previous
                    ),
                )
                del self._lease_memberships[membership_key]

    def _resolve_membership_conflicts(
        self,
        residents: list[models.Resident],
        issues: list[str],
    ) -> list[models.Resident]:
        """Deduplicate identical lease memberships and flag conflicting records."""
        grouped_memberships: dict[
            tuple[str, str, str], list[models.Resident]
        ] = defaultdict(list)

        resolved_memberships: list[models.Resident] = []

        for resident in residents:
            key = (
                resident.property_id,
                resident.lease_remote_id,
                resident.remote_id,
            )
            grouped_memberships[key].append(resident)

        for key, group in grouped_memberships.items():
            first = group[0]

            if all(resident == first for resident in group):
                resolved_memberships.append(first)
            else:
                issues.append(
                    f"Conflicting lease membership records for {key} "
                    f"on unit {first.unit_remote_id}"
                )

        return resolved_memberships

    def _describe_membership(
        self,
        action: str,
        property_model: models.Property,
        resident: models.Resident,
        changed_fields: dict[str, tuple] | None = None,
    ) -> str:
        property_name = (
            property_model.name if property_model else property_model.remote_id
        )
        unit_number = resident.unit_remote_id
        get_unit = getattr(self._rentlive_reader, "get_unit", None)
        if get_unit:
            unit = get_unit(property_model.remote_id, resident.unit_remote_id)
            if unit:
                unit_number = unit.number

        lines = [
            f"Lease {resident.lease_remote_id} membership {action}",
            f"Resident: {resident.first_name} {resident.last_name}",
            f"Property: {property_name}",
            f"Unit: {unit_number}",
        ]
        if changed_fields:
            lines.append(describe_changes(changed_fields))
        return "\n".join(lines)

    def get_leases(
        self, property_id: str, unit_remote_id: str | None = None
    ) -> list[models.Lease]:
        """Return stored leases, optionally limited to one unit."""
        return [
            lease
            for (stored_property_id, _), lease in self._leases.items()
            if stored_property_id == property_id
            and (
                unit_remote_id is None or lease.unit_remote_id == unit_remote_id
            )
        ]

    def get_lease_memberships(
        self, property_id: str, lease_remote_id: str
    ) -> list[models.Resident]:
        """Return residents associated with one stored lease."""
        return [
            resident
            for (
                stored_property_id,
                stored_lease_remote_id,
                _,
            ), resident in self._lease_memberships.items()
            if stored_property_id == property_id
            and stored_lease_remote_id == lease_remote_id
        ]
