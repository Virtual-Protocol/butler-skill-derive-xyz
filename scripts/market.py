"""One Derive option's live prices, and what it settled at, read straight from Derive: keyless.

    python3 derive.py ticker --instrument ETH-20261225-3000-P
    python3 derive.py settlement --instrument ETH-20261225-3000-P
    python3 derive.py settlement --underlying ETH --expiry 1798185600

ticker: {instrument, index, mark, bid, ask, asOf (ms)}. `index` is Derive's own price for the
underlying, the one the option settles against; a side nobody quotes is null.

settlement: {price}, the price the expiry settled at, or null while Derive has not printed it.

Exit 0: JSON on stdout. Exit 1: Derive could not be read, never the same as "not settled
yet". Exit 2: Derive lists no such option or underlying.
"""

import argparse
import calendar
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402
from rail import Unreadable  # noqa: E402

DERIVE_PUBLIC = "https://api.derive.xyz/v3/public/"
NAME = re.compile(r"^([A-Z0-9]+)-(\d{4})(\d{2})(\d{2})-([0-9_]+)-([PC])$")
#: Derive answers an unknown option as 12001 "Instrument not found", or -32602 "Ticker not found
#: for instrument" (also for a listed strike never quoted); an unknown currency as 12002.
DERIVE_UNKNOWN = (12001, 12002)


class Unknown(ValueError):
    """The venue lists no such option or underlying."""


def positive(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def parse(name):
    """(underlying, expiry at 08:00 UTC) from Derive's own name, or Unknown."""
    found = NAME.match(name)
    if not found:
        raise Unknown("%s is not a Derive option name" % name)
    g = found.groups()
    try:
        expiry = calendar.timegm((int(g[1]), int(g[2]), int(g[3]), 8, 0, 0))
        time.gmtime(expiry)
    except (ValueError, OverflowError):
        raise Unknown("%s names no real day" % name)
    return g[0], expiry


def derive(method, params):
    body = rail.http_json(DERIVE_PUBLIC + method, params)
    error = body.get("error") if isinstance(body, dict) else None
    if error:
        why = str(error.get("data") or error.get("message") or "error")
        if error.get("code") in DERIVE_UNKNOWN or (error.get("code") == -32602 and "not found" in why.lower()):
            raise Unknown("Derive: %s" % why)
        raise Unreadable("Derive %s: %s" % (method, why))
    return (body or {}).get("result") or {}


def ticker(instrument):
    name = instrument.strip().upper()
    parse(name)
    t = derive("get_ticker", {"instrument_name": name})
    index, mark = positive(t.get("I")), positive(t.get("M"))
    if not index or not mark:
        raise Unreadable("Derive published no index or mark for %s" % name)
    return {"instrument": name, "index": str(t["I"]), "mark": str(t["M"]),
            "bid": str(t["b"]) if positive(t.get("b")) else None,
            "ask": str(t["a"]) if positive(t.get("a")) else None,
            "asOf": int(positive(t.get("t")) or time.time() * 1000)}


def settlement(instrument=None, underlying=None, expiry=None):
    if instrument:
        underlying, expiry = parse(instrument.strip().upper())
    if not underlying or not expiry:
        raise Unknown("settlement takes --instrument, or --underlying and --expiry")
    underlying = underlying.strip().upper()
    # `expiry` is required but does not filter: Derive answers every expiry of the currency.
    rows = derive("get_option_settlement_prices", {"currency": underlying, "expiry": 0}).get("expiries") or []
    row = next((r for r in rows if int(r.get("utc_expiry_sec") or 0) == int(expiry)), {})
    return {"price": str(row["price"]) if positive(row.get("price")) else None}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="derive.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    t = sub.add_parser("ticker", help="the option's index, mark, bid and ask now")
    t.add_argument("--instrument", required=True)
    s = sub.add_parser("settlement", help="the price an expiry settled at, or null")
    s.add_argument("--instrument")
    s.add_argument("--underlying")
    s.add_argument("--expiry", type=int, help="unix seconds")
    for p in (t, s):
        p.add_argument("--venue", choices=["derive"], default="derive", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.command == "ticker":
            out = ticker(args.instrument)
        else:
            out = settlement(args.instrument, args.underlying, args.expiry)
    except Unknown as exc:
        print("unknown: %s" % exc, file=sys.stderr)
        return 2
    except Unreadable as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
