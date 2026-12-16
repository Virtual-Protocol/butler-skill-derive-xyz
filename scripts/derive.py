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
command: that wallet's cards are signed hands-free, so run 2 follows run 1 at once. A chat may
name a free Butler wallet (its duty deleted) with `--wallet <label>` for setup, cancel, close and
withdraw: every card is then that wallet's own. One bound to a duty is that duty's alone.

A copy duty (copy trading another duty's Derive trades) runs three commands of its own, only
inside that duty and on its own wallet (references/duty.md § Copy trading):
    python3 derive.py copy-setup --idempotency-key K [--usd N]     trading key and funding (at most $N), resumable
    python3 derive.py copy --action '<json>' --idempotency-key K   one copied action, placed once
    python3 derive.py copy-exit --idempotency-key K                venue.py withdraw --all under K, resumable
Inside any other duty, a filled open, buy or close answers a `copy` report besides.

A withdrawal is signed by the owner's own wallet (the key cannot withdraw): a Derive login
card and the withdraw action card.

Exit 0: done, or waiting for the owner (`waiting_for`), JSON on stdout. Exit 1: a read
failed, nothing done. Exit 2: refused, nothing done; the reason is on stderr. Exit 3: it
traded, but the fill is outside what was approved or its outcome is unknown: stop and
investigate (JSON on stdout when there is a fill, the reason on stderr).
"""

import argparse
import base64
import calendar
import contextlib
import decimal
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import zlib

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


class RateLimited(Unreadable):
    """Derive asked to slow down: nothing is wrong with the account, and the read is tried again shortly."""
    error_code = "rate_limited"
    retry = True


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


class OwnerTrader(Trader):
    """The account as its own wallet reaches it, where no trading key is held and none can be made (a
    teardown's pinned vault): an account opened before this skill, by Butler's old options rail. The login
    and every action are the wallet's own signatures, which its tearing-down duty gives at once."""

    def __init__(self, wallet):
        self.wallet = self.signer = rail.checksummed(wallet)
        self.headers = rail.owner_login(self.wallet)

    def sign_action(self, subaccount, module, data, ttl):
        typed = rail.derive_action(subaccount, action_nonce(), module, data, int(time.time()) + ttl,
                                    self.wallet, self.wallet)
        signature = rail.owner_sign_action(self.wallet, typed)
        return {"nonce": typed["message"]["nonce"], "signer": self.wallet, "signature": signature,
                "signature_expiry_sec": int(typed["message"]["expiry"])}


def trader_of(wallet, cred):
    return OwnerTrader(wallet) if cred.get("owner_signed") else Trader(wallet, cred)


class VerifierReader(Trader):
    """The account as the verifier's read-only key reads it: a key made and held outside the vault, which
    signs only its own login (verifier_key.py) and never an action."""

    def __init__(self, wallet, cred):
        import verifier_key
        key = int(cred["key"], 16)
        self.wallet = rail.checksummed(wallet)
        self.signer = verifier_key.address_of(key)
        stamp = str(int(time.time() * 1000))
        self.headers = rail.derive_headers(self.wallet, stamp, verifier_key.sign_login(key, stamp))

    def sign_action(self, subaccount, module, data, ttl):
        raise Refused("the read-only key signs no action; nothing was sent")


def trade_login(wallet):
    """The trading session key: ready, or the owner's two cards to approve. A copy that is copying
    files no card to renew it (it signs nothing); it uses the key until it lapses."""
    return rail.derive_session_key(wallet, renew=not COPYING)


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
    positions, perps = [], []
    for p in sub.get("positions") or []:
        name = str(p.get("instrument_name"))
        parts = parse_option(name)
        if name.endswith("-PERP"):
            perps.append({"instrument": name, "size": num(p.get("amount")),
                          "entry_price": num(p.get("average_price")) if p.get("average_price") not in (None, "") else None,
                          "unrealized_pnl": None if p.get("unrealized_pnl") in (None, "") else num(p["unrealized_pnl"]),
                          "margin": None if p.get("initial_margin") in (None, "") else abs(num(p["initial_margin"]))})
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
    named = [(str(c.get("asset_name") or c.get("currency") or c.get("asset")), c) for c in sub.get("collaterals") or []]
    return {"exists": True, "subaccount_id": sid, "manager_id": int(num(sub.get("manager_id"))),
            "balances": {n: num(c.get("amount")) for n, c in named},
            "collateral_usd": {n: num(c.get("mark_value")) for n, c in named if n != "USDC"},
            "risk_universe_id": None if rid is None else int(num(rid)), "usdc": usdc,
            "locked_for_puts_usd": locked, "free_usd": free, "assets": assets,
            "positions": positions, "reserved_for_orders_usd": reserve, "open_orders": orders, "perps": perps,
            "other_collateral_usd": sum(num(c.get("mark_value")) for c in sub.get("collaterals") or []
                                        if (c.get("asset_name") or c.get("currency") or c.get("asset")) != "USDC"),
            "margin_headroom_usd": headroom}


def read_account(trader, ids=None, at_once=True):
    """The account; `ids` limits it to those subaccounts (a read-only key bound to some of them).
    `at_once=False` reads them one after another, as a read that must not trip Derive's rate limit does."""
    try:
        if ids is None:
            ids = (trader.private("private/get_subaccounts", {"wallet": trader.wallet}) or {}).get("subaccount_ids") or []
    except DeriveError as exc:
        if exc.code == NO_ACCOUNT:
            ids = []
        else:
            raise
    def read(sid):
        sub = trader.private("private/get_subaccount", {"subaccount_id": sid}) or {}
        if not sub:
            return None
        if int(num(sub.get("manager_id"))) == 0:
            return False  # Derive's fallback subaccount trades nothing: read, with no view
        if not isinstance(sub.get("open_orders"), list):
            # A subaccount read without its orders is asked for them, never read as having none.
            sub = {**sub, "open_orders": (trader.private("private/get_open_orders", {"subaccount_id": sid}) or {})
                   .get("orders") or []}
        return subaccount_view(sub)

    answers = rail.parallel(*[(lambda s=sid: read(s)) for sid in ids]) if at_once else [read(s) for s in ids]
    views = [v for v in answers if v]
    prime = next((v["subaccount_id"] for v in views if v["manager_id"] == PRIME_MANAGER_ID), None)
    account = {"exists": bool(views), "subaccount_id": prime, "accounts": views,
               "read": sum(v is not None for v in answers), "free_usd": round(sum(v["free_usd"] for v in views), 2)}
    note_ready(account)
    return account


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


# --- RFQ, over HTTP -----------------------------------------------------------------------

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

def order_label(key, prefix="bs-"):
    """23 characters, the shape Derive is known to keep; a copy's ("cp-") is matched by the server
    hashing the action's key the same way."""
    return prefix + hashlib.sha256(key.encode()).hexdigest()[:20]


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
    if reports_copy() and filled > 0:
        report = leader_report(sub_id, fill)
        if report:
            out["copy"] = report
    if filled > 0:
        ring_doorbell()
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
    trader = trader_of(wallet, cred)
    if COPYING and getattr(args, "direct", False):
        return direct_trade(trader, args, intent, parts, state)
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


#: How long a copy's planned order may wait before it is sent.
DIRECT_TTL_SEC = 300


def direct_trade(trader, args, intent, parts, state):
    """A copy's own order, sent with no approval card: while a copy is copying the Butler signs
    nothing for it, and the order itself is signed here by the trading key. Planned and kept under
    the key as an approval would be (so it is never sent twice), then sent at once."""
    key = args.idempotency_key
    rail.raise_if_ended(state)
    if state and state["status"] == "done":
        return {**state["outcome"], "already_done": True}
    if state and state["status"] == "executing":
        raise Anomaly("this copied order was already sent once and its outcome was not recorded; it is never "
                      "sent twice. Check `derive.py orders` and the account.")
    if state is None:
        # A copy's order is labelled with its action's key, which Derive reports on its fills (clientRef).
        rows, payload = plan_trade(trader, intent, parts, getattr(args, "label", None) or order_label(key))
        state = {"key": key, "status": "approved", "direct": True, "rows": [[k, str(v)] for k, v in rows],
                 "payload": payload, "expires_sec": int(time.time()) + DIRECT_TTL_SEC}
        rail.save_approval(state)
    try:
        return execute_trade(trader, state)
    except rail.VaultBusy:
        rail.mark_approval(state, "approved")  # never signed, so never sent: the next run sends it
        raise
    except Refused as exc:
        rail.end_approval(key, exc)
        raise


# --- copy trading: the leader's report, and the three commands a copy runs ------------------------

COPY_SCHEMA = 1
COPY_VENUE = "derive-xyz"
COPY_MARKET = "options"
#: How far a copy's price may stray from the leader's fill.
COPY_BAND = 0.05
#: A copied order nobody took goes again this often within one run, priced afresh each time. An open keeps
#: its bound, and stops after COPY_OPEN_RETRY_SEC or at its expiry: the copy runs one action at a time, so a
#: longer wait would hold up the leader's next close.
COPY_RETRY_SEC = 10
COPY_OPEN_RETRY_SEC = 60
#: How far off the mark each try of a close may go: the leader is already out, so it widens, and is never
#: without a bound. COPY_CLOSE_TRIES a run; the server's resends (`action.retry`) carry on down the list.
COPY_CLOSE_WITHIN = (0.10, 0.10, 0.15, 0.25, 0.25, 0.25, 0.40, 0.40)
COPY_CLOSE_TRIES = 4
#: A fill this much worse than Derive's mark, and by more than OFF_MARK_MIN_USD, is off the mark: a
#: leader's open is not copied, and a copy's difference is booked as taken out (the server only reads
#: `copy-watch`'s verdict). Options trade thin, so it is wide.
OFF_MARK_SHARE = 0.25
OFF_MARK_MIN_USD = 1.0
#: What the copy block names as the least a copy deposits: Derive's own minimum deposit.
COPY_MIN_DEPOSIT_USD = rail.MIN_DEPOSIT_USD
#: A copy is ready once this much shows at Derive: an $11 copy arrives a little under $11 after the
#: bridge, and Derive credits anything from its arrival floor up.
COPY_READY_USD = rail.DERIVE_ARRIVAL_FLOOR_USD
#: The least free USDC a copy trades with: Derive's own minimum deposit.
COPY_MIN_TRADE_USD = rail.MIN_DEPOSIT_USD
#: A deposit that was sent and shows nowhere is waited for this long: Derive lists one within minutes of
#: its send, so past this it is not on its way. The longer wait is for when Derive's list cannot be read.
DEPOSIT_UNSEEN_SEC = 900
COPY_CREDIT_WAIT_SEC = 3600
COPY_DEPOSIT_TRIES = 3
#: How long setup waits for the copy's funding to show up in its wallet before calling it too small.
COPY_FUNDING_WAIT_SEC = 3600
#: After an exit empties the account, setup deposits nothing for this long.
COPY_EXIT_HOLD_SEC = 600
#: Below this a withdrawal is not worth Derive's fee of up to $1.
COPY_DUST_USD = 1.0
COPY_RUNS, COPY_RUN_WAIT_SEC = 4, 2
#: How long one copy-setup run follows its deposit, from the bridge until Derive shows the cash, looking
#: every COPY_LANDING_POLL_SEC. The copy program kills a skill command at 600 s, and a read can take its
#: own time on top.
COPY_LANDING_WAIT_SEC = 240
COPY_LANDING_POLL_SEC = 10
#: What copy-setup's `stages` may name, each the time it was first reached.
COPY_STAGES = ("cash", "bridge", "bridged", "sent", "credited", "key", "ready")
COPY_KEY = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")
#: Set by the copy commands: a copy's own trades are never reported as a leader's.
COPYING = False


def reports_copy():
    """A trade reports itself for copying only inside a duty's own run, and never a copy's own."""
    return bool(os.environ.get("BEVO_SERVICE_ID")) and not COPYING


DUTY_SESSION = "agent:main:bevo:duty:"
#: Never a trade's wait: the runtime answers on this container's own socket.
BEVO_COPY_TIMEOUT_SEC = 4
#: A `ready` the runtime could not take is asked again after this long, not on every read.
READY_RETRY_SEC = 600


def leader_duty():
    """A leader's own duty run: a duty session (a chat has none), not a copy duty (the runtime rings
    for a copy itself), not one of this skill's copy commands, and not the platform verifier."""
    return (os.environ.get("BEVO_SESSION_ID", "").startswith(DUTY_SESSION) and not copy_duty()
            and not COPYING and not verifying())


def copy_duty():
    """A copy duty's run: the runtime names a copy's pinned skills in `BEVO_COPY_SKILLS`."""
    return bool(os.environ.get("BEVO_COPY_SKILLS"))


def bevo_copy(kind):
    """`bevo-copy doorbell|ready`: this container's runtime takes it, and forwards a doorbell only for a
    published duty. Its answer, or None on an image without the launcher; never raises."""
    exe = shutil.which("bevo-copy")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, kind], capture_output=True, text=True, timeout=BEVO_COPY_TIMEOUT_SEC)
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def ring_doorbell():
    """After a confirmed fill in a leader's duty: ask for an earlier verifier read. Never blocks the trade."""
    if leader_duty():
        bevo_copy("doorbell")


def note_ready(account):
    """A leader's duty can trade once its trading key reads the account and Derive holds at least its
    minimum free: said once per duty version (publishing waits for it; a code change asks again)."""
    if not leader_duty() or not account.get("exists") or account.get("free_usd", 0) < rail.MIN_DEPOSIT_USD:
        return
    mark = os.path.join(rail.STATE_DIR, "copy-ready-%s-%s.json" % (
        re.sub(r"[^A-Za-z0-9-]", "", os.environ.get("BEVO_SERVICE_ID", "")),
        re.sub(r"[^0-9]", "", os.environ.get("BEVO_DUTY_VERSION", "")) or "0"))
    try:
        with open(mark) as fh:
            seen = json.load(fh)
    except (OSError, ValueError):
        seen = {}
    if seen.get("sent") or time.time() - seen.get("tried_at", 0) < READY_RETRY_SEC:
        return
    answer = bevo_copy("ready")
    if answer is None:
        return  # no launcher on this image: nothing to say it with
    try:
        os.makedirs(rail.STATE_DIR, mode=0o700, exist_ok=True)
        with open(mark, "w") as fh:
            json.dump({"sent": answer.get("sent") is True, "tried_at": time.time()}, fh)
    except OSError:
        pass


def amount_text(n):
    """A size as a key carries it: plain decimals, never an exponent (`1e+06`)."""
    return ("%.9f" % n).rstrip("0").rstrip(".") or "0"


def iso_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def instrument_card(name, parts, inst):
    return {"positionKey": name, "name": name, "underlying": parts["underlying"], "kind": parts["type"],
            "strike": parts["strike"], "expirySec": parts["expiry_sec"],
            "amountStep": num(inst.get("amount_step")), "minAmount": num(inst.get("minimum_amount")),
            "rfqMinAmount": num(inst.get("rfq_min_amount") or inst.get("minimum_amount"))}


def leader_report(sub_id, fill):
    """The doorbell a duty rings on a confirmed fill (`bevo.copy_report`): the runtime then reads the
    venue with copy-watch, whose fill carries this same key. What fills at once fills as a taker, so
    the key is the order's (or the RFQ quote's) alone."""
    ref = str(fill.get("order_id") or "")
    key = "%s:%s:%s" % (COPY_VENUE, sub_id, ref)
    if not fill["filled"] > 0 or not ref or not COPY_KEY.match(key):
        return None
    return {"schema": COPY_SCHEMA, "idempotencyKey": key}


class CopyState:
    """A copy command's progress under its key: a rerun resumes it. Kept beside the withdrawal ledger,
    where a duty's run and its close-out find the same files whatever their HOME."""

    def __init__(self, kind, key):
        self.path = os.path.join(transit._dir(), "copy-%s-%s.json" % (
            kind, hashlib.sha256(key.encode()).hexdigest()[:32]))
        self.key = key
        try:
            with open(self.path) as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        self.data = data if data.get("key") == key else {"key": key}

    def save(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


def copy_wallet():
    """The copy duty's own wallet; refused outside one."""
    wallet = rail.WALLET["override"]
    if not os.environ.get("BEVO_SERVICE_ID") or not wallet:
        raise Refused("copy commands run only inside a copy duty that has its own wallet; nothing was done")
    return wallet


def until_done(command, args):
    """A command of this skill run again while its own wallet's card is being signed, as a duty does."""
    out = None
    for attempt in range(COPY_RUNS):
        if attempt:
            time.sleep(COPY_RUN_WAIT_SEC)
        out = command(args)
        if not (out or {}).get("waiting_for"):
            return out
    return out


def copy_trader():
    return trader_for(copy_wallet())


def trader_for(wallet, login=None):
    """The trading key, set up hands-free when it is not yet: a Trader, or None while it is being set up."""
    for attempt in range(COPY_RUNS):
        if attempt:
            time.sleep(COPY_RUN_WAIT_SEC)
        cred = (login or trade_login)(wallet)
        if not cred.get("waiting_for"):
            return trader_of(wallet, cred)
    return None


#: A key is used for an exit only with this much of its life left (a read refuses one in its last hour).
EXIT_KEY_LEFT_SEC = 2 * 3600


def exit_trader(wallet):
    """The trading key for an exit: the one held while it is valid, with nothing signed to renew it; one set
    up hands-free only when there is none (a copy stopped just as its deposit landed) or it is lapsing,
    since without a key its money could not be taken out."""
    held = rail.load_cred(wallet)
    if held.get("session_key") and held.get("expiry_sec", 0) - time.time() > EXIT_KEY_LEFT_SEC:
        return Trader(wallet, held)
    return trader_for(wallet, rail.derive_session_key)


def floor_to_step(n, step, places=9):
    if not step > 0:
        return round(n, places)
    return round(math.floor(n / step + 1e-9) * step, places)


def equity_usd(account):
    """What the account is worth: its USDC (free and locked) plus each option at Derive's mark, a sold
    one counted against it. An option with no mark counts as nothing."""
    total = 0.0
    for view in account["accounts"] if account["exists"] else []:
        total += view["usdc"]
        for p in view["positions"]:
            total += (p.get("mark_price") or 0.0) * p["size"]
    return round(total, 2)


def setup_of(wallet):
    """The copy's setup progress, found from its wallet: the exit runs under another key."""
    link = CopyState("wallet", wallet.lower()).data.get("setup")
    return CopyState("setup", link).data if link else {}


def forget_setup(wallet):
    """After an exit has emptied the account, the next copy-setup on this wallet starts afresh (a copy
    restarted after a stop deposits again), and the exit no longer reads its old deposit as landing.
    Its deposit count is kept, so no deposit key is reused."""
    link = CopyState("wallet", wallet.lower())
    key = link.data.pop("setup", None)
    if key:
        st = CopyState("setup", key)
        st.data = {"key": key, "deposits": st.data.get("deposits", 0)}
        st.save()
    # The hold is the wallet's: the next setup may run under a new key (copysetup:<duty>:<n>).
    link.data["exited_at"] = time.time()
    link.save()


def credited(sent, equity):
    """Whether the account shows a sent deposit: Derive credits at least 90% of it."""
    return equity >= sent["equity_before"] + sent["amount"] * 0.9


def deposit_listed(wallet, deadline=None):
    """Whether Derive lists a deposit of this wallet's that it has not credited yet; None when that cannot
    be told."""
    got = transit.deposits_in_transit(wallet, deadline=deadline)
    # A credited deposit stays listed, delivered, for 30 minutes: it is no longer on its way.
    return True if any(not i.get("deliveredAt") for i in got["items"]) else None if got["unreadable"] else False


def deposit_landing(s, equity, listed, now):
    """Whether a copy's deposit is still on its way to an account now worth `equity`: Derive lists one
    (`deposit_listed`), or setup's progress says so, its bridge not landed yet, or its send neither
    credited nor listed yet. Setup's own send never counts once it was ready: it waits for every deposit
    first, and an account emptied since is smaller than what was sent."""
    if listed:
        return True
    if s.get("ready"):
        return False
    if s.get("pending"):
        return True
    sent = s.get("sent")
    wait = DEPOSIT_UNSEEN_SEC if listed is False else COPY_CREDIT_WAIT_SEC
    return bool(sent) and not credited(sent, equity) and now - sent["at"] < wait


def landing_clock():
    return time.monotonic()


def landing_sleep(sec):
    time.sleep(sec)


def stage(st, name):
    """Stamps the first time setup reaches `name` (one of COPY_STAGES), and says so on stderr."""
    stages = st.data.setdefault("stages", {})
    if name in stages:
        return
    stages[name] = iso_now()
    st.save()
    print("copy-setup: %s at %s" % (name, stages[name]), file=sys.stderr)


def budget_of(text):
    """`--usd`: a finite amount of zero or more, to the cent down, or None when not given."""
    if text is None:
        return None
    try:
        usd = float(text)
    except ValueError:
        usd = float("nan")
    if not math.isfinite(usd) or usd < 0:
        raise Refused("--usd must be an amount of 0 or more; nothing was done")
    return down_to_cent(usd)


def copy_setup(args):
    """Ready to copy: the trading key set up and the account funded, every step hands-free and resumed by
    the next run under the same key. Once ready it stays ready: the money then sits in positions as much
    as in free USDC.

    With `--usd`, it moves at most that much of the wallet's cash to Derive, the bridge's and Derive's
    fees coming out of it; a budget under the copy minimum is fatal at once. The key
    keeps the budget of its first run: a rerun with another `--usd`, or none, still runs with that one
    (said on stderr), so a key never moves more than it was first allowed.

    Once a deposit is filed, the run goes on every COPY_LANDING_POLL_SEC until its bridge has landed, the
    send to Derive has gone and Derive shows the cash, then sets the key up and answers ready, for at
    most COPY_LANDING_WAIT_SEC. Each pass is a whole rerun under the same key, so it files nothing a
    rerun would not."""
    wallet = copy_wallet()
    key = args.idempotency_key
    budget = budget_of(getattr(args, "usd", None))
    deadline = landing_clock() + COPY_LANDING_WAIT_SEC
    out, landing = setup_once(wallet, key, budget)
    while landing and landing_clock() + COPY_LANDING_POLL_SEC <= deadline:
        landing_sleep(COPY_LANDING_POLL_SEC)
        try:
            out, landing = setup_once(wallet, key, budget)
        except (Refused, Unreadable):
            # The deposit is already on its way: a failed read or login mid-wait is the next run's to retry.
            break
    data = CopyState("setup", key).data
    kept = {"budgetUsd": data["budget"]} if data.get("budget") is not None else {}
    return {**out, **kept, "stages": dict(data.get("stages") or {})}


def setup_once(wallet, key, budget=None):
    """One pass of copy_setup: (its answer, whether a deposit is still on its way)."""
    link = CopyState("wallet", wallet.lower())
    if link.data.get("setup") != key:
        link.data["setup"] = key
        link.save()
    st = CopyState("setup", key)
    s = st.data
    setting_up = {"ready": False, "reason": "setting_up"}
    if s.get("ready"):
        return {"ready": True}, False
    if "budget" not in s:
        s["budget"] = budget
        st.save()
    elif s["budget"] != budget and not s.get("budget_noted"):
        print("copy-setup: %s keeps the budget of its first run, %s" % (
            key, "the whole wallet" if s["budget"] is None else "$%.2f" % s["budget"]), file=sys.stderr)
        s["budget_noted"] = True
        st.save()
    budget = s["budget"]
    if budget is not None and budget < COPY_MIN_DEPOSIT_USD:
        return {"ready": False, "fatal": "below_minimum"}, False
    if time.time() - link.data.get("exited_at", 0) < COPY_EXIT_HOLD_SEC:
        # Just after an exit emptied it: what lands in the wallet now is the withdrawal on its way
        # home, never sent back to Derive by a program restarted in between.
        return setting_up, False
    if not s.get("first_at"):
        s["first_at"] = time.time()
        st.save()
    import account as account_reader
    if account_reader.derive_subaccount_ids(wallet):
        if s.get("sent") and s["sent"].get("account") is False:
            # Derive opens a new wallet's account with its first deposit's credit.
            stage(st, "credited")
        trader = copy_trader()
        if trader is None:
            return setting_up, False
        stage(st, "key")
        account = read_account(trader)
    else:
        # Derive registers a trading key only for a wallet it holds an account for, and a new copy
        # wallet has none until its first deposit lands: that deposit needs no key.
        account = {"exists": False, "accounts": []}
    equity = equity_usd(account)
    now = time.time()
    if s.get("sent") and credited(s["sent"], equity):
        stage(st, "credited")

    def ready():
        s["ready"] = now
        st.save()
        stage(st, "ready")
        return {"ready": True}, False

    def count(dkey, usd):
        """Counts deposit `dkey` against the budget up to `usd`, once however many runs see it."""
        counted = s.setdefault("counted", {})
        more = round(usd - counted.get(dkey, 0.0), 2)
        if more > 0:
            counted[dkey] = round(counted.get(dkey, 0.0) + more, 2)
            s["moved"] = round(s.get("moved", 0.0) + more, 2)

    def deposit(amount, dkey):
        try:
            out = rail.deposit(amount, dkey, "file")
        except rail.MayHaveActed:
            # Never filed again: counted as sent, and waited for like any other.
            out = {"stage": "sent", "amount_usd": amount}
        except Refused as exc:
            # A bridge that landed spent the budget even though the send after it was refused: its cash
            # is still in the wallet, but a retry must not move the budget a second time.
            count(dkey, rail.bridged_usd(dkey))
            s["pending"], s["failures"] = None, s.get("failures", 0) + 1
            s["last_error"] = str(exc)[:200]
            st.save()
            if s["failures"] >= COPY_DEPOSIT_TRIES and not s.get("sent"):
                return {"ready": False, "fatal": "deposit_failed"}, False
            return setting_up, False
        if out.get("stage") == "bridging" or out.get("waiting_on") == "bridge":
            stage(st, "bridge")
        elif "bridge" in s.get("stages", {}):
            stage(st, "bridged")
        count(dkey, rail.bridged_usd(dkey))
        if out.get("stage") not in ("bridging", "waiting"):
            s["pending"] = None
            # The whole amount left the wallet: the send is what reached Ethereum, the bridge's slippage
            # the rest.
            count(dkey, amount)
            s["sent"] = {"amount": float(out.get("amount_usd") or amount), "at": now, "equity_before": equity,
                         "account": account["exists"]}
            stage(st, "sent")
        st.save()
        return setting_up, True

    if s.get("pending"):
        return deposit(s["pending"]["amount"], s["pending"]["key"])
    if deposit_landing(s, equity, s.get("sent") and deposit_listed(wallet), now):
        return setting_up, True
    usdc = rail.wallet_usdc(wallet)
    if usdc is None:
        raise Unreadable("the copy wallet's balances could not be read")
    cash = down_to_cent(sum(usdc.values()))
    if cash + equity >= COPY_MIN_TRADE_USD and not s.get("funded_at"):
        s["funded_at"] = now
        st.save()
    # What the budget still allows: every deposit sent under the key counts in full, its fees inside it,
    # and a landed bridge whose send never followed counts what it bridged.
    amount = cash if budget is None else min(cash, down_to_cent(budget - s.get("moved", 0.0)))
    if amount >= COPY_MIN_TRADE_USD:
        stage(st, "cash")
        n = s.get("deposits", 0)
        s["deposits"] = n + 1
        s["pending"] = {"key": "%s:deposit:%d" % (key, n), "amount": amount}
        st.save()
        return deposit(amount, s["pending"]["key"])
    if budget is not None and s.get("moved", 0.0) < budget - COPY_MIN_DEPOSIT_USD \
            and now - s["first_at"] < COPY_FUNDING_WAIT_SEC:
        # Enough of the budget is left for another deposit, and the rest of the copy's funding may
        # still be on its way to the wallet.
        return setting_up, False
    # Ready only once nothing more can go: cash under Derive's minimum stays in the wallet.
    if equity >= COPY_READY_USD:
        return ready()
    if s.get("sent"):
        # Something went to Derive: never called a lost cause here; the server's own wait decides.
        return setting_up, False
    if not s.get("funded_at") and now - s["first_at"] < COPY_FUNDING_WAIT_SEC:
        # The copy's funding may not have reached its wallet yet.
        return setting_up, False
    return {"ready": False, "fatal": "below_minimum"}, False


def skipped(reason, why=None):
    """`why`, for the copy's log: what the venue or this skill said, where `reason` is one word for many."""
    return {"status": "skipped", "reason": reason, **({"detail": why[:200]} if why else {})}


def action_of(text):
    try:
        action = json.loads(text)
    except (TypeError, ValueError):
        raise Refused("--action is not JSON")
    if not isinstance(action, dict):
        raise Refused("--action must be a JSON object")
    return action


def expired(action):
    at = action.get("expiresAt")
    if not isinstance(at, str):
        return False
    try:
        when = calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return False
    return time.time() > when


def copy_pct(inst_card):
    """The share of full cover a copied sold put posts: the leader's `collateralPct`, up to the whole
    percent (never less than the leader posted), or full cover when the leader posted it all."""
    v = inst_card.get("collateralPct")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 < v < 100:
        return FULL_COVER_PCT
    low = quote_helper().OWN_LIMITS["collateral_pct"][0]
    return int(min(FULL_COVER_PCT, max(low, math.ceil(v - 1e-9))))


def part_notional(account, fraction, wallet, pct, premium=0.0):
    """The most strike x size a copy may sell on part collateral for an action of `fraction`, or 0.
    copy-watch reports a part-collateral open as strike x size x (USDC / every sold put's cover after it)
    out of the USDC after it, and the server holds a copy's own fill to its action's fraction on that
    same reading (with `wallet`, the action's `book.cashUsd`, beside the USDC). So this is the size whose
    own reading comes to `fraction`: f x T x C / (u - f x T), for u the copy's USDC (`premium` added: the
    sale's own, which the reading counts), C its sold puts' cover now and T = u + wallet. A copy that
    followed every open lands on the leader's own share. It is capped so the copy's USDC stays at least
    `pct` of its cover: never thinner than the leader."""
    u = c = 0.0
    for v in account["accounts"] if account.get("exists") else []:
        u += max(0.0, v["usdc"] - (v.get("reserved_for_orders_usd") or 0.0))
        c += sum(p["strike"] * -p["size"] for p in v["positions"] if p.get("type") == "P" and p["size"] < 0)
    cap = u * 100.0 / pct - c
    paid = u + premium
    whole = fraction * (paid + wallet)
    by_share = float("inf") if paid <= whole + 1e-9 else whole * c / (paid - whole)
    return max(0.0, min(by_share, cap))


#: A copy sells on part collateral only when its account then reads under this share of full cover, the
#: sale's premium counted: PART_COVER_BELOW with room, so its own reading is never taken for full cover.
COPY_PART_BELOW = 0.98


def copy_order(action, trader, key, tries=0):
    """The order a copy places for `action` on its try number `tries`: (argv-like Namespace, None) or (None,
    skipped reason). Each try has a key of its own and the action's one label, which names its fills."""
    verb, side = action.get("verb"), action.get("side")
    inst_card = action.get("instrument") if isinstance(action.get("instrument"), dict) else {}
    name = str(inst_card.get("positionKey") or inst_card.get("name") or "").upper()
    parts = parse_option(name)
    if verb not in ("open", "close") or side not in ("long", "short") or not parts:
        return None, "unsupported"
    if verb == "open" and side == "short" and parts["type"] == "C":
        return None, "unsupported"
    size = action.get("size") if isinstance(action.get("size"), dict) else {}
    leader = action.get("leaderFill") if isinstance(action.get("leaderFill"), dict) else {}
    leader_price = num(leader.get("priceUsd") if leader.get("priceUsd") is not None else leader.get("price"))
    if verb == "open" and not leader_price > 0:
        return None, "price_unknown"
    inst, ticker = rail.parallel(lambda: instrument_of(name),
                                 lambda: public("public/get_ticker", {"instrument_name": name}) or {})
    mark, index = num(ticker.get("M")), num(ticker.get("I"))
    if not inst.get("is_active") or not mark > 0:
        return None, "price_unknown"
    step, least = num(inst.get("amount_step")), num(inst.get("minimum_amount"))
    sell = (verb == "open" and side == "short") or (verb == "close" and side == "long")
    import venue
    account = read_account(trader)
    free = account["free_usd"] if account["exists"] else 0.0
    pct = copy_pct(inst_card) if verb == "open" and side == "short" else FULL_COVER_PCT
    ns = argparse.Namespace(instrument=name, order="ioc", direct=True,
                            idempotency_key=key + (":trade:%d" % tries if tries else ":trade"),
                            label=order_label(key, "cp-"), min_premium=None,
                            max_collateral=None, max_cost=None, min_proceeds=None, min_price=None, max_price=None,
                            collateral_pct=None if pct == FULL_COVER_PCT else pct)
    rate = platform_fee_rate()
    if verb == "close":
        fraction = num(size.get("positionFraction"))
        if size.get("basis") not in (None, "position") or not 0 < fraction <= 1:
            return None, "fraction_unknown"
        held = next((p["size"] for v in account["accounts"] for p in v["positions"]
                     if p["instrument"] == name and p["size"] != 0), 0.0)
        if not held or (held < 0) != (side == "short"):
            return None, "nothing_held"
        n = abs(held) if fraction >= 0.999 else floor_to_step(abs(held) * fraction, step)
        if n + 1e-9 < least:
            return None, "below_minimum"
        ceiling = fee_ceiling_usd(inst, index, mark, n)
        # The teardown's fair-close edge, wherever the leader filled, and never under a tick off the mark: a
        # close skipped because a cheap option's bound rounds to no price leaves the copy holding.
        tick = num(inst.get("tick_size"))
        sent = max(0, int(num(action.get("retry")))) * COPY_CLOSE_TRIES + tries
        within = COPY_CLOSE_WITHIN[min(sent, len(COPY_CLOSE_WITHIN) - 1)]
        bound = max(tick, min(venue.fair_edge(n, mark, within), mark - tick)) if sell \
            else max(venue.fair_edge(-n, mark, within), mark + tick)
        ns.op, ns.size = "close", n
        if sell:
            ns.min_proceeds = round(bound * n * (1 - rate) - ceiling, 6)
        else:
            ns.max_cost = round(bound * n * (1 + rate) + ceiling, 6)
    else:
        fraction = num(size.get("cashFraction"))
        if size.get("basis") not in (None, "cash") or not 0 < fraction <= 1:
            return None, "fraction_unknown"
        if any(p["instrument"] == name and p["size"] and (p["size"] < 0) != (side == "short")
               for v in account["accounts"] for p in v["positions"]):
            return None, "opposite_held"  # it would net as a close nobody asked for
        book = action.get("book") if isinstance(action.get("book"), dict) else {}
        fixed = fee_ceiling_usd(inst, index, mark, 0)

        def contracts(cash, price):
            per_unit = parts["strike"] if sell else price * (1 + rate) + fee_ceiling_usd(inst, index, mark, 1) - fixed
            return floor_to_step(max(0.0, cash - (0 if sell else fixed)) / per_unit, step)

        # The share is of the copy's whole cash: Derive's free USDC plus `book.cashUsd`, the server's
        # count of the copy wallet and its other skills' free cash. Only what is at Derive can be
        # spent, fees included.
        wallet = max(0.0, num(book.get("cashUsd")))
        spend = fraction * (wallet + free)
        if pct != FULL_COVER_PCT:
            # The leader posted part collateral. The copy does too only where that leaves its own account
            # clearly under full cover; else it sells at full cover, as any other open (it holds less than
            # the leader did, a late copy for one).
            usdc = sum(max(0.0, v["usdc"] - (v.get("reserved_for_orders_usd") or 0.0)) for v in account["accounts"]) \
                if account["exists"] else 0.0
            dear = max(leader_price, mark) * 1.5 / parts["strike"]  # the premium a sale may bring, per $ of strike
            most = part_notional(account, fraction, wallet, pct)
            notional = part_notional(account, fraction, wallet, pct, premium=most * dear)
            held = sum(p["strike"] * -p["size"] for v in account["accounts"] for p in v["positions"]
                       if p.get("type") == "P" and p["size"] < 0) if account["exists"] else 0.0
            if notional > 0 and usdc + notional * dear < COPY_PART_BELOW * (held + notional):
                spend = free = notional
            else:
                pct = FULL_COVER_PCT
                ns.collateral_pct = None
        # Held to 5% off the leader's price and to the teardown's fair-close edge off Derive's mark,
        # whichever guards the copy more: a leader who crossed a wide spread is still followed, and a
        # cheap option, whose spread is often wider than 5%, still fills. The edge's dollars are for the
        # whole order, so it is taken at the most contracts this could be, the ones the mark would buy.
        lead = leader_price * (1 - COPY_BAND) if sell else leader_price * (1 + COPY_BAND)
        most = contracts(min(spend, free), min(lead, mark))
        edge = venue.fair_edge(most if sell else -most, mark) if most > 0 else mark
        bound = max(lead, edge) if sell else min(lead, edge)
        n = contracts(min(spend, free), bound)
        wanted = contracts(spend, bound)
        if n + 1e-9 < least:
            return None, "venue_cash_short" if wanted + 1e-9 >= least else "below_minimum"
        ceiling = fee_ceiling_usd(inst, index, mark, n)
        if sell:
            ns.op, ns.size = "open", n
            ns.max_collateral = round(posted_usd(parts["strike"], n, pct), 6)
            ns.min_premium = round(bound * n * (1 - rate) - ceiling, 6)
        else:
            ns.op, ns.size = "buy", n
            ns.max_cost = round(bound * n * (1 + rate) + ceiling, 6)
    rfq_least = num(inst_card.get("rfqMinAmount")) or num(inst.get("rfq_min_amount")) or least
    if action.get("mode") == "rfq" and ns.size + 1e-9 >= rfq_least:
        ns.order = "rfq"
    return ns, None


def copy_reason(exc):
    text = str(exc).lower()
    if "only $" in text or "is free" in text or "needs $" in text or "other derive accounts have only" in text:
        return "venue_cash_short"
    if "margin" in text:
        return "margin"  # a part-collateral put Derive would not take on the copy's margin
    if "no longer trading" in text or "lists no" in text:
        return "price_unknown"
    return "not_filled"


def executed(out):
    filled = num(out.get("filled_size"))
    price = num(out.get("avg_price")) or num(out.get("premium_usd")) / filled
    # Not premium_usd, which is to the cent: a sub-cent fill would read as $0.
    amount = max(1e-6, round(price * filled, 6))
    return {"status": "executed", "fill": {"quantity": filled, "amountUsd": amount, "price": round(price, 6),
                                           "venueRef": str(out.get("order_id") or "")}}


def copy(args):
    """One copied action, sized to this copy and filled at most once under its key: an order nobody took
    goes again (COPY_RETRY_SEC), one that may have traded never does. Every answer is kept under the key,
    so a rerun answers the same."""
    global COPYING
    COPYING = True
    copy_wallet()
    key = args.idempotency_key
    st = CopyState("copy", key)
    s = st.data

    def answer(outcome):
        s["outcome"] = outcome
        st.save()
        return outcome

    if s.get("outcome"):
        return s["outcome"]
    try:
        action = action_of(args.action)
    except Refused:
        return answer(skipped("unsupported"))
    started = landing_clock()
    while True:
        tries = s.get("tries", 0)
        if not s.get("trade"):
            if expired(action):
                return answer(skipped("not_filled" if tries else "expired"))
            trader = copy_trader()
            ns, reason = (None, "not_ready") if trader is None else copy_order(action, trader, key, tries)
            if reason:
                return answer(skipped(reason))
            s["trade"], s["expires_at"] = vars(ns), action.get("expiresAt")
            st.save()
        ns = argparse.Namespace(**s["trade"])
        placed = rail.load_approval(ns.idempotency_key)
        if (placed is None or placed.get("status") in ("filed", "approved")) \
                and expired({"expiresAt": s.get("expires_at")}):
            # Saved but never sent: too late to send now. A card filed for it is left unused.
            return answer(skipped("expired"))
        try:
            out = until_done(trade, ns)
        except Anomaly as exc:
            # It may have traded: never sent again. A fill it did record is what the copy holds.
            out = getattr(exc, "out", None) or {}
            return answer(executed(out) if num(out.get("filled_size")) > 0 else skipped("unclear"))
        except rail.VaultBusy as exc:
            raise Unreadable(str(exc))  # no answer is kept: the same key is run again
        except Refused as exc:
            reason, why = copy_reason(exc), str(exc)
            if reason != "not_filled" or not isinstance(exc, NotFilled):
                return answer(skipped(reason, why))
        except (Unreadable, rail.MayHaveActed):
            raise
        except Exception as exc:  # noqa: BLE001 - an answer, never a crash; the next run reads the key again
            raise Unreadable("the copied order's run failed (%s: %s)" % (type(exc).__name__, exc))
        else:
            if (out or {}).get("waiting_for"):
                # Its own wallet never signed: the filed card is left unused, so nothing can trade later.
                return answer(skipped("not_ready"))
            if num(out.get("filled_size")) > 0:
                return answer(executed(out))
            reason, why = "not_filled", "nothing filled"
        # Nothing traded. The next try is saved before it is priced, so a rerun never repeats this one.
        s["trade"], s["tries"] = None, tries + 1
        st.save()
        print("copy: try %d not filled: %s" % (tries + 1, why), file=sys.stderr)
        more = s["tries"] < COPY_CLOSE_TRIES if action.get("verb") == "close" \
            else landing_clock() - started + COPY_RETRY_SEC <= COPY_OPEN_RETRY_SEC
        if not more:
            return answer(skipped(reason, why))
        landing_sleep(COPY_RETRY_SEC)


DUST_TITLE = "Derive balance no larger than its withdrawal fee"


def position_title(size, name):
    import account as fmt
    return "%s %s %s" % ("Bought" if size > 0 else "Sold", fmt.js_str(abs(size)), name)


def account_shape(account):
    """copy-watch's `account`, in the shape every venue answers. As the close-out view counts it, a sold put
    is worth 0 and its buy-back comes out of the free USDC, which is the USDC less resting orders: that adds
    up at any share of collateral posted (full cover, or the part a part-collateral put posts). A sold call
    is worth its asset less the buy-back, and an asset held as collateral is listed as a position of its
    own, so free + positions + orders is the equity. A perp is worth its margin plus its unrealised P&L, never less than 0
    (null when Derive gives no margin), and the margin it holds is taken out of the free USDC, which Derive
    counts it in."""
    import account as fmt
    out = {"freeUsd": 0, "inTransitUsd": 0, "positions": [], "orders": []}
    if not account.get("exists"):
        return out
    free = 0.0
    for view in account["accounts"]:
        free += view["usdc"] - (view.get("reserved_for_orders_usd") or 0.0)
        units, usd = view.get("balances") or {}, view.get("collateral_usd") or {}
        spot = {a: usd[a] / units[a] if units.get(a) else None for a in usd}
        sold_calls = {}
        for p in view["positions"]:
            if not p["size"]:
                continue
            qty, mark = abs(p["size"]), p.get("mark_price")
            if p["size"] < 0 and p["type"] == "C":
                sold_calls[p["underlying"]] = sold_calls.get(p["underlying"], 0.0) + qty
            if mark is None:
                value = None
            elif p["size"] > 0:
                value = mark * qty
            elif p["type"] == "P":
                value, free = 0.0, free - mark * qty
            else:
                value = None if spot.get(p["underlying"]) is None else (spot[p["underlying"]] - mark) * qty
            out["positions"].append({"key": p["instrument"], "title": position_title(p["size"], p["instrument"]),
                                     "valueUsd": None if value is None else round(value, 2), "closable": False})
        for p in view["perps"]:
            if p["size"]:
                pnl, margin = p.get("unrealized_pnl"), p.get("margin")
                if pnl is None or margin is None:
                    value = None
                else:
                    value, free = max(0.0, margin + pnl), free - margin
                out["positions"].append({"key": p["instrument"], "title": position_title(p["size"], p["instrument"]),
                                         "valueUsd": None if value is None else round(value, 2), "closable": False})
        for asset in sorted(usd):
            rest = units.get(asset, 0.0) - sold_calls.get(asset, 0.0)
            if rest <= 1e-9:
                continue
            out["positions"].append({"key": "collateral:%s" % asset,
                                     "title": "%s %s held as collateral" % (fmt.js_str(rest), asset),
                                     "valueUsd": None if spot.get(asset) is None else round(spot[asset] * rest, 2),
                                     "closable": False})
        for o in view["open_orders"]:
            held, _ = resting_reserve([o])
            out["orders"].append({"key": o["order_id"], "title": "%s %s %s at $%s" % (
                o["side"], fmt.js_str(o["size"] - o["filled_size"]), o["instrument"], fmt.usd2(o["limit_price"])),
                "reservedUsd": round(held, 2)})
    free = round(max(0.0, free), 2)
    out["freeUsd"] = free if free > COPY_DUST_USD else 0
    if 0.01 <= free <= COPY_DUST_USD:
        out["held"] = [{"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2)}]
    return out


def first_deposit_moving(wallet, s, listed, at):
    """Whether a stopped copy's first deposit may still be on its way to a Derive that holds no account for
    its wallet yet: one Derive lists (or that cannot be told), or setup's own progress; and, as a bridge to
    Ethereum shows nowhere and setup may have kept its progress elsewhere, USDC in the copy wallet that a
    setup would deposit (until it has sat there DEPOSIT_UNSEEN_SEC), then DEPOSIT_UNSEEN_SEC with nothing
    seen moving. `s` is the exit's state under its key, where the times seen are kept."""
    setup = setup_of(wallet)
    if listed is not False or deposit_landing(setup, 0.0, listed, at):
        return True
    first = s.setdefault("seen_at", at)
    link = CopyState("wallet", wallet.lower()).data
    usdc = rail.wallet_usdc(wallet)
    if usdc is None:
        raise Unreadable("the copy wallet's balances could not be read; nothing was done")
    held_back = at - link.get("exited_at", 0) < COPY_EXIT_HOLD_SEC
    if sum(usdc.values()) >= COPY_MIN_TRADE_USD and not held_back:
        if at - s.setdefault("cash_since", at) < DEPOSIT_UNSEEN_SEC:
            return True
    elif s.pop("cash_since", None) is not None:
        s["moved_at"] = at  # the cash left the wallet, maybe toward Derive
    if setup or link.get("exited_at"):
        return False
    return at - s.get("moved_at", first) < DEPOSIT_UNSEEN_SEC


def copy_exit(args):
    """`copy-exit`: `venue.py withdraw --all` under the stop's key, for a copy program that still runs the
    copy block's old `exit`."""
    import venue
    return {"holdUntil": None, **venue.stop_copy(copy_wallet(), args.idempotency_key, True)}


# --- copy-watch: what the venue says the duty wallet holds and did ---------------

#: Per answer, to stay well inside what the runtime takes (64 KB): events, and bytes of fills and positions.
WATCH_MAX_EVENTS = 60
WATCH_MAX_BYTES = 40000
WATCH_PAGE_SIZE = 500
WATCH_MAX_PAGES = 10
#: The cursor carries all a run needs from the last (the verifier keeps nothing else): v3.<zlib JSON>.
WATCH_CURSOR_MAX = 4096
#: Each read goes this far back past the cursor, for a trade Derive lists a moment late.
WATCH_OVERLAP_MS = 2000
#: A first run looks this far back for the newest trade, which its cursor starts after.
WATCH_FIRST_LOOKBACK_MS = 86400 * 1000
#: A trade this recent may not show in the positions yet: a first run waits for it.
WATCH_QUIET_MS = 15000
#: Positions that do not match the trade history for this long are taken as they are (a
#: settlement, or a move with no trade row), and the history is read from there.
WATCH_REBASE_SEC = 600
#: Derive lists at most this many deposits or withdrawals: a full list may be missing some.
WATCH_FLOW_CAP = 1000
#: Non-USDC rows whose price the cursor keeps; more are reported as unvalued.
WATCH_FROZEN_MAX = 40
#: A cursor's subaccount list is listed again after this, or at once when the balances move: the
#: read-only key reads only the subaccounts that existed at its registration, and
#: `subaccounts.total` must still count a new one.
WATCH_SUBACCOUNTS_SEC = 600
#: Derive's histories can list a deposit or withdrawal after its balance has moved: for this long after
#: the balances last moved, every read reads them again rather than carry the cursor's totals.
WATCH_FLOWS_SETTLE_SEC = 180
FLOW_FIELDS = ("depositedUsd", "withdrawnUsd", "transferredOutUsd")
#: How Derive says slow down: "Retry after N ms" or HTTP 429. Its -32000 is also its code for other errors.
RATE_LIMIT = re.compile(r"Retry after \d+ ms|HTTP 429|rate.?limit|too many requests", re.I)
#: The longest a verifier's read waits for Derive's rate limit, over all its calls.
VERIFY_RATE_SEC = 3
#: Derive's codes for a key it will not take: bad signature, unknown signer or session key, expired.
KEY_REFUSED = (14014, 14023, 14026, 14030)
FAILED_BATCH = re.compile(r"error$", re.I)


def history(trader, method, params, rows_key):
    """Every row of one of Derive's paged histories. More than WATCH_MAX_PAGES pages is a failed
    read, never a silent cut."""
    rows = []
    for page in range(1, WATCH_MAX_PAGES + 1):
        got = trader.private(method, {**params, "page": page, "page_size": WATCH_PAGE_SIZE}) or {}
        if not isinstance(got.get(rows_key), list):
            raise Unreadable("Derive's %s answer has no %s list" % (method, rows_key))
        rows += got[rows_key]
        pages = int(num((got.get("pagination") or {}).get("num_pages")) or 1)
        if page >= pages:
            return rows
    raise Unreadable("Derive's %s has more than %d pages since the cursor" % (method, WATCH_MAX_PAGES))


def spot_price(asset):
    """Derive's price now for a collateral by its name, or None."""
    got = public("public/get_all_currencies", {})
    for c in got if isinstance(got, list) else (got or {}).get("currencies") or []:
        spot = c.get("spot")
        names = [x.get("name") for x in (spot if isinstance(spot, list) else [spot]) if x]
        if asset in {str(n).upper() for n in names + [c.get("currency")]}:
            return num(c.get("spot_price")) or None
    return None


def row_usd(row, frozen):
    """A deposit, withdrawal or transfer row in USD, or None when it cannot be valued. Derive's histories
    carry no price, so a non-USDC row is priced when first read and keeps that price in the cursor: the
    totals must not move with the market."""
    asset, amount = str(row.get("asset") or "").upper(), num(row.get("amount"))
    if asset == "USDC":
        return amount
    ref = hashlib.sha256(str(row.get("operation_id")).encode()).hexdigest()[:12]
    if ref not in frozen:
        price = spot_price(asset) if len(frozen) < WATCH_FROZEN_MAX else None
        if price is None:
            return None
        frozen[ref] = round(amount * price, 6)
    return frozen[ref]


def vault_deposited(trader, wallet):
    """Whether anything went into a vault: another owner's account, whose shares are not valued here."""
    return any(a.get("event_type") == "vault_deposit"
               and str(a.get("status") or "").lower() not in ("cancelled", "rejected", "expired")
               for a in history(trader, "private/get_vault_request_history", {"wallet": wallet}, "actions"))


def watch_flows(trader, wallet, frozen):
    """Everything Derive has credited to and paid out to this wallet, and everything that left its
    accounts for someone else's, read whole every time from the deposit, withdrawal, spot transfer and
    vault histories. (totals, whether something left that could not be valued)."""
    totals = {"depositedUsd": 0.0, "withdrawnUsd": 0.0, "transferredOutUsd": 0.0}
    unvalued = False
    for method, rows_key in (("private/get_deposit_history", "deposits"),
                             ("private/get_withdrawal_history", "withdrawals"),
                             ("private/get_erc20_transfer_history", "transfers")):
        got = trader.private(method, {"wallet": wallet, "start_timestamp": 0}) or {}
        rows = got.get(rows_key)
        if not isinstance(rows, list):
            raise Unreadable("Derive's %s answer has no %s list" % (method, rows_key))
        if len(rows) >= WATCH_FLOW_CAP:
            raise Unreadable("Derive's %s is at its %d-row cap; the total cannot be read whole"
                             % (method, WATCH_FLOW_CAP))
        for e in rows:
            if FAILED_BATCH.search(str(e.get("batch_status") or "")):
                continue
            if rows_key == "deposits":
                # is_fallback: a deposit Derive could not credit
                if str(e.get("asset") or "").upper() == "USDC" and not e.get("is_fallback"):
                    totals["depositedUsd"] += num(e.get("amount"))
                continue
            if rows_key == "withdrawals":
                to = str(e.get("recipient") or wallet)
                field = "withdrawnUsd" if to.lower() == wallet.lower() else "transferredOutUsd"
            elif e.get("is_outgoing") and str(e.get("to_wallet") or "").lower() != wallet.lower():
                field = "transferredOutUsd"  # the sender's row: the gross debit
            else:
                continue
            usd = row_usd(e, frozen)
            if usd is None:
                unvalued = True
            elif field == "withdrawnUsd":
                # What reaches the wallet: Derive takes its fee out of a USDC withdrawal's amount.
                fee = num(e.get("fee")) if str(e.get("asset") or "").upper() == "USDC" else 0.0
                totals[field] += max(0.0, usd - fee)
            else:
                totals[field] += usd
    return totals, unvalued or vault_deposited(trader, wallet)


def left_in_trades(trader, events, rows):
    """What a read's trades sent to someone else, in USD, and whether any of it could not be valued: an
    `extra_fee` beyond the platform's own (it goes to whoever's builder code the order named), and a
    position transferred to another wallet at a price worse than its mark."""
    out, unvalued = 0.0, False
    for e in events:
        if e.get("liquidation"):
            continue  # Derive's auction: a forced close, booked as one, never a transfer to someone
        if not e["transfer"]:
            extra = sum(num(r.get("extra_fee")) for r in e["rows"])
            gross = sum(num(r.get("trade_price")) * num(r.get("trade_amount")) for r in e["rows"])
            over = extra - platform_fee_rate() * gross * FEE_CEILING_SLACK
            out += over if over > 1e-6 else 0.0
            continue
        r = e["rows"][0]
        if r.get("mark_price") in (None, ""):
            unvalued = True
            continue
        short_of_mark = num(r["mark_price"]) - num(r.get("trade_price"))
        lost = (short_of_mark if r.get("direction") == "sell" else -short_of_mark) * num(r.get("trade_amount"))
        if lost > 1e-6 and not between_own_accounts(trader, r, rows):
            out += lost
    return out, unvalued


def between_own_accounts(trader, row, rows):
    """Whether a position transfer's other side is this wallet's too: among the rows read, or else as
    Derive's public history names the wallet on each side of a trade."""
    sid, trade_id = row["subaccount_id"], row["trade_id"]
    if any(r["trade_id"] == trade_id and r["subaccount_id"] != sid for r in rows):
        return True
    got = public("public/get_trade_history", {"trade_id": trade_id}) or {}
    return any(int(num(r.get("subaccount_id"))) != sid and str(r.get("wallet") or "").lower() == trader.wallet.lower()
               for r in got.get("trades") or [])


def watch_instrument(name):
    parts = parse_option(name)
    if not parts:
        return {"positionKey": name}
    try:
        inst = instrument_of(name)
    except (Refused, Unreadable):
        inst = {}  # an expired option Derive no longer lists keeps the block its name gives
    return instrument_card(name, parts, inst)


def filled_before(trader, ctx, sub_id, order_id, until_ts, until_id):
    """What a resting order filled before one of its pieces (each piece is keyed by the order's
    cumulative fill): from the total the cursor carries and the rows read since, or else read whole
    from the order's history, once a run."""
    ref = "%s:%s" % (sub_id, order_id)
    carried = ctx["carried"].get(ref)
    if carried and [until_ts, until_id] > carried[:2]:
        return carried[2] + sum(num(r.get("trade_amount")) for r in ctx["rows"]
                                if r["subaccount_id"] == sub_id and r.get("order_id") == order_id
                                and not r.get("is_transfer")
                                and carried[:2] < [r["timestamp"], r["trade_id"]] < [until_ts, until_id])
    if ref not in ctx["history"]:
        got = history(trader, "private/get_trade_history", {"subaccount_id": sub_id, "order_id": order_id}, "trades")
        ctx["history"][ref] = [[int(num(r.get("timestamp"))), str(r.get("trade_id")), num(r.get("trade_amount"))]
                               for r in got if not r.get("is_transfer")]
    return sum(amount for ts, tid, amount in ctx["history"][ref] if [ts, tid] < [until_ts, until_id])


def encode_cursor(state):
    """The cursor, at most WATCH_CURSOR_MAX characters: what does not fit is left out, each part
    rebuildable from Derive (first what only spares reads: the subaccount list, the balances and the
    flow totals; then the entry prices, resting orders' totals, the positions, the overlap's ids).
    What left for others is never left out."""
    light = ("f", "b", "a", "r", "m", "w")
    for drop in ((), light, light + ("e",), light + ("o", "e"), light + ("o", "p", "e"), light + ("o", "p", "s", "e")):
        body = json.dumps({k: v for k, v in state.items() if k not in drop}, separators=(",", ":"))
        text = "v3." + base64.urlsafe_b64encode(zlib.compress(body.encode(), 9)).decode().rstrip("=")
        if len(text) <= WATCH_CURSOR_MAX:
            return text
    raise Unreadable("the cursor does not fit")


def decode_cursor(text):
    """{t: ms, p: positions then, s: {trade id: ms} returned within the overlap, o: resting orders'
    totals, x: USD the trades sent to others, u: some of it unvalued, v: frozen row prices, e: each
    held option's entry price, for its settlement's P&L, a: the wallet's subaccount ids, r: when they
    were listed (s), b: balance_mark then, m: when the balances last moved (s), f: the flow totals then
    (FLOW_FIELDS), w: some unvalued}.
    An older cursor (v1, v2) carries only its time."""
    if text.startswith("v3."):
        try:
            body = text[3:]
            state = json.loads(zlib.decompress(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))))
        except (ValueError, zlib.error):
            state = None
        if isinstance(state, dict) and isinstance(state.get("t"), int):
            return state
    m = re.match(r"^v[12]:(\d{1,16})(:\d{1,9})?$", text)
    if m:
        return {"t": int(m.group(1))}
    raise Refused("--cursor is not one copy-watch gave")


def market_of(name):
    return COPY_MARKET if parse_option(name) else "perps" if name.endswith("-PERP") else "spot"


def pos_key(sub_id, name):
    return "%s|%s" % (int(sub_id), name)


def positions_now(account):
    return {pos_key(v["subaccount_id"], p["instrument"]): p["size"]
            for v in account["accounts"] for p in v["positions"] + v["perps"] if p["size"]}


def same_positions(walked, now, at):
    """Whether positions walked forward through the history are the ones Derive shows now. An option
    past its expiry that Derive no longer shows has settled, which no trade row records."""
    keys = set(walked) | set(now)
    for k in keys:
        a, b = walked.get(k, 0.0), now.get(k, 0.0)
        if abs(a - b) <= 1e-9:
            continue
        parts = parse_option(k.split("|", 1)[1])
        if b == 0 and parts and parts["expiry_sec"] <= at:
            continue
        return False
    return True


def trade_rows(trader, account, since):
    rows = []
    for view in account["accounts"]:
        for r in history(trader, "private/get_trade_history",
                         {"subaccount_id": view["subaccount_id"], "from_timestamp": since}, "trades"):
            if int(num(r.get("timestamp"))) < since or FAILED_BATCH.search(str(r.get("batch_status") or "")):
                continue
            rows.append(dict(r, subaccount_id=int(num(r.get("subaccount_id") or view["subaccount_id"])),
                             timestamp=int(num(r.get("timestamp"))), trade_id=str(r.get("trade_id"))))
    rows.sort(key=lambda r: (r["timestamp"], r["trade_id"]))
    return rows


def copy_watch(args):
    """Read only: the wallet's account at Derive and its fills since --cursor. It
    signs nothing with the wallet, files no card and writes nothing."""
    save = rail.save_cred

    def refuse(wallet, cred):
        raise Refused("copy-watch writes nothing")

    rail.save_cred = refuse
    try:
        # A verifier's worker is not held while Derive asks for a pause: it answers rate_limited soon.
        with rate_budget(VERIFY_RATE_SEC) if verifying() else contextlib.nullcontext():
            return watch(args)
    except DeriveError as exc:
        if RATE_LIMIT.search(str(exc)):
            raise RateLimited("Derive asked to slow down (%s); read again shortly" % exc)
        if exc.answered and (exc.code in KEY_REFUSED or re.search(r"session key|signature|unauthori|auth", str(exc), re.I)):
            raise rail.NoCredential("Derive refused the key (%s)" % exc)
        raise
    except (Refused, Unreadable, Anomaly, rail.MayHaveActed):
        raise
    except Exception as exc:  # noqa: BLE001 - one line saying so, never a traceback on stdout
        raise Unreadable("copy-watch failed (%s: %s)" % (type(exc).__name__, exc))
    finally:
        rail.save_cred = save


def verifying():
    return os.environ.get("BEVO_VERIFY") == "1"


def verify_credential():
    """The read-only key copy-grant made, as the verifier passes it (BEVO_VERIFY_CREDENTIAL)."""
    try:
        cred = json.loads(os.environ.get("BEVO_VERIFY_CREDENTIAL") or "null")
        key = int(str(cred["key"]), 16)
        expiry = int(cred["expirySec"])
        if not 0 < key < rail.N:
            raise ValueError("key")
    except (ValueError, TypeError, KeyError):
        raise rail.NoCredential("no usable read-only key in BEVO_VERIFY_CREDENTIAL; run copy-grant")
    if expiry <= time.time():
        raise rail.NoCredential("the read-only key has lapsed; run copy-grant")
    return {"key": hex(key), "expiry_sec": expiry, "subaccounts": [int(i) for i in cred.get("subaccounts") or []]}


def derive_accounts(wallet):
    ids = (public("public/get_subaccounts", {"wallet": wallet}) or {}).get("subaccount_ids")
    if not isinstance(ids, list):
        raise Unreadable("Derive's public/get_subaccounts answer has no subaccount_ids list")
    return ids


def watch(args):
    as_of = iso_now()
    not_used = {"schema": 1, "asOf": as_of, "notUsed": True}
    wallet = rail.WALLET["override"]
    cursor = getattr(args, "cursor", None)
    state = {} if cursor is None else decode_cursor(cursor)
    carried = state.get("a") if isinstance(state.get("a"), list) else []
    if verifying():
        if not carried and not derive_accounts(wallet):
            return not_used  # before the key: a wallet with no account needs none yet
        cred = verify_credential()
    elif not os.environ.get("BEVO_SERVICE_ID"):
        raise Refused("copy-watch runs only inside a duty or the verifier; nothing was read")
    elif not wallet:
        return not_used
    else:
        cred = rail.load_cred(wallet)
        if not cred.get("session_key"):
            return not_used  # no trading key was ever set up for this wallet
        if cred.get("expiry_sec", 0) <= time.time():
            raise rail.NoCredential("the trading key for %s has lapsed; nothing was read" % wallet)
    kept = {"x": num(state.get("x")), "u": 1 if state.get("u") else 0, "v": dict(state.get("v") or {})}
    trader = VerifierReader(wallet, cred) if verifying() else Trader(wallet, cred)
    bound = verifying() and cred["subaccounts"]

    def readable(ids):
        """The read-only key reads the subaccounts it is bound to; the trading key lists its own."""
        if not verifying():
            return None
        return sorted(set(ids) & set(bound)) if bound else sorted(ids)

    now_s = int(time.time())
    fresh = not carried or now_s - int(num(state.get("r"))) >= WATCH_SUBACCOUNTS_SEC
    total = derive_accounts(wallet) if fresh else [int(i) for i in carried]
    if not total:
        return not_used  # Derive has no account for this wallet
    account = read_account(trader, readable(total), at_once=False)
    balances = balance_mark(account)
    moved = balances != state.get("b")
    if moved and not fresh:
        # Money moved, which is also how a new subaccount is funded: the list is read again now.
        listed, fresh = derive_accounts(wallet), True
        if listed and verifying() and readable(listed) != readable(total):
            account = read_account(trader, readable(listed), at_once=False)
            balances = balance_mark(account)
        total = listed or total
    moved_at = now_s if moved else int(num(state.get("m")))
    kept.update(a=sorted(int(i) for i in total), r=now_s if fresh else int(num(state.get("r"))), b=balances,
                m=moved_at)
    now_ms = int(time.time() * 1000)
    equity = round(equity_usd(account) + sum(v["other_collateral_usd"] for v in account["accounts"]), 2)
    out = {"schema": 1, "asOf": as_of, "equityUsd": equity, "cashUsd": account["free_usd"],
           "subaccounts": {"total": len(total), "readable": account["read"]},
           "flows": None, "positions": [], "fills": [], "account": account_shape(account)}
    known = state.get("f")
    if fresh or now_s - moved_at < WATCH_FLOWS_SETTLE_SEC \
            or not (isinstance(known, list) and len(known) == len(FLOW_FIELDS)):
        flows, unvalued = watch_flows(trader, wallet, kept["v"])
    else:
        # Nothing moved since the cursor's read: Derive's four histories say what they said then.
        flows, unvalued = {k: num(v) for k, v in zip(FLOW_FIELDS, known)}, bool(state.get("w"))
    kept.update(f=[round(flows[k], 6) for k in FLOW_FIELDS], w=1 if unvalued else 0)
    entries = {}
    for view in account["accounts"]:
        for p in view["positions"] + view["perps"]:
            if not p["size"]:
                continue
            entries[pos_key(view["subaccount_id"], p["instrument"])] = p.get("entry_price")
            out["positions"].append({"positionKey": p["instrument"], "market": market_of(p["instrument"]),
                                     "side": "short" if p["size"] < 0 else "long", "quantity": abs(p["size"]),
                                     "instrument": watch_instrument(p["instrument"])})
    now = positions_now(account)
    budget = WATCH_MAX_BYTES - len(json.dumps(out["positions"])) - len(json.dumps(out["account"]))
    for big in ("positions", "account"):
        if budget <= 0:
            # Too many to send: absent reads as unknown, and the fills still go.
            budget += len(json.dumps(out.pop(big)))
    budget = budget if budget > 0 else WATCH_MAX_BYTES
    if cursor is None:
        out["cursor"] = first_cursor(trader, account, now, now_ms, kept)
    else:
        out["fills"], out["cursor"] = watch_fills(trader, account, cursor, state, now, entries, now_ms, budget, kept)
    flows["transferredOutUsd"] += kept["x"]
    out["flows"] = {k: round(v, 6) for k, v in flows.items()}
    if unvalued or kept["u"]:
        out["flows"]["unvaluedOut"] = True
    return out


def balance_mark(account):
    """A short digest of every balance read: any deposit, withdrawal, transfer or trade moves it."""
    rows = sorted([v["subaccount_id"], a, round(n, 9)] for v in account["accounts"] for a, n in v["balances"].items())
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def carried_cursor(cursor, state, kept):
    """The cursor given back as it was, unless what it carries besides the trades has moved."""
    body = {**{k: v for k, v in state.items() if k not in kept}, **{k: v for k, v in kept.items() if v}}
    return cursor if body == state else encode_cursor(body)


def new_cursor(ts, pos, seen, totals, kept, entries=None):
    """The cursor for `ts`, carrying the positions then, the trades returned within the overlap, the
    running totals of orders still resting, and the entry price of each option still held."""
    held = {k: round(v, 9) for k, v in pos.items() if abs(v) > 1e-12}
    e = {k: round(v, 6) for k, v in (entries or {}).items()
         if k in held and v is not None and parse_option(k.split("|", 1)[1])}
    return encode_cursor({"t": ts, "p": held,
                          "s": {i: t for i, t in seen.items() if t >= ts - WATCH_OVERLAP_MS}, "o": totals,
                          **({"e": e} if e else {}), **{k: v for k, v in kept.items() if v}})


def first_cursor(trader, account, now, now_ms, kept):
    """No cursor: no fills, and a cursor just after the newest trade, with the positions now. What the
    lookback's trades sent to others is counted from the start."""
    rows = trade_rows(trader, account, now_ms - WATCH_FIRST_LOOKBACK_MS)
    if rows and now_ms - rows[-1]["timestamp"] < WATCH_QUIET_MS:
        raise Unreadable("a trade a moment ago may not show in the positions yet; read again next tick")
    ts = rows[-1]["timestamp"] if rows else now_ms - WATCH_FIRST_LOOKBACK_MS
    count_left(trader, group_events(rows), rows, kept)
    return new_cursor(ts, now, {r["trade_id"]: r["timestamp"] for r in rows}, {}, kept, entries_of(account))


def count_left(trader, events, rows, kept):
    usd, unvalued = left_in_trades(trader, events, rows)
    kept["x"] = round(kept["x"] + usd, 6)
    kept["u"] = 1 if unvalued else kept["u"]


def watch_fills(trader, account, cursor, state, now, entries, now_ms, budget, kept):
    """(fills after the cursor, oldest first, within WATCH_MAX_EVENTS and `budget` bytes, cut on a
    timestamp; the next cursor), walked forward from the positions at the cursor. Not the positions
    Derive shows now: exit 1, read again, unless the newest trade is old enough that it never will."""
    since, snap, seen = state["t"], state.get("p"), dict(state.get("s") or {})
    known = {**(state.get("e") or {}), **{k: v for k, v in entries.items() if v is not None}}
    rows = [r for r in trade_rows(trader, account, since - WATCH_OVERLAP_MS)
            if r["trade_id"] not in seen and ("s" in state or r["timestamp"] > since)]
    events = group_events(rows)
    moved = any(e["transfer"] and parse_option(e["name"]) for e in events)
    if snap is not None and (moved or not same_positions(walk(dict(snap), events), now, now_ms / 1000)):
        # Positions moved with no trade to show it, or an option was transferred: a liquidation shows only
        # in Derive's auction history (live, 2026-12-15), read then and only then. Unread, a mismatch below
        # is read again next tick, as before.
        sids = sorted({int(k.split("|", 1)[0]) for k in list(snap) + list(now)} |
                      {int(v["subaccount_id"]) for v in account["accounts"]})
        try:
            auctions = liquidation_events(sids, since - WATCH_OVERLAP_MS, seen)
        except (DeriveError, Unreadable) as exc:
            sys.stderr.write("copy-watch: Derive's liquidation history was not read (%s)\n" % str(exc)[:200])
            auctions = []
        if auctions:
            events = with_liquidations(events, auctions)
    if not events:
        due = settlements(snap or {}, now, now_ms, known)
        if due:
            pos = {k: v for k, v in snap.items() if k not in due}
            return list(due.values()), new_cursor(since, pos, seen, dict(state.get("o") or {}), kept, known)
        return [], carried_cursor(cursor, state, kept)
    start = dict(snap) if snap is not None else walked_back(now, events)
    if snap is not None and not same_positions(walk(start, events), now, now_ms / 1000):
        if now_ms - events[-1]["ts"] < WATCH_REBASE_SEC * 1000:
            raise Unreadable("Derive's positions do not match its trade history yet (a fill not shown in "
                             "the positions, or a trade not listed); read again next tick")
        start = walked_back(now, events)  # a settlement or a move with no trade row: taken as it is
    label(events, start)
    cash_before(events, account["free_usd"])
    usdc_after(events, account)
    ctx = {"carried": dict(state.get("o") or {}), "rows": rows, "history": {}, "totals": {}}
    fills, pos, last_ts, used, size, count = [], dict(start), since, {}, 0, 0
    for e in events:
        if (count >= WATCH_MAX_EVENTS or size >= budget) and e["ts"] != last_ts:
            break
        count += 1
        for r in e["rows"]:
            used[r["trade_id"]] = r["timestamp"]
        if e.get("liquidation"):
            used[e["id"]] = e["ts"]
        held_before = pos.get(e["key"], 0.0)
        pos[e["key"]] = pos.get(e["key"], 0.0) + e["signed"]
        last_ts = e["ts"]
        if e["transfer"] and e.get("forced"):
            fills.append(forced_close(e, held_before, entries))
            size += len(json.dumps(fills[-1]))
        for part in e.get("parts") or []:
            part["cover_after"] = put_cover(pos, e["sid"])
            fills.append(watch_fill(trader, ctx, e, part, entries))
            size += len(json.dumps(fills[-1]))
        if e.get("route") == "ioc":
            ref, last = "%s:%s" % (e["sid"], e["ref"]), e["rows"][-1]
            base = ctx["totals"].get(ref) or ctx["carried"].get(ref)
            if base:
                ctx["totals"][ref] = [last["timestamp"], last["trade_id"], base[2] + abs(e["signed"])]
    count_left(trader, events[:count], rows, kept)
    seen.update(used)
    if count == len(events):
        due = settlements(pos, now, now_ms, known)
        fills += list(due.values())
        pos = {k: v for k, v in pos.items() if k not in due}
    resting = {"%s:%s" % (v["subaccount_id"], o["order_id"]) for v in account["accounts"] for o in v["open_orders"]}
    totals = {ref: v for ref, v in {**ctx["carried"], **ctx["totals"]}.items() if ref in resting}
    return fills, new_cursor(last_ts, pos, seen, totals, kept, known)


def entries_of(account):
    return {pos_key(v["subaccount_id"], p["instrument"]): p.get("entry_price")
            for v in account["accounts"] for p in v["positions"] if p["size"]}


def settlement_price(parts):
    """The price Derive settled an option's expiry at, or None while it has not printed it."""
    got = public("public/get_option_settlement_prices", {"currency": parts["underlying"], "expiry": 0}) or {}
    row = next((r for r in got.get("expiries") or [] if int(num(r.get("utc_expiry_sec"))) == parts["expiry_sec"]), {})
    return num(row.get("price")) or None


def settlements(held, now, now_ms, entries):
    """{position key: its close fill} for each option held past its expiry that Derive no longer shows:
    settled to cash at its settlement value, which no trade row records. One whose settlement price
    Derive has not printed yet waits for a later read."""
    out = {}
    for k, size in sorted(held.items()):
        sid, name = k.split("|", 1)
        parts = parse_option(name)
        if not parts or abs(size) <= 1e-12 or parts["expiry_sec"] > now_ms / 1000 or abs(now.get(k, 0.0)) > 1e-12:
            continue
        price = settlement_price(parts)
        if price is None:
            continue
        value = max(0.0, price - parts["strike"]) if parts["type"] == "C" else max(0.0, parts["strike"] - price)
        qty, side = abs(size), "short" if size < 0 else "long"
        fill = {"price": round(value, 6), "amountUsd": round(value * qty, 6), "feeUsd": 0.0,
                "quantity": round(qty, 9), "venueRef": "settle:%s" % name,
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(parts["expiry_sec"])), "realisedUsd": None}
        entry = entries.get(k)
        if entry is not None:
            fill["realisedUsd"] = round((entry - value) * qty if side == "short" else (value - entry) * qty, 6)
        out[k] = {"idempotencyKey": "%s:%s:settle:%s" % (COPY_VENUE, sid, name), "market": COPY_MARKET,
                  "verb": "close", "side": side, "instrument": watch_instrument(name), "fill": fill,
                  "route": "settlement", "settled": True, "positionFraction": 1.0}
    return out


#: Auctions read for a liquidation reach back this far before the cursor: a bid lands after its auction starts.
LIQUIDATION_WINDOW_MS = 3600 * 1000
#: A trade row for the same change within this long of a bid is the bid itself, never counted twice.
LIQUIDATION_MATCH_MS = 60 * 1000


def liquidation_events(sids, since_ms, seen):
    """Derive's liquidation auctions of these subaccounts as events, each bid's change to one position
    (`public/get_liquidation_history`: a long taken reads negative, a short positive) after `since_ms`
    and not in `seen`: a liquidation shows in no trade history. Positions only, never the cash slice."""
    out = []
    for sid in sids:
        got = public("public/get_liquidation_history", {"subaccount_id": int(sid), "page_size": 1000,
                                                         "start_timestamp": max(0, since_ms - LIQUIDATION_WINDOW_MS)})
        for auction in (got or {}).get("auctions") or []:
            if not isinstance(auction, dict) or int(num(auction.get("subaccount_id") or sid)) != int(sid):
                continue
            for bid in auction.get("bids") or []:
                ts, op = int(num(bid.get("timestamp"))), str(bid.get("operation_id") or "")
                if not op or ts <= since_ms:
                    continue
                for name, amount in sorted((bid.get("amounts_liquidated") or {}).items()):
                    eid = "liq:%s:%s" % (op, name)
                    signed = round(num(amount), 12)
                    if eid in seen or not signed or not (parse_option(name) or name.endswith("-PERP")):
                        continue
                    out.append({"transfer": True, "liquidation": True, "forced": True, "id": eid, "ref": op,
                                "key": pos_key(sid, name), "signed": signed, "rows": [], "ts": ts, "sid": int(sid),
                                "name": name, "market": market_of(name), "multi": False})
    return out


def with_liquidations(events, liquidations):
    """The events with the auctions' in time order, less any transfer row that is a bid's own change."""
    def double(e):
        return e["transfer"] and any(e["key"] == l["key"] and abs(e["signed"] - l["signed"]) < 1e-9
                                     and abs(e["ts"] - l["ts"]) <= LIQUIDATION_MATCH_MS for l in liquidations)
    return sorted([e for e in events if not double(e)] + liquidations, key=lambda e: e["ts"])


def forced_close(e, before, entries):
    """A position a Derive liquidation auction took: a close of what the bid took. Derive prices the bid for
    the whole account, never per position, so the fill names no price."""
    qty = abs(e["signed"])
    fill = {"feeUsd": 0.0, "quantity": round(qty, 9), "venueRef": e["ref"], "realisedUsd": None,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e["ts"] / 1000))}
    out = {"idempotencyKey": "%s:%s:liq:%s:%s" % (COPY_VENUE, int(e["sid"]), e["ref"], e["name"]),
           "market": e["market"], "verb": "close", "side": "short" if before < 0 else "long",
           "instrument": watch_instrument(e["name"]), "fill": fill, "route": "liquidation", "forced": True,
           "positionFraction": max(1e-6, min(1.0, round(qty / abs(before), 6)))}
    if not parse_option(e["name"]):
        out["copyable"] = False
    return out


def group_events(rows):
    """Derive's rows as events in time order, keyed from the row alone (Derive answers "does not exist"
    for an order once it has filled): an RFQ by its quote; an order's taker rows as one fill; each
    piece it filled as a maker (resting) on its own; and position transfers (no trade to copy)."""
    events, by_ref, legs = [], {}, {}
    for r in rows:
        sid, name = r["subaccount_id"], str(r["instrument_name"])
        signed = num(r.get("trade_amount")) * (1 if r.get("direction") == "buy" else -1)
        if r.get("is_transfer"):
            events.append({"transfer": True, "key": pos_key(sid, name), "signed": signed, "rows": [r],
                           "ts": r["timestamp"], "sid": sid, "name": name, "market": market_of(name)})
            continue
        # A block trade may name no order or quote: its fills still need keys of their own.
        ref = str(r.get("quote_id") or r.get("order_id") or r.get("block_trade_id") or r["trade_id"])
        route = "rfq" if r.get("quote_id") else \
            "gtc" if r.get("liquidity_role") == "maker" and r.get("order_id") else "ioc"
        legs.setdefault((sid, ref), set()).add(name)
        gid = (sid, ref, name, route) + ((r["timestamp"],) if route == "gtc" else ())
        if gid in by_ref:
            e = by_ref[gid]
            e["rows"].append(r)
            e["signed"] += signed
            e["ts"] = r["timestamp"]
            continue
        e = {"transfer": False, "key": pos_key(sid, name), "signed": signed, "rows": [r], "ts": r["timestamp"],
             "sid": sid, "ref": ref, "name": name, "route": route, "market": market_of(name),
             "buy": r.get("direction") == "buy"}
        by_ref[gid] = e
        events.append(e)
    for e in events:
        e["signed"] = round(e["signed"], 12)
        e["multi"] = not e["transfer"] and len(legs[(e["sid"], e["ref"])]) > 1
    return events


def walk(start, events):
    pos = dict(start)
    for e in events:
        if e["market"] == "spot":
            continue  # a balance, not a position
        pos[e["key"]] = round(pos.get(e["key"], 0.0) + e["signed"], 12)
    return {k: v for k, v in pos.items() if abs(v) > 1e-12}


def walked_back(now, events):
    pos = dict(now)
    for e in reversed(events):
        if e["market"] == "spot":
            continue
        pos[e["key"]] = round(pos.get(e["key"], 0.0) - e["signed"], 12)
    return {k: v for k, v in pos.items() if abs(v) > 1e-12}


def label(events, start):
    """Each fill as the position before it makes it: an open (or an add), a close, or, through zero, a
    close of the old side and an open of the new one."""
    pos = dict(start)
    for e in events:
        before = pos.get(e["key"], 0.0)
        if e["market"] == "spot":
            before = 0.0 if e["signed"] > 0 else abs(e["signed"])
        else:
            pos[e["key"]] = round(before + e["signed"], 12)
        if e["transfer"]:
            continue
        qty = abs(e["signed"])
        gross = sum(num(r.get("trade_price")) * num(r.get("trade_amount")) for r in e["rows"])
        fee = sum(num(r.get("trade_fee")) for r in e["rows"])
        price = gross / qty if qty else 0.0
        pnl = [r.get("realized_pnl") for r in e["rows"] if r.get("realized_pnl") not in (None, "")]

        def part(verb, side, amount, suffix="", fraction=None):
            share = amount / qty if qty else 0.0
            return {"verb": verb, "side": side, "qty": amount, "gross": price * amount, "fee": fee * share,
                    "suffix": suffix, "fraction": fraction, "pnl": sum(num(v) for v in pnl) if pnl else None}

        opening_side = "long" if e["buy"] else "short"
        if abs(before) <= 1e-12 or (before > 0) == e["buy"]:
            e["parts"] = [part("open", opening_side, qty)]
        elif qty <= abs(before) + 1e-9:
            e["parts"] = [part("close", "short" if before < 0 else "long", qty,
                               fraction=max(1e-6, min(1.0, round(qty / abs(before), 6))))]
        else:
            e["parts"] = [part("close", "short" if before < 0 else "long", abs(before), fraction=1.0),
                          part("open", opening_side, qty - abs(before), suffix=":flip")]
            e["parts"][1]["pnl"] = None


def cash_effect(p, strike_lock):
    if p["verb"] == "close":
        return (strike_lock - p["gross"] - p["fee"]) if p["side"] == "short" else (p["gross"] - p["fee"])
    return (p["gross"] - p["fee"] - strike_lock) if p["side"] == "short" else -(p["gross"] + p["fee"])


def cash_change(e, p):
    if e["market"] == "spot":
        return -(p["gross"] + p["fee"]) if e["buy"] else p["gross"] - p["fee"]
    if e["market"] == "perps":
        return (p["pnl"] or 0.0) - p["fee"]
    option = parse_option(e["name"])
    return cash_effect(p, option["strike"] * p["qty"] if option["type"] == "P" else 0.0)


def usdc_change(e, p):
    """What a fill did to its subaccount's USDC itself, nothing set aside for the cover a sold put locks."""
    return cash_effect(p, 0.0) if parse_option(e["name"]) else cash_change(e, p)


def usdc_after(events, account):
    """Each part's subaccount USDC just after it (`usdc_after`), worked back from the USDC now."""
    usdc = {int(v["subaccount_id"]): v["usdc"] for v in account["accounts"]} if account.get("exists") else {}
    for e in reversed(events):
        if e["transfer"]:
            continue
        sid = int(e["sid"])
        for p in reversed(e["parts"]):
            p["usdc_after"] = usdc.get(sid, 0.0)
            usdc[sid] = usdc.get(sid, 0.0) - usdc_change(e, p)


def put_cover(pos, sid):
    """Full cover of the sold puts a subaccount holds: strike x size."""
    total = 0.0
    for k, size in pos.items():
        owner, name = k.split("|", 1)
        parts = parse_option(name)
        if int(owner) == int(sid) and size < 0 and parts and parts["type"] == "P":
            total += parts["strike"] * -size
    return total


#: Under this share of full cover a sold put counts as posted on part collateral (above it, fees and rounding).
PART_COVER_BELOW = 0.995


def posted_share(part):
    """The share of full cover the subaccount posts once this sold put is open: its USDC then over every
    sold put's strike x size, as Derive's own figures give it (Derive keeps no share per order). None when
    either is unknown; 1 at full cover."""
    usdc, cover = part.get("usdc_after"), part.get("cover_after")
    if usdc is None or not cover or cover <= 0:
        return None
    return max(0.0, min(1.0, usdc / cover))


def cash_before(events, cash_now):
    """Free USDC before each fill, worked back from what is free now."""
    cash = cash_now
    for e in reversed(events):
        if e["transfer"]:
            continue
        for p in reversed(e["parts"]):
            cash -= cash_change(e, p)
            p["cash_before"] = cash


def needs_cash(part, name):
    """An open is sized against cash, except a sold call (backed by the asset)."""
    return bool(parse_option(name)) and part["verb"] == "open" \
        and not (part["side"] == "short" and name.endswith("-C"))


def off_mark(part, fill):
    """(what the fill gave away against the mark in USD, whether that is off the mark), or None
    without a mark. A buy above the mark or a sale below it gives something away."""
    mark, price, qty = fill.get("markPrice"), fill["price"], fill["quantity"]
    if mark is None or not qty or part["side"] not in ("long", "short"):
        return None
    buys = (part["verb"] == "open") == (part["side"] == "long")
    diff = max(0.0, price - mark if buys else mark - price)
    usd = diff * qty
    return usd, usd > OFF_MARK_MIN_USD and (mark <= 0 or diff / mark > OFF_MARK_SHARE)


def watch_fill(trader, ctx, e, part, entries):
    rows, parts = e["rows"], parse_option(e["name"])
    key = "%s:%s:%s" % (COPY_VENUE, e["sid"], e["ref"])
    if e["route"] == "gtc":
        last = rows[-1]
        done = filled_before(trader, ctx, e["sid"], rows[0].get("order_id"), last["timestamp"], last["trade_id"]) \
            + num(last.get("trade_amount"))
        key += ":%s" % amount_text(done)
        ctx["totals"]["%s:%s" % (e["sid"], e["ref"])] = [last["timestamp"], last["trade_id"], done]
    if e["multi"]:
        key += ":" + e["name"]
    key += part["suffix"]
    qty = part["qty"]
    fill = {"price": round(part["gross"] / qty, 6) if qty else 0.0, "amountUsd": round(part["gross"], 6),
            "feeUsd": round(part["fee"], 6), "quantity": round(qty, 9), "venueRef": e["ref"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e["ts"] / 1000)), "realisedUsd": None}
    if all(r.get("mark_price") not in (None, "") for r in rows):
        fill["markPrice"] = round(sum(num(r["mark_price"]) * num(r.get("trade_amount")) for r in rows)
                                  / sum(num(r.get("trade_amount")) for r in rows), 6)
    out = {"idempotencyKey": key, "market": e["market"], "verb": part["verb"], "side": part["side"],
           "instrument": watch_instrument(e["name"]), "fill": fill, "route": e["route"]}
    adverse = off_mark(part, fill)
    if adverse is not None:
        fill["adverseUsd"] = round(adverse[0], 6)
        if adverse[1]:
            out["offMark"] = True
    label_ = next((str(r["label"]) for r in rows if r.get("label")), None)
    if label_:
        out["clientRef"] = label_  # the order's label: a copy's own orders carry their action's key
    if not parts:
        out["copyable"] = False  # perps and spot are reported so no trade goes unseen, never copied
    if part["verb"] == "close":
        out["positionFraction"] = part["fraction"]
        entry = entries.get(e["key"])
        if part["pnl"] is not None:
            fill["realisedUsd"] = round(part["pnl"], 6)
        elif entry:
            fill["realisedUsd"] = round(entry * qty - (part["gross"] + part["fee"]) if part["side"] == "short"
                                        else (part["gross"] - part["fee"]) - entry * qty, 6)
    elif needs_cash(part, e["name"]):
        # The server sizes copies from these and the wallet's own cash, which only it can read. A sold
        # call is backed by the asset, not cash: listed as it is, with neither.
        out["spendUsd"] = round(parts["strike"] * qty if part["side"] == "short" else part["gross"] + part["fee"], 6)
        out["venueCashBeforeUsd"] = round(max(0.0, part["cash_before"]), 6)
        share = posted_share(part) if part["side"] == "short" else None
        if share is not None and share < PART_COVER_BELOW:
            # Part collateral: the subaccount's USDC backs every sold put by `share`, so this put's part of
            # it is strike x size x share, out of all the USDC there after it (the premium counted). The
            # copy sizes on the same measure (`part_notional`) and reads back the same way, so the
            # server's check of a copy's own fill agrees with its action. `instrument.collateralPct`,
            # which the server passes on untouched, tells the copy the leader's share.
            out["spendUsd"] = round(parts["strike"] * qty * share, 6)
            out["venueCashBeforeUsd"] = round(max(0.0, part["usdc_after"]), 6)
            out["instrument"] = {**out["instrument"], "collateralPct": round(share * 100, 2)}
    return out


# --- copy-grant: a read-only key for the verifier ----------------------------------

GRANT_DAYS = 365
#: An old key a new grant replaces is cut to this (Derive has no revoke).
GRANT_RETIRE_SEC = 20 * 60
GRANT_LABEL = "butler-copy-readonly"
GRANT_PURPOSE = {"login": "Derive login, to register a read-only key for copy trading",
                 "key": "Derive: a read-only key for copy trading (it cannot trade, move or withdraw)",
                 "retire": "Derive: end the copy-trading read-only key this one replaces, in 20 minutes"}


def b64_json(value):
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def un_b64_json(text):
    try:
        return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        raise Refused("the pending is not one copy-grant gave")


def grant_action(p, address, expiry):
    """The owner's SET_SESSION_KEY action for `address` with no trading scope, as the probe registered."""
    return rail.derive_action(0, int(p["nonce"]), rail.DERIVE_SET_SESSION_KEY_MODULE,
                              rail.abi_session_key_data(address, expiry, ()), p["action_expiry"], p["wallet"],
                              p["wallet"])


def grant_pending(args):
    """The pending a resumed grant carries: BEVO_VERIFY_PENDING, which no other user can read as they can
    a command line, else --resume. Both given must agree."""
    env = os.environ.get("BEVO_VERIFY_PENDING") or ""
    if env and args.resume and env != args.resume:
        raise Refused("BEVO_VERIFY_PENDING and --resume differ; nothing was done")
    return env or args.resume or ""


def copy_grant(args):
    """A read-only Derive key for the verifier's wallet, made here: the wallet's login signature, then its
    signature of the key's registration (and of retiring the key it replaces), each asked for in turn.

    The verifier keeps nothing between runs, so the key travels in `pending` from step to step: the
    same secret the final credential holds, which the server keeps the same way. It can only read."""
    import verifier_key
    wallet = rail.WALLET["override"]
    pending = grant_pending(args)
    if not pending:
        try:
            old = json.loads(os.environ.get("BEVO_VERIFY_CREDENTIAL") or "null") or {}
            old = verifier_key.address_of(int(str(old["key"]), 16))
        except (ValueError, TypeError, KeyError, AttributeError):
            old = None
        key = verifier_key.new_key()
        p = {"v": 1, "wallet": wallet, "key": hex(key), "expiry": int(time.time()) + GRANT_DAYS * 86400,
             "stamp": str(int(time.time() * 1000)), "step": "login", "old": old}
        return grant_ask(p, "personalMessage", p["stamp"])
    p = un_b64_json(pending)
    if not isinstance(p, dict) or p.get("v") != 1 or str(p.get("wallet", "")).lower() != wallet.lower():
        raise Refused("the pending is not one copy-grant gave for this wallet")
    sig = args.signature or os.environ.get("BEVO_VERIFY_SIGNATURE") or ""
    address = verifier_key.address_of(int(p["key"], 16))
    if p["step"] == "login":
        grant_signed(rail.eip191_digest(p["stamp"]), sig, wallet)
        p.update(login=sig, step="key", **grant_nonce())
        return grant_ask(p, "typedData", grant_action(p, address, p["expiry"]))
    typed = grant_action(p, p["old"] if p["step"] == "retire" else address,
                         p["retire_expiry"] if p["step"] == "retire" else p["expiry"])
    grant_signed(rail.derive_action_digest(typed), sig, wallet)
    message = typed["message"]
    registration = {
        "wallet": wallet, "public_session_key": p["old"] if p["step"] == "retire" else address,
        "expiry_sec": p["retire_expiry"] if p["step"] == "retire" else p["expiry"], "protocol_scopes": [],
        "offchain_scopes": ["account_info"], "label": GRANT_LABEL, "module": rail.DERIVE_SET_SESSION_KEY_MODULE,
        "nonce": message["nonce"], "signer": wallet, "signature": sig,
        "signature_expiry_sec": int(message["expiry"])}
    try:
        res = rail.derive_private("private/set_session_key", registration,
                                  rail.derive_headers(wallet, p["stamp"], p["login"]))
    except Unreadable:
        if derive_accounts(wallet):
            raise
        # No account to register against yet. This reads nothing: once there is an account, copy-watch
        # answers no_credential to it, and the next grant registers a key.
        return {"credential": {"noAccount": True}, "expiresAt": None}
    if p["step"] == "key":
        # The key reads only the subaccounts it was registered with: Derive names them.
        p["subaccounts"] = [int(i) for i in res.get("subaccount_ids") or
                            (public("public/get_subaccounts", {"wallet": wallet}) or {}).get("subaccount_ids") or []]
        if p.get("old") and p["old"].lower() != address.lower():
            p.update(step="retire", retire_expiry=int(time.time()) + GRANT_RETIRE_SEC, **grant_nonce())
            return grant_ask(p, "typedData", grant_action(p, p["old"], p["retire_expiry"]))
    return {"credential": {"key": p["key"], "address": address, "expirySec": p["expiry"],
                           "subaccounts": p["subaccounts"]},
            "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["expiry"]))}


def grant_nonce():
    now = time.time()
    return {"nonce": str(int(now * 1000) * 1_000_000 + secrets.randbelow(1_000_000)), "action_expiry": int(now) + 3600}


def grant_signed(digest, sig, wallet):
    if (rail.recover_address(digest, sig) or "").lower() != wallet.lower():
        raise Refused("the signature is not %s's over what was asked; nothing was registered" % wallet)


def grant_ask(p, kind, payload):
    return {"needsSignature": {"kind": kind, "payload": payload, "purpose": GRANT_PURPOSE[p["step"]]},
            "pending": b64_json(p)}


# --- cancel and orders ------------------------------------------------------------------------

def orders(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    account = read_account(trader_of(wallet, cred))
    rows = [o for a in account["accounts"] for o in a["open_orders"]]
    return {"venue": "derive", "orders": rows,
            "reserved_usd": round(sum(a["reserved_for_orders_usd"] for a in account["accounts"]), 2)}


def cancel(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    trader = trader_of(wallet, cred)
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
    trader = trader_of(wallet, cred)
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
    if cred.get("owner_signed"):
        raise Refused("a trading key cannot be set up here (this Butler's vault is read-only for this wallet); "
                      "nothing was done")
    return {"venue": "derive", "ready": True, "wallet": wallet, "trading_key": cred["session_key"],
            "expires": time.strftime("%Y-%m-%d", time.gmtime(cred["expiry_sec"]))}


def deposit(args):
    mode = "dry" if args.dry_run else "plan" if args.plan else "file"
    return rail.deposit(args.amount, args.idempotency_key, mode)


def home(args):
    return rail.send_home(args.idempotency_key)


TRADE_ID = re.compile(r"^[A-Za-z0-9:_.-]{1,80}$")


def deposit_sent(args):
    if not TRADE_ID.match(args.trade_id):
        raise Refused("--trade-id is the id `acp trade` answered")
    wallet = rail.duty_wallet() or rail.wallet_of_owner()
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
    "refused: that wallet belongs to a duty, and only that duty acts for it; nothing was filed. Delete or "
    "stop that duty: its teardown brings the money home. Reading it is `account --wallet <address>` "
    "(references/account.md)")
#: What a chat may do on a free Butler wallet it names: bring money home, never put more in.
FREE_WALLET_OPS = ("orders", "setup", "cancel", "close", "withdraw")
FREE_WALLET_REFUSAL = ("refused: on a free Butler wallet a chat only closes out (setup, cancel, close, withdraw); "
                       "nothing was filed. Its USDC on Ethereum comes home with `bevo-wallet withdraw --wallet "
                       "<label> --all`")


def chat_wallet(ref):
    """The Butler EVM wallet a chat named by label, id or address; Refused unless exactly one is."""
    answer = rail.wallet_cli(["list", "--fresh"], timeout=60)
    rows = (answer or {}).get("wallets")
    if not isinstance(rows, list):
        raise Unreadable("the Butler wallet list could not be read; nothing was done")
    ref = ref.strip().lower()
    hits = [r for r in rows if isinstance(r, dict) and r.get("chainType") == "ethereum"
            and r.get("status") != "archived" and rail.ADDRESS.match(str(r.get("address") or ""))
            and ref in (str(r.get("label") or "").lower(), str(r.get("walletId") or "").lower(),
                        str(r.get("address") or "").lower())]
    if len(hits) != 1:
        raise Refused("%s Butler EVM wallet is named %s (`bevo-wallet list`); nothing was done"
                      % ("no" if not hits else "more than one", ref))
    return hits[0]


NO_OWN_WALLET = ("this duty has no Butler wallet of its own, so it may only read; nothing was done. A duty "
                 "that trades or moves money is filed with its own wallet")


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
    p = sub.add_parser("home", parents=[common], help="a duty's own wallet's USDC back to the owner's main wallet")
    p.add_argument("--idempotency-key", required=True)
    # A copy's own commands. They run only inside the copy duty, on its
    # own wallet, which is found as for any duty: they take no --wallet.
    p = sub.add_parser("copy-setup", help="a copy duty: trading key and funding, resumable")
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--usd", help="move at most this much of the wallet's cash to Derive, fees included")
    p = sub.add_parser("copy", help="a copy duty: one copied action, sized and placed once")
    p.add_argument("--action", required=True, help="the action, as JSON")
    p.add_argument("--idempotency-key", required=True)
    p = sub.add_parser("copy-exit", help="a copy duty: close everything and withdraw, resumable")
    p.add_argument("--idempotency-key", required=True)
    p = sub.add_parser("copy-watch", help="a duty: what its wallet holds at Derive and its fills, read only")
    p.add_argument("--cursor", help="the cursor the last copy-watch gave")
    p = sub.add_parser("copy-grant", help="the verifier: a read-only key for BEVO_VERIFY_WALLET")
    p.add_argument("--resume", help="the pending the last step gave (BEVO_VERIFY_PENDING is preferred)")
    p.add_argument("--signature", help="the wallet's signature of the payload the last step asked for")
    args = parser.parse_args(argv)
    if verifying() or args.op == "copy-grant":
        return verify_main(args)
    if args.op in COPY_COMMANDS:
        args.wallet, args.auto_execute = None, False
    if not args.wallet:
        # In a duty with its own wallet, that wallet, signing hands-free: the duty's code never
        # names a wallet, which keeps it publishable for copying.
        try:
            own = rail.duty_wallet()
        except Unreadable as exc:
            print("error: %s" % exc, file=sys.stderr)
            print(json.dumps(rail.envelope(1, None, str(exc)), indent=None if args.op in COPY_COMMANDS else 2))
            return 1
        if own:
            args.wallet, args.auto_execute = own, True
        elif os.environ.get("BEVO_SERVICE_ID") and args.op not in ("orders", "copy-watch"):
            # A duty with no wallet of its own only reads: acting as the main wallet would file the
            # owner's cards and move the owner's money.
            print("refused: %s" % NO_OWN_WALLET, file=sys.stderr)
            print(json.dumps(rail.envelope(2, None, NO_OWN_WALLET), indent=None if args.op in COPY_COMMANDS else 2))
            return 2
    rail.AUTO_EXECUTE = args.auto_execute
    rail.IN_DUTY = args.auto_execute
    op = "setup" if args.op == "login" else args.op
    if args.wallet:
        if args.auto_execute and not rail.ADDRESS.match(args.wallet):
            print("refused: --wallet must be a 0x address", file=sys.stderr)
            return 2
        # In a chat a wallet bound to a duty is that duty's alone. A free one (its duty deleted) is
        # closed out from the chat, every card that wallet's own; nothing more is put in.
        if op != "orders" and not args.auto_execute:
            try:
                row = chat_wallet(args.wallet)
            except (Refused, Unreadable) as exc:
                print("refused: %s" % exc, file=sys.stderr)
                print(json.dumps(rail.envelope(2, None, str(exc)), indent=2))
                return 2
            why = OTHER_WALLET_REFUSAL if row.get("boundDutyId") else \
                FREE_WALLET_REFUSAL if op not in FREE_WALLET_OPS else None
            if why:
                print(why, file=sys.stderr)
                print(json.dumps(rail.envelope(2, None, why), indent=2))
                return 2
            args.wallet = row["address"]
            rail.FREE_WALLET["id"] = str(row["walletId"])
        elif not rail.ADDRESS.match(args.wallet):
            print("refused: --wallet must be a 0x address", file=sys.stderr)
            return 2
        rail.WALLET["override"] = rail.checksummed(args.wallet)
    if op in COPY_COMMANDS:
        return rail.serve(COPY_COMMANDS[op], args, Anomaly, one_line=True)
    run = {"setup": login, "orders": orders, "cancel": cancel, "withdraw": withdraw,
           "deposit": deposit, "home": home, "deposit-sent": deposit_sent}.get(op, trade)
    return rail.serve(run, args, Anomaly)


def verify_main(args):
    """The platform verifier (BEVO_VERIFY=1) runs only copy-watch and copy-grant, for
    BEVO_VERIFY_WALLET, with no Butler command, vault or state between runs."""
    wallet = os.environ.get("BEVO_VERIFY_WALLET") or ""
    why = None
    if not verifying():
        why = "copy-grant runs only in the verifier (BEVO_VERIFY=1); nothing was done"
    elif args.op not in ("copy-watch", "copy-grant"):
        why = "the verifier runs only copy-watch and copy-grant; nothing was done"
    elif not rail.ADDRESS.match(wallet):
        why = "BEVO_VERIFY_WALLET must be a 0x address; nothing was done"
    if why:
        print("refused: %s" % why, file=sys.stderr)
        print(json.dumps(rail.envelope(2, None, why)))
        return 2
    rail.WALLET["override"] = rail.checksummed(wallet)
    rail.AUTO_EXECUTE = rail.IN_DUTY = False
    return rail.serve(COPY_COMMANDS[args.op], args, Anomaly, one_line=True)


COPY_COMMANDS = {"copy-setup": copy_setup, "copy": copy, "copy-exit": copy_exit, "copy-watch": copy_watch,
                 "copy-grant": copy_grant}


if __name__ == "__main__":
    sys.exit(main())
