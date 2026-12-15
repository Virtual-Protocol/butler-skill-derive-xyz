# A duty that trades options

The portfolio sync tells the owner of every option's expiry, and `derive-put-delivery` only
watches and reports (SKILL.md Duty usage). This file is for any trade the owner wants to happen
later, without them in the chat: set off by a condition (a price, a move, any signal), at
a set time, or on a schedule, once or again and again. That is a duty whose own code
trades, never a trade filed from chat now.

For every duty here, `DERIVE_SCRIPTS` is what
`echo "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts"` prints and `LANGUAGE` is this
chat's (`en`, `ko`, `zh`). A duty's own new wallet is made on the owner's yes to its rules;
no cards.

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
`duty_list` is read (SKILL.md Duty usage, or before filing any duty here), settle them first:

- **`options-lifecycle` and `options-account`**: they only read and report. Delete each
  with `duty_delete`, without asking, and say so in one line ("I removed your old options
  watcher; the portfolio sync tells you about expiries now"). Also delete a filed
  a filed duty titled "Derive options to expiry" the same way.
- **`options-put-delivery`, `options-order-manager`, or any options duty with a wallet of its
  own**: it moves money. Never delete it unasked, and never file a `derive-put-delivery` or
  `derive-order-manager` for an instrument it names: two duties would both buy on
  assignment, or both work the order. Tell the owner what it does and ask whether to delete
  it; on their yes, `duty_delete`. Butler refuses to delete one whose wallet's Derive account
  still holds money or an option: its money comes out first (`references/account.md` § A
  duty's own wallet), and an open option settles at expiry.
- A duty they wrote themselves that trades Derive: ask, the same way.

## Your first reply

Auto-roll, or an owner who wants steady income, has its own first reply: the pitch in
§ Put income, not this one.

Never file a duty in the turn it is asked, even when the ask names the time, the venue
and the money: the amount set aside is the owner's to confirm, so this reply asks and
waits for their answer.

When they named the money (a budget, the collateral, a size), this reply comes before any
tool call after reading this file, but the one read a condition needs (its price now) and
the two reads of § Where the money is: that figure is one trade's need, and the quote waits
for filing. Without one, read only
what the floor needs (one quote) and reply.

A duty's money is on the venue before it can trade: a Derive deposit takes
minutes, and the price that set it off may be gone by then. So the first reply settles
the money. It opens with these two, numbered, in this order, before any quote, table
or question about the rule, every time, even when the reply also has to clear up the
rule:

1. **Its own wallet,** said, not asked: "It trades from a wallet of its own, funded by
   one card, so it trades the moment it fires with no card for you to approve." A duty
   that trades always runs from its own wallet; never offer the AI Wallet for it.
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
place of asking, and say what § Where the money is finds about it.

### Why its own wallet

A duty that trades always runs from its own wallet: it deposits on the venue itself; its
money has its own account and Platforms row, apart from the owner's; and it can be copied.
When they want a card for every trade, or set aside less than $11 (the venue's minimum
deposit), trade it in chat instead.

### Where the money is

The funding card draws only on the AI Wallet; free USDC in their Derive account never
funds a duty and stays there until withdrawn. For every duty that trades (a rule,
auto-roll, a worked order), once a figure is named, read both in the same turn:
`bevo-read assets` `cashUsd` (the AI Wallet) and `account` `freeForNewPutsUsd` (their
Derive account). When `cashUsd` is under the amount set aside plus the bridge (2%, at most
$2), say so with both figures before anything is filed: "Your AI Wallet holds $92 and $312
is free in your Derive account, so the $315 can't be moved to the duty yet." Then offer
what fits, and file nothing until they choose:

- **Move it first:** withdraw from their Derive account to the AI Wallet
  (`references/account.md` § A withdrawal: two cards, usually 5-10 minutes), then the duty.
- **Set aside less:** what the AI Wallet holds.
- **One order at their price, where the money already is:** a resting order from chat
  (`references/resting.md`), one card, and it fills without them, with no duty and no
  move. Only for a single order that waits for its price; anything that reacts to a fill,
  a price or a time (a second leg after the first fills, exits, re-pricing, a schedule)
  is a duty.

Neither covers it: say how much is short, and file nothing.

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
     AI Wallet itself.
4. **Do what it prints:**
   - `duty_create`: pass that object to the `duty_create` tool exactly as printed. It
     names the saved program by `codePath`; never send `code` or `brief` (a `brief` has the
     agent's coder write a different program), never leave out or change a field.
     Then say its `say` line: one funding card, the amount set aside plus 2%, at most $2,
     moved to the duty's wallet on Base, then deposited by the duty. Never ask them for a
     limit in chat: they named it.
   - `error: …`: nothing was built; fix what it names. Under $11 set aside, its wallet
     cannot deposit: offer to trade it in chat instead.

Nothing is filed to watch what it trades: the portfolio sync tells the owner of every
option's expiry, in a duty's own wallet too.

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

## Never refuse its own order

A duty you write (a custom rule, or any code that copies this program) never refuses or skips
its own order, buyback included, because of its own cash or margin estimate (`freeForNewPutsUsd`,
a collateral reserve, "only $N is free"). No `if cost > free: return`. It may warn, once, then
always sends the order and lets Derive accept or refuse it; a refusal is told and tried again.
A buyback is never blocked. Its own figure can be stale or too strict: Derive's margin is the
only one that counts. Once it is finishing or buying back, its status says so, not the last
"puts open" line.

## What the program does

The same for every duty, and why none of it is yours to write:

- **Set up:** whatever USDC lands in its wallet (the funding card, a
  top-up) it deposits on the venue, and trades nothing in that run: `derive.py deposit`
  moves it to its own wallet on Ethereum (one `acp trade` with no recipient), then, run
  again under the same key once that has landed, sends it from there to its account's
  deposit address on Derive (its PRIME account, or the address that opens it), each step
  hands-free from its own wallet. It moves all of the wallet's cash, to the cent. Once it
  is there it says it is ready (`bevo.ready()`), and only then reads the trigger. A wallet still empty after 30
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

On a short note, or a `margin_low` one, in chat: say what it is short and ask if they want to
top it up, and by how much (a margin top-up: the $N the note named). Nothing moves without their yes. Then `bevo-wallet fund --wallet "<label>"
--amount <usd>`, at least $11 (the venue's minimum deposit: less never reaches the venue),
one card from the AI Wallet; the duty moves it to the venue on its next run.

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
each back to the AI Wallet (`bevo-wallet withdraw --amount`, no card), and finishes,
saying what went home. Money that lands on the venue before then is withdrawn too. If the
server files a card for that send instead, the duty says so once and finishes when the
owner's approval has emptied its wallet. Never turn it off or delete it to stop it: its
money would stay in its wallet.

Without it, deleting a duty is refused (409 `duty_venue_not_empty`) while its own
wallet's venue account holds money or a position. Never edit its code to withdraw (a
finished duty must not be edited): bring it home from chat, running or not, as
`account.md` § A duty's own wallet says, then delete it if they asked. A withdrawal lands
in the duty's wallet on Ethereum, less Derive's fee.

## Put income (auto-roll)

A put sold every week (every day or month when the owner names it) from its own AI duty
wallet, the next one as soon as the last settles, until an end date, a loss limit or the owner says stop. ETH or BTC, on Derive. Cash only:
below the strike the owner PAYS the difference in cash out of the collateral (never "is
paid" it), and it never buys the coin. Their own wallet is the "AI Wallet" and the duty's is
its "AI duty wallet"; never say "main wallet". Its rule is built in (`--preset put-income`); write no
`rule.py`. The numbers come from the `STRATEGIES` table in `quote.py`, pinned into the duty
when it is filed. It comes in two versions, **Conservative** and **Aggressive**; never call
either "safe", "guaranteed" or "low risk". An owner who names their own limits (how far below
the price, the delta cap, the yearly floor) gets them in place of the version's, each inside
`OWN_LIMITS` in `quote.py`; the numbers they did not name stay the version's. Take them when
they name them; never offer or ask for them: the pitch has the two versions only.

**Their own roll.** "Daily puts", "every day", "a put a month": add `--roll daily|weekly|monthly`
to the quote, to `minimum` and to `make_duty.py`, alone or with `--risk`; never with `--tenor` or
`--expiry`. Never offer or ask for it: unnamed, it is weekly and the pitch says week. Named, say
day or month in the pitch and the offer where it says week. It never makes the version `custom`.
A daily put is sold at 08:20 UTC for the next day's 08:00 expiry, and a start between 08:00 and
20:00 UTC takes tomorrow's.

**When to offer it.** First, before any single put, when the owner wants to earn steadily:
"steady yield", "regular income", "passive income", "income from puts", "every week", "every day",
"daily puts", "keep earning", or what you recommend for earning from options. And whenever they ask for it:
"auto-roll", "put income", "sell a put every week", "keep rolling my puts". Not when they
named one put (a strike or a date), want to end up owning the coin, or named another venue
or a coin other than ETH or BTC: that is one put (`selling.md`). Offering it is not choosing
a trade: **never name a coin they did not**; ask.

Its replies are short: a bold label, a few bullets, the question on its own line. Never a
paragraph where a bullet will do.

1. **The pitch, your first reply.** It replaces "Your first reply": the wallet (its own)
   and the venue (Derive) are fixed, so it says them and asks only the version, the coin and
   the amount. No tool call before it but each coin's floor per version,
   `min_collateral_usd` from `derive.py minimum --underlying <ASSET> --risk <RISK>`. In this
   shape:

   > For steady income, I recommend our **auto-roll** skill.
   >
   > **How it works:**
   > - Each week, I sell one put on Derive below the price. You keep the fee.
   > - When it ends, I sell the next one by the same rule.
   > - If the price ends the week below the put, you pay the difference in cash.
   > - It runs from its own AI duty wallet: you approve one card to fund it, then nothing.
   >
   > **Two versions:**
   > - **Conservative:** at least 10% below the price. Earns less, assigned less often.
   > - **Aggressive:** at least 4% below the price. Earns more, assigned more often.
   >
   > **To start, tell me:**
   > - **Version:** Conservative or Aggressive?
   > - **Coin:** ETH (from about $150) or BTC (from about $540)?
   > - **Amount:** set aside your $500 for it?

   The percentages are each version's `min_below_pct`; the floors are each version's own. A
   coin they named: no coin line, and the amount line says it ("set aside your $500 for it
   on ETH?"). No amount named: "how much do you want to set aside for it in total?" Only
   what is still missing is asked. Once the amount is confirmed, § Where the money is
   before the quote.
2. **The first trade, once the version, coin and amount are confirmed.** Quote it with the
   version's own rule; `--risk` sets the tenor, strike distance and delta itself (add
   `--roll <ROLL>` only when they named one):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying <ASSET> --collateral <SET_ASIDE> --risk <RISK>
   ```

   Then offer it in this shape, what it can cost before what it earns:

   > Here's the first trade for your $500, Aggressive:
   >
   > - **Sell:** ETH $1,400 put, ends 4 Dec
   > - **If ETH ends below $1,400:** you pay the difference (about $35 at $1,300)
   > - **If ETH falls 25%:** about $90 lost, after the fee you keep
   > - **Worst case:** ETH at zero loses your $500, less the fee
   > - **You earn:** $2.84 now, about 23% a year while ETH stays above $1,400
   > - **Fees:** $0.69, all Derive's, no Virtuals platform fee
   > - **After that:** a new put every week (day, month); none sold that pays under 15% a year
   > - **Stops:** 24 Feb, or once losses pass $100. Or anytime you say. The limit never cuts
   >   an open put, and one week can overshoot it.
   >
   > Start?

   All from the quote: the put (`strike`, `expiry`); the difference is `below_strike`
   (`pay_usd` at `price`), never worked out yourself; **If ETH falls 25%** is `bad_case.loss_usd` at a
   `bad_case.fall_pct` of 25%, and when it is zero or negative the line says they would
   still be up about $X; **Worst case** is the collateral less `net_premium_usd`; **You
   earn** is `net_premium_usd` and `apr_pct`, always with its condition; **Fees** as SKILL.md
   step 3 says them; the floor is `strategy.min_apr_pct`. If `strategy.below_floor` is true,
   say this week's put pays under the floor and nothing is sold until one does. End date and
   loss limit are theirs; unnamed, offer 13 weeks and the version's share of the amount set
   aside (Conservative 10%, Aggressive 20%). A daily roll's yearly figure is always said with its
   condition ("about 23% a year while ETH stays above $1,400, if every daily put sells at this
   price"). A daily put on a small amount that is not `tradeable` or is `waivable`: say so,
   offer weekly, file nothing. Each of `warnings` is one more bullet, as
   written. A refused quote: its reason as written, and stop.

   Before an owner's first put ever, these come just before "Start?", a yes to each:

   > Since it's your first put, I need a yes to each:
   > - If ETH falls hard, you take the loss.
   > - Your money is locked until each put ends.
   > - Only the fee is guaranteed.

   Only a plain yes to this offer is the yes to file. A new end date, loss limit, amount,
   coin, version or limit is not a yes: quote again with it and ask "Start?" once more.

   **Their own limits.** "At least 7% below", "delta under 0.2", "nothing under 12% a year":
   add `--min-below-pct 7`, `--max-delta 0.2`, `--min-apr-pct 12` to the same quote, with
   `--risk` the version they chose (it fills the rest; none chosen yet: ask it as in the
   pitch). Never guess a limit they did not say. The quote's `strategy.risk` is then `custom`:
   the offer says "your own limits" with all three numbers, "based on Aggressive", and the
   default loss limit is that version's share. A refusal (a limit outside `OWN_LIMITS`, or no
   put fits all of them now) is said as written, with the version's own number
   offered in its place; file nothing.
3. **On a plain yes to "Start?" only.** `bevo-wallet create --chain ethereum --label <name>`,
   then build it and do what it prints (Filing it, step 4: one funding card, the amount set
   aside plus 2%, at most $2):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/make_duty.py" --name 'Derive ETH put income' --spec '<THE OFFER>' \
     --preset put-income --risk <RISK> [--roll <ROLL>] --wallet-label <name> --set-aside <USD> --need <min_collateral_usd> \
     --end-at <YYYY-MM-DD> --max-loss <USD> --param UNDERLYING=ETH
   ```

   With their own limits, the same `--min-below-pct`, `--max-delta`, `--min-apr-pct` the quote
   took, and `--need` from `derive.py minimum` run with them too.

   `<THE OFFER>` is what they said yes to, in one sentence, never their first words alone, naming
   the roll (a put a day, a week or a month), with all three of the version's limits from the quote's `strategy` (`min_below_pct`,
   `max_delta`, `min_apr_pct`): "Sell one ETH put a week on Derive, Aggressive (at least 4%
   below the price, delta at most 0.30), none sold in a week paying under 15% a year, with
   $500 set aside, until 8 Mar or $100 lost"; with their own: "Sell one ETH put a week on
   Derive, your own limits based on Aggressive (at least 7% below the price, delta at most
   0.20), none sold in a week paying under 12% a year, ...". It is the duty's description and what the
   filing's intent check reads: a limit left out of it holds the filing. `--risk`, `--end-at` and `--max-loss` are required. It stops only on its end date, the loss
   limit, `STOP` or the owner's close-out, never on a count of trades: a week with no tradeable
   quote, or a put paying under the floor, is skipped and the calendar still runs to the end
   date. It carries `ROLL` and `ROLLS` (the rolls to `--end-at`) for its wording only; `--times`
   is ignored.
   It runs every 300 seconds: no `--every`. It tells the owner of each of its own puts, so its
   funding card is not a trade's card.
   Once filed, say the card and stop: no list of what they could change next.

What it does every five minutes: once nothing is open and the last put has settled (no
collateral locked, 20 minutes past its 08:00 UTC expiry), or none was sold yet, it quotes
this week's put by the pinned rule (the strike at least `MIN_BELOW_PCT` under spot with a
delta of `MAX_DELTA` or less and a bid; the expiry by `ROLL`: weekly the nearest 9 days out, a
Friday, at least 24 hours away; daily the nearest 1 day out, at least 12 hours away; monthly the
nearest 28 days out, at least 24 hours away), sized to all
its free USDC. A put paying under `MIN_APR_PCT` is not sold: the duty is `on_hold` and checks
again. While a put is open the duty is `holding` and its locked collateral is not short. The
duty tells the owner of each put itself (`REPORTS_OWN_POSITIONS`), so the portfolio sync
sends no expiry notice for its wallet. At the end date, the loss limit or `STOP` it finishes as Stopping it says. Change
`MIN_BELOW_PCT`, `MAX_DELTA` or `MIN_APR_PCT` only when the owner asks, and only after a
quote with the new limits passes (as "Their own limits" says): `duty_update` the params with
the quote's `strategy` numbers and `RISK` set to its `strategy.risk`, every other setting
unchanged. To change the roll of a running duty, `duty_update` `ROLL` and `ROLLS` (the rolls left
to `END_AT`) together, after a quote with `--roll` passes. Never `duty_update` a limit the quote
refused.

**Closing a put early.** Only on the owner's ask. Chat cannot act for a duty's wallet, so it
goes through the duty's settings. Quote the buyback and say its cost:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buyback --instrument <INSTRUMENT> --size <SIZE>
```

Ask the owner for the most they will pay (a ceiling at or above `total_cost_usd`). On their
yes, `duty_update` the params with `CLOSE_INSTRUMENT` set to the instrument and
`CLOSE_MAX_COST` to that ceiling, every other setting unchanged. The duty buys the put back
at no more than the ceiling and then sells no new put until the next expiry window.

**Part collateral.** Only when the owner asks to post less than strike x size; never offer it.
Before the quote, the warning `selling.md` § Part collateral gives, in their words: Derive may
close a put out at a loss before expiry, and the duty's whole Derive account is at risk, not
just the share posted (in a duty that is the duty's own account, never the AI Wallet's). Then
add `--collateral-pct N` to the quote, to `minimum` and to `make_duty.py`; `strategy.risk` is
then `custom` ("your own limits, based on ..."). The offer adds three bullets from the quote:
**Posted** (`collateral.amount`, N% of `collateral.full_usd`), **Derive closes it out below**
(`margin.wipeout_price`) and the yearly figure on the full cover (`apr_pct`). `<THE OFFER>` must
name the share as "N%" (`make_duty.py` refuses it otherwise) and say Derive may close it out.
The 1.5x floor is our suggestion on Derive's initial margin (`venue.md` § Margin): under it, or
with Derive's margin unread, the quote and the open only warn (say it; 100% always works) and
Derive decides on the order. Every put-income duty
carries `COLLATERAL_PCT` (100 unless they named one), an ordinary setting like the others; a rule
of your own posting part collateral passes `--collateral-pct` to its quote and open, and the
duty's `--spec` names the share.

While a part-collateral put is open the duty reads Derive's margin every run (`account
--collateral-pct`). Under Derive's initial margin it says once per episode: top it up by $N
(enough to reach 1.5x Derive's margin, at least $11), or buy it back; status `margin_low`, no new
put. A top-up is the owner's card (§ Topping it up); the duty never funds itself. A close-out is
only Derive's own word: its account under liquidation, or Derive's liquidation record (`account
--liquidations-since`, `public/get_liquidation_history`) naming a put that is gone or shrunk
before expiry. Then it is said once (with that evidence), booked as closed out and never settled
later, and the duty finishes: what is left goes home. A put gone any other way (bought back from
chat, or by any order signed for the duty's wallet) is said once as bought back outside the duty,
booked as closed, and the duty keeps running. Derive's record unread: one note, no new put, and it
asks again each run; it never finishes on a guess. Its margin unread with such a put open: one note, no new put
(the duty's own pacing; an order the owner asks for is never refused on it). A buy-back is never
refused for collateral: its only bound is the `--max-cost` ceiling, and Derive decides.

**A newer table.** Never for a duty whose `RISK` is `custom`. When a running duty's pinned numbers (`MIN_BELOW_PCT`, `MAX_DELTA`,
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

Short: "Your ETH put duty has $400 free on Derive; its next put needs $750, so Derive may
refuse it. It still tries. If Derive refuses for funds, want to top it up by $350?"

## Copy trading

A copy duty follows another owner's published Derive duty. The platform runs these commands,
never the chat: `copy-setup` and `copy` inside the copy duty on its own wallet, the venue exit
(`venue.py withdraw`) at its Stop, `copy-watch` and `copy-grant` in its verifier. Each answers one
JSON line with `ok`.

| Command | What it does | Answer |
| --- | --- | --- |
| `python3 scripts/derive.py copy-setup --idempotency-key K [--usd N]` | Sets up the trading key, then moves all of the wallet's cash onto Derive (a bridge to its own wallet on Ethereum, then a send to Derive's deposit address), under `K:deposit:<n>`. With `--usd N` (a copy whose duty runs several skills), it moves at most $N of the wallet's cash in all under K, the bridge's and Derive's fees coming out of it, and a bridge that reached Ethereum counting in full even when the send after it was refused (its cash stays in the wallet), so no rerun moves more than $N; N under $11, the copy minimum (Derive's own minimum deposit), answers `fatal: "below_minimum"` at once. K keeps the budget of its first run: a rerun with another `--usd`, or none, still runs with the first (and says so once on stderr). Once a deposit is sent, the run reads Derive every 10 s for up to 150 s and, when the cash shows, sets the key up and answers ready in that same run. Run again until ready; once ready it stays ready. | `{ready: true}`, `{ready: false, reason: "setting_up"}`, or `{ready: false, fatal: "below_minimum" \| "deposit_failed"}`, with `budgetUsd` (the budget K keeps) when it has one. Every answer carries `stages`: the UTC time (`2026-12-09T10:00:00Z`) each of `cash` (enough cash in the wallet to deposit), `bridge` (bridge filed), `bridged`, `sent` (sent to Derive), `credited` (Derive shows it), `key` (trading key set up) and `ready` was first reached under K; each is also a line on stderr. Without a budget, or with one of $11 or more, `below_minimum` comes only an hour after the first run under K with less than $11 seen in all, and never after a deposit was sent. With a budget, a run does not answer ready while $11 or more of it is left to move and that hour has not passed (the rest of the copy's funding may still be on its way to the wallet); after the hour it answers ready with what is on Derive. For ten minutes after an exit emptied the account it deposits nothing |
| `python3 scripts/derive.py copy --action '<json>' --idempotency-key K` | Sizes the copied action to this copy and fills it at most once (immediate-or-cancel, or RFQ when the leader used RFQ), trying again while nobody takes it. | `{status: "executed", fill: {quantity, amountUsd, price, venueRef}}` or `{status: "skipped", reason, detail?}` |
| `python3 scripts/derive.py copy-watch [--cursor C]` | Reads, signing nothing with the wallet and filing no card: what the wallet's account is worth at the mark (`equityUsd`), its free USDC (`cashUsd`), all it has deposited and withdrawn (`flows`, from Derive's deposit and withdrawal history), its positions, and its fills from Derive's trade history after `C`, oldest first, at most 100. With no `C`: no fills, and a cursor after the newest trade. No account, or no trading key ever set up: `notUsed: true`. A lapsed or refused key: exit 1, `error.code: "no_credential"`. Derive asking it to slow down: exit 1, `retry: true`, `error.code: "rate_limited"` (read again shortly). A failed read, or positions that do not yet match the trades (tried again next tick; after 10 minutes the positions are taken as they are): exit 1. The cursor carries the subaccount list (listed again every 10 minutes, or at once when a balance moves) and the flow totals (the four histories are read again only when a balance moves or the list is). Reads are one after another. | `{schema: 1, asOf, equityUsd, cashUsd, subaccounts, flows: {depositedUsd, withdrawnUsd, transferredOutUsd, unvaluedOut?}, positions, account, fills, cursor}`: `account` has `precheck`'s rows (`freeUsd`, `inTransitUsd`, `positions`, `orders`, `held`) and adds up to `equityUsd`: as the close-out view counts it, a sold put is worth 0 and its buy-back comes out of `freeUsd` (USDC less resting orders), which adds up at any share of collateral |
| `python3 scripts/derive.py copy-grant [--resume P --signature S]` | Verifier only: a read-only key (no trading scope, bound to the subaccounts then) for `BEVO_VERIFY_WALLET`, after the wallet signs its login, the key, and cutting a replaced key to 20 minutes. `P` carries the key between steps, in env `BEVO_VERIFY_PENDING` (a command line is readable by every user on the host); `--resume P` still works, and the two given and different are refused. | `{needsSignature: {kind, payload, purpose}, pending}`, then `{credential: {key, address, expirySec, subaccounts}, expiresAt}` |
| `python3 scripts/venue.py withdraw --walletid W --address A --all --json --idempotency-key K` (also `venue.py withdraw --idempotency-key K`, and `derive.py copy-exit --idempotency-key K`, the same code) | Cancels resting orders, closes every option at a fair price (the top of the book within 10% of Derive's mark, or at most $1 off it for the whole position; each order labelled with K), withdraws all free USDC to the copy's own wallet. An option that cannot be closed now is `kept` and the free cash leaves without it; a close that filled in this run, or is not finished, holds the cash for the next run, so the usual exit pays one withdrawal fee. A withdrawal whose card waits is carried on by the next run, never filed twice. Run again until empty: never while a deposit is still on its way to Derive. Once empty, the next `copy-setup` on that wallet starts afresh. | `{ok, venue, mode, moved, pending, kept, empty, withdrawalSent, holdUntil}`: `withdrawalSent` is everything withdrawn under K so far, net of Derive's fee, not this run's alone; `holdUntil` (unix seconds) the latest expiry plus 2 hours of an option that cannot be closed now, left out when there is none (null on the one-line answer of `venue.py withdraw --idempotency-key K` and `copy-exit`) |

### Sizing a copied action

- **Open:** spend = `cashFraction` x (the copy's free USDC on Derive + `book.cashUsd`, the
  server's count of the copy wallet's cash and the copy's free cash on its other skills), so it
  spends that share of the copy's whole cash. Only the free USDC on Derive is spent: an open
  that would need more takes what is there.
- **Sold put:** contracts = spend / strike, down to Derive's step. Sold at no less than the
  leader's price less 5%.
- **A part-collateral put** (the leader's open carries `instrument.collateralPct` under 100): the
  copy sells the size whose own `copy-watch` reading comes to the action's `cashFraction`, since the
  server holds a copy's fill to its action on that reading (5% over stops the copy). With u the
  copy's USDC on Derive (less resting orders), C its sold puts' strike x size now and T = u +
  `book.cashUsd`: strike x contracts = f x T x C / (u - f x T). A copy that followed every open lands
  on the leader's own share; it is capped so its USDC stays at least the leader's share (rounded up to
  the whole percent) of its cover, never thinner than the leader. Where that would leave the copy's
  own account at 98% of full cover or more (it holds less than the leader did: a late copy, say), it
  sells at full cover as any other open. Derive decides on its margin: a refusal for margin is skipped
  `margin`, nothing traded.
- **Bought option:** contracts = what spend buys at the leader's price plus 5%, Derive's fee
  included, down to the step.
- **An open's price** is held to 5% off the leader's and to 10% off Derive's mark or $1 for the whole
  order if that is more (the teardown's fair-close edge), whichever is better for the copy: a buy pays
  at most the lower of the two, a sale takes at least the higher.
  What the book does not take at that price is not filled. An open against the side the copy
  already holds in that option is skipped (`opposite_held`).
- **Close:** `positionFraction` of what the copy holds in that option on the same side (all
  of it from 0.999), reduce-only, no further off Derive's mark now than 10%, $1 for the whole
  amount, or a tick, whichever is more, wherever the leader filled.
- **Nobody takes it:** priced afresh and tried again 10 s later. An open keeps its price limit, for up to
  60 s and never past its expiry. A close has four tries, its 10% widening to 15% and 25%; when the
  platform sends it again (`retry` on the action) it goes on to 25% and 40%, never without a limit.
  Then it is skipped `not_filled`: nothing traded. An order that may have traded is never tried again.
- A sold call is never copied: it is backed by the asset, not cash.

A copied order files no card and asks the Butler to sign nothing: it is signed by the trading
key alone. So are the exit's cancels and closes: its one wallet signature is the withdrawal (with
its login), and a trading key's when the copy was stopped before it had one. Every exit close is labelled `cp-` + the first 20 hex of sha256(the exit's key).
The only typed data a phase asks the wallet to sign is Derive's `Action` with the session-key module
(setup, grant, and that one exit) or the withdrawal module (exit); the copy block declares none, and the tests pin it. The only messages signed are a
millisecond timestamp (Derive's login).
Known limit: the trading key lasts a year and is renewed in its last 30 days with the wallet's
signature, which a copy that is copying cannot give; a copy running for about 11 months or more
stops trading until it is set up again.

Skip reasons: `below_minimum`, `venue_cash_short`, `margin`, `nothing_held`, `price_unknown`,
`opposite_held`, `fraction_unknown`, `not_ready`, `not_filled`, `expired`, `unsupported`, `unclear`.
Running the same key again answers the same outcome and never places a second order.

### What a copy follows

In the verifier (`BEVO_VERIFY=1`), `copy-watch` reads with `BEVO_VERIFY_CREDENTIAL`, runs no
Butler command, waits at most 3 s in all on Derive's rate limit and keeps nothing but the cursor. It adds `subaccounts: {total, readable}` and
each fill's `clientRef` (its order's label, as Derive keeps it). It reads nothing but Derive:
the wallet's own USDC is the server's to add.

`flows.transferredOutUsd` is everything that left for someone else: spot transfers and
withdrawals to another wallet (any asset), an option or perp moved to another wallet at less than
its mark, and an order's `extra_fee` beyond the platform's own. A non-USDC row is priced at
Derive's spot price when first read, and the cursor keeps that price. `flows.unvaluedOut: true`:
something left that has no price, or went into a vault.

Every trade on every instrument is a fill, with `fill.markPrice` (the trade row's mark) and
`fill.adverseUsd`, what it gave away against that mark (a buy above it or a sale below it, times
the quantity). A fill more than 25% worse than the mark and by over $1 is `offMark: true`: a
leader's open is then never a signal, and a copy's `adverseUsd` is booked as taken out. The server
compares no prices; this rule is the skill's. A perp or
spot fill has `copyable: false`: it is never a signal. A liquidation shows in no trade history
(checked live 2026-12-15): the position just changes. When positions moved with no trade to show it,
or an option was transferred, `copy-watch` reads `public/get_liquidation_history` for its
subaccounts (public: no key) and each bid's change to a position (`amounts_liquidated`: a long taken
reads negative, a short positive; the cash slice is left out) is a close, `forced: true`, `route:
"liquidation"`, keyed `derive-xyz:<subaccount>:liq:<bid operation id>:<instrument>`, with
`positionFraction`, no price (Derive prices a bid for the whole account) and no fee. A transfer row
for the same change within a minute of the bid is that bid, never a second close. With no auction to
explain the move, or the history unread (said on stderr), nothing is made up: the mismatch is read
again as before. An option held past its expiry that Derive no longer shows
settled with no trade row: it is reported once as a close, `settled: true`, `route: "settlement"`,
keyed `derive-xyz:<subaccount>:settle:<instrument>`, at its settlement value per unit (from
Derive's public settlement price; the read waits until Derive prints it), with `realisedUsd`
against the entry price the cursor kept (null when it had none) and no fee.
A copy labels each order and RFQ `cp-` + the first 20 hex of sha256(its action's idempotency key).

`copy-watch` walks forward from the positions it kept for the cursor through Derive's trade
history (each read goes 2 s back past the cursor and drops trades it already returned), so an
order that fills in several rows is one fill, a trade through zero is a close and then an open
(keyed `:flip`), the legs of one quote are keyed with their instrument name added, and a
position transfer (`is_transfer`) is no fill unless Derive liquidated it (above). The cursor
is `v3.<base64url of zlib JSON>` (at most 4 KB): the time, the positions then, the trades
returned within the overlap, and resting orders' running totals.

Each of `copy-watch`'s fills is keyed from Derive's trade rows alone: an RFQ by its quote id
(route `rfq`), an order's taker rows as `derive-xyz:<subaccount>:<order id>` (route `ioc`), and
each piece it filled resting (maker) with `:<what the order has filled so far>` added (route
`gtc`). Derive no longer finds an order once it has filled, so nothing else is read. A fill's own
answer carries the same key, so a fill is one signal whoever reads it. An open carries `spendUsd`,
what it locked (a sold put) or cost (a bought option), and `venueCashBeforeUsd`, the free USDC at
Derive before it, worked back from the account now through the fills since. A sold put posted on
part collateral (its subaccount's USDC just after it, worked back the same way, under 99.5% of every
sold put's strike x size there) carries `instrument.collateralPct`, that share; its `spendUsd` is the
strike x size x that share, this put's part of the USDC, and `venueCashBeforeUsd` all the USDC there
after it, the premium counted. Derive keeps no share per order, so the share is the subaccount's. A
leader's fill and a copy's own are read the same way. The server divides
the first by the second plus the duty wallet's own USDC, which only it reads, for the share
copiers follow. A close carries
`positionFraction` of what was held before it, and `fill.realisedUsd` when Derive gives it (or
the position's entry price does). Every fill carries `fill.feeUsd`, what Derive charged for it
(a trade split into a close and a new open splits its fee by quantity). A sold call is listed as
it is; `copy` does not follow one.

Inside any duty with its own wallet, a filled `open`, `buy` or `close` also answers
`copy: {schema: 1, idempotencyKey}`, the key that fill has in `copy-watch`. The duty passes it to
`bevo.copy_report`, which only rings the doorbell: the platform's verifier then reads the venue at
once. The duty calls `bevo.ready()` once it is funded and can trade.

A duty that skips both is still heard: in a leader's own duty run (a duty session, not a copy, not
the verifier), derive.py rings the doorbell itself after every filled `open`, `buy` or `close`, and
says ready itself the first time its trading key reads the account with at least $11 free on
Derive, once per duty version. Both go to this container's runtime through `bevo-copy`, which
forwards a doorbell only while the duty is published. From a chat, and on an image without
`bevo-copy`, nothing is said. The duty's own calls stay harmless: the runtime takes one ring per
5 s and one ready per version.
