# Selling a put for income

A note is one **cash-secured put**, sold short and **fully collateralised** in USDC
(strike x size; part collateral only on the owner's ask, § Part collateral): the owner agrees to buy the asset at a lower price if it falls
there, and keeps the premium either way.

This is not lending and not a vault. The owner is **selling someone else insurance**
and keeping the fee. The premium is certain. What they own at expiry is not.

## The quote

A sale reads this file only. No amount from them: `minimum`, say what it needs, and ask.
No asset named: `screen`, name the ones that are `tradeable`, and ask.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" minimum --underlying ETH
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" screen --collateral 5000
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying ETH --collateral 5000
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying ETH --collateral 5000 --tenor monthly --otm-pct 10
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying ETH --collateral 5000 --delta 0.20
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" quote --product cash_secured_put --underlying ETH --collateral 5000 --expiry 2026-11-27 --strike 2100
```

The strike is the rule's (10% below today's price, monthly) unless they named one. Every
quote carries `tradeable`, and `reasons` (Derive's own limit: nothing can be filed),
`safeguards` (`waivable: true`: held until their yes, then quoted again with `--waive <ids>`;
`references/helper.md` § Safeguards) and `warnings` (said as written, never stopping it).

## Does it fit?

- **Would they buy the dip?** A note fits idle USDC whose owner would happily buy the
  asset lower. If not - or they want to earn on an asset they hold - there is no note
  here: say so and stop.
- **Which asset is theirs to name.** `screen` says which assets can carry a note today;
  it is not a menu. Never lay out APRs of assets or strikes side by side. If more than
  one is `tradeable`,
  name them and ask which they would happily own lower, then quote that one, with its
  `warnings` and any safeguard.
- **How much is theirs to name.** No amount yet: quote nothing, not even at a round
  number or their whole balance. `minimum` says what the smallest put needs on Derive,
  at the strike rule's put and at the day's lowest strike; say those and ask.
- **How much, in one asset.** The collateral is locked until expiry. Getting out
  early means buying the note back, which can cost more than it brought in.
- **A strike or day they named** goes in as `--strike` and `--expiry` (`YYYY-MM-DD`),
  never a rule that lands near it. A quote whose `strike` or `expiry` is not what they
  named is not offered; an expiry without that strike is refused with the strikes it
  lists, so say those and ask.

## The one yes

One question decides a sale, on every sale: the ownership question, asked after the offer
(§ The shape). Their plain yes to it is the yes to file: quote again (SKILL.md step 5) and
file. A no or a vague answer ends it.

There is no first-time check and no other question. What a seller must know is said in
the offer itself, as statements, every time. Never ask anything before quoting, and never
add "Clear?" questions to the offer.

## Saying a note out loud

Every number below is a **field on the sell quote**. Nothing here is computed by the
model. If a sentence needs a number the quote does not carry, the sentence is wrong.

| In the sentence | Field |
| --- | --- |
| the bad case: "if ETH falls 25% to $1,844" | `bad_case.fall_pct`, `bad_case.price` |
| what they are down there, premium counted | `bad_case.loss_usd` |
| what they earn | `net_premium_usd` (never `premium_usd` - that is before fees) |
| the floor on the open | `min_premium_usd` |
| "a year, if you kept rolling" | `apr_pct` |
| the price they might buy at | `strike` |
| the date | `expiry` |
| how much of the asset | `size` |
| what is locked | `collateral.amount` (`collateral.usd` in dollars) |
| fees | `fee_usd`, always its own line, split when `platform_fee_usd` is above 0: "$0.65 in fees: $0.62 to Derive and $0.03 Virtuals platform fee". At 0: "$0.62 in fees, all Derive's; no Virtuals platform fee". Always the words "Virtuals platform fee", never "platform" alone, and never Butler's. The receipt after the fill says it the same way, at 0 too |
| how good the price is | `edge_vs_fair_vol_pts` |
| a wide book, or one that holds less than the size | each of `warnings`, then `rfq_offer` when the quote has it, as written, after the four beats and before the ownership question |

## The shape

Four beats, in this order. The bad case comes first, with a dollar figure from
`bad_case`, before any premium, APR or fee is said.

1. **The bad case.** "If ETH falls 25% to $1,844 by 30 October, you still pay $2,200
   each for 0.13 ETH, and you are down about $44, even after the premium."
2. **The money, and the date.** "In return you are paid $2.12 now, after a $0.60
   fee, and it is yours whatever happens."
3. **The good case.** "If ETH is above $2,200 on 30 October, you keep the $2.12 and
   your $286 is free again."
4. **What is locked.** "Your $286 cannot be touched until 30 October. Getting out early
   means buying it back, which can cost more than you were paid."

`apr_pct`, if said at all, comes after all four, with its condition (below).

Then the ownership question, **on its own**, in the asset's terms, after the offer
and before any card: "Happy to own 0.13 ETH at $2,200 on 30 October?" A yes to the
yield is not a yes to this; never fold it into "shall I go ahead?". It ends the reply:
no "What you can do" list after it, and no other strike, expiry, asset or venue.

## A no to owning it

A no, a "maybe", or a yes to the money with a no to the asset ends selling. Say so in
one line and stop. Every cash-secured put on that asset carries the same promise, so
do not offer another strike, tenor or size, and do not suggest or invite another asset:
"if there's an asset you'd be happy to own, I can quote that" is an invitation, and so
is pointing them at buying a call. Stop at the one line. Only if the owner names an
asset they *would* own, unprompted, start again from the top for that one.

## Words

| Do not say | Say |
| --- | --- |
| "yield", "APY", "earning 16%" | "earns $2.12 over 24 days - about 16% a year if you kept doing it", after the bad case |
| "if assigned" | "you pay $2,200 for each ETH" |
| "risk of loss" | "if ETH falls 25% to $1,844 you are down about $44" (`bad_case`) |
| "capital is deployed" | "your $286 is locked until 30 October" |
| "collect premium" | "the $2.12 is yours once it fills, whatever happens" |
| "safe", "guaranteed", "low risk" | nothing - do not reach for a reassurance |

The premium is the only guaranteed part. Say *that* is certain, and be plain that
nothing else is.

## APR, honestly

`apr_pct` annualises one note that has not happened yet. It is not a rate of return
and it does not repeat by itself - it assumes they roll into a similar note every
month at a similar price, which the market may not offer.

Always attach the condition: "about 16% a year **if you kept rolling it at today's
prices**". Never "16% APY", and never put it in a headline on its own.

## When the price is poor

The bid under Derive's own mark is the spread, and it is what a market maker keeps.

- over 10% of the option's value: a `warning`. Say it as written, before the ownership
  question; the choice is theirs.
- over 20%: the `spread` safeguard holds the note back until they waive it
  (`references/helper.md` § Safeguards). A waived note still gets the bad case and the
  ownership question.

Either one, or a best bid that holds less than the size, puts `rfq_offer` on the quote:
end the offer with it, as written (`references/helper.md`).

An owner who hears "16% a year" without hearing that the spread took part of the
premium has been told half of it.

## Part collateral

Only when the owner asks to post less than strike x size ("30% collateral", "leverage").
Never offer it, never suggest a share. It is their choice once they have heard this, in
their words, before any quote at that share:

- **Derive may close it out.** Under its margin, Derive closes the put at a loss before
  expiry; nothing waits for settlement.
- **The worst case is the whole Derive account, not the posted amount.** In chat the put
  posts from the AI Wallet's Derive account: a close-out can take the cover of every other
  put there and all its free USDC. Say it in those words.
- **The income looks bigger than it is.** `apr_on_collateral_pct` is on the posted USDC;
  `apr_pct` (on the full strike x size) is the one to compare.

Then quote with `--collateral-pct N`. `collateral` gains `pct` and `full_usd`; `margin` gives
Derive's `initial_usd` and `maintenance_usd`, `min_collateral_usd` / `min_collateral_pct`
(Derive's initial margin x `buffer`, 1.5) and `wipeout_price` (where the loss eats the posted
USDC and the premium); `bad_case.over_collateral_usd` is how much of the 25%-fall loss is past
what was posted. Under that suggested floor, or with Derive's margin unread, the quote only
warns (`warnings`): say it, and that 100% always works; the choice stays theirs and Derive
decides on the order. No order manager, no resting or market order. `minimum
--collateral-pct N` gives the least we suggest posting at that share.

File with `--collateral-pct <collateral.pct>` (SKILL.md step 5). Run 1 answers `disclosure`
and `margin` (Derive's margin for the whole subaccount after the sale, `venue.md` § Margin):
say both as written before they approve; neither stops the order. The card's Collateral row
reads "posted, N% of $X; Derive may close it out". On the position card a put under full
cover reads "Collateral posted $P (N% of $X)": the USDC Derive holds in that subaccount, shared
across its puts by strike x size.
`account --collateral-pct N` reads their puts at that share, with `marginHeadroomUsd`,
`maintenanceHeadroomUsd` and `underLiquidation`.

## Settlement and delivery

**Derive settles in cash.** An in-the-money put reduces USDC by (strike - settlement
price) x size; it does not deliver ETH. "You now own ETH at $2,300" is true only after
a separate spot buy has filled. The portfolio sync's expiry notices never buy: they
only report.

Only when the owner asked before the open to end up owning the asset, file
`derive-put-delivery` (SKILL.md Duty usage; `recipe_search` gives its ref) with `REPORTS_POSITIONS`
set to `[INSTRUMENT]`, so the portfolio sync sends no notice for that put and only one
duty reports on it. It watches the same way and buys the asset if the put is assigned:

```json
{"recipe": "derive-put-delivery", "title": "Watch {INSTRUMENT}, buy {UNDERLYING} if assigned",
 "triggers": [{"kind": "timer", "intervalSeconds": 900}],
 "spendBasis": {"perTrade": "COLLATERAL_USD", "times": 1},
 "params": {"DERIVE_SCRIPTS": "<SKILL.md Duty usage>", "LANGUAGE": "<SKILL.md Duty usage>", "INSTRUMENT": "<instrument>", "UNDERLYING": "<prefix>",
 "TOKEN_ID": "<pin>", "STRIKE": <strike>, "SIZE": <filled_size>,
 "PREMIUM_USD": <net_usd>, "COLLATERAL_USD": <collateral, in dollars>}}
```

Its numbers come from the open's fill, never the quote. Filed in a chat that already
filed an options duty, it needs `"alongside": [<this chat's earlier duties>]`.
`duty_delete` it once that put is closed.

`TOKEN_ID` is the token it buys: ETH is `native:8453`; BTC is the verified, non-stock
Base row of `bevo-read token-search BTC` as `<address>:8453` (ask if two fit). It
spends, so a spending-limit card opens on the collateral: tell the owner that holding
it lets the buy go through at settlement, and that without it the buy waits for their
approval then.

The premium and the freed collateral stay in the Derive account until withdrawn.

## Buying back early

A sold note shows in `account` positions with a **negative** `size`.
Buying it back ends it before expiry and frees its collateral. Quote it with
`quote --side buyback --instrument <name> --size <size as a positive number>
--premium-received <USD>`, where the premium is the open's `net_usd` (or the
position's `costUsd`) scaled to the size being bought back.

Say `total_cost_usd`, then `result_usd`, plainly when it is negative: "Buying it back
now costs about $4.46 with fees. You were paid $3.00 for it, so you would take a $1.46
loss now." Give any `warnings` as written. Then say what waiting does: holding to
expiry costs nothing to do, and the note may still expire worthless. Then ask for the
ceiling, the most they will pay, with `max_cost_usd` as the suggestion; file only the
ceiling they agreed, quote again after their answer, and never raise it without
asking. The size is at most what they sold (the negative `size`, as a positive
number); asked for more, say what they hold and ask.

The usual reasons: most of the premium is already earned and they want the collateral
back, the asset is falling toward the strike and they would rather pay than buy it
there, or they need the USDC. Buying back after a sharp fall usually locks in a loss
that expiry might not have; say so, and let them choose.

A market order buys it back now when the ceiling will not: `buying.md` § Market order (the
bad case and the ownership question come first).

## The wheel

After a put is assigned, the classic next note is a covered call on the asset. Not
here yet: v1 offers puts only, Derive settles in cash, and a call needs the asset
inside the Derive account. The next note is another put. Offer it as a choice, not a
sequence: an owner who has just taken a loss may want to stop.

Never roll without a fresh yes, but through a put income duty the owner set up for it
(`duty.md`, Put income).

## Sizes

The smallest note is the quote's `min_size` x the strike, so it moves with the strike; a
smaller one is refused with what the minimum needs (`collateral too small`). Fees make
anything near it poor value.
Monthly by default: weeklies lose far more of the premium to fees and the spread, and
the quote warns when fees pass 15% of it.

## Say to the owner

"If ETH falls 25% to $1,844 by 30 October, you still pay $2,200 each for 0.13 ETH and
are down about $44, even after the premium. In return you are paid **$2.12** now, after
a $0.60 fee. If ETH is above $2,200 then, you keep it and your $286 is free again;
until then it is locked, and getting out early means buying it back, which can cost more
than you were paid." Then, on its own: "Happy to own 0.13 ETH at $2,200 on 30 October?"

A no to that, and nothing after it: "Then a put is not for this money - every one is a
promise to buy. I won't file anything."

A wide market: "You can sell it, but the spread is wide today: selling here hands over
16% of the option's value. Still want it?"

A safeguard: "Butler has a safeguard here: selling now hands over 28% of the option's
value to the spread. Still want to go ahead, and happy to own it at that price?"
