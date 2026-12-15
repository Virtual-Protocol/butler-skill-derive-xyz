"""The owner's Derive account, read straight from Derive: free USDC, positions, resting orders.

    python3 derive.py account                  the owner's main wallet
    python3 derive.py account --wallet 0x...   another Butler wallet the agent controls (a duty's own)

Derive keeps an account private: it reads under the trading key in Butler's vault. A wallet
Derive has no account for needs no key to say so. One with an account and no key yet answers
`{"available": false, "action": "setup"}` and files nothing: setting the key up is `setup`, on
the owner's yes. One that cannot be read is `{"error"}`, never an empty account.

Every figure is worked out here as Butler's server works it out (optionsAccount.ts), so the
agent never multiplies a per-unit price by a size itself.

Exit 0: JSON on stdout (it may carry `error` or `action: setup`). Exit 1: nothing could be read
(the reason on stderr). Exit 2: refused, nothing read.
"""

import argparse
import decimal
import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import derive  # noqa: E402
import rail  # noqa: E402
from rail import Refused, Unreadable  # noqa: E402

DERIVE_PRIME_MANAGER_ID = 1
ETHEREUM_RPCS = ("https://ethereum-rpc.publicnode.com", "https://eth.llamarpc.com", "https://cloudflare-eth.com")
#: The server's "en-GB" short months, which write September as "Sept".
DAY_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"]
NAME, SITE = "Derive", "https://www.derive.xyz"
NEEDS_SETUP = {"action": "setup"}


def num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def price(value):
    """An absent price is unknown, never zero: a mark of 0 means worthless."""
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def js_round(n, places):
    """Math.round(n * 10^places) / 10^places: halves go up, as the server rounds."""
    scale = 10 ** places
    return math.floor(n * scale + 0.5) / scale


def plain(n):
    """A whole number as JavaScript prints it (2050, not 2050.0)."""
    return int(n) if float(n).is_integer() else n


def cents(n):
    return js_round(n, 2)


def down_to_cent(n):
    return math.floor(n * 100 + 1e-6) / 100


def js_str(n):
    """String(n) for a JavaScript number."""
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return str(n)
    n = float(n)
    if n == int(n) and abs(n) < 1e21:
        return str(int(n))
    text = repr(n)
    if "e" not in text:
        return text
    if 1e-6 <= abs(n) < 1e21:
        return format(decimal.Decimal(text), "f")
    mantissa, exp = text.split("e")
    return "%se%s%s" % (mantissa, "-" if exp.startswith("-") else "+", exp.lstrip("+-").lstrip("0") or "0")


def _locale(n, low, high, grouping=True):
    """toLocaleString("en-US") with low..high fraction digits: ICU rounds the shortest decimal half up."""
    d = decimal.Decimal(repr(float(n))).quantize(decimal.Decimal(1).scaleb(-high), decimal.ROUND_HALF_UP)
    text = format(d, "%s.%df" % ("," if grouping else "", high))
    whole, _, frac = text.partition(".")
    frac = frac.rstrip("0").ljust(low, "0")
    return whole + ("." + frac if frac else "")


def money(n, places=2):
    return "$" + _locale(n, places, places)


def usd(raw):
    """A dollar figure for a line: "?" when the venue sent none, never $0."""
    if raw is None or raw == "":
        return "?"
    n = price(raw)
    return "?" if n is None else "$" + _locale(n, 0, 2)


def dollars(n):
    return money(js_round(n, 0), 0) if n >= 100 else money(n)


def shown(raw):
    return "?" if raw is None or raw == "" else js_str(raw)


def general(n, grouping):
    """toLocaleString with at most 6 significant digits, as the Platforms row writes sizes and strikes."""
    d = decimal.Decimal(repr(float(n)))
    if d == 0:
        return "0"
    d = d.quantize(decimal.Decimal(1).scaleb(d.adjusted() - 5), decimal.ROUND_HALF_UP)
    text = format(d, ",f" if grouping else "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def usd2(n):
    return format(round(n, 2), ",.2f")


def day(expiry_sec):
    t = time.gmtime(expiry_sec)
    return "%d %s %d" % (t.tm_mday, DAY_MONTHS[t.tm_mon - 1], t.tm_year)


def expires_in(expiry_sec, now_ms=None):
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    hours = (expiry_sec * 1000 - now_ms) / 3_600_000
    if hours <= 0:
        return "expired"
    if hours < 48:
        # As the server words it: under an hour reads "in 1 hours".
        whole = math.floor(hours)
        return "in %d hour%s" % (max(1, whole), "" if whole == 1 else "s")
    return "in %d days" % math.floor(hours / 24)


def describe_position(row, parts, now_ms=None):
    """One position row (`instrument_name`, `amount`, `average_price`, `mark_price`) as the owner reads it."""
    size = num(row.get("amount"))
    units = abs(size)
    sold = size < 0
    mark, entry = price(row.get("mark_price")), price(row.get("average_price"))
    value = None if mark is None else cents(mark * units)
    cost = None if entry is None else cents(entry * units)
    pnl = None if value is None or cost is None else cents(cost - value if sold else value - cost)
    when = expires_in(parts["expirySec"], now_ms)
    what = "%s %s of the %s %s expiring %s (%s)" % (
        js_str(units), parts["underlying"], dollars(parts["strike"]), "call" if parts["type"] == "C" else "put",
        day(parts["expirySec"]), when)
    summary = ["%s %s" % ("Sold" if sold else "Bought", what)]
    if cost is not None:
        summary.append("%s %s" % ("received" if sold else "paid", money(cost)))
    if value is not None:
        summary.append("buying it back is about %s at mark" % money(value) if sold else "worth %s at mark" % money(value))
    if pnl is not None:
        summary.append("%s %s" % ("down" if pnl < 0 else "up", money(abs(pnl))))
    return {"instrument": row.get("instrument_name"), "size": size, "sizeUnit": parts["underlying"], "contractSize": 1,
            **parts, "markPerUnitUsd": mark, "entryPricePerUnitUsd": entry, "valueUsd": value, "costUsd": cost,
            "pnlUsd": pnl, "expiresIn": when, "summary": ", ".join(summary)}


def derive_parts(name):
    parsed = derive.parse_option(str(name))
    if not parsed:
        return None
    return {"underlying": parsed["underlying"], "strike": plain(parsed["strike"]), "type": parsed["type"],
            "expirySec": parsed["expiry_sec"]}


def resting_reserve(orders, parse):
    """What resting orders hold back: a put sale strike x unfilled, a call sale that much asset, a buy
    price x unfilled (a reduce-only put buy-back is paid by what it frees; a reduce-only sale locks nothing)."""
    usd_held, calls = 0.0, {}
    for o in orders:
        if o["status"] != "open":
            continue
        left = max(0.0, o["size"] - o["filledSize"])
        parts = parse(o["instrument"])
        if not left > 0 or not parts:
            continue
        if o["side"] == "sell":
            if o["reduceOnly"]:
                continue
            if parts["type"] == "P":
                usd_held += parts["strike"] * left
            else:
                calls[parts["underlying"]] = calls.get(parts["underlying"], 0) + left
        elif not (o["reduceOnly"] and parts["type"] == "P"):
            usd_held += o["limitPricePerUnitUsd"] * left
    return js_round(usd_held, 6), calls


def platform_line(order, parse):
    """The line the order's Platforms row shows (optionsPlatforms.ts `restingOrderRow`), which the
    options-account duty copies word for word."""
    left = max(0.0, order["size"] - order["filledSize"])
    parts = parse(order["instrument"])
    if order["status"] != "open" or not left > 0 or not parts:
        return None
    title = " ".join([
        "Buying" if order["side"] == "buy" else "Selling", general(left, False), parts["underlying"],
        general(parts["strike"], True), "call" if parts["type"] == "C" else "put"])
    held, calls = resting_reserve([order], parse)
    held_back = "$" + usd2(held) if held > 0 else ", ".join("%s %s" % (general(u, False), a) for a, u in calls.items())
    details = [{"label": "Limit", "value": "$%s each" % usd2(order["limitPricePerUnitUsd"])}]
    if order["filledSize"] > 0:
        details.append({"label": "Filled", "value": "%s of %s" % (general(order["filledSize"], False),
                                                                  general(order["size"], False))})
    if held_back:
        details.append({"label": "Held back", "value": held_back})
    return {"title": title, "subtitle": order["instrument"], "valueUsd": round(held, 2) if held > 0 else None,
            "status": "Resting", "details": details}


def resting_order_lines(account):
    orders = account.get("openOrders") or []
    if not orders:
        return []
    return ["resting orders (%s held back until they fill or are cancelled):" % usd(account.get("reservedForOrdersUsd"))] + [
        "  %s: %s %s %s at %s %s, %s filled%s" % (
            o["orderId"], o["side"], js_str(o["size"]), o["instrument"], money(o["limitPricePerUnitUsd"]),
            "or more" if o["side"] == "sell" else "or less", js_str(o["filledSize"]), ", closing" if o["reduceOnly"] else "")
        for o in orders]


DERIVE_STATUSES = {"open": "open", "untriggered": "open", "filled": "filled", "cancelled": "cancelled",
                   "expired": "expired", "rejected": "rejected"}


def derive_order(row, account_id):
    avg = price(row.get("average_price"))
    return {"orderId": str(row.get("order_id") or ""), "instrument": str(row.get("instrument_name") or ""),
            "side": "buy" if row.get("direction") == "buy" else "sell", "size": num(row.get("amount")),
            "filledSize": num(row.get("filled_amount")), "limitPricePerUnitUsd": num(row.get("limit_price")),
            "reduceOnly": row.get("reduce_only") is True,
            # Anything unknown counts as still open, so it stays reserved.
            "status": DERIVE_STATUSES.get(str(row.get("order_status") or ""), "open"),
            "grossUsd": None if avg is None else avg * num(row.get("filled_amount")),
            "feeUsd": price(row.get("order_fee")), "cancelReason": row.get("cancel_reason") or None,
            "accountId": account_id}


def with_lines(orders, parse):
    return [{**o, "platformLine": platform_line(o, parse)} for o in orders]


def eth_call(rpcs, to, data):
    last = None
    for url in rpcs:
        try:
            body = rail.http_json(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                                         "params": [{"to": to, "data": data}, "latest"]})
        except Unreadable as exc:
            last = exc
            continue
        result = body.get("result")
        if isinstance(result, str) and result.startswith("0x"):
            return result
        last = Unreadable("%s: %s" % (url.split("/")[2], (body.get("error") or {}).get("message") or "no result"))
    raise Unreadable("could not read the chain: %s" % last)


def balance_of(rpcs, token, holder):
    return int(eth_call(rpcs, token, "0x70a08231" + holder[2:].lower().rjust(64, "0")), 16)


def token_symbol(rpcs, token):
    raw = bytes.fromhex(eth_call(rpcs, token, "0x95d89b41")[2:])
    if len(raw) >= 64:
        size = int.from_bytes(raw[32:64], "big")
        return raw[64:64 + size].decode(errors="replace")
    return raw.rstrip(b"\x00").decode(errors="replace")


def ethereum_usdc(wallet):
    """The wallet's USDC on Ethereum: the token Derive's manager 1 takes as USDC."""
    for universe in derive.risk_universes():
        for manager in universe.get("managers") or []:
            for c in manager.get("collaterals") or [] if manager.get("manager_id") == DERIVE_PRIME_MANAGER_ID else []:
                erc20 = c.get("erc20") or {}
                if c.get("name") == "USDC" and erc20.get("underlying_erc20"):
                    held = balance_of(ETHEREUM_RPCS, erc20["underlying_erc20"], wallet)
                    return {"usdc": js_str(held / 10 ** int(erc20["decimals"]))}
    raise Unreadable("Derive lists no USDC collateral on manager %d" % DERIVE_PRIME_MANAGER_ID)


def derive_read_cred(wallet):
    """The trading key, which reads the account too, or NEEDS_SETUP: a read never files a card."""
    cred = rail.load_cred(wallet)
    if cred.get("session_key") and cred.get("expiry_sec", 0) > time.time() + 3600:
        return cred
    return NEEDS_SETUP


def margin_figure(sub, field):
    """One of Derive's own margin figures for the subaccount (headroom: collateral less the requirement,
    below 0 when short), or None when it sent none."""
    return price(sub.get(field))


def derive_subaccount_view(sub, now_ms=None, pct=derive.FULL_COVER_PCT):
    positions = []
    for p in sub.get("positions") or []:
        parts = derive_parts(p.get("instrument_name"))
        if parts:
            positions.append(describe_position(p, parts, now_ms))

    def collateral(name):
        for c in sub.get("collaterals") or []:
            if (c.get("asset_name") or c.get("currency") or c.get("asset")) == name:
                return num(c.get("amount"))
        return 0.0

    usdc = collateral("USDC")
    assets = {}
    for p in positions:
        if p["type"] == "C" and p["size"] < 0:
            held = assets.setdefault(p["underlying"], {"held": collateral(p["underlying"]), "lockedForCalls": 0.0})
            held["lockedForCalls"] += -p["size"]
    sid = int(num(sub.get("subaccount_id")))
    orders = [o for o in (derive_order(r, sid) for r in sub.get("open_orders") or [])
              if o["status"] == "open" and derive_parts(o["instrument"])]
    reserve, calls = resting_reserve(orders, derive_parts)
    for asset, units in calls.items():
        held = assets.setdefault(asset, {"held": collateral(asset), "lockedForCalls": 0.0})
        held["lockedForCalls"] += units
    part = pct != derive.FULL_COVER_PCT
    headroom = margin_figure(sub, "initial_margin")
    # Whole cents, rounded down: a transfer between subaccounts moves whole cents, so free is what a
    # withdrawal can gather.
    locked, free = derive.puts_free(usdc, positions, reserve, pct, headroom)
    rid = sub.get("risk_universe_id")
    view = {"exists": True, "subaccountId": sid, "managerId": int(num(sub.get("manager_id"))),
            "riskUniverseId": None if rid is None else int(num(rid)), "usdc": usdc, "lockedForPutsUsd": locked,
            "freeForNewPutsUsd": free, "assets": assets, "positions": positions,
            # Derive's own: collaterals plus positions at mark, a short negative.
            "worthUsd": price(sub.get("subaccount_value")), "reservedForOrdersUsd": reserve,
            "openOrders": with_lines(orders, derive_parts), "initialMarginLeftUsd": headroom,
            "maintenanceMarginLeftUsd": margin_figure(sub, "maintenance_margin")}
    if part:
        liquidating = sub.get("is_under_liquidation")
        view.update(collateralPct=pct,
                    fullCoverUsd=sum(p["strike"] * -p["size"] for p in positions if p["type"] == "P" and p["size"] < 0),
                    marginHeadroomUsd=headroom, maintenanceHeadroomUsd=margin_figure(sub, "maintenance_margin"),
                    underLiquidation=liquidating if isinstance(liquidating, bool) else None)
    return view


def summed(views, key):
    values = [a.get(key) for a in views]
    return None if any(v is None for v in values) else cents(sum(values))


def derive_account_of(views, names, pct=derive.FULL_COVER_PCT):
    assets = {}
    for a in views:
        for asset, h in a["assets"].items():
            total = assets.setdefault(asset, {"held": 0.0, "lockedForCalls": 0.0})
            total["held"] += h["held"]
            total["lockedForCalls"] += h["lockedForCalls"]
    total = lambda f: sum(f(a) for a in views)
    out = {
        "exists": bool(views),
        "subaccountId": next((a["subaccountId"] for a in views if a["managerId"] == DERIVE_PRIME_MANAGER_ID), None),
        "usdc": total(lambda a: a["usdc"]),
        "lockedForPutsUsd": total(lambda a: a["lockedForPutsUsd"]),
        "freeForNewPutsUsd": cents(total(lambda a: a["freeForNewPutsUsd"])),
        "assets": assets,
        "positions": [p for a in views for p in a["positions"]],
        "worthUsd": total(lambda a: a["worthUsd"]) if all(a["worthUsd"] is not None for a in views) else None,
        "reservedForOrdersUsd": cents(total(lambda a: a["reservedForOrdersUsd"])),
        "openOrders": [o for a in views for o in a["openOrders"]],
        "initialMarginLeftUsd": summed(views, "initialMarginLeftUsd"),
        "maintenanceMarginLeftUsd": summed(views, "maintenanceMarginLeftUsd"),
        "accounts": [{**a, "universe": None if a["riskUniverseId"] is None else names.get(a["riskUniverseId"])}
                     for a in views],
    }
    if pct != derive.FULL_COVER_PCT:
        flags = [a.get("underLiquidation") for a in views]
        out.update(collateralPct=pct, fullCoverUsd=total(lambda a: a["fullCoverUsd"]),
                   marginHeadroomUsd=summed(views, "marginHeadroomUsd"),
                   maintenanceHeadroomUsd=summed(views, "maintenanceHeadroomUsd"),
                   underLiquidation=True if any(f is True for f in flags)
                   else None if any(f is None for f in flags) else False)
    return out


def derive_subaccount_ids(wallet, headers=None):
    """Keyless: a wallet Derive does not know yet has no account, and needs no login to say so."""
    if headers:
        try:
            return (derive.rpc("private/get_subaccounts", {"wallet": wallet}, headers) or {}).get("subaccount_ids") or []
        except derive.DeriveError as exc:
            if derive.throttled(exc):
                raise
    try:
        body = derive.rpc("public/get_subaccounts", {"wallet": wallet}) or {}
    except derive.DeriveError as exc:
        if exc.code == derive.NO_ACCOUNT:
            return []
        raise
    return body.get("subaccount_ids") or []


def read_derive(wallet, ids=None, universes=True, pct=derive.FULL_COVER_PCT, headers=None):
    """`headers` log in some other way than the trading key (the wallet's own login)."""
    body = {"wallet": wallet}
    try:
        body["ethereum"] = ethereum_usdc(wallet)
    except Unreadable as exc:
        body["ethereum"] = {"usdc": None, "error": str(exc)}
    names = {int(num(u.get("risk_universe_id"))): str(u.get("name") or u.get("risk_universe_id"))
             for u in (derive.risk_universes() if universes else [])}
    ids = derive_subaccount_ids(wallet) if ids is None else ids
    if not ids:
        body["account"] = derive_account_of([], names, pct)
        return body
    if headers is None:
        cred = derive_read_cred(wallet)
        if cred is NEEDS_SETUP:
            return {**body, **NEEDS_SETUP}
        headers = rail.login_headers(cred)

    def read(sid):
        sub = derive.rpc("private/get_subaccount", {"subaccount_id": sid}, headers) or {}
        # The fallback subaccount Derive also creates (manager 0) trades nothing.
        if not sub or int(num(sub.get("manager_id"))) == 0:
            return None
        if not isinstance(sub.get("open_orders"), list):
            # Resting orders hold collateral back: a read without them is asked for them, never read as none.
            sub = {**sub, "open_orders": (derive.rpc("private/get_open_orders", {"subaccount_id": sid}, headers)
                                          or {}).get("orders") or []}
        return derive_subaccount_view(sub, pct=pct)

    views = [v for v in rail.parallel(*[(lambda s=sid: read(s)) for sid in ids]) if v is not None]
    body["account"] = derive_account_of(views, names, pct)
    return body


def open_orders_margin(sub):
    """What Derive's keyless margin read says resting orders hold back in one subaccount (its rows'
    `open_orders_margin`), as a positive figure: the orders themselves show only to a login."""
    rows = list(sub.get("collaterals") or []) + list(sub.get("positions") or [])
    return round(sum(abs(num(r.get("open_orders_margin"))) for r in rows), 2)


def read_derive_public(wallet, ids=None):
    """The account with no login at all (`public/margin_watch`, one call per subaccount): every
    collateral and position, but no resting order, which Derive shows only to a login. A subaccount
    whose rows say orders hold margin back lists them in `unseenOrders` instead. For a wallet whose
    account this butler holds no key for: one opened before this skill."""
    ids = derive_subaccount_ids(wallet) if ids is None else ids

    def read(sid):
        sub = derive.rpc("public/margin_watch", {"subaccount_id": sid}) or {}
        if not sub:
            return None
        # No manager id in this read: standard margin is the prime manager; which portfolio manager
        # (one per currency) does not matter to a close-out.
        sub = {**sub, "subaccount_id": sid, "open_orders": [],
               "manager_id": DERIVE_PRIME_MANAGER_ID if sub.get("margin_type") == "SM" else 2}
        view = derive_subaccount_view(sub)
        view["unseenOrdersUsd"] = open_orders_margin(sub)
        return view

    views = [v for v in rail.parallel(*[(lambda s=sid: read(s)) for sid in ids]) if v is not None] if ids else []
    body = {"wallet": wallet, "keyless": True, "account": derive_account_of(views, {})}
    try:
        body["ethereum"] = ethereum_usdc(wallet)
    except Unreadable as exc:
        body["ethereum"] = {"usdc": None, "error": str(exc)}
    body["account"]["unseenOrders"] = [{"subaccountId": v["subaccountId"], "reservedUsd": v["unseenOrdersUsd"]}
                                       for v in views if v["unseenOrdersUsd"] > 0]
    return body


def derive_settlements(wallet, since_sec):
    """Every option of the wallet that settled at or after `since_sec`, from Derive's settlement
    history under the trading key, as {instrument, subaccountId, size, price, value, pnl, expirySec}
    (the numbers None when Derive sent none). A key the wallet lacks raises Refused: nothing is read."""
    cred = derive_read_cred(wallet)
    if cred is NEEDS_SETUP:
        raise Refused("this butler has no trading key for the wallet")
    headers = rail.login_headers(cred)
    body = derive.rpc("private/get_option_settlement_history", {"wallet": wallet}, headers) or {}
    out = []
    for row in body.get("settlements") or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("instrument_name") or "")
        parts = derive_parts(name)
        raw = price(row.get("expiry"))
        expiry = (raw / 1000 if raw > 1e11 else raw) if raw else (parts or {}).get("expirySec")
        if not parts or not expiry or expiry < since_sec or not price(row.get("amount")):
            continue
        out.append({"instrument": name, "subaccountId": int(num(row.get("subaccount_id"))),
                    "size": price(row.get("amount")), "price": price(row.get("settlement_price")),
                    "value": price(row.get("settlement_value")), "pnl": price(row.get("option_settlement_pnl")),
                    "expirySec": int(expiry)})
    return out


def liquidated_instruments(auction):
    """The options one of Derive's liquidation auctions took from the subaccount, or None when it names none."""
    names = set()
    for bid in auction.get("bids") or []:
        taken = bid.get("amounts_liquidated") if isinstance(bid, dict) else None
        if isinstance(taken, dict):
            names.update(str(k) for k, v in taken.items() if price(v))
    return sorted(names) or None


def derive_liquidations(wallet, since_sec):
    """Derive's own record of liquidations of the wallet's subaccounts from `since_sec` to now
    (public/get_liquidation_history; Derive serves no private one): {subaccountId, instruments (None when
    the auction names none), at}. Unread raises Unreadable: a close-out is never assumed either way."""
    now_ms, since_ms = int(time.time() * 1000), int(max(since_sec, 0) * 1000)
    out = []
    try:
        for sid in derive.derive_accounts(wallet):
            body = derive.rpc("public/get_liquidation_history",
                              {"subaccount_id": int(sid), "start_timestamp": since_ms, "end_timestamp": now_ms,
                               "page_size": 1000})
            rows = body if isinstance(body, list) else (body or {}).get("auctions") or []
            for auction in rows:
                if not isinstance(auction, dict):
                    continue
                at = price(auction.get("start_timestamp")) or price(auction.get("end_timestamp"))
                out.append({"subaccountId": int(num(auction.get("subaccount_id") or sid)),
                            "instruments": liquidated_instruments(auction),
                            "at": int(at / 1000) if at else None})
    except Unreadable:
        raise
    except Exception as exc:
        raise Unreadable("Derive's liquidation history could not be read (%s)" % exc)
    return out


def derive_lines(body):
    lines = ["wallet %s (Derive)" % shown(body.get("wallet"))]
    a = body.get("account") or {}
    if a.get("exists") is not True:
        lines.append("No Derive account yet: the first deposit creates it.")
    else:
        lines.append("Derive subaccount %s: %s USDC, %s free for new puts (%s locked for open puts)" % (
            shown(a.get("subaccountId")), shown(a.get("usdc")), usd(a.get("freeForNewPutsUsd")),
            usd(a.get("lockedForPutsUsd"))))
        lines += position_lines(a, "positions: none")
        lines += resting_order_lines(a)
    lines.append("USDC on Ethereum: %s" % shown((body.get("ethereum") or {}).get("usdc")))
    if body.get("withdrawalsOnTheWay"):
        lines.append(body["withdrawalsOnTheWay"]["line"])
    return lines


def position_lines(account, none):
    positions = account.get("positions") or []
    return [none if not positions else "positions:"] + [
        "  %s: %s" % (shown(p.get("instrument")), shown(p.get("summary"))) for p in positions]


def withdrawals_on_the_way(wallet):
    """Withdrawals this Butler sent that have not landed on Ethereum yet (transit's ledger), with
    the line to say: Derive's balance can show one a few minutes late, so it is never sent again."""
    import transit
    try:
        records = transit._read()["records"].get(wallet.lower()) or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    items = [{"amountUsd": r.get("amountUsd"), "sentAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["at"])),
              "operationId": r.get("operationId")} for r in records if isinstance(r, dict) and r.get("at") and not r.get("deliveredAt")]
    if not items:
        return None
    said = "; ".join("%s at %s UTC%s" % (usd(i["amountUsd"]), i["sentAt"][11:16],
                                         " (Derive operation %s)" % i["operationId"] if i["operationId"] else "")
                     for i in items)
    return {"items": items,
            "line": "On its way to your wallet on Ethereum, sent from Derive: %s. A withdrawal usually lands in "
                    "5-10 minutes, and Derive's balance can show it a few minutes late: never send it again."
                    % said}


KEYLESS_LINE = ("Read without a login (Butler holds no trading key for this wallet's account): resting "
                "orders are not listed, and `unseenOrders` names a subaccount where orders hold money back.")


def read(wallet, pct=derive.FULL_COVER_PCT, keyless=False):
    """The account, or why it is not here. `pct` reads every sold put at that share of its strike x size
    (part collateral), with Derive's own margin headroom; 100, full cover, adds nothing. `keyless`:
    another Butler wallet's account this butler has no trading key for is read without a login rather
    than not at all."""
    head = {"venue": "derive", "name": NAME, "site": SITE}
    try:
        body = read_derive(wallet, pct=pct)
        if keyless and body.get("action") == "setup":
            body = read_derive_public(wallet)
            return {**head, "available": True, **body, "lines": [KEYLESS_LINE] + derive_lines(body)}
    except (Unreadable, Refused, OSError, ValueError, KeyError, TypeError) as exc:
        why = " ".join(str(exc).split()) or type(exc).__name__
        return {**head, "available": False, "error": why,
                "lines": ["Derive could not be read: %s. This is NOT an empty account." % why]}
    on_the_way = withdrawals_on_the_way(wallet)
    if on_the_way:
        body = {**body, "withdrawalsOnTheWay": on_the_way}
    if body.get("action") == "setup":
        return {**head, "available": False, **body,
                "lines": ["Derive holds an account for this wallet, but Butler has no trading key for it yet: a "
                          "deposit or the first trade sets one up with two one-time cards. Nothing was read."]}
    return {**head, "available": True, **body, "lines": derive_lines(body)}


def compact(body):
    """Each field once: Derive's positions are listed once, each with the `subaccountId` holding it,
    rather than again under every account; `lines` retells the fields, so it stays only on an account
    that was not read, where it is the reason."""
    body = {k: v for k, v in body.items() if not (k == "lines" and body.get("available"))}
    account = body.get("account")
    if isinstance(account, dict) and account.get("accounts"):
        subs = account["accounts"]
        body["account"] = {
            **account,
            "positions": [{**p, "subaccountId": a["subaccountId"]} for a in subs for p in a["positions"]],
            "accounts": [{k: v for k, v in a.items() if k not in ("positions", "openOrders")} for a in subs]}
    return body


def layout(value, indent=0, width=120):
    """JSON a reader can scan: an object or list that fits on a line stays on one, and a list of
    objects (positions, orders) gets one line per item, so no field is dropped and lines stay few."""
    flat = json.dumps(value)
    rows = isinstance(value, list) and any(isinstance(v, dict) for v in value)
    if not isinstance(value, (dict, list)) or not value or (len(flat) <= width and not rows):
        return flat
    pad = " " * (indent + 2)
    if isinstance(value, list):
        items = [json.dumps(v) if rows else layout(v, indent + 2, width) for v in value]
        return "[\n%s\n%s]" % (",\n".join(pad + i for i in items), " " * indent)
    items = ["%s%s: %s" % (pad, json.dumps(k), layout(v, indent + 2, width)) for k, v in value.items()]
    return "{\n%s\n%s}" % (",\n".join(items), " " * indent)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="derive.py account", description=__doc__.split("\n")[0])
    parser.add_argument("--wallet", help="another Butler wallet the agent controls, such as a duty's own")
    parser.add_argument("--full", action="store_true",
                        help="every subaccount's positions and orders under it, and the lines")
    parser.add_argument("--no-login", action="store_true", help=argparse.SUPPRESS)
    # A duty passes it on every command; a read signs nothing.
    parser.add_argument("--auto-execute", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--collateral-pct", type=float, default=None,
                        help="read every sold put at this share of strike x size (part collateral), with "
                             "Derive's margin headroom; 100 (full cover) when left out")
    parser.add_argument("--liquidations-since", type=float, default=None,
                        help="unix seconds: only Derive's own liquidation record of the wallet since then")
    args = parser.parse_args(argv)
    pct = derive.FULL_COVER_PCT
    if args.collateral_pct is not None:
        try:
            pct = derive.quote_helper().checked_pct(args.collateral_pct)
        except ValueError as exc:
            print("refused: %s" % exc, file=sys.stderr)
            return 2
    try:
        if args.wallet:
            if not rail.ADDRESS.match(args.wallet):
                raise Refused("--wallet takes a 0x address")
            wallet = rail.checksummed(args.wallet)
        else:
            wallet = rail.duty_wallet() or rail.wallet_of_owner()
        if args.liquidations_since is not None:
            found = derive_liquidations(wallet, args.liquidations_since)
            print(json.dumps({"venue": "derive", "liquidations": found}))
            return 0
        body = read(wallet, pct, keyless=bool(args.wallet))
        if body.get("available") and not body.get("keyless"):
            rail.note_expiries(wallet, body.get("account"))
    except Refused as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    except Unreadable as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print(json.dumps(body, indent=2) if args.full else layout(compact(body)))
    return 1 if body.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
