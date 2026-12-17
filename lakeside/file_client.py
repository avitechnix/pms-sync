import json

from lakeside.client import LakesideClient


class LakesideFileClient(LakesideClient):
    """Concrete implementation of LakesideClient that reads from a JSON file."""

    def fetch_snapshot(self, source: str) -> dict:
        with open(source, "r", encoding="utf-8") as f:
            return json.load(f)
