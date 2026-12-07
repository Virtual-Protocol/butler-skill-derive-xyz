#!/usr/bin/env python3
"""What one wallet holds in its Derive options account, as Butler's `portfolio/v1`. Read-only:
it never signs with the wallet and never writes the vault.

    portfolio.py [--walletid <id>] --address 0x...

Derive says keylessly whether a wallet has an account (`not_used` when it has none). It shows
the account itself only to a key the wallet registered, so the read goes under the trading key
derive.py keeps in the vault for that wallet; an account with no key there is `NO_CREDENTIAL`.
"""
import datetime
import json
import os
import re
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account  # noqa: E402
import derive  # noqa: E402
import rail  # noqa: E402

LIMIT = 50
BOUND = 1e15


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_only():
    """Nothing here may write: the old options-trading key file is never imported into the vault."""
    rail.LEGACY_CRED_DIR = os.path.join(os.sep, "nonexistent", "derive-xyz")
    rail.save_cred = lambda wallet, cred: (_ for _ in ()).throw(rail.Refused("this read writes nothing"))
    # The wallet's USDC on Ethereum is not held at Derive; the sync reads only the venue.
    account.ethereum_usdc = lambda wallet: {"usdc": None}


def _num(value, low=-BOUND):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= BOUND and n == n else None


def _iso(ms):
    try:
        secs = float(ms) / 1000
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _money(n):
    return "$" + account.usd2(n) if n is not None else None


def _position(p, sub_id):
    held = p["size"]
    details = [("Strike", _money(p["strike"])), ("Expires", account.day(p["expirySec"])),
               ("Kind", "call" if p["type"] == "C" else "put"), ("Subaccount", str(sub_id)),
               ("Paid" if held > 0 else "Received", _money(p["costUsd"]))]
    return {"id": ("%s:%s" % (sub_id, p["instrument"]))[:120], "market": str(p["instrument"])[:120], "outcome": None,
            "side": "long" if held > 0 else "short", "size": abs(held), "unit": str(p["underlying"])[:20],
            "entryPrice": _num(p["entryPricePerUnitUsd"], 0), "markPrice": _num(p["markPerUnitUsd"], 0),
            # Sold: what buying it back costs at mark, which the account owes, so it counts against it.
            "valueUsd": None if p["valueUsd"] is None else (p["valueUsd"] if held > 0 else -p["valueUsd"]),
            "pnlUsd": _num(p["pnlUsd"]),
            "details": [{"label": k, "value": str(v)[:120]} for k, v in details if v not in (None, "")]}


def _order(o):
    left = max(0.0, o["size"] - o["filledSize"])
    held, calls = account.resting_reserve([o], account.derive_parts)
    return {"id": str(o["orderId"])[:120], "market": str(o["instrument"])[:120], "outcome": None,
            "side": o["side"], "type": "limit", "price": _num(o["limitPricePerUnitUsd"], 0), "size": left,
            "unit": str((account.derive_parts(o["instrument"]) or {}).get("underlying") or "units")[:20],
            "filled": _num(o["filledSize"], 0), "reservedUsd": round(held, 2) if held > 0 and not calls else None,
            "placedAt": None}


def to_portfolio(wallet, view, as_of=None):
    """The account as `portfolio/v1`. `valueUsd` is Derive's own worth of every subaccount: its
    collateral plus its positions at mark, a sold option counted against it."""
    subs = view.get("accounts") or []
    positions = [_position(p, a["subaccountId"]) for a in subs for p in a["positions"]]
    orders = [_order(o) for o in view.get("openOrders") or []]
    worth = view.get("worthUsd")
    if worth is None:
        worth = (view.get("usdc") or 0) + sum(p["valueUsd"] or 0 for p in positions)
    return {"wallet": wallet, "asOf": as_of or _iso(time.time() * 1000), "currency": "USD",
            "valueUsd": max(round(float(worth), 2), 0.0), "availableUsd": _num(view.get("freeForNewPutsUsd")),
            "positions": positions[:LIMIT], "orders": orders[:LIMIT]}


def read(address):
    read_only()
    try:
        if not account.derive_subaccount_ids(address):
            return {"ok": True, "status": "not_used"}
        body = account.read_derive(address)
    except derive.DeriveError as exc:
        text = str(exc)
        if re.search(r"429|rate.?limit|too many", text, re.I):
            raise Failure("RATE_LIMITED", "Derive is rate limiting this butler; the next sync reads it again")
        if re.search(r"auth|signature|session key|unauthori", text, re.I):
            raise Failure("CREDENTIAL_INVALID", "Derive refused this butler's trading key for the wallet; "
                                                "`derive.py setup` registers a new one")
        raise Failure("VENUE_DOWN", text[:200])
    except rail.Refused as exc:
        raise Failure("NO_CREDENTIAL", str(exc)[:200])
    except rail.Unreadable as exc:
        raise Failure("VENUE_DOWN", str(exc)[:200])
    if body.get("action") == "setup":
        raise Failure("NO_CREDENTIAL", "Derive holds an account for this wallet, but this butler has no trading "
                                       "key for it; `derive.py setup` registers one")
    view = body.get("account") or {}
    if not view.get("exists"):
        return {"ok": True, "status": "not_used"}
    return {"ok": True, "status": "done", "data": to_portfolio(address, view)}


def _args(argv):
    address, i = None, 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("UNEXPECTED", ("unknown argument %s" % arg)[:200])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("UNEXPECTED", "--address is the wallet's 0x address")
    return rail.checksummed(address)


def main(argv):
    try:
        out = read(_args(argv))
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
    except Exception as e:  # noqa: BLE001 - the sync takes one envelope, whatever happened
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": ("%s: %s" % (type(e).__name__, e))[:200]}}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
