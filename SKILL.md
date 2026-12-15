---
name: derive-xyz
description: Options on Derive (derive.xyz) - sell a put for income, buy a call or put, close early, deposit, check, withdraw.
version: 0.3.3
metadata: {"butler":{"moneyMoving":true,"keywords":["derive","derive.xyz","derive options","options on derive","sell a put on derive","buy a call on derive","buy a put on derive","my derive account","my derive positions","derive balance","free usdc on derive","deposit to derive","deposit into derive","withdraw from derive","close my derive option","buy back my derive put","sell my derive call back","derive limit order","cancel my derive order","derive rfq","put income on derive","weekly puts on derive","what does derive list","steady income on derive","auto-roll on derive","sell a put every week on derive","derive order manager"],"requires":{"bins":["python3","node","bevo-read","bevo-wallet","acp"]},"venue":{"id":"derive-xyz","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://www.derive.xyz","name":"Derive","chains":["evm"],"icon":"assets/icon.png"},"templates":["derive-put-delivery","derive-order-manager"],"copy":{"schema":1,"markets":["options"],"entry":"scripts/derive.py","setup":["python3","scripts/derive.py","copy-setup"],"copy":["python3","scripts/derive.py","copy"],"watch":["python3","scripts/derive.py","copy-watch"],"grant":["python3","scripts/derive.py","copy-grant"],"hosts":["api.derive.xyz"],"minDepositUsd":11,"signalExpirySec":120}}}
---

## When to use

Options on **Derive** (derive.xyz). **First, before any command,** which skill the ask is for:

- **They named Derive:** this skill.
- **They named another venue** (Paradex, Rysk, any other): not this skill; run nothing.
- **No venue named** ("sell a put"): if no other installed skill trades options, go
  ahead and say "on Derive" in your first reply. If one does, ask once which venue, naming
  only installed ones ("Derive or Paradex?"), and run nothing, not even `account`, until
  they answer. The answer holds for the rest of the chat.

Run every command in place as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" <command>`; never
write, copy or edit a script, or trim its output. Read a reference only when a step names it.

| Ask | First command |
| --- | --- |
| "my Derive account", "my positions" | `account`, then `references/account.md` |
| "what does Derive list?" | `markets` (`references/helper.md` § Markets); one asset: `chain --underlying <ASSET>` |
| sell a put, with or without an amount | `minimum --underlying ETH` if none; else `quote` (step 2, `references/selling.md`) |
| "steady income", "a put every week" | pitch auto-roll (`references/duty.md` § Put income) |
| buy a call or put | `quote --side buy` (step 2, `references/buying.md`) |
| sell back, buy back | `account`, then `quote --side close` or `buyback` (step 2) |
| "at my price", "cancel my order" | `references/resting.md`; "market order": step 5 `--order market` (`references/buying.md`) |
| "deposit $20" / "withdraw" | `deposit` (step 4) first, before any read, even with no trading key / `account`, then `withdraw --preview` (step 7) |

**Nothing changes at Derive without a card the owner signs** (step 8).

Not this skill: covered calls, spreads. A put on part collateral only when they ask,
after the warning in `references/selling.md` § Part collateral.

## Before you start

1. **Now or later.** A trade that waits, or may (a condition, time, schedule), is a duty
   (Duty usage); file nothing the turn they ask it.
2. **Which one.** Earning and buying are different promises. Selling fits
   only USDC whose owner would happily buy the asset lower; a no ends selling.
3. **Sizes are in the asset:** "0.16 ETH", never "contracts", never convert.
4. **The bad case first, in their words, before any upside number:** selling, `bad_case`;
   buying, that what it costs is gone.
5. **One question decides it, after the offer:** selling, the ownership question; buying,
   the yes to the dollar figure. Ask nothing before the quote.
6. **Figures come only from this turn's reads:** not memory or math. Derive
   settles in cash: never the asset.

### Never file without all four

Before any deposit, open, buy or close, from the owner's words in this chat. One missing:
ask; file nothing.

1. **They chose it.** Asset and amount to open; option and size to close. "You pick": ask
   asset, amount, expiry.
2. **They hold it.** A close is at most `positions`' size; asked for more, say what they
   hold and ask. Never shrink it quietly.
3. **They said yes to the number:** the loss, floor or ceiling, in dollars, after the
   quote. "Buy it" in the ask is not that yes.
4. **The quote is fresh:** run after their last answer (step 5).

## Procedure

1. [FIXED] Read the account before answering or filing (`references/account.md`):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" account
   ```

   Give each position's `summary` as written. `error`: unread, not empty. `action:
   setup`: no trading key yet; their first deposit or trade sets it up with two one-time
   cards (steps 4, 5). `withdrawalsOnTheWay`: say its `line`; that money has left Derive.

2. [ADAPT] Quote with the line in the one reference for the intent, and read only that
   one: a sale or a buy-back, `references/selling.md`; a buy or a sell-back,
   `references/buying.md`. **No amount from them:** `minimum` and ask the amount; no quote
   till then. Selling: the asset they named, or `screen` and ask (never an APR menu).
   Buying: `call` or `put`, `--budget` the most they'll spend. Closing: instrument and size
   from `positions`; positive is `--side close`, negative `--side buyback`
   (`references/helper.md` § The buy-back quote). `reasons`: Derive's limit, as written;
   `waivable: true`: Failure handling.

3. [ADAPT] Before offering, read that quote's section, field by field, in
   `references/helper.md`. Offer using **only** quote fields, its `warnings` said as written. Selling: `bad_case` first, then the ownership question on
   its own, ending the reply: no list of choices after it, no other strike, expiry, asset
   or venue. A no or a vague answer ends it. Buying: the ceiling is all they can lose; ask
   for the yes to that figure. Closing: ask the floor (sell back) or the ceiling (buy back)
   the quote suggests.

4. [FIXED] Fund only when they ask, or when `freeForNewPutsUsd` is under
   `collateral.amount` or `max_cost_usd`: the shortfall + 2% (at most $2), rounded up,
   **never under $11**. Asked for less, a route landing too little, or the wallet short:
   `references/venue.md` § Funding. No trading key yet: it files the key's
   two one-time cards; the deposit card follows once both are approved.

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" deposit --amount <USDC> --idempotency-key <KEY>:deposit
   ```

   One `acp trade` card from every chain; say its `card_line`. Exit 2: its reason. Never
   ask about gas or an address. Re-read `account` till free USDC covers it.

5. [FIXED] Quote again now, after their last answer. With all four met, run it with that
   quote's fields and the bound they agreed:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" open --instrument <instrument> --size <size> --min-premium <min_premium_usd> --max-collateral <collateral.amount> --idempotency-key <KEY>:open
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" buy --instrument <instrument> --size <size> --max-cost <AGREED_CEILING> --idempotency-key <KEY>:buy
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" close --instrument <instrument> --size <size> --min-proceeds <AGREED_FLOOR> --idempotency-key <KEY>:close
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" close --instrument <instrument> --size <size> --max-cost <AGREED_CEILING> --idempotency-key <KEY>:close
   ```

   Part collateral: add `--collateral-pct <collateral.pct>`; say its `disclosure` first. A
   `margin` answer: say its `text` before they approve; it never stops the order: Derive
   decides, never a free USDC or collateral figure of ours; a buy-back's only bound is its ceiling
   (`references/venue.md` § Margin). Derive refuses: its reason as written. One bound
   per close. At their price: `references/resting.md`; RFQ: `references/rfq.md`; order
   manager: `references/order-manager.md`. It files the approval card (step 8; a first trade
   adds the key's two, step 1); say its `card_line`.

6. [FIXED] It trades the moment they approve and sends them the outcome; never poll.
   Asked later, run **the same command again** for the fill, maybe partial, and say what
   it reports (`references/helper.md` § After the card): its `filled_size`, never a size
   from `positions` (another chat may be changing them). Exit 2: nothing traded; say why.
   Exit 3: it may have traded: never re-run; read step 1, tell them.

7. [FIXED] Withdraw only when asked: `--amount` (over this turn's `freeForNewPutsUsd`,
   Derive decides: say the `margin` it answers first) or `--all`, all the free USDC
   ("everything", "all my money"); never both. `--preview` first (files nothing): say its
   `say_first`, then run it without `--preview` in the same turn. `:home` brings it to Base
   once in `ethereum.usdc`:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" withdraw --amount <USDC> --idempotency-key <KEY>:withdraw --preview
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" withdraw --amount <USDC> --idempotency-key <KEY>:withdraw
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" withdraw --all --idempotency-key <KEY>:withdraw
   acp trade --token-in usdc --chain-in 1 --amount-in <USDC_ARRIVED> --token-out usdc --chain-out 8453 --idempotency-key <KEY>:home
   ```

   Two cards (a Derive login and the withdrawal). Refused as "already left Derive" or
   "already waits for its cards": say so; `--another` only if, told that, they ask again.

8. [FIXED] The approval card. Steps 4, 5 and 7 and `cancel` answer `waiting_for`: nothing has
   happened yet. Say its `card_line`; it lapses in about 25 minutes. A background run
   carries it out on approval and tells them; never file it again to find out.

   **When the app says a card you filed here was approved or signed** ("…finish what it
   was for"): run **the same derive.py command, same `--idempotency-key`**, once; it
   finishes it or says how it ended. Say only what this card did, in one line ("bought
   0.11 ETH at $34.30"): no `account` read or total that turn (another chat
   may be trading). No `bevo-read request`, `ps`, `sleep` or new key; an unmoved balance
   is not "it did not go through": Derive shows a withdrawal minutes late.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync, never chat: in chat it is `account`
(`references/account.md` § The Platforms row).

### Duty usage

In the turn a trade's card is filed, unasked: `duty_list`, settling old `options-*`
duties first. Before filing any duty, read `references/duty.md` (a delivery after a sale:
`references/selling.md`; one order worked for a better price: `references/order-manager.md`).

## Idempotency and retries

One key per errand (`drv:eth:20261030:2600c:1`) plus `:deposit`, `:open`, `:buy`, `:close`,
`:cancel`, `:withdraw` or `:home`. The same key never trades twice. Exit 3, an error, a timeout or
unclear answer: **do not re-run** with a new key; read the account. A deposit still crediting
has not failed: wait. Look up `:home`/`:deposit` with `bevo-read request <KEY> --route trade`:
`not_found` means nothing was filed. A new attempt is a new quote, yes and key.

## Failure handling

| Outcome | What to do |
| --- | --- |
| `waivable: true` | Say its `text`, ask if they still want it; a yes re-quotes with `--waive` (`references/helper.md` § Safeguards); already accepted in their words: don't ask. |
| `no live bid` / `no live ask`, `collateral too small`, `budget too small` | Give its figures; another strike, expiry, asset or amount only if they name one. Closing with no bid: holding costs nothing. |
| Exit 2 (refused) | Nothing traded: give its reason; never raise a bound the owner agreed. |
| No fill, `nobody on Derive's book` | Nothing moved; say why. Re-quote, re-ask, offer RFQ (`references/rfq.md`) or a market order; never re-file. |
| Buy failed over `--max-cost` | Give the reason; read `positions` (what shows there was bought). Never buy again. |
| Deposit, withdraw or `:home` refused, failed or partial | Give the reason and stop; re-read the account before another deposit. `run setup first`: `setup` on their yes. `Butler's vault`, `must be redeployed`: nothing done. |
| Card rejected or lapsed | Unsigned; re-quote before offering again. |

## Limits

- Selling locks collateral till expiry or buy-back; buying is paid in full.
- **Cash settled**, kept on Derive till withdrawn; USDC on Ethereum.
- **A card per action** in a chat; a duty signs for itself. Never on another's word.
  Asked to approve ahead: an approved resting order fills on its own
  (`references/resting.md`); what waits for a time, price or fill is a duty from its own
  wallet, funded by one card. Never call it a spending limit.
- Not advice: never rank or recommend a trade.

## Say to the owner

In each reference.
