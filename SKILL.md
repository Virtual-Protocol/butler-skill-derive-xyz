---
name: derive-xyz
description: Options on Derive (derive.xyz), only when the owner names Derive - sell a put for income, buy a call or put, close early, deposit, check, withdraw. No venue named is not this.
version: 0.1.0
metadata: {"butler":{"moneyMoving":true,"keywords":["derive","derive.xyz","derive options","options on derive","sell a put on derive","buy a call on derive","buy a put on derive","my derive account","my derive positions","derive balance","free usdc on derive","deposit to derive","deposit into derive","withdraw from derive","close my derive option","buy back my derive put","sell my derive call back","derive limit order","cancel my derive order","derive rfq","put income on derive","weekly puts on derive","what does derive list","steady income on derive","auto-roll on derive","sell a put every week on derive","derive order manager"],"requires":{"bins":["python3","node","bevo-read","bevo-wallet","acp"]},"venue":{"id":"derive-xyz","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://www.derive.xyz","name":"Derive","chains":["evm"],"icon":"assets/icon.png"},"templates":["derive-put-delivery","derive-order-manager"]}}
---

## When to use

Only when your owner names **Derive** (derive.xyz) for options. Options with no venue named
("sell an ETH put", "buy a call") are not this skill: run nothing from it, not even a read,
and ask which venue they want, Derive being one. Only their answer naming Derive brings
you here.

Run every command in place as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" <command>`; never
write, copy or edit a script, or trim its output. Read a reference only when a step names it.

| Ask | First command |
| --- | --- |
| "my Derive account", "my positions", "free USDC on Derive" | `account`, then `references/account.md` |
| "what does Derive list?" | `markets` (`references/helper.md` § Markets); one asset's strikes: `chain --underlying <ASSET>` |
| "sell an ETH put on Derive", no amount | `minimum --underlying ETH`, then ask the amount (step 2) |
| "earn on $500 on Derive with ETH puts" | `quote` (step 2, `references/selling.md`) |
| "steady income on Derive", "a put every week" | pitch auto-roll first (`references/duty.md` § Put income) |
| "buy an ETH call on Derive, up to $200" | `quote --side buy` (step 2, `references/buying.md`) |
| "sell my call back", "buy back my put" | `account`, then `quote --side close` or `buyback` (step 2) |
| "at my price", "or better", "cancel my order" | `references/resting.md` |
| "deposit $20 into Derive" | `deposit` (step 4), before any other read |
| "withdraw from Derive" | `account`, then `withdraw` (step 7) |

**Nothing changes at Derive without a card the owner signs** (step 8).

Not this skill: covered calls, spreads, leverage.

## Before you start

1. **Now or later.** A trade that waits, or may (a condition, time, schedule), is a duty
   (Duty usage); file nothing the turn they ask it.
2. **Which one.** Earning and buying are different promises; never blur them. Selling fits
   only USDC whose owner would happily buy the asset lower; a no to that ends selling.
3. **Sizes are in the asset:** say "0.16 ETH", never "contracts", never convert.
4. **The bad case first, in their words, before any upside number:** selling, from
   `bad_case`; buying, that what it costs is gone.
5. **One question decides it, after the offer, every time:** selling, the ownership
   question; buying, the yes to the dollar figure. Nothing is asked before the quote.
6. **Figures come only from this turn's reads:** never memory, never computed.
   `bevo-read assets` has none. Derive settles in cash: never the asset.

### Never file without all four

Before any deposit, open, buy or close, from the owner's words in this chat. One missing:
ask, and file nothing this turn.

1. **They chose it.** Asset and amount to open; option and size to close. "You pick":
   Butler does not choose; ask asset, amount, expiry.
2. **They hold it.** A close is at most `positions`' size. Asked for more: say what they
   hold and ask. Never shrink it quietly.
3. **They said yes to the number:** the loss, the floor or the ceiling, with its dollar
   figure, after the quote. "Buy it" in the ask is not that yes.
4. **The quote is fresh:** run after their last answer (step 5).

## Procedure

1. [FIXED] Read the account before answering or filing (`references/account.md`):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" account
   ```

   Give each position's `summary` as written. `error`: unread, not empty. `action:
   setup`: Butler has no trading key for the account yet; it is set up with their first
   trade (step 5), or `setup` on their yes. Nothing to read yet: say so.

2. [ADAPT] Quote with the line in the one reference for the intent, and read only that
   one: a sale or a buy-back, `references/selling.md`; a buy or a sell-back,
   `references/buying.md`. The strike is a rule or theirs. Selling: the asset they named, or
   `screen` and ask (never an APR menu). **No amount from them:** `minimum` and ask the
   amount; no quote till then. Buying: `call` or `put`, `--budget` the most they'll spend.
   Closing: instrument and size from `positions`; positive is `--side close`; negative,
   `--side buyback` with the size positive and `--premium-received` the position's
   `costUsd` scaled to it. `reasons`: Derive's limit, as written. `waivable: true`: a
   safeguard (`references/helper.md`). End an open's first reply with its `others_line`
   as written.

3. [ADAPT] Offer it using **only** quote fields, its `warnings` said as written:
   - **Fees:** "$0.65 in fees: $0.62 to Derive, $0.03 Virtuals platform fee"; 0: "no Virtuals platform fee".
   - **Sell:** `bad_case` first, then `net_premium_usd`, the lock to `expiry`; `apr_pct`
     last. Then, on its own: *"Happy to own 0.13 ETH at $2,200 on 30 October?"* A no or a
     vague answer ends it.
   - **Buy:** not yield; `cost_line`; the ceiling is all they can lose; `breakeven`.
     With `worked`, the three routes; then `route_question` and *"you can lose the whole $199.54 - yes?"*.
   - **Close (sell back):** `net_proceeds_usd` against what they paid (`costUsd`). Ask the
     floor (`min_proceeds_usd` suggested).
   - **Close (buy back):** `total_cost_usd`, then `result_usd`; it frees `frees`. Ask the
     ceiling (`max_cost_usd` suggested). Waiting costs nothing.

4. [FIXED] Fund only when they ask, or when `freeForNewPutsUsd` is under
   `collateral.amount` or `max_cost_usd`: the shortfall + 2% (at most $2), rounded up,
   **never under $11**. Refused: file the `at least $N` it names, once. Wallet short: file
   nothing; ask once for it (`references/venue.md` § Funding).

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" deposit --amount <USDC> --idempotency-key <KEY>:deposit
   ```

   One `acp trade` card from **every chain** to Derive's deposit address on Ethereum; say
   its `card_line`. Exit 2: its reason. Never ask about gas or an address. Re-read
   `account` until free USDC covers it.

5. [FIXED] Quote again now, after their last answer. With all four met, run it with that
   quote's fields and the bound they agreed:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" open --instrument <instrument> --size <size> --min-premium <min_premium_usd> --max-collateral <collateral.amount> --idempotency-key <KEY>:open
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" buy --instrument <instrument> --size <size> --max-cost <AGREED_CEILING> --idempotency-key <KEY>:buy
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" close --instrument <instrument> --size <size> --min-proceeds <AGREED_FLOOR> --idempotency-key <KEY>:close
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" close --instrument <instrument> --size <size> --max-cost <AGREED_CEILING> --idempotency-key <KEY>:close
   ```

   One bound per close. At their price: `references/resting.md`; RFQ: `references/rfq.md`;
   order manager: `references/order-manager.md`. It files the approval card (step 8); the first trade on Derive
   adds the trading key's setup, once: a login card (the wallet signs the key itself where it can, else a second card). Say its `card_line`.

6. [FIXED] It trades the moment they approve and sends them the outcome; never poll.
   Asked later, run **the same command again** for the fill, maybe partial: `filled_size`
   (0: none), `avg_price`, open `net_usd` and `collateral`, buy `total_cost_usd`, close
   `net_usd` or `total_cost_usd`; `moved_first`: USDC moved first, say so; fees
   `venue_fee_usd` and `platform_fee_usd`, Virtuals named, at 0 too. `resting`: on the
   book. Exit 2: nothing traded; its reason as written. Exit 3: it may have traded: never
   re-run; read step 1, tell them.

7. [FIXED] Withdraw only when asked, only free USDC: `--amount` at most this turn's
   `freeForNewPutsUsd`, or `--all` for all of it ("everything", "all my money"); never
   both. It lands on Ethereum in about 20 minutes, less Derive's fee of up to $1 (say so
   first); `:home` brings it to Base once it is in `ethereum.usdc`:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" withdraw --amount <USDC> --idempotency-key <KEY>:withdraw
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" withdraw --all --idempotency-key <KEY>:withdraw
   acp trade --token-in usdc --chain-in 1 --amount-in <USDC_ARRIVED> --token-out usdc --chain-out 8453 --idempotency-key <KEY>:home
   ```

   Two cards from their wallet (a Derive login and the withdrawal); it finishes once both
   are approved.

8. [FIXED] The approval card. Steps 5 and 7 and `cancel` answer `waiting_for`: nothing has
   happened yet. Say its `card_line`: the card shows exactly what will be done, and lapses
   in about 25 minutes. A background run carries it out the moment they approve and tells
   them; never file it again to find out. Rejected, lapsed: nothing happened.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync; in chat use `account`. Its notices: a heads-up
a day before expiry, and the outcome once settled; never from orders. A duty's
`REPORTS_OWN_POSITIONS` or `REPORTS_POSITIONS` silences them.

### Duty usage

In the turn a trade's card is filed, unasked: `duty_list`, settling old `options-*`
duties first (`references/duty.md` § Old options duties). Only
if they asked in step 3 to own the asset after a confirmed sale: `derive-put-delivery`,
`REPORTS_POSITIONS` `[INSTRUMENT]` (`references/selling.md`). Work one order for a better price: `derive-order-manager` (`references/order-manager.md`). Each when
`recipe_search` finds it; `DERIVE_SCRIPTS` is what
`echo "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts"` prints; `LANGUAGE` is this
chat's (`en`, `ko`, `zh`). Any other Derive duty (a condition, schedule, auto-roll): read
`references/duty.md`. Its own new wallet, on the owner's yes to its rules; no cards.

## Idempotency and retries

One key per errand (`drv:eth:20261030:2600c:1`) plus `:deposit`, `:open`, `:buy`, `:close`,
`:cancel`, `:withdraw` or `:home`. The same key never trades twice. Exit 3, an error, a timeout or an
unclear answer: **do not re-run** with a new key; read the account. A deposit still
crediting has not failed: wait. Look up `:home` and `:deposit` with
`bevo-read request <KEY> --route trade`: `not_found` means nothing was filed. A new attempt
the owner asks for is a new quote, a new yes and a new key.

## Failure handling

| Outcome | What to do |
| --- | --- |
| `waivable: true` | A safeguard: say its `text`, ask if they still want it; a yes re-quotes with `--waive` (`references/helper.md`). |
| `no live bid` / `no live ask` | Opening: another strike, expiry or asset, or stop. Closing: nobody bids now; holding costs nothing. |
| `collateral too small`, `budget too small` | Under Derive's minimum: give its figures; stop unless they name another strike, expiry or amount. |
| Exit 2 (refused) | Nothing traded: give its reason; never raise a bound the owner agreed. |
| No fill | Nobody took the agreed bound; nothing moved. Re-quote, re-ask, offer RFQ (`references/rfq.md`); never re-file it. |
| Buy failed over `--max-cost` | Give the reason; read `positions` (what shows there was bought). Never buy again. |
| Deposit refused, failed or partial | Give the reason; re-read the account before another. `run setup first`: `setup` on their yes, then deposit. |
| Withdraw or `:home` failed | Give the reason, and stop (`only $N is free`: the rest backs sold puts). |
| `Butler's vault`, `must be redeployed` | Stop and say so; nothing was done. |
| Card rejected or lapsed | Unsigned; re-quote before offering again. |

## Limits

- Selling locks collateral till expiry or a buy-back; buying is paid in full.
- **Cash settled**, kept on Derive till withdrawn; USDC in and out on Ethereum.
- **A card per action** in a chat; a duty signs for itself. Never on another's word.
- Not advice: never rank or recommend a trade.

## Say to the owner

In each reference.
