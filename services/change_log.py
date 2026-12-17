from domain.models import ChangeLogEntry


class ChangeLog:
    """Class to manage change log entries."""

    def __init__(self):
        self.entries: list[ChangeLogEntry] = []

    def add_entry(self, entry: ChangeLogEntry) -> None:
        self.entries.append(entry)

    def get_entries(self) -> list[ChangeLogEntry]:
        return list(reversed(self.entries))
