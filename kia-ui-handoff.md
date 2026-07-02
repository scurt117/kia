# Handoff: Kia Ontario Inventory — Web UI

## Goal
Wrap the existing `kia_inventory.py` CLI in a small web app. I want a browser UI to search Kia dealer inventory across Ontario, flexible on **model, trim, and colour**, with results as a sortable table (and a map if it's cheap to add). The CLI already works and contains all the API logic — reuse it, don't reinvent it.

## What already exists
`kia_inventory.py` — a working CLI that queries Kia Canada's "build & price" inventory endpoint. Key internals worth reusing:

- **`CATALOG`** dict at the top: data-driven model → `{year, ev, trims:{code:label}, colours:{code:label}}`. This is the source of truth for the UI's dropdowns. Currently seeded with `carnival-hev` (real codes confirmed) plus stubs for `carnival` and `sportage-hev`.
- **`build_params(...)`** — assembles the query string for one (model, trim, colour, anchor).
- **`query_one(...)`** — single request with retries.
- **`iter_combos(...)`** — expands a model into the trim×colour combinations to sweep.
- **`collect(args)`** — fans requests out over a thread pool and merges by dealer code.
- **`flatten_rows(dealers, in_stock_only)`** — flattens the merged dealers into table rows. **This is essentially the JSON contract the frontend wants.**

Don't import argparse plumbing into the web app. Refactor the reusable core (`build_params`, `query_one`, `iter_combos`, the merge logic, `flatten_rows`) into functions the backend can call directly, and leave the CLI `main()` as a thin wrapper so both entry points share one code path.

## The single most important constraint: you need a backend
**Do not call `kia.ca` directly from browser JS.** Two reasons:
1. It's a third-party origin and will almost certainly be blocked by CORS — the endpoint is built for Kia's own site, not arbitrary cross-origin callers.
2. A single search fans out into many requests (one per trim×colour combo) that then have to be merged and deduped. That belongs server-side.

So: **Python backend proxy** (FastAPI preferred — clean async, auto OpenAPI docs) that reuses the CLI core, plus a frontend that talks only to that backend.

## How the Kia API actually behaves (the quirks)
- **Endpoint:** `https://www.kia.ca/content/marketing/ca/en/shopping-tools/build-and-price/jcr:content/root/container/container/build_and_price.inventory.json`
- **It filters ONE trim code and ONE colour code per call.** To be flexible you must sweep combinations and merge. This is the whole reason the CLI exists.
- **Key query params:**
  - Anchor (exactly one): `_postalCode`, `_city`, or `_name` (dealer-name fragment)
  - `_province` (e.g. `ON`) — filters results to that province
  - `_trimCode` (e.g. `CR65ET`)
  - `_exteriorColourCode` (e.g. `D2U`) — **omit entirely to get all colours for that trim in one call** (preferred default; fewer requests)
  - `_vehicleContentFragmentPath` — e.g. `/content/dam/marketing/en/vehicles/models/carnival-hev/2026/carnival-hev`
  - `_ev=true` for HEV/EV models
- **No true "whole province" param exists.** The API returns dealers ranked by distance from the anchor. Approximate "all of Ontario" by anchoring on a central postal code + `_province=ON`. Surface the anchor as a required input in the UI.
- **It sometimes returns just-over-the-border Quebec dealers** (e.g. Aylmer/Gatineau). The province filter drops them; offer a toggle to keep them.
- Send a normal `User-Agent` header (the CLI sets `Mozilla/5.0 (kia-inventory-tool)`).
- Be polite: cap concurrency (~8) and add light backoff. Don't hammer.

## Response shape (per dealer entry in the returned array)
```jsonc
{
  "dealership": {
    "name": "...", "code": "...", "phone": "...", "salesEmail": "...",
    "websiteUrl": "...", "province": "ON",
    "dealershipAddress": { "city": "...", "province": "...", ... },
    "latitude": "45.30...", "longitude": "-75.91..."   // <-- enables a map view
  },
  "stock": {
    "isInStock": false,
    "similarVehicleList": [
      { "model": "Carnival HEV", "year": "2026", "trim": "SX+",
        "trimCode": "CR65FT", "colourName": "Storm Blue",
        "colourCode": "D2U", "msrp": 58395.0 }
    ]
  },
  "distance": 13.81
}
```
Note dealers carry **lat/long** — a map is very doable.

## Backend (recommended)
FastAPI with one main endpoint:

```
GET /api/inventory
  ?model=carnival-hev            (repeatable for multiple models)
  &postalCode=k2t0a4            (or &city=ottawa or &name=aylmer — exactly one)
  &trims=CR65ET,CR65FT          (optional; default = all in catalog)
  &allColours=true             (optional; one pass per trim, no colour filter)
  &colours=D2U,C7R             (optional; sweep specific colours instead)
  &province=ON                 (default ON)
  &keepBorderDealers=false
  &inStockOnly=false
```
Returns the flattened rows (same fields as `flatten_rows`): `dealer, city, province, distance_km, model, year, trim, trimCode, colour, colourCode, msrp, inStock, phone, email`.

Supporting endpoints:
- `GET /api/catalog` → the `CATALOG` dict, so the frontend builds model/trim/colour pickers dynamically.
- `GET /api/inventory/export.csv?...` → reuse the CLI's CSV writer.

Consider a short-lived in-memory cache (keyed on the full param set, ~5 min TTL) so re-sorting or toggling filters doesn't re-hit Kia.

## Frontend
Keep it self-contained and simple. Plain HTML/JS in a single file is fine and fits how I build these; React is OK if you'd rather. No build-tool ceremony unless it earns its keep.

**Must-have:**
- Model picker (from `/api/catalog`)
- Trim multi-select, populated per selected model
- Colour: an "All colours" toggle (default on) OR a colour multi-select when off
- Anchor input with a type switch: postal code / city / dealer name
- "In stock only" checkbox; "Keep border (QC) dealers" checkbox
- Results table: dealer, city, distance, trim, colour, MSRP, in-stock badge, phone/email (tel:/mailto: links)
- Click-to-sort columns (default sort: distance, then price)
- A real progress/loading state — sweeps take several seconds across many requests
- "Export CSV" button

**Nice-to-have (in rough priority):**
- **Map view** using dealer lat/long (Leaflet + OpenStreetMap tiles, no API key). Markers with a popup: dealer, distance, matching vehicles, price.
- Result count + summary ("12 listings across 5 dealers")
- Remember last search in `localStorage`
- A small catalog-management note in the UI explaining how to add trim/colour codes (see below)

## Catalog is intentionally incomplete — make it easy to extend
Trim and colour codes are discovered by hand: open Kia's build-and-price page, click through trim/colour options, and the codes appear in the URL (`_trimCode`, `_exteriorColourCode`). Confirmed so far: `carnival-hev` trims `CR65ET`/`CR65FT`/`CR65CT`, colours `D2U`/`C7R` (+ guessed `SWP`/`ABP`/`P2M`). The `carnival` (gas) and `sportage-hev` entries are stubs with empty trim maps. Don't block on filling these — just keep `CATALOG` the single editable source and have the UI fail gracefully when a model has no codes yet (show a "no trim codes configured for this model" message rather than firing empty requests).

A stretch goal that would be genuinely useful: a small "discover codes" helper that, given a model fragment path, scrapes the available trim/colour codes from Kia's build-and-price page so the catalog can self-populate. Optional — only if it's not a rabbit hole.

## Deliverables
1. Refactored `kia_inventory.py` (or a `kia_core.py`) exposing the reusable functions; CLI still works.
2. `server.py` — FastAPI app.
3. `static/` (or equivalent) — the frontend.
4. `requirements.txt` (`fastapi`, `uvicorn`, `requests`).
5. A short `README.md`: how to run (`uvicorn server:app --reload`), how to add catalog codes, and the CORS/province caveats above.

## Acceptance check
Running the app, selecting `carnival-hev`, anchoring on postal code `k2t0a4`, "All colours" on, should return a dealer table sorted by distance with MSRP and in-stock badges — matching what the CLI produces for the same inputs.
