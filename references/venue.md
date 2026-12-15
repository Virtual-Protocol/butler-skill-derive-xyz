# Derive v3: the facts that shape a trade

How Derive works, not what it costs today. Every figure said to the owner - a fee, a
minimum, a size, a time, a price - comes from this turn's read: a quote, `account`,
a card or a script's output. The one exception is the deposit minimum and the Base
bridge's cost below; a spread or a depth moves by the hour.

## Where the data comes from

- Public, keyless API at `https://api.derive.xyz/v3`. Each method is a POST of JSON to
  `/public/<method>`. Derive's edge **rejects a request with no User-Agent**: send
  one, or every call fails for a reason that looks like a ban.
- `public/get_all_instruments` - the chain: strikes, expiries, minimum size, size
  step, tick, and the fee terms, per instrument.
- `public/get_tickers` with an `expiry_date` (`YYYYMMDD`) - every strike of one expiry
  in one call: bid and size, ask and size, mark, index, and delta, mark IV, bid IV.

## The account

- **The owner's wallet is the account.** No smart-contract wallet, no account to
  create: the first deposit creates it, with a subaccount.
- **One subaccount per risk universe.** Derive splits its markets into risk universes,
  each with its own subaccounts, and rejects a trade between two (from the wrong one it
  says `Zero liquidity for market or IOC/FOK order (11009)`, whatever the book holds).
  Deposits land in PRIME; `derive.py` moves the USDC a trade needs into the right one
  after approval (`references/account.md`). Which universe an option is in is Derive's
  (`public/get_risk_universes`, the option's `risk_universe_id`); the card names it.
- Deposits and withdrawals happen on **Ethereum L1**, in USDC. Derive gives each
  account its own deposit address there (`public/register_deposit_address`), and a
  keeper sweeps what lands in it.
- A withdrawal pays to the owner's wallet on Ethereum once Derive's batch is proven,
  usually 5 to 10 minutes, less Derive's fee: capped at $1 and about $1 whatever the size
  (live 2026-11-24: $2 withdrawn, $0.99986 arrived). Bringing it to
  Base (the `:home` leg) is an ordinary `acp trade`, whose quote gives its own minimum
  and fee. Whether a small amount routes is the quote's call, never yours: quote it,
  then say the number.
- **The trading key.** Reads and trades use one Derive session key, kept in Butler's
  vault and registered on the first trade (or `setup`) with two one-time cards from the
  owner's wallet. It can read the account, place and cancel
  option orders and RFQs, and move USDC between the owner's own subaccounts; it can never
  withdraw. Every trade still waits for the owner's approval card of its exact terms, and
  a withdrawal is signed by the owner's own wallet.

## Funding (step 4)

One way in: one `acp trade` to the account's own deposit address on Ethereum. Size the
deposit as step 4 says; then:

1. **Run `deposit`** (step 4).
   - Filed (exit 0, `filed: true`): one `acp trade` card. Say its `card_line`: the card
     shows an address, and that line tells the owner it is their own Derive account's.
     Its outcome is a trade's: `bevo-read request <KEY>:deposit --route trade`.
   - Exit 2: give the reason as written; nothing was filed. Exit 1: a read failed;
     say so, nothing was filed.
   - Asked for less than $11: run it anyway; it refuses with Derive's $11 minimum (Derive
     keeps a deposit under $10): say so, ask whether to deposit $11, file nothing till yes.
     Refused for a route that lands too little: file the `at least $N` it names, once.
     Wallet short: file nothing; ask once (below).
2. **Re-read `account`** until free USDC covers the trade, then step 5. A
   deposit still crediting has not failed: wait, never deposit again to find out.

- **How it works.** It reads the wallet and PRIME subaccount as `account` does (an
  account that already exists needs the trading key for that: `run setup first`), asks Derive for that account's deposit address (keyless; a first deposit gets
  the address that creates PRIME), previews the trade, then files one `acp trade` of the
  owner's stablecoins to that address on Ethereum at 0.5% slippage. The trade bot
  gathers them from every chain (USDC, USDT or USDG, each moved as USDC; also Solana's
  and Hyperliquid's free USDC), Base first. The bridge fee comes out of the amount, and
  Derive credits it a few minutes after it lands.
- **It files only what cannot arrive short.** The trade's dry run says whether the
  wallet's stablecoins cover the amount; when they do not, it files nothing and says
  how much the wallet holds. Gathering from other chains costs a few cents, which the
  bot takes out of the amount. Derive gives a deposit that arrives under $10 to its security module, so the
  preview's guaranteed arrival (or, for a route through several chains, its estimate
  less the slippage) must clear $10; under it, the reason ends `deposit at least $N`:
  file that amount once, and never a figure of your own first.
- The minimum deposit is **$11**: the extra dollar over
  Derive's $10 covers the bridge. The direct Base bridge costs about $0.10; a route from
  another chain costs more. The card gives the bridge's fee and what arrives.
- The wallet short of the deposit: the deposit is still at least $11, so the owner adds
  the deposit less the wallet's stablecoins, rounded up. Ask that one figure once, file
  nothing until it lands, then file the deposit and re-quote. A $4.12 shortfall with
  $2.13 in the wallet: "This buy needs $4.12 more on Derive, but Derive's minimum deposit
  is $11. Your wallet has $2.13, so send about $9 to it and tell me when it's there; I'll
  deposit $11 and re-quote the buy."

## Expiries

Dailies, Friday weeklies, last-Friday monthlies and quarterlies, each settling at the
time its quote's `expiry` gives. A note's tenor is a choice among listed expiries, never a
date: the helper takes the one nearest the target (monthly = 24 days) and skips
anything inside 24 hours.

## Size and the real minimum

The minimum is in contracts (the quote's `min_size`, on its `size_step`), so the dollar
minimum moves with the strike: a put needs `min_size` x the strike of collateral. A
per-note cap below it cannot be filled at all, and the quote says what the minimum needs
(`collateral too small`, `budget too small`). Buying, the minimum is the same number of
contracts at the ask.

## Fees

```text
taker fee    = base_fee + min(taker_fee_rate x index x size, mark_price_fee_rate_cap x mark x size)
platform fee = PLATFORM_FEE_RATE x book price x size
fee_usd      = taker fee + platform fee
```

Each taker term is read from the instrument. The platform fee is Virtuals', charged on
top of Derive's as the order's `extra_fee` (Derive's "builder fee"); its rate is
`PLATFORM_FEE_RATE` in `scripts/derive.py` (`0` for now: none), which the quote reads
too. The quote gives both parts (`venue_fee_usd`, `platform_fee_usd`), as the fill does;
the card gives the platform fee. The
base fee is per order and uncapped, which is what makes small tickets and short tenors
poor value: a fee over 15% of the premium warns, and over 30% is a safeguard the owner
may waive.

## Spreads: what decides which trades clear

The gap between Derive's mark IV and the bid IV is what a seller crossing the spread
gives away; the gap between the ask IV and mark IV is what a buyer gives away. The
helper measures it as a share of the option's value: over 10% warns, over 20% is a
safeguard the owner may waive. Vol points are no measure across assets: at the 75-120%
vols of alts and stocks, a 5-point gap is a small spread.

Spreads and depth change as books deepen or thin, often within a day. A single empty read just after an expiry rolls is not evidence
an asset is dead - quote fresh, never cache a book, and never say which assets clear from
memory.

## Execution

`derive.py` prices every book order from the current book: a sale just under the best bid,
a buy just over the best ask. The owner's bound (the least received, the most paid) is a
check and a clamp only. By default the order is an immediate-or-cancel limit: a no-fill
trades nothing, spends nothing and locks nothing. `--order
gtc` or `post-only` leaves an open or a buy resting at the owner's price
(`references/resting.md`); a close cannot rest on Derive. An RFQ to the market makers
(`references/rfq.md`) is used only when the owner asks; it often prices better for size,
so a quote here is the worst case.

- **No cash or collateral check of ours.** The skill never refuses an order on its own
  free-USDC or collateral arithmetic: Derive decides, and a Derive rejection is reported with
  Derive's reason. Where a trade leaves a subaccount under full cover (or posts part
  collateral), the card's run answers `margin` (§ Margin): a warning to say, never a stop.
- **open** (sell): priced from the best bid. A bid that cannot meet the minimum net premium
  at the fee ceiling is refused before any card, saying what the book pays against it. The
  USDC a put posts (`--max-collateral` caps it) is moved in first from the owner's other
  accounts, as much as they hold free.
- **buy**: priced from the best ask, never above (max cost - fee ceiling) / size per
  contract. An ask past that is refused. `--max-cost` is moved in first, as much as the
  other accounts hold free. After the fill, premium plus fee must be within the max cost.
- **market order** (`--order market`, the owner's choice in chat, never in a duty): Derive's
  `order_type: "market"`, reaching further past the book than an IOC limit; `limit_price`
  is its worst price. A price band that refuses the book's own price refuses the order.
- **close**: never more than the account holds, always `reduce_only`, so the venue
  itself refuses to turn a close into a new position. With `--min-proceeds` it sells
  back a **bought** option, priced as a sale (no floor with `--order market`). With
  `--max-cost` it buys back a **sold** note, priced as a buy, with no check of ours beyond
  that ceiling: closing a short reduces risk, and Derive decides. The bound must match the
  position, or nothing is done.
- A price outside Derive's own band for the option is refused before any card.
- Run 2 checks again before sending: a position that changed since the card trades nothing,
  and says so (exit 2); a funding move that would pass the approved "Moves first" does too. A fill outside the approved bound, or an order
  whose outcome is unknown, is exit 3: never re-run; read the account.

## Margin

Derive is a **margin venue**: it would carry a put on a fraction of its strike. Full
collateral is the default - the helper sizes to what the collateral fully covers. **Part
collateral** (`--collateral-pct N`, 1 to 99) is the owner's choice after the warning
(`selling.md` § Part collateral). Derive decides on every order; nothing below refuses one:

- Before the card (and again before the order goes, in run 2), when the subaccount the trade
  lands in would be under full cover after it, or the put posts part collateral, `derive.py`
  asks Derive (`public/get_margin`) for that whole subaccount after the trade - its USDC once
  funded (plus a sale's premium, less a buy-back's `--max-cost`, less a withdrawal), every
  position it holds, and the change - and answers `margin`: `initial_margin_usd`,
  `maintenance_margin_usd`, `usdc`, `usage_pct` (initial margin over that USDC),
  `closes_below_usd` (about where Derive could start closing positions: the price at which its
  sold puts, at least strike less price each, would use up the maintenance headroom),
  `warnings` and `text`. Say `text` as written. Unread, `margin` is `{unknown: true, text}`:
  the order still goes.
- `warnings` name: over Derive's maintenance margin (it may close positions out at a loss);
  over its initial margin (it may reject the order); headroom under our suggested cushion
  (0.5 x the initial margin); a part-collateral put posting under our suggested buffer
  (`MARGIN_BUFFER`, 1.5 x Derive's initial margin for the put alone). Suggestions, not stops.
- Free USDC (`free_usd`, `freeForNewPutsUsd`) under full cover is Derive's own initial-margin
  headroom when `private/get_subaccount` gives it, never strike x size of puts that posted
  less; it only sizes what funding moves out of an account.
- Part collateral is an immediate order or an RFQ only, a put only: no resting or market
  order (its margin is checked against the book now), no call.
- How `public/get_margin` answers (live 2026-12-11, keyless, `margin_type: "SM"`): each
  `*_initial_margin` / `*_maintenance_margin` is **headroom**, the collateral's value less
  the requirement, under 0 when short. $1,000 alone reads 1000; with a 0.1 ETH $1,500 put
  short (`simulated_position_changes`), `post_initial_margin` 970.03 and
  `post_maintenance_margin` 978.77 (requirement about $30 and $21, ETH at $1,456); $20 under
  that put reads -9.97 and `is_valid_trade: false`. `pre_*` is the state before the changes.

Not verified live (no key was used): that `private/get_subaccount`'s `initial_margin`,
`maintenance_margin` and `is_under_liquidation` use the same headroom meaning (`account
--collateral-pct` reads them; missing, they are `null`); when Derive starts a liquidation
against that headroom; whether the margin engine credits a sale's premium the way the
preflight assumes; positions other than options (a perp) are left out of the preflight; and
the shape of `public/get_liquidation_history` (Derive serves no private one: checked live
2026-12-15; `account --liquidations-since <unix s>` reads it per subaccount, no key needed, `start_timestamp` / `end_timestamp` in ms, each auction's options from its bids'
`amounts_liquidated`; an auction naming none counts for every put the duty is checking).

## Settlement

**Cash settled**, at the `expiry` time. A sold put that ends in the money reduces USDC;
it does not deliver the asset. "You now own ETH at the strike" is true only after a
separate spot buy has filled. A bought option that ends in the money pays USDC into
the Derive account automatically: (settle - strike) x size for a call, (strike -
settle) x size for a put.

## What the venue entry is worth (`closeOut`, `precheck`)

The Butler's server adds the entry up: `freeUsd` + every position's `valueUsd` + every order's
`reservedUsd`, and every amount is at least 0. So the entry is built so that sum is what the account
is worth if everything were closed now, Derive's own subaccount value, and no dollar is counted twice:

- A **bought** option's `valueUsd` is its mark x size.
- A **sold** option's `valueUsd` is 0; its buy-back cost (mark x size) is taken out of cash instead. The
  row carries `size` (negative for a sold option), `closePrice` (per unit, to close now), `fairPrice`,
  `entryPrice` and `expiresAt`, so the buy-back is `closePrice` x `size`; the title is just
  `Sold 0.1 ETH-20261218-1350-P`.
- `freeUsd` is the subaccount's USDC, less the buy-back cost of every sold option, less what resting
  orders reserve (their own `reservedUsd` rows carry it), never below 0. It is not Derive's margin
  headroom (`freeForNewPutsUsd`) and not a put's share of the collateral pool.
- When the buy-backs cost more than the USDC held, `freeUsd` is 0 and `held` carries an
  `underwater` row saying so; the shortfall is never hidden by a negative figure.
- What a withdrawal gathers is the raw USDC left once the options are bought back and the orders
  cancelled; the `withdraw` step's `usd` and `withdraw --all`'s cash row (`pending` once sent, counted in
  `withdrawalSent`) use that, not `freeUsd`.
  While an option is still open, a `--cash` withdrawal takes only Derive's headroom.
- The portfolio's own position rows keep a sold option's signed value (negative); with `summary.cash` their
  total is Derive's `subaccount_value`.
- The portfolio's display lines (`portfolio.py`; the venue entry carries none): `summary` is `cash` (the
  subaccount's USDC), `maintenance_margin` (Derive's subaccount value less the maintenance margin it reports
  left), `margin_used` (maintenance margin / subaccount value x 100, clamped 0 to 100, one decimal, a percentage
  point figure) and `available` (`cash` less `maintenance_margin`, never below 0); all `show: card`, cents, each
  null when Derive did not send it, and the whole summary absent when the wallet has no Derive account. There
  is no `initial_margin` line. A sold option's `lines` are `buyback_now` (mark x size), `premium_received` and
  `expires` (ISO 8601, UTC); a bought one's `paid` and `expires`; none is a collateral line. `details` stays one
  release.
