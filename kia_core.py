"""
kia_core.py — Shared inventory logic for both the CLI and web server.

Extracted from kia_inventory.py so the FastAPI backend can call these
functions directly without importing argparse plumbing.
"""

import csv
import io
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

BASE_URL = (
    "https://www.kia.ca/content/marketing/ca/en/shopping-tools/"
    "build-and-price/jcr:content/root/container/container/"
    "build_and_price.inventory.json"
)

FRAGMENT_TMPL = "/content/dam/marketing/en/vehicles/models/{model}/{year}/{model}"

# ---------------------------------------------------------------------------
# CATALOG — single source of truth for model/trim/colour codes.
# Codes are discovered by hand from Kia's build-and-price URL params.
# Add new entries here; both CLI and web UI pick them up automatically.
# ---------------------------------------------------------------------------
CATALOG = {
    "carnival-hev": {
        "year": "2026",
        "ev": True,
        "trims": {
            "CR65BT": "LX+",
            "CR65CT": "EX",
            "CR65ET": "SX",
            "CR65FT": "SX+",
        },
        "colours": {
            "D2U": "Storm Blue",
            "C7R": "Dawning Red",
            "SWP": "Snow White Pearl",
            "ABP": "Aurora Black Pearl",
            "P2M": "Thunder Grey",
        },
    },
    "carnival": {
        "year": "2026",
        "ev": False,
        "trims": {},   # fill in gas Carnival trim codes here
        "colours": {},
    },
    "sportage-hev": {
        "year": "2026",
        "ev": True,
        "trims": {},   # fill in Sportage HEV trim codes here
        "colours": {},
    },
}


def _to_float(val):
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def build_params(model, trim_code, colour_code, year, ev, anchor_key, anchor_val, province="ON"):
    params = {
        "_trimCode": trim_code,
        "_vehicleContentFragmentPath": FRAGMENT_TMPL.format(model=model, year=year),
    }
    if province:
        params["_province"] = province
    if colour_code:
        params["_exteriorColourCode"] = colour_code
    if ev:
        params["_ev"] = "true"
    params[anchor_key] = anchor_val
    return params


def query_one(session, model, trim_code, colour_code, meta, anchor_key, anchor_val,
              province, timeout, retries):
    params = build_params(
        model, trim_code, colour_code, meta["year"], meta["ev"],
        anchor_key, anchor_val, province=province,
    )
    last_err = None
    for attempt in range(retries + 1):
        try:
            r = session.get(BASE_URL, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json(), params, None
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(0.4 * (attempt + 1))
    return None, params, last_err


def iter_combos(model, meta, trims, colours_mode):
    """Yield (trim_code, colour_code) pairs to sweep for a model."""
    trim_codes = list(trims) if trims else list(meta["trims"].keys())
    if colours_mode == "ALL":
        colour_codes = [None]
    elif colours_mode:
        colour_codes = list(colours_mode)
    else:
        colour_codes = list(meta["colours"].keys()) or [None]
    for tc in trim_codes:
        for cc in colour_codes:
            yield tc, cc


def build_work(models, trims, colours_mode):
    """
    Build the full work list for collect_core.

    Returns (work, warnings) where work is a list of
    (model, meta, trim_code, colour_code) tuples, and warnings is a list of
    human-readable strings about skipped models.
    """
    work = []
    warnings = []
    for model in models:
        meta = CATALOG.get(model)
        if not meta:
            raise ValueError(f"Unknown model: '{model}'. Known models: {list(CATALOG)}")
        effective_trims = list(trims) if trims else list(meta["trims"].keys())
        if not effective_trims:
            warnings.append(
                f"'{model}' has no trim codes configured in CATALOG and none were "
                f"specified — skipped. Add trim codes to CATALOG or pass them explicitly."
            )
            continue
        for tc, cc in iter_combos(model, meta, trims, colours_mode):
            work.append((model, meta, tc, cc))
    return work, warnings


def _merge_entry(dealers, entry, model, tc, cc, meta):
    d = entry.get("dealership", {})
    addr = d.get("dealershipAddress", {})
    code = d.get("code") or d.get("name")
    if code not in dealers:
        dealers[code] = {
            "name": d.get("name"),
            "code": code,
            "city": addr.get("city"),
            "province": d.get("province") or addr.get("province"),
            "phone": d.get("phone"),
            "salesEmail": (d.get("salesEmail") or "").strip(),
            "website": d.get("websiteUrl"),
            "latitude": _to_float(d.get("latitude")),
            "longitude": _to_float(d.get("longitude")),
            "distance_km": entry.get("distance"),
            "vehicles": {},
        }
    rec = dealers[code]
    dist = entry.get("distance")
    if dist is not None and (rec["distance_km"] is None or dist < rec["distance_km"]):
        rec["distance_km"] = dist
    stock = entry.get("stock", {})
    in_stock = stock.get("isInStock", False)
    vehicle_list = stock.get("similarVehicleList") or []
    for v in vehicle_list:
        vkey = (v.get("trimCode"), v.get("colourCode"))
        # Preserve inStock=True: a vehicle confirmed in-stock by a direct query
        # must not be downgraded to False by a similarVehicleList entry from a
        # different query where isInStock reflects a different trim/colour.
        was_in_stock = rec["vehicles"].get(vkey, {}).get("inStock", False)
        rec["vehicles"][vkey] = {
            "model": v.get("model"),
            "year": v.get("year"),
            "trim": v.get("trim"),
            "trimCode": v.get("trimCode"),
            "colour": v.get("colourName"),
            "colourCode": v.get("colourCode"),
            "msrp": v.get("msrp"),
            "inStock": in_stock or was_in_stock,
        }
    # The API returns isInStock:true with an empty similarVehicleList when a
    # dealer has the queried trim in stock but doesn't enumerate the specific
    # units. Synthesize a row from the query params so these dealers aren't lost.
    if in_stock and not vehicle_list:
        trims_map = (meta or {}).get("trims", {})
        colours_map = (meta or {}).get("colours", {})
        vkey = (tc, cc)
        if vkey in rec["vehicles"]:
            # Entry exists (from a similarVehicleList in another query) — just
            # upgrade its inStock flag; keep the richer MSRP/trim/colour data.
            rec["vehicles"][vkey]["inStock"] = True
        else:
            rec["vehicles"][vkey] = {
                "model": model,
                "year": (meta or {}).get("year"),
                "trim": trims_map.get(tc, tc),
                "trimCode": tc,
                "colour": colours_map.get(cc, cc) if cc else None,
                "colourCode": cc,
                "msrp": None,
                "inStock": True,
            }


def collect_core(work, anchor_key, anchor_val, province,
                 workers=8, timeout=20, retries=2, progress_cb=None):
    """
    Fan out requests across the work list and merge by dealer code.

    progress_cb(done: int, total: int) is called from worker threads after
    each request completes; the caller is responsible for thread safety.

    Returns (dealers dict, errors list).
    """
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (kia-inventory-tool)",
        "Accept": "application/json",
    })

    dealers = {}
    errors = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(
                query_one, session, model, tc, cc, meta,
                anchor_key, anchor_val, province, timeout, retries,
            ): (model, meta, tc, cc)
            for (model, meta, tc, cc) in work
        }
        done = 0
        for fut in as_completed(futs):
            model, meta, tc, cc = futs[fut]
            data, _params, err = fut.result()
            done += 1
            if err:
                errors.append({
                    "model": model, "trim": tc,
                    "colour": cc, "error": str(err),
                })
            else:
                for entry in data or []:
                    _merge_entry(dealers, entry, model, tc, cc, meta)
            if progress_cb:
                progress_cb(done, len(work))

    return dealers, errors


def collect_multi_anchor(anchors, base_work,
                         workers=8, timeout=20, retries=2, progress_cb=None):
    """
    Sweep multiple anchor points with the same base_work and merge by dealer code.

    anchors:   [(anchor_key, anchor_val, province), ...]
               e.g. [("_city", "Ottawa", "ON"), ("_city", "Gatineau", "QC"), ...]
               province is passed as _province per request (None = omit filter)
    base_work: [(model, meta, tc, cc), ...]  from build_work()

    The cross product anchors × base_work is fanned out over a single thread pool
    so all cities are queried concurrently. Dealers are deduplicated across anchors
    and the closest distance seen for each dealer is kept.

    Returns (dealers dict, errors list).
    """
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (kia-inventory-tool)",
        "Accept": "application/json",
    })

    full_work = [
        (ak, av, prov, model, meta, tc, cc)
        for (ak, av, prov) in anchors
        for (model, meta, tc, cc) in base_work
    ]

    dealers = {}
    errors = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(
                query_one, session, model, tc, cc, meta,
                ak, av, prov, timeout, retries,
            ): (ak, av, model, meta, tc, cc)
            for (ak, av, prov, model, meta, tc, cc) in full_work
        }
        done = 0
        for fut in as_completed(futs):
            ak, av, model, meta, tc, cc = futs[fut]
            data, _params, err = fut.result()
            done += 1
            if err:
                errors.append({
                    "anchor": av, "model": model,
                    "trim": tc, "colour": cc, "error": str(err),
                })
            else:
                for entry in data or []:
                    _merge_entry(dealers, entry, model, tc, cc, meta)
            if progress_cb:
                progress_cb(done, len(full_work))

    return dealers, errors


def flatten_rows(dealers, in_stock_only=False):
    """
    Flatten the merged dealers dict into a list of row dicts sorted by
    distance then dealer name then MSRP.

    Includes lat/lng/website/dealerCode so callers can build a map view.
    """
    rows = []
    for rec in dealers.values():
        for v in rec["vehicles"].values():
            if in_stock_only and not v["inStock"]:
                continue
            rows.append({
                "dealer": rec["name"],
                "dealerCode": rec["code"],
                "city": rec["city"],
                "province": rec["province"],
                "distance_km": rec["distance_km"],
                "model": v["model"],
                "year": v["year"],
                "trim": v["trim"],
                "trimCode": v["trimCode"],
                "colour": v["colour"],
                "colourCode": v["colourCode"],
                "msrp": v["msrp"],
                "inStock": v["inStock"],
                "phone": rec["phone"],
                "email": rec["salesEmail"],
                "lat": rec["latitude"],
                "lng": rec["longitude"],
                "website": rec["website"],
            })
    rows.sort(key=lambda r: (
        r["distance_km"] if r["distance_km"] is not None else 1e9,
        r["dealer"] or "",
        r["msrp"] or 0,
    ))
    return rows


_CSV_FIELDS = [
    "dealer", "city", "province", "distance_km", "model", "year",
    "trim", "trimCode", "colour", "colourCode", "msrp", "inStock",
    "phone", "email",
]


def write_csv(rows, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=_CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} rows → {path}")


def rows_to_csv_bytes(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=_CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")
