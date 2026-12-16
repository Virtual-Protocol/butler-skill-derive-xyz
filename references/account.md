# The Derive account: checking it and withdrawing from it

## Where the numbers come from

`account` (step 1) is the only source of the Derive account, read straight from Derive
under the trading key in Butler's vault. Each Derive position carries the `subaccountId` of
the account holding it, so `accounts` lists only each account's own figures. Read it fresh
for every check and before every withdrawal; never reuse an earlier turn's figures.

`action: setup` means Derive holds an account for this wallet but Butler has no trading
key for it yet, so nothing was read: say so. The key is set up with their first trade, or
`setup` on their yes. A wallet with no Derive account at all needs
no key: `account.exists` is `false`.

`bevo-read assets` knows nothing about Derive. Its `perps` block, `futuresUsd` and
`hlAccountUsd` are the owner's **Hyperliquid** account, and its `cashUsd` is spendable
cash in their wallet. A `perps.accountValueUsd` of 0 says nothing about Derive. Never read
it for Derive: whether the wallet covers a deposit is the deposit's own answer (step 4).
Its `cashUsd` is read only for whether the AI Wallet can fund a duty
(`references/duty.md` § Where the money is).

An account that could not be read carries `error` (its line says "This is NOT an empty
account"), and exits 1: say Butler cannot see Derive now. Never fall back to `bevo-read
assets`, and never report an unreadable account as empty.

## The fields

| Field | Meaning |
| --- | --- |
| `account.exists` | `false`: no Derive account yet. The first deposit creates it. |
| `account.usdc` | All USDC on Derive, across every account below: free plus locked. |
| `account.lockedForPutsUsd` | USDC backing sold puts. It cannot leave until the put settles or is bought back. |
| `account.freeForNewPutsUsd` | **Free USDC**, across every account: what can be withdrawn, or spent on a new sell or buy. |
| `account.accounts` | Each Derive account on its own (below): `universe`, `usdc`, `freeForNewPutsUsd`, and its positions (the ones whose `subaccountId` is its own). Only for a question about one of them; answer totals from the fields above. |
| `account.positions` | One row per open option, from every account. `size` positive = bought, negative = sold, in the asset: 0.16 is 0.16 ETH (`sizeUnit`; `contractSize` is 1: one contract is 1 ETH). |
| `positions[].summary` | The position in one owner-ready line: size, strike, expiry and how long is left, what it cost, its worth at mark, up or down. Relay it as written. |
| `positions[].valueUsd`, `costUsd`, `pnlUsd` | Worth at mark, what it cost (or received, if sold), and up (positive) or down. |
| `positions[].markPerUnitUsd`, `entryPricePerUnitUsd` | Prices **per 1 ETH**, never what the position is worth: that is `valueUsd`. |
| `positions[].expiresIn` | "in 10 days": never work a date out yourself. |
| `account.openOrders` | Resting orders (`references/resting.md`): `orderId`, `side`, `size`, `limitPricePerUnitUsd`, `filledSize`. What they hold back is out of `freeForNewPutsUsd` already. |
| `ethereum.usdc` | USDC already in the owner's wallet on Ethereum, such as a withdrawal that has arrived. |
| `collateralPct`, `fullCoverUsd`, `marginHeadroomUsd`, `maintenanceHeadroomUsd`, `underLiquidation` | Only with `account --collateral-pct N` (puts posted on part collateral, `selling.md` § Part collateral), on the account and each subaccount: `lockedForPutsUsd` is then N% of each sold put's strike x size (`fullCoverUsd` is the full), `freeForNewPutsUsd` never more than Derive's initial-margin headroom; the headrooms are Derive's own (under 0: under its margin), `null` when Derive sent none. Without the flag nothing changes. |

## A check

Answer from the fields above and stop: free USDC first, then each position's `summary`,
as written. Asked whether they are up or down: each position's `pnlUsd` as written; that
is at mark, while a close quote says what selling back now would fetch, a different
question. Never work out a value, cost, profit or date yourself; each is a field.

Every figure comes from this turn's read, never from your memory or profile. A stored
note that disagrees with the read, such as a size or a unit conversion, is wrong: answer
from the read and correct the note.

A position is not cash. A bought option turns into USDC only when it is sold back (Close)
or settles in the money; a sold put's collateral frees up only when it settles or is
bought back.

## More than one Derive account

Derive keeps its markets in separate groups ("risk universes"), and an account trades only
its own group. Deposits land in **PRIME**. Which group an option needs is Derive's call,
and the card names the account under `Account`: say the name it gives, never one from
memory.

The trade script handles this itself once the owner approves, never you:

- If that account holds less free USDC than the trade needs, `derive.py` moves **only
  the gap** into it from their other Derive accounts, largest first, then trades; short of
  it, it moves what they hold free and Derive decides on the trade. The first time, it opens
  the account. The card says so under `Moves first` ("up to $N"), and it never moves more
  than that. A buy-back moves nothing: its only bound is its ceiling.
- What is left over stays where it is; the next trade, or a withdrawal, moves it again.
  So free USDC is the total across accounts: never ask the owner to move it, and never
  deposit just because one account is short while the total covers the trade.
- The fill's `moved_first` (`usd`, `created_subaccount`, `account`) says what moved and
  whether it opened one. Tell the owner.
- A move that has not shown up within a minute trades nothing; the reason says the USDC
  is still theirs. Re-read the account before anything else.

## The Platforms row

The wallet page shows Derive as one row on its Platforms tab, written by Butler's own
hourly sync from `scripts/portfolio.py`, never by the model: no `bevo-platforms set`. After
a trade, deposit or withdrawal the row can lag; a row behind this turn's read is that
delay, not a discrepancy: answer from the read.

`scripts/portfolio.py --address <wallet>` (`--walletid` is accepted and ignored) exports
`read(address)` and has no subcommands. Run by hand it prints one envelope, e.g.
`{"ok":true,"status":"done","data":{"valueUsd":112.4,...},"notices":[],"awakeUntil":null,"closeOut":{...}}`.

- `valueUsd`: Derive's own worth of every subaccount (collateral plus options at mark, a sold option
  counted against it), never under 0. It leaves the wallet's USDC on Ethereum to the wallet's figures.
- Positions: `size` is the contracts held, `pnlUsd` against its entry. Orders: limit price, unfilled `size`,
  `reservedUsd` held back.
- Display `lines` (`SKILL_STANDARD.md`): `data.summary` has `cash`, `maintenance_margin`,
  `margin_used` (maintenance / worth x 100, percentage points) and `available` (cash less maintenance, never
  under 0), on the card, null when Derive sent no margin figure; with the positions they add up to `valueUsd`.
  A sold option's `lines`: `buyback_now`, `premium_received`, `expires` (ISO 8601); a bought one's: `paid`,
  `expires`. No collateral line (puts share one account). `details` stays one release.
- `closeOut` (top level, `done` only) is what closing the wallet out faces; `knownAccount: true` rides
  an error when this butler knows the wallet has an account. `not_used`: no account and nothing in transit.
- Errors: `RATE_LIMITED`, `VENUE_DOWN`, `NO_CREDENTIAL`, `CREDENTIAL_INVALID`, `UNEXPECTED`.
- "My positions": run `account`, or read the stored Platforms row.
- Notices: a heads-up a day before an option expires, and its outcome once settled; a duty's
  `REPORTS_OWN_POSITIONS` or `REPORTS_POSITIONS` silences both.

## A withdrawal

"Withdraw my free USDC" means out of Derive, to the owner's wallet. It is `derive.py
withdraw` (step 7), never an `acp trade` from the wallet to the owner's own address: that
moves nothing and still costs a fee.

- The amount is at most this turn's `freeForNewPutsUsd` (the total across accounts; the
  script gathers it into one before paying out, `Gathers first` on the card), rounded
  down to the cent. "All of it" is that figure. More is the owner's call: Derive decides, and
  the answer then carries Derive's `margin` after it (`venue.md` § Margin); say its `text` first.
- `--preview` first: it files nothing and gives `say_first`, said before any card.
- Then the same command files two cards from the owner's own wallet: a Derive login and the
  withdrawal itself. Both within 15 minutes; it withdraws once, the moment both are signed, and
  sends the owner a note. When the app says they were signed, run the same command with the
  same key once (SKILL.md step 8); never a new key.
- It pays to the owner's wallet on **Ethereum** usually in 5 to 10 minutes, less Derive's
  fee, capped at $1 and about $1 whatever the size (seen: $2 withdrawn, $0.99986
  arrived). Derive's balance can show the money leaving a few minutes late; until it lands,
  `account` lists it in `withdrawalsOnTheWay`. On a small amount the fee is most of it.
- Bringing it to Base is the `:home` card, filed once it shows in `ethereum.usdc`, for the
  amount that arrived. Under $2 arrived, file no `:home`: the trade refuses less, so the
  USDC stays in their Ethereum wallet; say so. The trade also has its own fee
  (`references/venue.md`); if it refuses an amount, give the reason as written.

## A duty's own wallet

A duty that trades (an order manager, or one from `references/duty.md`) always trades from
a wallet of its own, and keeps its money in that wallet's Derive account, apart
from the main one. A chat can **read** it (`account --wallet <ADDRESS>`, `<ADDRESS>` from
`bevo-wallet list`, by its label). For an account this skill holds no key for, the read
needs no login and lists no resting orders; `unseenOrders` names a subaccount where orders
hold money back. "Bring my duty's money home":

1. **The wallet is bound to a duty** (`bevo-wallet list` names its duty), of this skill or
   an old options duty: never act for it from a chat; `derive.py` refuses. `duty_delete`
   (or stop it), on their yes (it moves money). Its teardown (`scripts/venue.py`) runs in
   the duty itself: resting orders cancelled, each option closed at market when the book is
   within 10% of Derive's mark or no more than $1 off it for the whole position (never past
   that), and, once every position is closed, the free USDC withdrawn in one go to the
   duty's wallet, then swept home. An option outside that rule is kept, with the reason and
   its expiry, and retried on the next pass; it settles to cash at expiry. An account opened
   before this skill (an old options duty's) is closed the same way, each step signed by
   the duty's wallet itself, hands-free, with no new key. A duty built with
   `--withdraw-on-finish` does this itself on `STOP` (`references/duty.md` § Stopping it).
2. **A free wallet** (its duty already deleted): close it out from the chat, every card
   that wallet's own: add `--wallet <LABEL>` to `setup`, `cancel`, `close` and `withdraw`,
   as for the main wallet (steps 5 to 8). Nothing else takes `--wallet` for it: never
   deposit, open or buy there. Once the USDC shows on Ethereum,
   `bevo-wallet withdraw --wallet <LABEL> --all --idempotency-key <KEY>:home` brings it to
   the main wallet. `cannot yet file a card for a wallet other than the AI Wallet`: say this
   Butler must be updated first; nothing was filed.

Say first that Derive keeps about $1 of each withdrawal.

## Say to the owner

Check: "On Derive you have $1.62 free USDC. Bought 0.16 ETH of the $2,700 call expiring 23
Oct 2026 (in 10 days), paid $5.49, worth $3.31 at mark, down $2.18; …"

Nothing free: "All $250 on Derive is backing your ETH put until it settles on 30 October.
Buying it back would free it now."

Moved first: "To buy the SOL call, $45 moved from your main Derive account into a new SOL
account. Bought 0.5 SOL-20261106-116-C for $5.63."

A free wallet: "Taking $<amount> out of Derive into that wallet first, with its own cards:
Derive keeps about $1 of it, and it usually lands in 5 to 10 minutes. Then one more card sends it
to your AI Wallet."

Withdraw: "Withdrawing $<amount> from Derive: two cards, a Derive login and the
withdrawal. It reaches your wallet on Ethereum, usually in 5 to 10 minutes, less Derive's
fee of about $1, which is most of a small amount."
