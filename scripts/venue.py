#!/usr/bin/env python3
"""Closing a duty wallet out of Derive, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json [--idempotency-key K]

`precheck` says what the wallet's Derive account still holds and changes nothing. `withdraw`
cancels every resting order and withdraws the free USDC to that same wallet on Ethereum, never
anywhere else. With `--all` it first closes each option at market, one at a time (sold notes
first), but only when that is fair: the top of the book is within 10% of Derive's mark, or costs
no more than $1 over it (under it, for a bought option) for the whole position. The close is an
IOC reduce-only order bounded at that limit, never past it. An option outside the rule, with no
counterparty, expired, or that Derive refuses is kept with the reason and its expiry day; an
option left alone settles to cash at expiry, and the Butler runs the teardown again on each sync.
`--cash` closes nothing. It is safe to run again: each run starts from what Derive holds now.

Derive shows an account only to a key the wallet registered, so both read under the trading key
derive.py keeps in the vault for the wallet. Cancels, closes and the withdrawal are derive.py's
own commands, signed hands-free by the duty's wallet (--auto-execute), and only as the one the
Butler pinned.
"""
import concurrent.futures
import datetime
import hashlib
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
KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
SENT_TITLE = "cash comes out once the withdrawal sent earlier under this key has landed"
DEPOSIT_TITLE = "deposit on its way into Derive; withdrawn once it is credited"
DEPOSIT_UNREAD = "deposits into Derive could not be checked (%s)"
NET_FIELDS = ("net_usd", "received_usd", "net_usdc")
FEE_FIELDS = ("fee_usd", "withdrawal_fee_usd")


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return "%s %s %s" % ("Bought" if p["size"] > 0 else "Sold", account.js_str(abs(p["size"])), p["instrument"])


def _read(address, before=None):
    """The account view, None when Derive has none for the wallet; raises when it cannot be read."""
    portfolio.read_only()
    has = bool(account.derive_subaccount_ids(address))
    if before:
        before(has)
    if not has:
        return None
    body = account.read_derive(address)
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

    def before(has):
        moving["now"] = moving_now(address, has, now)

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
        top = max(mark * (1 + CLOSE_WITHIN), mark + CLOSE_EXTRA_USD / n)
        if ask > top + 1e-9:
            return None, "price_too_far", "ask %s vs mark %s: %+.0f%%, $%s over" % (
                ask, mark, (ask / mark - 1) * 100, account.usd2((ask - mark) * n))
        return "--max-cost", derive.num(derive.floor_to_tick(top, tick)) * n * (1 + rate) + ceiling
    if not bid > 0 or bid_size + 1e-9 < n:
        return None, "no_counterparty", "nobody bids for the full %s on the book" % account.js_str(n)
    low = min(mark * (1 - CLOSE_WITHIN), mark - CLOSE_EXTRA_USD / n)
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


def _close(address, p, ids, deadline, bound, now=time.time):
    n = abs(p["size"])
    sold = p["size"] < 0
    step = "close:%s:%s" % (p["instrument"], p.get("subaccountId", "x"))
    used = ids.name(step)
    got, why = _helper(address, "close", "--instrument", p["instrument"], "--size", repr(n), "--order", "ioc",
                       bound[0], repr(bound[1]), "--idempotency-key", used, deadline=deadline, now=now)
    ids.settle(step, used, got)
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


def _position(address, p, ids, started, now, blocked=()):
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
    return _close(address, p, ids, started + BUDGET, fair, now)


class Exit:
    def __init__(self, key, address, stamp):
        self.key, self.address, self.stamp, self.run_sent = key, address, stamp, 0.0
        self.data = {"key": key, "address": address.lower(), "steps": {}, "sent": {}}
        if not key:
            return
        try:
            with open(self.path()) as fh:
                kept = json.load(fh)
        except (OSError, ValueError):
            kept = None
        if isinstance(kept, dict) and kept.get("key") == key:
            if str(kept.get("address") or "").lower() != address.lower():
                raise rail.Refused("--idempotency-key %s was used for another wallet; use a new key" % key)
            self.data.update(steps=dict(kept.get("steps") or {}), sent=dict(kept.get("sent") or {}))
        while True:
            used = self.name("withdraw")
            state = rail.load_approval(used)
            if not state or state.get("status") != "done":
                break
            self.settle("withdraw", used, state.get("outcome") or {})

    def path(self):
        return os.path.join(rail.STATE_DIR, "exit-%s.json" % hashlib.sha256(self.key.encode()).hexdigest()[:32])

    def save(self):
        os.makedirs(rail.STATE_DIR, mode=0o700, exist_ok=True)
        tmp = self.path() + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path())

    def name(self, step):
        if not self.key:
            return "teardown:%d:%s" % (self.stamp, step)
        return "%s:%s:%d" % (self.key, step, self.data["steps"].get(step, 0))

    def settle(self, step, used, got, usd=None):
        sent = None
        if step == "withdraw":
            state = rail.load_approval(used) if self.key else None
            outcome = got if got is not None else (state or {}).get("outcome") if (state or {}).get("status") == "done" else None
            if outcome is not None:
                sent = _net(outcome, usd)
                self.run_sent += sent
        if not self.key:
            return sent
        state = rail.load_approval(used)
        if sent is not None:
            self.data["sent"][used] = sent
        if got is not None or state is None or state.get("status") in ("done", "ended"):
            self.data["steps"][step] = self.data["steps"].get(step, 0) + 1
        self.save()
        return sent

    def sent(self):
        if not self.key:
            return round(self.run_sent, 2)
        return round(sum(float(v) for v in self.data["sent"].values()), 2)

    def landing(self):
        if not self.key or not self.data["sent"]:
            return False
        try:
            moving = transit.withdrawals_in_transit(self.address)
        except Exception:
            return True
        return bool(moving.get("unreadable")) or any(not i.get("deliveredAt") for i in moving.get("items") or [])


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n and n >= 0 else None


def _net(outcome, gross):
    for name in NET_FIELDS:
        if _number(outcome.get(name)) is not None:
            return round(_number(outcome[name]), 2)
    amount = _number(outcome.get("withdrawn_usdc"))
    amount = _number(gross) or 0.0 if amount is None else amount
    fee = next((_number(outcome.get(n)) for n in FEE_FIELDS if _number(outcome.get(n)) is not None), None)
    if fee is None:
        fee = _number(outcome.get("max_fee_usd"))
    if fee is None:
        fee = float(derive.WITHDRAW_MAX_FEE_USD)
    return round(max(amount - fee, 0.0), 2)


def arriving(address, out, deadline, now=time.time):
    try:
        got = transit.deposits_in_transit(address, now, deadline)
    except Exception as exc:
        got = {"items": [], "unreadable": str(exc) or type(exc).__name__}
    if got.get("unreadable"):
        out["pending"].append({"key": "deposit", "title": (DEPOSIT_UNREAD % got["unreadable"])[:ROW_TITLE_MAX],
                               "valueUsd": None, "approvalId": None})
    for i in got.get("items") or []:
        if i.get("deliveredAt"):
            continue
        ref = i.get("txHash") or (i.get("actionId") is not None and "action-%s" % i["actionId"]) or i.get("at")
        out["pending"].append({"key": _move_id("dep", ref), "title": DEPOSIT_TITLE,
                               "valueUsd": _number(i.get("amountUsd")), "approvalId": None})
    return out


def result(out, ids, hold=()):
    out["empty"] = not out["pending"] and all(k.get("reason") == "below_minimum" for k in out["kept"])
    out["withdrawalSent"] = ids.sent() if ids else 0
    if hold and not out["empty"]:
        out["holdUntil"] = int(max(hold))
    return out


def withdraw(address, everything, now=time.time, key=None):
    with rail.key_lock("exit:%s" % key if key else None):
        ids = Exit(key, address, int(now()))
        hold = []
        out = _withdraw(address, everything, now, ids, hold)
        arriving(address, out, min(ids.stamp + HARD_STOP, now() + transit.BUDGET_SEC), now)
        return result(out, ids, hold)


def _withdraw(address, everything, now, ids, hold):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stop = started + HARD_STOP
    view = _read(address)
    if view is None:
        return out

    blocked = set()
    left = False
    for o in view.get("openOrders") or []:
        if now() - started > BUDGET:
            out["pending"].append({"key": o["orderId"], "title": "order still resting", "valueUsd": 0, "approvalId": None})
            left = True
            continue
        step = "cancel:%s" % o["orderId"][:40]
        used = ids.name(step)
        got, why = _helper(address, "cancel", "--order-id", o["orderId"], "--subaccount", str(o["accountId"]),
                           "--idempotency-key", used, deadline=stop, now=now)
        ids.settle(step, used, got)
        if why:
            blocked.add(o["instrument"])
            left = True
            out["kept"].append({"key": o["orderId"], "title": ("order not cancelled (%s)" % why)[:200], "valueUsd": 0,
                                "reason": "close_failed"})

    positions = view.get("positions") or []
    if everything:
        for p in sorted(positions, key=lambda r: r["size"] >= 0):
            for bucket, row in _position(address, p, ids, started, now, blocked):
                out[bucket].append(row)
                left = left or bucket != "moved"
                if row.get("reason") == "position_kept" and (p.get("expirySec") or 0) > now():
                    hold.append(p["expirySec"])
    else:
        for p in positions:
            bucket, row = _kept(p, "position_kept", OPTION_KEPT)
            out[bucket].append(row)
            if (p.get("expirySec") or 0) > now():
                hold.append(p["expirySec"])

    if now() - started > BUDGET:
        out["pending"].append({"key": "cash", "title": CASH_TITLE, "valueUsd": 0, "approvalId": None})
        return out
    # Cancelled orders free what they held back: read again for what can come out now.
    try:
        view = _read(address) or {}
    except (rail.Refused, rail.Unreadable):
        if not (out["moved"] or out["kept"] or out["pending"]):
            raise
        out["pending"].append({"key": "cash", "title": CASH_TITLE, "valueUsd": 0, "approvalId": None})
        return out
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
    if ids.landing():
        out["pending"].append({**cash, "title": SENT_TITLE, "approvalId": None})
        return out
    used = ids.name("withdraw")
    got, why = _helper(address, "withdraw", "--all", "--idempotency-key", used, timeout=60, deadline=stop, now=now)
    sent = ids.settle("withdraw", used, got, round(free, 2))
    if why and sent is None:
        out["kept"].append({**cash, "title": ("%s: %s" % (CASH_TITLE, why))[:200], "reason": "refused"})
    else:
        out["moved"].append({**cash, "valueUsd": sent, "txHash": None})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise rail.Refused("the command is precheck or withdraw")
    cmd, address, mode, key, i = argv[0], None, None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--idempotency-key" and cmd == "withdraw" and key is None and i + 1 < len(argv):
            key, i = argv[i + 1], i + 1
            if not KEY_RE.fullmatch(key):
                raise rail.Refused("--idempotency-key is 1 to 96 of A-Z a-z 0-9 : _ -")
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise rail.Refused("unknown argument %s" % arg)
        i += 1
    # The Butler asks about a duty's Solana wallet too; Derive has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all", key
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise rail.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise rail.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise rail.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, rail.checksummed(address), mode == "--all", key


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything, key = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else result(
                {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []}, None))
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything, key=key)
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
