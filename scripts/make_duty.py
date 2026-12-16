#!/usr/bin/env python3
"""Builds a duty that trades options (references/duty.md), so nothing is retyped.

It copies scripts/duty_program.py, puts the duty's own trigger() and order() into it,
saves the program in the workspace and prints the whole `duty_create` payload: the
title, the timer, the status lines, the settings and what funds it. A duty that trades
always runs from its own Butler wallet, funded by one card. Stdlib only, no network, no
secret; it files nothing and moves nothing.

  python3 make_duty.py --name 'ETH puts below $1,500' --spec '<the owner ask>' \\
      --wallet-label eth-puts --set-aside 1000 --need 750 --times 1 \\
      --every 300 --rule ~/duties/eth-puts/rule.py --param STRIKE=1500 --param SIZE=0.5

  python3 make_duty.py --name 'Derive ETH put income' --spec '<the owner ask>' --preset put-income \\
      --risk conservative --wallet-label eth-put-income --set-aside 5000 --need 150 \\
      --end-at 2027-02-23 --max-loss 500 --param UNDERLYING=ETH

`--preset put-income` is a rule this script holds (PUT_INCOME): a put sold whenever nothing is open,
by the strategy table's numbers for --risk conservative or aggressive, with any the owner named in
their place (--min-below-pct, --max-delta, --min-apr-pct, each inside quote.py's OWN_LIMITS), pinned
into the duty, with everything sent back to the AI Wallet at the end. It rolls weekly unless the
owner names --roll daily, weekly or monthly (quote.py's ROLL_PERIODS); ROLLS counts the rolls to
--end-at, for wording only.

Exit 0: one JSON object on stdout. Exit 2: the request cannot be built, with why on
stderr.
"""

import argparse
import ast
import datetime
import json
import math
import os
import re
import sys
import time
import types

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from quote import OWN_LIMITS, ROLL_PERIODS, STRATEGIES, checked_pct, put_income_rule
PROGRAM = os.path.join(HERE, "duty_program.py")
SKILL_MD = os.path.join(HERE, "..", "SKILL.md")
DERIVE_PY = os.path.join(HERE, "derive.py")
RULE = re.compile(r"# >>> rule.*?# <<< rule\n", re.S)
NAME_MAX = 38
MIN_VENUE_DEPOSIT = 11


def swap(code, old, new):
    if code.count(old + "  #") + code.count(old + "\n") != 1:
        raise Refused("duty_program.py has lost the line %r; reinstall the skill" % old)
    return re.sub(re.escape(old) + r"(  #.*)?\n", lambda _: new + "\n", code, count=1)


def with_bridge(usd):
    """What to send for `usd` to arrive: 2% for the bridge, at most $2, rounded up."""
    return math.ceil(usd + min(usd * 0.02, 2))


OWN_SETTINGS = ("NAME", "ALLOCATION_USD", "NEED_USD", "TIMES", "WEEKS", "ROLL", "ROLLS", "DERIVE_PY",
                "END_AT", "MAX_LOSS_USD", "WITHDRAW_ON_FINISH", "WALLET_LABEL", "STOP",
                "STRATEGY", "RISK", "MIN_BELOW_PCT", "MAX_DELTA", "MIN_APR_PCT", "REPORTS_OWN_POSITIONS",
                "SKILL_VERSION", "CLOSE_INSTRUMENT", "CLOSE_MAX_COST", "COLLATERAL_PCT")
PROGRAM_PARTS = {"script", "own_wallet", "own", "trade", "read_account", "say", "quote", "free_on_venue",
                 "held", "move_in", "short", "missed", "follow_up", "stop_reason", "loss_check",
                 "wallet_cash", "wallet_home", "depositing", "done_home", "finish", "run_hook", "observe_notes",
                 "clock", "holding_status", "owner_close", "margin_watch"}
STATUS = {
    "moving": "Moving ${amount} to {venue}",
    "setting_up": "Setting up: ${free} of ${allocation} on {venue}",
    "unfunded": "Waiting for its funding card",
    "watching": "{seen} · ${free} free on {venue}",
    "short": "Looks ${gap} short on {venue} · it still tries, {venue} decides",
    "placed": "Placed: {order} · waiting on {venue}",
    "retrying": "{seen} · not placed yet, trying again",
    "unreadable": "Couldn't read the options account · retrying",
    "finishing": "Finishing: waiting for {venue} to settle",
    "home": "Finishing: bringing its money home",
    "holding": "{count} · {put} · {pnl}",
    "on_hold": "On hold: {why} · retry {retry}",
    "margin_low": "Under {venue}'s margin · top up ${gap} or buy back",
    "closing": "Buying back {order} · waiting on {venue}",
    "closed_out": "Closed out by {venue} · finishing",
}

PUT_INCOME = '''UNDERLYING = str(P["UNDERLYING"]).upper()
ROLL = str(P["ROLL"])
BELOW = float(P.get("MIN_BELOW_PCT", 10))
ODDS = float(P.get("MAX_DELTA", 0.10))
FLOOR = float(P.get("MIN_APR_PCT", 8))
RISK_NAME = str(P.get("RISK") or "").capitalize().replace("Custom", "your own limits")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
WEEKDAYS = ("Thu", "Fri", "Sat", "Sun", "Mon", "Tue", "Wed")
WEEKDAYS_FULL = ("Thursday", "Friday", "Saturday", "Sunday", "Monday", "Tuesday", "Wednesday")
SETTLE_GRACE = 20 * 60
LATE = 6 * 3600
ALERT_WITHIN = 48 * 3600
ALERT_BAND = 3 / 100


def expiry_of(name):
    try:
        day = str(name).split("-")[1]
        y, m, d = int(day[:4]), int(day[4:6]), int(day[6:8])
    except (IndexError, ValueError):
        return 0
    y -= m <= 2
    era, yoe = y // 400, y % 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    days = era * 146097 + yoe * 365 + yoe // 4 - yoe // 100 + doy - 719468
    return days * 86400 + 8 * 3600


def strike_of(name):
    try:
        return float(str(name).split("-")[2].replace("_", "."))
    except (IndexError, ValueError):
        return 0.0


def usd(x):
    x = abs(round(x, 2))
    return "$" + (format(x, ",.0f") if abs(x - round(x)) < 0.005 else format(x, ",.2f"))


def signed(x):
    return ("-" if round(x, 2) < 0 else "+") + usd(x)


def day_month(name):
    day = str(name).split("-")[1]
    return int(day[6:]), MONTHS[int(day[4:6]) - 1]


def put_line(name):
    try:
        return "$%s put, %d %s" % (format(strike_of(name), ",.0f"), *day_month(name))
    except (ValueError, IndexError):
        return str(name)


def put_to(name):
    try:
        return "$%s put to %d %s" % (format(strike_of(name), ",.0f"), *day_month(name))
    except (ValueError, IndexError):
        return str(name)


def stamp(name):
    try:
        return "%s %d %s 08:00 UTC" % (WEEKDAYS[(expiry_of(name) // 86400) % 7], *day_month(name))
    except (ValueError, IndexError):
        return str(name)


def figure(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def book():
    b = dict(S.get("pi") or {})
    for key, zero in (("open", {}), ("done", []), ("premium", 0.0), ("fees", 0.0), ("paid", 0.0),
                      ("bought", 0.0), ("kept", 0), ("owed", 0), ("closed", 0), ("since", 0), ("closed_out", 0)):
        b.setdefault(key, zero)
    return b


def keep(b):
    S["pi"] = b


def realised(b):
    return b["premium"] - b["fees"] - b["paid"] - b["bought"]


def weeks_done(b):
    return b["kept"] + b["owed"] + b["closed"]


def winding_down():
    return bool(S.get("finishing") or STOP or stop_reason())


def next_window():
    now = time.time()
    days = int(now // 86400)
    daily = ROLL == "daily"
    at = (days + (0 if daily else (4 - (days + 3) % 7) % 7)) * 86400 + 8 * 3600 + 20 * 60
    return at if at > now else at + (1 if daily else 7) * 86400


def trigger():
    positions = held()
    if positions is None:
        return False, "Its account unread"
    if positions:
        S["ar_expiry"] = max(expiry_of(row.get("instrument")) for row in positions)
        return False, "Holding " + put_line(positions[0].get("instrument"))
    if not tick.reached(S.get("pi_pause", 0)):
        return False, "Paused after your close"
    if float(ACCOUNT.get("lockedForPutsUsd") or 0) > 0 or not tick.reached(S.get("ar_expiry", 0) + SETTLE_GRACE):
        return False, "Its last put is settling"
    if time.time() - S.get("traded_at", 0) < 900:
        return False, "Its new put is on its way"
    return True, "nothing open, so the next put is due"


def skip_roll(why, note):
    S["hold"] = {"why": why, "note": note}
    return None, note


def order():
    free = free_on_venue()
    if not free:
        return None, "its free USDC unread"
    part = ["--collateral-pct", "%g" % PCT] if PCT < 100 else []
    q = quote("quote", "--product", "cash_secured_put", "--underlying", UNDERLYING,
              "--collateral", "%.2f" % free, "--roll", ROLL,
              "--otm-pct", "%g" % BELOW, "--max-delta", "%g" % ODDS, *part)
    if q.get("error"):
        return None, "the quote failed (%s)" % q["error"]
    if not q.get("tradeable") or q.get("waivable"):
        reasons = list(q.get("reasons") or []) + [x.get("text") for x in q.get("safeguards") or [] if x.get("text")]
        text = str(reasons[0] if reasons else "the quote is not tradeable now").strip().rstrip(".")
        return skip_roll("no tradeable quote", "%s is on hold: %s. Nothing is locked; I keep checking "
                    "and sell when it can." % (WORDS["this_put"], text))
    apr = figure(q.get("apr_pct"))
    if apr < FLOOR:
        return skip_roll("low premium", "%s is on hold: the rule's put pays %d%% a year, under the "
                    "%g%% floor. Nothing is locked; I keep checking and sell when it pays more." % (
                        WORDS["this_put"], round(apr), FLOOR))
    S.pop("hold", None)
    return (["open", "--instrument", q["instrument"], "--size", "%g" % q["size"],
             "--min-premium", "%g" % q["min_premium_usd"],
             "--max-collateral", "%g" % q["collateral"]["amount"], *part],
            "sell %g %s %s for at least $%s, about %d%% a year" % (
                q["size"], UNDERLYING, put_line(q["instrument"]),
                format(q["min_premium_usd"], ",.2f"), round(apr)))


def next_put(exp):
    if winding_down():
        return ""
    minutes = round((exp + SETTLE_GRACE - time.time()) / 60)
    if minutes >= 1:
        return " The next put sells in about %d minutes." % minutes
    return " The next put sells at the next check."


def settled(b, name, entry, price, exp):
    k, size = strike_of(name), entry["size"]
    owed = round(max(k - price, 0.0) * size, 2)
    b["paid"] += owed
    b["done"] = b["done"] + [name]
    del b["open"][name]
    b["owed" if owed > 0 else "kept"] += 1
    total = realised(b)
    head = "%s %d: %s settled at $%s, " % (WORDS["unit"], entry["week"], UNDERLYING, format(price, ",.0f"))
    if owed <= 0:
        text = head + "%s your %s put. You kept %s. So far: %s on %s (%d of %d %s kept).%s" % (
            "above" if price > k else "at", usd(k), usd(entry["net"]), signed(total), usd(ALLOCATION),
            b["kept"], weeks_done(b), WORDS["units"], next_put(exp))
        return text, "%s put kept %s" % (UNDERLYING, usd(entry["net"]))
    tail = []
    if MAX_LOSS and -total >= MAX_LOSS:
        tail.append("Loss limit %s reached, so no new puts after a final check" % usd(MAX_LOSS))
    else:
        if MAX_LOSS:
            tail.append("Loss limit %s" % usd(MAX_LOSS))
        if not winding_down():
            tail.append("the next put sells with %s" % usd(ALLOCATION + total))
    text = head + ("under your %s put. You paid %s in cash (%g %s x %s); after the %s premium, %s is %s. "
                   "So far: %s. Derive settles in cash: you hold USDC, not %s.%s") % (
        usd(k), usd(owed), size, UNDERLYING, usd(k - price), usd(entry["net"]), WORDS["this"],
        signed(entry["net"] - owed),
        signed(total), UNDERLYING, (" " + "; ".join(tail) + ".") if tail else "")
    return text, "%s put paid out %s" % (UNDERLYING, usd(owed))


def observe():
    b = book()
    now = time.time()
    notes = []
    positions = held()
    rows = {r.get("instrument"): r for r in positions or [] if float(r.get("size") or 0) < 0}
    for name, row in rows.items():
        if name not in b["open"] and name not in b["done"]:
            net = figure(row.get("costUsd"))
            b["open"][name] = {"size": abs(float(row.get("size") or 0)), "net": net, "fee": 0.0, "gross": net,
                               "week": S.get("done", 0)}
            b["premium"] += net
            b["since"] = b["since"] or now
    for name, entry in list(b["open"].items()):
        exp = expiry_of(name)
        if not exp:
            continue
        if PCT < 100 and name in rows:
            entry["seen"] = True
        mine = name in S.get("closed", [])
        if PCT < 100 and entry.get("seen") and positions is not None and now < exp and not mine and (
                name not in rows or abs(float(rows[name].get("size") or 0)) < entry["size"] - 1e-9):
            by_derive = name in S.get("closed_out_names", [])
            if not by_derive and name not in S.get("closed_by_owner", []):
                continue
            if name in rows:
                entry["size"] = abs(float(rows[name].get("size") or 0))
            else:
                del b["open"][name]
                b["done"] = b["done"] + [name]
                b["closed_out" if by_derive else "closed"] += 1
            continue
        if now >= exp:
            price = figure(quote("settlement", "--instrument", name).get("price"))
            if price > 0:
                notes.append(settled(b, name, entry, price, exp))
            elif now - exp >= LATE and not entry.get("late"):
                entry["late"] = True
                notes.append(("%s %d: Derive has not published %s's settlement price for your %s put yet. "
                              "Nothing is asked of you; I report the result when it is out." % (
                                  WORDS["unit"], entry["week"], UNDERLYING, usd(strike_of(name))),
                              "%s put: settlement is late" % UNDERLYING))
        elif name in rows and 0 < exp - now <= ALERT_WITHIN and not entry.get("alerted"):
            spot, k = figure(quote("ticker", "--instrument", name).get("index")), strike_of(name)
            if spot > 0 and spot <= k * (1 + ALERT_BAND):
                entry["alerted"] = True
                gap = round(abs(spot / k - 1) * 100)
                locked = format(k * entry["size"], ",.0f")
                source = "the $%s locked" % locked
                if PCT < 100:
                    source = ("the $%s it holds on Derive (posted at %g%% of the strike, so Derive may close it "
                              "out first)" % (format(figure(ACCOUNT.get("usdc")), ",.0f"), PCT))
                when = WEEKDAYS_FULL[(exp // 86400) % 7] + " 08:00 UTC"
                if spot >= k:
                    text = ("%s is $%s, %d%% above your %s put that settles %s. Below it, you pay the difference "
                            "from %s." % (UNDERLYING, format(spot, ",.0f"), gap, usd(k), when, source))
                else:
                    text = ("%s is $%s, %d%% below your %s put that settles %s. You pay the difference from "
                            "%s." % (UNDERLYING, format(spot, ",.0f"), gap, usd(k), when, source))
                notes.append((text + " I'm holding it to expiry; ask me if you'd rather buy it back now.",
                              "%s is near your put's strike" % UNDERLYING))
    keep(b)
    return notes


def opened(argv, answer, name):
    b = book()
    asked = figure(argv[argv.index("--size") + 1]) if "--size" in argv else 0.0
    size = figure(answer.get("filled_size")) or asked
    fee = figure(answer.get("fee_usd"))
    net = figure(answer.get("net_usd"))
    gross = figure(answer.get("premium_usd")) or net + fee
    net = net or gross - fee
    week = S.get("done", 0)
    entry = b["open"].get(name)
    if entry:
        entry.update(size=entry["size"] + size, net=entry["net"] + net, fee=entry["fee"] + fee,
                     gross=entry["gross"] + gross)
    else:
        b["open"][name] = {"size": size, "net": net, "fee": fee, "gross": gross, "week": week}
    b["premium"] += gross
    b["fees"] += fee
    b["since"] = b["since"] or time.time()
    keep(b)
    own_fee = answer.get("platform_fee_usd")
    if own_fee is None:
        fees = " after %s in fees" % usd(fee)
    elif figure(own_fee) > 0:
        fees = " after %s in fees (Derive's %s, Virtuals platform fee %s)" % (
            usd(fee), usd(figure(answer.get("venue_fee_usd"))), usd(figure(own_fee)))
    else:
        fees = " after %s in fees (Derive's; no Virtuals platform fee)" % usd(fee)
    part = "" if not asked or size >= asked - 1e-9 else " Only %g of the %g asked for filled." % (size, asked)
    if week <= 1:
        return ("%s %d: sold %g %s %s, expiring %s, for %s%s. If %s ends below %s you pay the difference in "
                "cash.%s" % (WORDS["unit"], week, size, UNDERLYING, usd(strike_of(name)) + " put", stamp(name), usd(net), fees,
                             UNDERLYING, usd(strike_of(name)), part))
    return "%s %d: rolled into the %s for %s after fees.%s" % (WORDS["unit"], week, put_to(name), usd(net), part)


def closed(answer, name):
    b = book()
    cost = figure(answer.get("total_cost_usd"))
    entry = b["open"].pop(name, None)
    b["bought"] += cost
    b["closed"] += 1
    b["done"] = b["done"] + [name]
    S["pi_pause"] = next_window()
    keep(b)
    brought = " (it brought in %s)" % usd(entry["net"]) if entry else ""
    result = ": %s on it" % signed(entry["net"] - cost) if entry else ""
    return ("Bought back your %s put for %s%s%s. No new put until %s 08:20 UTC unless you stop me." % (
        usd(strike_of(name)), usd(cost), brought, result, WEEKDAYS_FULL[(S["pi_pause"] // 86400) % 7]))


def receipt(argv, answer):
    name = argv[argv.index("--instrument") + 1] if argv and "--instrument" in argv else ""
    if argv and argv[0] == "open":
        return opened(argv, answer, name)
    if argv and argv[0] == "close":
        return closed(answer, name)
    return None


def ready(free):
    bevo.log("%s %s, pinned by derive-xyz %s" % (P.get("STRATEGY"), P.get("RISK"), P.get("SKILL_VERSION")))
    return "Derive %s puts · %s: $%s is on Derive. Selling the first put now." % (
        UNDERLYING, RISK_NAME, format(free, ",.0f"))


def winding(reason):
    positions = held()
    leads = {"you stopped it": "You stopped it: no new puts.",
             "it reached its end date": "It reached its end date: no new puts."}
    base = S.get("deposited") or ALLOCATION
    free = float(ACCOUNT.get("freeForNewPutsUsd") or 0) if ACCOUNT.get("exists") else 0.0
    locked = float(ACCOUNT.get("lockedForPutsUsd") or 0)
    if reason.startswith("its losses reached"):
        lead = "Losses reached %s, past your %s limit: no new puts." % (usd(max(base - free - locked, 0)), usd(MAX_LOSS))
    else:
        lead = leads.get(reason, "That was the last put planned: no new puts.")
    if positions is None:
        rest = "Once what is open has settled, everything goes home."
    elif positions:
        rest = "Your %s is still open; once it settles, everything goes home." % put_to(positions[0].get("instrument"))
    else:
        rest = "Nothing is open; sending %s home." % usd(free)
    return lead + " " + rest


def wrapped(reason, cash):
    b = book()
    weeks = weeks_done(b)
    if cash is None:
        sent = "Everything that was left went back to your AI Wallet."
    elif cash < 2:
        sent = "Nothing was left to send home."
    else:
        sent = "%s went back to your AI Wallet." % usd(cash)
    if not weeks:
        return "No put settled. " + sent
    early = ", %d closed early" % b["closed"] if b["closed"] else ""
    bought = ", bought back %s" % usd(b["bought"]) if b["bought"] else ""
    pace = ""
    days = (time.time() - b["since"]) / 86400 if b["since"] else 0
    if weeks >= WORDS["pace_after"] and days >= 1 and ALLOCATION:
        pace = ", about %d%% a year at that pace" % round(realised(b) / ALLOCATION * 365 / days * 100)
    return "%d %s: %d kept, %d paid out%s. Premium %s, paid %s%s, fees %s: %s%s. %s" % (
        weeks, WORDS["unit"].lower() if weeks == 1 else WORDS["units"], b["kept"], b["owed"], early, usd(b["premium"]), usd(b["paid"]), bought,
        usd(b["fees"]), signed(realised(b)), pace, sent)
'''
PRESETS = {"put-income": PUT_INCOME}


class Refused(Exception):
    pass


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def check_rule(source):
    """The rule file is Python that defines trigger() and order(), and quotes with quote()."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise Refused("the rule file is not valid Python: line %s: %s" % (exc.lineno, exc.msg))
    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for name in ("trigger", "order"):
        if name not in defined:
            raise Refused("the rule file defines no %s()" % name)
    fixed = defined & PROGRAM_PARTS
    if fixed:
        raise Refused("the rule file redefines %s; write only trigger() and order() (and helpers of "
                      "your own)" % ", ".join(sorted(fixed)))
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    if "quote" not in calls:
        raise Refused("order() must price the trade now with quote(...), the helper's own figures")
    for verb, bounds in (("open", ("--min-premium", "--max-collateral")), ("buy", ("--max-cost",))):
        if '"%s"' % verb in source or "'%s'" % verb in source:
            for flag in bounds:
                if flag not in source:
                    raise Refused("order() files `%s` without %s: every order carries the bound "
                                  "from its quote" % (verb, flag))
    if not any('"%s"' % v in source or "'%s'" % v in source for v in ("open", "buy", "close")):
        raise Refused("order() returns no `open`, `buy` or `close` argv")
    for clock in ("tm_hour", "tm_wday", "tm_mday", ".hour", ".weekday(", "strftime("):
        if clock in source:
            raise Refused("the rule reads the clock with `%s`, which the agent refuses under this "
                          "timer: compare timestamps (time.time() against an epoch, or an anchor "
                          "plus whole periods), as duty.md's schedule does" % clock)
    for banned, why in (("--limit", "a duty takes the order book or an RFQ at the quote's bound"),
                        ("--min-price", "a resting order is filed from chat (resting.md)"),
                        ("--max-price", "a resting order is filed from chat (resting.md)"),
                        ("derive.py", "call quote(...), never the helper by a path"),
                        ("quote.py", "call quote(...), never the helper by a path"),
                        ("python3", "call quote(...), never python3"),
                        ("bevo.notify", "the program sends the notes; return the line to say"),
                        ("bevo.status", "the program writes the status; return what trigger() saw"),
                        ("bevo.done", "the program stops itself"),
                        ("bevo-wallet", "the program sends the money home itself (--withdraw-on-finish)"),
                        ("idempotency", "the program adds the key; order() returns the argv without one")):
        if banned in source:
            raise Refused("the rule file has `%s`: %s" % (banned, why))


def part_collateral_refusal(a, rule):
    """Why a duty posting part collateral cannot be built, or None: the owner's ask must name the share
    ("30%"), and a rule of its own must pass --collateral-pct on its open."""
    pct = a.collateral_pct
    if pct is None or pct >= 100:
        return None
    if not re.search(r"(?<![\d.])%s\s*%%" % re.escape("%g" % pct), a.spec):
        return ("--collateral-pct %g posts part collateral: --spec must carry the owner's own words naming it "
                "(\"%g%%\"), said after the warning that Derive may close it out" % (pct, pct))
    if not a.preset and "--collateral-pct" not in rule:
        return "order() opens without --collateral-pct while the duty posts %g%%: pass it to quote and open" % pct
    return None


def try_trigger(rule, params):
    """Runs trigger() once against stand-ins: it must answer (True or False, a line to say).
    A rule that cannot run on stand-in figures is left to its first real run."""
    stand_in = types.SimpleNamespace(read=lambda *a, **k: {}, BevoError=Exception,
                                     balance=lambda: types.SimpleNamespace(cash_usd=0.0))
    scope = {"P": dict(params), "S": {}, "time": time, "math": math, "json": json, "bevo": stand_in,
             "quote": lambda *a: {"spot": 1.0, "error": "a stand-in"}}
    try:
        exec(compile(rule, "rule.py", "exec"), scope)
        answer = scope["trigger"]()
    except Exception:
        return
    if not (isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[0], bool)
            and isinstance(answer[1], str) and answer[1].strip()):
        raise Refused("trigger() answered %r: it returns (True or False, \"what it saw\"), "
                      "True only at the moment to trade" % (answer,))


def setting(text):
    key, sep, raw = text.partition("=")
    if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
        raise Refused("--param takes KEY=VALUE with an UPPER_CASE key, got %r" % text)
    if key in OWN_SETTINGS:
        raise Refused("--param %s is set by this script's own flags" % key)
    try:
        return key, json.loads(raw)
    except ValueError:
        return key, raw


def skill_version():
    try:
        head = read(SKILL_MD).split("---")[1]
    except (OSError, IndexError):
        raise Refused("SKILL.md could not be read for its version; reinstall the skill")
    found = re.search(r"^version:\s*(\S+)", head, re.M)
    if not found:
        raise Refused("SKILL.md has no version line; reinstall the skill")
    return found.group(1)


def build(a):
    name = a.name.strip()
    if not name or len(name) > NAME_MAX:
        raise Refused("--name is the duty's title: 1 to %d characters, what it does and when "
                      "(got %d)" % (NAME_MAX, len(name)))
    for flag, text in (("--name", name), ("--spec", a.spec)):
        if re.search(r"(^|\s),\d{3}\b", text):
            raise Refused("%s reads %r: the shell ate a $ figure. Put --name and --spec in "
                          "single quotes" % (flag, text))
    rolls = None
    if a.preset == "put-income":
        a.times = 1
        rolls = 1
    elif a.times is None:
        a.times = 1
    if a.need <= 0 or a.set_aside <= 0 or a.times < 1:
        raise Refused("--need and --set-aside are dollars above 0, --times at least 1")
    if a.need > a.set_aside:
        raise Refused("one trade needs $%g, more than the $%g set aside: ask the owner for a "
                      "bigger total or a smaller trade" % (a.need, a.set_aside))
    if not (a.wallet_label or "").strip():
        raise Refused("--wallet-label is needed: the label `bevo-wallet create` gave its own wallet")
    if a.set_aside < MIN_VENUE_DEPOSIT:
        raise Refused("a duty that trades needs at least $%d set aside, Derive's minimum deposit; "
                      "for less, trade it in chat instead" % MIN_VENUE_DEPOSIT)
    if (a.risk or a.roll or a.min_below_pct is not None or a.max_delta is not None
            or a.min_apr_pct is not None) and a.preset != "put-income":
        raise Refused("--risk, --roll, --min-below-pct, --max-delta and --min-apr-pct go with "
                      "--preset put-income only")
    if a.preset == "put-income" and a.risk not in STRATEGIES:
        raise Refused("--preset put-income needs --risk conservative or aggressive: the version the owner "
                      "chose, which their own numbers change")
    if a.preset:
        if a.every != 300:
            raise Refused("--preset %s runs every 300 seconds: leave out --every" % a.preset)
        rule, a.withdraw_on_finish = PRESETS[a.preset], True
    else:
        try:
            rule = read(os.path.expanduser(a.rule))
        except OSError as exc:
            raise Refused("the rule file could not be read: %s" % exc)
    check_rule(rule)
    if a.collateral_pct is not None:
        try:
            a.collateral_pct = checked_pct(a.collateral_pct)
        except ValueError as exc:
            raise Refused(str(exc))
    why = part_collateral_refusal(a, rule)
    if why:
        raise Refused(why)
    if a.max_loss is not None and not 0 < a.max_loss <= a.set_aside:
        raise Refused("--max-loss is dollars above 0 and at most the $%g set aside" % a.set_aside)
    end_at = None
    if a.end_at:
        try:
            end_at = int(datetime.datetime.strptime(a.end_at, "%Y-%m-%d").replace(
                tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            raise Refused("--end-at is a date, YYYY-MM-DD, got %r" % a.end_at)
        if end_at <= time.time():
            raise Refused("--end-at %s has already passed" % a.end_at)

    extra = dict(setting(p) for p in a.param)
    pinned = {}
    if a.preset == "put-income":
        if not a.end_at or a.max_loss is None:
            raise Refused("--preset put-income needs --end-at and --max-loss: the owner's end date and "
                          "loss limit (duty.md offers 13 weeks and the version's share of the amount set aside)")
        if str(extra.get("UNDERLYING") or "").strip().upper() not in ("ETH", "BTC"):
            raise Refused("--preset put-income needs --param UNDERLYING=ETH (or BTC): the asset it "
                          "sells puts on")
        extra["UNDERLYING"] = str(extra["UNDERLYING"]).strip().upper()
        try:
            chosen = put_income_rule(a.risk, a.min_below_pct, a.max_delta, a.min_apr_pct, a.roll, a.collateral_pct)
        except ValueError as exc:
            raise Refused(str(exc))
        period = ROLL_PERIODS[chosen["roll"]]["period_days"] * 86400
        rolls = max(1, math.ceil((end_at - time.time()) / period))
        pinned = {"STRATEGY": "put-income", "RISK": chosen["risk"], "ROLL": chosen["roll"], "MIN_BELOW_PCT": chosen["min_below_pct"],
                  "MAX_DELTA": chosen["max_delta"], "MIN_APR_PCT": chosen["min_apr_pct"],
                  "COLLATERAL_PCT": chosen["collateral_pct"],
                  "REPORTS_OWN_POSITIONS": True, "SKILL_VERSION": skill_version()}
    elif a.collateral_pct is not None:
        pinned = {"COLLATERAL_PCT": a.collateral_pct}
    try_trigger(rule, {**pinned, **extra})

    program = read(PROGRAM)
    if len(RULE.findall(program)) != 1:
        raise Refused("duty_program.py has lost its rule marks; reinstall the skill")
    code = RULE.sub(lambda _: "# the rule\n" + rule.strip("\n") + "\n", program)
    if a.preset == "put-income":
        code = swap(code, 'TIMES = int(P.get("TIMES", 1))', "TIMES = 0")
        code = swap(code, 'ROLLS = int(P.get("ROLLS") or 0)', 'ROLLS = int(P["ROLLS"])')
    else:
        code = swap(code, 'ROLLS = int(P.get("ROLLS") or 0)', "ROLLS = 0")
    compile(code, "duty.py", "exec")

    # Letters only: the agent refuses a name carrying a figure that is one of its settings.
    slug = a.slug or re.sub(r"[^a-z]+", "-", name.lower()).strip("-")[:60] or "derive-duty"
    if not re.fullmatch(r"[a-z][a-z-]{1,63}", slug):
        raise Refused("--slug is lower-case letters and dashes, no figures")
    out_dir = os.path.expanduser(a.out or os.path.join("~", "duties", slug))
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "duty.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)

    params = {"NAME": name, "ALLOCATION_USD": a.set_aside,
              "NEED_USD": a.need, "DERIVE_PY": DERIVE_PY,
              "WALLET_LABEL": a.wallet_label}
    params["ROLLS" if rolls else "TIMES"] = rolls or a.times
    if end_at:
        params["END_AT"] = end_at
    if a.max_loss is not None:
        params["MAX_LOSS_USD"] = a.max_loss
    if a.withdraw_on_finish:
        params["WITHDRAW_ON_FINISH"] = True
    params.update(pinned)
    params.update(extra)
    timer = {"kind": "timer", "intervalSeconds": a.every}
    if a.times == 1 and not rolls:
        timer["untilDone"] = True
    payload = {
        "name": slug,
        "spec": a.spec,
        "title": "{NAME}",
        "movesFunds": True,
        "triggers": [timer],
        "spendBasis": {"perTrade": "NEED_USD", "times": "ROLLS" if rolls else "TIMES"},
        # Both as JSON text: that is the type the duty_create tool declares for them.
        "statusTemplate": json.dumps(STATUS, ensure_ascii=False),
        "params": json.dumps(params, ensure_ascii=False),
        "codePath": os.path.relpath(os.path.realpath(path), os.path.realpath(os.path.expanduser("~"))),
        "walletId": a.wallet_label,
        "fundUsdc": with_bridge(a.set_aside),
    }
    then = ("one funding card for $%d moves it to the duty's wallet; the duty deposits it on "
            "Derive itself and says when it is ready" % payload["fundUsdc"])
    return {"duty_create": payload, "saved": path, "say": then,
            "next": "pass `duty_create` to the duty_create tool exactly as printed, in one call: every "
                    "field as it is, codePath and params included. The program is written and tested: "
                    "never send `brief` (that asks the agent's coder for a different one), never send "
                    "`code`, never retype or leave out a field"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", required=True, help="its title, at most %d characters" % NAME_MAX)
    p.add_argument("--spec", required=True, help="the owner's ask, in their words")
    p.add_argument("--wallet", default="own", choices=("own",),
                   help="always its own wallet; accepted for older callers")
    p.add_argument("--wallet-label", required=True,
                   help="the label given to `bevo-wallet create` for its own wallet")
    p.add_argument("--set-aside", required=True, type=float, help="dollars the owner set aside in total")
    p.add_argument("--need", required=True, type=float, help="dollars one trade needs")
    p.add_argument("--times", type=int, default=None,
                   help="how many trades, then it stops (1); ignored by put-income, which stops on --end-at")
    p.add_argument("--venue", default="derive", choices=("derive",), help=argparse.SUPPRESS)
    p.add_argument("--every", type=int, default=300, choices=(60, 300),
                   help="seconds between runs: 60 for a set time, 300 for a price or a schedule")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--rule", help="the .py file with this duty's trigger() and order()")
    how.add_argument("--preset", choices=sorted(PRESETS),
                     help="a rule this script holds: put-income (duty.md)")
    p.add_argument("--risk", choices=sorted(STRATEGIES),
                   help="put-income: the version, conservative or aggressive")
    p.add_argument("--roll", choices=sorted(ROLL_PERIODS), default=None,
                   help="put-income: the owner's own roll, daily, weekly or monthly (weekly when left out)")
    p.add_argument("--min-below-pct", type=float, default=None,
                   help="put-income: the owner's own least distance below the price, in %%%% (%g to %g)"
                        % OWN_LIMITS["min_below_pct"][:2])
    p.add_argument("--max-delta", type=float, default=None,
                   help="put-income: the owner's own delta cap (%g to %g)" % OWN_LIMITS["max_delta"][:2])
    p.add_argument("--min-apr-pct", type=float, default=None,
                   help="put-income: the owner's own yearly floor, in %%%% (%g to %g)" % OWN_LIMITS["min_apr_pct"][:2])
    p.add_argument("--collateral-pct", type=float, default=None,
                   help="its puts' USDC as a share of strike x size, %g to %g (100, full cover, when left out); "
                        "under 100, --spec must name it and Derive may close a put out" % OWN_LIMITS["collateral_pct"][:2])
    p.add_argument("--param", action="append", default=[], metavar="KEY=VALUE",
                   help="one of the rule's figures, read from P in the rule; repeat it")
    p.add_argument("--end-at", help="YYYY-MM-DD: no new trade from that day (00:00 UTC) on")
    p.add_argument("--max-loss", type=float,
                   help="dollars: no new trade once this much of the amount set aside is gone")
    p.add_argument("--withdraw-on-finish", action="store_true",
                   help="at the end, let what it holds settle, then send everything back to "
                        "the AI Wallet (always on with --preset put-income)")
    p.add_argument("--slug", help="its name; made from --name when left out")
    p.add_argument("--out", help="where to save duty.py; ~/duties/<slug> when left out")
    a = p.parse_args(argv)
    try:
        print(json.dumps(build(a), indent=2, ensure_ascii=False))
    except Refused as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
