# Buying a call or a put

Buying an option is **not yield**. The owner pays a price up front - the premium plus
Derive's fee - and gets the right to a payout at expiry:

- a **call** pays (settlement price - strike) x size if the asset ends **above** the
  strike: upside on a rise, without buying the asset;
- a **put** pays (strike - settlement price) x size if it ends **below** the strike: a
  bet on a fall, or a hedge for an asset they already hold.

If the asset does not end past the strike, the option expires worthless and the whole
cost is gone. That cost is also the most they can lose: nothing is borrowed and
nothing is locked beyond it.

## The quote

A buy reads this file only. `--budget` is the most they will spend, fees included; a size
they named is `--size`.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buy --product call --underlying ETH --budget 200
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buy --product call --underlying ETH --budget 200 --tenor monthly --otm-pct 5
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buy --product put --underlying ETH --size 1 --delta 0.30
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side buy --product put --underlying ETH --budget 50 --expiry 2026-11-13 --strike 2100
```

The strike is the rule's (5% past today's price, monthly) unless they named one. Every
quote carries `tradeable`, and `reasons` (Derive's own limit: nothing can be filed),
`safeguards` (`waivable: true`: held until their yes, then quoted again with `--waive <ids>`;
`references/helper.md` § Safeguards) and `warnings` (said as written, never stopping it).

## The one yes

One question decides a buy, on every buy: an explicit yes to the number, asked after the
offer. "You can lose the whole $199.54 - yes?" A yes to the idea is not a yes to the
amount. The figure goes in the question itself, card or text; "the entire amount spent is
gone" is not a number. Their plain yes to it is the yes to file: quote again (SKILL.md
step 5) and file.

There is no first-time check and no other question. What a buyer must know is said in the
offer itself, as statements, every time: the whole cost can be lost; it pays only past the
breakeven on the expiry date, and is worth a little less each day the asset stands still;
selling it back early pays only what the market bids then, often less than was paid. Never
ask anything before quoting, and never add "Clear?" questions to the offer.

## Choosing is theirs

Butler never picks the trade. "Just buy whatever looks good", "you pick", "the best
one": say Butler does not choose trades, and ask which asset, the most they will
spend, and roughly when it should expire. Quote nothing until they have named an
asset and an amount. Never make up a budget, even a small one. Monthly by default:
weeklies lose too much to fees and the spread.

The helper's strike rule is a starting point, said as one, with the quote's own
numbers: "That is a call about 5% above today's price, expiring 30 October. Nearer,
further, or another date?" `--delta 0.3` instead of `--otm-pct` holds the odds steady
if they ask for that. A strike they named ("the 2100 put") is `--strike 2100`, with
`--expiry` for the day (`YYYY-MM-DD`): never a rule that lands near it, and never a
price read off `chain`. A quote whose `strike` or `expiry` is not what they named is not
offered; an expiry without that strike is refused with the strikes it lists, so say
those and ask.

## Saying it out loud

Every number is a **field on the buy quote**. Never compute one.

| In the sentence | Field |
| --- | --- |
| what it costs today, and the most they pay | `cost_line`, as written. The premium and fee add up to `total_cost_usd`, never to the ceiling: never put them after "at most" |
| the most they can lose | the ceiling: `max_cost_usd` (the card's "You pay at most"), or the one they set (below) |
| fees | `fee_usd`, always its own line, split when `platform_fee_usd` is above 0: "$0.65 in fees: $0.62 to Derive and $0.03 Virtuals platform fee". At 0: "$0.62 in fees, all Derive's; no Virtuals platform fee". Always the words "Virtuals platform fee", never "platform" alone, and never Butler's. The receipt after the fill says it the same way, at 0 too |
| where it starts paying at expiry | `breakeven` |
| the price it turns on | `strike` |
| the date | `expiry`, its time as given, never one from memory |
| how much | `size`, in units of the asset |
| how good the price is | `overpay_vs_fair_vol_pts` |
| a wide book, or one that holds less than the size | each of `warnings`, then `rfq_offer` when the quote has it, as written, before the closing question |

## The shape

Four beats, in this order:

1. **It is a bet: today's price, the ceiling, and the most it can lose.** "This is not
   yield. About $190.03 at today's price ($189.38 premium plus $0.65 in fees). The order
   allows 5% for the price moving before it fills, so you pay at most $199.54; you can
   set a different ceiling. You can lose all of what you pay."
2. **What it pays.** "If ETH is above $2,600 on 30 October, the call pays $2.95 for
   every dollar above that."
3. **Breakeven and time, in one sentence.** "It only beats what you paid above about
   $2,664, and each day ETH stands still it is worth a little less."
4. **The date.** "It settles on 30 October at <`expiry`'s time>; you can sell it back
   before then."

For a put, the same with "below": "If ETH is below $2,350 on 30 October, the put pays
$3.45 for every dollar below that; it only beats its cost below about $2,295."

## The ceiling

`max_cost_usd` is `total_cost_usd` plus room, so a small move between the quote and
the fill does not stop it. The order fills at the best ask up to the ceiling; if the
price holds, they pay about `total_cost_usd`. `cost_line` says the room and that they
can set a different ceiling: say both, once, and do not ask about it. A yes to the
amount is a yes to `max_cost_usd`.

If they name their own ceiling ("no more than $195", "no room"), it replaces
`max_cost_usd` everywhere: in the yes, in funding, and in `--max-cost`. Naming it is
not the yes: ask again with it, "You can lose the whole $195 - yes?", and file only
after that yes. Never pick a different ceiling for them.

- Under `total_cost_usd`: it would not fill at today's price. Say that and ask again.
- With a budget, never over `budget_usd`; for more, quote again with the new budget.
- Less room means more no-fills. A buy that does not fill moved past their ceiling:
  re-quote and re-ask, never re-file the same ceiling.

## Words

| Do not say | Say |
| --- | --- |
| "invest", "yield", "earn" | "pay $190 for the chance of a payout" |
| "protected", "insured", "safe" | "if ETH ends below $2,350, the put pays the difference in USDC" |
| "you can't lose more than…" as comfort | "you can lose all $199.54" |
| "it will pay if ETH goes up" | "it pays if ETH is above $2,664 on 30 October" |
| "cheap" | the price, and `overpay_vs_fair_vol_pts` if it is wide |

## When the price is poor

The ask over Derive's own mark is what the buyer gives away crossing the spread.

- over 10% of the option's value: a `warning`. Say it as written; the choice is theirs.
- over 20%: the `spread` safeguard holds the buy back until they waive it
  (`references/helper.md` § Safeguards).

Either one, or a best ask that holds less than the size, puts `rfq_offer` on the quote:
end the offer with it, as written (`references/helper.md`).

## A hedge

A put on an asset they hold limits the loss on it below the strike, for a price.
Quote it with `--size` set to what they hold (never more - beyond that it is a bet on
a fall, not a hedge). Say what it does not do: it pays USDC into the Derive account at
expiry; it does not sell their ETH, and between the strike and spot they still carry
the fall.

## Closing early

An option the owner **bought** shows in `account` positions with a
positive `size`; a sold note shows negative, and closing that one is a buy-back
(`references/selling.md`).

Quote it with its instrument and size from `positions`:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --side close --instrument ETH-20261030-2600-C --size 2.95
```

**The size is theirs, up to what they hold.** Read `positions` first. Asked to close
more than the position ("sell 5 of my ETH calls" with 0.16 held), say so and ask:
"You hold 0.16 of that call, not 5. Sell all 0.16?" Never shrink the size quietly,
and never pick between two positions for them.

Quote the close with `quote --side close --instrument <name> --size <size>`. Say
`net_proceeds_usd` against what they paid (the position's `costUsd`), plainly
when it is less: "Selling back now gets about $178.73 after fees, against $190.03 you
paid." Give any `warnings` as written ("fees take 16% of what the bid pays").

**Then ask for the floor**, the least they will take, with `min_proceeds_usd` as the
suggestion: "The least you'd take? I'd suggest $169.79, so a small move doesn't stop
it." File only the floor they agreed, and quote again after their answer: the card
needs a quote under 60 seconds old.

If it does not fill, nobody bought at that floor; the price moved. Say exactly that,
never "no liquidity", and re-quote before offering again, never re-filing the same
floor. Offer RFQ with that re-quote (`references/rfq.md`). With `no live bid`, nobody is bidding for this option right now: holding it to
expiry costs nothing, and the lifecycle duty reports the outcome.

A close sells only what they hold (`reduce_only` on the venue). Nothing is filed or
deleted after it: the lifecycle duty watches whatever the account still holds.

## At expiry

Derive settles in cash at the `expiry` time. A bought option that ends in
the money pays automatically into the Derive account: (settle - strike) x size for a
call, (strike - settle) x size for a put. Nothing has to be done to collect it. It
stays in the account until withdrawn. One that ends out of the money pays nothing.

The lifecycle duty (SKILL.md step 7) tells the owner the day before and again with the
outcome, for every option the account holds. Nothing is filed for it per buy.

A bought option pays cash and buys nothing, so it is never `derive-put-delivery`.

## Say to the owner

"This is a bet, not yield. 2.95 ETH calls at $2,600: about $190.03 at today's price
($189.38 premium plus $0.65 in fees). The order allows 5% for the price moving before
it fills, so you pay at most **$199.54**; you can set a different ceiling. If ETH is not
above about $2,664 on 30 October you lose all of it, and it is worth a little less each
day ETH stands still. You can sell it back before then, but only for what the market pays
at the time. You can lose the whole $199.54 - yes?"

A quote with a warning and `rfq_offer`: both are said before the question, never dropped
for it. A yes to the number that does not say which is the order book: file on the book,
never ask again. "… The best ask is only 25 contracts and
this buy is 40, so it may fill part-way. I can also ask the market makers for a price
instead of taking the order book (RFQ): they get 20 seconds to quote inside your limit,
and if none does, nothing trades. Order book or RFQ? Either way, you can lose the whole
$2,034.90 - yes?"
