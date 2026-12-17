# PMS Sync

## Prerequisites

- Python 3.10 or newer
- `pip`

From the repository root, create and activate a virtual environment, then
install the project dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Run synchronization snapshots from the command line

From the repository root, pass one or more Lakeside JSON data file paths.
Files are processed in the order provided and share the same in-memory
synchronization state:

```bash
python app.py candidates/data/day1.json candidates/data/day2.json
```

Each run prints its synchronization run ID, upsert counts, move-in and
move-out counts, skipped records, issue count, and changes recorded by that
run. The command stops at the first file that cannot be read or whose snapshot
is invalid, and exits with a nonzero status.

Use `python app.py --help` to see the command-line options.
