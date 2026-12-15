# The helper: markets and quotes

`scripts/derive.py`'s read-only commands, run in place. `markets`, `chain`, `screen`,
`minimum` and `quote` are `scripts/quote.py`; `ticker` and `settlement` are
`scripts/market.py`. Stdlib only, no key, read-only: they read Derive v3's public API and
nothing else. Selling, buying, closing, funding and withdrawing are `SKILL.md` steps 4 to 8.

## Markets

"What does Derive list", "which assets have options on Derive": run this alone, nothing
else, no other reference. It is keyless and finishes in a few seconds.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" markets
```

One row per underlying: its `underlying` ticker, `name`, `kind` (`crypto`, `stock`, `etf`,
`index` or `commodity`) and `expiries` (ISO, UTC), order-book markets only. Group by
`kind` and say each `name` as given; a `null` name is a ticker the helper does not know
yet: say it by ticker alone, never a guess. An asset not listed has no options on Derive.
Strikes and prices come once they pick one (`chain --underlying`, then a quote).

## The lines

Each quote's line is in the one reference its trade already needs, so a trade reads that
reference and not this one:

| Quote | Where its line is |
| --- | --- |
| Sell a put (and `minimum`, `screen`) | `references/selling.md` § The quote |
| Buy back a sold put | `references/selling.md` § Buying back early |
| Buy a call or a put | `references/buying.md` § The quote |
| Sell back a bought option | `references/buying.md` § Closing early |

The listings are here:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" chain --underlying ETH --tenor monthly --type C
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" chain --underlying ETH --expiry 2026-11-27 --type P
```

`markets`, `chain` and `screen` print one row per line, every field kept. A `screen` row is
that asset's whole sell quote; it says which assets can carry a note today (`tradeable`),
and is never laid out as a menu of APRs (`references/selling.md` § Does it fit?).

**The Virtuals platform fee on Derive is set in the skill**: `PLATFORM_FEE_RATE` in
`scripts/derive.py`, a share of the premium (`0`, none, for now). The quote and the trade
read the same figure, so the quote's fee is what the card and the fill charge. It is in
`fee_usd` and every total, and is `platform_fee_usd`; how to say it is in `buying.md` and
`selling.md`.

It prints one JSON object (a list for `screen` and `chain`) on stdout. Exit `0`: the
read succeeded. Exit `1`: it did not, with a one-line `error: …` on stderr - Derive is
unreachable, does not list that asset, or the option named is not active. Exit `2`: the
command line was wrong (usage on stderr).

`chain --underlying <ticker>` gives **one** expiry's strikes, each row naming its
`expiry`: the tenor's (monthly by default), so a date it does not show is not missing from
Derive; `markets` has every expiry. When the owner names a day ("this Friday", "30
October"), pass it as `--expiry 2026-10-30` to `chain` and to `quote`; a day Derive does
not list is refused with the days it does.

`quote` is the sell side unless `--side buy`, `--side close` or `--side buyback` says
otherwise. Every
quote carries `tradeable`, and three lists, each in plain English and said as written,
never softened - they are already written for an owner:

- `reasons`: a limit the venue itself enforces (under its minimum, nobody bidding or
  asking). Nothing can be filed, and nothing waives it.
- `safeguards` (sell and buy): a price poor enough that Butler holds the trade back,
  with `waivable: true`. See **Safeguards** below.
- `warnings`: a poor price that never stops a trade. Say each, then let the owner choose.

A quote may also carry `rfq_offer`: the order book is wide, or holds less than the size,
so the market makers may do better. It is a line for the owner, like the lists: end the
reply that offers the trade with it, as written, once per trade. A quote without it gets
no word about RFQ. File `--order rfq` only when they pick it (`references/rfq.md`).

## Safeguards

Each safeguard is `id` (`spread` or `fees`), `text` with the figure
and the line it crossed, and `waived`.

1. Offer the trade as step 3 says, with the bad case and the ownership question, and
   say each `text` as written as Butler's safeguard, asking in that same question
   whether they still want to go ahead. A quote that carries `rfq_offer` still ends
   with it, after that question. File nothing yet.
2. Their yes to that waives it. Quote again with `--waive <ids>`, comma-separated; it
   comes back `tradeable: true` with `waive`; file step 5 from that quote (the trade
   takes no `--waive`: the owner's bound on the card is what it holds to). A no
   files nothing.
3. A waiver holds for that one quote. A new strike, expiry or size asks again.
4. The re-quote before filing (step 5) can cross the `fees` line when the offer only
   warned: the premium moved and Derive's base fee did not. Same strike, expiry and
   size, and the offer they said yes to gave its fees warning: that yes covers it.
   Quote again with `--waive fees`, file from it, and say the new share as you hand them the
   card ("fees are now 32% of the premium"). Never ask a second time. A `spread`
   safeguard, or any other change, asks again.
5. Already accepted: their own words already accept that loss or price ("sell it
   whatever it gets", "I know it loses"): quote with `--waive`, file, say the text once,
   and never ask again.

## The minimum, before an amount

`minimum --underlying <ASSET>` answers "what does the smallest put need" when the owner
has named no amount: the put the strike rule picks (or `--strike`), at the tenor's
expiry (or `--expiry`). It prices nothing. Fields: `instrument`, `strike`, `min_size`
(Derive's least, on `size_step`), `min_collateral_usd` (`min_size` x `strike`),
`expiry`, `settlement` (`cash`), and `lowest_strike`, the same three for the day's
lowest strike, or `null` when the put is that one. Puts only. With `--collateral-pct N`
(under 100): `collateral_pct`, `full_collateral_usd` (`min_size` x `strike`), `min_collateral_usd`
(the larger of N% of it and our suggested Derive's initial margin x 1.5), `min_collateral_pct`
and `margin`; Derive's margin unread, `margin_error` and the N% share itself.

## The sell quote, field by field

| Field | Means |
| --- | --- |
| `instrument` | Derive's name, e.g. `ETH-20261030-2300-P`; passed to `--instrument` as is |
| `strike`, `expiry`, `days_to_expiry` | the price and the instant the note turns on, as Derive states it |
| `pct_otm`, `moneyness` | how far the strike is from spot, in percent, positive when out of the money (a put below spot, a call above it) and negative in the money; `moneyness` says `otm` or `itm`. Say "2.3% below the current price" for an `otm` put, never "in the money" |
| `size` | contracts, which are units of the asset; passed to `--size` as is |
| `collateral.amount` | what the note locks: USDC for a put, units of the asset for a call; passed to `--max-collateral` |
| `collateral.usd` | the same in dollars |
| `collateral.pct`, `collateral.full_usd` | part collateral only (`--collateral-pct`): the share posted, and the full strike x size (`selling.md` § Part collateral) |
| `margin` | part collateral only: Derive's `initial_usd` and `maintenance_usd` for the put, `min_collateral_usd` / `min_collateral_pct` (initial x `buffer`, 1.5), `wipeout_price` |
| `apr_on_collateral_pct` | part collateral only: the net premium over the posted USDC, annualised; `apr_pct` stays on the full cover |
| `premium_usd` | the bid times the size, before fees |
| `fee_usd` | the whole fee: Derive's taker fee plus the Virtuals platform fee |
| `venue_fee_usd`, `platform_fee_usd` | `fee_usd` in its two parts: Derive's, and the Virtuals platform fee (`0`: none). Every quote carries them |
| `net_premium_usd` | what the owner receives: `premium_usd` less `fee_usd` |
| `min_premium_usd` | 95% of what the bid nets at Derive's fee ceiling, rounded down to the cent; passed to `--min-premium` |
| `market` | the `--order market` terms when the book has a bid: `worst_price`, `worst_net_usd`, and `line`, said as written (`buying.md` § Market order) |
| `apr_pct` | the net premium over the collateral, annualised - "if you kept doing this" |
| `breakeven` | strike less the bid for a put, plus it for a call |
| `bad_case` | put only: `price`, the asset `fall_pct` (25) below spot, and `loss_usd`, what the note is down at expiry there, premium already counted. The bad case is said with these, first |
| `below_strike` | put only: `price`, about 7% under the strike, `pay_usd`, what the owner pays out of the collateral if it ends there, and `line`, said as written. Never work out a figure under the strike yourself |
| `limit` | with `--limit-share`: the owner's resting price said against the book (`share` of the bid here), on the tick: `price`, `in_band` (false: Derive's price band refuses it now, `band_price` is the nearest it takes) and `line`, said as written |
| `edge_vs_fair_vol_pts` | how far the bid sits under Derive's own mark; negative for a seller |
| `bid_depth` | contracts on the best bid; a note bigger than this warns it may fill part-way |
| `valid_until` | 60 seconds after the read; quote again past it |
| `waive` | present only when a safeguard was waived; passed to `--waive` |
| `rfq_offer` | present only when the book is wide or holds less than the size: the last line of the offer, as written |
| `worked` | on a put sale, a buy, a close and a buy-back: the `derive-order-manager` duty's settings (`params`), what its wallet starts with (`fund_usdc`) and the most working it could save (`at_mark_saves_usd`). Used only when the owner asks for a better price (`order-manager.md`) |

The spread is the share of the option's value the bid gives up (`1 - bid / mark`):
over 10% warns, over 20% is the `spread` safeguard, and neither applies when it costs
under $1 in all. Fees over 15% of the premium warn, over 30% are the `fees` safeguard.
A premium under $1, or a best bid smaller than the note, only warns. Size is always what
the collateral **fully** covers, rounded down to Derive's step, or at `--collateral-pct N`
what it covers at N% of the strike; part collateral under our suggested margin floor, or
with the margin unread, only warns (`warnings`): Derive decides on the order. No `worked` then.

## The buy quote, field by field

`--product call` or `put`. `--budget` is the most the owner will spend, fees
included; `--size` asks for an exact number of contracts instead (a hedge sized to
what they hold), and `--size min` for the smallest Derive lists ("the smallest call"). `--otm-pct` defaults to 5 for a buy: the strike nearest spot moved 5%
up for a call, down for a put. `--delta 0.30` picks by delta instead. `--strike 2100`
takes exactly the strike the owner named (sell quotes too); an expiry that does not list
it is refused with the strikes it does. On a sell, `--otm-pct 8 --max-delta 0.15` is
put income's rule (`duty.md`): the strike nearest spot at least 8% out of the money whose
delta is 0.15 or less and that has a bid; none fits, it is refused saying so.

`--risk conservative|aggressive` (sell `cash_secured_put` only) sets the tenor, `--otm-pct` and
`--max-delta` from the `STRATEGIES` table, so leave `--tenor`, `--otm-pct`, `--delta` and `--strike`
out with it. The owner's own limits go with it as `--min-below-pct`, `--max-delta` and
`--min-apr-pct` (also on `minimum`), each refused outside `OWN_LIMITS`. The quote then carries a
`strategy` block: `name` (`put-income`), `risk` (`custom` when an own limit differs from the
version's), `based_on` (the version), `tenor`, `roll`, `min_below_pct`, `max_delta`,
`min_apr_pct` (the yearly premium floor) and `below_floor` (true when `apr_pct` is under that floor,
so a duty on this version would not sell it).

`--roll daily|weekly|monthly` (sell `cash_secured_put` and `minimum` only; with `--risk` or alone with
`--otm-pct` and `--max-delta`; never with `--tenor` or `--expiry`) picks the expiry by the roll in place
of the tenor: the nearest to 1, 9 or 28 days out, at least 12, 24 or 24 hours away. `--risk` alone rolls
weekly.

| Field | Means |
| --- | --- |
| `instrument`, `strike`, `expiry`, `days_to_expiry` | as for a sell; `instrument` is passed to `--instrument` |
| `size` | contracts; passed to `--size`. From a budget: the most the budget buys at the ask plus fee **with 5% room**, floored to Derive's step |
| `ask_price`, `ask_depth` | the best offer per contract, and how many contracts sit on it |
| `premium_usd` | the ask times the size |
| `fee_usd` | Derive's taker fee plus the Virtuals platform fee, split as on a sell |
| `total_cost_usd` | `premium_usd` plus `fee_usd`: what the owner pays at today's ask |
| `max_cost_usd` | the ceiling: about 5% over `total_cost_usd`, rounded up to the cent, never over the budget; passed to `--max-cost` unless the owner sets their own. It is what the owner agrees they can lose |
| `cost_line` | the price as the owner hears it: today's total with its premium and fee, then that it buys at the ask and never over the ceiling. Said as written |
| `market` | the `--order market` terms when the book has an ask: `worst_price`, `max_cost_usd` (what `--max-cost` takes) and `line`, said as written; absent when the ceiling is under today's total |
| `breakeven` | at expiry: strike plus total cost per contract for a call, minus it for a put |
| `limit` | with `--limit-share`: the owner's resting price said against the ask ("half of what it costs now" is 0.5): `price` on the tick, `in_band` (false: Derive's price band refuses it now; `band_price` is the nearest it takes) and `line`, said as written |
| `overpay_vs_fair_vol_pts` | how far the ask sits over Derive's own mark; positive for a buyer |
| `fair_value_usd` | Derive's mark times the size |
| `fee_drag_pct` | the fee as a share of the premium |
| `budget_usd` | the budget asked for (absent with `--size`) |
| `valid_until` | 60 seconds after the read |

A buy is refused only with no live ask, or a budget (or size) under Derive's minimum,
with what the minimum costs. The spread and fees are measured as for a sale, the ask
over mark ("you would be paying N% over fair value"): a warning past the lower figure,
a safeguard past the higher. An ask thinner than the size only warns. A waived buy
passes `waive` to `--waive` the same way.

## The close quote, field by field

Prices selling back `--size` contracts of `--instrument`, an option the owner holds
(a positive `size` in `account`), on the bid now.

| Field | Means |
| --- | --- |
| `bid_price`, `bid_depth` | the best bid per contract, and its size |
| `proceeds_usd` | the bid times the size, before fees |
| `fee_usd` | Derive's fee for the sale plus the Virtuals platform fee, split as on a sell |
| `net_proceeds_usd` | what the owner receives: `proceeds_usd` less `fee_usd` |
| `min_proceeds_usd` | 95% of what the bid nets at Derive's fee ceiling, rounded down; the suggested `--min-proceeds`; `null` when the fee takes all the bid pays (market order only) |
| `market` | as for a sale: `worst_price`, `worst_net_usd`, `line` |
| `fair_value_usd` | Derive's mark times the size |
| `edge_vs_fair_vol_pts` | how far the bid sits under mark; negative is the spread |
| `warnings` | the market is wide, or fees take a big share: say so, it does not stop a close |

A close is refused (`tradeable: false`) only when there is no bid; a fee that takes all the
bid pays is the `fees` safeguard (`waivable`, `--waive fees`), and a bid thinner than the
size warns it may fill part-way. An owner
cutting a loss may accept a wide market; tell them it is wide.

## The buy-back quote, field by field

A short position (negative size) is `--side buyback` with the size positive and `--premium-received` the position's `costUsd` scaled to it.


Prices buying back `--size` contracts of `--instrument`, a note the owner **sold** (a
negative `size` in `account`), on the ask now. `--premium-received` is
what they got for it: `net_usd` from the open's fill, or the position's `costUsd` in
`account`, scaled to the size being bought back.

| Field | Means |
| --- | --- |
| `ask_price`, `ask_depth` | the best offer per contract, and its size |
| `cost_usd` | the ask times the size, before fees |
| `fee_usd` | Derive's fee for the buy-back plus the Virtuals platform fee, split as on a sell |
| `total_cost_usd` | `cost_usd` plus `fee_usd`: what ending the note costs at today's ask |
| `max_cost_usd` | about 5% over `total_cost_usd`, rounded up to the cent; the suggested `--max-cost` |
| `market` | as for a buy: `worst_price`, `max_cost_usd`, `line` |
| `premium_received_usd` | as given (absent without `--premium-received`) |
| `result_usd` | `premium_received_usd` less `total_cost_usd`: what the note made, or lost if negative, once bought back |
| `frees` | the collateral it releases: USDC for a put, units of the asset for a call. A buy-back pays from what it frees only up to the USDC really behind it (part collateral frees less) |
| `fair_value_usd` | Derive's mark times the size |
| `overpay_vs_fair_vol_pts` | how far the ask sits over mark; positive is the spread |
| `warnings` | the market is wide, or the buy-back costs more than the note brought in |

A buy-back is refused only when there is no ask; an ask thinner than the size warns it
may fill part-way. An owner getting out of a falling put may accept a wide market; tell
them it is wide.


## After the card

Asked later, the same command again reports the fill, maybe partial: `filled_size` (0: none),
`avg_price`, open `net_usd` and `collateral`, buy `total_cost_usd`, close `net_usd` or
`total_cost_usd`; `moved_first`: USDC moved first, say so; fees `venue_fee_usd` and
`platform_fee_usd`, Virtuals named, at 0 too. `resting`: on the book.

Offering a quote: a sale gives `bad_case` first, then `net_premium_usd`, the lock to `expiry`,
`apr_pct` last, then on its own *"Happy to own 0.13 ETH at $2,200 on 30 October?"*. A buy is not
yield: `cost_line`, the ceiling is all they can lose, `breakeven`; with `worked`, the three
routes, then `route_question` and *"you can lose the whole $199.54 - yes?"*. A sell-back gives
`net_proceeds_usd` against what they paid (`costUsd`) and asks the floor (`min_proceeds_usd`
suggested; `null`: market order only). A buy-back gives `total_cost_usd`, then `result_usd`
and `frees`, and asks the ceiling (`max_cost_usd` suggested); waiting costs nothing.

## The scripts

`scripts/derive.py` is the only one run by hand; it hands each command to the module that
does it. A link install fetches the scripts named here.

- `scripts/quote.py`: `markets`, `chain`, `screen`, `minimum`, `quote` (above).
- `scripts/market.py`: `ticker` and `settlement`, one option's live prices and what it
  settled at, keyless; what the duties read for the heads-up and the outcome.
- `scripts/account.py`: `account` (step 1; fields in `account.md`). `--wallet <address>`
  reads a duty's own wallet; `--full` lists each subaccount whole.
- `scripts/derive.py`: `setup`, `deposit`, `open`, `buy`, `close`, `cancel`, `orders`,
  `withdraw` (steps 4 to 8). Each trade is two runs of one command: the first files an
  approval card of exactly what it will do (SKILL.md step 8), the second, once the owner
  approved it, trades with the trading key. A background run does the second the moment
  they approve. Exit 0: done or waiting; 1: a read failed; 2: refused, nothing done; 3: it
  may have traded, never re-run.
- `scripts/rail.py`: what every command shares: Butler's commands, the approval card,
  the deposit, and the trading key's setup.
- `scripts/session.mjs`: the trading key in Butler's vault (`derive.<wallet>`), made and
  signed with there, run by `rail.py` only; it prints nothing.
- `scripts/portfolio.py`: the Platforms row, run by Butler's sync, never in chat.
- `scripts/venue.py`: `precheck` and `withdraw` for a duty wallet's teardown or a copy's
  Stop, run by Butler, never in chat. `withdraw` answers `empty`, `withdrawalSent` and `holdUntil` too, and
  takes `--idempotency-key` so a re-run under the same key never sends an order or a withdrawal
  twice (README § Deleting a duty).
- `scripts/transit.py`: money on its way out of Derive. `derive.py withdraw` records each
  withdrawal before sending it, and `venue.py precheck` counts it in transit until its USDC
  lands on Ethereum or Derive marks it settled.
- `scripts/verifier_key.py`: the read-only key of the platform's copy verifier, which has no
  vault; it refuses anywhere else.
- `scripts/make_duty.py`, `scripts/duty_program.py`: building a custom duty (`duty.md`).
