"""
server.py — FastAPI backend proxy for Kia Ontario inventory.

Reuses kia_core.py for all API logic. The frontend served from static/
talks only to this server; it never calls kia.ca directly.

Run with:
    uvicorn server:app --reload
"""

import asyncio
import json
import threading
import time
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles

from kia_core import (
    CATALOG,
    build_work,
    collect_core,
    collect_multi_anchor,
    flatten_rows,
    rows_to_csv_bytes,
)

# ---------------------------------------------------------------------------
# Hardcoded city sweep — passed as _city anchors to the Kia API.
# Parentheticals in labels are display notes; the API val is what gets sent.
# ---------------------------------------------------------------------------
ALL_SWEEP_CITIES = [
    # Ontario — _province=ON required for the Kia API to return results
    {"label": "Ottawa (Gloucester)",    "key": "_city", "val": "Gloucester",    "province": "ON"},
    {"label": "Ottawa",                 "key": "_city", "val": "Ottawa",        "province": "ON"},
    {"label": "Nepean",                 "key": "_city", "val": "Nepean",        "province": "ON"},
    {"label": "Orléans",                "key": "_city", "val": "Orleans",       "province": "ON"},
    {"label": "Cornwall",               "key": "_city", "val": "Cornwall",      "province": "ON"},
    {"label": "Petawawa",               "key": "_city", "val": "Petawawa",      "province": "ON"},
    {"label": "Kingston",               "key": "_city", "val": "Kingston",      "province": "ON"},
    {"label": "Belleville",             "key": "_city", "val": "Belleville",    "province": "ON"},
    {"label": "Peterborough",           "key": "_city", "val": "Peterborough",  "province": "ON"},
    {"label": "Oshawa",                 "key": "_city", "val": "Oshawa",        "province": "ON"},
    {"label": "Markham",                "key": "_city", "val": "Markham",       "province": "ON"},
    {"label": "Scarborough",            "key": "_city", "val": "Scarborough",   "province": "ON"},
    {"label": "Toronto / East York",    "key": "_city", "val": "Toronto",       "province": "ON"},
    {"label": "York (Yorkdale)",        "key": "_city", "val": "York",          "province": "ON"},
    {"label": "North York",             "key": "_city", "val": "North York",    "province": "ON"},
    {"label": "Etobicoke",              "key": "_city", "val": "Etobicoke",     "province": "ON"},
    {"label": "Mississauga",            "key": "_city", "val": "Mississauga",   "province": "ON"},
    {"label": "Barrie",                 "key": "_city", "val": "Barrie",        "province": "ON"},
    # Quebec — _province=QC required for the Kia API to return results
    {"label": "Gatineau",               "key": "_city", "val": "Gatineau",      "province": "QC"},
    {"label": "Trois-Rivières",         "key": "_city", "val": "Trois-Rivieres","province": "QC"},
    {"label": "Drummondville",          "key": "_city", "val": "Drummondville", "province": "QC"},
    {"label": "Sherbrooke",             "key": "_city", "val": "Sherbrooke",    "province": "QC"},
    {"label": "Magog",                  "key": "_city", "val": "Magog",         "province": "QC"},
    {"label": "Laval",                  "key": "_city", "val": "Laval",         "province": "QC"},
    {"label": "Montreal",               "key": "_city", "val": "Montreal",      "province": "QC"},
    {"label": "LaSalle",                "key": "_city", "val": "LaSalle",       "province": "QC"},
    {"label": "Roxboro",                "key": "_city", "val": "Roxboro",       "province": "QC"},
    {"label": "Longueuil",              "key": "_city", "val": "Longueuil",     "province": "QC"},
    {"label": "Brossard",               "key": "_city", "val": "Brossard",      "province": "QC"},
    {"label": "Blainville",             "key": "_city", "val": "Blainville",    "province": "QC"},
    {"label": "Saint-Eustache",         "key": "_city", "val": "Saint-Eustache","province": "QC"},
    {"label": "Mirabel (St-Jérôme)",    "key": "_city", "val": "Mirabel",       "province": "QC"},
    {"label": "Val-David (Ste-Agathe)", "key": "_city", "val": "Val-David",     "province": "QC"},
    {"label": "Quebec City",            "key": "_city", "val": "Quebec City",   "province": "QC"},
    {"label": "Sainte-Foy",             "key": "_city", "val": "Sainte-Foy",    "province": "QC"},
    {"label": "Beauport",               "key": "_city", "val": "Beauport",      "province": "QC"},
]

app = FastAPI(title="Kia Ontario Inventory", version="1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Simple in-memory cache — keyed on full param set, 5-minute TTL
# ---------------------------------------------------------------------------
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL = 300


def _cache_key(obj) -> str:
    return json.dumps(obj, sort_keys=True)


def _cache_get(key: str):
    entry = _CACHE.get(key)
    if entry and time.time() - entry[0] < _CACHE_TTL:
        return entry[1]
    if entry:
        del _CACHE[key]
    return None


def _cache_set(key: str, val):
    _CACHE[key] = (time.time(), val)


# ---------------------------------------------------------------------------
# Shared param parsing
# ---------------------------------------------------------------------------
def _parse_params(
    models: List[str],
    postalCode: Optional[str],
    city: Optional[str],
    name: Optional[str],
    trims: Optional[str],
    allColours: bool,
    colours: Optional[str],
    province: Optional[str],
    keepBorderDealers: bool,
    inStockOnly: bool,
):
    anchors = [("_postalCode", postalCode), ("_city", city), ("_name", name)]
    chosen = [(k, v) for k, v in anchors if v]
    if len(chosen) != 1:
        raise HTTPException(400, "Provide exactly one of: postalCode, city, name")

    anchor_key, anchor_val = chosen[0]
    province_filter = None if keepBorderDealers else (province or "ON")

    trim_list = [t.strip() for t in trims.split(",")] if trims else []

    if allColours:
        colours_mode = None  # None → iter_combos uses all catalog colours per model
    elif colours:
        colours_mode = [c.strip() for c in colours.split(",")]
    else:
        colours_mode = None

    cache_key = _cache_key({
        "models": sorted(models),
        "anchor": [anchor_key, anchor_val],
        "trims": sorted(trim_list),
        "colours_mode": (
            colours_mode if isinstance(colours_mode, str)
            else sorted(colours_mode) if colours_mode
            else None
        ),
        "province": province_filter,
        "inStockOnly": inStockOnly,
    })

    return anchor_key, anchor_val, province_filter, trim_list, colours_mode, cache_key


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/catalog")
def get_catalog():
    """Return CATALOG dict so the frontend can build its pickers."""
    return CATALOG


@app.get("/api/cities")
def get_cities():
    """Return the hardcoded sweep city list."""
    return ALL_SWEEP_CITIES


@app.get("/api/inventory/stream")
async def stream_inventory(
    model: List[str] = Query(...),
    postalCode: Optional[str] = None,
    city: Optional[str] = None,
    name: Optional[str] = None,
    trims: Optional[str] = None,
    allColours: bool = True,
    colours: Optional[str] = None,
    province: Optional[str] = "ON",
    keepBorderDealers: bool = False,
    inStockOnly: bool = False,
    sweepAllCities: bool = False,
):
    """
    SSE stream: emits progress events then a final result event.

    Event types:
      {"type": "start",    "total": N, "warnings": [...]}
      {"type": "progress", "done": N, "total": N}
      {"type": "result",   "rows": [...], "errors": [...], "total": N, "warnings": [...]}
      {"type": "error",    "message": "..."}

    Pass sweepAllCities=true to search all hardcoded cities instead of a
    single anchor; in that case postalCode/city/name are ignored.
    """
    # Parse trim/colour options (shared between single-anchor and sweep modes)
    trim_list = [t.strip() for t in trims.split(",")] if trims else []
    if allColours:
        colours_mode = None  # None → iter_combos uses all catalog colours per model
    elif colours:
        colours_mode = [c.strip() for c in colours.split(",")]
    else:
        colours_mode = None

    try:
        work, warnings = build_work(model, trim_list or None, colours_mode)
    except ValueError as e:
        async def err_gen():
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"
        return StreamingResponse(err_gen(), media_type="text/event-stream")

    if sweepAllCities:
        anchors = [(c["key"], c["val"], c["province"]) for c in ALL_SWEEP_CITIES]
        cache_key = _cache_key({
            "sweep": True,
            "models": sorted(model),
            "trims": sorted(trim_list),
            "colours_mode": (
                colours_mode if isinstance(colours_mode, str)
                else sorted(colours_mode) if colours_mode
                else None
            ),
            "inStockOnly": inStockOnly,
        })
    else:
        try:
            anchor_key, anchor_val, province_filter, trim_list, colours_mode, cache_key = (
                _parse_params(model, postalCode, city, name, trims, allColours,
                              colours, province, keepBorderDealers, inStockOnly)
            )
        except HTTPException as e:
            async def err_gen():
                yield f"data: {json.dumps({'type': 'error', 'message': e.detail})}\n\n"
            return StreamingResponse(err_gen(), media_type="text/event-stream")

    total_requests = len(anchors) * len(work) if sweepAllCities else len(work)

    async def generate():
        cached = _cache_get(cache_key)
        if cached:
            yield f"data: {json.dumps({'type': 'result', **cached})}\n\n"
            return

        if not work:
            result = {"rows": [], "errors": [], "total": 0, "warnings": warnings}
            yield f"data: {json.dumps({'type': 'result', **result})}\n\n"
            return

        yield f"data: {json.dumps({'type': 'start', 'total': total_requests, 'warnings': warnings})}\n\n"

        loop = asyncio.get_event_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def progress_cb(done, total):
            loop.call_soon_threadsafe(
                queue.put_nowait,
                {"type": "progress", "done": done, "total": total},
            )

        def run():
            try:
                if sweepAllCities:
                    dealers, errors = collect_multi_anchor(
                        anchors, work,
                        workers=12, progress_cb=progress_cb,
                    )
                else:
                    dealers, errors = collect_core(
                        work, anchor_key, anchor_val, province_filter,
                        progress_cb=progress_cb,
                    )
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {"type": "_done", "dealers": dealers, "errors": errors},
                )
            except Exception as exc:
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {"type": "_error", "msg": str(exc)},
                )

        threading.Thread(target=run, daemon=True).start()

        while True:
            msg = await queue.get()
            if msg["type"] == "_done":
                rows = flatten_rows(msg["dealers"], inStockOnly)
                result = {
                    "rows": rows,
                    "errors": msg["errors"],
                    "total": len(rows),
                    "warnings": warnings,
                }
                _cache_set(cache_key, result)
                yield f"data: {json.dumps({'type': 'result', **result})}\n\n"
                break
            elif msg["type"] == "_error":
                yield f"data: {json.dumps({'type': 'error', 'message': msg['msg']})}\n\n"
                break
            else:
                yield f"data: {json.dumps(msg)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/inventory/export.csv")
async def export_csv(
    model: List[str] = Query(...),
    postalCode: Optional[str] = None,
    city: Optional[str] = None,
    name: Optional[str] = None,
    trims: Optional[str] = None,
    allColours: bool = True,
    colours: Optional[str] = None,
    province: Optional[str] = "ON",
    keepBorderDealers: bool = False,
    inStockOnly: bool = False,
    sweepAllCities: bool = False,
):
    trim_list = [t.strip() for t in trims.split(",")] if trims else []
    if allColours:
        colours_mode = None  # None → iter_combos uses all catalog colours per model
    elif colours:
        colours_mode = [c.strip() for c in colours.split(",")]
    else:
        colours_mode = None

    if sweepAllCities:
        cache_key = _cache_key({
            "sweep": True,
            "models": sorted(model),
            "trims": sorted(trim_list),
            "colours_mode": (
                colours_mode if isinstance(colours_mode, str)
                else sorted(colours_mode) if colours_mode
                else None
            ),
            "inStockOnly": inStockOnly,
        })
    else:
        anchor_key, anchor_val, province_filter, trim_list, colours_mode, cache_key = (
            _parse_params(model, postalCode, city, name, trims, allColours,
                          colours, province, keepBorderDealers, inStockOnly)
        )

    cached = _cache_get(cache_key)
    if cached:
        rows = cached["rows"]
    else:
        work, _warnings = build_work(model, trim_list or None, colours_mode)
        if not work:
            raise HTTPException(400, "No trims configured for the selected model(s)")
        loop = asyncio.get_event_loop()
        if sweepAllCities:
            anchors = [(c["key"], c["val"], c["province"]) for c in ALL_SWEEP_CITIES]
            dealers, _errors = await loop.run_in_executor(
                None,
                lambda: collect_multi_anchor(anchors, work, workers=12),
            )
        else:
            dealers, _errors = await loop.run_in_executor(
                None,
                lambda: collect_core(work, anchor_key, anchor_val, province_filter),
            )
        rows = flatten_rows(dealers, inStockOnly)

    csv_bytes = rows_to_csv_bytes(rows)
    return StreamingResponse(
        iter([csv_bytes]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=kia_inventory.csv"},
    )


# Serve the frontend — must be last so API routes take priority
app.mount("/", StaticFiles(directory="static", html=True), name="static")
