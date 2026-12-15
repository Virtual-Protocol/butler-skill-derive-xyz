"""The program of a duty that trades options (references/duty.md).

Never edited by hand for a duty: scripts/make_duty.py copies it and puts the duty's own
trigger() and order() between the rule marks. Everything else is the same for every duty:
its money is on the venue before it watches, it never deposits when it fires, it says
when it is ready, short, fired and how each order ended, and each trouble once.

It runs the skill's own helper, derive.py: `account` reads its account, `open`, `buy`,
`close`, `cancel` and `withdraw` place each order and withdrawal, `deposit` moves its cash onto
the venue and `home` sends it back to the AI Wallet. It always trades from its own Butler
wallet: inside a duty, derive.py finds the wallet bound to it and signs hands-free, so the
approval card it files is that wallet's own and is signed at once, and this code never names a
wallet or an address. That keeps it publishable for copying.
"""
import json, math, os, sys, time
import bevo

P = json.loads(os.environ.get("PARAMS") or "{}")
NAME = P["NAME"]
ALLOCATION = float(P["ALLOCATION_USD"])
NEED = float(P["NEED_USD"])
TIMES = int(P.get("TIMES", 1))
ROLLS = int(P.get("ROLLS") or 0)
ROLL = str(P.get("ROLL") or "")
ROLL_WORDS = {
    "daily": {"unit": "Day", "units": "days", "short": "Day", "this": "today's put", "this_put": "Today's put",
              "pace_after": 28},
    "weekly": {"unit": "Week", "units": "weeks", "short": "Wk", "this": "this week", "this_put": "This week's put",
               "pace_after": 4},
    "monthly": {"unit": "Month", "units": "months", "short": "Mo", "this": "this month",
                "this_put": "This month's put", "pace_after": 2},
}
WORDS = ROLL_WORDS.get(ROLL, ROLL_WORDS["weekly"])
DERIVE_PY = P["DERIVE_PY"]
END_AT = float(P.get("END_AT") or 0)  # an epoch: no new trade from then on
MAX_LOSS = float(P.get("MAX_LOSS_USD") or 0)  # no new trade once this much of ALLOCATION is gone
STOP = P.get("STOP") is True or str(P.get("STOP")).strip().lower() == "true"  # never "false" or "0"
WITHDRAW = bool(P.get("WITHDRAW_ON_FINISH"))  # at the end, everything back to the AI Wallet
OWN_REPORT = P.get("REPORTS_OWN_POSITIONS") is True
LABEL = str(P.get("WALLET_LABEL") or "")
PCT = float(P.get("COLLATERAL_PCT") or 100)  # its puts' USDC as a share of strike x size: under 100, part collateral
HOME_WAIT = 24 * 3600  # how long a venue withdrawal may take to reach its wallet
WHERE = "Derive"
LIMITS = {
    "runs": 4,  # runs of one command while its card is signed hands-free
    "min_deposit": 11,  # Derive's minimum deposit (derive.py deposit refuses less)
    "margin_buffer": 1.5,  # part collateral keeps this many times Derive's initial margin (quote.py MARGIN_BUFFER)
}
S = bevo.state


def script(path, *args, timeout=170):
    """One of the skill's scripts: (exit code, its JSON answer or {}, what it said on stderr).
    The code is None when it did not finish."""
    r = bevo.run([sys.executable, path, *args], timeout=timeout)
    why = " ".join((r.stderr or r.message or "").split())
    for prefix in ("refused: ", "error: ", "anomaly: "):
        why = why[len(prefix):] if why.startswith(prefix) else why
    answer = r.data if r.exit_code is not None and isinstance(r.data, dict) else {}
    return r.exit_code, answer, why[:200]


def own_wallet():
    """Its own wallet's address, or None when unread or it has none. The skill's own matcher
    (rail.own_wallet_row) picks it, the one derive.py acts as, so the two never differ."""
    if S.get("wallet"):
        return S["wallet"]
    try:
        rows = (bevo.read("/wallets") or {}).get("wallets") or []
    except bevo.BevoError:
        return None
    sys.dont_write_bytecode = True  # nothing written beside the skill's scripts
    sys.path.insert(0, os.path.dirname(DERIVE_PY))
    try:
        from rail import own_wallet_row
    finally:
        sys.path.pop(0)
    row = own_wallet_row(rows, bevo.SERVICE_ID, LABEL)
    if row:
        S["wallet"] = str(row["address"])
    return S.get("wallet")


def own(args):
    """`args` to run from its own wallet (derive.py finds it), or None when the wallet is unread."""
    return list(args) if own_wallet() else None


def trade(key, *args):
    """One order or withdrawal by derive.py under `key`, or its trading key's setup
    with no key: a rerun of a key that ran answers what it did, and one that may have moved is
    never run again. ("done", answer); ("waiting", why) while its card waits; ("unread", why) or ("refused", why): nothing was done; ("unknown", why): it
    may have moved."""
    argv = own([*args, *(["--idempotency-key", key] if key else [])])
    if argv is None:
        return "unread", "its wallet is unread"
    why = ""
    for attempt in range(LIMITS["runs"]):
        if attempt:
            time.sleep(3)
        code, out, why = script(DERIVE_PY, *argv)
        if code == 0 and not out.get("waiting_for"):
            return "done", out
        if code == 2:
            return "refused", why
        if code == 1:
            return "unread", why
        if code != 0:
            return "unknown", why or "no answer came back"
        why = out.get("card_line") or "its card is not approved yet"
    return "waiting", why


def say(kind, text, push):
    """One note per kind of trouble until it clears; a repeat goes to the log only."""
    if kind in S.get("said", []):
        bevo.log(text)
        return
    S["said"] = S.get("said", []) + [kind]
    bevo.notify(text, push=push)


def quote(*args):
    """The helper (helper.md), e.g. quote("quote", "--side", "buy", ...): its JSON, or
    {"error": why} when it failed."""
    r = bevo.run([sys.executable, DERIVE_PY, *args], timeout=120)
    if r.exit_code == 0 and r.code != "NO_JSON" and isinstance(r.data, dict):
        return r.data
    return {"error": (r.stderr or r.message or "no answer").strip()[-200:]}


ACCOUNT = {}  # the last account read: locked collateral comes back when a put settles
READ = {}  # this run's account read, shared by the program and the rule
KEY_WAIT_TRIES, KEY_WAIT_SECONDS = 8, 30
BRIDGE_TRIES, BRIDGE_SECONDS = 9, 10


def read_account():
    """Its account on Derive (derive.py account), or None when unread. Its own wallet
    sets up its trading key, hands-free, the first time its account needs one to be read."""
    global ACCOUNT
    if "account" in READ:
        return READ["account"]
    args = own(["account", "--full", *(["--collateral-pct", "%g" % PCT] if PCT < 100 else [])])
    if args is None:
        return None
    _, body, why = script(DERIVE_PY, *args, timeout=120)
    if body.get("action") == "setup":
        fate, why = trade(None, "setup")
        if fate == "done":
            _, body, why = script(DERIVE_PY, *args, timeout=120)
    account = body.get("account")
    if not isinstance(account, dict):
        bevo.log(f"its {WHERE} account is unread: {why or body.get('error') or 'no answer'}")
        return None
    READ["account"] = ACCOUNT = account
    return account


def free_on_venue():
    """Its free USDC there: 0 before its first deposit, None when unread."""
    account = read_account()
    if account is None:
        return None
    return float(account.get("freeForNewPutsUsd") or 0) if account.get("exists") else 0.0


def held():
    """Its open options there: [] when none (or no account yet), None when unread."""
    account = read_account()
    if account is None:
        return None
    if not account.get("exists"):
        return []
    return [row for row in account.get("positions") or [] if float(row.get("size") or 0)]


# >>> rule: trigger() and order(), written for each duty (make_duty.py puts them here)
def trigger():
    """The owner's rule. (True, "ETH at $1,480") to trade now, else (False, "ETH at $1,790")."""
    raise NotImplementedError


def order():
    """The trade, quoted now with quote(): (argv after derive.py, a line saying
    it), or (None, why) when the quote failed or is not tradeable."""
    raise NotImplementedError
# <<< rule


def deposit(amount, key):
    """Its own wallet's money onto Derive by derive.py deposit, which moves it there itself: first
    to its own wallet on the venue's chain, then, run again under the same key once that has
    landed, on to the venue. ("sent", None) once it is on its way to the venue, ("bridging", None)
    while the first step lands, ("unclear", why) when the run gave no clear answer (it may have
    filed: the same key is run again, never a new one), or ("refused", why): nothing was filed."""
    args = own(["deposit", "--amount", ("%.2f" % amount).rstrip("0").rstrip("."), "--idempotency-key", key])
    if args is None:
        return "unclear", "its wallet is unread"
    code, answer, why = script(DERIVE_PY, *args)
    for _ in range(BRIDGE_TRIES):  # seconds away, so not left to the next run; "waiting" is the owner's card
        if code != 0 or answer.get("stage") != "bridging":
            break
        time.sleep(BRIDGE_SECONDS)
        code, answer, why = script(DERIVE_PY, *args)
    if code == 2:
        return "refused", why or answer.get("card_line") or "it could not work out where to deposit"
    if code != 0:
        return "unclear", why or "no answer came back"
    return ("bridging" if answer.get("stage") in ("bridging", "waiting") else "sent"), None


def carry_deposit(free):
    """The deposit still on its way to the venue, run again under its key. True while it is."""
    pending = S.get("deposit_pending")
    if not pending:
        return False
    stage, why = deposit(pending["amount"], pending["key"])
    if stage == "refused":
        S.pop("deposit_pending", None)
        S["deposit_at"] = time.time()
        S["deposited"] = max(0.0, S.get("deposited", 0) - pending["amount"])  # it never reached the venue
        say("deposit", f"{NAME}: its ${pending['amount']:,.2f} did not go to {WHERE} yet: {why}",
            f"{NAME} not deposited")
        return False
    if stage == "sent":
        S.pop("deposit_pending", None)
        S["deposit_at"], S["free_before"] = time.time(), free  # `depositing` waits for it to land
    elif stage == "unclear":
        bevo.log(f"its deposit's next step is unclear ({why}); the same key goes again next run")
    bevo.status("moving", amount=pending["amount"], venue=WHERE)
    if stage == "sent" and not ACCOUNT.get("exists"):
        key_on_landing()
    return True


def move_in(free):
    """Its own wallet's USDC onto the venue. True when it deposited: that run trades nothing."""
    if carry_deposit(free):
        return True
    if time.time() - S.get("deposit_at", 0) < 600:
        return False
    cash = bevo.balance().cash_usd
    if cash is None or cash < LIMITS["min_deposit"]:
        return False
    amount = math.floor(cash * 100) / 100
    n = S.get("deposits", 0)
    key = bevo.key("deposit", bevo.SERVICE_ID, n)
    stage, why = deposit(amount, key)
    if stage == "refused":
        S["deposit_at"] = time.time()  # tried: the next try is ten minutes on
        say("deposit", f"{NAME}: its ${amount:,.2f} did not go to {WHERE} yet: {why}", f"{NAME} not deposited")
        return False
    S["deposits"], S["deposit_at"], S["free_before"] = n + 1, time.time(), free
    S["deposited"] = S.get("deposited", 0) + amount  # what a loss is counted from
    if stage != "sent":
        S["deposit_pending"] = {"key": key, "amount": amount}
    bevo.status("moving", amount=amount, venue=WHERE)
    if stage == "sent" and not ACCOUNT.get("exists"):
        key_on_landing()
    return True


READY = []  # this run has told the Butler it can trade


def tell_ready():
    """Once a run, while it can trade: a copy of it follows only a duty that said so. An older SDK
    has no `ready`: logged, and nothing is said."""
    if READY:
        return
    READY.append(True)
    try:
        bevo.ready()
    except Exception as exc:  # noqa: BLE001 - never stops the duty (an older SDK has no ready)
        bevo.log(f"ready not said: {exc}")


def tell_fill(answer):
    """A fill's `copy` report to the Butler: a doorbell that has it read the venue now (copy-watch),
    which is what copies of this duty follow, not this body. Logged and skipped on an older SDK."""
    if isinstance(answer, dict) and isinstance(answer.get("copy"), dict):
        try:
            bevo.copy_report(answer["copy"])
        except Exception as exc:  # noqa: BLE001 - never stops the duty (an older SDK has no copy_report)
            bevo.log(f"copy report not sent: {exc}")


def key_on_landing():
    for _ in range(KEY_WAIT_TRIES):
        time.sleep(KEY_WAIT_SECONDS)
        READ.pop("account", None)
        account = read_account()
        if account and account.get("exists"):
            return


def short(free, met, seen):
    """Short of the next trade: tell the owner once per balance, and once per missed fire."""
    gap = math.ceil(NEED - free)
    # Its wallet moves nothing to the venue under the minimum deposit.
    if S.get("low_at") != round(free):
        S["low_at"] = round(free)
        bevo.notify(f"{NAME}: ${max(round(free), 0):,} free on {WHERE}; its next trade needs ${NEED:,.0f}, so "
                    f"{WHERE} may refuse it. It still sends the order and {WHERE} decides.",
                    push=f"{NAME} may be short")
    if met and not S.get("missed"):
        S["missed"] = True
        bevo.notify(f"{NAME}: {seen}; it looks ${gap:,} short on {WHERE}, so the trade may be refused. "
                    f"It tries anyway: {WHERE} decides.", push=f"{NAME} may be ${gap:,} short")
    if not met:
        bevo.status("short", gap=gap, venue=WHERE)


def missed(why):
    """A refusal that is the market's, not the order's: nobody took it inside its bound."""
    return any(words in why for words in ("bound", "nobody", "no one", "no maker", "did not fill"))


def run_hook(name, *args):
    hook = globals().get(name)
    if not callable(hook):
        return None
    try:
        return hook(*args)
    except Exception as exc:
        bevo.log(f"the rule's {name}() failed: {exc}")
        return None


def observe_notes():
    for item in run_hook("observe") or []:
        try:
            text, push = item
            bevo.notify(text, push=push)
        except Exception as exc:
            bevo.log(f"an observe() note was not sent: {exc}")


def liquidated(names):
    """Of `names` (sold puts gone or shrunk before expiry), those Derive's own record says it liquidated:
    a set, or None when that record is unread. An auction naming no option counts for every name."""
    seen = S.get("short_seen") or {}
    since = min((seen.get(n, time.time() - 30 * 86400) for n in names), default=time.time()) - 3600
    args = own(["account", "--liquidations-since", "%d" % since])
    if args is None:
        return None
    code, body, why = script(DERIVE_PY, *args, timeout=120)
    rows = body.get("liquidations")
    if code != 0 or not isinstance(rows, list):
        bevo.log(f"{WHERE}'s liquidation record is unread: {why or 'no answer'}")
        return None
    found = set()
    for row in rows:
        taken = row.get("instruments") if isinstance(row, dict) else None
        found.update(names if taken is None else [n for n in names if n in taken])
    return found


def closed_out(what, evidence):
    S["closed_out"] = True
    S["finishing"] = f"{WHERE} closed out its put"
    bevo.notify(f"{NAME}: {WHERE} closed out {what} on margin before it expired ({evidence}): the loss came "
                f"out of what it held there. It makes no new trades and sends what is left back to your AI "
                f"Wallet.", push=f"{NAME}: closed out by {WHERE}")
    bevo.status("closed_out", venue=WHERE)
    return "closed"


def margin_watch():
    """Part collateral only, each run while a put it sold is open: Derive's margin read with the account.
    Under Derive's initial margin, one note per episode to top it up (a card from the AI Wallet) or buy it
    back. A close-out is only ever Derive's own word: its account under liquidation, or Derive's liquidation
    record naming a sold put that is gone or shrunk before expiry; then one note and it finishes. A put gone
    any other way (bought back from chat or by anyone signing for its wallet) is booked as closed by the
    owner and it keeps running; Derive's record unread, one note, no new trade, and it asks again next run.
    Its margin unread with a put open, one note and no new trade. It never moves money but its own
    wallet's. "hold", "closed" or None."""
    if PCT >= 100:
        return None
    positions = held()
    if positions is None:
        return None
    shorts = {str(r.get("instrument")): [abs(float(r.get("size") or 0)), float(r.get("expirySec") or 0)]
              for r in positions if float(r.get("size") or 0) < 0}
    before, S["shorts"] = S.get("shorts") or {}, shorts
    seen = S.setdefault("short_seen", {})
    for name in shorts:
        seen.setdefault(name, time.time())
    own_closes = S.get("closed", []) + S.get("closed_by_owner", []) + S.get("closed_out_names", [])
    gone = [name for name, (size, expiry) in before.items()
            if name not in own_closes and time.time() < expiry
            and (name not in shorts or shorts[name][0] < size - 1e-9)]
    gone += [n for n in S.get("gone_pending", []) if n not in gone and n not in own_closes]
    if S.get("closed_out"):
        return "closed"
    if ACCOUNT.get("underLiquidation") is True:
        S["closed_out_names"] = S.get("closed_out_names", []) + gone
        S.pop("gone_pending", None)
        return closed_out(gone[0] if gone else "its put", f"{WHERE} reports its account under liquidation")
    if gone:
        taken = liquidated(gone)
        if taken is None:
            S["gone_pending"] = gone
            say("closeout_unread", f"{NAME}: {gone[0]} is no longer open, and {WHERE}'s liquidation record could "
                f"not be read to say whether {WHERE} closed it out or it was bought back. It makes no new trade "
                f"until it can tell, and does not finish on a guess.", f"{NAME}: checking a closed put")
            return "hold"
        S.pop("gone_pending", None)
        S["said"] = [k for k in S.get("said", []) if k != "closeout_unread"]
        mine = [n for n in gone if n not in taken]
        if mine:
            S["closed_by_owner"] = S.get("closed_by_owner", []) + mine
            bevo.notify(f"{NAME}: {', '.join(mine)} was bought back outside this duty (from chat or by another "
                        f"order signed for its wallet), not closed out by {WHERE}. It keeps running.",
                        push=f"{NAME}: put bought back outside the duty")
        if taken:
            hit = [n for n in gone if n in taken]
            S["closed_out_names"] = S.get("closed_out_names", []) + hit
            return closed_out(hit[0], f"{WHERE}'s liquidation record names it")
    if not shorts:
        S.pop("margin_low", None)
        return None
    headroom = ACCOUNT.get("marginHeadroomUsd")
    if headroom is None:
        say("margin_unread", f"{NAME}: {WHERE} did not give its margin, and its put is posted under full "
            f"cover, so it makes no new trade until it can read it.", f"{NAME}: margin unread")
        return "hold"
    headroom = float(headroom)
    if headroom >= 0:
        S.pop("margin_low", None)
        return None
    usdc = float(ACCOUNT.get("usdc") or 0)
    need = usdc - headroom  # Derive's initial margin: what it holds less its headroom
    gap = max(math.ceil(need * LIMITS["margin_buffer"] - usdc), LIMITS["min_deposit"])
    if not S.get("margin_low"):
        S["margin_low"] = True
        bevo.notify(f"{NAME}: its put on {WHERE} is under {WHERE}'s margin, so {WHERE} may close it out at a "
                    f"loss. Top it up by ${gap:,} (a card from your AI Wallet), or ask me to buy it back.",
                    push=f"{NAME}: margin low on {WHERE}")
    bevo.status("margin_low", gap=gap, venue=WHERE)
    return "hold"


def clock(epoch):
    moment = time.gmtime(epoch)
    return "%02d:%02d" % (moment.tm_hour, moment.tm_min)


def holding_status():
    rows = [r for r in ACCOUNT.get("positions") or [] if float(r.get("size") or 0) < 0]
    if not (OWN_REPORT and rows):
        return None
    row = rows[0]
    moment = time.gmtime(float(row.get("expirySec") or 0))
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[moment.tm_mon - 1]
    pnl = row.get("pnlUsd")
    result = "mark unread" if pnl is None else ("+" if pnl >= 0 else "-") + f"${abs(pnl):,.0f}"
    count = f"{WORDS['short']} {S.get('done', 0)} of {ROLLS}" if ROLLS <= 99 else f"{WORDS['short']} {S.get('done', 0)}"
    return {"count": count, "put": f"${float(row.get('strike') or 0):,.0f} put {moment.tm_mday} {month}",
            "pnl": result}


def owner_close():
    name = str(P.get("CLOSE_INSTRUMENT") or "").strip()
    try:
        ceiling = float(P.get("CLOSE_MAX_COST") or 0)
    except (TypeError, ValueError):
        ceiling = 0.0
    if not name or ceiling <= 0 or name in S.get("closed", []) or not tick.reached(S.get("close_retry", 0)):
        return False
    positions = held()
    row = next((r for r in positions or [] if r.get("instrument") == name and float(r.get("size") or 0) < 0), None)
    if row is None:
        return False
    tries = S.get("close_tries", 0)
    args = ["close", "--instrument", name, "--size", "%g" % abs(float(row["size"])), "--max-cost", "%g" % ceiling]
    fate, answer = trade(bevo.key("close", name, tries), *args)
    if fate in ("waiting", "unread"):
        bevo.status("closing", order=name, venue=WHERE)
        return True
    if fate == "refused":
        S["close_tries"], S["close_retry"] = tries + 1, time.time() + 1800
        if name not in S.get("close_said", []):
            S["close_said"] = S.get("close_said", []) + [name]
            if missed(answer):
                text = (f"{NAME}: nobody sold {name} back at ${ceiling:,.2f} or less yet. It stays open, and I "
                        f"try again every 30 minutes.")
            else:
                text = (f"{NAME}: buying back {name} was refused ({answer}). It stays open, and I try again "
                        f"every 30 minutes.")
            bevo.notify(text, push=f"{NAME}: not bought back yet")
        bevo.status("closing", order=name, venue=WHERE)
        return True
    S["closed"] = S.get("closed", []) + [name]
    for k in ("close_tries", "close_retry"):
        S.pop(k, None)
    S["close_said"] = [k for k in S.get("close_said", []) if k != name]
    if fate == "done":
        tell_fill(answer)
        text = run_hook("receipt", args, answer) or f"{NAME}: bought back {name}."
    else:
        text = (f"{NAME}: buying back {name} may have gone through; your options account on {WHERE} says "
                f"for sure. It is not sent again.")
    bevo.notify(text, push=f"{NAME}: bought back")
    bevo.status("closing", order=name, venue=WHERE)
    return True


def follow_up():
    """Run the order in flight to its end, told once. True while it is still running."""
    key = S.get("key")
    if not key:
        return False
    sent = list(S.get("argv", []))
    fate, answer = trade(key, *sent)
    line = S.get("placing") or "the order"
    if fate in ("waiting", "unread"):
        bevo.status("placed", order=line, venue=WHERE)
        return True
    for k in ("key", "argv", "placing"):
        S.pop(k, None)
    if fate == "refused":
        S["tries"], S["retry_at"] = S.get("tries", 0) + 1, time.time() + 300
        if missed(answer):
            say("missed", f"{NAME}: {line} did not fill at its bound; nothing traded. It "
                f"keeps trying while its trigger holds.", f"{NAME}: not filled")
        else:
            text = (f"{NAME}: {line} was refused ({answer}). Nothing traded. It "
                    f"tries again every five minutes; stop it if this cannot clear.")
            if any(w in str(answer).lower() for w in ("margin", "fund", "collateral", "insufficient", "balance")):
                free = float(ACCOUNT.get("freeForNewPutsUsd") or 0)
                ask = max(math.ceil(NEED - free), LIMITS["min_deposit"])
                text += f" If it is for funds, you can top it up by ${ask:,}."
            say("refused", text, f"{NAME}: refused")
        return False
    S.pop("said", None)
    S.pop("hold", None)
    if sent[:1] == ["close"] and "--instrument" in sent:  # its own close, never read as a close-out
        S["closed"] = S.get("closed", []) + [sent[sent.index("--instrument") + 1]]
    S["done"], S["traded_at"] = S.get("done", 0) + 1, time.time()  # a rule reads traded_at
    if fate == "done":
        tell_fill(answer)
        count = f"{WORDS['unit']} {S['done']} of {ROLLS}" if ROLLS else f"Trade {S['done']} of {TIMES}"
        text = run_hook("receipt", sent, answer) or f"{NAME}: done, {line}. {count}."
        bevo.notify(text, push=f"{NAME}: filled")
    else:
        bevo.notify(f"{NAME}: {line} may have gone through; your options account on {WHERE} "
                    f"says for sure. It is counted, never sent again.", push=f"{NAME}: unclear")
    return False


def stop_reason():
    """Why it makes no new trade, or None. The loss limit is read in the loop, with the account."""
    if STOP:
        return "you stopped it"
    if END_AT and tick.reached(END_AT):
        return "it reached its end date"
    if not ROLLS and S.get("done", 0) >= TIMES:
        return f"all {TIMES} trade(s) made"
    return None


CHECKING = "Checking its balance after a settlement"
LOSS_HOLD = 6 * 3600  # a shortfall must last this long: settled cash can land after its position
# goes, and while it is checked nothing trades, so waiting costs nothing


def loss_check(free):
    """None, "pending" or "hit": MAX_LOSS_USD or more gone from what it deposited (the amount set
    aside before its first deposit), counted on its own account (free plus locked), read only
    with nothing open (a position's swing before it settles never stops it), and still gone six
    hours later (settled cash that lands late is not a loss). While pending it makes no trade."""
    base = S.get("deposited") or ALLOCATION
    if not MAX_LOSS or free is None or base - free < MAX_LOSS:
        S.pop("loss_seen", None)
        return None
    positions = held()
    if positions is None:
        return "pending" if S.get("loss_seen") else None
    locked = float(ACCOUNT.get("lockedForPutsUsd") or 0)
    if positions or locked >= 1 or base - (free + locked) < MAX_LOSS:
        S.pop("loss_seen", None)
        return None
    first = S.setdefault("loss_seen", time.time())
    return "hit" if time.time() - first >= LOSS_HOLD else "pending"


def wallet_cash():
    """USDC in its own wallet; None when unread."""
    try:
        return bevo.balance().cash_usd
    except bevo.BevoError:
        return None


def wallet_home(n):
    """Its USDC back to the owner's AI Wallet, by derive.py home: ("sent", dollars), ("asked",
    dollars) when the server filed a card instead, ("empty", 0) when a send failed but a fresh read
    finds the wallet empty (it went through), or (None, 0)."""
    args = own(["home", "--idempotency-key", bevo.key("home", bevo.SERVICE_ID, n)])
    if args is None:
        return None, 0
    code, answer, _ = script(DERIVE_PY, *args)
    status = answer.get("status") if code == 0 else None
    if status in ("sent", "asked"):
        return status, float(answer.get("usd") or 0)
    if answer.get("empty"):
        return "empty", 0
    return None, 0


def depositing(free):
    """A deposit on its way to the venue: made in the last 30 minutes and not landed yet."""
    return (bool(S.get("deposits")) and free <= S.get("free_before", 0) + 1
            and time.time() - S.get("deposit_at", 0) < 1800)


def done_home(reason):
    cash = S.get("home_cash")
    sent = f"${cash:,.2f}" if cash and cash >= 2 else "What was in its wallet"
    text = run_hook("wrapped", reason, cash if cash and cash >= 2 else None)
    bevo.done(text or f"{NAME}: {reason}. {sent} went back to your AI Wallet. "
                      f"{S.get('done', 0)} trade(s) made.")


def finish(reason):
    """No new trade from here. Without WITHDRAW_ON_FINISH it stops now. With it, it waits until
    nothing ties money to the venue (no position, no locked collateral, no fill or deposit still
    landing), takes all its USDC off the venue, waits for that to reach its wallet, sends
    everything in its wallet back to the AI Wallet (`derive.py home`), and then stops.
    Money that shows up on the venue before the end sends it back to the withdrawal."""
    if not WITHDRAW:
        bevo.done(f"{NAME}: {reason}.")
        return
    if not S.get("finishing_said"):
        S["finishing_said"] = True
        text = run_hook("winding", reason) or (
            f"{NAME}: {reason}, so it makes no new trades. Once what it holds has "
            f"settled, it sends all its money back to your AI Wallet.")
        bevo.notify(text, push=f"{NAME} is finishing")
    now, positions = time.time(), held()
    if positions is None:
        bevo.status("unreadable")
        return
    free = float(ACCOUNT.get("freeForNewPutsUsd") or 0) if ACCOUNT.get("exists") else 0.0
    locked = float(ACCOUNT.get("lockedForPutsUsd") or 0)
    phase = S.get("phase", "settle")
    if S.get("deposit_pending") and phase != "withdrawing":  # carried on to the venue, then withdrawn
        carry_deposit(free)
        bevo.status("finishing", venue=WHERE)
        return
    if phase != "withdrawing":
        if positions or locked >= 1:
            S["phase"] = "settle"
            bevo.status("finishing", venue=WHERE)
            return
        if now - S.get("traded_at", 0) < 900 or depositing(free):  # a fill or deposit landing
            S["phase"] = "settle"
            bevo.status("finishing", venue=WHERE)
            return
        if phase == "home" and free >= 10:  # settled cash that landed after the withdrawal
            phase = S["phase"] = "settle"
    if phase == "settle":
        if free >= 1:
            if now >= S.get("wretry_at", 0):
                # A cent under the figure read (the server may round it up), and 0.5% less for
                # each "only $N is free" refusal.
                cut = 1 - 0.005 * min(S.get("wrefusals", 0), 10)
                amount = math.floor((free - 0.01) * cut * 100) / 100
                n = S.get("withdrawals", 0)
                S.setdefault("wbase", wallet_cash() or 0.0)  # its wallet before any withdrawal
                S.update(wkey=bevo.key("withdraw", bevo.SERVICE_ID, n), withdrawals=n + 1,
                         phase="withdrawing", wamount=amount, wsent_at=now)
                phase = "withdrawing"
            else:
                bevo.status("home")
                return
        else:
            phase = S["phase"] = "home"
            S["home_from"] = now
    if phase == "withdrawing":
        fate, why = trade(S["wkey"], "withdraw", "--amount", f"{S['wamount']:.2f}")
        if fate in ("waiting", "unread"):
            bevo.status("home")
            return
        if fate == "done" or (fate == "unknown" and free < 1):
            # It ran, or its answer is unclear but the money has left the venue.
            S["wtotal"] = S.get("wtotal", 0) + S.get("wamount", 0)
            S["wrefusals"] = 0
            S["phase"], S["home_from"] = "home", now
        elif fate == "refused":  # never ran: try again in five minutes
            S["phase"], S["wretry_at"] = "settle", now + 300
            if "free" in str(why).lower():
                S["wrefusals"] = S.get("wrefusals", 0) + 1
            say("withdraw", f"{NAME}: taking its money off {WHERE} was refused ({why}). It tries "
                f"again every five minutes.", f"{NAME}: withdrawal refused")
            bevo.status("home")
            return
        else:  # unclear and the money is still there: an hour, then a new try, as the venue
            # pays out no more than is free, and only to this wallet
            if now - S.get("wsent_at", now) < 3600:
                say("withdraw_unclear", f"{NAME}: its withdrawal from {WHERE} is unclear; it "
                    f"checks again within the hour before trying once more.",
                    f"{NAME}: withdrawal unclear")
            else:
                S["phase"] = "settle"
            bevo.status("home")
            return
    # Home: wait for what was withdrawn to reach its wallet, then send everything back.
    cash = wallet_cash()
    if S.get("homes") and cash is not None and cash < 2:  # an earlier send went through after all
        done_home(reason)
        return
    waited = now - S.get("home_from", now)
    want = S.get("wbase", 0) + 0.9 * S.get("wtotal", 0)
    if waited < HOME_WAIT and (cash is None or (S.get("wtotal") and cash < want)):
        bevo.status("home")
        return
    if not S.get("wtotal") and cash is not None and cash < 2:
        bevo.done(run_hook("wrapped", reason, 0.0) or f"{NAME}: {reason}. Nothing was left to send home. "
                  f"{S.get('done', 0)} trade(s) made.")
        return
    if now < S.get("home_retry", 0) or S.get("home_asked"):
        bevo.status("home")
        return
    n = S.get("homes", 0)
    S["homes"] = n + 1
    sent, total = wallet_home(n)
    if sent in ("sent", "asked"):
        S.setdefault("home_cash", total)
    if sent == "sent":
        done_home(reason)
        return
    # A send that failed but a fresh read finds the wallet empty: it went through.
    if sent == "empty" and cash is not None and cash >= 2:
        done_home(reason)
        return
    if sent == "asked":  # finishing now would withdraw that card: wait until the wallet is empty
        S["home_asked"] = True
        say("home_card", f"{NAME}: its money is ready to go back to your AI Wallet. Approve the "
            f"card to send it.", f"{NAME}: approve to send its money home")
        bevo.status("home")
        return
    S["home_retry"] = now + 1800
    say("home", f"{NAME}: sending its money back to your AI Wallet did not go through. It "
        f"tries again every 30 minutes.", f"{NAME}: not sent home yet")
    bevo.status("home")


for tick in bevo.ticks():
    READ.clear()
    watch = margin_watch()
    observe_notes()
    if follow_up():
        continue
    if owner_close():
        continue
    reason = S.get("finishing") or stop_reason()
    if reason:
        S["finishing"] = reason
        finish(reason)
        continue
    if watch == "hold":
        if not S.get("margin_low"):
            bevo.status("unreadable")
        continue
    free = free_on_venue()
    if free is None:
        bevo.status("unreadable")
        continue
    if move_in(free):
        continue
    arriving = not S.get("deposits") or (free <= S["free_before"] + 1
                                         and time.time() - S["deposit_at"] < 1800)
    if free < NEED and arriving:
        if S.get("deposits") or time.time() - S.setdefault("born", time.time()) < 1800:
            bevo.status("setting_up", free=round(free), allocation=round(ALLOCATION), venue=WHERE)
            continue
        if not S.get("unfunded"):  # funding card declined or never answered
            S["unfunded"] = True
            bevo.notify(f"{NAME}: its wallet is still empty, so it has not started. Approve "
                        f"its funding card, or ask Butler to fund it.",
                        push=f"{NAME} is not funded")
        bevo.status("unfunded")
        continue
    if not S.get("ready") and free >= NEED:
        S["ready"] = True
        bevo.notify(run_hook("ready", free) or f"{NAME}: ${free:,.0f} ready on {WHERE}. Watching now.",
                    push=f"{NAME} is ready")
    if S.get("ready"):
        tell_ready()
    loss = loss_check(free) if S.get("ready") else None
    if loss == "hit":
        S["finishing"] = f"its losses reached ${MAX_LOSS:,.0f}"
        finish(S["finishing"])
        continue
    if loss == "pending":
        bevo.status("watching", seen=CHECKING, free=round(free), venue=WHERE)
        continue
    met, seen = trigger()
    # Collateral an open put locks comes back when it settles: short only if it fired now, or
    # free and locked together cannot pay for the next trade.
    locked = float(ACCOUNT.get("lockedForPutsUsd") or 0)
    closing = None
    if free < NEED and (met or free + locked < NEED):
        # Getting out of a position spends none of it: a close is never said to be short.
        if met and held() and tick.reached(S.get("retry_at", 0)):
            closing = order()
        if not (closing and closing[0] and closing[0][0] == "close"):
            short(free, met, seen)
        if not met:
            continue
    S.pop("low_at", None)
    S.pop("missed", None)
    if not met:
        S.pop("said", None)
        S.pop("noquote", None)
        S.pop("hold", None)
        values = holding_status()
        if values:
            bevo.status("holding", **values)
        else:
            bevo.status("watching", seen=seen, free=round(free), venue=WHERE)
        continue
    if not tick.reached(S.get("retry_at", 0)):  # five minutes between tries
        hold = S.get("hold")
        if hold:
            bevo.status("on_hold", why=hold["why"], retry=clock(S["retry_at"]))
        else:
            bevo.status("retrying", seen=seen)
        continue
    argv, line = closing or order()
    if not argv and S.get("hold"):
        hold = S["hold"]
        S["retry_at"] = time.time() + 300
        S.pop("noquote", None)
        say("hold", hold["note"], f"{NAME}: on hold")
        bevo.status("on_hold", why=hold["why"], retry=clock(S["retry_at"]))
        continue
    if not argv:
        S["noquote"], S["retry_at"] = S.get("noquote", 0) + 1, time.time() + 300
        if S["noquote"] >= 3:  # a blip is logged; a quote still failing is told once
            say("noquote", f"{NAME}: {seen}, but {line}; nothing traded. It keeps trying.",
                f"{NAME} cannot quote")
        else:
            bevo.log(f"{seen}, but {line}")
        bevo.status("retrying", seen=seen)
        continue
    S.pop("noquote", None)
    key = bevo.key("trade", bevo.SERVICE_ID, S.get("done", 0), S.get("tries", 0))
    if OWN_REPORT:
        bevo.log(f"{seen}. Placing: {line}.")
    else:
        say("fired", f"{NAME}: {seen}. Placing: {line}.", f"{NAME} fired")
    S["key"], S["argv"], S["placing"] = key, list(argv), line
    follow_up()
