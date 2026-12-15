# derive-order-manager

Works one Derive options order for a better price than filling it at once (the bid
selling, the ask buying): it asks the makers, rests at Derive's mark, and gives ground
toward the book slowly, never past the worst price the owner agreed to. It trades
hands-free from **the duty's own butler wallet**: one funding card, and none after it.
Each command is the derive-xyz skill's `derive.py`, which finds that wallet itself: its
approval card is that wallet's own and is signed at once, so the second run, the one that
trades, follows within seconds.

## How it is filed

Filed with `recipe: "derive-order-manager"`, `walletId` and `fundUsdc`: an empty EVM butler wallet bound to the duty, funded
with what the order needs (a sold put's `strike x SIZE`, a buy's `WORST_PRICE x SIZE`
plus the fee) plus 2%. Trigger `{"kind": "timer", "intervalSeconds": 60}`.
Settings come from the fill-now quote; `WORST_PRICE` is its price per contract, or the
worse price the owner named. For a quick order set `WORK_MINUTES` (15, say).

## What it does

It deposits its wallet's USDC on Derive, sets up its trading key (two cards its wallet signs),
then works the order every minute: RFQ to the makers, rest at the target (the mark moved toward
the book by `(step / steps)²` of the gap, never past `WORST_PRICE`), take the book at the
deadline, and send a receipt. Every choice is made after fees. The rules, the table of what it
sends when, and what to know: the derive-xyz skill's `references/order-manager.md` § "How the duty works".

## What it will not do

- **Go past the worst price.** `derive.py` refuses a fill outside each command's bound.
- **Rest a close.** Derive refuses a resting reduce-only order (11024).
- **Send a command twice.** One key per command (`om:<duty>:<order>:<n>:<op>`; `<order>`
  hashes the settings); `n` moves on once the command says how it ended. A rerun of a key
  answers what it did, and one whose outcome is unknown (exit 3) is never sent again.
- **Wait on a card.** A card from its wallet still unsigned after 15 minutes is not being
  signed hands-free: it stops and says so. So does a trading key refused three times.
- **Finish with an order resting.** It cancels any order in its account but the one
  it works.

- **Stop it with `STOP`, never by pausing:** only the running duty can cancel its resting order.

## Settings

| Name | Unit | Means |
| --- | --- | --- |
| `INSTRUMENT` | Derive's name | `ETH-20261128-3000-P` |
| `ACTION` | `open` \| `buy` \| `close` | sell to open, buy, or close what the account holds |
| `SIZE` | contracts | the whole order |
| `WORST_PRICE` | US dollars a contract, before fees | a sale never under it, a buy never over it |
| `FEE_USD` | US dollars | the fill-now quote's `fee_usd` for SIZE |
| `WORK_MINUTES` | minutes, default `240` | how long to work it |
| `STEP_MINUTES` | minutes, default `WORK_MINUTES / 8` (1 to 30) | how often it gives ground and asks the makers |
| `TAKE_SAVING` | 0 to 1, default `0.5` | see above; `1` takes a maker only at the target |
| `SIZE_STEP`, `MIN_SIZE`, `TICK_SIZE`, `MAKER_FEE_RATE` | | Derive's, from the quote |
| `FILL_NOW_PRICE` | default `WORST_PRICE` | the book's price at filing, for the receipt |
| `STOP` | `true` | cancel what rests, send the receipt, finish |
| `DERIVE_PY` | path | the skill's `derive.py`; unset, `DERIVE_SCRIPTS/derive.py` |
| `DERIVE_SCRIPTS` | path | the skill's scripts folder |
| `LANGUAGE` | `en`, `ko` or `zh` | the language every note is written in, for good: the chat's when it is filed; unset, the owner's app language |
