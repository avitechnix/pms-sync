from abc import ABC, abstractmethod


class LakesideClient(ABC):
    """Abstract base class for Lakeside clients."""

    @abstractmethod
    def fetch_snapshot(self, source: str) -> dict:
        pass
