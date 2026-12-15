"""Screen and quote options on Derive, from its public API.

Four sides:

  sell    one option sold short, fully collateralised, for income:
            cash_secured_put   sell a put, hold strike x size in USDC
            covered_call       sell a call, hold size of the underlying
  buy     one call or put bought outright: the most it can lose is what it costs
  close   sell back an option the owner bought, before expiry
  buyback buy back a note the owner sold, before expiry

Read-only. Prices come from Derive's public API, and the Virtuals platform fee
rate is derive.py's. Trading is derive.py's own commands, never this file.

The model never picks an instrument, a strike or a price. It passes an
intent - side, product, underlying, money, tenor, strike rule - and gets back
a quote object with every number already fixed, including the bounds the
trade command takes.

Usage (through derive.py):
    derive.py screen [--tenor monthly] [--collateral 5000]
    derive.py quote --product cash_secured_put --underlying ETH \
        --collateral 5000 [--tenor monthly] [--otm-pct 10 | --delta 0.20]
    derive.py quote --product cash_secured_put --underlying ETH --collateral 5000 \
        --roll daily --otm-pct 10 --max-delta 0.15
    derive.py minimum --underlying ETH --roll monthly
    derive.py quote --side buy --product call --underlying ETH \
        --budget 200 [--tenor monthly] [--otm-pct 5 | --delta 0.30]
    derive.py quote --side buy --product put --underlying ETH --size 1
    derive.py quote --side close --instrument ETH-20261030-2750-C --size 0.5
    derive.py quote --side buyback --instrument ETH-20261030-2300-P --size 2 \
        [--premium-received 61.40]
    derive.py minimum --underlying ETH [--tenor monthly | --expiry 2026-10-30] [--strike 2100]
    derive.py chain --underlying ETH [--tenor monthly | --expiry 2026-10-30] [--type P]
    derive.py chain

A buy or sell quote and chain take --expiry YYYY-MM-DD for the day the owner named,
and a buy or sell quote --strike for the strike they named. A quote or screen reads
the Virtuals platform fee rate itself, and stops if it cannot.
"""

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.derive.xyz/v3"
UA = "butler-derive-xyz/0.1"

V = {"id": "derive", "name": "Derive"}
# The Virtuals platform fee on a Derive order, a share of its premium charged on top
# of Derive's fee as the order's `extra_fee` (Derive calls it a builder fee): derive.py's
# PLATFORM_FEE_RATE, by platform_rate().
PLATFORM = {"rate": 0.0}

# A sell or a buy warns past the first figure and is held back past the second,
# a safeguard the owner may waive in chat. The spread is measured as the share
# of the option's value given away (bid under mark, ask over it), not in vol
# points: at the 75-120% vols of alts and stocks a 5-point gap is a small spread.
# Under SPREAD_MIN_USD given away, the share is left alone: on a cheap option one
# price tick is already a large share of it. See README.md, Measurements.
SPREAD_WARN_SHARE = 0.10
SPREAD_GUARD_SHARE = 0.20
SPREAD_MIN_USD = 1.00
FEE_WARN_SHARE = 0.15
FEE_GUARD_SHARE = 0.30
SAFEGUARDS = ("spread", "fees")
# A close or a buy-back only ever warns, past this many vol points.
MAX_VOL_GAP_PTS = 5.0
MAX_FEE_DRAG = FEE_WARN_SHARE
MIN_PREMIUM_USD = 1.00
QUOTE_TTL_SEC = 60
# --min-premium is set this far under the quoted net, so ordinary movement
# between quote and approval does not fail the fill.
MIN_PREMIUM_SHARE = 0.95
# --max-cost is set this far over the quoted total for a buy or a buy-back, and a buy is
# sized so that ceiling still fits the owner's budget.
MAX_COST_HEADROOM = 1.05
# A sold put's bad case is said as a dollar loss at this fall from spot, so the
# model never has to compute one; 25% sits well past the default 10% OTM strike.
BAD_CASE_FALL = 0.25
#: A sold put's "you pay the difference" example: the price this far under the strike at expiry.
BELOW_STRIKE_FALL = 0.07


# What each ticker is, since neither venue's API says (Paradex tags its stocks,
# indices and commodities alike as "RWA"). Every underlying Derive or Paradex
# listed on 2026-10-26, from Paradex's instrument docs and the Pyth feed each
# one prices from. Never fill a gap by searching the ticker: Pyth's CL is
# Colgate-Palmolive, where Paradex's CL is crude oil. Unknown: name and kind null.
KNOWN = {
    "AAVE": ("Aave", "crypto"), "ADA": ("Cardano", "crypto"),
    "AERO": ("Aerodrome", "crypto"), "AVAX": ("Avalanche", "crypto"),
    "BNB": ("BNB", "crypto"), "BTC": ("Bitcoin", "crypto"),
    "CC": ("Canton", "crypto"), "DIME": ("DIME, Paradex's token", "crypto"),
    "DOGE": ("Dogecoin", "crypto"), "ENA": ("Ethena", "crypto"),
    "ETH": ("Ethereum", "crypto"), "ETHFI": ("ether.fi", "crypto"),
    "GRAM": ("Gram (formerly Toncoin)", "crypto"), "HYPE": ("Hyperliquid", "crypto"),
    "JTO": ("Jito", "crypto"), "JUP": ("Jupiter", "crypto"),
    "KAITO": ("Kaito", "crypto"), "LDO": ("Lido DAO", "crypto"),
    "LINK": ("Chainlink", "crypto"), "LIT": ("Lighter", "crypto"),
    "LTC": ("Litecoin", "crypto"), "MON": ("Monad", "crypto"),
    "MORPHO": ("Morpho", "crypto"), "NEAR": ("NEAR Protocol", "crypto"),
    "ONDO": ("Ondo", "crypto"), "PAXG": ("PAX Gold, a gold-backed token", "crypto"),
    "PENDLE": ("Pendle", "crypto"), "PUMP": ("Pump.fun", "crypto"),
    "PYTH": ("Pyth Network", "crypto"), "SOL": ("Solana", "crypto"),
    "STRK": ("Starknet", "crypto"), "SUI": ("Sui", "crypto"),
    "TAO": ("Bittensor", "crypto"), "TRUMP": ("Official Trump", "crypto"),
    "TRX": ("TRON", "crypto"), "UNI": ("Uniswap", "crypto"),
    "VVV": ("Venice", "crypto"), "WLFI": ("World Liberty Financial", "crypto"),
    "XAUT": ("Tether Gold, a gold-backed token", "crypto"), "XMR": ("Monero", "crypto"),
    "XPL": ("Plasma", "crypto"), "XRP": ("XRP", "crypto"), "ZEC": ("Zcash", "crypto"),
    "kPEPE": ("Pepe, per 1,000 PEPE", "crypto"), "kSHIB": ("Shiba Inu, per 1,000 SHIB", "crypto"),
    "CRCL": ("Circle Internet Group", "stock"), "GOOGL": ("Alphabet, class A", "stock"),
    "INTC": ("Intel", "stock"), "META": ("Meta Platforms", "stock"),
    "MRVL": ("Marvell Technology", "stock"), "MSFT": ("Microsoft", "stock"),
    "MSTR": ("Strategy (MicroStrategy)", "stock"), "MU": ("Micron Technology", "stock"),
    "NVDA": ("NVIDIA", "stock"), "SNDK": ("Sandisk", "stock"),
    "SPCX": ("SpaceX", "stock"), "TSLA": ("Tesla", "stock"),
    "DRAM": ("Roundhill Memory ETF", "etf"), "EWY": ("iShares MSCI South Korea ETF", "etf"),
    "US500": ("US 500, the S&P 500", "index"), "US100": ("US 100, the Nasdaq-100", "index"),
    "CL": ("WTI crude oil", "commodity"), "BZ": ("Brent crude oil", "commodity"),
    "NG": ("Henry Hub natural gas", "commodity"), "XAU": ("Gold", "commodity"),
    "XAG": ("Silver", "commodity"), "XPT": ("Platinum", "commodity"),
    "XCU": ("Copper", "commodity"),
}

TENOR_DAYS = {"weekly": 9, "monthly": 24, "quarterly": 80}
ROLL_PERIODS = {
    "daily": {"target_days": 1, "min_hours": 12, "period_days": 1},
    "weekly": {"target_days": 9, "min_hours": 24, "period_days": 7},
    "monthly": {"target_days": 28, "min_hours": 24, "period_days": 28},
}
STRATEGIES = {
    "conservative": {"tenor": "weekly", "min_below_pct": 10, "max_delta": 0.10,
                     "min_apr_pct": 8, "max_loss_share": 0.10},
    "aggressive": {"tenor": "weekly", "min_below_pct": 4, "max_delta": 0.30,
                   "min_apr_pct": 15, "max_loss_share": 0.20},
}
OWN_LIMITS = {
    "min_below_pct": (1, 25, "the strike is 1% to 25% below the price: closer is a put at the money; "
                             "further, Derive often lists no put that far down"),
    "max_delta": (0.05, 0.45, "the delta cap is 0.05 to 0.45: lower, Derive often lists no put "
                              "that fits; higher is a put at or in the money"),
    "min_apr_pct": (1, 100, "the yearly floor is 1% to 100%: lower sells a put that pays next to nothing "
                            "after fees; higher, a put rarely pays it"),
    "collateral_pct": (1, 100, "the collateral is 1% to 100% of the strike times the size: 100 is full cover; "
                               "under it, Derive's own margin floor applies too"),
}
#: Part collateral (a put posted with under its full strike x size) must hold at least Derive's
#: initial margin for it times this, read from Derive's own margin engine (public/get_margin).
MARGIN_BUFFER = 1.5
FULL_COVER_PCT = 100


def put_income_rule(risk, min_below_pct=None, max_delta=None, min_apr_pct=None, roll=None, collateral_pct=None):
    base = STRATEGIES[risk]
    rule = dict(base, risk=risk, based_on=risk, roll=roll or base["tenor"], collateral_pct=FULL_COVER_PCT)
    if rule["roll"] not in ROLL_PERIODS:
        raise ValueError("the roll is daily, weekly or monthly, got %s" % rule["roll"])
    named = {"min_below_pct": min_below_pct, "max_delta": max_delta, "min_apr_pct": min_apr_pct}
    for key, value in named.items():
        if value is None:
            continue
        low, high, why = OWN_LIMITS[key]
        if not (math.isfinite(value) and low <= value <= high):
            raise ValueError("%s, got %s" % (why, plain(value)))
        rule[key] = int(value) if float(value).is_integer() and key != "max_delta" else value
        if rule[key] != base[key]:
            rule["risk"] = "custom"
    if collateral_pct is not None:
        rule["collateral_pct"] = checked_pct(collateral_pct)
        if rule["collateral_pct"] != FULL_COVER_PCT:
            rule["risk"] = "custom"
    return rule


def checked_pct(value):
    """--collateral-pct as a number from 1 to 100 (100: full cover), or ValueError saying the bounds."""
    low, high, why = OWN_LIMITS["collateral_pct"]
    value = float(value)
    if not (math.isfinite(value) and low <= value <= high):
        raise ValueError("%s, got %s" % (why, plain(value)))
    return int(value) if value.is_integer() else value


class VenueError(Exception):
    pass


class TransportError(Exception):
    pass


def post(method, params, tries=3):
    """POST one public method. Derive's edge rejects a request with no User-Agent."""
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(
                "%s/%s" % (BASE, method),
                data=json.dumps(params).encode(),
                headers={"Content-Type": "application/json", "User-Agent": UA},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                out = json.load(resp)
            if out.get("error"):
                err = out["error"]
                raise TransportError(str(err.get("data") or err.get("message") or err))
            return out["result"]
        except TransportError:
            raise  # the venue answered with an error: asking again changes nothing
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
            if 400 <= exc.code < 500 and exc.code != 429:
                raise TransportError(last)
        except Exception as exc:  # noqa: BLE001 - retried, then surfaced
            last = exc
        if attempt < tries - 1:
            time.sleep(1.2 * (attempt + 1))
    raise TransportError("%s failed: %s" % (method, last))


def num(x):
    """Derive sends numbers as strings, and nulls for an empty side."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) else 0.0


class MarginUnread(VenueError):
    pass


def margin_leg(name, amount):
    return {"instrument_name": str(name), "amount": "%.8f" % float(amount)}


def margin_of(collaterals_usd, positions, new_leg=None):
    """Derive's own standard-margin figures for a subaccount holding `collaterals_usd` of USDC and
    `positions` ({"instrument", "size"}, a short negative), after `new_leg` ({"instrument", "size"}) if
    given, from public/get_margin. Derive answers each margin as headroom: the collateral's value less
    the requirement, below 0 when short (live 2026-12-11: $1,000 alone reads 1000; with a 0.1 ETH
    $1,500 put short, 970.04 initial and 978.78 maintenance). So the requirement is the collateral
    less it. {initial_usd, maintenance_usd, headroom_usd, maintenance_headroom_usd}, or MarginUnread."""
    params = {"margin_type": "SM",
              "simulated_collaterals": [{"asset_name": "USDC", "amount": "%.6f" % max(float(collaterals_usd), 0.0)}],
              "simulated_positions": [margin_leg(p.get("instrument") or p.get("instrument_name"),
                                                 p.get("size", p.get("amount")))
                                      for p in positions or [] if float(p.get("size", p.get("amount")) or 0)]}
    if new_leg:
        params["simulated_position_changes"] = [margin_leg(new_leg["instrument"], new_leg["size"])]
    try:
        r = post("public/get_margin", params)
    except Exception as exc:  # noqa: BLE001 - any failure is an unread margin
        raise MarginUnread("Derive's margin could not be read (%s)" % exc)
    try:
        initial, maintenance = float(r["post_initial_margin"]), float(r["post_maintenance_margin"])
    except (TypeError, KeyError, ValueError):
        raise MarginUnread("Derive's margin answer had no post_initial_margin or post_maintenance_margin")
    if not (math.isfinite(initial) and math.isfinite(maintenance)):
        raise MarginUnread("Derive's margin answer was not a number")
    held = max(float(collaterals_usd), 0.0)
    return {"initial_usd": rnd(held - initial, 2), "maintenance_usd": rnd(held - maintenance, 2),
            "headroom_usd": rnd(initial, 2), "maintenance_headroom_usd": rnd(maintenance, 2)}


def posted_usd(strike, size, pct):
    """The USDC a put posts at `pct` of its full strike x size, up to the cent."""
    return ceil_cent(strike * size * pct / 100.0)


def margin_floor_usd(initial_usd):
    return ceil_cent(max(initial_usd, 0.0) * MARGIN_BUFFER)


def moneyness(opt_type, strike, spot):
    """How far the strike sits from spot, as a positive share when the option is out of the money
    (a put below spot, a call above it) and negative when it is in the money."""
    if not spot:
        return 0.0, "otm"
    pct = (spot - strike) / spot * 100 if opt_type == "P" else (strike / spot - 1) * 100
    return rnd(pct, 2), "otm" if pct >= 0 else "itm"


def rnd(v, places):
    # Half-up, so the numbers match bevo-server's quote engine to the cent.
    f = 10 ** places
    return math.floor(v * f + 0.5) / f


def plain(v):
    """A number the way a person writes it: 0.1, 2.17, 82.8, 3."""
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def iso(sec):
    return datetime.datetime.fromtimestamp(int(sec), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Concurrent public reads: Derive answers each in about 0.4 s, and one per underlying in a row
#: made `markets` take 8 s and `screen` 19 s (live 2026-12-07).
READ_WORKERS = 6
_OPTIONS, _OPTIONS_LOCK = {}, threading.Lock()


def in_parallel(fn, items):
    """`fn` over `items` on READ_WORKERS threads, the answers in the items' order."""
    items = list(items)
    if len(items) < 2:
        return [fn(i) for i in items]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(READ_WORKERS, len(items))) as pool:
        return list(pool.map(fn, items))


def derive_options(currency):
    """Every active option on one underlying, read once per run."""
    with _OPTIONS_LOCK:
        held = _OPTIONS.get(currency)
    if held is None:
        held = _derive_options(currency)
        with _OPTIONS_LOCK:
            _OPTIONS[currency] = held
    return list(held)


def _derive_options(currency):
    out, page = [], 1
    while True:
        r = post("public/get_all_instruments", {
            "currency": currency, "instrument_type": "option",
            "expired": False, "page": page, "page_size": 1000,
        })
        out += r.get("instruments") or []
        if page >= ((r.get("pagination") or {}).get("num_pages") or 1):
            break
        page += 1
    return [i for i in out if i.get("is_active")]


def active_options(currency, opt_type):
    return [i for i in derive_options(currency)
            if (i.get("option_details") or {}).get("option_type") == opt_type]


def listed():
    """Every underlying the venue has order-book options on, and its expiries, by
    the venue's own ticker, with what KNOWN says it is."""
    now = time.time()
    found = {}
    try:
        currencies = [c["currency"] for c in post("public/get_all_currencies", {}) or [] if c.get("option")]
        for cur, insts in zip(currencies, in_parallel(derive_options, currencies)):
            for i in insts:
                exp = int((i.get("option_details") or {}).get("expiry") or 0)
                if exp > now:
                    found.setdefault(cur, set()).add(exp)
    except Exception as exc:  # noqa: BLE001 - transport or a malformed answer
        raise VenueError("could not list %s's options: %s" % (V["name"], exc))
    return [{"underlying": u, "name": KNOWN.get(u, (None, None))[0],
             "kind": KNOWN.get(u, (None, None))[1],
             "expiries": [iso(e) for e in sorted(es)]}
            for u, es in sorted(found.items()) if u]


def pick_expiry(insts, tenor, now, on=None, roll=None):
    """The listed expiry nearest the tenor's target, never one inside 24 hours, or
    the one on the day the owner named (`on`, YYYY-MM-DD, UTC), never one inside the hour.
    With a put-income `roll` the target and the shortest wait are ROLL_PERIODS' (daily 12 hours,
    weekly and monthly 24) in place of the tenor's."""
    exps = sorted({i["option_details"]["expiry"] for i in insts})
    if on:
        day = lambda e: datetime.datetime.fromtimestamp(int(e), datetime.timezone.utc).strftime("%Y-%m-%d")
        hit = [e for e in exps if day(e) == on and e - now >= 3600]
        if hit:
            return hit[0]
        listed = sorted({day(e) for e in exps if e - now >= 3600})
        raise VenueError("%s lists no expiry on %s; it lists %s"
                         % (V["name"], on, ", ".join(listed) or "none"))
    if roll:
        period = ROLL_PERIODS[roll]
        far = [e for e in exps if (e - now) / 3600.0 >= period["min_hours"]]
        if not far:
            raise VenueError("no expiry at least %d hours out" % period["min_hours"])
        return min(far, key=lambda e: abs((e - now) / 86400.0 - period["target_days"]))
    want = TENOR_DAYS.get(tenor, TENOR_DAYS["monthly"])
    exps = [e for e in exps if (e - now) / 86400.0 >= 1.0]
    if not exps:
        raise VenueError("no expiry more than a day out")
    return min(exps, key=lambda e: abs((e - now) / 86400.0 - want))


def tickers_for(currency, expiry):
    day = int(datetime.datetime.fromtimestamp(int(expiry), datetime.timezone.utc).strftime("%Y%m%d"))
    r = post("public/get_tickers", {
        "currency": currency, "instrument_type": "option", "expiry_date": day,
    })
    return r.get("tickers") or {}


def taker_fee(inst, index, size, mark):
    """base + min(taker rate x index notional, cap x premium). Matched a live fill to the cent."""
    return num(inst.get("base_fee")) + min(
        num(inst.get("taker_fee_rate")) * index * size,
        num(inst.get("mark_price_fee_rate_cap")) * mark * size)


def derive_helper():
    """`derive.py`, imported when first needed: the one place the order's price and fees are set."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import derive
    return derive


def platform_rate():
    """The Virtuals platform fee rate on a Derive order: the skill's own setting, the one
    `derive.py` charges, so a quote and its fill never disagree."""
    derive = derive_helper()
    rate = derive.PLATFORM_FEE_RATE
    return float(rate) if 0 <= rate <= derive.MAX_PLATFORM_FEE_RATE else 0.0


def floor_cent(v):
    return math.floor(v * 100 + 1e-6) / 100


def ceil_cent(v):
    return math.ceil(v * 100 - 1e-6) / 100


def net_at_fee_ceiling(gross, venue_fee):
    """What a sale nets after the platform fee and Derive's fee at the ceiling an order is signed with."""
    return gross * (1 - PLATFORM["rate"]) - venue_fee * derive_helper().FEE_CEILING_SLACK


def sale_market(inst, t, size, bid, venue_fee, net, what):
    """A market sale's worst price, and what the owner is told it does: sells now at the bid."""
    derive = derive_helper()
    worst = derive.book_limit("sell", bid, inst.get("tick_size"), t, derive.MARKET_SLIPPAGE,
                              derive.MARKET_SLIPPAGE_TICKS)
    worst_net = rnd(worst * size * (1 - PLATFORM["rate"]) - venue_fee, 2)
    gross = bid * size
    if net > 0:
        line = ("A market order sells now at the bid: about $%.2f after fees, never under %s a contract "
                "(at worst about $%.2f after fees)." % (net, plain(worst), worst_net))
    else:
        line = ("A market order sells now at the bid, but the fees (about $%.2f) are more than the bid pays "
                "(about $%.2f): %s costs you about $%.2f, and it never sells under %s a contract."
                % (gross - net, gross, what, -net, plain(worst)))
    return {"market": {"worst_price": worst, "worst_net_usd": worst_net, "line": line}}


def buy_market(inst, t, size, ask, venue_fee, total, cap=None):
    """A market buy's worst price and the most it can cost; none when the cap leaves no room to buy now."""
    derive = derive_helper()
    tick = num(inst.get("tick_size")) or 0.1
    r = PLATFORM["rate"]
    worst = derive.book_limit("buy", ask, inst.get("tick_size"), t, derive.MARKET_SLIPPAGE,
                              derive.MARKET_SLIPPAGE_TICKS)
    most = ceil_cent(worst * size * (1 + r) + venue_fee * derive.FEE_CEILING_SLACK)
    if cap is not None and cap < most:
        most = rnd(cap, 2)
        worst = rnd(math.floor((cap - venue_fee * derive.FEE_CEILING_SLACK) / (size * (1 + r)) / tick + 1e-9) * tick, 8)
    if most < total or worst < ask:
        return {}
    line = ("A market order buys now at the ask: about $%.2f with fees, never over %s a contract and never "
            "more than $%.2f in all." % (total, plain(worst), most))
    return {"market": {"worst_price": worst, "max_cost_usd": most, "line": line}}


def platform_fee(premium):
    """The Virtuals platform fee on this premium (book price x size), rounded up to
    Derive's 0.000001 USDC step, as the server sends it on the order."""
    return max(0.0, math.ceil(premium * PLATFORM["rate"] * 1e6 - 1e-6) / 1e6)


def fee_fields(venue_fee, ours):
    """The fee the owner pays and its two parts, which add up to it to the cent
    (the venue's is the rest, as on the card)."""
    fee, mine = rnd(venue_fee + ours, 2), rnd(ours, 2)
    return {"fee_usd": fee, "venue_fee_usd": rnd(fee - mine, 2), "platform_fee_usd": mine}


def load_chain(underlying, opt_type, tenor, now, on=None, roll=None):
    try:
        insts = active_options(underlying, opt_type)
        if not insts:
            raise VenueError("%s has no active %s options on %s"
                             % (underlying, "put" if opt_type == "P" else "call", V["name"]))
        expiry = pick_expiry(insts, tenor, now, on, roll)
        tickers = tickers_for(underlying, expiry)
    except VenueError:
        raise
    except Exception as exc:  # noqa: BLE001 - transport or a malformed answer
        raise VenueError("could not read %s's %s options: %s" % (V["name"], underlying, exc))
    chain = [i for i in insts
             if i["option_details"]["expiry"] == expiry and i["instrument_name"] in tickers]
    if not chain:
        raise VenueError("no %s prices published for that expiry" % underlying)
    return expiry, chain, tickers


def pct(share):
    return int(math.floor(share * 100 + 0.5))


def check_spread(q, share, given_usd, text):
    """Warn past SPREAD_WARN_SHARE, hold back past SPREAD_GUARD_SHARE."""
    if given_usd < SPREAD_MIN_USD or share <= SPREAD_WARN_SHARE:
        return
    said = text % (pct(share), given_usd)
    if share > SPREAD_GUARD_SHARE:
        q["safeguards"].append({"id": "spread", "text": "%s (safeguard: %d%%)" % (said, pct(SPREAD_GUARD_SHARE))})
    else:
        q["warnings"].append(said)


def fee_guard_share():
    """FEE_GUARD_SHARE, or the fraction in DERIVE_FEE_GUARD_SHARE when it is above 0 and at most 1."""
    try:
        share = float(os.environ.get("DERIVE_FEE_GUARD_SHARE", ""))
    except ValueError:
        return FEE_GUARD_SHARE
    return share if 0 < share <= 1 else FEE_GUARD_SHARE


def check_fees(q, drag):
    """Warn past FEE_WARN_SHARE of the premium, hold back past the fee guard share."""
    guard = fee_guard_share()
    if drag > guard:
        q["safeguards"].append({"id": "fees", "text": "fees are %d%% of the premium (safeguard: %d%%)"
                                % (pct(drag), pct(guard))})
    elif drag > FEE_WARN_SHARE:
        q["warnings"].append("fees are %d%% of the premium: a bigger ticket or a longer tenor "
                             "keeps more of it" % pct(drag))


#: The least an order manager's wallet is funded with: the server takes no deposit under
#: $11, and the funding card's own bridge fee comes out of what is sent.
WORKED_MIN_FUND_USD = 12


#: A Derive buy puts the order manager first, recommended, at this premium or more with
#: the ask this far over Derive's mark or more. Live on 25 Nov 2026 the median ETH and BTC
#: ask near the money (delta 0.1-0.6) was about 3% over the mark; 29% were over 5%.
WORK_RECOMMEND_MIN_USD = 1000.0
WORK_RECOMMEND_OVER_FAIR = 0.05


def worked(action, name, inst, size, price, fee, mark, need_usd=0.0, worst=None,
           other=0.0, index=0.0, venue_fee=None):
    """Derive only: what the derive-order-manager duty takes to work this trade for a
    better price than `price`, the book's now. `params` are its settings as they are,
    `fund_usdc` what its own wallet starts with (0: it trades what that wallet's account
    already holds), `at_mark_saves_usd` the price alone at Derive's mark.

    `worst` is the owner's bound per contract (default `price`; a buy passes its ceiling,
    so a worked buy may pay what an ordinary buy may), with `fee` the fee at that bound.
    `saves_up_to_usd` is the most working it could save, said with `saves_up_to_pct` of
    the premium: the price to a fill at the mark, or a tick inside the far side of the
    book (`other`) when that is past the mark, plus Derive's taker fee less its maker fee
    (`venue_fee`, `index`) for an order that can rest; a close cannot."""
    if V["id"] != "derive" or price <= 0:
        return {}
    selling = action == "open" or (action == "close" and need_usd < 0)
    worst = price if worst is None else worst
    tick = num(inst.get("tick_size")) or 0.1
    maker_rate = num(inst.get("maker_fee_rate")) or 0.0001
    saves = (mark - price if selling else price - mark) * size if mark > 0 else 0.0
    if mark <= 0:
        reach = price
    elif selling:
        reach = other - tick if 0 < other and other - tick < mark else mark
    else:
        reach = other + tick if other > 0 and other + tick > mark else mark
    price_saves = max((reach - price) if selling else (price - reach), 0.0) * size
    fee_saves = 0.0
    if action != "close" and venue_fee is not None and index > 0:
        fee_saves = max(venue_fee - maker_rate * index * size, 0.0)
    up_to = price_saves + fee_saves
    premium = price * size
    fund = max(int(math.ceil(need_usd + min(need_usd * 0.02, 2))), WORKED_MIN_FUND_USD) if need_usd > 0 else 0
    params = {"INSTRUMENT": name, "ACTION": action, "SIZE": size, "WORST_PRICE": worst,
              "FEE_USD": rnd(fee, 2), "SIZE_STEP": num(inst.get("amount_step")),
              "MIN_SIZE": num(inst.get("minimum_amount")), "TICK_SIZE": tick,
              "MAKER_FEE_RATE": maker_rate,
              "DERIVE_SCRIPTS": os.path.dirname(os.path.realpath(__file__)),
              "DERIVE_PY": os.path.join(os.path.dirname(os.path.realpath(__file__)), "derive.py")}
    if worst != price:
        params["FILL_NOW_PRICE"] = price
    return {"worked": {
        "params": params,
        "fund_usdc": fund,
        "at_mark_saves_usd": rnd(max(saves, 0.0), 2),
        "saves_up_to_usd": rnd(up_to, 2),
        "saves_up_to_pct": rnd(up_to / premium * 100, 1) if premium > 0 else 0.0,
        "price_saves_usd": rnd(price_saves, 2),
        "fee_saves_usd": rnd(fee_saves, 2),
    }}


def worked_buy_worst(inst, ask, size, max_cost, venue_fee, own=False):
    """A worked buy's bound per contract: the ceiling an ordinary buy carries
    (`max_cost_usd`, fees in), on Derive's tick. The quote's own ceiling never goes
    under today's ask; the owner's (`own`) may, and is never passed."""
    tick = num(inst.get("tick_size")) or 0.1
    if size <= 0:
        return ask
    each = (max_cost - venue_fee) / (size * (1 + PLATFORM["rate"]))
    worst = rnd(math.floor(each / tick + 1e-9) * tick, 8)
    return max(worst, tick) if own else max(ask, worst)


def route_question(recommended, under_now=False):
    """The offer's closing route question, saying which way a yes with no pick takes.
    Under an owner's ceiling below today's total, buying now cannot fill: none."""
    if under_now:
        return ("Which route? Buying now will not fill under your ceiling, so pick one: "
                "a limit order, RFQ or the order manager.")
    if recommended:
        return "Which route? A plain yes starts the order manager."
    return "Which route? A plain yes buys now from the order book, at the ask."


def settle(q, waived):
    """Tradeable once nothing the venue refuses is left and every safeguard is
    waived. `waive` is what the open or buy passes on to `--waive`."""
    for sg in q["safeguards"]:
        sg["waived"] = sg["id"] in waived
    held = [sg for sg in q["safeguards"] if not sg["waived"]]
    q["tradeable"] = not q["reasons"] and not held
    q["waivable"] = not q["reasons"] and bool(held)
    passed = [sg["id"] for sg in q["safeguards"] if sg["waived"]]
    if passed and q["tradeable"]:
        q["waive"] = ",".join(passed)
    return q


RFQ_OFFER = ("I can also ask the market makers for a price instead of taking the order book "
             "(RFQ): they get 20 seconds to quote inside your limit, and if none does, nothing "
             "trades. Order book or RFQ?")


def offer_rfq(q):
    """Makers may beat a book that is wide or holds less than the size. They may not
    quote the smallest order at all, and a quote the venue refuses has no bound to
    quote inside, so neither gets the offer."""
    size = q.get("size") or 0
    if q.get("reasons") or size <= 0 or size == q.get("min_size"):
        return q
    said = q.get("warnings", []) + [sg["text"] for sg in q.get("safeguards", [])]
    if any(" wide" in s or "is only" in s and "contracts" in s for s in said):
        q["rfq_offer"] = RFQ_OFFER
    return q


def limit_at_share(side, book, share, inst, t):
    """The owner's price said against the book ("half of what it costs now", "10% over the bid"):
    `share` of the ask (a buy) or the bid (a sale), on Derive's tick, and whether Derive's price band
    takes it now. Worked here so no reply works it out."""
    tick = num(inst.get("tick_size")) or 0.1
    places = derive_helper().decimals_of(inst.get("tick_size")) if inst.get("tick_size") else 1
    raw = book * share
    price = (math.floor(raw / tick + 1e-9) if side == "buy" else math.ceil(raw / tick - 1e-9)) * tick
    price = round(max(price, tick), places)
    minp, maxp = num(t.get("minp")), num(t.get("maxp"))
    band = minp if side == "buy" and minp > 0 and price < minp else maxp if side == "sell" and 0 < maxp < price else None
    of = "ask" if side == "buy" else "bid"
    line = "%s%% of the %s ($%s now) is $%s per contract." % (plain(rnd(share * 100, 2)), of, plain(book), plain(price))
    out = {"share": share, "of": of, "book": book, "price": price, "in_band": band is None, "line": line}
    if band is not None:
        out["band_price"] = round(num(band), places)
        out["line"] += (" Derive's price band refuses a %s %s $%s now; the nearest it takes is $%s."
                        % (side, "under" if side == "buy" else "over", plain(out["band_price"]),
                           plain(out["band_price"])))
    return out


def build_quote(product, underlying, collateral_usd, tenor="monthly",
                otm_pct=10.0, target_delta=None, on=None, strike=None, waived=(), max_delta=None, roll=None,
                collateral_pct=FULL_COVER_PCT, limit_share=None):
    if product not in ("cash_secured_put", "covered_call"):
        raise VenueError("unknown product %r" % product)
    opt_type = "P" if product == "cash_secured_put" else "C"
    part = opt_type == "P" and collateral_pct != FULL_COVER_PCT
    if opt_type == "C" and collateral_pct != FULL_COVER_PCT:
        raise VenueError("part collateral is for a put; a covered call holds the asset in full")
    underlying = underlying.strip().upper()
    now = time.time()

    expiry, chain, tickers = load_chain(underlying, opt_type, tenor, now, on, roll)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))

    inst = strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike, max_delta)

    t = tickers[inst["instrument_name"]]
    op = t.get("option_pricing") or {}
    strike = num(inst["option_details"]["strike"])
    step = num(inst.get("amount_step"))
    min_amt = num(inst.get("minimum_amount"))

    # Size is whatever the collateral covers at the owner's share of the strike (all of it by
    # default), never more. Derive is a margin venue and will carry an uncollateralised short.
    per_unit = strike if opt_type == "P" else spot
    per_posted = per_unit * collateral_pct / 100.0 if part else per_unit
    size = round(math.floor(collateral_usd / per_posted / step + 1e-9) * step, 8) if step > 0 else 0.0
    bid, bid_sz, mark = num(t.get("b")), num(t.get("B")), num(t.get("M"))
    bid_iv, mark_iv = num(op.get("bi")), num(op.get("i"))
    dte = (expiry - now) / 86400.0
    locked_usd = rnd(size * per_unit, 2)
    posted = posted_usd(strike, size, collateral_pct) if part else locked_usd

    q = {
        "product": product,
        "venue": V["id"],
        "underlying": underlying,
        "instrument": inst["instrument_name"],
        "spot": rnd(spot, 6),
        "strike": strike,
        "pct_otm": moneyness(opt_type, strike, spot)[0],
        "moneyness": moneyness(opt_type, strike, spot)[1],
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd(dte, 2),
        "size": size,
        "min_size": min_amt,
        "size_step": step,
        "delta": rnd(num(op.get("d")), 4),
        # amount is what `open --max-collateral` takes: USDC for a
        # put, units of the asset for a call. usd is its dollar value.
        "collateral": {
            "asset": "USDC" if opt_type == "P" else underlying,
            "amount": posted if opt_type == "P" else size,
            "usd": posted,
            **({"pct": collateral_pct, "full_usd": locked_usd} if part else {}),
        },
        "tradeable": False,
        "reasons": [],
        "warnings": [],
        "safeguards": [],
        "waivable": False,
    }

    if size < min_amt or size <= 0:
        q["reasons"].append(
            "collateral too small: %s's minimum is %s contracts, which needs about $%s"
            % (V["name"], plain(min_amt), "{:,}".format(int(math.floor(min_amt * per_posted + 0.5)))))
        return q
    if bid <= 0 or bid_iv <= 0:
        q["reasons"].append("no live bid on %s - nobody is buying this option right now"
                            % inst["instrument_name"])
        return q

    gross = bid * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    net = gross - fee
    gap = (mark_iv - bid_iv) * 100 if mark_iv > 0 else 0.0
    net_r = rnd(net, 2)

    q.update({
        "premium_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "net_premium_usd": net_r,
        "min_premium_usd": floor_cent(MIN_PREMIUM_SHARE * net_at_fee_ceiling(gross, venue_fee)),
        "fair_value_usd": rnd(mark * size, 2),
        "edge_vs_fair_vol_pts": rnd(-gap, 2),
        "fee_drag_pct": rnd(fee / gross * 100, 1),
        "bid_iv_pct": rnd(bid_iv * 100, 2),
        "mark_iv_pct": rnd(mark_iv * 100, 2),
        "bid_price": bid,
        "bid_depth": bid_sz,
        "breakeven": rnd(strike - bid if opt_type == "P" else strike + bid, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    q.update(sale_market(inst, t, size, bid, venue_fee, net, "selling"))
    if opt_type == "P" and not part:
        q.update(worked("open", inst["instrument_name"], inst, size, bid, fee, mark, strike * size,
                        other=num(t.get("a")), index=spot, venue_fee=venue_fee))
    if dte > 0 and locked_usd > 0:
        q["apr_pct"] = rnd(net / locked_usd * (365 / dte) * 100, 2)
        if part and posted > 0:
            q["apr_on_collateral_pct"] = rnd(net / posted * (365 / dte) * 100, 2)
    if opt_type == "P":
        low = spot * (1 - BAD_CASE_FALL)
        q["bad_case"] = {
            "fall_pct": int(BAD_CASE_FALL * 100),
            "price": rnd(low, 6),
            "loss_usd": rnd(max(strike - low, 0.0) * size - net, 2),
        }
        if part:
            q["bad_case"]["over_collateral_usd"] = rnd(max(q["bad_case"]["loss_usd"] - posted, 0.0), 2)
            part_margin(q, inst["instrument_name"], strike, size, posted, locked_usd, net)
        under = float(round(strike * (1 - BELOW_STRIKE_FALL)))
        owe = rnd((strike - under) * size, 2)
        q["below_strike"] = {"price": under, "pay_usd": owe,
                             "line": "If %s ends at $%s, about %d%% under the $%s strike, you pay about $%.2f "
                                     "out of the collateral." % (underlying, "{:,.0f}".format(under),
                                                                  int(BELOW_STRIKE_FALL * 100),
                                                                  "{:,.0f}".format(strike), owe)}
    if limit_share is not None and bid > 0:
        q["limit"] = limit_at_share("sell", bid, limit_share, inst, t)

    if bid_sz < size:
        q["warnings"].append(
            "the best bid is only %s contracts and this note is %s - it may fill "
            "part-way" % (plain(bid_sz), plain(size)))
    if gross < MIN_PREMIUM_USD:
        q["warnings"].append("the premium is only $%.2f" % gross)
    share = 1 - bid / mark if mark > 0 else 0.0
    check_spread(q, share, (mark - bid) * size,
                 "the market is wide: selling here hands over %d%% of the option's value ($%.2f)")
    check_fees(q, fee / gross)
    return settle(q, waived)


def part_margin(q, name, strike, size, posted, full, net):
    """A part-collateral put's margin block, from Derive's own engine, and a warning when the posted USDC
    is under our suggested MARGIN_BUFFER x its initial margin or the margin cannot be read. Derive decides
    on the order: neither refuses it."""
    try:
        m = margin_of(posted, [], {"instrument": name, "size": -size})
    except MarginUnread as exc:
        q["warnings"].append("%s, so the margin is unknown; Derive decides on the order (at 100%% it needs $%s)"
                             % (exc, "{:,.2f}".format(full)))
        return
    floor = margin_floor_usd(m["initial_usd"])
    q["margin"] = {"initial_usd": m["initial_usd"], "maintenance_usd": m["maintenance_usd"],
                   "min_collateral_usd": floor,
                   "min_collateral_pct": int(math.ceil(floor / full * 100 - 1e-9)) if full > 0 else 100,
                   "buffer": MARGIN_BUFFER,
                   "wipeout_price": rnd(strike - (posted + net) / size, 2) if size > 0 else None}
    if posted + 1e-9 < floor:
        q["warnings"].append(
            "under our suggested buffer: Derive's initial margin for this put is $%s, and we suggest posting "
            "%sx that, $%s (%d%% of the full $%s); $%s posted is under it"
            % ("{:,.2f}".format(m["initial_usd"]), plain(MARGIN_BUFFER), "{:,.2f}".format(floor),
               q["margin"]["min_collateral_pct"], "{:,.2f}".format(full), "{:,.2f}".format(posted)))


def build_minimum(underlying, tenor="monthly", otm_pct=10.0, on=None, strike=None, max_delta=None, roll=None,
                  collateral_pct=FULL_COVER_PCT):
    """The smallest cash-secured put the venue takes, before the owner names an amount:
    the rule's strike (or theirs) and the day's lowest, each with the USDC it locks.
    No premium and no APR: nothing is priced for the owner until they name one."""
    underlying = underlying.strip().upper()
    expiry, chain, tickers = load_chain(underlying, "P", tenor, time.time(), on, roll)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))
    inst = strike_for(chain, tickers, "P", spot, otm_pct, None, strike, max_delta)

    def least(i):
        k, m = num(i["option_details"]["strike"]), num(i.get("minimum_amount"))
        return {"instrument": i["instrument_name"], "strike": k, "min_size": m,
                "min_collateral_usd": rnd(m * k, 2)}

    out = {"product": "cash_secured_put", "venue": V["id"], "settlement": "cash",
           "underlying": underlying, "spot": rnd(spot, 6)}
    out.update(least(inst))
    out.update({"expiry": iso(expiry), "expiry_sec": expiry,
                "days_to_expiry": rnd((expiry - time.time()) / 86400.0, 2),
                "size_step": num(inst.get("amount_step")), "lowest_strike": None})
    low = min(chain, key=lambda i: num(i["option_details"]["strike"]))
    if num(low["option_details"]["strike"]) < out["strike"]:
        out["lowest_strike"] = least(low)
    if collateral_pct != FULL_COVER_PCT:
        full = out["min_collateral_usd"]
        posted = posted_usd(out["strike"], out["min_size"], collateral_pct)
        out.update(collateral_pct=collateral_pct, full_collateral_usd=full)
        try:
            m = margin_of(full, [], {"instrument": out["instrument"], "size": -out["min_size"]})
        except MarginUnread as exc:
            out.update(min_collateral_usd=posted, min_collateral_pct=collateral_pct,
                       margin_error="%s, so the margin is unknown; Derive decides on the order" % exc)
            return out
        least_usd = max(posted, margin_floor_usd(m["initial_usd"]))
        out.update(min_collateral_usd=least_usd,
                   min_collateral_pct=int(math.ceil(least_usd / full * 100 - 1e-9)) if full > 0 else FULL_COVER_PCT,
                   margin={"initial_usd": m["initial_usd"], "maintenance_usd": m["maintenance_usd"],
                           "buffer": MARGIN_BUFFER})
    return out


def strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike=None, max_delta=None):
    """The strike the owner named, exactly, or the strike rule, applied: nearest
    the target delta, or nearest spot moved otm_pct out of the money (down for a
    put, up for a call). With max_delta (put income's rule): the strike nearest spot
    that is at least otm_pct out of the money, has a delta no bigger than max_delta
    and a bid; none fits, a VenueError says so."""
    if max_delta is not None and strike is None and target_delta is None:
        sign = -1 if opt_type == "P" else 1
        edge = spot * (1 + sign * otm_pct / 100.0)

        def fits(i):
            t = tickers.get(i["instrument_name"]) or {}
            try:  # an unread delta is no delta: never read as 0, which would pass any cap
                d = float((t.get("option_pricing") or {}).get("d"))
            except (TypeError, ValueError):
                return False
            k = num(i["option_details"]["strike"])
            return (k <= edge if opt_type == "P" else k >= edge) and math.isfinite(d) \
                and abs(d) <= max_delta and num(t.get("b")) > 0
        ok = [i for i in chain if fits(i)]
        if not ok:
            raise VenueError("%s lists no strike for that expiry at least %s%% out of the money "
                             "with a delta of %s or less and a bid" % (V["name"], plain(otm_pct),
                                                                       plain(max_delta)))
        near = max if opt_type == "P" else min
        return near(ok, key=lambda i: num(i["option_details"]["strike"]))
    if strike is not None:
        hit = [i for i in chain if num(i["option_details"]["strike"]) == strike]
        if not hit:
            listed = sorted({num(i["option_details"]["strike"]) for i in chain})
            raise VenueError("%s lists no %s strike for that expiry; it lists %s"
                             % (V["name"], plain(strike), ", ".join(plain(k) for k in listed)))
        return hit[0]
    if target_delta is not None:
        want = abs(target_delta)
        return min(chain, key=lambda i: abs(abs(num(
            (tickers[i["instrument_name"]].get("option_pricing") or {}).get("d"))) - want))
    sign = -1 if opt_type == "P" else 1
    want = spot * (1 + sign * otm_pct / 100.0)
    return min(chain, key=lambda i: abs(num(i["option_details"]["strike"]) - want))


def cost_line(premium, fee, total, ceiling):
    """The buy's price as the owner hears it. The premium and fee add up to today's
    total, never to the ceiling, which carries the room for the price to move."""
    today = ("About $%.2f at today's price ($%.2f premium plus $%.2f in fees). "
             % (total, premium, fee))
    if ceiling <= total:
        return today + ("Your ceiling leaves nothing for the price moving: it buys only if the ask has "
                        "not risen.")
    return today + ("It buys at the ask, a little past it if the price moves, and never over $%.2f in "
                    "all; you can set a different ceiling." % ceiling)


def build_buy_quote(product, underlying, budget_usd=None, tenor="monthly",
                    otm_pct=5.0, target_delta=None, want_size=None, on=None, strike=None,
                    waived=(), own_ceiling=None, limit_share=None):
    """Price buying one call or put. Sized from the budget (premium + fee, with
    room for the price to move), or exactly want_size contracts for a hedge.
    `own_ceiling` is the owner's own `--max-cost`, in place of the suggested one."""
    if product not in ("call", "put"):
        raise VenueError("a buy is a call or a put, not %r" % product)
    opt_type = "C" if product == "call" else "P"
    underlying = underlying.strip().upper()
    now = time.time()

    expiry, chain, tickers = load_chain(underlying, opt_type, tenor, now, on)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))
    inst = strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike)

    t = tickers[inst["instrument_name"]]
    op = t.get("option_pricing") or {}
    strike = num(inst["option_details"]["strike"])
    step = num(inst.get("amount_step"))
    min_amt = num(inst.get("minimum_amount"))
    ask, ask_sz, mark = num(t.get("a")), num(t.get("A")), num(t.get("M"))
    ask_iv, mark_iv = num(op.get("ai")), num(op.get("i"))
    dte = (expiry - now) / 86400.0

    q = {
        "side": "buy",
        "product": product,
        "venue": V["id"],
        "underlying": underlying,
        "instrument": inst["instrument_name"],
        "spot": rnd(spot, 6),
        "strike": strike,
        "pct_otm": moneyness(opt_type, strike, spot)[0],
        "moneyness": moneyness(opt_type, strike, spot)[1],
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd(dte, 2),
        "size": 0.0,
        "min_size": min_amt,
        "size_step": step,
        "delta": rnd(num(op.get("d")), 4),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
        "safeguards": [],
        "waivable": False,
    }
    if budget_usd is not None:
        q["budget_usd"] = rnd(budget_usd, 2)

    if ask <= 0 or ask_iv <= 0:
        q["reasons"].append("no live ask on %s - nobody is selling this option right now"
                            % inst["instrument_name"])
        return q

    # The fee is base + size x min(rate x index, cap x mark), plus the platform
    # rate on the premium: linear in size once the base is paid, so the largest
    # affordable size has a closed form.
    base = num(inst.get("base_fee"))
    per_contract = ask * (1 + PLATFORM["rate"]) + min(
        num(inst.get("taker_fee_rate")) * spot,
        num(inst.get("mark_price_fee_rate_cap")) * mark)
    size = 0.0
    if want_size == "min":
        want_size = min_amt
    if want_size is not None:
        if step > 0:
            size = round(math.floor(want_size / step + 1e-9) * step, 8)
    else:
        spendable = budget_usd / MAX_COST_HEADROOM - base
        if step > 0 and spendable > 0:
            size = round(math.floor(spendable / per_contract / step + 1e-9) * step, 8)
    q["size"] = size

    if size < min_amt or size <= 0:
        need = (min_amt * per_contract + base) * MAX_COST_HEADROOM
        q["reasons"].append(
            "%s too small: %s's minimum is %s contracts, which costs about $%.2f "
            "with fees and room for the price to move"
            % ("size" if want_size is not None else "budget", V["name"], plain(min_amt),
               math.ceil(need * 100) / 100))
        return q

    gross = ask * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    # The total is the sum of the two lines the owner is shown, to the cent.
    total_r = rnd(rnd(gross, 2) + rnd(fee, 2), 2)
    per = total_r / size
    max_cost = math.ceil(total_r * MAX_COST_HEADROOM * 100 - 1e-6) / 100
    if budget_usd is not None:
        max_cost = min(max_cost, rnd(budget_usd, 2))
    if own_ceiling is not None:
        max_cost = rnd(own_ceiling, 2)
    gap = (ask_iv - mark_iv) * 100 if mark_iv > 0 else 0.0

    q.update({
        "ask_price": ask,
        "ask_depth": ask_sz,
        "premium_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "total_cost_usd": total_r,
        "max_cost_usd": max_cost,
        "cost_line": cost_line(rnd(gross, 2), rnd(fee, 2), total_r, max_cost),
        "breakeven": rnd(strike + per if opt_type == "C" else strike - per, 2),
        "fair_value_usd": rnd(mark * size, 2),
        "overpay_vs_fair_vol_pts": rnd(gap, 2),
        "fee_drag_pct": rnd(fee / gross * 100, 1),
        "ask_iv_pct": rnd(ask_iv * 100, 2),
        "mark_iv_pct": rnd(mark_iv * 100, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    if limit_share is not None:
        q["limit"] = limit_at_share("buy", ask, limit_share, inst, t)
    caps = [c for c in (budget_usd, own_ceiling) if c is not None]
    q.update(buy_market(inst, t, size, ask, venue_fee, total_r, min(caps) if caps else None))
    # Worked, the buy may pay what the ordinary one may: its ceiling, per contract.
    worst = worked_buy_worst(inst, ask, size, max_cost, venue_fee, own=own_ceiling is not None)
    fee_worst = venue_fee + platform_fee(worst * size)
    q.update(worked("buy", inst["instrument_name"], inst, size, ask, fee_worst, mark,
                    worst * size + fee_worst, worst=worst, other=num(t.get("b")), index=spot,
                    venue_fee=venue_fee))
    if "worked" in q:  # big, and well over fair value: waiting is worth recommending
        over = ask / mark - 1 if mark > 0 else 0.0
        q["worked"]["ask_over_fair_pct"] = rnd(over * 100, 1)
        q["worked"]["recommended"] = gross >= WORK_RECOMMEND_MIN_USD and over >= WORK_RECOMMEND_OVER_FAIR
        q["route_question"] = route_question(q["worked"]["recommended"],
                                             own_ceiling is not None and max_cost < total_r)
    if own_ceiling is not None and max_cost < total_r:
        q["warnings"].append(
            "your ceiling of $%.2f is under today's $%.2f, so buying now at the ask will not "
            "fill; RFQ or the order manager may still find it at your price" % (max_cost, total_r))

    if ask_sz < size:
        q["warnings"].append(
            "the best ask is only %s contracts and this buy is %s - it may fill "
            "part-way" % (plain(ask_sz), plain(size)))
    share = ask / mark - 1 if mark > 0 else 0.0
    check_spread(q, share, (ask - mark) * size,
                 "the market is wide: you would be paying %d%% over fair value ($%.2f)")
    check_fees(q, fee / gross)
    return settle(q, waived)


def held_option(instrument):
    """One named option and its ticker, for pricing a position already held."""
    name = instrument.strip().upper()
    parts = name.split("-")
    if len(parts) != 4 or parts[3] not in ("C", "P"):
        raise VenueError("%r is not a Derive option name like ETH-20261030-2750-C" % instrument)
    try:
        inst = next((i for i in active_options(parts[0], parts[3])
                     if i["instrument_name"] == name), None)
        if inst is None:
            raise VenueError("%s is not an active option on Derive" % name)
        t = tickers_for(parts[0], inst["option_details"]["expiry"]).get(name)
    except VenueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VenueError("could not read Derive's %s options: %s" % (parts[0], exc))
    if not t:
        raise VenueError("no price published for %s" % name)
    return name, inst, t


def build_close_quote(instrument, size, waived=()):
    """What selling back `size` of a bought option fetches on the book now.
    Only a missing bid stops a close. Fees that take everything the bid pays are a
    safeguard the owner may waive, and width is a warning: an owner cutting a loss
    may accept a wide market."""
    name, inst, t = held_option(instrument)
    now = time.time()
    op = t.get("option_pricing") or {}
    bid, bid_sz, mark = num(t.get("b")), num(t.get("B")), num(t.get("M"))
    bid_iv, mark_iv = num(op.get("bi")), num(op.get("i"))
    spot = num(t.get("I"))
    expiry = inst["option_details"]["expiry"]
    q = {
        "side": "close",
        "venue": V["id"],
        "instrument": name,
        "strike": num(inst["option_details"]["strike"]),
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd((expiry - now) / 86400.0, 2),
        "size": size,
        "spot": rnd(spot, 6),
        "fair_value_usd": rnd(mark * size, 2),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
        "safeguards": [],
        "waivable": False,
    }
    if bid <= 0:
        q["reasons"].append("no live bid on %s - nobody is buying this option right now" % name)
        return q

    gross = bid * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    net = gross - fee
    net_r = rnd(net, 2)
    ceiling_net = net_at_fee_ceiling(gross, venue_fee)
    gap = (mark_iv - bid_iv) * 100 if mark_iv > 0 and bid_iv > 0 else 0.0
    q.update({
        "bid_price": bid,
        "bid_depth": bid_sz,
        "proceeds_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "net_proceeds_usd": net_r,
        "min_proceeds_usd": floor_cent(MIN_PREMIUM_SHARE * ceiling_net) if ceiling_net > 0 else None,
        "edge_vs_fair_vol_pts": rnd(-gap, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    q.update(sale_market(inst, t, size, bid, venue_fee, net, "closing"))
    q.update(worked("close", name, inst, size, bid, fee, mark, -1.0))
    if bid_sz < size:
        q["warnings"].append(
            "the best bid is only %s contracts and this close is %s - it may fill "
            "part-way" % (plain(bid_sz), plain(size)))
    if ceiling_net <= 0:
        q["safeguards"].append({
            "id": "fees",
            "text": "%s's fee (about $%.2f) takes everything the bid pays ($%.2f): closing now costs you up to "
                    "$%.2f (safeguard)" % (V["name"], fee, gross, -ceiling_net)})
    if gap > MAX_VOL_GAP_PTS:
        q["warnings"].append(
            "the market is %.1f vol points wide: selling back here gets %d%% under fair value"
            % (gap, int(math.floor((1 - bid / mark) * 100 + 0.5)) if mark else 0))
    if gross > 0 and fee / gross > MAX_FEE_DRAG:
        q["warnings"].append("fees take %d%% of what the bid pays" % int(math.floor(fee / gross * 100 + 0.5)))
    return settle(q, waived)


def build_buyback_quote(instrument, size, premium_received=None):
    """What buying back `size` of a sold note costs on the book now. Only a
    missing or thin ask stops it: an owner getting out of a falling put may
    accept a wide market, so width - and a loss on the note - are warnings."""
    name, inst, t = held_option(instrument)
    now = time.time()
    op = t.get("option_pricing") or {}
    ask, ask_sz, mark = num(t.get("a")), num(t.get("A")), num(t.get("M"))
    ask_iv, mark_iv = num(op.get("ai")), num(op.get("i"))
    spot = num(t.get("I"))
    strike = num(inst["option_details"]["strike"])
    put = inst["option_details"]["option_type"] == "P"
    expiry = inst["option_details"]["expiry"]
    q = {
        "side": "buyback",
        "venue": V["id"],
        "instrument": name,
        "strike": strike,
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd((expiry - now) / 86400.0, 2),
        "size": size,
        "spot": rnd(spot, 6),
        "frees": {"asset": "USDC", "amount": rnd(strike * size, 2)} if put
                 else {"asset": name.split("-")[0], "amount": size},
        "fair_value_usd": rnd(mark * size, 2),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
    }
    if ask <= 0:
        q["reasons"].append("no live ask on %s - nobody is selling this option right now" % name)
        return q

    gross = ask * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    total = rnd(gross + fee, 2)
    gap = (ask_iv - mark_iv) * 100 if mark_iv > 0 and ask_iv > 0 else 0.0
    q.update({
        "ask_price": ask,
        "ask_depth": ask_sz,
        "cost_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "total_cost_usd": total,
        "max_cost_usd": math.ceil(total * MAX_COST_HEADROOM * 100 - 1e-6) / 100,
        "overpay_vs_fair_vol_pts": rnd(gap, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    q.update(buy_market(inst, t, size, ask, venue_fee, total))
    q.update(worked("close", name, inst, size, ask, fee, mark))
    if premium_received is not None:
        q["premium_received_usd"] = rnd(premium_received, 2)
        q["result_usd"] = rnd(premium_received - total, 2)
        if total > premium_received:
            q["warnings"].append(
                "buying back costs $%.2f, more than the $%.2f the note brought in: a $%.2f loss taken now"
                % (total, premium_received, total - premium_received))
    if ask_sz < size:
        q["warnings"].append(
            "the best ask is only %s contracts and this buy-back is %s - it may fill "
            "part-way" % (plain(ask_sz), plain(size)))
    if gap > MAX_VOL_GAP_PTS:
        q["warnings"].append(
            "the market is %.1f vol points wide: buying back here pays %d%% over fair value"
            % (gap, int(math.floor((ask / mark - 1) * 100 + 0.5)) if mark else 0))
    q["tradeable"] = not q["reasons"]
    return q


def screen(tenor="monthly", collateral_usd=5000.0, otm_pct=10.0):
    """Which underlyings can carry a note right now. The offerable set is an
    output of the gates, not an allowlist; one bad asset never stops the screen.
    The underlyings are what Derive lists now."""
    def one(row):
        cur = row["underlying"]
        try:
            row = build_quote("cash_secured_put", cur, collateral_usd, tenor=tenor, otm_pct=otm_pct)
            row.pop("market", None)
            return row
        except Exception as exc:  # noqa: BLE001
            return {"underlying": cur, "tradeable": False, "reasons": [str(exc)]}

    return in_parallel(one, listed())


def shown(out):
    """What a command prints: a quote as indented JSON; a listing (`markets`, `chain`, `screen`) one
    row per line, so its 18 to 60 rows are that many lines and none is cut off the reader's screen.
    Layout only: every row keeps every field."""
    out = tidy(out)
    if isinstance(out, list):
        return "[\n%s\n]" % ",\n".join(json.dumps(row) for row in out)
    return json.dumps(out, indent=2)


def chain_rows(underlying, tenor, opt_type, on=None):
    """One expiry's strikes, each row naming it: never the venue's whole list of expiries."""
    expiry, chain, tickers = load_chain(underlying.strip().upper(), opt_type, tenor, time.time(), on)
    rows = []
    for i in sorted(chain, key=lambda x: num(x["option_details"]["strike"])):
        t = tickers[i["instrument_name"]]
        op = t.get("option_pricing") or {}
        rows.append({
            "instrument": i["instrument_name"],
            "expiry": iso(expiry),
            "strike": num(i["option_details"]["strike"]),
            "bid": num(t.get("b")), "bid_size": num(t.get("B")),
            "ask": num(t.get("a")), "ask_size": num(t.get("A")), "mark": num(t.get("M")),
            "bid_iv_pct": rnd(num(op.get("bi")) * 100, 2),
            "ask_iv_pct": rnd(num(op.get("ai")) * 100, 2),
            "mark_iv_pct": rnd(num(op.get("i")) * 100, 2),
            "delta": rnd(num(op.get("d")), 4),
        })
    return rows


def tidy(v):
    """2300.0 -> 2300, so a number reads back the way a person writes it."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: tidy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [tidy(x) for x in v]
    return v


def utc_day(text):
    try:
        return datetime.datetime.strptime(text.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date like 2026-10-30" % text)


def safeguard_list(text):
    named = [s for s in text.lower().split(",") if s]
    unknown = [s for s in named if s not in SAFEGUARDS]
    if not named or unknown:
        raise argparse.ArgumentTypeError("--waive takes %s, comma-separated" % ", ".join(SAFEGUARDS))
    return tuple(named)


def apply_risk(p, a, flags):
    own = (a.min_below_pct, a.max_delta, a.min_apr_pct)
    if a.roll is not None and (a.tenor is not None or a.expiry is not None):
        p.error("--roll sets the expiry itself: leave out --tenor and --expiry")
    named_pct = a.collateral_pct
    try:
        a.collateral_pct = FULL_COVER_PCT if named_pct is None else checked_pct(named_pct)
    except ValueError as exc:
        p.error(str(exc))
    if a.risk is None:
        if a.min_below_pct is not None or a.min_apr_pct is not None:
            p.error("--min-below-pct and --min-apr-pct go with --risk: the version they change")
        a.rule = None
        return
    clash = [f for f in flags if getattr(a, f.replace("-", "_"), None) is not None]
    if clash:
        p.error("--risk sets the tenor, the strike distance and the delta itself: leave out %s; the "
                "owner's own numbers go in --min-below-pct, --max-delta and --min-apr-pct"
                % ", ".join("--" + f for f in clash))
    try:
        a.rule = put_income_rule(a.risk, *own, roll=a.roll, collateral_pct=named_pct)
    except ValueError as exc:
        p.error(str(exc))
    a.tenor, a.otm_pct, a.max_delta = a.rule["tenor"], float(a.rule["min_below_pct"]), a.rule["max_delta"]
    a.roll = a.rule["roll"]


def run_quote(p, a):
    if a.risk is not None:
        if a.side != "sell" or a.product != "cash_secured_put":
            p.error("--risk goes with quote --side sell --product cash_secured_put")
    if a.roll is not None and (a.side != "sell" or a.product != "cash_secured_put"):
        p.error("--roll goes with quote --side sell --product cash_secured_put")
    if a.collateral_pct is not None and (a.side != "sell" or a.product != "cash_secured_put"):
        p.error("--collateral-pct goes with quote --side sell --product cash_secured_put")
    apply_risk(p, a, ("tenor", "otm-pct", "delta", "strike"))
    out = offer_rfq(build_asked_quote(p, a))
    if a.rule is not None:
        chosen = a.rule
        apr = out.get("apr_pct")
        out["strategy"] = {"name": "put-income", "risk": chosen["risk"], "based_on": chosen["based_on"],
                           "tenor": chosen["tenor"], "roll": chosen["roll"], "min_below_pct": chosen["min_below_pct"],
                           "max_delta": chosen["max_delta"], "min_apr_pct": chosen["min_apr_pct"],
                           "below_floor": apr is not None and apr < chosen["min_apr_pct"]}
        if chosen["collateral_pct"] != FULL_COVER_PCT:
            out["strategy"]["collateral_pct"] = chosen["collateral_pct"]
    return out


def size_arg(text):
    if str(text).strip().lower() == "min":
        return "min"
    try:
        return float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a size in the asset, or min")


def build_asked_quote(p, a):
    def need(*flags):
        missing = [f for f in flags if getattr(a, f) is None]
        if missing:
            p.error("quote --side %s needs %s" % (a.side, ", ".join(
                "--" + f.replace("_", "-") for f in missing)))

    if a.size == "min" and a.side != "buy":
        p.error("--size min goes with quote --side buy: the smallest size Derive lists")
    if a.limit_share is not None and (a.side not in ("buy", "sell") or not 0 < a.limit_share <= 10):
        p.error("--limit-share goes with quote --side buy or sell, a share of the book above 0 (0.5 is half)")
    if a.side == "close":
        need("instrument", "size")
        return build_close_quote(a.instrument, a.size, a.waive)
    if a.side == "buyback":
        need("instrument", "size")
        return build_buyback_quote(a.instrument, a.size, a.premium_received)
    need("product", "underlying")
    if a.side == "buy":
        if (a.budget is None) == (a.size is None):
            p.error("quote --side buy takes one of --budget or --size")
        if a.product not in ("call", "put"):
            p.error("quote --side buy takes --product call or put")
        otm = 5.0 if a.otm_pct is None else a.otm_pct
        if a.max_cost is not None and not 0 < a.max_cost <= (a.budget or a.max_cost):
            p.error("--max-cost is above 0 and never over --budget")
        return build_buy_quote(a.product, a.underlying, a.budget, a.tenor or "monthly", otm, a.delta, a.size, a.expiry,
                               a.strike, a.waive, a.max_cost, a.limit_share)
    need("collateral")
    if a.product not in ("cash_secured_put", "covered_call"):
        p.error("quote --side sell takes --product cash_secured_put or covered_call")
    otm = 10.0 if a.otm_pct is None else a.otm_pct
    if a.max_delta is not None and (a.delta is not None or a.strike is not None):
        p.error("--max-delta goes with --otm-pct, never with --delta or --strike")
    return build_quote(a.product, a.underlying, a.collateral, a.tenor or "monthly", otm, a.delta, a.expiry,
                       a.strike, a.waive, a.max_delta, a.roll, collateral_pct=a.collateral_pct,
                       limit_share=a.limit_share)


def main(argv=None):
    p = argparse.ArgumentParser(prog="derive.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    sub.required = True

    s = sub.add_parser("screen", help="which underlyings can carry a note now")
    s.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    s.add_argument("--collateral", type=float, default=5000.0)
    s.add_argument("--otm-pct", type=float, default=10.0)

    q = sub.add_parser("quote", help="price one sell, buy, close or buy-back")
    q.add_argument("--side", default="sell", choices=["sell", "buy", "close", "buyback"])
    q.add_argument("--product", choices=["cash_secured_put", "covered_call", "call", "put"])
    q.add_argument("--underlying")
    q.add_argument("--collateral", type=float, help="sell: USD to lock")
    q.add_argument("--budget", type=float, help="buy: the most to spend, fees included")
    q.add_argument("--max-cost", type=float, default=None,
                   help="buy: the owner's own ceiling, fees included, in place of max_cost_usd")
    q.add_argument("--instrument", help="close, buyback: the option held")
    q.add_argument("--size", type=size_arg,
                   help="close, buyback: contracts; buy: exact contracts instead of --budget, or `min` for the "
                        "smallest Derive lists (\"the smallest\")")
    q.add_argument("--limit-share", type=float, default=None,
                   help="a resting order's price said against the book: this share of the ask (buy) or bid "
                        "(sell), on the tick, e.g. 0.5 for \"half of what it costs now\"")
    q.add_argument("--premium-received", type=float,
                   help="buyback: what the note brought in, for the result")
    q.add_argument("--tenor", default=None, choices=sorted(TENOR_DAYS))
    q.add_argument("--roll", choices=sorted(ROLL_PERIODS), default=None,
                   help="sell a cash-secured put on the owner's own roll (daily, weekly or monthly) "
                        "in place of --tenor; alone or with --risk, never with --tenor or --expiry")
    q.add_argument("--risk", choices=sorted(STRATEGIES), default=None,
                   help="sell a cash-secured put by a put-income version's rule (duty.md); never with "
                        "--tenor, --otm-pct, --delta or --strike")
    q.add_argument("--waive", type=safeguard_list, default=(),
                   help="sell, buy, close: safeguards the owner chose to trade past (%s)" % ",".join(SAFEGUARDS))
    rule = q.add_mutually_exclusive_group()
    rule.add_argument("--otm-pct", type=float, default=None,
                      help="strike this far out of the money (sell 10, buy 5 by default)")
    rule.add_argument("--delta", type=float, default=None)
    rule.add_argument("--strike", type=float, default=None,
                      help="the strike the owner named, exactly; refused if the expiry does not list it")
    q.add_argument("--max-delta", type=float, default=None,
                   help="sell, with --otm-pct: the strike nearest spot at least that far out of the "
                        "money whose delta is at most this, with a bid (put income, duty.md)")

    m = sub.add_parser("minimum", help="the smallest cash-secured put, before the owner names an amount")
    m.add_argument("--underlying", required=True)
    m.add_argument("--tenor", default=None, choices=sorted(TENOR_DAYS))
    m.add_argument("--roll", choices=sorted(ROLL_PERIODS), default=None,
                   help="the owner's own roll (daily, weekly or monthly) in place of --tenor; "
                        "never with --tenor or --expiry")
    m.add_argument("--risk", choices=sorted(STRATEGIES), default=None,
                   help="a put-income version's tenor and strike rule; never with --tenor or --strike")
    m.add_argument("--max-delta", type=float, default=None, help="with --risk: the owner's own delta cap")
    m.add_argument("--strike", type=float, default=None,
                   help="the strike the owner named, exactly; refused if the expiry does not list it")

    c = sub.add_parser("chain", help="one expiry's strikes, with the book; "
                                     "without --underlying, every underlying listed")
    c.add_argument("--underlying")
    c.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    c.add_argument("--type", default="P", choices=["P", "C"])
    for sp in (q, m):
        sp.add_argument("--min-below-pct", type=float, default=None,
                        help="with --risk: the owner's own least distance below the price, in %%%% (%g to %g)"
                             % OWN_LIMITS["min_below_pct"][:2])
        sp.add_argument("--min-apr-pct", type=float, default=None,
                        help="with --risk: the owner's own yearly floor, in %%%% (%g to %g)"
                             % OWN_LIMITS["min_apr_pct"][:2])
        sp.add_argument("--collateral-pct", type=float, default=None,
                        help="sell a put: the USDC posted as a share of strike x size, %g to %g (100, full "
                             "cover, when left out); under 100, at least Derive's margin x %g"
                             % (OWN_LIMITS["collateral_pct"][:2] + (MARGIN_BUFFER,)))
    for sp in (q, m, c):
        sp.add_argument("--expiry", type=utc_day, default=None,
                        help="YYYY-MM-DD (UTC): that day's expiry instead of the tenor's")

    for sp in (s, q, m, c):
        # options-trading's flag, still accepted from a duty filed before this skill.
        sp.add_argument("--venue", default="derive", choices=["derive"], help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    PLATFORM["rate"] = platform_rate() if a.cmd in ("quote", "screen") else 0.0

    if a.cmd == "screen":
        out = screen(a.tenor, a.collateral, a.otm_pct)
    elif a.cmd == "quote":
        out = run_quote(p, a)
    elif a.cmd == "minimum":
        a.otm_pct = 10.0
        if a.risk is None and a.max_delta is not None:
            p.error("minimum --max-delta goes with --risk: the version it changes")
        apply_risk(p, a, ("tenor", "strike"))
        out = build_minimum(a.underlying, a.tenor or "monthly", a.otm_pct, on=a.expiry, strike=a.strike,
                            max_delta=a.max_delta, roll=a.roll, collateral_pct=a.collateral_pct)
    elif a.underlying:
        out = chain_rows(a.underlying, a.tenor, a.type, a.expiry)
    else:
        out = listed()
    print(shown(out))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - one line for the skill to read
        print("error: %s" % exc, file=sys.stderr)
        sys.exit(1)
