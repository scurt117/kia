# Kia Ontario Inventory

Search Kia dealer stock across Ontario via a browser UI backed by a FastAPI proxy.

## Quick start

```bash
pip install -r requirements.txt
uvicorn server:app --reload
# open http://localhost:8000
```

## How it works

The Kia build-and-price endpoint filters by **one trim code** and **one colour code**
per request. To search flexibly, `kia_core.py` sweeps every (trim × colour) combination
from the catalog, fans requests out with a thread pool (≤8 concurrent), and merges
results by dealer.

The browser talks only to this FastAPI server — never to `kia.ca` directly (CORS would
block it anyway). Results are cached in memory for 5 minutes so re-sorting or toggling
filters is instant.

## CLI

The original CLI still works:

```bash
python kia_inventory.py --model carnival-hev --postal-code k2t0a4
python kia_inventory.py --model carnival-hev --all-colours --postal-code k2t0a4 --csv out.csv
python kia_inventory.py --list-models
python kia_inventory.py --list-trims carnival-hev
```

## Adding trim / colour codes

All codes live in `CATALOG` at the top of `kia_core.py`. To discover codes:

1. Open [Kia build & price](https://www.kia.ca/en/shopping-tools/build-and-price)
2. Select a model, then click a trim or exterior colour
3. The URL updates — copy `_trimCode` and `_exteriorColourCode` values
4. Add them to the relevant model entry in `CATALOG`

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
},
```

Both the CLI and web UI pick up changes automatically — no other code changes needed.

## Province / border dealers

- Default: `_province=ON` filters results to Ontario.
- "Keep border (QC) dealers" toggle (or `--no-province-filter` in the CLI) drops the
  province filter, which can surface Gatineau/Aylmer dealers the API sometimes returns.

## API endpoints

| Endpoint | Description |
|---|---|
| `GET /api/catalog` | CATALOG dict (models, trims, colours) |
| `GET /api/inventory/stream` | SSE stream: progress events → result |
| `GET /api/inventory/export.csv` | CSV download |
