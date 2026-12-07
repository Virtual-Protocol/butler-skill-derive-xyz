# A duty that trades options

The `derive-lifecycle` and `derive-put-delivery` duties only watch and report (SKILL.md
step 7). This file is for any trade the owner wants to happen
later, without them in the chat: set off by a condition (a price, a move, any signal), at
a set time, or on a schedule, once or again and again. That is a duty whose own code
trades, never a trade filed from chat now.

When it is asked, check the condition (the price, the day). A price is the helper's
`spot` (`derive.py minimum --underlying <ASSET>`), never a token search; unread, say so and
ask whether it is already true, never assume it is not. Not met: a duty. Already met:
say so, and ask whether they want the trade now (SKILL.md's steps) or the duty for the
next time; file nothing until they answer. Unsure whether they mean now or later (a date
that may be the expiry or the day to trade): ask which, in the reply below.

The rule is the owner's: the asset, what sets it off, the strike and expiry rule, the size
of each trade, its floor or ceiling, and how many times it may trade. Never fill one in;
ask. Say the bad case as for one trade (`selling.md`, `buying.md`), and how it will ask
before trading, or that it won't.

A new ask is a new duty, filed as this file says. In that turn, never open, check, edit or
fix the owner's other duties, orders or cards, even a failing one or a card still waiting,
and never copy how an earlier duty was filed. When one bears on the money (a waiting card
holds part of the free USDC), say so in one line; touch it only when they ask.

## Old options duties

The `options-trading` skill filed duties of its own before this skill existed. Each time
`duty_list` is read (SKILL.md step 7, or before filing any duty here), settle them first:

- **`options-lifecycle` and `options-account`**: they only read and report. Delete each
  with `duty_delete`, without asking, and say so in one line ("I removed your old options
  watcher; derive-lifecycle does that now"). Then file `derive-lifecycle` if it is missing.
- **`options-put-delivery`, `options-order-manager`, or any options duty with a wallet of its
  own**: it moves money. Never delete it unasked, and never file a `derive-put-delivery` or
  `derive-order-manager` for an instrument it names: two duties would both buy on
  assignment, or both work the order. Tell the owner what it does and ask whether to delete
  it; on their yes, `duty_delete`. Butler refuses to delete one whose wallet's Derive account
  still holds money or an option: its money comes out first (`references/account.md` § A
  duty's own wallet), and an open option settles at expiry.
- A duty they wrote themselves that trades Derive: ask, the same way.

## Your first reply

Never file a duty in the turn it is asked, even when the ask names the time, the venue
and the money: the amount set aside is the owner's to confirm, so this reply asks and
waits for their answer.

When they named the money (a budget, the collateral, a size), this reply comes before any
tool call after reading this file, but the one read a condition needs (its price now):
that figure is one trade's need, and the quote waits for filing. Without one, read only
what the floor needs (one quote) and reply.

A duty's money is on the venue before it can trade: a Derive deposit takes
minutes, and the price that set it off may be gone by then. So the first reply settles
the money. It opens with these two, numbered, in this order, before any quote, table
or question about the rule, every time, even when the reply also has to clear up the
rule:

1. **Its own wallet,** said, not asked: "It trades from a wallet of its own, funded by
   one card, so it trades the moment it fires with no card for you to approve." A duty
   that trades always runs from its own wallet; never offer the main wallet for it.
2. **How much to set aside for it, in total,** asked in these words: "How much do you
   want to set aside for this duty in total?" One dollar figure the duty works with for
   every trade it makes; never "per put" or "per trade" in its place (each trade's size
   is one of the rule's questions), and never "it depends": they answer it with a
   dollar figure. Give the floor after it: "one trade needs about $X"
   (a sold put's `strike x size`, a buy's most it costs), and "N at once need about
   $N·X" when it repeats.

Then the rule's own questions (strike, size, how many times, now or later), the bad case,
and any quote. A reply with only the rule's questions is not this reply, and neither is
one that only asks what they meant (sell or buy, now or on that date): the two come
first, that question after them, in the same reply. Per-venue minimums never stand in
for the set-aside question. When their answer already gives a figure, confirm it in
place of asking.

### Why its own wallet

Butler signs hands-free only for a duty's own wallet, so a duty that trades always runs
from one: it trades the moment it fires, with no card to miss; it deposits on the venue
itself; its money has its own account and Platforms row, apart from the owner's; and it
can be copied. Free USDC already in their main options account stays there: the duty is
funded from the main wallet by one card. When they want a card for every trade, or set
aside less than $11 (the venue's minimum deposit), trade it in chat instead.

## Filing it

Never type the duty's program or its `duty_create` fields yourself: `scripts/make_duty.py`
builds both from `scripts/duty_program.py`, the one program every such duty runs. You
write only the rule, then run it.

1. **The rule.** Save one file, `~/duties/<name>/rule.py`, with two functions (below).
2. **Its wallet:** `bevo-wallet create --chain ethereum --label <name>`: an empty wallet.
3. **Build it:**

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/make_duty.py" --name '<TITLE>' --spec '<THEIR ASK>' \
     --wallet-label <name> --set-aside <USD> --need <USD> --times <N> \
     --every 300 --rule ~/duties/<name>/rule.py --param STRIKE=1500
   ```

   - `--name`: its title, what it does and when, at most 38 characters, no chain, size or
     count: "ETH calls every 30 min", "Sell ETH puts below $1,500". It and `--spec` go in
     single quotes: in double quotes the shell eats `$1,500`.
   - `--set-aside`: **the amount they set aside**, never one trade's need. `--need`: what
     one trade needs, as in the first reply. `--times`: how many trades, then it stops.
   - `--every`: 60 for a set time, 300 for a price or a schedule. It runs from the moment
     it is filed; the time, day or price is in `trigger()`, and the runs before it are
     when its money reaches the venue.
   - `--param KEY=VALUE`: each of the rule's figures, read from `P` in the rule, never
     written into it.
   - When they gave one: `--end-at YYYY-MM-DD` (no new trade from that day),
     `--max-loss <USD>` (no new trade once that much of what it deposited is
     gone, counted with nothing open and still gone six hours later, trading nothing while
     it checks) and `--withdraw-on-finish`, so at the end it sends everything back to the
     main wallet itself.
4. **Do what it prints:**
   - `duty_create`: pass that object to the `duty_create` tool exactly as printed. It
     names the saved program by `codePath`; never send `code`, never change a field.
     Then say its `say` line: one funding card, the amount set aside plus 2%, at most $2,
     moved to the duty's wallet on Base, then deposited by the duty. Never ask them for a
     limit in chat: they named it.
   - `error: …`: nothing was built; fix what it names. Under $11 set aside, its wallet
     cannot deposit: offer to trade it in chat instead.

Nothing is filed to watch what it trades: SKILL.md step 7's `derive-lifecycle` duty
watches every option held, in a duty's own wallet too.

## The rule

`rule.py` is plain Python, put into the program as written. It may read `P` (the
`--param` settings), `S` (state kept between runs), `time`, `bevo.read`, and `quote()`,
which runs the helper (`helper.md`) with the same arguments and returns its JSON, or
`{"error": why}`. It never sends a note, writes a status, runs `acp`, or adds a key: the
program does all four.

- `trigger()` returns `(True, "ETH at $1,480")` to trade now, else
  `(False, "ETH at $1,790")`: what it saw, said as the owner would read it. A price is
  `quote("minimum", "--underlying", "ETH").get("spot")`; unread, return
  `(False, "ETH unread")`.
- `order()` prices the trade now with `quote("quote", ...)` and returns
  `(argv, "a line saying it")`, the argv being what follows `derive.py`,
  without a key:
  `["open", "--instrument", i, "--size", s, "--min-premium", p, "--max-collateral", c]`
  for a sold put, `["buy", "--instrument", i, "--size", s, "--max-cost", m]` for a buy.
  `(None, why)` when the quote failed, is not `tradeable`, or raises a safeguard.

```python
STRIKE = float(P["STRIKE"])
SIZE = float(P["SIZE"])


def trigger():
    spot = quote("minimum", "--underlying", "ETH").get("spot")
    if spot is None:
        return False, "ETH unread"
    return spot < STRIKE, f"ETH at ${spot:,.0f}"


def order():
    q = quote("quote", "--product", "cash_secured_put", "--underlying", "ETH",
              "--collateral", f"{STRIKE * SIZE:g}", "--strike", f"{STRIKE:g}")
    if q.get("error"):
        return None, f"the quote failed ({q['error']})"
    if not q.get("tradeable") or q.get("waivable"):
        return None, "the quote is not tradeable now"
    return (["open", "--instrument", q["instrument"], "--size", f"{q['size']:g}",
             "--min-premium", f"{q['min_premium_usd']:g}",
             "--max-collateral", f"{q['collateral']['amount']:g}"],
            f"sell a {q['size']:g} ETH ${STRIKE:,.0f} put for at least ${q['min_premium_usd']}")
```

A time or a schedule compares timestamps, never the clock's hour or weekday (the agent
refuses that under this timer), and reads `S.get("traded_at", 0)`, when the program last
traded: it is set on a fill, never on a miss, so a run a minute later does not trade
again while a missed order is still retried. A set time is one epoch in a `--param`
(`time.time() >= AT`, and `S.get("traded_at", 0) < AT`). A schedule counts from an anchor:

```python
WEEK = 7 * 86400
ANCHOR = 4 * 86400 + 9 * 3600  # a Monday 09:00 UTC (5 January 1970)


def trigger():
    due = ANCHOR + (time.time() - ANCHOR) // WEEK * WEEK  # this week's Monday 09:00 UTC
    if S.get("traded_at", 0) >= due or time.time() - due > 6 * 3600:
        return False, "next sale Monday 09:00 UTC"
    return True, "Monday 09:00 UTC"
```

`make_duty.py` refuses a rule whose `order()` leaves out the quote's bound
(`--min-premium` and `--max-collateral` on a sale, `--max-cost` on a buy), or whose
`trigger()` answers anything but `(True or False, "a line")`.

## What the program does

The same for every duty, and why none of it is yours to write:

- **Set up:** whatever USDC lands in its wallet (the funding card, a
  top-up) it deposits on the venue, and trades nothing in that run: `derive.py deposit
  --plan` works out its own wallet's address on Derive (its PRIME account, or the address
  that opens it), then the
  duty files one `acp trade` there itself, hands-free from its own wallet as its sends
  are. It keeps $0.50 in the wallet so the trade is never cut short. Once it is there it
  says it is ready, and only then reads the trigger. A wallet still empty after 30
  minutes (a funding card declined or left waiting) is said once, with a push.
- **Short** is checked on every run once it is ready, before the trigger matters: the
  owner hears it while there is still time to top up, and again if it fires while short.
  It never deposits on its own past setting up.
- **Its own scripts.** It reads its account with `derive.py account` (a read never files a
  card), and places each order with `derive.py`, run
  twice: the first run files the approval card, the second trades. Both carry `--wallet`
  and `--auto-execute`: the card is its own wallet's and is signed at once, so the second
  run follows within seconds, and the first time its account needs a trading key it sets
  one up the same way.
- **One key per order**, from the trade's count, never a timestamp: a re-fire reuses it,
  and a rerun of a key that ran answers what it did, never trades twice. An order whose end
  is unclear (exit 3) is counted and never sent again.
- **One note per trouble.** While its trigger holds it tries again every five minutes,
  and says each kind of trouble once: an order nobody took, an order refused (with why), a
  quote that failed three times running. Repeats go to its log and its status line; a
  fill, or the trigger passing, clears them.
- **Its limit:** `--times` trades, then it stops itself (put income has none: it stops on its end date).

## By RFQ

Only when the owner asked for it (`rfq.md`):
`order()` adds `"--order", "rfq"` to the same argv, with the same bound. Makers have 20
seconds; when none quotes inside the bound nothing trades (refused, exit 2), and the
duty tries again on its next trigger. Say first that makers may not quote a small size
(`rfq.md`), and offer the order book for it.

## Topping it up

On a short note, in chat: say what it is short and ask if they want to top it up, and by
how much. Nothing moves without their yes. Then `bevo-wallet fund --wallet "<label>"
--amount <usd>`, at least $12 (the venue's $11 minimum deposit plus the $0.50 it keeps:
less never reaches the venue), one card from the main wallet; the duty moves it to the
venue on its next run.

## What comes back

What `derive.py` answers each run, as the program reads it:

| Answer | What it means |
| --- | --- |
| exit 0, `waiting_for` | A card is filed and not signed yet. The same command, same key, on a later run. |
| exit 0 | It ran: the fill, or with `resting` an order placed, not filled (read `derive.py account`). A rerun says it again (`already_done`). |
| exit 2 | Nothing moved: nobody took it at the bound, or it was refused, the reason on stderr. A new key next time. |
| exit 1 | A read failed and nothing moved. The same command, same key, on a later run. |
| exit 3 | It may have moved. Read `derive.py account` before anything else; never retry blind. |

## Stopping it

A duty built with `--withdraw-on-finish` (put income always is) stops itself cleanly:
`duty_update` its params with `"STOP": true` added, every other setting unchanged. It
makes no new trade and waits until nothing ties money to the venue (no position, no
locked collateral, no fill or deposit still landing). Then it withdraws everything free
(a cent under the figure read, less again only after "only $N is free"), waits for that
to reach its wallet (24 hours at most), reads its wallet's USDC on each chain and sends
each back to the main wallet (`bevo-wallet withdraw --amount`, no card), and finishes,
saying what went home. Money that lands on the venue before then is withdrawn too. If the
server files a card for that send instead, the duty says so once and finishes when the
owner's approval has emptied its wallet. Never turn it off or delete it to stop it: its
money would stay in its wallet.

Without it, deleting a duty is refused (409 `duty_venue_not_empty`) while its own
wallet's venue account holds money or a position. Never edit its code to withdraw (a
finished duty must not be edited): bring it home from chat, running or not, as
`account.md` § A duty's own wallet says, then delete it if they asked. A withdrawal lands
in the duty's wallet on Ethereum, less Derive's fee.

## Put income

A put sold every week from its own AI duty wallet, the next one as soon as the last settles,
until an end date, a loss limit or the owner says stop: "put income on Derive", "sell a put
every week", "weekly puts on Derive". Cash only: below the strike the owner PAYS the
difference in cash out of the collateral (never "is paid" it), and it never buys the asset.
Their own wallet is the "AI Wallet" and the duty's is its "AI duty wallet"; never say "main
wallet". Leave out the quote's `others_line`: a strategy runs on one venue. Its rule is built in (`--preset put-income`); write no
`rule.py`. The numbers come from the `STRATEGIES` table in `quote.py`, pinned into the duty
when it is filed.

1. **First reply**, as above. Offer the two versions in plain words and never call either
   "safe", "guaranteed" or "low risk": **Conservative** sells further from the price, so it
   earns less and has to pay out less often; **Aggressive** sells closer, earns more and pays
   out in cash more often. Either way the owner never gets the asset. Ask which, and how much
   to set aside; one put needs at least `min_collateral_usd` from
   `derive.py minimum --underlying <ASSET> --risk <RISK>`, run once per version when the
   owner has not chosen yet.
2. **Second reply, once the version and the amount are confirmed:** quote the first put with
   the version's own numbers; `--risk` sets the tenor, strike distance and delta itself:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying <ASSET> --collateral <SET_ASIDE> --risk <RISK>
   ```

   Make the offer in this order, each part its own paragraph, bad case first:

   > The bad case: if ETH fell 25% from here, this put would cost you about $X, after the
   > premium you keep.
   >
   > The worst case: if ETH went to zero, you would lose your whole $5,000 less the premium.
   >
   > The loss limit stops me selling new puts once losses pass $500. It never cuts a put that
   > is already open, and one week can overshoot it.
   >
   > Then the upside: first put is the ETH $1,500 put, expiring 4 Dec, which pays about 33% a
   > year if ETH ends above $1,500 (the rate is an estimate and holds only while ETH stays
   > above the strike; I sell only when a put pays at least the version's floor).
   >
   > You can stop me anytime. Start?

   `<RISK>` is `conservative` or `aggressive`. The bad case is `bad_case.loss_usd` at a
   `bad_case.fall_pct` of 25%; when it is zero or negative, say the put would still leave them
   up about $X at that fall instead of a cost. The worst case is the
   collateral less `net_premium_usd`; the rate is `apr_pct`, said with its condition. If the
   quote's `strategy.below_floor` is true, say the put pays under the version's floor and
   that nothing is sold until one does. End date and loss limit are theirs; unnamed, offer 13
   weeks and the version's share of the amount set aside (Conservative 10%, Aggressive 20%).
   Only a plain yes to this offer is the yes to file. A new end date, loss limit, amount or
   version is not a yes: quote again with it and ask "Start?" once more.
3. **On a plain yes to "Start?" only.** New terms (end date, loss limit, amount, version) are not a yes: quote again with them and ask "Start?" again. On that yes: `bevo-wallet create --chain ethereum --label <name>`, then build it and do
   what it prints (Filing it, step 4: one funding card, the amount set aside plus 2%, at most $2):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/make_duty.py" --name 'Derive ETH put income' --spec '<THEIR ASK>' \
     --preset put-income --risk <RISK> --wallet-label <name> --set-aside <USD> --need <min_collateral_usd> \
     --end-at <YYYY-MM-DD> --max-loss <USD> --param UNDERLYING=ETH
   ```

   `--risk`, `--end-at` and `--max-loss` are required. It stops only on its end date, the loss
   limit, `STOP` or the owner's close-out, never on a count of trades: a week with no tradeable
   quote, or a put paying under the floor, is skipped and the calendar still runs to the end
   date. It carries `WEEKS` (the weeks to `--end-at`) for its wording only; `--times` is ignored.
   It runs every 300 seconds: no `--every`.

What it does every five minutes: once nothing is open and the last put has settled (no
collateral locked, 20 minutes past its 08:00 UTC expiry), or none was sold yet, it quotes
this week's put by the pinned rule (the strike at least `MIN_BELOW_PCT` under spot with a
delta of `MAX_DELTA` or less and a bid; the expiry nearest 9 days out, a Friday), sized to all
its free USDC. A put paying under `MIN_APR_PCT` is not sold: the duty is `on_hold` and checks
again. While a put is open the duty is `holding` and its locked collateral is not short. The
duty tells the owner of each put itself (`REPORTS_OWN_OPTIONS`), so `derive-lifecycle` skips
its wallet. At the end date, the loss limit or `STOP` it finishes as Stopping it says. Change
`MIN_BELOW_PCT`, `MAX_DELTA` or `MIN_APR_PCT` only when the owner asks.

**Copying a strategy.** "Copy the strategy, not the trades": the follower starts the same
preset and version with their own money, their own AI duty wallet, funding card and trading
key, and each run quotes at their own size. Take it from chat ("start Derive put income,
aggressive, ETH, $2,000" or "copy X's Derive put income"), by steps 1 to 3 for that owner. Never
point `copytrade` at a put duty's wallet: it sees only ACP trades, and a Derive duty cannot
be copied as a duty.

**Closing a put early.** Only on the owner's ask. Chat cannot act for a duty's wallet, so it
goes through the duty's settings. Quote the buyback and say its cost:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buyback --instrument <INSTRUMENT> --size <SIZE>
```

Ask the owner for the most they will pay (a ceiling at or above `total_cost_usd`). On their
yes, `duty_update` the params with `CLOSE_INSTRUMENT` set to the instrument and
`CLOSE_MAX_COST` to that ceiling, every other setting unchanged. The duty buys the put back
at no more than the ceiling and then sells no new put until the next expiry window.

**A newer table.** When a running duty's pinned numbers (`MIN_BELOW_PCT`, `MAX_DELTA`,
`MIN_APR_PCT`) differ from the installed `STRATEGIES`, say so, name both, and offer to
`duty_update` the params to the installed numbers. Change nothing without their yes; the
put already open is untouched.

## Say to the owner

First reply: "I can set that up as a duty that trades by itself when ETH drops below
$1,500. Two things first:
1. **Wallet:** it trades from a wallet of its own, funded by one card, so it sells the
   moment ETH crosses, with no card for you to approve in time.
2. **How much do you want to set aside for this duty in total?** One 0.5 ETH put at
   $1,500 needs about $750.
And for the put itself: which strike, what size, and once or each time it drops?"

Short: "Your ETH put duty has $400 free on Derive; its next put needs $750. Want to top
it up by $350?"
