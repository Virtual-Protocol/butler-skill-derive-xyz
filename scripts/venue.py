#!/usr/bin/env python3
"""Closing a duty wallet out of Derive, for the Butler's teardown and a copy's Stop (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json [--idempotency-key K]
    venue.py withdraw --idempotency-key K       as a copy program runs its old `exit`

`precheck` says what the wallet's Derive account still holds and changes nothing. `withdraw`
cancels every resting order and withdraws the free USDC to that same wallet on Ethereum, never
anywhere else. With `--all` it first closes each option at market, one at a time (sold notes
first), but only when that is fair: the top of the book is within 10% of Derive's mark, or costs
no more than $1 over it (under it, for a bought option) for the whole position. The close is an
IOC reduce-only order bounded at that limit, never past it. An option outside the rule, with no
counterparty, expired, or that Derive refuses is kept with the reason and its expiry day; an
option left alone settles to cash at expiry, and the Butler runs the teardown again on each sync.
`--cash` closes nothing. It is safe to run again: each run starts from what Derive holds now. The
answer adds `empty` (nothing left but cash it sent, or dust under Derive's minimum; a deposit still on
its way in, or deposits that cannot be checked, are `pending` rows and keep it false), `withdrawalSent`
(what this run sent, net of Derive's fee) and `holdUntil` when an option is kept until it settles.

Under `--idempotency-key` (`Stop`; a copy's Stop passes `copyexit:<stopId>`): the same steps and the same fair-close rule, each
close labelled with the key, nothing sent twice under it, and `ok`, `empty`, `withdrawalSent` (net of
Derive's fee, over every run under the key) and `holdUntil` (unix seconds, left out when none) beside
the answer. Its free cash does not wait behind an option that cannot be closed now: it leaves at once
and the rest follows in a later run. While a close is only unfinished, or filled in this run, the cash
waits, so the usual exit pays Derive's fee once. Only the withdrawal is signed by the wallet then (and
a trading key, when the copy was stopped before it had one): cancels and closes are the key's own.
Only a copy's Stop (`is_copy`) also waits for the copy's first deposit and forgets its setup when empty.

Derive shows a whole account only to a login, so both read under the trading key derive.py keeps in
the vault for the wallet. Cancels, closes and the withdrawal are derive.py's own commands, signed
hands-free by the duty's wallet (--auto-execute), and only as the one the Butler pinned.

An account opened before this skill (by Butler's old options rail) has no key here, and a pinned vault
makes none. precheck then reads it with no login at all (Derive's public margin read: cash and options,
no resting orders, an order row where orders hold margin back). withdraw logs in with the wallet's own
signature and has the wallet sign each close, transfer and the withdrawal itself, which its
tearing-down duty gives at once; outside a duty's run it signs nothing and keeps the account
(`refused`).
"""
import argparse
import concurrent.futures
import datetime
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
import derive  # noqa: E402
import rail  # noqa: E402
import transit  # noqa: E402

VENUE = "derive-xyz"
ROWS_MAX = 200
ROW_TITLE_MAX = 200
#: The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
CLOSE_BY = 60
HARD_STOP = 110
PRICE_SECONDS = 10
CLOSE_WITHIN = 0.10
CLOSE_EXTRA_USD = 1.0
#: Derive's withdrawal fee is capped at $1 (derive.py WITHDRAW_MAX_FEE_USD): no more is never worth it.
DUST_USD = 1.0
CASH_TITLE = "USDC to this wallet on Ethereum"
CASH_ONCE_TITLE = "cash comes out once every position is closed"
DUST_TITLE = "Derive balance no larger than its withdrawal fee"
OPTION_KEPT = "this run closes no option; it settles to cash at expiry"
EXPIRED_KEPT = "expired %s; settles to cash, next run withdraws"
KEY = re.compile(r"^[A-Za-z0-9:_-]{1,96}$")
#: Why an option cannot be closed now; any other reason is a close that failed and is tried again.
UNCLOSABLE = ("price_too_far", "no_counterparty", "not_closable", "position_kept")
#: A copy's cash waits this many runs for a close or a cancel that keeps failing, then leaves without it.
STOP_TRIES = 3
#: A settled option's cash reaches the account within this of its expiry.
SETTLE_MARGIN_SEC = 2 * 3600
#: Derive's balance can lag a withdrawal it has taken: the next one under a key waits this long.
WITHDRAW_GAP_SEC = 120
DEPOSIT_TITLE = "deposit on its way into Derive; withdrawn once it is credited"
DEPOSIT_UNREAD = "deposits into Derive could not be checked (%s)"
ASSET_KEPT = "not withdrawn by this skill; withdraw it at derive.xyz"
UNSEEN_ORDERS_TITLE = "resting orders on Derive subaccount %s, listed once the wallet signs in"
PERP_KEPT = "a perp is not closed by this skill; close it at derive.xyz"


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return "%s %s %s" % ("Bought" if p["size"] > 0 else "Sold", account.js_str(abs(p["size"])), p["instrument"])


_OWNER_LOGIN = {}


def keyless(address):
    """Whether this butler holds no trading key for the wallet: an account opened before this skill."""
    return account.derive_read_cred(address) is account.NEEDS_SETUP


def _read(address, before=None, signed=False):
    """The account view, None when Derive has none for the wallet; raises when it cannot be read. With no
    trading key, the keyless read (no resting orders), or with `signed` the wallet's own login."""
    portfolio.read_only()
    has = bool(account.derive_subaccount_ids(address))
    bare = has and keyless(address)
    if before:
        before(has, bare)
    if not has:
        return None
    if not bare:
        body = account.read_derive(address)
    elif signed:
        if address not in _OWNER_LOGIN:
            _OWNER_LOGIN[address] = rail.owner_login(address)
        body = account.read_derive(address, headers=_OWNER_LOGIN[address])
    else:
        body = account.read_derive_public(address)
    if body.get("action") == "setup":
        raise rail.Refused("Derive holds an account for this wallet, but this butler has no trading key for it")
    view = body.get("account") or {}
    return view if view.get("exists") else None


def _book(instrument, size):
    try:
        return derive.prepare(instrument, size), None
    except derive.NotFilled as exc:
        return None, ("not_closable", str(exc))
    except (rail.Refused, rail.Unreadable) as exc:
        return None, ("unreadable", "its price could not be read: %s" % exc)


def _iso(sec):
    return datetime.datetime.fromtimestamp(sec, datetime.timezone.utc).isoformat(timespec="seconds")


def _per_unit(value):
    n = derive.num(value)
    return n if n > 0 else None


def _unpriced(p, reason="no_counterparty"):
    mark = p.get("markPerUnitUsd")
    return {"fairPrice": mark if mark and mark > 0 else None, "closePrice": None, "closable": False,
            "reason": reason}


def _priced(p, now):
    if (p.get("expirySec") or 0) <= now():
        return _unpriced(p, "position_kept")
    row = _unpriced(p)
    prepared, bad = _book(p["instrument"], abs(p["size"]))
    if bad:
        return row
    inst, ticker, _, ceiling = prepared
    row["fairPrice"] = _per_unit(ticker.get("M")) or row["fairPrice"]
    row["closePrice"] = _per_unit(ticker.get("a" if p["size"] < 0 else "b"))
    fair = fair_close(p["size"], ticker, inst.get("tick_size"), ceiling, derive.platform_fee_rate())
    row["closable"] = fair[0] is not None
    row["reason"] = None if row["closable"] else fair[1]
    return row


def _prices(positions, now, seconds):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
    futures = [pool.submit(_priced, p, now) for p in positions]
    concurrent.futures.wait(futures, timeout=max(seconds, 0))
    pool.shutdown(wait=False, cancel_futures=True)
    out = []
    for p, f in zip(positions, futures):
        try:
            out.append(f.result(timeout=0))
        except Exception:  # noqa: BLE001 - a price that could not be read leaves the option unclosable
            out.append(_unpriced(p))
    return out


STEP_LABELS = {"cancel_orders": "Cancel open orders", "close_positions": "Close positions",
               "withdraw": "Withdraw USDC to this wallet on Ethereum"}
HELD_REASONS = ("price_too_far", "no_counterparty", "position_kept")


def steps(out, moving, reasons, cash=None):
    cash = out["freeUsd"] if cash is None else cash
    orders, positions = out["orders"], out["positions"]
    rows = []

    def add(key, state, **extra):
        rows.append({"key": key, "label": STEP_LABELS[key], "state": state, **extra})

    add("cancel_orders", "current" if orders else "skipped", count=len(orders))
    if positions:
        held = [p for p in positions if not p["closable"]]
        extra = {"count": len(positions)}
        if held:
            extra["reason"] = next((r for r in HELD_REASONS if r in reasons), "no_counterparty")
            extra["holdUntil"] = out["holdUntil"]
        add("close_positions", "pending" if orders else "current", **extra)
    else:
        add("close_positions", "skipped", count=0)
    items = moving.get("items") or []
    leaving = [i for i in items if i.get("kind") != "deposit" and not i.get("deliveredAt")]
    arriving = sum(i.get("amountUsd") or 0 for i in items if i.get("kind") == "deposit" and not i.get("deliveredAt"))
    if leaving:
        add("withdraw", "current", usd=round(sum(i.get("amountUsd") or 0 for i in leaving) + cash, 2),
            since=_iso(min(i["at"] for i in leaving)))
    elif cash > 0 or arriving > 0:
        add("withdraw", "pending" if orders or positions or arriving > 0 else "current",
            usd=round(cash + arriving, 2))
    elif any(h["key"] == "dust" for h in out["held"]):
        add("withdraw", "skipped", usd=0, reason="below_minimum")
    else:
        add("withdraw", "skipped", usd=0)
    return rows


MOVE_ID = re.compile(r"[^A-Za-z0-9:_.-]")


def _move_id(*parts):
    return MOVE_ID.sub("-", ":".join(str(p) for p in parts))[:80]


def _tx(value):
    return value if isinstance(value, str) and 0 < len(value) <= 120 else None


def _baseline(seen, balance, at):
    return {"chainId": seen.get("chainId", 1) if seen else 1, "token": seen.get("token", transit.USDC) if seen
            else transit.USDC, "balance": balance, "at": _iso(at)}


def moves_of(moving, wallet=None):
    out = []
    for i in moving.get("items") or []:
        usd = round(float(i.get("amountUsd") or 0), 2)
        if i.get("kind") == "deposit":
            ref = i.get("txHash") or (i.get("actionId") is not None and "action-%s" % i["actionId"]) \
                or "%s-%s" % (i.get("at"), usd)
            move = {"id": _move_id("dep", ref), "dir": "in", "usd": usd, "startedAt": _iso(i["at"])}
            if _tx(i.get("txHash")):
                move["txHash"] = i["txHash"]
            if i.get("tradeId"):
                move["tradeId"] = i["tradeId"]
            if i.get("deliveredAt"):
                move["deliveredAt"] = _iso(i["deliveredAt"])
            kept = i.get("wallet") if isinstance(i.get("wallet"), dict) else None
            if kept and isinstance(kept.get("balance"), (int, float)) and isinstance(kept.get("at"), (int, float)):
                move["wallet"] = _baseline(None, kept["balance"], kept["at"])
        else:
            ref = i.get("id") or "op-%s" % (i.get("operationId") or "%s-%s" % (i.get("at"), usd))
            move = {"id": _move_id("wd", ref), "dir": "out", "usd": usd, "startedAt": _iso(i["at"]),
                    "maxFeeUsd": float(derive.WITHDRAW_MAX_FEE_USD)}
            if _tx(i.get("txHash")):
                move["txHash"] = i["txHash"]
            if i.get("deliveredAt"):
                move["deliveredAt"] = _iso(i["deliveredAt"])
            kept = i.get("wallet") if isinstance(i.get("wallet"), dict) else None
            if kept and isinstance(kept.get("balance"), (int, float)) and isinstance(kept.get("at"), (int, float)):
                move["wallet"] = _baseline(wallet, kept["balance"], kept["at"])
            elif wallet and wallet["readAt"] <= i["at"]:
                move["wallet"] = _baseline(wallet, wallet["balance"], wallet["readAt"])
        out.append(move)
    return out


def moving_now(address, has_account, now=time.time, deadline=None):
    return transit.in_transit(address, now, account=has_account, deadline=deadline)


def close_out(address, view, now=time.time, deadline=None, moving=None):
    """What closing the wallet out of Derive faces now, from one account `view` (None: no account).
    Raises rail.Unreadable when it cannot be told: withdrawals in flight that cannot be checked, or too
    many rows to list."""
    if moving is None:
        moving = moving_now(address, view is not None, now, deadline)
    if moving["unreadable"]:
        raise rail.Unreadable(moving["unreadable"])
    moves = moves_of(moving)
    out = {"freeUsd": 0, "inTransitUsd": round(sum(m["usd"] for m in moves if not m.get("deliveredAt")), 2),
           "positions": [], "orders": [], "held": [], "holdUntil": None}
    out["held"].extend(moving.get("held") or [])
    unset = [i for i in moving.get("items") or [] if i.get("kind") != "deposit" and not i.get("wallet")]
    if out["inTransitUsd"] > 0 or unset:
        read_at = int(now())
        seen = transit.landing(address, deadline or now() + transit.BUDGET_SEC, now)
        if seen and out["inTransitUsd"] > 0:
            out["landing"] = seen
        if seen:
            for i in unset:
                if i.get("id"):
                    transit.note_baseline(address, i["id"], seen["balance"], read_at)
            moves = moves_of(moving, {**seen, "readAt": read_at})
    out["moves"] = moves
    sent_to = transit.deposit_to(address)
    if sent_to:
        out["depositTo"] = sent_to
    if view is None:
        out["steps"] = steps(out, moving, set())
        return out
    positions, orders = view.get("positions") or [], view.get("openOrders") or []
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        raise rail.Unreadable("too many positions or orders to list")
    reserves = [account.resting_reserve([o], account.derive_parts) for o in orders]
    reserved = sum(held for held, calls in reserves if held > 0 and not calls)
    # A keyless read lists no resting order, only what orders hold back per subaccount.
    reserved += sum(o.get("reservedUsd") or 0 for o in view.get("unseenOrders") or [])
    buyback = sum(abs(p["valueUsd"]) for p in positions if p["size"] < 0 and p["valueUsd"] is not None)
    usdc = view.get("usdc")
    if usdc is None:
        cash = max(float(view.get("freeForNewPutsUsd") or 0), 0.0)
        spare = cash
    else:
        cash = max(float(usdc) - buyback, 0.0)
        spare = max(cash - reserved, 0.0)
    out["freeUsd"] = round(spare, 2) if cash > DUST_USD else 0
    seconds = PRICE_SECONDS if deadline is None else min(PRICE_SECONDS, deadline - now())
    later, reasons = [], set()
    for p, row in zip(positions, _prices(positions, now, seconds)):
        if not row["closable"]:
            reasons.add(row.get("reason") or "no_counterparty")
        expiry = p.get("expirySec") or 0
        sold = p["size"] < 0
        title = _title(p)
        out["positions"].append({
            "key": str(p["instrument"])[:120], "title": title[:ROW_TITLE_MAX],
            "valueUsd": None if p["valueUsd"] is None else (0.0 if sold else abs(p["valueUsd"])),
            "size": p["size"], "fairPrice": row["fairPrice"], "fairSource": "mark" if row["fairPrice"] else None,
            "closePrice": row["closePrice"], "entryPrice": p.get("entryPricePerUnitUsd"),
            "expiresAt": _iso(expiry) if expiry else None, "closable": row["closable"]})
        if not row["closable"] and expiry > now():
            later.append(expiry)
    out["holdUntil"] = _iso(max(later)) if later else None
    for o in view.get("unseenOrders") or []:
        out["orders"].append({"key": "orders:%s" % o["subaccountId"], "title": UNSEEN_ORDERS_TITLE % o["subaccountId"],
                              "reservedUsd": o["reservedUsd"]})
    for o in orders:
        held, calls = account.resting_reserve([o], account.derive_parts)
        out["orders"].append({"key": str(o["orderId"])[:120], "title": ("%s %s %s at $%s" % (
            o["side"], account.js_str(o["size"] - o["filledSize"]), o["instrument"],
            account.usd2(o["limitPricePerUnitUsd"])))[:ROW_TITLE_MAX], "reservedUsd": round(held, 2) if held > 0 and not calls else None})
    if 0.01 <= cash <= DUST_USD:
        out["held"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": round(cash, 2)})
    if usdc is not None and buyback > float(usdc) + 0.005:
        out["held"].append({"key": "underwater", "valueUsd": 0, "title": (
            "Buying back the sold options costs $%s, more than the $%s USDC held: cash counts as $0" % (
                account.usd2(buyback), account.usd2(float(usdc))))[:ROW_TITLE_MAX]})
    out["steps"] = steps(out, moving, reasons, cash if cash > DUST_USD else 0)
    return out


def precheck(address, now=time.time):
    """`freeUsd` is the USDC a withdrawal can gather now; `inTransitUsd` is what a withdrawal sent
    earlier has not yet landed on Ethereum, which keeps the duty from being deleted. The numbers are
    close_out's, the same ones the portfolio read reports."""
    moving = {}

    def before(has, bare):
        # Derive's withdrawal history shows only to a login; with no key, the ledger and the chain alone.
        moving["now"] = moving_now(address, has and not bare, now)

    try:
        view = _read(address, before=before)
    except (rail.Refused, rail.Unreadable) as exc:
        return _unreadable("Derive could not be read for this wallet: %s" % exc)
    try:
        got = close_out(address, view, now, moving=moving.get("now"))
    except rail.Unreadable as exc:
        return _unreadable(exc)
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": got["freeUsd"],
           "inTransitUsd": got["inTransitUsd"],
           "positions": [{k: p[k] for k in POSITION_FIELDS if p.get(k) is not None} for p in got["positions"]],
           "orders": got["orders"], "steps": got["steps"]}
    if got["held"]:
        out["held"] = got["held"]
    if got.get("landing"):
        out["landing"] = got["landing"]
    out["moves"] = got["moves"]
    if got.get("depositTo"):
        out["depositTo"] = got["depositTo"]
    return out


POSITION_FIELDS = ("key", "title", "valueUsd", "closable", "size", "fairPrice", "fairSource",
                   "closePrice", "entryPrice", "expiresAt")


def _helper(address, *argv, timeout=40, deadline=None, now=time.time):
    cmd = [sys.executable, os.path.join(HERE, "derive.py"), *argv, "--wallet", address, "--auto-execute"]
    for _ in range(3):
        limit = timeout if deadline is None else min(timeout, deadline - now())
        if limit < 5:
            return None, "no time left in this run"
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=limit)
        except subprocess.TimeoutExpired:
            return None, "derive.py did not answer in %d s" % limit
        if done.returncode != 0:
            return None, (done.stderr.strip().splitlines() or ["derive.py exited %d" % done.returncode])[-1][:200]
        try:
            out = json.loads(done.stdout)
        except ValueError:
            return None, "derive.py did not answer JSON"
        if not out.get("waiting_for"):
            return out, None
    return None, "the duty's wallet did not sign by itself"


def fair_edge(size, mark, within=CLOSE_WITHIN):
    """The furthest from the mark a close may go, per contract: `within` of it, or CLOSE_EXTRA_USD for
    the whole position, whichever is more. Above the mark to buy a sold option back, under it to sell."""
    if size < 0:
        return max(mark * (1 + within), mark + CLOSE_EXTRA_USD / -size)
    return min(mark * (1 - within), mark - CLOSE_EXTRA_USD / size)


def fair_close(size, ticker, tick, ceiling, rate):
    n = abs(size)
    mark, ask, bid = derive.num(ticker.get("M")), derive.num(ticker.get("a")), derive.num(ticker.get("b"))
    ask_size, bid_size = derive.num(ticker.get("A")), derive.num(ticker.get("B"))
    t = derive.num(tick)
    if not mark > 0:
        return None, "no_counterparty", "Derive shows no mark price"
    if size < 0:
        if not ask > 0 or ask_size + 1e-9 < n:
            return None, "no_counterparty", "nobody offers the full %s on the book" % account.js_str(n)
        top = fair_edge(size, mark)
        if ask > top + 1e-9:
            return None, "price_too_far", "ask %s vs mark %s: %+.0f%%, $%s over" % (
                ask, mark, (ask / mark - 1) * 100, account.usd2((ask - mark) * n))
        return "--max-cost", derive.num(derive.floor_to_tick(top, tick)) * n * (1 + rate) + ceiling
    if not bid > 0 or bid_size + 1e-9 < n:
        return None, "no_counterparty", "nobody bids for the full %s on the book" % account.js_str(n)
    low = fair_edge(size, mark)
    if bid + 1e-9 < derive.num(derive.ceil_to_tick(max(low, t), tick)):
        return None, "price_too_far", "bid %s vs mark %s: %+.0f%%, $%s under" % (
            bid, mark, (bid / mark - 1) * 100, account.usd2((mark - bid) * n))
    floor = derive.num(derive.ceil_to_tick(max(low, t, (ceiling + 0.01) / (n * (1 - rate))), tick))
    if bid + 1e-9 < floor:
        return None, "no_counterparty", "Derive's fees would take all of the bid of %s" % bid
    return "--min-proceeds", floor * n * (1 - rate) - ceiling


def _row_title(text, p, ending=None):
    tail = ending or " \u00b7 expires %s" % account.day(p["expirySec"])
    return text[:ROW_TITLE_MAX - len(tail)] + tail


def _kept(p, reason, text):
    value = None if p["valueUsd"] is None else abs(p["valueUsd"])
    return "kept", {"key": p["instrument"], "title": _row_title("%s: %s" % (_title(p), text), p), "valueUsd": value,
                    "reason": reason}


def _close(address, p, stamp, deadline, bound, now=time.time, stop=None):
    n = abs(p["size"])
    sold = p["size"] < 0
    got, why = stop.close(p["instrument"], n, bound) if stop else \
        _helper(address, "close", "--instrument", p["instrument"], "--size", repr(n), "--order", "ioc",
                bound[0], repr(bound[1]), "--idempotency-key",
                "teardown:%d:close:%s:%s" % (stamp, p["instrument"], p.get("subaccountId", "x")),
                deadline=deadline, now=now)
    if why:
        return [_kept(p, "close_failed", "close refused (%s)" % why)]
    if got.get("filled_size") is None:
        return [_kept(p, "close_failed", "fill unknown")]
    filled = derive.num(got.get("filled_size"))
    if filled <= 0:
        return [_kept(p, "close_failed", "the close filled nothing")]
    paid = got.get("total_cost_usd") if sold else got.get("net_usd")
    done = min(filled, n)
    rows = [("moved", {"key": p["instrument"],
                       "title": ("%s %s %s at market" % ("Bought back" if sold else "Sold back", account.js_str(done),
                                                         p["instrument"]))[:ROW_TITLE_MAX],
                       "valueUsd": None if paid is None else abs(paid), "txHash": None})]
    if done + 1e-9 < n:
        rest = dict(p, size=(n - done) * (-1 if sold else 1), valueUsd=None)
        rows.append(_kept(rest, "no_counterparty", "%s of %s left: the book filled only part" % (
            account.js_str(n - done), account.js_str(n))))
    return rows


def _position(address, p, stamp, started, now, blocked=(), stop=None):
    value = None if p["valueUsd"] is None else abs(p["valueUsd"])
    if (p.get("expirySec") or 0) <= now():
        return [("kept", {"key": p["instrument"],
                          "title": ("%s: %s" % (_title(p), EXPIRED_KEPT % account.day(p["expirySec"])))[:ROW_TITLE_MAX],
                          "valueUsd": value, "reason": "position_kept"})]
    later = [("pending", {"key": p["instrument"], "title": _row_title(
        "%s: close-out continues next run" % _title(p), p), "valueUsd": value, "approvalId": None})]
    if p["instrument"] in blocked:
        return [_kept(p, "close_failed", "an order on it could not be cancelled")]
    if now() - started > CLOSE_BY:
        return later
    n = abs(p["size"])
    prepared, bad = _book(p["instrument"], n)
    if bad:
        return [_kept(p, *bad)]
    if now() - started > BUDGET:
        return later
    inst, ticker, _, ceiling = prepared
    fair = fair_close(p["size"], ticker, inst.get("tick_size"), ceiling, derive.platform_fee_rate())
    if fair[0] is None:
        return [_kept(p, fair[1], fair[2])]
    return _close(address, p, stamp, started + BUDGET, fair, now, stop)


def net_sent(got):
    """What a withdrawal derive.py sent brings to the wallet: its USDC less Derive's fee (the $1 cap when
    Derive gave none)."""
    fee = derive.num((got.get("derive") or {}).get("fee"))
    return max(0.0, derive.num(got.get("withdrawn_usdc")) - (fee if fee > 0 else DUST_USD))


def hold_until(holds, now):
    """`holdUntil` for options kept until they settle: the latest expiry and the time Derive takes to
    credit it, at least SETTLE_MARGIN_SEC / 2 from now."""
    return int(max(max(holds) + SETTLE_MARGIN_SEC, now() + SETTLE_MARGIN_SEC / 2))


def arriving(address, out, deadline, now=time.time):
    """A deposit still on its way into Derive (or deposits that could not be checked) as `pending` rows:
    its cash shows only once credited, so the venue is not empty until then."""
    try:
        got = transit.deposits_in_transit(address, now, deadline)
    except Exception as exc:  # noqa: BLE001
        got = {"items": [], "unreadable": str(exc) or type(exc).__name__}
    if got.get("unreadable"):
        out["pending"].append({"key": "deposit", "title": (DEPOSIT_UNREAD % got["unreadable"])[:ROW_TITLE_MAX],
                               "valueUsd": None, "approvalId": None})
    for i in got.get("items") or []:
        if i.get("deliveredAt"):
            continue
        ref = i.get("txHash") or (i.get("actionId") is not None and "action-%s" % i["actionId"]) or i.get("at")
        out["pending"].append({"key": _move_id("dep", ref), "title": DEPOSIT_TITLE,
                               "valueUsd": derive.num(i.get("amountUsd")) or None, "approvalId": None})
    return out


def withdraw(address, everything, now=time.time, stop=None):
    """`stop` is a keyed exit (`Stop`), which signs, sends and counts in its own way; with none this is a
    duty's teardown, and the answer adds this run's `empty`, `withdrawalSent` and `holdUntil`."""
    out = _withdraw(address, everything, now, stop)
    if stop is None:
        sent, holds = out.pop("_sent", None), out.pop("_holds", [])
        before = len(out["pending"])
        arriving(address, out, now() + transit.BUDGET_SEC, now)
        out["withdrawalSent"] = round(sent["valueUsd"], 2) if sent else 0
        out["empty"] = all(k.get("reason") == "below_minimum" for k in out["kept"]) \
            and all(row is sent for row in out["pending"][:before]) and len(out["pending"]) == before
        if holds and not out["empty"]:
            out["holdUntil"] = hold_until(holds, now)
    return out


def _hold(out, p, rows, stop):
    """A duty teardown's note of an option kept until it settles, for `holdUntil` (a Stop keeps its own)."""
    if stop is None and p.get("expirySec") and any(
            bucket == "kept" and row.get("reason") in UNCLOSABLE for bucket, row in rows):
        out.setdefault("_holds", []).append(p["expirySec"])


def _withdraw(address, everything, now, stop):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = stop.started if stop else now()
    stamp = int(started)
    hard_stop = started + HARD_STOP
    try:
        view = _read(address, signed=True)
    except rail.Refused as exc:
        if stop or not keyless(address):
            raise
        # An account opened before this skill, outside its duty's own run: nothing signs for it here.
        out["kept"].append({"key": "account", "title": ("Derive account not closed out: %s" % exc)[:ROW_TITLE_MAX],
                            "valueUsd": None, "reason": "refused"})
        return out
    if stop:
        stop.saw(view)
    if view is None:
        return out

    blocked = set()
    left = False
    for o in view.get("openOrders") or []:
        if now() - started > BUDGET:
            out["pending"].append({"key": o["orderId"], "title": "order still resting", "valueUsd": 0, "approvalId": None})
            left = True
            continue
        got, why = stop.cancel(o) if stop else \
            _helper(address, "cancel", "--order-id", o["orderId"], "--subaccount", str(o["accountId"]),
                    "--idempotency-key", "teardown:%d:cancel:%s" % (stamp, o["orderId"][:40]), deadline=hard_stop, now=now)
        if why:
            blocked.add(o["instrument"])
            left = left or not stop or stop.tries_again(o["orderId"])
            out["kept"].append({"key": o["orderId"], "title": ("order not cancelled (%s)" % why)[:200], "valueUsd": 0,
                                "reason": "close_failed"})

    positions = view.get("positions") or []
    if everything:
        for p in sorted(positions, key=lambda r: r["size"] >= 0):
            rows = _position(address, p, stamp, started, now, blocked, stop)
            for bucket, row in rows:
                out[bucket].append(row)
            unfinished = stop.waits_for(p, rows) if stop else any(bucket != "moved" for bucket, _ in rows)
            left = left or unfinished
            _hold(out, p, rows, stop)
    else:
        for p in positions:
            bucket, row = _kept(p, "position_kept", OPTION_KEPT)
            out[bucket].append(row)
            if stop:
                stop.waits_for(p, [(bucket, row)])
            _hold(out, p, [(bucket, row)], stop)

    if now() - started > BUDGET:
        out["pending"].append({"key": "cash", "title": CASH_TITLE, "valueUsd": 0, "approvalId": None})
        return out
    # Cancelled orders free what they held back: read again for what can come out now.
    try:
        view = _read(address, signed=True) or {}
    except (rail.Refused, rail.Unreadable):
        if not (out["moved"] or out["kept"] or out["pending"]):
            raise
        out["pending"].append({"key": "cash", "title": CASH_TITLE, "valueUsd": 0, "approvalId": None})
        return out
    if stop:
        stop.after = view
    usdc = view.get("usdc")
    free = float(usdc) if usdc is not None and not (view.get("positions") or []) else float(
        view.get("freeForNewPutsUsd") or 0)
    if free < 0.01:
        return out
    if free <= DUST_USD:
        out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2), "reason": "below_minimum"})
        return out
    if everything and left:
        out["pending"].append({"key": "cash", "title": CASH_ONCE_TITLE, "valueUsd": round(free, 2), "approvalId": None})
        return out
    cash = {"key": "cash", "title": CASH_TITLE, "valueUsd": round(free - DUST_USD, 2)}
    if now() - started > BUDGET:
        out["pending"].append({**cash, "approvalId": None})
        return out
    got, why = stop.withdraw(free) if stop else \
        _helper(address, "withdraw", "--all",
                "--idempotency-key", "teardown:%d:withdraw" % stamp, timeout=60, deadline=hard_stop, now=now)
    if why:
        out["kept"].append({**cash, "title": ("%s: %s" % (CASH_TITLE, why))[:200], "reason": "refused"})
    else:
        # Derive pays out on Ethereum about 20 minutes later; the next precheck no longer counts it.
        out["pending"].append({**cash, "approvalId": None})
        if not stop and got is not None:
            if got.get("withdrawn_usdc") is not None:
                out["pending"][-1]["valueUsd"] = round(net_sent(got), 2)
            out["_sent"] = out["pending"][-1]
    return out


class Stop:
    """A copy's Stop under its key, as `withdraw` runs it: what earlier runs under the key did, kept in the
    copy commands' state, and the steps done in this process. A close's approval card would ask the wallet
    to sign, so a Stop's cancels and closes go out on the trading key alone (derive.COPYING); no command
    line can ask for that."""

    def __init__(self, address, key, started, now=time.time):
        self.address, self.key, self.started, self.now = address, key, started, now
        self.state = derive.CopyState("exit", key)
        self.s = self.state.data
        self.s.setdefault("withdrawn", 0.0)
        self.trader = self.after = self.sent_now = None
        self.exists = True
        self.listed = False
        self.holds = []

    def prepare(self):
        """The trading key (set up hands-free when the copy was stopped before it had one), and a withdrawal
        an earlier run left open carried on."""
        self.trader = derive.exit_trader(self.address)
        if self.trader is None:
            raise rail.Unreadable("the trading key is still being set up; nothing was closed")
        key = self.s.get("card")
        if not key:
            return
        if rail.load_approval(key) is None:
            # Cut off before anything was signed, or its record is in another HOME: then the shared
            # ledger, written before every send, says whether it went out.
            sent = [r for r in transit._read()["records"].get(self.address.lower(), [])
                    if r["at"] >= int(self.s.get("withdraw_at", 0))]
            self.s.pop("card")
            if sent:
                self.unclear(sent[-1]["amountUsd"])
            self.state.save()
            return
        self._send(key)

    def saw(self, view):
        """This run's first read, before it takes anything out: whether the copy's deposit has arrived, and
        whether a withdrawal whose answer was lost did leave."""
        self.exists, view = view is not None, view or {}
        if not derive.deposit_landing(derive.setup_of(self.address), equity(view), self.listed, self.now()):
            self.s["landed"] = True
        maybe = self.s.get("maybe")
        if maybe:
            if float(view.get("freeForNewPutsUsd") or 0) < maybe["free_before"] - maybe["amount"] * 0.9:
                self.s["withdrawn"] = round(self.s["withdrawn"] + maybe["net"], 6)
                self.s["maybe"] = None
            elif self.now() - maybe["at"] >= derive.WITHDRAW_TTL_SEC:
                # Its signature has lapsed and the money is still there: it never left.
                self.s["maybe"] = None
        self.state.save()

    def cancel(self, order):
        try:
            self.trader.private("private/cancel", {"subaccount_id": order["accountId"], "order_id": order["orderId"],
                                                   "instrument_name": order["instrument"]})
        except rail.Unreadable as exc:
            return None, str(exc)
        return {}, None

    def close(self, name, size, bound):
        closes = self.s.setdefault("closes", {})
        n = closes.get(name, 0)
        sells = bound[0] == "--min-proceeds"
        ns = argparse.Namespace(op="close", instrument=name, size=size, order="ioc",
                                idempotency_key="%s:close:%s:%d" % (self.key, name, n), direct=True,
                                label=derive.order_label(self.key, "cp-"), min_premium=None, max_collateral=None,
                                min_price=None, max_price=None, min_proceeds=bound[1] if sells else None,
                                max_cost=None if sells else bound[1])
        try:
            got, why = derive.until_done(derive.trade, ns), None
        except derive.Anomaly as exc:
            got, why = exc.out, None if (exc.out or {}).get("filled_size") else str(exc)
        except (rail.Refused, rail.Unreadable) as exc:
            got, why = None, str(exc)
        closes[name] = n + 1
        self.state.save()
        return got, why and why[:120]

    def tries_again(self, name):
        """Counts a failed close or cancel; whether the cash still waits for another try."""
        tries = self.s.setdefault("tries", {})
        tries[name] = tries.get(name, 0) + 1
        self.state.save()
        return tries[name] < STOP_TRIES

    def waits_for(self, p, rows):
        """Whether the cash waits for this option: it closed in this run (its cash may not be credited yet),
        this run ran out of time for it, or its close failed and is tried again."""
        if any(bucket != "kept" for bucket, _ in rows):
            return True
        if rows[0][1]["reason"] not in UNCLOSABLE and self.tries_again(p["instrument"]):
            return True
        if p.get("expirySec"):
            self.holds.append(p["expirySec"])
        return False

    def withdraw(self, free):
        """(what went out, why not): (None, None) while an earlier one is open or only just sent."""
        if self.s.get("card") or self.s.get("maybe") or self.sent_now is not None \
                or self.now() - self.s.get("withdraw_at", 0) < WITHDRAW_GAP_SEC:
            return None, None
        n = self.s.get("withdrawals", 0)
        key = "%s:withdraw:%d" % (self.key, n)
        # Kept before the send: a run killed in between carries on with this key, whose own record says it
        # was done (counted then, once) or that its outcome is unknown (`unclear`), and never sends another.
        self.s.update(withdrawals=n + 1, withdraw_at=self.now(), free_before=free, card=key)
        self.state.save()
        return self._send(key)

    def _send(self, key):
        try:
            got = derive.until_done(derive.withdraw, argparse.Namespace(idempotency_key=key, all=True, amount=None))
        except derive.Anomaly as exc:
            self.s.pop("card", None)
            self.unclear(derive.num(((rail.load_approval(key) or {}).get("payload") or {}).get("amount")))
            sys.stderr.write("warning: withdrawal unclear: %s\n" % exc)
            self.state.save()
            return None, None
        except (rail.Refused, rail.Unreadable) as exc:
            self.s.pop("card", None)
            self.state.save()
            return None, str(exc)
        if (got or {}).get("waiting_for"):
            return None, None
        self.s.pop("card", None)
        net = net_sent(got)
        self.s["withdrawn"] = round(self.s["withdrawn"] + net, 6)
        self.sent_now = round(net, 2)
        self.state.save()
        return got, None

    def unclear(self, amount):
        free = self.s.get("free_before") or amount
        amount = amount or free
        self.s["maybe"] = {"amount": amount, "net": max(0.0, amount - DUST_USD), "free_before": free, "at": self.now()}

    def settled(self):
        """Whether the account holds nothing and nothing is on its way to it. Never in a run that withdrew:
        the next one reads afresh, and takes what that read may have missed."""
        view = self.after
        return (view is not None and not any(p["size"] for p in view.get("positions") or [])
                and not view.get("openOrders") and float(view.get("freeForNewPutsUsd") or 0) <= DUST_USD
                and not self.s.get("card") and not self.s.get("maybe") and self.sent_now is None
                and bool(self.s.get("landed")) and self.listed is False)

    def others(self):
        """What the account holds that is no option and no USDC: a perp, or an asset kept as collateral."""
        shape = derive.account_shape(derive.read_account(self.trader))
        return [("kept", {"key": p["key"], "title": ("%s: %s" % (p["title"], PERP_KEPT if p["key"].endswith("-PERP")
                                                                 else ASSET_KEPT))[:ROW_TITLE_MAX],
                          "valueUsd": p["valueUsd"], "reason": "not_closable"})
                for p in shape["positions"] if not account.derive_parts(p["key"])]


def equity(view):
    """What the account is worth: its USDC plus each option at Derive's mark, a sold one counted against it."""
    return round((view.get("usdc") or 0) + sum((p["valueUsd"] or 0) * (1 if p["size"] > 0 else -1)
                                               for p in view.get("positions") or []), 2)


def is_copy(address, key):
    """Whether a keyed exit is a copy's Stop: the platform's copy Stop key (`copyexit:<stopId>`), or a wallet
    a copy-setup ran for. Only then does it look for the copy's first deposit and forget its setup."""
    return key.startswith("copyexit:") or bool(derive.setup_of(address))


def stop_copy(address, key, everything, now=time.time):
    """`withdraw` under any key: see `Stop`, and the top of this file for what it answers. The caller holds
    the key's lock."""
    copy = is_copy(address, key)
    derive.COPYING = True
    rail.WALLET["override"] = address
    rail.AUTO_EXECUTE = rail.IN_DUTY = True
    stop = Stop(address, key, now(), now)
    # Read before the account: a deposit credited in between is then seen twice, never missed.
    stop.listed = derive.deposit_listed(address, stop.started + transit.BUDGET_SEC)
    out = {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []}
    stop.exists = bool(account.derive_subaccount_ids(address))
    if stop.exists:
        stop.prepare()
        out = withdraw(address, everything, now, stop)
    if stop.exists:
        empty = stop.settled()
        if empty:
            for bucket, row in stop.others():
                out[bucket].append(row)
                empty = False
        if stop.sent_now is not None or stop.s.get("card") or stop.s.get("maybe"):
            rows = [p for p in out["pending"] if p["key"] == "cash"]
            if not rows:
                rows = [{"key": "cash", "title": CASH_TITLE, "valueUsd": 0, "approvalId": None}]
                out["pending"] += rows
            if stop.sent_now is not None:
                rows[0]["valueUsd"] = stop.sent_now
    elif copy:
        # A copy stopped before its first deposit landed: there is nothing to close or withdraw.
        empty = not derive.first_deposit_moving(address, stop.s, stop.listed, now())
        stop.state.save()
    else:
        empty = stop.listed is False
    if stop.listed is not False:
        arriving(address, out, stop.started + transit.BUDGET_SEC, now)
    if empty and copy:
        derive.forget_setup(address)
    out.update(empty=empty, withdrawalSent=round(stop.s["withdrawn"], 2))
    if stop.holds:
        out["holdUntil"] = hold_until(stop.holds, now)
    return out


def _args(argv):
    """(command, address or None, --all, key or None)."""
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise rail.Refused("the command is precheck or withdraw")
    cmd, address, mode, key, i = argv[0], None, None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg == "--idempotency-key" and cmd == "withdraw" and i + 1 < len(argv) and key is None:
            key, i = argv[i + 1], i + 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise rail.Refused("unknown argument %s" % arg)
        i += 1
    if key is not None and not KEY.fullmatch(key):
        raise rail.Refused("--idempotency-key is 1 to 96 of A-Z a-z 0-9 : _ -")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if key is not None and address is None and mode is None:
        # A copy program's old `exit` passes only the key: everything, from the duty's own wallet. The
        # pinned signer only cross-checks it.
        if not os.environ.get("BEVO_SERVICE_ID"):
            raise rail.Refused("withdraw with only --idempotency-key runs only inside a duty (BEVO_SERVICE_ID)")
        address, mode = rail.duty_wallet(), "--all"
        if not address:
            raise rail.Refused("no wallet to withdraw for: this duty has no EVM wallet of its own")
        pinned = pinned or address
    # The Butler asks about a duty's Solana wallet too; Derive has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all", key
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise rail.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise rail.Refused("withdraw takes --all or --cash")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise rail.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, rail.checksummed(address), mode == "--all", key


def _keyed(argv):
    _, address, everything, key = _args(argv)
    if address is None:
        return {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": [],
                "empty": True, "withdrawalSent": 0}
    with rail.key_lock(key):
        return stop_copy(address, key, everything)


USAGE = """usage: venue.py precheck --walletid ID --address ADDR --json
       venue.py withdraw --walletid ID --address ADDR (--all|--cash) --json [--idempotency-key KEY]
       venue.py withdraw --idempotency-key KEY   (inside a duty: everything, from its own wallet)
"""


def main(argv):
    cmd = argv[0] if argv else ""
    if cmd in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    if cmd == "withdraw" and "--idempotency-key" in argv and "--address" not in argv:
        # The old `exit` call: one line, derive.py's exit codes, and holdUntil null when there is none.
        return rail.serve(lambda _: {"holdUntil": None, **_keyed(argv)}, None, derive.Anomaly, one_line=True)
    try:
        cmd, address, everything, key = _args(argv)
        if key is not None:
            out = {"ok": True, **_keyed(argv)}
        elif address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": [],
                    "empty": True, "withdrawalSent": 0})
        else:
            if cmd == "withdraw" and os.environ.get("BEVO_SERVICE_ID"):
                # The duty's own exit: a wallet signature here (an old account's login) is given at once.
                rail.AUTO_EXECUTE = rail.IN_DUTY = True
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
