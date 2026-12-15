"""The derive-xyz helper: every command the skill runs, on the owner's Derive options account.

Read-only, keyless (quote.py, market.py):
    python3 derive.py markets                                   every underlying Derive lists, with expiries
    python3 derive.py chain --underlying ETH [--tenor monthly | --expiry 2026-12-25] [--type P]
    python3 derive.py screen [--tenor monthly] [--collateral 5000]
    python3 derive.py minimum --underlying ETH [--tenor monthly | --expiry ...] [--strike 2100]
    python3 derive.py quote ...                                  a sell, buy, close or buy-back (quote.py)
    python3 derive.py ticker --instrument ETH-20261225-3000-P
    python3 derive.py settlement --instrument ETH-20261225-3000-P

The account (account.py), under the trading key in Butler's vault:
    python3 derive.py account [--wallet 0x...]
    python3 derive.py orders

Money, each behind the owner's approval card:
    python3 derive.py setup                                       the trading key: two owner cards, once
    python3 derive.py deposit --amount 25 --idempotency-key K     one `acp trade` card
    python3 derive.py open  --instrument ETH-20261225-3000-P --size 0.1 --min-premium 1.2 --max-collateral 300 --idempotency-key K
    python3 derive.py open  --instrument ... --size 0.1 --max-collateral 300 --order market --idempotency-key K
    python3 derive.py open  --instrument ... --size 0.1 --max-collateral 300 --order gtc --min-price 14 --idempotency-key K
    python3 derive.py open  --instrument ... --size 0.1 --min-premium 1.2 --max-collateral 90 --collateral-pct 30 --idempotency-key K
    python3 derive.py buy   --instrument ETH-20261225-3600-C --size 0.1 --max-cost 5 [--order ioc|gtc|post-only|rfq|market] --idempotency-key K
    python3 derive.py close --instrument ... --size 0.1 (--min-proceeds 1 | --max-cost 5) [--order ioc|rfq|market] --idempotency-key K
    python3 derive.py cancel --order-id <id> [--subaccount <n>] --idempotency-key K
    python3 derive.py withdraw (--amount 25 | --all) --idempotency-key K
    python3 derive.py deposit-sent --idempotency-key K --trade-id T  a duty's own deposit trade, for its in-transit report

Every trade is two runs of the same command: the first reads the account, works out the
exact order and files the owner's approval card listing its terms; the second, once the
owner has signed that card, checks the signature is the owner's over exactly those terms
and only then signs the order with the trading key and sends it. A background run does the
second the moment the owner signs and tells them the outcome (rail.watch).

A duty trading from its own Butler wallet adds `--wallet 0x... --auto-execute` to every
command: that wallet's cards are signed hands-free, so run 2 follows run 1 at once.

A withdrawal is signed by the owner's own wallet (the key cannot withdraw): a Derive login
card and the withdraw action card.

Exit 0: done, or waiting for the owner (`waiting_for`), JSON on stdout. Exit 1: a read
failed, nothing done. Exit 2: refused, nothing done; the reason is on stderr. Exit 3: it
traded, but the fill is outside what was approved or its outcome is unknown: stop and
investigate (JSON on stdout when there is a fill, the reason on stderr).
"""

import argparse
import calendar
import contextlib
import decimal
import hashlib
import json
import math
import os
import re
import secrets
import sys
import threading
import time

# Nothing written beside the scripts: the platforms sync reads an install only while it is unchanged.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402
import transit  # noqa: E402
from rail import Refused, Unreadable  # noqa: E402

MODULES = {
    "trade": "0xB8D20c2B7a1Ad2EE33Bc50eF10876eD3035b5e7b",
    "withdrawal": "0x9d0E8f5b25384C7310CB8C6aE32C8fbeb645d083",
    "transfer": "0x01259207A40925b794C8ac320456F7F6c8FE2636",
    "rfq": "0x9371352CCef6f5b36EfDFE90942fFE622Ab77F1D",
}
#: Our Derive builder code, on every order; its wallet receives each order's `extra_fee`.
REFERRAL_CODE = "virtuals"
#: The Virtuals platform fee, a share of each order's premium sent as Derive's `extra_fee`.
#: 0 to start (owner's call, 2026-12-07). Above MAX_PLATFORM_FEE_RATE is a typo and charges none.
PLATFORM_FEE_RATE = 0.0
MAX_PLATFORM_FEE_RATE = 0.05
#: Slack on the fee ceiling for the index moving between pricing and the fill.
FEE_CEILING_SLACK = 1.02
#: How far past the book an IOC limit reaches (a share of the book, or this many ticks if more), and a market order.
IOC_SLIPPAGE, IOC_SLIPPAGE_TICKS = 0.03, 2
MARKET_SLIPPAGE, MARKET_SLIPPAGE_TICKS = 0.10, 4
#: Slack on Derive's `max_fee` floor, which it computes at its own index as the order lands.
MAX_FEE_FLOOR_SLACK = 1.25
ORDER_TTL_SEC = 300
#: An RFQ execute's life: past the RFQ's 30-minute window, under Derive's one-day ceiling.
RFQ_TTL_SEC = 3600
#: The owner's withdraw action must outlive the card's approval window (the set-session-key card's life).
WITHDRAW_TTL_SEC = 3600
PRIME_MANAGER_ID = 1
#: What a creating transfer falls back to when the manager states no minimum (Derive's deposit floor).
CREDIT_FLOOR_USDC = 10
#: A cap signed on a transfer that opens a subaccount; Derive charged none (2026-10-23).
CREATE_SUBACCOUNT_MAX_FEE_USD = 1
MAX_TRANSFERS = 3
FUNDING_POLL_SEC, FUNDING_TIMEOUT_SEC = 1.5, 60
#: Butler's server takes pushed quotes over a websocket; stdlib has none, so this reads the best
#: quote over HTTP inside the same window (well under Derive's 25 requests per 5 s).
RFQ_WINDOW_SEC, RFQ_POLL_SEC = 20, 1.5
RFQ_FEE_SLACK = 2
WITHDRAW_MAX_FEE_USD = "1"
POST_ONLY_WOULD_CROSS, ZERO_LIQUIDITY, NO_ACCOUNT = 11008, 11009, 14000
TAKER_PROTECTION = re.compile(r"taker.?cost.?too.?high", re.I)
#: Derive's answer when taker protection refuses a quote dearer than the book (live 2026-12-07:
#: `{"orderbook_total_cost":"9.5","quote_total_cost":"9.77..."}` with code 11110, no "taker" in it).
TAKER_PROTECTION_CODE = 11110
BOOK_VS_QUOTE = re.compile(r'"orderbook_total_cost"\s*:\s*"([\d.]+)".*?"quote_total_cost"\s*:\s*"([\d.]+)"')
OPTION_NAME = re.compile(r"^([A-Z0-9]+)-(\d{4})(\d{2})(\d{2})-([0-9_]+)-([PC])$")
TIME_IN_FORCE = {"ioc": "ioc", "gtc": "gtc", "post-only": "post_only", "market": "ioc"}


class NotFilled(Refused):
    """Nothing was traded (or nothing more moved than the owner's own USDC between their accounts)."""


class Anomaly(RuntimeError):
    """Something traded outside what was approved, or may have: stop and investigate."""

    def __init__(self, message, out=None):
        super().__init__(message)
        self.out = out


class DeriveError(Unreadable):
    """Derive answered with an error (`answered`: nothing it was asked happened) or could not be reached."""

    def __init__(self, method, code, message, answered):
        super().__init__("Derive %s: %s%s" % (method, message, " (%s)" % code if code is not None else ""))
        self.method, self.code, self.answered = method, code, answered


def num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def up_to_cent(n):
    return math.ceil(n * 100 - 1e-6) / 100


def down_to_cent(n):
    return math.floor(n * 100 + 1e-6) / 100


def money(n):
    return "-$%s" % format(-n, ",.2f") if round(n, 2) < 0 else "$%s" % format(abs(n), ",.2f")


# --- encoding, as Butler's server (deriveClient.ts) and Derive's SDK write it ------------------

def scaled(value, decimals, field):
    text = str(value).strip()
    if not re.match(r"^-?\d+(\.\d+)?$", text):
        raise ValueError("%s: not a plain decimal: %r" % (field, value))
    d = decimal.Decimal(text) * (10 ** decimals)
    if d != d.to_integral_value():
        raise ValueError("%s: more than %d decimal places" % (field, decimals))
    return int(d)


def to_e18(value, field):
    """Derive holds decimals at 1e12 and refuses a finer e18 word, which could never be signed valid."""
    v = scaled(value, 18, field)
    if v % 1_000_000:
        raise ValueError("%s: more than 12 decimal places" % field)
    return v


def format_units(value, decimals=18):
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), 10 ** decimals)
    frac = str(frac).rjust(decimals, "0").rstrip("0")
    return sign + str(whole) + ("." + frac if frac else "")


def _in_range(v, low, high, field):
    if not low <= v <= high:
        raise ValueError("%s: out of range" % field)
    return v


I128 = (-(2 ** 127), 2 ** 127 - 1)
U128, U64 = 2 ** 128 - 1, 2 ** 64 - 1


def abi(*words):
    return "0x" + "".join(rail._word(w).hex() for w in words)


def encode_trade(asset, sub_id, limit_price, amount, max_fee, recipient, is_bid):
    return abi(int(asset, 16), _in_range(int(sub_id), 0, U128, "subId"),
               _in_range(to_e18(limit_price, "limitPrice"), *I128, "limitPrice"),
               _in_range(to_e18(amount, "amount"), *I128, "amount"),
               _in_range(to_e18(max_fee, "maxFee"), 0, U128, "maxFee"),
               _in_range(int(recipient), 0, U64, "recipientSubaccountId"), 1 if is_bid else 0)


def encode_withdrawal(asset, max_fee_usd, recipient, amount, decimals, force_batch=False):
    units = scaled(amount, decimals, "amount")
    if units <= 0:
        raise ValueError("amount: must be positive")
    fee = to_e18(max_fee_usd, "maxFeeUsd")
    if fee < 0:
        raise ValueError("maxFeeUsd: must not be negative")
    return abi(int(asset, 16), fee, int(recipient, 16), units, 1 if force_batch else 0)


def encode_transfer(to_subaccount, new_manager, asset, amount, max_fee_usd):
    """A spot transfer between the owner's own subaccounts; a non-zero manager opens the destination."""
    units = to_e18(amount, "amount")
    if units <= 0:
        raise ValueError("amount: must be positive")
    if (to_subaccount == 0) == (new_manager == 0):
        raise ValueError("transfer: name an existing subaccount or a new manager, not both")
    return abi(to_subaccount, new_manager, int(asset, 16), 0, units,
               _in_range(to_e18(max_fee_usd, "maxFeeUsd"), 0, U128, "maxFeeUsd"))


def sorted_legs(legs):
    return sorted(legs, key=lambda leg: leg["instrument_name"])


def encode_rfq_execute(direction, max_fee, legs):
    """The taker's execute: abi.encode(bytes32 keccak(maker legs), uint256 maxFee), the maker's
    legs sorted by name, each amount signed by its own direction and the maker's (the taker's opposite)."""
    maker_sign = -1 if direction == "buy" else 1
    words = [0x20, len(legs)]
    for leg in sorted_legs(legs):
        price = to_e18(leg["price"], "price")
        amount = to_e18(leg["amount"], "amount")
        if price < 0 or amount <= 0:
            raise ValueError("an RFQ leg's price and amount must be positive")
        words += [int(leg["asset"], 16), _in_range(int(leg["sub_id"]), 0, U128, "subId"), price,
                  amount * (1 if leg["direction"] == "buy" else -1) * maker_sign]
    fee = to_e18(max_fee, "maxFee")
    if fee < 0:
        raise ValueError("maxFee: must not be negative")
    legs_hash = rail.keccak256(bytes.fromhex(abi(*words)[2:]))
    return abi(int.from_bytes(legs_hash, "big"), fee)


def action_nonce():
    """UTC nanoseconds with random sub-ms digits, so concurrent actions never collide."""
    return str(int(time.time() * 1000) * 1_000_000 + secrets.randbelow(1_000_000))


# --- Derive's API -----------------------------------------------------------------------------

#: Reads Derive asks to slow down ("Retry after 2316 ms", -32000) are retried this often after the wait it names.
RATE_RETRIES = 3
RATE_LIMITED = -32000
RATE_WAIT_MS = 1000
_RATE_UNTIL = [None]


@contextlib.contextmanager
def rate_budget(seconds):
    _RATE_UNTIL[0] = time.monotonic() + seconds
    try:
        yield
    finally:
        _RATE_UNTIL[0] = None


def throttled(exc):
    return exc.code == RATE_LIMITED or bool(re.search(r"HTTP 429|rate.?limit|too many", str(exc), re.I))


def rpc(method, params, headers=None):
    attempt = 0
    while True:
        try:
            return _rpc(method, params, headers)
        except DeriveError as exc:
            named = re.search(r"Retry after (\d+) ms", str(exc))
            if "/get_" not in method or not throttled(exc) or not (named or _RATE_UNTIL[0]):
                raise
            wait = min(int(named.group(1)) if named else RATE_WAIT_MS * 2 ** attempt, 5000) / 1000 + 0.05
            until = _RATE_UNTIL[0]
            if (time.monotonic() + wait > until) if until else attempt == RATE_RETRIES:
                raise
            time.sleep(wait)
            attempt += 1


def _rpc(method, params, headers=None):
    try:
        body = rail.http_json("%s/%s" % (rail.DERIVE_API, method), params, headers)
    except Unreadable as exc:
        text = str(exc)
        code = re.search(r'"code"\s*:\s*(-?\d+)', text)
        raise DeriveError(method, int(code.group(1)) if code else None, text, "answered HTTP" in text)
    if body.get("error"):
        error = body["error"]
        raise DeriveError(method, error.get("code"), error.get("data") or error.get("message") or "error", True)
    return body.get("result")


_PUBLIC = {}


_PUBLIC_LOCKS = {}
_PUBLIC_LOCK = threading.Lock()


def public(method, params):
    """One read of a public method a run, however many threads ask for it at once."""
    key = (method, json.dumps(params, sort_keys=True))
    with _PUBLIC_LOCK:
        lock = _PUBLIC_LOCKS.setdefault(key, threading.Lock())
    with lock:
        if key not in _PUBLIC:
            _PUBLIC[key] = rpc(method, params)
    return _PUBLIC[key]


class Trader:
    """The owner's account as the trading key reaches it: private reads, and actions it signs."""

    def __init__(self, wallet, cred):
        self.wallet = rail.checksummed(wallet)
        self.signer = rail.checksummed(cred["session_key"])
        stamp = str(int(time.time() * 1000))
        self.headers = rail.derive_headers(self.wallet, stamp, rail.vault_sign_message(self.wallet, self.signer, stamp))

    def private(self, method, params):
        return rpc(method, params, self.headers)

    def sign_action(self, subaccount, module, data, ttl):
        typed = rail.derive_action(subaccount, action_nonce(), module, data, int(time.time()) + ttl,
                                    self.wallet, self.signer)
        signature = rail.vault_sign_action(self.wallet, self.signer, typed)
        return {"nonce": typed["message"]["nonce"], "signer": self.signer, "signature": signature,
                "signature_expiry_sec": int(typed["message"]["expiry"])}


def trade_login(wallet):
    """The trading session key: ready, or the owner's two cards to approve."""
    return rail.derive_session_key(wallet)


def instrument_of(name):
    inst = public("public/get_instrument", {"instrument_name": name})
    if not inst:
        raise NotFilled("Derive lists no %s; nothing was done" % name)
    return inst


def parse_option(name):
    m = OPTION_NAME.match(name)
    if not m:
        return None
    underlying, y, mo, d, strike, kind = m.groups()
    expiry = calendar.timegm((int(y), int(mo), int(d), 8, 0, 0))
    return {"underlying": underlying, "strike": float(strike.replace("_", ".")), "type": kind, "expiry_sec": expiry}


def risk_universes():
    result = public("public/get_risk_universes", {})
    return result if isinstance(result, list) else (result or {}).get("risk_universes") or []


def usdc_asset():
    """USDC as manager 1 takes it; every manager lists the same protocol asset."""
    for universe in risk_universes():
        for manager in universe.get("managers") or []:
            if manager.get("manager_id") != PRIME_MANAGER_ID:
                continue
            for c in manager.get("collaterals") or []:
                if c.get("name") == "USDC" and c.get("address") and (c.get("erc20") or {}).get("underlying_erc20"):
                    return {"address": rail.checksummed(c["address"]), "decimals": int(c["erc20"]["decimals"])}
    raise Unreadable("Derive lists no USDC collateral on manager %d" % PRIME_MANAGER_ID)


def universe_of(inst, name):
    """The risk universe an option trades in: a subaccount trades only its own universe's options."""
    rid = inst.get("risk_universe_id")
    if rid is None or not math.isfinite(num(rid)) or str(rid) == "":
        raise NotFilled("Derive did not say which account trades %s; nothing was done" % name)
    for universe in risk_universes():
        if num(universe.get("risk_universe_id")) == num(rid):
            manager = next((m for m in universe.get("managers") or [] if m.get("margin_type") == "SM"), None)
            if manager:
                usdc = next((c for c in manager.get("collaterals") or [] if c.get("name") == "USDC"), {})
                return {"risk_universe_id": int(num(rid)), "name": str(universe.get("name") or rid),
                        "manager_id": int(manager["manager_id"]), "min_usdc": num(usdc.get("min_deposit_usd"))}
    raise Unreadable("Derive lists no standard-margin manager for risk universe %s" % rid)


def universe_name(view):
    rid = view.get("risk_universe_id")
    if rid is None:
        return "main"
    for universe in risk_universes():
        if num(universe.get("risk_universe_id")) == num(rid):
            return str(universe.get("name") or rid)
    return "main"


# --- the account, as optionsAccount.ts reads it ----------------------------------------------

STATUSES = {"open": "open", "untriggered": "open", "filled": "filled", "cancelled": "cancelled",
            "expired": "expired", "rejected": "rejected"}


def order_view(row, subaccount=None):
    return {"order_id": str(row.get("order_id") or ""), "instrument": str(row.get("instrument_name") or ""),
            "side": "buy" if row.get("direction") == "buy" else "sell", "size": num(row.get("amount")),
            "filled_size": num(row.get("filled_amount")), "limit_price": num(row.get("limit_price")),
            "reduce_only": row.get("reduce_only") is True,
            "status": STATUSES.get(str(row.get("order_status") or ""), "open"),
            "average_price": num(row.get("average_price")), "fee_usd": num(row.get("order_fee")),
            "cancel_reason": row.get("cancel_reason") or None, "subaccount_id": subaccount}


def resting_reserve(orders, parse=None):
    """What resting orders hold back: a put sale strike x unfilled, a call sale that much asset, a buy
    price x unfilled (a reduce-only put buy-back is paid by what it frees; a reduce-only sale locks nothing)."""
    usd, calls = 0.0, {}
    for o in orders:
        left = max(0.0, o["size"] - o["filled_size"])
        parts = (parse or parse_option)(o["instrument"])
        if o["status"] != "open" or not left > 0 or not parts:
            continue
        if o["side"] == "sell":
            if o["reduce_only"]:
                continue
            if parts["type"] == "P":
                usd += parts["strike"] * left
            else:
                calls[parts["underlying"]] = calls.get(parts["underlying"], 0) + left
        elif not (o["reduce_only"] and parts["type"] == "P"):
            usd += o["limit_price"] * left
    return round(usd * 1e6) / 1e6, calls


FULL_COVER_PCT = 100


def puts_free(usdc, positions, reserve, pct=FULL_COVER_PCT, headroom=None):
    """(locked for sold puts, free for new ones) in one subaccount, as account.py and derive.py both
    read it: each sold put locks strike x size, or `pct` of it when the owner posts part collateral,
    and free is the rest less what resting orders hold back, in whole cents down. At part collateral,
    free is never more than Derive's own initial-margin headroom (`headroom`, when read). Under full
    cover (USDC short of every put's strike x size), free is Derive's headroom when read: a figure of
    ours would read the cover that is not there as owed."""
    locked = full_cover_usd(positions)
    if pct != FULL_COVER_PCT:
        locked = locked * pct / 100.0
    free = down_to_cent(usdc - locked - reserve)
    if pct != FULL_COVER_PCT and headroom is not None:
        free = min(free, down_to_cent(headroom))
    elif free < 0 and headroom is not None:
        free = down_to_cent(min(usdc, headroom) - reserve)
    return locked, free


def figure(value):
    """One of Derive's own figures, or None when it sent none: an unread margin is never zero."""
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def full_cover_usd(positions):
    return sum(p["strike"] * -p["size"] for p in positions or [] if p["type"] == "P" and p["size"] < 0)


def under_cover(usdc, positions, reserve, assets=None):
    """Whether a subaccount holds less than full cover: its USDC short of every sold put's strike x size
    (and what resting orders hold back), or an asset short of the calls sold against it. Only then does
    Derive's margin say something full cover would not."""
    if usdc - reserve + 1e-6 < full_cover_usd(positions):
        return True
    return any(h["held"] + 1e-9 < h["locked_for_calls"] for h in (assets or {}).values())


def subaccount_view(sub):
    sid = int(sub["subaccount_id"])
    positions = []
    for p in sub.get("positions") or []:
        parts = parse_option(str(p.get("instrument_name")))
        if parts:
            positions.append({"instrument": p["instrument_name"], "size": num(p.get("amount")),
                              "entry_price": num(p.get("average_price")) if p.get("average_price") not in (None, "") else None,
                              "mark_price": num(p.get("mark_price")) if p.get("mark_price") not in (None, "") else None,
                              "maintenance_margin": p.get("maintenance_margin"), **parts})

    def collateral(name):
        for c in sub.get("collaterals") or []:
            if (c.get("asset_name") or c.get("currency") or c.get("asset")) == name:
                return num(c.get("amount"))
        return 0.0

    usdc = collateral("USDC")
    assets = {}
    for p in positions:
        if p["type"] == "C" and p["size"] < 0:
            held = assets.setdefault(p["underlying"], {"held": collateral(p["underlying"]), "locked_for_calls": 0.0})
            held["locked_for_calls"] += -p["size"]
    orders = [o for o in (order_view(r, sid) for r in sub.get("open_orders") or [])
              if o["status"] == "open" and parse_option(o["instrument"])]
    reserve, calls = resting_reserve(orders)
    headroom = figure(sub.get("initial_margin"))
    locked, free = puts_free(usdc, positions, reserve, headroom=headroom)
    for asset, units in calls.items():
        held = assets.setdefault(asset, {"held": collateral(asset), "locked_for_calls": 0.0})
        held["locked_for_calls"] += units
    rid = sub.get("risk_universe_id")
    return {"exists": True, "subaccount_id": sid, "manager_id": int(num(sub.get("manager_id"))),
            "risk_universe_id": None if rid is None else int(num(rid)), "usdc": usdc,
            "locked_for_puts_usd": locked, "free_usd": free, "assets": assets,
            "positions": positions, "reserved_for_orders_usd": reserve, "open_orders": orders,
            "margin_headroom_usd": headroom}


def read_account(trader):
    try:
        ids = (trader.private("private/get_subaccounts", {"wallet": trader.wallet}) or {}).get("subaccount_ids") or []
    except DeriveError as exc:
        if exc.code == NO_ACCOUNT:
            ids = []
        else:
            raise
    def read(sid):
        sub = trader.private("private/get_subaccount", {"subaccount_id": sid}) or {}
        if not sub or int(num(sub.get("manager_id"))) == 0:
            return None
        if not isinstance(sub.get("open_orders"), list):
            # A subaccount read without its orders is asked for them, never read as having none.
            sub = {**sub, "open_orders": (trader.private("private/get_open_orders", {"subaccount_id": sid}) or {})
                   .get("orders") or []}
        return subaccount_view(sub)

    views = [v for v in rail.parallel(*[(lambda s=sid: read(s)) for sid in ids]) if v is not None]
    prime = next((v["subaccount_id"] for v in views if v["manager_id"] == PRIME_MANAGER_ID), None)
    return {"exists": bool(views), "subaccount_id": prime, "accounts": views,
            "free_usd": round(sum(v["free_usd"] for v in views), 2)}


def holder_of(account, instrument):
    for view in account["accounts"]:
        if any(p["instrument"] == instrument and p["size"] != 0 for p in view["positions"]):
            return view
    raise NotFilled("there is no %s position to close; nothing was done" % instrument)


def position_in(view, instrument):
    return next((p for p in view["positions"] if p["instrument"] == instrument), None)


def posted_usd(strike, size, pct):
    """What a put posts: strike x size, or `pct` of it up to the cent (quote.py's own figure)."""
    return strike * size if pct == FULL_COVER_PCT else up_to_cent(strike * size * pct / 100.0)


def quote_helper():
    import quote
    return quote


def closing_price(positions, headroom, underlying):
    """About where Derive could start closing positions: the `underlying` price at which its sold puts,
    each worth at least strike less price, would use up Derive's maintenance headroom. None without a
    sold put there or when even a price of 0 stays inside it."""
    puts = [(p["strike"], -p["size"]) for p in positions
            if p.get("type") == "P" and p["size"] < 0 and p.get("underlying") == underlying]
    if not puts or headroom is None:
        return None
    owed = lambda price: sum(size * max(strike - price, 0.0) for strike, size in puts)
    if owed(0.0) <= headroom:
        return None
    low, high = 0.0, max(strike for strike, _ in puts)
    for _ in range(60):
        mid = (low + high) / 2
        if owed(mid) > headroom:
            low = mid
        else:
            high = mid
    return round(high, 2)


def after_positions(sub, leg):
    """The subaccount's option positions once `leg` ({"instrument", "size"}, a sale negative) is traded."""
    sizes = {}
    for p in (sub or {}).get("positions") or []:
        if p.get("size"):
            sizes[p["instrument"]] = sizes.get(p["instrument"], 0.0) + p["size"]
    if leg:
        sizes[leg["instrument"]] = sizes.get(leg["instrument"], 0.0) + leg["size"]
    out = []
    for name, size in sizes.items():
        parts = parse_option(name)
        if parts and abs(size) > 1e-12:
            out.append({"instrument": name, "size": round(size, 9), **parts})
    return out


def margin_check(sub, leg, usdc, posted=None):
    """Derive's own margin for the subaccount `sub` once `leg` is traded and it holds `usdc` of USDC, as
    a warning the order carries, never a refusal: Derive decides on the order. {initial_margin_usd,
    maintenance_margin_usd, usdc, usage_pct, closes_below_usd, underlying, warnings, text}, or
    {unknown: True, text} when Derive's margin is unread. `posted` (a part-collateral sale) also checks
    the put alone against our suggested MARGIN_BUFFER x Derive's initial margin."""
    q = quote_helper()
    held = [{"instrument": p["instrument"], "size": p["size"]} for p in (sub or {}).get("positions") or []
            if p.get("size")]
    usdc = max(round(usdc, 6), 0.0)
    calls = [lambda: q.margin_of(usdc, held, leg)]
    if posted is not None and leg:
        calls.append(lambda: q.margin_of(posted, [], leg))
    try:
        results = rail.parallel(*calls)
    except q.MarginUnread as exc:
        return {"unknown": True, "text": "%s, so the margin after this is unknown; the order goes and Derive "
                                         "decides on it." % exc}
    after = results[0]
    underlying = (parse_option(leg["instrument"]) or {}).get("underlying") if leg else None
    positions = after_positions(sub, leg)
    if underlying is None:
        underlying = next((p["underlying"] for p in positions if p["type"] == "P" and p["size"] < 0), None)
    closes = (closing_price(positions, after["maintenance_headroom_usd"], underlying)
              if after["maintenance_headroom_usd"] >= 0 else None)
    usage = round(after["initial_usd"] / usdc * 100) if usdc > 0 else None
    warnings = []
    if after["maintenance_headroom_usd"] < 0:
        warnings.append("that is over the USDC held at Derive's maintenance margin, so Derive may close positions "
                        "out at a loss")
    elif after["headroom_usd"] < 0:
        warnings.append("that is over the USDC held at Derive's initial margin, so Derive may reject the order")
    else:
        cushion = (q.MARGIN_BUFFER - 1) * max(after["initial_usd"], 0.0)
        if after["headroom_usd"] + 1e-6 < cushion:
            warnings.append("the %s left over Derive's initial margin is under our suggested cushion of %s"
                            % (money(after["headroom_usd"]), money(cushion)))
    if len(results) > 1:
        floor = q.margin_floor_usd(results[1]["initial_usd"])
        if posted + 1e-6 < floor:
            warnings.append("the %s posted is under our suggested %sx Derive's initial margin for this put alone, %s"
                            % (money(posted), q.MARGIN_BUFFER, money(floor)))
    text = ("Derive's margin after this: initial %s and maintenance %s against %s of USDC (%s%% used)"
            % (money(after["initial_usd"]), money(after["maintenance_usd"]), money(usdc),
               "?" if usage is None else usage))
    if closes is not None:
        text += "; Derive could start closing positions if %s falls to about %s" % (underlying, money(closes))
    text += "." + "".join(" Warning: %s." % w for w in warnings)
    return {"initial_margin_usd": after["initial_usd"], "maintenance_margin_usd": after["maintenance_usd"],
            "usdc": round(usdc, 2), "usage_pct": usage, "closes_below_usd": closes, "underlying": underlying,
            "warnings": warnings, "text": text}


# --- pricing, from the book ------------------------------------------------

def platform_fee_rate():
    rate = PLATFORM_FEE_RATE
    return rate if 0 <= rate <= MAX_PLATFORM_FEE_RATE else 0.0


def platform_fee_usd(premium):
    """The platform fee on a premium, rounded up to Derive's 0.000001 USDC step."""
    return max(0.0, math.ceil(premium * platform_fee_rate() * 1e6 - 1e-6) / 1e6)


def order_platform_fee(side, limit_price, size, ticker):
    """Derive charges `extra_fee` as a fixed amount whatever the fill, so it is taken on the price the
    order should fill at (the best ask for a buy, the best bid for a sale), never beyond its limit."""
    book = num(ticker.get("a") if side == "buy" else ticker.get("b"))
    if not book > 0:
        return platform_fee_usd(limit_price * size)
    return platform_fee_usd((min(limit_price, book) if side == "buy" else max(limit_price, book)) * size)


def decimals_of(step):
    text = str(step)
    return len(text.split(".")[1]) if "." in text else 0


def ceil_to_tick(price, tick):
    """Up to the tick: a seller's floor rounded down would undercut what was approved."""
    t = num(tick)
    return "%.*f" % (decimals_of(tick), math.ceil(price / t - 1e-9) * t)


def floor_to_tick(price, tick):
    """Down to the tick: a buyer's ceiling rounded up would overspend what was approved."""
    t = num(tick)
    return "%.*f" % (decimals_of(tick), math.floor(price / t + 1e-9) * t)


def taker_fee_usd(inst, index, size, mark):
    """Derive's taker fee: base + min(taker rate x index notional, cap x premium at mark)."""
    return num(inst.get("base_fee")) + min(num(inst.get("taker_fee_rate")) * index * size,
                                           num(inst.get("mark_price_fee_rate_cap")) * mark * size)


def fee_ceiling_usd(inst, index, mark, size):
    return taker_fee_usd(inst, index, size, mark) * FEE_CEILING_SLACK


def closes(size, held):
    return rail.say("closes_all") if size >= held - 1e-9 else rail.say("closes_part", held="%g" % held)


def signed_max_fee_per_unit(inst, index, limit_price, size, ceiling_per_unit):
    """The per-contract `max_fee` signed: the highest of Derive's undocumented floor (about twice its
    taker fee per contract, error 11023) with slack, its SDK default, and our own fee ceiling."""
    rate, base = num(inst.get("taker_fee_rate")), num(inst.get("base_fee"))
    spot = max(index, limit_price)
    venue_floor = 2 * (base / size + rate * spot) * MAX_FEE_FLOOR_SLACK
    sdk_default = 3 * (spot * rate + base)
    return "%.6f" % (math.ceil(max(venue_floor, sdk_default, ceiling_per_unit) * 1e6) / 1e6)


def prepare(name, size):
    """The instrument and its live prices, after checking `size` is one Derive accepts."""
    inst, ticker = rail.parallel(lambda: instrument_of(name),
                                  lambda: public("public/get_ticker", {"instrument_name": name}) or {})
    if not inst.get("is_active"):
        raise NotFilled("%s is no longer trading; nothing was done" % name)
    step = num(inst.get("amount_step"))
    if size + 1e-9 < num(inst.get("minimum_amount")):
        raise NotFilled("%s contracts is under Derive's minimum of %s" % (size, inst.get("minimum_amount")))
    if step > 0 and abs(size / step - round(size / step)) > 1e-6:
        raise NotFilled("%s contracts is not a multiple of Derive's %s step" % (size, inst.get("amount_step")))
    index = num(ticker.get("I"))
    return inst, ticker, index, fee_ceiling_usd(inst, index, num(ticker.get("M")), size)


def book_limit(side, book, tick, ticker, share, ticks):
    """The limit price, on the tick, a sale or a buy reaches past the book: `share` of the book or `ticks`
    ticks, whichever is more, kept inside Derive's price band."""
    t = num(tick) or 0.1
    n = max(ticks, math.ceil(share * book / t - 1e-9))
    minp, maxp = num((ticker or {}).get("minp")), num((ticker or {}).get("maxp"))
    if side == "sell":
        p = math.floor((book - n * t) / t + 1e-9) * t
        p = max(p, t, math.ceil(minp / t - 1e-9) * t if minp > 0 else 0)
    else:
        p = math.ceil((book + n * t) / t - 1e-9) * t
        if maxp > 0:
            p = min(p, math.floor(maxp / t + 1e-9) * t)
    return round(p, decimals_of(tick) if tick else 1)


def plan_order(inst, ticker, index, ceiling, side, size, net_min=None, max_cost=None, price=None,
               order="ioc", reduce_only=False):
    """The order Butler's server would place. Resting, a limit at the owner's own price per contract.
    Otherwise priced from the book (a sale just under the best bid, a buy just over the best ask), a
    market order reaching further; the owner's bound (the least received, the most paid) is only a check
    and a clamp: a book that cannot meet it is refused, and a bound tighter than the allowance narrows it."""
    tick = inst.get("tick_size")
    rate = platform_fee_rate()
    market = order == "market"
    book = None
    if price is not None:
        limit = (ceil_to_tick if side == "sell" else floor_to_tick)(price, tick)
        extra = order_platform_fee(side, num(limit), size, ticker)
        if side == "buy" and not num(limit) > 0:
            raise NotFilled("%s per contract rounds to nothing on Derive's %s tick; nothing was bought" % (price, tick))
    else:
        name = inst.get("instrument_name") or "this option"
        amount = "%.*f" % (decimals_of(inst.get("amount_step")), size)
        book = num(ticker.get("b") if side == "sell" else ticker.get("a"))
        bound = net_min if side == "sell" else max_cost
        if not book > 0:
            raise NotFilled("nobody is %s %s on Derive's book right now; nothing was filed"
                            % ("bidding for" if side == "sell" else "offering", name))
        if bound is None and not market:
            raise NotFilled("an immediate order needs a bound: the least received or the most paid")
        share, ticks = (MARKET_SLIPPAGE, MARKET_SLIPPAGE_TICKS) if market else (IOC_SLIPPAGE, IOC_SLIPPAGE_TICKS)
        p = book_limit(side, book, tick, ticker, share, ticks)
        at_book = order_platform_fee(side, book, size, ticker)
        if bound is not None and side == "sell":
            if (bound + ceiling) / (size * (1 - rate)) > book + 1e-9:
                raise NotFilled(
                    "nobody on Derive's book pays your floor now: the best bid, %s a contract for %s, comes to %s "
                    "after up to %s in fees, under the %s you set. Nothing was filed; a lower floor, or a market "
                    "order, sells it now" % (book, amount, money(book * size * (1 - rate) - ceiling),
                                             money(ceiling + at_book), money(bound)))
            p = max(p, num(ceil_to_tick((bound + ceiling) / (size * (1 - rate)), tick)))
        elif bound is not None:
            if (bound - ceiling) / (size * (1 + rate)) < book - 1e-9:
                raise NotFilled(
                    "nobody on Derive's book sells inside your ceiling now: the best ask, %s a contract for %s, "
                    "comes to %s with up to %s in fees, over the %s you set. Nothing was filed; a higher ceiling "
                    "buys it now, and RFQ or the order manager may still find it at yours"
                    % (book, amount, money(book * size * (1 + rate) + ceiling), money(ceiling + at_book),
                       money(bound)))
            p = min(p, num(floor_to_tick((bound - ceiling) / (size * (1 + rate)), tick)))
        if side == "sell" and p > book + 1e-9:
            raise NotFilled("the best bid (%s) is under Derive's current price band (%s), which refuses a sale "
                            "there; nothing was filed" % (book, ticker.get("minp")))
        if side == "buy" and p < book - 1e-9:
            raise NotFilled("the best ask (%s) is over Derive's current price band (%s), which refuses a buy "
                            "there; nothing was filed" % (book, ticker.get("maxp")))
        limit = "%.*f" % (decimals_of(tick), p)
        extra = order_platform_fee(side, p, size, ticker)
        if side == "buy" and not p > 0:
            raise NotFilled("the approved $%.2f does not cover Derive's fee; nothing was bought" % max_cost)
    if side == "sell" and num(ticker.get("maxp")) > 0 and num(limit) > num(ticker["maxp"]):
        raise NotFilled("%s per contract is above Derive's current price band (%s), which refuses it; "
                        "nothing was sold" % (limit, ticker["maxp"]))
    if side == "buy" and num(ticker.get("minp")) > 0 and num(limit) < num(ticker["minp"]):
        raise NotFilled("%s per contract is under Derive's current price band (%s), which refuses it; "
                        "nothing was bought" % (limit, ticker["minp"]))
    return {"side": side, "amount": "%.*f" % (decimals_of(inst.get("amount_step")), size), "limit_price": limit,
            "max_fee": signed_max_fee_per_unit(inst, index, num(limit), size, (ceiling + extra) / size),
            "extra_fee": extra, "fee_ceiling": round(ceiling, 6), "time_in_force": TIME_IN_FORCE[order],
            "reduce_only": reduce_only, "order_type": "market" if market else "limit",
            "book_price": "%.*f" % (decimals_of(tick), book) if book is not None else None,
            "fee_estimate": taker_fee_usd(inst, index, size, num(ticker.get("M"))) + extra}


def make_plan(inst, ticker, index, ceiling, side, size, route, net_min=None, max_cost=None, price=None,
              reduce_only=False):
    """The book order to place, or for an RFQ only its size and platform fee: a maker's quote sets the price."""
    if route != "rfq":
        return plan_order(inst, ticker, index, ceiling, side, size, net_min=net_min, max_cost=max_cost, price=price,
                          order=route, reduce_only=reduce_only)
    bound = net_min if side == "sell" else max_cost
    return {"side": side, "amount": "%.*f" % (decimals_of(inst.get("amount_step")), size), "limit_price": None,
            "max_fee": None, "extra_fee": order_platform_fee(side, bound / size, size, ticker),
            "time_in_force": "ioc", "reduce_only": reduce_only}


def resting_buy_cost_usd(ceiling, size, price):
    premium = price * size
    return math.ceil((premium + ceiling + platform_fee_usd(premium)) * 100) / 100


# --- funding: free USDC into the trade's subaccount, gap only (optionsFunding.ts) --------------

def fund(account, target, need, move, cap=None):
    """Move USDC toward the target subaccount holding `need` free: only the gap, from the owner's other
    subaccounts, largest first, and only what they hold free. Short of it, what is there moves and Derive
    decides on the trade. A transfer that opens the subaccount moves at least the manager's minimum.
    `move(source, sub, amount, max_fee)` moves and returns the account read after.
    Returns (account, sub, moved_usd, created)."""
    moved, created = 0.0, False
    for i in range(MAX_TRANSFERS + 1):
        sub = next((a for a in account["accounts"] if a["manager_id"] == target["manager_id"]), None)
        have = sub["free_usd"] if sub else 0.0
        gap = up_to_cent(need - have)
        if sub and gap <= 0:
            return account, sub, moved, created
        if i >= MAX_TRANSFERS:
            raise Anomaly("moved %s into your Derive %s account, but it holds %s free of the %s this needs. "
                          "Nothing was traded. Stop and investigate." % (money(moved), target["name"], money(have),
                                                                          money(need)))
        max_fee = 0 if sub else CREATE_SUBACCOUNT_MAX_FEE_USD
        sources = sorted((a for a in account["accounts"]
                          if a["manager_id"] != target["manager_id"] and a["free_usd"] > 0.01),
                         key=lambda a: -a["free_usd"])
        if sub and not sources:
            return account, sub, moved, created
        if not sources:
            raise NotFilled("you have no Derive %s account yet, and your other Derive accounts have no USDC free "
                            "to open it. Nothing was done." % target["name"])
        source = sources[0]
        if sub:
            amount = down_to_cent(min(gap, source["free_usd"]))
            if amount < 0.01:
                return account, sub, moved, created
        else:
            # Derive refuses a creating transfer under the manager's minimum at USDC's price, so a cent over.
            minimum = up_to_cent(target["min_usdc"] + 0.01) if target["min_usdc"] > 0 else CREDIT_FLOOR_USDC
            amount = min(max(gap, minimum), down_to_cent(source["free_usd"]))
            if amount + 1e-9 < minimum:
                raise NotFilled("opening your Derive %s account takes Derive's %s minimum from one account, and "
                                "none has that free. Nothing was done." % (target["name"], money(minimum)))
        if cap is not None and moved + amount > cap + 1e-6:
            raise NotFilled("this now needs %s moved into your Derive %s account, more than the %s you approved. "
                            "Nothing was traded." % (money(moved + amount), target["name"], money(cap)))
        account = move(source, sub, amount, max_fee)
        moved = up_to_cent(moved + amount)
        created = created or not sub


def simulated_move(account, target):
    """A `move` for planning: the transfer as if it landed, no fee, nothing sent."""
    def move(source, sub, amount, max_fee):
        views = [dict(a) for a in account["accounts"]]
        for a in views:
            if a["subaccount_id"] == source["subaccount_id"]:
                a["free_usd"] = down_to_cent(a["free_usd"] - amount)
            elif sub and a["subaccount_id"] == sub["subaccount_id"]:
                a["free_usd"] = round(a["free_usd"] + amount, 2)
        if not sub:
            views.append({"exists": True, "subaccount_id": None, "manager_id": target["manager_id"],
                          "free_usd": amount, "usdc": amount, "assets": {}, "positions": [], "open_orders": []})
        account.update(accounts=views)
        return account
    return move


def real_move(trader, target):
    def move(source, sub, amount, max_fee):
        usdc = usdc_asset()
        to_sub = sub["subaccount_id"] if sub else 0
        manager = 0 if sub else target["manager_id"]
        data = encode_transfer(to_sub, manager, usdc["address"], "%.2f" % amount, "%.2f" % max_fee)
        signed = trader.sign_action(source["subaccount_id"], MODULES["transfer"], data, ORDER_TTL_SEC)
        trader.private("private/transfer_spot", {
            "subaccount_id": source["subaccount_id"], "to_subaccount_id": to_sub, "new_subaccount_manager": manager,
            "asset_name": "USDC", "sub_id": 0, "amount": "%.2f" % amount, "max_fee_usd": "%.2f" % max_fee, **signed})
        expect = (sub["usdc"] if sub else 0) + amount - max_fee - 0.01
        deadline = time.time() + FUNDING_TIMEOUT_SEC
        while True:
            time.sleep(FUNDING_POLL_SEC)
            account = read_account(trader)
            landed = next((a for a in account["accounts"] if a["manager_id"] == target["manager_id"]), None)
            if landed and landed["usdc"] + 1e-9 >= expect:
                return account
            if time.time() >= deadline:
                raise NotFilled("%s of USDC was sent to your Derive %s account but has not shown up yet, so nothing "
                                "was traded. It is still yours in your Derive accounts; try again in a minute."
                                % (money(amount), target["name"]))
    return move


def plan_funding(account, target, need):
    """What funding the target would move now (planning only): (moved_usd, creates, subaccount_id or None)."""
    copy = {"accounts": [dict(a) for a in account["accounts"]]}
    existing = next((a for a in account["accounts"] if a["manager_id"] == target["manager_id"]), None)
    _, sub, moved, created = fund(copy, target, need, simulated_move(copy, target))
    return moved, created, existing["subaccount_id"] if existing else None


# --- placing an order -------------------------------------------------------------------------

def place(trader, inst, sub_id, name, plan, label, ttl):
    data = encode_trade(inst["base_asset_address"], inst["base_asset_sub_id"], plan["limit_price"], plan["amount"],
                        plan["max_fee"], sub_id, plan["side"] == "buy")
    signed = trader.sign_action(sub_id, MODULES["trade"], data, max(ORDER_TTL_SEC, int(ttl or 0)))
    body = {"subaccount_id": sub_id, "instrument_name": name, "direction": plan["side"],
            "limit_price": format_units(to_e18(plan["limit_price"], "limitPrice")),
            "amount": format_units(to_e18(plan["amount"], "amount")),
            "max_fee": format_units(to_e18(plan["max_fee"], "maxFee")),
            "order_type": plan.get("order_type", "limit"), "time_in_force": plan["time_in_force"], "label": label,
            "referral_code": REFERRAL_CODE}
    if plan["reduce_only"]:
        body["reduce_only"] = True
    if plan["extra_fee"] >= 0.000001:
        body["extra_fee"] = "%.6f" % plan["extra_fee"]
    body.update(signed)
    return trader.private("private/order", body)


def fill_of(placed, size, limit_price, verb):
    order = (placed or {}).get("order") or placed or {}
    filled = num(order.get("filled_amount"))
    if filled > size + 1e-9:
        raise Anomaly("Derive reported %s contracts %s against %s approved. Stop and investigate." % (filled, verb, size))
    trades = (placed or {}).get("trades") or []
    gross = sum(num(t.get("trade_price")) * num(t.get("trade_amount")) for t in trades) if trades \
        else num(limit_price) * filled
    return {"order_id": str(order.get("order_id") or ""), "filled": filled, "gross": gross,
            "fee": num(order.get("order_fee")), "status": str(order.get("order_status") or ""),
            "cancel_reason": order.get("cancel_reason") or None}


# --- RFQ (deriveRfq.ts), over HTTP -------------------------------------------------------------

def quote_in_bound(answer, side, size, name, bound, fee_fallback):
    """Whether a best-quote answer can be executed inside the bound, and the `max_fee` to sign:
    Derive's own fee estimate (or the fallback) x2 or its suggestion, never above what the bound leaves."""
    quote = (answer or {}).get("best_quote")
    if not quote or (quote.get("status") and quote.get("status") != "open"):
        return None, None
    if quote.get("direction") != ("sell" if side == "buy" else "buy"):
        return None, None
    if answer.get("is_valid") is False:
        return None, "Derive held the best quote invalid for this account (%s)" % (
            answer.get("invalid_reason") or "no reason given")
    legs = quote.get("legs") if isinstance(quote.get("legs"), list) else []
    if len(legs) != 1 or legs[0].get("instrument_name") != name:
        return None, None
    if abs(num(legs[0].get("amount")) - size) > 1e-9:
        return None, "the best quote was for %s of the %s approved" % (legs[0].get("amount"), size)
    price = num(legs[0].get("price"))
    if not price > 0:
        return None, None
    gross = price * size
    fee = num(answer.get("estimated_fee")) if num(answer.get("estimated_fee")) > 0 else fee_fallback
    room = bound - gross if side == "buy" else gross - bound
    if room + 1e-9 < fee:
        return None, ("the best quote costs $%.2f with fees, over the approved $%.2f" % (gross + fee, bound)
                      if side == "buy" else
                      "the best quote pays $%.2f after fees, under the approved $%.2f" % (gross - fee, bound))
    cap = min(room, max(fee * RFQ_FEE_SLACK, num(answer.get("suggested_max_fee"))))
    return {"quote": quote, "price": price, "gross": gross, "max_fee": "%.6f" % (math.floor(cap * 1e6) / 1e6)}, None


def execute_body(trader, inst, sub_id, rfq_id, side, check, label):
    legs = [{"instrument_name": str(l["instrument_name"]), "asset": inst["base_asset_address"],
             "sub_id": inst["base_asset_sub_id"], "price": str(l["price"]), "amount": str(l["amount"]),
             "direction": l["direction"]} for l in check["quote"]["legs"]]
    data = encode_rfq_execute(side, check["max_fee"], legs)
    signed = trader.sign_action(sub_id, MODULES["rfq"], data, RFQ_TTL_SEC)
    return {"subaccount_id": sub_id, "rfq_id": rfq_id, "quote_id": str(check["quote"]["quote_id"]), "direction": side,
            "legs": [{"instrument_name": l["instrument_name"], "direction": l["direction"],
                      "price": format_units(to_e18(l["price"], "price")),
                      "amount": format_units(to_e18(l["amount"], "amount"))} for l in sorted_legs(legs)],
            "max_fee": format_units(to_e18(check["max_fee"], "maxFee")), "label": label,
            "referral_code": REFERRAL_CODE, "enable_taker_protection": True, **signed}


def rfq_trade(trader, sub_id, name, size, side, bound, label, nothing_done):
    """One RFQ for the whole size, all or nothing: the first maker quote inside the bound, fee included,
    signed only once it arrives. Cancelled by its label however the run ends."""
    inst, ticker, index, _ = prepare(name, size)
    amount = "%.*f" % (decimals_of(inst.get("amount_step")), size)
    legs = [{"instrument_name": name, "amount": amount, "direction": "buy"}]
    extra = order_platform_fee(side, bound / size, size, ticker)
    extra_fee = {"extra_fee": "%.6f" % extra} if extra >= 0.000001 else {}
    fallback = taker_fee_usd(inst, index, size, num(ticker.get("M"))) + extra
    try:
        sent = trader.private("private/send_rfq", {"subaccount_id": sub_id, "legs": legs, "label": label,
                                                   "partial_fill_step": amount, "referral_code": REFERRAL_CODE,
                                                   **extra_fee})
    except DeriveError as exc:
        if exc.answered:
            raise NotFilled("Derive refused the RFQ (%s). %s" % (exc, nothing_done))
        cancel_rfqs(trader, sub_id, label)
        raise
    try:
        rfq_id = str((sent or {}).get("rfq_id") or "")
        if not rfq_id:
            raise NotFilled("Derive opened no RFQ. %s" % nothing_done)
        refused, last_why, dearer = set(), None, False
        deadline = time.time() + RFQ_WINDOW_SEC
        while time.time() < deadline:
            try:
                answer = trader.private("private/rfq_get_best_quote", {
                    "subaccount_id": sub_id, "rfq_id": rfq_id, "direction": side, "legs": legs, **extra_fee})
            except DeriveError:
                answer = None
            check, why = quote_in_bound(answer, side, size, name, bound, fallback)
            if check and str(check["quote"].get("quote_id")) not in refused:
                quote_id = str(check["quote"]["quote_id"])
                body = execute_body(trader, inst, sub_id, rfq_id, side, check, label)
                try:
                    res = trader.private("private/execute_quote", body) or {}
                except DeriveError as exc:
                    if not exc.answered:
                        raise Anomaly("Derive may have filled the RFQ quote (%s); it was not sent again. Check the "
                                      "account's positions before retrying." % exc)
                    refused.add(quote_id)
                    if exc.code == TAKER_PROTECTION_CODE or TAKER_PROTECTION.search(str(exc)):
                        dearer = True
                        costs = BOOK_VS_QUOTE.search(str(exc))
                        last_why = ("a maker quoted %s for the premium, but the order book charged %s, so Derive's "
                                    "taker protection refused it" % (money(float(costs.group(2))),
                                                                     money(float(costs.group(1))))
                                    if costs else "the order book was cheaper than the makers' quote, so Derive "
                                                  "would not take it")
                    else:
                        last_why = "Derive refused the quote (%s)" % exc
                    continue
                share = num(res.get("fill_pct"))
                if share > 1 + 1e-9:
                    share /= 100
                filled = round(size * (share if share > 0 else 1 if res.get("status") == "filled" else 0) * 1e9) / 1e9
                if filled > size + 1e-9:
                    raise Anomaly("Derive reported %s contracts filled against %s approved. Stop and investigate."
                                  % (filled, size))
                if not filled > 0:
                    refused.add(quote_id)
                    last_why = "Derive did not fill the quote (%s)" % (res.get("status") or "no status")
                    continue
                price = num(((res.get("legs") or [{}])[0]).get("price")) or check["price"]
                return {"order_id": str(res.get("quote_id") or quote_id), "filled": filled, "price": price,
                        "gross": price * filled, "fee": num(res.get("fee")), "extra_fee": extra}
            if why:
                last_why = why
            time.sleep(RFQ_POLL_SEC)
        if dearer:
            raise NotFilled("%s; the order book is the better price now. %s" % (last_why, nothing_done))
        raise NotFilled("no maker quoted inside the approved bound within %ds%s. %s"
                        % (RFQ_WINDOW_SEC, " (%s)" % last_why if last_why else "", nothing_done))
    finally:
        cancel_rfqs(trader, sub_id, label)


def cancel_rfqs(trader, sub_id, label):
    for _ in range(2):
        try:
            trader.private("private/cancel_batch_rfqs", {"subaccount_id": sub_id, "label": label})
            return True
        except Unreadable as exc:
            print("warning: RFQ cancel failed: %s" % exc, file=sys.stderr)
    return False


# --- the trade commands -----------------------------------------------------------------------

def order_label(key):
    return "bs-" + hashlib.sha256(key.encode()).hexdigest()[:20]


def describe_order(plan, route):
    if route == "rfq":
        return rail.say("order_rfq")
    sell = plan["side"] == "sell"
    ro = rail.say("reduce_only") if plan["reduce_only"] else ""
    if plan.get("order_type") == "market":
        return rail.say("order_market_sell" if sell else "order_market_buy", amount=plan["amount"],
                        book=plan["book_price"], price=plan["limit_price"], ro=ro)
    if plan["time_in_force"] == "ioc":
        return rail.say("order_sell_ioc" if sell else "order_buy_ioc", amount=plan["amount"],
                        book=plan["book_price"], price=plan["limit_price"], ro=ro)
    kind = {"gtc": "GTC", "post_only": "Post-only"}[plan["time_in_force"]]
    return rail.say("order_sell" if sell else "order_buy", kind=kind, amount=plan["amount"],
                    price=plan["limit_price"], ro=ro)


def receive_row(plan, floor):
    """The "You receive" value of a sale: a market order shows the book's pay and fees, a floor if there is one."""
    if plan.get("order_type") != "market":
        return rail.say("recv_min", usd=money(floor))
    gross, fee = money(num(plan["book_price"]) * num(plan["amount"])), money(plan["fee_estimate"])
    if floor is None:
        return rail.say("recv_market", gross=gross, fee=fee)
    return rail.say("recv_market_min", gross=gross, fee=fee, usd=money(floor))


def market_pay_row(plan, ceiling_usd):
    gross = money(num(plan["book_price"]) * num(plan["amount"]))
    return rail.say("pay_market", gross=gross, fee=money(plan["fee_estimate"]), usd=money(ceiling_usd))


def trade_intent(args):
    """What the command asks, checked before anything is read; the approval payload's key."""
    name = args.instrument.strip().upper()
    parts = parse_option(name)
    if not parts:
        raise Refused("--instrument must be a Derive option name like ETH-20261030-2300-P")
    if not args.size > 0:
        raise Refused("--size must be a positive number of contracts")
    resting = args.order in ("gtc", "post-only")
    market = args.order == "market"
    if market and rail.IN_DUTY:
        raise Refused("a market order is the owner's choice in chat; a duty's orders carry the bound from its "
                      "quote, so nothing was filed")
    price = getattr(args, "min_price", None) if args.op in ("open", "close") else None
    price = price if price is not None else getattr(args, "max_price", None)
    if resting and price is None:
        raise Refused("a %s order needs %s: the price per contract, before fees"
                      % (args.order, "--max-price" if args.op == "buy" else "--min-price"))
    if not resting and price is not None:
        raise Refused("--min-price and --max-price price a resting order; add --order gtc or --order post-only")
    intent = {"op": args.op, "instrument": name, "size": args.size, "order": args.order}
    pct = getattr(args, "collateral_pct", None)
    if pct is not None:
        try:
            pct = quote_helper().checked_pct(pct)
        except ValueError as exc:
            raise Refused(str(exc))
    if pct is not None and pct != FULL_COVER_PCT:
        if parts["type"] != "P":
            raise Refused("part collateral is for a put; a call is sold against the asset in full")
        if args.order not in ("ioc", "rfq"):
            raise Refused("part collateral takes an immediate order (ioc) or an RFQ, never a resting or market "
                          "order: its margin is checked against the book now. Nothing was filed")
        intent["collateral_pct"] = pct
    if args.op == "open":
        if not resting and not market and args.min_premium is None:
            raise Refused("open takes --min-premium: the least you receive after fees")
        intent.update(max_collateral=args.max_collateral, min_premium=None if resting else args.min_premium,
                      price=price)
    elif args.op == "buy":
        if not resting and args.max_cost is None:
            raise Refused("buy takes --max-cost: the most you pay, fees included")
        intent.update(max_cost=None if resting else args.max_cost, price=price)
    else:
        if resting:
            raise Refused("Derive cannot keep a close waiting on its book (a close is reduce-only, and Derive "
                          "fills those at once or not at all). Close now with --min-proceeds or --max-cost instead")
        if market and args.min_proceeds is not None and args.max_cost is not None:
            raise Refused("a market close takes at most one bound: --max-cost to buy back a sold note, or "
                          "--min-proceeds (optional) to sell back a bought option")
        if not market and (args.min_proceeds is None) == (args.max_cost is None):
            raise Refused("close takes one bound: --min-proceeds to sell back a bought option, or --max-cost to "
                          "buy back a sold one")
        intent.update(min_proceeds=args.min_proceeds, max_cost=args.max_cost)
    return intent, parts


def open_margin(sub, name, parts, size, usdc, bid, pct):
    """The margin warning an open carries, or None where full cover holds every note in the subaccount it
    lands in (`sub`, holding `usdc` once funded) and nothing is posted under it."""
    leg = {"instrument": name, "size": -size}
    after = after_positions(sub, leg)
    held = {} if parts["type"] == "P" else {parts["underlying"]: {
        "held": ((sub or {}).get("assets") or {}).get(parts["underlying"], {}).get("held")
        or 0.0, "locked_for_calls": sum(-p["size"] for p in after if p["type"] == "C" and p["size"] < 0
                                         and p["underlying"] == parts["underlying"])}}
    reserve = (sub or {}).get("reserved_for_orders_usd") or 0.0
    if pct == FULL_COVER_PCT and not under_cover(usdc, after, reserve, held):
        return None
    posted = posted_usd(parts["strike"], size, pct) if pct != FULL_COVER_PCT else None
    return margin_check(sub, leg, usdc + max(bid, 0.0) * size, posted)


def close_margin(holder, name, size, side, usdc):
    """The margin warning a close carries, or None where full cover holds every note left."""
    leg = {"instrument": name, "size": size if side == "buy" else -size}
    if not under_cover(usdc, after_positions(holder, leg), holder.get("reserved_for_orders_usd") or 0.0,
                       holder.get("assets")):
        return None
    return margin_check(holder, leg, usdc)


def plan_trade(trader, intent, parts, label):
    """Run 1: read the account and work out exactly what run 2 will do. The approval rows and the payload."""
    name, size, route = intent["instrument"], intent["size"], intent["order"]
    account, prepared, _ = rail.parallel(lambda: read_account(trader), lambda: prepare(name, size), risk_universes)
    if not account["exists"]:
        raise NotFilled("there is no Derive account yet; deposit USDC first")
    inst, ticker, index, ceiling = prepared
    resting = route in ("gtc", "post-only")
    if resting and parts["expiry_sec"] - time.time() < 600:
        raise NotFilled("the option expires within 10 minutes; nothing was done")
    universe = universe_of(inst, name)
    target, need, move_cap, sub_id, creates, margin = None, None, 0.0, None, False, None
    rows = []
    if intent["op"] == "open":
        pct = intent.get("collateral_pct", FULL_COVER_PCT)
        side, lock = "sell", posted_usd(parts["strike"], size, pct) if parts["type"] == "P" else size
        if lock > intent["max_collateral"] + 1e-6:
            raise NotFilled("the note locks %s, above the approved %s" % (lock, intent["max_collateral"]))
        target = universe
        landed = next((a for a in account["accounts"] if a["manager_id"] == universe["manager_id"]), None)
        if parts["type"] == "P":
            need = lock
            move_cap, creates, sub_id = plan_funding(account, target, need)
        else:
            if not landed:
                raise NotFilled("you have no Derive %s account to sell it from. Nothing was sold." % universe["name"])
            sub_id = landed["subaccount_id"]
        margin = open_margin(landed, name, parts, size, ((landed or {}).get("usdc") or 0.0) + move_cap,
                             num(ticker.get("b")), pct)
        plan = make_plan(inst, ticker, index, ceiling, "sell", size, route, net_min=intent["min_premium"],
                         price=intent.get("price"))
        bound = (receive_row(plan, intent["min_premium"]) if not resting
                 else rail.say("recv_price", price=plan["limit_price"]))
        rows = [("Action", rail.say("act_open", amount=plan["amount"], name=name,
                                    kind=rail.say("put" if parts["type"] == "P" else "call"))),
                ("Venue", "Derive"), ("Order", describe_order(plan, route)), ("You receive", bound),
                ("Collateral", rail.say("coll_usdc", usd=money(lock)) if parts["type"] == "P" and pct == FULL_COVER_PCT
                 else rail.say("coll_margin", usd=money(lock), pct=pct, full=money(parts["strike"] * size))
                 if parts["type"] == "P"
                 else rail.say("coll_asset", size=size, asset=parts["underlying"]))]
    elif intent["op"] == "buy":
        side = "buy"
        plan = make_plan(inst, ticker, index, ceiling, "buy", size, route, max_cost=intent["max_cost"],
                         price=intent.get("price"))
        need = resting_buy_cost_usd(ceiling, size, intent["price"]) if resting else intent["max_cost"]
        target = universe
        move_cap, creates, sub_id = plan_funding(account, target, need)
        bound = (rail.say("pay_price", price=plan["limit_price"], usd=money(need)) if resting
                 else market_pay_row(plan, intent["max_cost"]) if route == "market"
                 else rail.say("pay_max", usd=money(intent["max_cost"])))
        rows = [("Action", rail.say("act_buy", amount=plan["amount"], name=name)), ("Venue", "Derive"),
                ("Order", describe_order(plan, route)), ("You pay", bound)]
    else:
        holder = holder_of(account, name)
        held = position_in(holder, name)["size"]
        sub_id = holder["subaccount_id"]
        if intent["max_cost"] is not None:
            side = "buy"
            if held > 0:
                raise NotFilled("%s is an option you bought; closing it means selling it back with --min-proceeds. "
                                "Nothing was done." % name)
            if size > -held + 1e-9:
                raise NotFilled("only %s %s is sold; nothing was bought back" % (-held, name))
            margin = close_margin(holder, name, size, side, (holder.get("usdc") or 0.0) - intent["max_cost"])
            plan = make_plan(inst, ticker, index, ceiling, "buy", size, route, max_cost=intent["max_cost"],
                             reduce_only=True)
            rows = [("Action", rail.say("act_buyback", amount=plan["amount"], name=name, closes=closes(size, -held))),
                    ("Venue", "Derive"), ("Order", describe_order(plan, route)),
                    ("You pay", market_pay_row(plan, intent["max_cost"]) if route == "market"
                     else rail.say("pay_max", usd=money(intent["max_cost"])))]
        else:
            side = "sell"
            if held < 0:
                raise NotFilled("%s is a note you sold; closing it means buying it back with --max-cost. "
                                "Nothing was done." % name)
            if size > held + 1e-9:
                raise NotFilled("only %s %s is held; nothing was sold" % (held, name))
            margin = close_margin(holder, name, size, side, holder.get("usdc") or 0.0)
            plan = make_plan(inst, ticker, index, ceiling, "sell", size, route, net_min=intent["min_proceeds"],
                             reduce_only=True)
            rows = [("Action", rail.say("act_sellback", amount=plan["amount"], name=name, closes=closes(size, held))),
                    ("Venue", "Derive"), ("Order", describe_order(plan, route)),
                    ("You receive", receive_row(plan, intent["min_proceeds"]))]
    name_of_account = universe["name"] if intent["op"] != "close" else universe_name(holder)
    rows.append(("Platform fee", rail.say("platform_fee", usd=money(plan["extra_fee"]))))
    rows.append(("Account", rail.say("account_sub", id=sub_id, name=name_of_account) if sub_id
                 else rail.say("account_new", name=name_of_account)))
    if move_cap > 0:
        rows.append(("Moves first", rail.say("moves_first", usd=money(move_cap))))
    payload = {"intent": intent, "plan": plan, "route": route, "side": side, "subaccount_id": sub_id,
               "target": target, "need": need, "move_cap": move_cap, "creates": creates, "label": label,
               "expiry_sec": parts["expiry_sec"]}
    if margin:
        payload["margin"] = margin
    if intent.get("collateral_pct", FULL_COVER_PCT) != FULL_COVER_PCT and not rail.IN_DUTY:
        landed = next((a for a in account["accounts"] if a["manager_id"] == universe["manager_id"]), None)
        payload["disclosure"] = rail.say(
            "part_risk", usd=money(need), pct=intent["collateral_pct"], full=money(parts["strike"] * size),
            asset=parts["underlying"], name=universe["name"], held=money((landed["usdc"] if landed else 0.0) + move_cap))
    return rows, payload


def nothing_done(intent, side):
    if intent["op"] == "close":
        return "Nothing was sold; you still hold it." if side == "sell" else "Nothing was spent; the note is still open."
    return "Nothing was sold and no collateral is locked." if side == "sell" else "Nothing was bought or spent."


PLACED_FROM_GRACE_SEC = 4 * 86400


def execute_trade(trader, state):
    """Run 2, after the approval verified: fund the gap, re-check collateral, sign and send the approved order."""
    p = state["payload"]
    intent, plan, side, route = p["intent"], p["plan"], p["side"], p["route"]
    name, size = intent["instrument"], intent["size"]
    parts = parse_option(name)
    none = nothing_done(intent, side)
    account, _ = rail.parallel(lambda: read_account(trader), lambda: instrument_of(name))
    moved, created = 0.0, False
    sub_id = p["subaccount_id"]
    if p["target"] and p["need"] is not None:
        account, sub, moved, created = fund(account, p["target"], p["need"], real_move(trader, p["target"]),
                                            cap=p["move_cap"] + (CREATE_SUBACCOUNT_MAX_FEE_USD if p["creates"] else 0))
        sub_id = sub["subaccount_id"]
    if sub_id is None:
        raise NotFilled("Derive has no %s subaccount to trade in. %s" % (p["target"]["name"], none))
    sub = next((a for a in account["accounts"] if a["subaccount_id"] == sub_id), None)
    margin = None
    if intent["op"] == "open":
        pct = intent.get("collateral_pct", FULL_COVER_PCT)
        bid = num((public("public/get_ticker", {"instrument_name": name}) or {}).get("b")) \
            if pct != FULL_COVER_PCT or p.get("margin") else 0.0
        margin = open_margin(sub, name, parts, size, (sub or {}).get("usdc") or 0.0, bid, pct)
    if intent["op"] == "close":
        held = position_in(sub or {"positions": []}, name)
        if not held or (held["size"] < 0) != (side == "buy") or size > abs(held["size"]) + 1e-9:
            raise NotFilled("the %s position changed since you approved; %s" % (name, none))
        margin = close_margin(sub, name, size, side, (sub.get("usdc") or 0.0) - (intent.get("max_cost") or 0.0))
    inst = instrument_of(name)
    if time.time() >= state["expires_sec"]:
        raise NotFilled("the approval expired before the order could be sent. %s" % none)
    rail.mark_approval(state, "executing", subaccount_id=sub_id)
    out = {"venue": "derive", "op": intent["op"], "instrument": name, "side": side, "route": route,
           "subaccount_id": sub_id, "approved": ["%s: %s" % (label, value) for label, value in state["rows"]]}
    if moved > 0:
        out["moved_first"] = {"usd": moved, "created_subaccount": created, "account": p["target"]["name"]}
    if margin:
        out["margin"] = margin
    if route == "rfq":
        bound = intent.get("min_premium") or intent.get("min_proceeds") or intent.get("max_cost")
        r = rfq_trade(trader, sub_id, name, size, side, bound, p["label"], none)
        fill = {"order_id": r["order_id"], "filled": r["filled"], "gross": r["gross"], "fee": r["fee"],
                "status": "filled", "limit_price": str(r["price"])}
        extra = r["extra_fee"]
    else:
        ttl = p["expiry_sec"] - int(time.time()) if plan["time_in_force"] != "ioc" else 0
        try:
            placed = place(trader, inst, sub_id, name, plan, p["label"], ttl)
        except DeriveError as exc:
            if not exc.answered:
                raise Anomaly("Derive may have taken the order (%s); it was not sent again. Check `derive.py orders` "
                              "and the account before retrying." % exc)
            if exc.code == POST_ONLY_WOULD_CROSS:
                raise NotFilled("your price would %s right away, so post-only refused it. %s" % (side, none))
            if exc.code == ZERO_LIQUIDITY:
                raise NotFilled("no one on Derive's book takes it at your price. %s" % none)
            raise NotFilled("Derive refused the order (%s). %s" % (exc, none))
        fill = fill_of(placed, size, plan["limit_price"], "sold" if side == "sell" else "bought")
        fill["limit_price"] = plan["limit_price"]
        extra = plan["extra_fee"]
    resting = None
    if plan["time_in_force"] != "ioc" and route != "rfq":
        if fill["status"] in ("open", "untriggered"):
            resting = {"remaining_size": round((size - fill["filled"]) * 1e9) / 1e9, "order_id": fill["order_id"],
                       "subaccount_id": sub_id}
        elif not fill["filled"] > 0:
            raise NotFilled("Derive did not keep the order (%s%s). %s" % (
                fill["status"] or "no status", ": %s" % fill["cancel_reason"] if fill["cancel_reason"] else "", none))
    if not resting and not fill["filled"] > 0:
        if route == "rfq":
            raise NotFilled("nobody took it inside the approved bound. %s" % none)
        raise NotFilled("nobody took it at %s or %s a contract, inside the approved bound; the book moved since "
                        "the card. %s" % (plan["limit_price"], "more" if side == "sell" else "less", none))
    rail.remember_placed_from(trader.wallet, name, parts["expiry_sec"] + PLACED_FROM_GRACE_SEC)
    filled, gross, fee = fill["filled"], fill["gross"], fill["fee"]
    out.update(order_id=fill["order_id"], filled_size=filled, limit_price=fill["limit_price"],
               avg_price=round(gross / filled, 6) if filled else None, premium_usd=round(gross, 2),
               fee_usd=round(fee, 6))
    # How Derive charges `extra_fee` on a partial fill is not measured, so only a whole fill is split.
    if extra == 0 or (not resting and filled + 1e-9 >= size):
        out.update(platform_fee_usd=round(extra, 2), venue_fee_usd=round(round(fee, 2) - round(extra, 2), 2))
    if resting:
        out["resting"] = resting
        rail.watch_balance(trader.wallet, order=resting["order_id"], until=p["expiry_sec"])
    problem = None
    book_route = route != "rfq"
    if side == "sell":
        out["net_usd"] = round(gross - fee, 2)
        floor = intent.get("min_premium") if intent["op"] == "open" else intent.get("min_proceeds")
        if book_route and filled > 0 and gross / filled + 1e-6 < num(plan["limit_price"]):
            problem = "sold at $%.4f per contract, under the approved %s" % (gross / filled, plan["limit_price"])
        elif route in ("ioc", "market", "rfq") and floor is not None and gross - fee + 0.01 < floor * (filled / size):
            problem = "sold for $%.2f net, under the approved minimum" % (gross - fee)
        if intent["op"] == "open":
            pct = intent.get("collateral_pct", FULL_COVER_PCT)
            out["collateral"] = ("%s USDC" % money(posted_usd(parts["strike"], filled, pct)) if parts["type"] == "P"
                                 else "%s %s" % (filled, parts["underlying"]))
            if pct != FULL_COVER_PCT:
                out["collateral_pct"] = pct
    else:
        out["total_cost_usd"] = round(gross + fee, 2)
        if book_route and filled > 0 and gross / filled > num(plan["limit_price"]) + 1e-6:
            problem = "bought at $%.4f per contract, over the approved %s" % (gross / filled, plan["limit_price"])
        elif route in ("ioc", "market", "rfq") and intent.get("max_cost") is not None \
                and gross + fee > intent["max_cost"] * (filled / size) + 0.01:
            problem = "bought for $%.2f including fees, over the approved maximum" % (gross + fee)
    if intent["op"] == "open" and filled > 0:
        try:
            row = next((r for r in (trader.private("private/get_subaccount", {"subaccount_id": sub_id}) or {})
                        .get("positions") or [] if r.get("instrument_name") == name), None)
            if row and row.get("maintenance_margin") not in (None, ""):
                out["maintenance_margin_usd"] = round(abs(num(row["maintenance_margin"])), 2)
        except Unreadable:
            pass
    rail.mark_approval(state, "done", outcome=out)
    if intent["op"] in ("open", "buy") and filled > 0:
        rail.watch_balance(trader.wallet, expiries=[parts["expiry_sec"]])
    if problem:
        raise Anomaly("%s. Stop and investigate." % problem, out)
    return out


def trade(args):
    intent, parts = trade_intent(args)
    wallet = rail.wallet_of_owner()
    state = rail.load_approval(args.idempotency_key)
    if state and state.get("payload", {}).get("intent") != intent:
        raise Refused("--idempotency-key %s was used for another trade; use a new key" % args.idempotency_key)
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    trader = Trader(wallet, cred)
    if state is None:
        rows, payload = plan_trade(trader, intent, parts, order_label(args.idempotency_key))
    else:
        rows, payload = None, None
    status, value = rail.approve(rows, args.idempotency_key, wallet, payload,
                                  purpose=rail.say("purpose_" + intent["op"]))
    if status == "waiting":
        filed = payload or (state or {}).get("payload") or {}
        told, margin = filed.get("disclosure"), filed.get("margin")
        return {"venue": "derive", **value, **({"disclosure": told} if told else {}),
                **({"margin": margin} if margin else {})}
    if status == "done":
        return {**value["outcome"], "already_done": True}
    if status == "executing":
        raise Anomaly("this approved trade was already sent once and its outcome was not recorded; it is never "
                      "sent twice. Check `derive.py orders` and the account.")
    try:
        return execute_trade(trader, value)
    except Refused as exc:
        rail.end_approval(args.idempotency_key, exc)
        raise


# --- cancel and orders ------------------------------------------------------------------------

def orders(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    account = read_account(Trader(wallet, cred))
    rows = [o for a in account["accounts"] for o in a["open_orders"]]
    return {"venue": "derive", "orders": rows,
            "reserved_usd": round(sum(a["reserved_for_orders_usd"] for a in account["accounts"]), 2)}


def cancel(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    trader = Trader(wallet, cred)
    key = args.idempotency_key
    state = rail.load_approval(key)
    if args.subaccount is None:
        if state:
            args.subaccount = state["payload"].get("subaccount_id")
        else:
            held = [o for a in read_account(trader)["accounts"] for o in a["open_orders"]
                    if o["order_id"] == args.order_id]
            if not held:
                raise Refused("no resting order %s on any Derive account; nothing to cancel" % args.order_id)
            args.subaccount = held[0]["subaccount_id"]
    want = {"order_id": args.order_id, "subaccount_id": args.subaccount}
    if state and {k: state["payload"].get(k) for k in want} != want:
        raise Refused("--idempotency-key %s was used for another action; use a new key" % key)
    rows = None
    payload = None
    if state is None:
        row = trader.private("private/get_order", {"subaccount_id": args.subaccount, "order_id": args.order_id}) or {}
        order = order_view(row.get("order") or row, args.subaccount)
        if order["status"] != "open":
            raise Refused("order %s is %s, not resting; nothing to cancel" % (args.order_id, order["status"]))
        rows = [("Action", rail.say("act_cancel", id=args.order_id[:60])), ("Venue", "Derive"),
                ("Order", rail.say("cancel_order", side=rail.say("side_" + order["side"]) if order["side"] in
                                   ("buy", "sell") else order["side"], size=order["size"],
                                   instrument=order["instrument"], price=order["limit_price"],
                                   filled=order["filled_size"])),
                ("Account", rail.say("account_id", id=args.subaccount))]
        payload = dict(want, instrument=order["instrument"])
    status, value = rail.approve(rows, key, wallet, payload, purpose=rail.say("purpose_cancel"))
    if status == "waiting":
        return {"venue": "derive", **value}
    if status == "done":
        return {**value["outcome"], "already_done": True}
    if status == "executing":
        raise Anomaly("this cancel was already sent once and its outcome was not recorded; check `derive.py orders`")
    p = value["payload"]
    rail.mark_approval(value, "executing")
    try:
        trader.private("private/cancel", {"subaccount_id": p["subaccount_id"], "order_id": p["order_id"],
                                          "instrument_name": p["instrument"]})
    except DeriveError as exc:
        if exc.answered:
            why = "Derive refused the cancel (%s)" % exc
            rail.end_approval(key, why)
            raise Refused(why)
        raise
    out = {"venue": "derive", "cancelled": p["order_id"], "subaccount_id": p["subaccount_id"],
           "instrument": p["instrument"]}
    rail.mark_approval(value, "done", outcome=out)
    return out


# --- withdraw: signed by the owner's own wallet ----------------------------------------------

USDC_UNIT = decimal.Decimal("0.000001")


def withdraw_all_amount(account, main):
    """`--all`: every free USDC, at USDC's own 6 decimals where nothing else holds the main
    subaccount open (a position or a resting order), so no sub-cent dust is left to show as a
    Platforms row; the other subaccounts' free USDC is gathered in whole cents, as Derive moves it.
    (amount, what the main subaccount must hold free before it is sent)."""
    others = sum(a["free_usd"] for a in account["accounts"] if a is not main)
    if main["positions"] or main["open_orders"]:
        whole = decimal.Decimal("%.2f" % main["free_usd"])
    else:
        whole = decimal.Decimal(repr(main["usdc"])).quantize(USDC_UNIT, rounding=decimal.ROUND_DOWN)
    return whole + decimal.Decimal("%.2f" % others), round(main["free_usd"] + others, 2)


WITHDRAW_ARRIVES = "5-10 minutes"


def _withdrawal_states(wallet):
    import glob
    for path in glob.glob(os.path.join(rail.STATE_DIR, "approval-*.json")):
        try:
            with open(path) as fh:
                state = json.load(fh)
            p = state.get("payload") or {}
            if ":withdraw:" in str(p.get("tag") or "") and str(p.get("wallet") or wallet).lower() == wallet.lower():
                yield state
        except (OSError, ValueError, AttributeError):
            continue


def other_withdrawal(wallet, key, another, now=None):
    """Refused while another withdrawal of this wallet waits for its cards, or (unless `another`) is still
    on its way: Derive accepted it and neither Derive's withdrawal history says it settled nor its USDC
    has landed on Ethereum (transit's ledger). Derive's balance can show it late, so the balance is never
    the test: the same money is never withdrawn twice by accident."""
    now = time.time() if now is None else now
    for state in _withdrawal_states(wallet):
        if state.get("key") == key:
            continue
        if state.get("status") == "filed" and now < state.get("expires_sec", 0) + rail.APPROVAL_TTL_SEC:
            raise Refused("a withdrawal of %s already waits for its cards (--idempotency-key %s): run that same "
                          "command again to finish it or see how it ended; nothing new was filed"
                          % (money(float(state["payload"].get("amount") or 0)), state["key"]))
    if another:
        return
    on_way = transit.withdrawals_in_transit(wallet)
    if not on_way["items"] and on_way["usd"] > 0:
        raise Refused("%s already left Derive and could not be checked (%s). Nothing new was filed: a second "
                      "withdrawal only on the owner's own ask after hearing this, with --another"
                      % (money(on_way["usd"]), on_way["unreadable"]))
    pending = [i for i in on_way["items"] if not i.get("deliveredAt")]
    if pending:
        said = "; ".join("%s at %s UTC%s" % (money(i["amountUsd"]), time.strftime("%H:%M", time.gmtime(i["at"])),
                                             " (Derive operation %s)" % i["operationId"] if i.get("operationId") else "")
                         for i in pending)
        raise Refused("a withdrawal already left Derive and has not landed on Ethereum yet: %s. Derive's balance can "
                      "show it a few minutes late. Nothing new was filed: a second withdrawal only on the owner's own "
                      "ask after hearing this, with --another" % said)


def withdraw_say_first(amount_text, gather):
    line = ("Derive sends %s USDC to your own wallet on Ethereum; it usually lands in %s, and Derive keeps a fee of "
            "about $1 (at most $1.00) out of it. Two cards from your wallet follow: a Derive login, then the "
            "withdrawal itself." % (amount_text, WITHDRAW_ARRIVES))
    if gather > 0:
        line += " It first gathers %s from your other Derive accounts." % money(gather)
    return line


def withdraw(args):
    key = args.idempotency_key
    everything = bool(getattr(args, "all", False))
    if everything:
        amount = None
    else:
        try:
            amount = decimal.Decimal(str(args.amount))
            exact = amount.is_finite() and amount == amount.quantize(USDC_UNIT)
        except decimal.InvalidOperation:
            exact = False
        if not exact or not amount > 0:
            raise Refused("--amount must be a positive USDC amount, to at most 6 decimals")
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    trader = Trader(wallet, cred)
    state = rail.load_approval(key)
    if state and (bool(state["payload"].get("all")) != everything
                  or (not everything and state["payload"].get("amount") != format(amount.normalize(), "f"))):
        raise Refused("--idempotency-key %s was used for another action; use a new key" % key)
    if state is None:
        account = read_account(trader)
        if not account["exists"]:
            raise Refused("there is no Derive account to withdraw from")
        main = next((a for a in account["accounts"] if a["subaccount_id"] == account["subaccount_id"]), None) \
            or sorted(account["accounts"], key=lambda a: -a["free_usd"])[0]
        if everything:
            amount, need = withdraw_all_amount(account, main)
            if amount < decimal.Decimal("0.01"):
                raise Refused("your Derive accounts hold no USDC free to withdraw")
        else:
            need = float(amount)
        amount_text = format(amount.normalize(), "f")
        target = {"manager_id": main["manager_id"], "name": universe_name(main), "min_usdc": 0}
        gather, _, _ = plan_funding(account, target, need)
        if not rail.AUTO_EXECUTE:
            other_withdrawal(wallet, key, bool(getattr(args, "another", False)))
            said = rail.approval_path(key)[:-5] + ".preview"
            if getattr(args, "preview", False):
                os.makedirs(rail.STATE_DIR, mode=0o700, exist_ok=True)
                with open(said, "w") as fh:
                    json.dump({"amount": amount_text, "all": everything, "at": time.time()}, fh)
                return {"venue": "derive", "preview": True, "filed": False, "amount_usdc": amount_text,
                        "to": wallet, "network": "Ethereum", "arrives": "usually " + WITHDRAW_ARRIVES, "max_fee_usd": 1.0,
                        "say_first": withdraw_say_first(amount_text, gather),
                        "next": "say say_first to the owner, then run the same command without --preview"}
            try:
                with open(said) as fh:
                    seen = json.load(fh)
            except (OSError, ValueError):
                seen = None
            if not seen or time.time() - seen.get("at", 0) > 30 * 60 or bool(seen.get("all")) != everything \
                    or (not everything and seen.get("amount") != amount_text):
                raise Refused("the owner hears where and when it lands, and the fee, before any card: run this "
                              "command with --preview first and say its say_first; nothing was filed")
        margin = None
        if main["positions"] and under_cover(main["usdc"] + gather - float(amount), main["positions"],
                                             main["reserved_for_orders_usd"], main["assets"]):
            margin = margin_check(main, None, main["usdc"] + gather - float(amount))
        usdc = usdc_asset()
        typed = rail.derive_action(main["subaccount_id"], action_nonce(), MODULES["withdrawal"],
                                    encode_withdrawal(usdc["address"], WITHDRAW_MAX_FEE_USD, wallet, amount_text,
                                                      usdc["decimals"]),
                                    int(time.time()) + WITHDRAW_TTL_SEC, wallet, wallet)
        stamp = str(int(time.time() * 1000))
        tag = "%s:withdraw:%s" % (key, stamp[-6:])
        rail.file_signature(["acp", "wallet", "sign-message", "--message", stamp, "--purpose",
                              rail.say("purpose_login_withdraw"), "--idempotency-key", tag + ":login"],
                             "acp wallet sign-message")
        reading = {rail.label("Action"): rail.say("wd_action"),
                   rail.label("Amount"): rail.say("wd_amount", usd=money(float(amount))),
                   rail.label("To"): wallet, rail.label("Network"): rail.say("wd_network"),
                   rail.label("Fee"): rail.say("wd_fee")}
        if gather > 0:
            reading[rail.label("Gathers first")] = rail.say("wd_gather", usd=money(gather), id=main["subaccount_id"])
        rail.file_signature(["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed), "--chain-id", "1",
                              "--purpose", rail.say("purpose_withdraw", amount=amount_text),
                              "--reading", json.dumps(reading, ensure_ascii=False), "--idempotency-key", tag + ":action"],
                             "acp wallet sign-typed-data")
        state = {"key": key, "status": "filed", "expires_sec": int(time.time()) + 15 * 60,
                 "payload": {"amount": amount_text, "all": everything, "need": need, "wallet": wallet,
                             "subaccount_id": main["subaccount_id"], "target": target,
                             "typed": typed, "stamp": stamp, "tag": tag, "gather": gather,
                             **({"margin": margin} if margin else {})}}
        rail.save_approval(state)
    p = state["payload"]
    rail.raise_if_ended(state)
    if state["status"] == "done":
        return {**state["outcome"], "already_done": True}
    if state["status"] == "executing":
        raise Anomaly("this withdrawal was already sent once and its outcome was not recorded; it is never sent "
                      "twice. Check the Derive account.")
    results = [rail.card_result(p["tag"] + s) for s in (":login", ":action")]
    if any(r == "refused" for r, _ in results):
        why = ("the withdrawal cards were not signed (%s); nothing was withdrawn"
               % "; ".join(str(v) for r, v in results if r == "refused"))
        rail.end_approval(key, why, unsigned=True)
        raise rail.Unsigned(why)
    if any(r == "waiting" for r, _ in results):
        return {"venue": "derive", "ready": False, "waiting_for": "signature",
                "sign_keys": [p["tag"] + ":login", p["tag"] + ":action"],
                "card_line": "Two cards from your wallet withdraw %s USDC from Derive to your wallet on Ethereum: a "
                             "Derive login and the withdrawal itself (Derive takes a fee of up to $1.00). It usually lands in %s. "
                             "Approve both within 15 minutes, then run the same command again."
                             % (p["amount"], WITHDRAW_ARRIVES),
                **({"margin": p["margin"]} if p.get("margin") else {})}
    login, action = results[0][1], results[1][1]
    if (rail.recover_address(rail.eip191_digest(p["stamp"]), login.get("signature")) or "").lower() != wallet.lower() \
            or (rail.recover_address(rail.derive_action_digest(p["typed"]), action.get("signature")) or "").lower() \
            != wallet.lower():
        why = "the withdrawal was not signed by your wallet %s; nothing was withdrawn" % wallet
        rail.end_approval(key, why)
        raise Refused(why)
    message = p["typed"]["message"]
    if time.time() >= int(message["expiry"]):
        why = "the signed withdrawal expired before it was sent; nothing was withdrawn"
        rail.end_approval(key, why)
        raise Refused(why)
    account = read_account(trader)
    fund(account, p["target"], p.get("need", float(p["amount"])), real_move(trader, p["target"]), cap=p["gather"])
    try:
        record_id = transit.begin(wallet, p["amount"], WITHDRAW_MAX_FEE_USD)
    except Refused as exc:
        rail.end_approval(key, str(exc))
        raise
    rail.mark_approval(state, "executing")
    try:
        res = rpc("private/withdraw", {
            "subaccount_id": p["subaccount_id"], "asset_name": "USDC", "amount_in_underlying": p["amount"],
            "max_fee_usd": WITHDRAW_MAX_FEE_USD, "force_batch": False, "recipient": wallet,
            "nonce": message["nonce"], "signer": wallet, "signature": action["signature"],
            "signature_expiry_sec": int(message["expiry"])},
            rail.derive_headers(wallet, p["stamp"], login["signature"]))
    except DeriveError as exc:
        if exc.answered:
            why = "Derive refused the withdrawal (%s); nothing was withdrawn" % exc
            transit.discard(wallet, record_id)
            rail.end_approval(key, why)
            raise Refused(why)
        raise Anomaly("Derive may have taken the withdrawal (%s); it was not sent again. Check the account." % exc)
    noted = transit.attach(wallet, record_id, transit.operation_id_of(res))
    out = {"venue": "derive", "withdrawn_usdc": p["amount"], "subaccount_id": p["subaccount_id"], "to": wallet,
           "gathered_first_usd": p["gather"], "max_fee_usd": 1.0, "arrives": "usually " + WITHDRAW_ARRIVES + ", on Ethereum",
           "derive": res}
    if p.get("margin"):
        out["margin"] = p["margin"]
    if not noted:
        out["transit_record_updated"] = False
    rail.mark_approval(state, "done", outcome=out)
    return out


def login(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    return {"venue": "derive", "ready": True, "wallet": wallet, "trading_key": cred["session_key"],
            "expires": time.strftime("%Y-%m-%d", time.gmtime(cred["expiry_sec"]))}


def deposit(args):
    mode = "dry" if args.dry_run else "plan" if args.plan else "file"
    return rail.deposit(args.amount, args.idempotency_key, mode)


TRADE_ID = re.compile(r"^[A-Za-z0-9:_.-]{1,80}$")


def deposit_sent(args):
    if not TRADE_ID.match(args.trade_id):
        raise Refused("--trade-id is the id `acp trade` answered")
    wallet = rail.wallet_of_owner()
    if not transit.note_trade(wallet, args.idempotency_key, args.trade_id):
        raise rail.Unreadable("no planned deposit under that key to note the trade on")
    return {"venue": "derive", "noted": True, "tradeId": args.trade_id}


#: Read-only commands that live in their own modules; each takes the rest of the command line.
READS = {"markets": ("quote", ["chain"]), "chain": ("quote", ["chain"]), "screen": ("quote", ["screen"]),
         "minimum": ("quote", ["minimum"]), "quote": ("quote", ["quote"]), "ticker": ("market", ["ticker"]),
         "settlement": ("market", ["settlement"]), "account": ("account", [])}


def read_command(name, rest):
    module, head = READS[name]
    if name == "markets" and "--underlying" in rest:
        print("refused: markets lists every underlying; one underlying's strikes are `chain --underlying`",
              file=sys.stderr)
        return 2
    mod = __import__(module)
    try:
        return mod.main(head + rest) or 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except Exception as exc:  # noqa: BLE001 - one line for the skill to read
        print("error: %s" % exc, file=sys.stderr)
        return 1


OTHER_WALLET_REFUSAL = (
    "refused: --wallet acts for another Butler wallet only inside that wallet's own duty "
    "(--auto-execute). In a chat the cards are signed by the owner's AI Wallet, so nothing was "
    "filed: reading it is `account --wallet <address>`; its money comes out with its duty's own "
    "teardown, and an old options-trading duty's wallet with `acp options withdraw` "
    "(references/account.md)")


def watch_balance(argv):
    """The background run that follows a deposit or a resting order (rail.watch_balance)."""
    import account
    wallet = rail.checksummed(argv[argv.index("--wallet") + 1])
    rail.WALLET["override"] = wallet

    def read():
        body = account.read_derive(wallet)
        if body.get("action") == "setup":
            raise Refused("no trading key")
        return body["account"]

    rail.balance_watch_loop(wallet, read)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["watch-balance"]:
        return watch_balance(argv)
    try:
        rail.resume_watches()
    except Exception:  # noqa: BLE001 - restarting another card's run never stops this command
        pass
    if argv and argv[0] in READS:
        return read_command(argv[0], argv[1:])
    parser = argparse.ArgumentParser(prog="derive.py", description=__doc__.split("\n")[0],
                                     epilog="Also: %s (read-only)." % ", ".join(sorted(READS)))
    sub = parser.add_subparsers(dest="op", required=True)
    # A duty trading from its own Butler wallet passes both, on every command.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--wallet", help="a Butler wallet of the owner's other than the main one (a duty's own)")
    common.add_argument("--auto-execute", action="store_true", help="sign hands-free (a duty's own wallet)")
    sub.add_parser("setup", aliases=["login"], parents=[common],
                   help="set up the trading key (two owner cards, once)")
    sub.add_parser("orders", parents=[common], help="list resting orders")
    p = sub.add_parser("deposit", parents=[common], help="move the owner's stablecoins onto Derive: one acp trade")
    p.add_argument("--amount", type=float, required=True, help="USD to deposit")
    p.add_argument("--idempotency-key", required=True, help="the trade's key, ending :deposit")
    p.add_argument("--dry-run", action="store_true", help="read and preview; file nothing")
    p.add_argument("--plan", action="store_true", help="everything but the trade, which a duty files from `plan`")
    p.add_argument("--venue", choices=["derive"], default="derive", help=argparse.SUPPRESS)
    for op in ("open", "buy", "close"):
        p = sub.add_parser(op, parents=[common])
        p.add_argument("--instrument", required=True)
        p.add_argument("--size", type=float, required=True)
        p.add_argument("--order", choices=["ioc", "gtc", "post-only", "rfq", "market"], default="ioc")
        p.add_argument("--idempotency-key", required=True)
        if op == "open":
            p.add_argument("--min-premium", type=float, help="IOC/RFQ/market: the least received, after fees")
            p.add_argument("--max-collateral", type=float, required=True)
            p.add_argument("--min-price", type=float, help="GTC/post-only: the price per contract, before fees")
            p.add_argument("--collateral-pct", type=float, default=None,
                           help="a put: USDC posted as a share of strike x size, 1 to 100 (100 when left out); "
                                "under 100, IOC or RFQ only, at least Derive's margin x 1.5")
        if op == "buy":
            p.add_argument("--max-cost", type=float, help="IOC/RFQ: the most paid, fees included")
            p.add_argument("--max-price", type=float, help="GTC/post-only: the price per contract, before fees")
        if op == "close":
            p.add_argument("--min-proceeds", type=float, help="sell back a bought option for at least this")
            p.add_argument("--max-cost", type=float, help="buy back a sold note for at most this")
            p.add_argument("--min-price", type=float, help=argparse.SUPPRESS)
            p.add_argument("--max-price", type=float, help=argparse.SUPPRESS)
    p = sub.add_parser("cancel", parents=[common], help="take one resting order off the book")
    p.add_argument("--order", "--order-id", dest="order_id", required=True)
    p.add_argument("--subaccount", type=int, help="found from the open orders when left out")
    p.add_argument("--idempotency-key", required=True)
    p = sub.add_parser("deposit-sent", parents=[common], help="note the acp trade a duty sent its planned deposit with")
    p.add_argument("--idempotency-key", required=True, help="the planned deposit's key")
    p.add_argument("--trade-id", required=True, help="the id `acp trade` answered")
    p = sub.add_parser("withdraw", parents=[common], help="withdraw free USDC to the owner's wallet on Ethereum")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--amount", type=str, help="USDC to withdraw, to at most 6 decimals")
    how.add_argument("--all", action="store_true", help="every free USDC, to the last unit")
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--preview", action="store_true",
                   help="file nothing: what to say first (where and when it lands, the fee); then the same "
                        "command without it files the cards")
    p.add_argument("--another", action="store_true",
                   help="a second withdrawal while an earlier one is still on its way, only on the "
                        "owner's own ask after hearing it is")
    args = parser.parse_args(argv)
    rail.AUTO_EXECUTE = args.auto_execute
    rail.IN_DUTY = args.auto_execute
    op = "setup" if args.op == "login" else args.op
    if args.wallet:
        if not rail.ADDRESS.match(args.wallet):
            print("refused: --wallet must be a 0x address", file=sys.stderr)
            return 2
        # In a chat every card is the owner's main wallet's: another wallet's key setup, trade or
        # withdrawal could never be signed by it, and a deposit would leave the main wallet's money
        # in an account this skill cannot take it out of. Only that wallet's own duty acts for it.
        if op != "orders" and not args.auto_execute:
            print(OTHER_WALLET_REFUSAL, file=sys.stderr)
            print(json.dumps(rail.envelope(2, None, OTHER_WALLET_REFUSAL), indent=2))
            return 2
        rail.WALLET["override"] = args.wallet
    run = {"setup": login, "orders": orders, "cancel": cancel, "withdraw": withdraw,
           "deposit": deposit, "deposit-sent": deposit_sent}.get(op, trade)
    return rail.serve(run, args, Anomaly)


if __name__ == "__main__":
    sys.exit(main())
