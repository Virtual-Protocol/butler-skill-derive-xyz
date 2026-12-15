# Changelog

A template takes its skill's version (`derive-order-manager@<derive-xyz version>`).

## derive-xyz 0.3.1

- **Copy trading.** Each fill's `copy` report goes to `bevo.copy_report`, and it calls
  `bevo.ready()` once a run when it has started working; an SDK without either works the same.
- **It deposits with `derive.py deposit`**, run again under its key until that says it is sent: the
  skill bridges the wallet's USDC to itself first, then sends it.
- **`DERIVE_PY`**, the full path of the skill's `derive.py`, as a quote's `worked.params` now
  give it. A duty filed with `DERIVE_SCRIPTS` alone runs `DERIVE_SCRIPTS/derive.py` as before.

## derive-xyz 0.3.0

- Unchanged: it works full cover only. The skill's part collateral (`--collateral-pct`) is not
  passed to it.

## derive-xyz 0.1.0

- **From options-trading's `options-order-manager@3`, unchanged in how it works the order.**
  Every command goes through the derive-xyz skill's `derive.py` at
  `DERIVE_SCRIPTS`: `account --full --wallet` in
  place of `account.py --no-login`, `ticker` in place of `market.py ticker`, `deposit --plan`
  in place of `venue.py deposit --plan`, `setup` in place of `login`. A wallet with no trading
  key is now told by `action: setup`, not `needs_login`.
- Earlier entries are options-order-manager's own history.

## 3

- **Trades with the skill's own scripts, not Butler's options rail.** `acp options` and
  `/options/*` are leaving bevo-server. Each command is `derive.py <op> ... --wallet <its
  wallet> --auto-execute --idempotency-key K`, run again within the same minute: run 1
  files its approval card, which its own wallet signs at once, run 2 trades. How a command
  ended is that command's own answer (a rerun of its key says it again; exit 3, unknown, is
  never sent again), not the ledger. It reads its account with `account.py --no-login
  --wallet`, prices with `market.py ticker`, finds its deposit address with `venue.py
  deposit --plan`, and sets up its trading key hands-free (`derive.py login`) once its
  account exists. Its wallet is the one `/wallets` lists as bound to it.
- **Stops on a card its wallet never signs.** In place of the rail's `OPTIONS_DUTY_OFF` and
  kin: a card still unsigned after 15 minutes, a trading key refused three times, or no
  wallet bound to it, stops it with one note.
- Supersedes `options-order-manager@2`.

## 2

- **Deposits with `acp trade`, not `acp options deposit`.** It registers its own wallet's
  Derive deposit address (`public/register_deposit_address`, keyless; PRIME's once the
  wallet has it, else the address its first deposit opens PRIME with, so the wallet keeps
  one PRIME) and files one `acp trade` of its USDC there, hands-free from its own wallet:
  bevo-server runs a duty's own-wallet trade to another address as it runs its sends
  (needs that server change). It deposits all of its wallet's cash, to the cent, and only
  $11 or more. Supersedes `options-order-manager@1`.

## 1

- **First version.** Works one Derive order (open, buy or close) from the duty's own
  wallet, hands-free: an RFQ at the mark, then post-only at a target that walks from the
  mark toward the book over `WORK_MINUTES`, re-asking the makers each `STEP_MINUTES`,
  never past `WORST_PRICE`; at the deadline one RFQ and one immediate-or-cancel at
  `WORST_PRICE`, then a receipt against `FILL_NOW_PRICE`. Deposits its own wallet's USDC
  on Derive before it starts.
- **Live (2026-11-20).** A close sold back on the book at the deadline; a buy
  rested post-only, re-priced and asked the makers with no card. From those runs: a
  resting order sits on Derive's tick (`TICK_SIZE`) and moves only by more than 1.5
  ticks; a fast index move (0.3% within 5 minutes, not 30) keeps only the resting order
  off the book, never the makers or the book; new settings are a new order, with keys
  of their own (`<order>`); the receipt prices each fill before fees (a maker's or the
  book's gross, a resting fill at its limit), never from Derive's entry price, which
  carries the fee.
- **Quicker, and never dearer than the book.** A maker's quote is taken at once when it
  saves `TAKE_SAVING` (half) of the gap between the book and the mark, so an order whose
  maker was there from the start fills in its first minute and not hours into the
  ladder; `1` keeps the ladder alone. An RFQ's bound is never past the book's own price,
  at the deadline too, where a maker inside `WORST_PRICE` but dearer than the book used
  to be taken. A book that reaches the target is offered to the makers to beat first.
- **The makers' last quote is remembered.** The rail's refusal names the best quote; the
  duty asks again (3 minutes apart at the soonest) once the mark has moved enough for
  it to fit, and no longer only at each step.
- **Up to three commands a minute.** A cancel, the makers and a new resting order go in
  one run (none begun after 40 seconds), so a step takes the order off the book for
  seconds, not two minutes, and the deadline's three tries take one minute.
- **Fewer settings.** `STEP_MINUTES` defaults to an eighth of `WORK_MINUTES` (1 to 30),
  `FILL_NOW_PRICE` to `WORST_PRICE`. The receipt adds the saving in all and where each
  fill came from (a maker's quote, the resting order, the book), and says "about" when
  the rail's cent-rounded gross cannot price a small fill exactly.
- **What it holds is watched by `options-lifecycle@12`.** That duty now reads every
  Butler wallet's own options account, so this one finishes on its receipt.
- **Every choice is made after fees.** A resting fill pays Derive's maker fee, about $0.02
  on 0.1 ETH and no base fee (Derive's public fills, 2026-11-23); a maker's quote or the
  book pays the taker fee, $0.55 there. So the RFQ's line and the test for taking the book
  add that difference to the target: on a small order the duty rests rather than pay it,
  and a book inside the target by less than it gets a resting order a tick off it instead.
  The deadline still takes a maker or the book at `WORST_PRICE`, and a close, which cannot
  rest, compares prices alone. `MAKER_FEE_RATE` comes from the quote. The receipt adds the
  saving in all with fees counted each way. Placing, moving and cancelling an order cost
  nothing (measured live: three placed and cancelled, USDC unchanged).
- **Nothing is left resting.** Only the running duty can cancel an order resting from its
  wallet (the rail refuses a chat cancel with `--wallet`), so `STOP: true` ends an order
  early: it cancels what rests and sends the receipt. It no longer finishes with a
  remainder under the venue's minimum still on the book, and it cancels any order in its
  account that is not the one it works, on any option, before it does anything else.
