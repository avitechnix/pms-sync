from abc import ABC, abstractmethod
from domain.models import MovedInResident, Resident, ResidentState, Unit


class RentLiveClient(ABC):
    """Abstract base class for RentLive clients."""

    @abstractmethod
    def upsert_units(self, property_id: str, units: list[Unit]) -> None:
        pass

    @abstractmethod
    def upsert_residents(self, property_id: str, residents: list[Resident]) -> None:
        pass

    @abstractmethod
    def get_resident_state(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> ResidentState:
        pass

    @abstractmethod
    def list_moved_in(
        self, property_id: str, unit_remote_id: str
    ) -> list[MovedInResident]:
        """Residents currently moved in on a unit, with the least RentLive has stored for each."""
        pass

    @abstractmethod
    def move_in(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> None:
        """Starts the move-in workflow."""
        pass

    @abstractmethod
    def move_out(
        self, property_id: str, unit_remote_id: str, resident_remote_id: str
    ) -> None:
        """Starts the move-out workflow. Sets moved_in to false and ever_moved_out to true."""
        pass


class RentLiveError(Exception):
    """Base class for RentLive client errors."""
    pass


class ResidentNotFoundError(RentLiveError):
    pass
