from dataclasses import replace
from domain.models import MovedInResident, Resident, ResidentState, Unit
from rentlive.client import RentLiveClient, ResidentNotFoundError
from rentlive.reader import RentLiveReader


class InMemoryClient(RentLiveClient, RentLiveReader):
    """Concrete implementation of RentLiveClient that stores data in memory."""

    def __init__(self):
        self._units: dict[tuple[str, str], Unit] = {}
        self._residents: dict[tuple[str, str, str], Resident] = {}
        self._resident_states: dict[tuple[str, str, str], ResidentState] = {}

    def upsert_units(self, property_id: str, units: list[Unit]) -> None:
        for unit in units:
            self._units[(property_id, unit.remote_id)] = unit

    def upsert_residents(
        self, property_id: str, residents: list[Resident]
    ) -> None:
        for resident in residents:
            key = (property_id, resident.unit_remote_id, resident.remote_id)
            self._residents[key] = resident
            self._resident_states.setdefault(key, ResidentState())

    def get_unit(self, property_id: str, unit_remote_id: str) -> Unit | None:
        return self._units.get((property_id, unit_remote_id))

    def list_units(self, property_id: str | None = None) -> list[Unit]:
        return [
            unit
            for (stored_property_id, _), unit in self._units.items()
            if property_id is None or stored_property_id == property_id
        ]

    def get_resident(
        self,
        property_id: str,
        unit_remote_id: str,
        resident_remote_id: str,
    ) -> Resident | None:
        return self._residents.get(
            (property_id, unit_remote_id, resident_remote_id)
        )

    def list_residents(
        self,
        property_id: str,
        unit_remote_id: str | None = None,
    ) -> list[Resident]:
        return [
            resident
            for key, resident in self._residents.items()
            if key[0] == property_id
            and (unit_remote_id is None or key[1] == unit_remote_id)
        ]

    def get_resident_state(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> ResidentState:
        key = (property_id, unit_remote_id, resident_remote_id)
        if key not in self._residents:
            raise ResidentNotFoundError(key)
        return replace(self._resident_states[key])

    def list_moved_in(
        self, property_id: str, unit_remote_id: str
    ) -> list[MovedInResident]:
        return [
            MovedInResident(
                resident_remote_id=resident.remote_id,
                lease_remote_id=resident.lease_remote_id,
            )
            for key, resident in self._residents.items()
            if key[:2] == (property_id, unit_remote_id)
            and self._resident_states[key].moved_in
        ]

    def move_in(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> None:
        key = (property_id, unit_remote_id, resident_remote_id)
        if key not in self._residents:
            raise ResidentNotFoundError(key)
        state = self._resident_states[key]
        if state.moved_in:
            return
        state.moved_in = True

    def move_out(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> None:
        key = (property_id, unit_remote_id, resident_remote_id)
        if key not in self._residents:
            raise ResidentNotFoundError(key)

        state = self._resident_states[key]
        if not state.moved_in:
            return
        state.moved_in = False
        state.ever_moved_out = True
