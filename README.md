# Kia Ontario Inventory

This project searches Kia dealer inventory in Ontario through a lightweight web interface backed by a FastAPI server.

## What it does

- Queries Kia build-and-price inventory data for available dealer stock
- Supports a browser UI as well as the original CLI workflow
- Searches across trim and colour combinations to find matching vehicles
- Filters results by Ontario by default, with an option to include nearby Quebec dealers

## Features

- FastAPI server with a simple browser UI
- SSE streaming inventory results while the search runs
- CSV export support
- In-memory caching for faster repeated filtering and sorting
- Configurable trim and colour catalog entries

## Requirements

- Python 3.10+
- Install dependencies:

```bash
pip install -r requirements.txt
```

## Run the web app

```bash
uvicorn server:app --reload
```

Then open:

```text
http://localhost:8000
```

## Run the CLI

```bash
python kia_inventory.py --model carnival-hev --postal-code k2t0a4
python kia_inventory.py --model carnival-hev --all-colours --postal-code k2t0a4 --csv out.csv
python kia_inventory.py --list-models
python kia_inventory.py --list-trims carnival-hev
```

## Adding trim and colour codes

The catalog lives in the `CATALOG` dictionary at the top of `kia_core.py`.

To add a new code:

1. Open the Kia build-and-price tool
2. Select a model and pick a trim or exterior colour
3. Copy the `_trimCode` and `_exteriorColourCode` values from the URL
4. Add them to the appropriate model entry in `CATALOG`

Example:

```python
"carnival-hev": {
    "year": "2026",
    "ev": True,
    "trims": {
        "CR65ET": "EX+",
        "CR65FT": "SX+",
        # add new trims here
    },
    "colours": {
        "D2U": "Storm Blue",
        # add new colours here
    },
}
```

Both the CLI and the web UI pick up changes automatically.

## Province and border dealer filtering

- Ontario-only results are the default behavior
- The web UI includes a toggle to keep nearby Quebec dealers visible
- The CLI supports `--no-province-filter` for the same behavior

## API endpoints

- `GET /api/catalog` — returns the current catalog data
- `GET /api/inventory/stream` — streams progress and results using SSE
- `GET /api/inventory/export.csv` — downloads CSV inventory results
