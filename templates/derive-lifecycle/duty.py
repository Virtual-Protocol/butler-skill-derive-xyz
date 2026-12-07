"""Watch every Derive option the owner holds, in every wallet, to its outcome.

One duty per owner, with nothing to set. It reads what the accounts hold, so it needs no
filing per trade: an option bought or sold from the chat, a resting order once it fills,
and a position a duty opened from a wallet of its own are all watched the same way. Two
moments matter and the owner should never have to ask about either:

    the day before   where the asset is, and which way the option is leaning
    settlement       what it paid or cost, or what they agreed to buy or sell

It only watches and reports: it runs no command that moves money, so it is filed as a duty
that moves no money and gets no pocket.

Where it looks, every run, with the derive-xyz skill's `derive.py account --full` (it never
files a card; an account Butler has no trading key for is unread, and changes nothing):

    the main wallet   its Derive account
    a Butler wallet   each Derive Platforms row (the skill's portfolio sync writes one per
                      wallet holding a Derive account) is one wallet's own account; it is
                      read with that wallet's address (`--wallet`, from `/wallets`)

What it remembers of a position is what the account said last: its size, and what it cost
or brought in (`costUsd`, fees included). A position gone before expiry on two reads in a
row was closed, and is dropped without a word: the close had its own notice. At expiry Derive
takes the position out of the account, so the outcome is told from what was last seen. An
account that cannot be read changes nothing.

Both prices are read straight from Derive with the skill's `derive.py`: the heads-up reads
Derive's own index for the option (`ticker`), the price it settles against, and the outcome
reads `settlement`. Derive settles in **cash**: an assigned put reduces USDC and hands over
no asset, and the duty says so.

A sold put filed as `derive-put-delivery` is that duty's to report: its name goes in EXCEPT,
and this duty leaves it alone.

Settings: HEADS_UP_HOURS, EXCEPT, DERIVE_SCRIPTS (optional).
"""

import bevo
import datetime
import json
import os
import re
import subprocess
import time

PARAMS = json.loads(os.environ.get("PARAMS", "{}"))

HEADS_UP_SECONDS = float(PARAMS.get("HEADS_UP_HOURS") or 24) * 3600
EXCEPT = {str(name).strip().upper() for name in PARAMS.get("EXCEPT") or []}

VENUE_NAMES = {"derive": "Derive"}
#: The derive-xyz skill's scripts, given at filing: a duty's HOME is its run directory.
SKILL = str(PARAMS.get("DERIVE_SCRIPTS") or "")
DERIVE_HOST = "derive.xyz"
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")

#: Settlement is published shortly after expiry, not at the stroke of it. Below this the
#: duty waits quietly rather than reporting a missing price as a problem.
SETTLE_GRACE_SECONDS = 20 * 60
#: Past this with still no price, say so out loud, once.
SETTLE_ALARM_SECONDS = 6 * 3600
#: A position missing on this many reads in a row, before expiry, was closed.
GONE_READS = 2

NAME_FORMS = {
    "derive": (re.compile(r"^([A-Z0-9]+)-(\d{8})-([0-9_]+)-([PC])$"), "%Y%m%d"),
}


def say(text):
    """`bevo.log()` on one line: an echoed error must not forge a log line."""
    bevo.log(" ".join(str(text).split()))


class Unreadable(Exception):
    """A venue could not be read. Never the same as "no price yet"."""


def skill(command, *args):
    """One `derive.py` command: its JSON answer, or Unreadable. `account` answers JSON even
    when Derive could not be read, and says why."""
    try:
        run = subprocess.run(["python3", os.path.join(SKILL, "derive.py"), command, *args],
                             capture_output=True, text=True, timeout=150, check=False)
        answer = json.loads(run.stdout) if (run.stdout or "").strip() else None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise Unreadable(str(exc))
    if not isinstance(answer, dict) or (command != "account" and run.returncode != 0):
        raise Unreadable(" ".join((run.stderr or "no answer").split())[-300:])
    return answer


def fmt(number):
    return ("%.8f" % float(number)).rstrip("0").rstrip(".")


def usd(number):
    return "$%s" % format(round(float(number), 2), ",.2f")


def price(number):
    """Prices are read aloud, so trim them to something a person says."""
    n = float(number)
    return "$%s" % format(round(n, 2 if n < 100 else 0), ",.2f" if n < 100 else ",.0f")


def parse_name(venue, name):
    """(underlying, expiry, strike, kind) from the venue's own name, or None.

    Only a fallback: the account's row states each of them. The name gives the day at
    08:00 UTC, when every Derive option expires.
    """
    form = NAME_FORMS.get(venue)
    found = form[0].match(name) if form else None
    if not found:
        return None
    underlying, day, strike, kind = found.groups()
    try:
        # Pinned to UTC: read in a DST zone this is an hour out.
        moment = datetime.datetime.strptime(day.title() + " 08:00", form[1] + " %H:%M")
    except ValueError:
        return None
    expiry = int(moment.replace(tzinfo=datetime.timezone.utc).timestamp())
    return underlying, expiry, float(strike.replace("_", ".")), kind


def record(venue, wallet, where, row):
    """What is remembered of one position, or None for a row that is not an option held."""
    name = str(row.get("instrument") or "").strip().upper()
    try:
        size = float(row.get("size") or 0)
    except (TypeError, ValueError):
        return None
    if not name or not size:
        return None
    named = parse_name(venue, name) or (None, 0, 0.0, None)
    try:
        expiry = int(float(row.get("expirySec") or named[1]))
        strike = float(row.get("strike") or named[2])
    except (TypeError, ValueError):
        return None
    kind = str(row.get("type") or named[3] or "").upper()[:1]
    underlying = str(row.get("underlying") or named[0] or "").upper()
    if expiry <= 0 or strike <= 0 or kind not in ("P", "C") or not underlying:
        say("%s on %s: the account's row does not say what it is; not watched" % (name, venue))
        return None
    cost = row.get("costUsd")
    return {"venue": venue, "wallet": wallet, "where": where, "instrument": name, "size": size,
            "usd": abs(float(cost)) if cost not in (None, "") else None,
            "strike": strike, "kind": kind, "expiry": expiry, "underlying": underlying}


def key_of(rec):
    return "|".join((rec["wallet"] or "main", rec["venue"], rec["instrument"],
                     "bought" if rec["size"] > 0 else "sold"))


def host(url):
    text = str(url or "").lower().split("://")[-1].split("/")[0]
    return text[4:] if text.startswith("www.") else text


def account_of(body):
    """The account in one `account --full` answer, or None when it was not read."""
    account = body.get("account")
    return account if body.get("available") is not False and isinstance(account, dict) else None


def main_account():
    """(the main wallet's account or None when unread, the main wallet's address), or None when
    the read failed outright."""
    try:
        body = skill("account", "--full")
    except Unreadable as exc:
        say("could not read the Derive account: %s" % exc)
        return None
    if body.get("error"):
        say("could not read the Derive account: %s" % body["error"])
    return account_of(body), str(body.get("wallet") or "").lower()


def wallet_accounts(main_wallet):
    """[(walletId, label, account or None)] for every Butler wallet with a Derive account of its
    own, read by its address. A list that cannot be read is no wallets this run."""
    try:
        rows = [r for r in bevo.platform_balances() or []
                if isinstance(r, dict) and host(r.get("siteHost") or r.get("siteUrl")) == DERIVE_HOST
                and str(r.get("account") or "").lower() != main_wallet]
        if not rows:
            return []
        wallets = (bevo.read("/wallets") or {}).get("wallets") or []
    except bevo.BevoError as exc:
        say("could not list the Butler wallets' accounts: %s" % exc)
        return []
    by_address = {str(w.get("address") or "").lower(): w for w in wallets if isinstance(w, dict)}
    out, seen = [], set()
    for row in rows:
        address = str(row.get("account") or "").lower()
        wallet = by_address.get(address)
        if (not wallet or not wallet.get("walletId") or address == main_wallet or address in seen
                or not ADDRESS.match(address)):
            continue
        seen.add(address)
        try:
            account = account_of(skill("account", "--full", "--wallet", str(wallet["address"])))
        except Unreadable as exc:
            say("could not read %s's Derive account: %s" % (wallet.get("label"), exc))
            account = None
        out.append((str(wallet["walletId"]), str(wallet.get("label") or ""), account))
    return out


def label(rec):
    day = datetime.datetime.fromtimestamp(rec["expiry"], datetime.timezone.utc)
    return "%s %s %s, %d %s" % (rec["underlying"], price(rec["strike"]),
                                "call" if rec["kind"] == "C" else "put", day.day, day.strftime("%b"))


def account_name(rec):
    venue = VENUE_NAMES.get(rec["venue"], rec["venue"])
    return "“%s” wallet's %s account" % (rec["where"], venue) if rec["wallet"] else "%s account" % venue


def intrinsic(rec, at):
    worth = at - rec["strike"] if rec["kind"] == "C" else rec["strike"] - at
    return max(0.0, worth) * abs(rec["size"])


def heads_up(rec, now):
    """Once, the day before: where the asset is and which way this is leaning. True once sent."""
    try:
        body = skill("ticker", "--instrument", rec["instrument"])
        spot = float(body.get("index") or 0)
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read the price for %s's heads-up: %s" % (rec["instrument"], exc))
        return False
    if spot <= 0:
        say("no index for %s this run; its heads-up waits" % rec["instrument"])
        return False
    asset, strike, call = rec["underlying"], rec["strike"], rec["kind"] == "C"
    kind = "call" if call else "put"
    if rec["size"] > 0:
        worth = intrinsic(rec, spot)
        if worth > 0:
            leaning = "Your %s is in the money: if it ends here it pays about %s" % (kind, usd(worth))
            if rec["usd"] is not None:
                leaning += ", against the %s it cost" % usd(rec["usd"])
        else:
            leaning = "Your %s is out of the money: it pays nothing unless %s ends %s %s" % (
                kind, asset, "above" if call else "below", price(strike))
    elif not call:
        leaning = ("That is above your %s: if it ends there you keep the whole premium and your collateral is "
                   "free again" % price(strike) if spot >= strike else
                   "That is under your %s: if it ends there you pay the difference, about %s, out of your "
                   "collateral" % (price(strike), usd(intrinsic(rec, spot))))
    else:
        leaning = ("That is under your %s: if it ends there you keep the premium and your %s" % (price(strike), asset)
                   if spot <= strike else
                   "That is above your %s: if it ends there your %s is sold at %s" % (price(strike), asset,
                                                                                    price(strike)))
    hours = round(max(0, rec["expiry"] - now) / 3600.0)
    if rec["size"] > 0:
        side = "in the money" if intrinsic(rec, spot) > 0 else "out of the money"
    else:
        side = "under your strike" if spot < strike else "above your strike"
    bevo.notify("%s: %s is at %s. %s. It settles in about %d hours." % (
        label(rec), asset, price(spot), leaning, hours),
        push="%s settles in about %d hours: %s at %s, %s" % (label(rec), hours, asset, price(spot), side))
    return True


def outcome_push(rec, settled):
    """The lock-screen line for an outcome: what it did and where it leaves them, in a few words."""
    size, call, cost = abs(rec["size"]), rec["kind"] == "C", rec["usd"]

    def net(amount):
        return "" if cost is None else ", %s %s overall" % ("down" if amount < 0 else "up", usd(abs(amount)))

    if rec["size"] > 0:
        paid = intrinsic(rec, settled)
        if paid > 0:
            return "%s settled: paid you %s%s" % (label(rec), usd(paid), net(paid - (cost or 0)))
        return "%s settled: expired worthless%s" % (label(rec), net(-(cost or 0)))
    if not call and settled < rec["strike"]:
        owed = (rec["strike"] - settled) * size
        return "%s settled: you pay %s%s" % (label(rec), usd(owed), net((cost or 0) - owed))
    if call and settled > rec["strike"]:
        return "%s settled: your %s was sold at %s" % (label(rec), rec["underlying"], price(rec["strike"]))
    return "%s settled: you kept the %spremium" % (label(rec), "" if cost is None else usd(cost) + " ")


def after(rec, text, net):
    """`text` with what the premium leaves the owner up or down, when the account said it."""
    if rec["usd"] is None:
        return ""
    return text % (usd(rec["usd"]), "down" if net < 0 else "up", usd(abs(net)))


def cash_outcome(rec, settled):
    """What a Derive option did at `settled`, in the owner's terms."""
    asset, strike, size, call = rec["underlying"], rec["strike"], abs(rec["size"]), rec["kind"] == "C"
    kind, where = "call" if call else "put", account_name(rec)
    head = "%s settled at %s, " % (asset, price(settled))
    if rec["size"] > 0:
        paid = intrinsic(rec, settled)
        if paid > 0:
            return (head + "%s your %s: your %s paid %s into your %s.%s" % (
                "above" if call else "under", price(strike), kind, usd(paid), where,
                after(rec, " After the %s it cost, you are %s %s.", paid - (rec["usd"] or 0))))
        lost = ", so the %s you paid is lost" % usd(rec["usd"]) if rec["usd"] is not None else ""
        return head + "%s your %s: the %s expired worthless%s." % (
            "at or under" if call else "at or above", price(strike), kind, lost)
    kept = " and the %s premium" % usd(rec["usd"]) if rec["usd"] is not None else ""
    if not call:
        if settled >= strike:
            return (head + "above your %s. You kept your %s%s. What is left of your collateral is free "
                    "cash in your %s." % (price(strike), usd(strike * size), kept, where))
        shortfall = (strike - settled) * size
        return (head + "under your %s. You agreed to buy %s %s at %s, which is "
                "%s more than they are worth today.%s %s settles in cash, so you are holding the loss "
                "in cash, not the %s. What is left of your collateral is free cash in your %s." % (
                    price(strike), fmt(size), asset, price(strike), usd(shortfall),
                    after(rec, " After the %s premium you are %s %s.", (rec["usd"] or 0) - shortfall),
                    VENUE_NAMES.get(rec["venue"], rec["venue"]), asset, where))
    if settled <= strike:
        return (head + "under your %s. You kept your %s%s. Your %s collateral is free again in your %s." % (
            price(strike), asset, kept, asset, where))
    return (head + "above your %s. Your %s %s was sold at %s. You gave up %s of further upside%s. What "
            "is left of your %s collateral is free again in your %s." % (
                price(strike), fmt(size), asset, price(strike), usd((settled - strike) * size),
                (", and kept the %s premium" % usd(rec["usd"])) if rec["usd"] is not None else "",
                asset, where))


def settle(rec, now):
    """Say what an expired option did. True once said; False while Derive has not."""
    try:
        settled = float(skill("settlement", "--underlying", rec["underlying"], "--expiry",
                              str(rec["expiry"])).get("price") or 0) or None
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read %s's settlement: %s" % (rec["instrument"], exc))
        settled = None
    if settled:
        bevo.notify("%s: %s" % (label(rec), cash_outcome(rec, settled)), push=outcome_push(rec, settled))
        return True
    late = now - rec["expiry"]
    if late > SETTLE_ALARM_SECONDS and not rec.get("alarm"):
        rec["alarm"] = True
        bevo.notify("%s: it expired %d hours ago and Derive has not published a settlement price yet, so I "
                    "will not guess. Nothing is lost and I am still watching." % (label(rec), round(late / 3600)),
                    push="%s: no settlement price yet; still watching" % label(rec))
    return False


def fire():
    now = time.time()
    main = main_account()
    if main is None:
        bevo.status("unreadable")
        return
    account, main_wallet = main
    main_read = account is not None
    scopes = {("", "derive"): account}
    labels = {}
    for wallet, where, account in wallet_accounts(main_wallet):
        scopes[(wallet, "derive")] = account
        labels[wallet] = where

    held = dict(bevo.state.get("held") or {})
    here = set()
    for (wallet, venue), account in scopes.items():
        if account is None:
            continue
        for row in account.get("positions") or []:
            rec = record(venue, wallet, labels.get(wallet, ""), row) if isinstance(row, dict) else None
            if rec is None or rec["instrument"] in EXCEPT:
                continue
            key = key_of(rec)
            here.add(key)
            old = held.get(key) or {}
            if rec["usd"] is None:
                rec["usd"] = old.get("usd")
            held[key] = dict(rec, told=bool(old.get("told")), alarm=bool(old.get("alarm")), gone=0)

    waiting = 0
    for key in sorted(held):
        rec = held[key]
        left = rec["expiry"] - now
        if rec["instrument"] in EXCEPT:
            del held[key]
        elif left > 0:
            if key not in here and scopes.get((rec["wallet"], rec["venue"])) is not None:
                rec["gone"] = int(rec.get("gone") or 0) + 1
                if rec["gone"] >= GONE_READS:
                    say("%s is no longer held; it was closed before expiry" % rec["instrument"])
                    del held[key]
            elif left <= HEADS_UP_SECONDS and not rec.get("told"):
                rec["told"] = heads_up(rec, now)
        elif -left >= SETTLE_GRACE_SECONDS and settle(rec, now):
            del held[key]
        else:
            waiting += 1
    bevo.state["held"] = held

    open_ = [rec for rec in held.values() if rec["expiry"] > now]
    if waiting:
        bevo.status("settling", count=waiting)
    elif open_:
        first = datetime.datetime.fromtimestamp(min(r["expiry"] for r in open_), datetime.timezone.utc)
        bevo.status("watching", count=len(open_), when="%d %s" % (first.day, first.strftime("%b")))
    else:
        # Nothing known to be held and the main account unread (no trading key, Derive down): that is
        # not "no options held".
        bevo.status("none" if main_read else "unreadable")


for tick in bevo.ticks():
    try:
        fire()
    except Exception as exc:  # noqa: BLE001 - one bad run must not end the watch
        say("run skipped: %s" % exc)
