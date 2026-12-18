from abc import ABC, abstractmethod
from domain import models


class RentLiveReader(ABC):
    """Read access to stored RentLive unit and resident records."""

    @abstractmethod
    def get_unit(
        self,
        property_id: str,
        unit_remote_id: str,
    ) -> models.Unit | None:
        pass

    @abstractmethod
    def get_resident(
        self,
        property_id: str,
        unit_remote_id: str,
        resident_remote_id: str,
    ) -> models.Resident | None:
        pass

    @abstractmethod
    def list_units(
        self,
        property_id: str | None = None,
    ) -> list[models.Unit]:
        pass

    @abstractmethod
    def list_residents(
        self,
        property_id: str,
        unit_remote_id: str | None = None,
    ) -> list[models.Resident]:
        pass
