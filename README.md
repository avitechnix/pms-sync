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

## Run the web frontend

Start the Flask server from the repository root:

```bash
python -m flask --app app run
```

Open `http://127.0.0.1:5000` in a browser. The UI provides:

- Sync run history and buttons for each file in `candidates/data`
- Unit and resident detail views
- A property-wide change log

Run buttons use the same in-memory application state as the pages. Keep the
Flask process running while using the UI; restarting it clears synchronization
state.

## Use the HTTP API

The versioned API replaces the previous `/api` routes. JSON fields use
lower camel case. Fetch a resource by appending its `name` to `/v1/`.
Get and create responses contain the resource directly.

List snapshots with `GET /v1/snapshots`. To start a sync, send a snapshot
name from that list in a JSON request to `POST /v1/runs`, for example
`{"snapshot":"snapshots/day1"}`. The response includes the completed run
and its changes. File paths are accepted only by the CLI.

| GET collection | Contents |
| --- | --- |
| `/v1/runs` | Run summaries, newest first |
| `/v1/properties` | Synchronized properties |
| `/v1/properties/{property}/units` | Units for one property, or use `-` for all properties |
| `/v1/properties/{property}/units/{unit}/residents` | Synchronized residents |
| `/v1/properties/{property}/changes` | Changes, newest first |

List responses contain an array named after the collection. Set `pageSize`
to request up to 1000 items per page. The default is 50. Send each
`nextPageToken` as `pageToken` on the same collection until the response
omits it. Tokens expire when the process restarts.

Errors include an HTTP code in `error.code`, a status such as
`INVALID_ARGUMENT` in `error.status`, a readable `error.message`, and
a machine-readable reason in `error.details[0].reason`.

## Run the tests

From the repository root, run the complete test suite with:

```bash
python -m pytest
```
