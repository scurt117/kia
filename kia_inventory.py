#!/usr/bin/env python3
"""
kia_inventory.py — Query Kia Canada dealer inventory across Ontario.

The Kia "build & price" inventory endpoint filters by ONE trim code and ONE
exterior colour code per call. To be flexible across models / trims / colours,
this tool sweeps a catalog of (model, trim, colour) combinations, fans the
requests out concurrently, and merges the results per dealership.

USAGE EXAMPLES
--------------
  # Every Carnival HEV trim & colour, anchored on an Ottawa postal code:
  python kia_inventory.py --model carnival-hev --postal-code k2t0a4

  # Specific trims only, all colours:
  python kia_inventory.py --model carnival-hev --trim CR65ET CR65FT --postal-code k2t0a4

  # Anchor on a city instead of a postal code, only show in-stock:
  python kia_inventory.py --model carnival-hev --city ottawa --in-stock-only

  # Multiple models in one run, CSV out:
  python kia_inventory.py --model carnival-hev sportage-hev --postal-code k2t0a4 --csv out.csv

  # See what's in the catalog:
  python kia_inventory.py --list-models
  python kia_inventory.py --list-trims carnival-hev

NOTES
-----
* Province filter defaults to ON. Pass --no-province-filter to keep border
  dealers (e.g. Gatineau QC) the API sometimes returns.
* Trim/colour codes live in CATALOG in kia_core.py. Add new ones there.
"""

import argparse
import json
import sys

from kia_core import (
    CATALOG,
    build_work,
    collect_core,
    flatten_rows,
    write_csv,
)


def print_table(rows):
    if not rows:
        print("No matching inventory found.")
        return
    hdr = (f"{'Dealer':28s} {'City':14s} {'Dist':>5s}  "
           f"{'Trim':6s} {'Colour':22s} {'MSRP':>9s} {'Stock':5s}")
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        dist = f"{r['distance_km']:.0f}" if r["distance_km"] is not None else "?"
        msrp = f"${r['msrp']:,.0f}" if r["msrp"] else "?"
        stock = "YES" if r["inStock"] else "no"
        print(f"{(r['dealer'] or '')[:28]:28s} "
              f"{(r['city'] or '')[:14]:14s} "
              f"{dist:>5s}  "
              f"{(r['trim'] or '')[:6]:6s} "
              f"{(r['colour'] or '')[:22]:22s} "
              f"{msrp:>9s} "
              f"{stock:5s}")
    print(f"\n{len(rows)} vehicle listing(s) across "
          f"{len({r['dealer'] for r in rows})} dealer(s).")


def collect(args):
    anchors = [
        ("_postalCode", args.postal_code),
        ("_city", args.city),
        ("_name", args.name),
    ]
    chosen = [(k, v) for k, v in anchors if v]
    if len(chosen) != 1:
        sys.exit("ERROR: pass exactly one of --postal-code, --city, or --name")
    anchor_key, anchor_val = chosen[0]

    province = None if args.no_province_filter else args.province
    colours_mode = "ALL" if args.all_colours else (args.colour or None)

    work, warnings = build_work(args.model, args.trim or None, colours_mode)
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)

    if not work:
        return {}, []

    if args.dry_run:
        print(f"Would issue {len(work)} request(s):")
        for model, _meta, tc, cc in work:
            print(f"  {model:14s} trim={tc:8s} colour={cc or '(all)'}")
        return {}, []

    def progress_cb(done, total):
        if not args.quiet:
            print(f"\r  queried {done}/{total}        ", end="", file=sys.stderr)

    dealers, errors = collect_core(
        work, anchor_key, anchor_val, province,
        workers=args.workers, timeout=args.timeout, retries=args.retries,
        progress_cb=progress_cb,
    )
    if not args.quiet:
        print("", file=sys.stderr)
    return dealers, errors


def main():
    p = argparse.ArgumentParser(
        description="Query Kia Canada dealer inventory across Ontario.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--model", nargs="+", help="Model key(s), e.g. carnival-hev")
    p.add_argument("--trim", nargs="*", help="Trim code(s) (default: all in catalog)")
    p.add_argument("--colour", nargs="*", help="Colour code(s) (default: all in catalog)")
    p.add_argument("--all-colours", action="store_true",
                   help="Single pass with no colour filter")

    anchor = p.add_argument_group("anchor location (pick exactly one)")
    anchor.add_argument("--postal-code")
    anchor.add_argument("--city")
    anchor.add_argument("--name", help="Dealer name fragment")

    p.add_argument("--province", default="ON")
    p.add_argument("--no-province-filter", action="store_true",
                   help="Keep border dealers (e.g. Gatineau QC)")
    p.add_argument("--in-stock-only", action="store_true")

    p.add_argument("--csv", metavar="PATH", help="Write results to CSV")
    p.add_argument("--json", metavar="PATH", help="Dump raw dealer JSON")

    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    p.add_argument("--list-models", action="store_true")
    p.add_argument("--list-trims", metavar="MODEL")

    args = p.parse_args()

    if args.list_models:
        for m, meta in CATALOG.items():
            print(f"  {m:16s} year={meta['year']} ev={meta['ev']} "
                  f"trims={len(meta['trims'])} colours={len(meta['colours'])}")
        return

    if args.list_trims:
        meta = CATALOG.get(args.list_trims)
        if not meta:
            sys.exit(f"Unknown model '{args.list_trims}'")
        print(f"Trims for {args.list_trims}:")
        for code, label in meta["trims"].items():
            print(f"  {code:8s} {label}")
        print(f"Colours for {args.list_trims}:")
        for code, label in meta["colours"].items():
            print(f"  {code:6s} {label}")
        return

    if not args.model:
        p.error("--model is required (or use --list-models / --list-trims)")

    dealers, errors = collect(args)

    if args.dry_run:
        return

    rows = flatten_rows(dealers, args.in_stock_only)
    print_table(rows)

    if errors and not args.quiet:
        print(f"\n{len(errors)} request(s) failed:", file=sys.stderr)
        for e in errors[:10]:
            print(f"  {e['model']} {e['trim']} {e['colour'] or 'all'}: {e['error']}",
                  file=sys.stderr)

    if args.csv:
        write_csv(rows, args.csv)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(dealers, f, indent=2, default=str)
        print(f"Wrote aggregated JSON → {args.json}")


if __name__ == "__main__":
    main()
