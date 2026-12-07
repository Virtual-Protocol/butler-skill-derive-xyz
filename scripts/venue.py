#!/usr/bin/env python3
"""Closing a duty wallet out of Derive, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

`precheck` says what the wallet's Derive account still holds and changes nothing. `withdraw`
cancels every resting order and withdraws the free USDC to that same wallet on Ethereum, never
anywhere else. It never sells an option at the market, with `--all` or without: a thin option
book can take most of what one is worth, and an option left alone settles to cash at its expiry,
which the next run withdraws. Each one is reported kept. It is safe to run again: each run starts
from what Derive holds now.

Derive shows an account only to a key the wallet registered, so both read under the trading key
derive.py keeps in the vault for the wallet. Cancels and the withdrawal are derive.py's own
commands, signed hands-free by the duty's wallet (--auto-execute), and only as the one the
Butler pinned.
"""
import json
import os
import re
import subprocess
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import account  # noqa: E402
import portfolio  # noqa: E402
import rail  # noqa: E402

VENUE = "derive-xyz"
ROWS_MAX = 200
#: The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
#: Derive's withdrawal fee is capped at $1 (derive.py WITHDRAW_MAX_FEE_USD): no more is never worth it.
DUST_USD = 1.0
CASH_TITLE = "USDC to this wallet on Ethereum"
DUST_TITLE = "Derive balance no larger than its withdrawal fee"
OPTION_KEPT = "settles to cash at expiry; a teardown never sells an option at the market"


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return "%s %s %s" % ("Bought" if p["size"] > 0 else "Sold", account.js_str(abs(p["size"])), p["instrument"])


def _read(address):
    """The account view, None when Derive has none for the wallet; raises when it cannot be read."""
    portfolio.read_only()
    if not account.derive_subaccount_ids(address):
        return None
    body = account.read_derive(address)
    if body.get("action") == "setup":
        raise rail.Refused("Derive holds an account for this wallet, but this butler has no trading key for it")
    view = body.get("account") or {}
    return view if view.get("exists") else None


def precheck(address):
    """`freeUsd` is the USDC a withdrawal can gather now. Derive lists no deposit or withdrawal
    still on its way that the helper reads, so nothing is in transit."""
    try:
        view = _read(address)
    except (rail.Refused, rail.Unreadable) as exc:
        return _unreadable("Derive could not be read for this wallet: %s" % exc)
    if view is None:
        return _empty()
    positions, orders = view.get("positions") or [], view.get("openOrders") or []
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        return _unreadable("too many positions or orders to list")
    free = float(view.get("freeForNewPutsUsd") or 0)
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": free if free > DUST_USD else 0,
           "inTransitUsd": 0, "positions": [], "orders": []}
    for p in positions:
        out["positions"].append({"key": p["instrument"], "title": _title(p),
                                 "valueUsd": None if p["valueUsd"] is None else abs(p["valueUsd"]), "closable": False})
    for o in orders:
        held, calls = account.resting_reserve([o], account.derive_parts)
        out["orders"].append({"key": o["orderId"], "title": "%s %s %s at $%s" % (
            o["side"], account.js_str(o["size"] - o["filledSize"]), o["instrument"],
            account.usd2(o["limitPricePerUnitUsd"])), "reservedUsd": round(held, 2) if held > 0 and not calls else None})
    if 0.01 <= free <= DUST_USD:
        out["held"] = [{"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2)}]
    return out


def _helper(address, *argv, timeout=40):
    """One derive.py command as the duty's wallet, signed hands-free; run again while it waits on its
    own signature (the first run files the card, the next carries it out). (JSON answer, error)."""
    cmd = [sys.executable, os.path.join(HERE, "derive.py"), *argv, "--wallet", address, "--auto-execute"]
    for _ in range(3):
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, "derive.py did not answer in %d s" % timeout
        if done.returncode != 0:
            return None, (done.stderr.strip().splitlines() or ["derive.py exited %d" % done.returncode])[-1][:200]
        try:
            out = json.loads(done.stdout)
        except ValueError:
            return None, "derive.py did not answer JSON"
        if not out.get("waiting_for"):
            return out, None
    return None, "the duty's wallet did not sign by itself"


def withdraw(address, everything, now=time.time):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    view = _read(address)
    if view is None:
        return out

    for o in view.get("openOrders") or []:
        if now() - started > BUDGET:
            out["pending"].append({"key": o["orderId"], "title": "order still resting", "valueUsd": 0, "approvalId": None})
            continue
        got, why = _helper(address, "cancel", "--order-id", o["orderId"], "--subaccount", str(o["accountId"]),
                           "--idempotency-key", "teardown:%d:cancel:%s" % (stamp, o["orderId"][:40]))
        if why:
            out["kept"].append({"key": o["orderId"], "title": ("order not cancelled (%s)" % why)[:200], "valueUsd": 0,
                                "reason": "close_failed"})

    for p in view.get("positions") or []:
        value = None if p["valueUsd"] is None else abs(p["valueUsd"])
        out["kept"].append({"key": p["instrument"], "title": ("%s: %s" % (_title(p), OPTION_KEPT))[:200],
                            "valueUsd": value, "reason": "not_closable" if everything else "position_kept"})

    # Cancelled orders free what they held back: read again for what can come out now.
    view = _read(address) or {}
    free = float(view.get("freeForNewPutsUsd") or 0)
    if free < 0.01:
        return out
    if free <= DUST_USD:
        out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2), "reason": "below_minimum"})
        return out
    cash = {"key": "cash", "title": CASH_TITLE, "valueUsd": round(free - DUST_USD, 2)}
    if now() - started > BUDGET:
        out["pending"].append({**cash, "approvalId": None})
        return out
    got, why = _helper(address, "withdraw", "--all",
                       "--idempotency-key", "teardown:%d:withdraw" % stamp, timeout=60)
    if why:
        out["kept"].append({**cash, "title": ("%s: %s" % (CASH_TITLE, why))[:200], "reason": "refused"})
    else:
        # Derive pays out on Ethereum about 20 minutes later; the next precheck no longer counts it.
        out["pending"].append({**cash, "approvalId": None})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise rail.Refused("the command is precheck or withdraw")
    cmd, address, mode, i = argv[0], None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise rail.Refused("unknown argument %s" % arg)
        i += 1
    # The Butler asks about a duty's Solana wallet too; Derive has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise rail.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise rail.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise rail.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, rail.checksummed(address), mode == "--all"


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything)
    except Exception as e:  # noqa: BLE001
        if cmd != "precheck":
            # Not the contract's shape on purpose: the Butler then treats the venue as not emptied.
            sys.stderr.write("error: %s\n" % e)
            return 1
        out = _unreadable("%s: %s" % (type(e).__name__, e))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
