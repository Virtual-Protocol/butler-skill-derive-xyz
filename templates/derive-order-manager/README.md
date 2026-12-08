# derive-order-manager

Works one Derive options order for a better price than filling it at once (the bid
selling, the ask buying): it asks the makers, rests at Derive's mark, and gives ground
toward the book slowly, never past the worst price the owner agreed to. It trades
hands-free from **the duty's own butler wallet**: one funding card, and none after it.
Each command is the derive-xyz skill's `derive.py` with `--wallet <its wallet>
--auto-execute`: its approval card is that wallet's own and is signed at once, so the
second run, the one that trades, follows within seconds.

## How it is filed

Filed with `recipe: "derive-order-manager"`, `walletId` and `fundUsdc`: an empty EVM butler wallet bound to the duty, funded
with what the order needs (a sold put's `strike x SIZE`, a buy's `WORST_PRICE x SIZE`
plus the fee) plus 2%. Trigger `{"kind": "timer", "intervalSeconds": 60}`.
Settings come from the fill-now quote; `WORST_PRICE` is its price per contract, or the
worse price the owner named. For a quick order set `WORK_MINUTES` (15, say).

## What it does

It finds its wallet in `/wallets` (the one bound to it), then deposits its USDC on Derive: `derive.py deposit --plan` names its own Derive account's deposit address (PRIME's, or the one that opens it), and it files one `acp trade` of its wallet's USDC (less $0.50 it keeps) there, hands-free from its own wallet. Once its account exists it sets up its trading key the same way (`derive.py setup`, two cards its wallet signs), when `derive.py account --full --wallet` answers `action: setup`. Prices are Derive's public ticker (`derive.py ticker`). The scripts are `DERIVE_SCRIPTS`. The target is the mark moved toward the book by `(step / steps)²`
of the gap, never past `WORST_PRICE`. A resting order is pulled on prices older than 2
minutes, and for 15 minutes after a 0.3% index move against it within 5. Then the first
of these that applies, and the next while the minute lasts (3 commands at most):

| When | It sends |
| --- | --- |
| a new step, and at the start | `--order rfq` for all that is left (a resting order is cancelled first) |
| the book reaches the target | an RFQ the makers must beat it on, then immediate-or-cancel |
| nothing rests (not a close) | `--order post-only` at the target |
| the target moved over 1% and 1.5 ticks | a cancel, then the order again |

**Every choice is made after fees.** A resting fill pays Derive's maker fee and no base
fee; a maker or the book pays the taker fee (`FEE_USD`), so is taken only when it beats
resting at the target by more. A maker is taken at once when it saves `TAKE_SAVING` of the
after-fee gap to resting at the mark, never worse than the book. A refused RFQ names the
best quote; the duty asks again once the mark makes it fit.

At the deadline (`WORK_MINUTES` from the start, never later than an hour before expiry)
it cancels, asks the makers to beat the book, takes the book at `WORST_PRICE`, and
sends a receipt: the average, the saving, and where each fill came from.

It finishes there. What it holds is reported at expiry by the skill's portfolio sync.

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

## What to know

- **Stop it with `STOP`, never by pausing.** Only the running duty can cancel its
  wallet's resting order: the chat cannot. Paused while one rests, the order stays on
  Derive until it expires or the duty runs again.
- **The position stays in the duty wallet's Derive account.** Closing it is a chat
  command with `--wallet`, or this duty, `ACTION: close`.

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
| `DERIVE_SCRIPTS` | path | the skill's scripts folder |
| `LANGUAGE` | `en`, `ko` or `zh` | the language every note is written in, for good: the chat's when it is filed; unset, the owner's app language |
