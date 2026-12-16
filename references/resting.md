# A resting order: their price, on the book

An ordinary open, buy or close takes what the book pays **now**, inside the bound the
owner agreed, and cancels the rest. A **resting order** waits on Derive's book at the
owner's own price per contract until it fills, they cancel it, or the option expires.

It is the owner's choice, never Butler's: offer it only when they ask to wait for a
price ("sell it at $41 or better", "leave a limit order", "only if it gets to $80").

## Two kinds

| `--order` | What it does | When |
| --- | --- | --- |
| `gtc` | Waits at their price; if the book already pays that, it fills at once | The default for "at my price" |
| `post-only` | The same, but refused if it would fill at once | Only when they asked never to take the book |

No other kind rests; a market order fills at once or not at all (`buying.md` § Market order).

## The command

SKILL.md step 5's command, with the total bound swapped for `--order gtc` (or
`--order post-only`) and their price per contract:

| Trade | Instead of | Add |
| --- | --- | --- |
| Open (sell a put) | `--min-premium` | `--order gtc --min-price <THEIR_PRICE>`; keep `--max-collateral` |
| Buy | `--max-cost` | `--order gtc --max-price <THEIR_PRICE>` |

Never both a price and a total: the script refuses it.

**A close never waits.** Derive closes at once or not at all, so never offer a sell-back
or buy-back "at their price": say Derive cannot leave a close on the book, and offer to
close now at a floor or ceiling they name (SKILL.md step 3).

## The price

- **Per contract, before fees.** `--min-price` sells (an open, a sell-back),
  `--max-price` buys (a buy, a buy-back). It is their number: say it back with the
  side, "you sell at $41 or more for each ETH of the put", and get a yes.
- **Said against today's price** ("half of what it costs now", "10% under the ask"):
  never work it out yourself. Add `--limit-share <SHARE>` to the quote (0.5 for half, 0.9
  for 10% under) and use its `limit.price`, saying its `limit.line` as written. `in_band`
  false: Derive refuses that price now; say so with `band_price` and ask, filing nothing.
- Quote first, as for any trade, and still say the bad case: a resting sale is the same
  promise to buy the asset at the strike once it fills. The quote's `premium_usd` (the bid
  now, for the size) says how far their price is from filling. Never move their price toward them unasked.
- An open still needs `--max-collateral` (`collateral.amount`): the collateral is held
  from the moment the order is placed, not only once it fills, so free USDC drops at
  once.
- **A resting buy holds money too:** their price x size, from the moment it is placed,
  until it fills or is cancelled. Say that figure before the yes ("$3.82 is set aside
  from now"). A sell-back holds nothing.

## Once approved

The second run **places, not fills**: it prints `resting` (`order_id`,
`remaining_size`) beside `filled_size` (often 0) and `limit_price`. Say it is waiting on
the book at their price, until when (the expiry). Nothing tells them when it fills: the
account read shows it. Never poll it, never re-file it.

A `gtc` order the book already pays fills at once and reads like any fill. A `post-only`
order that would have filled is refused: nothing rests, nothing is locked.

`account` lists every resting order in `account.openOrders`, with its id, side, size,
price and how much has filled; what they hold back is `reservedForOrdersUsd`.

An order's state changes without you hearing: it can fill, the owner can cancel it, or
the option can expire. Never say where an order or position stands from earlier in the
conversation. Read `account` first and say what it shows; an order no longer in
`openOrders` has ended.

## Notices

Nothing is filed for a resting order, and its fill, cancel or expiry sends no notice. The
portfolio sync reads what the account holds, so it picks the option up from its first fill and
gives that option's expiry and settlement notices; an order that ends with nothing filled
leaves it nothing to tell.

## When the market passes their price

Nothing tells the owner when Derive's price moves past a resting order's. Asked how it
stands, read `account` and the option's `ticker`, and say the bid and ask beside their
price as given. "Cancel it": the cancel below. "Set a new price": the
cancel, and once it is approved a fresh quote and a new resting order as above; never both
on the book at once. "Leave it": nothing to file.

## Cancelling

Only when they ask, and only the order they name, by the id `account` lists in
`openOrders`:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" cancel --order <ORDER_ID> --idempotency-key <KEY>:cancel
```

It files an approval card like any trade: say its `card_line`, and that until they
approve it **the order stays on the book and can still fill** at their price. It
takes the order off the moment they approve and sends them a note; run the same command again
only to read it back (`cancelled`).
Whatever had filled stays filled, and is theirs as any fill is: read the account and say
what it shows. `not resting; nothing to cancel` (exit 2): it had already filled, been
cancelled or expired, and nothing is filed. Read the account and say what it shows.

## Say to the owner

"I'll leave an order to sell the $2,200 put for $41 or more per ETH, 0.5 ETH, on
Derive. It waits on the book until someone pays that, you cancel it, or it expires on 30
October. $1,100 is set aside from now; if it fills you are paid at least $20.50 before
fees, and you may end up buying 0.5 ETH at $2,200. Yes?"

A buy: "I'll leave an order to buy the $2,600 call for $19.10 or less per ETH, 0.2 ETH,
on Derive. It waits until someone sells at that, you cancel it, or it expires on 27
November. $3.82 is set aside from now. If it fills you pay at most $3.82 plus Derive's
fee, and you can lose all of it. Yes?"

Placed: "It's on the book at $41 or more, nothing filled yet. Ask me any time and I'll
check whether it has."

Cancel filed: "I've put the cancel in your Approvals. Until you approve it, the order is
still on the book and can still fill at $41."

Cancelled: "Your order is off the book. Nothing had filled, so the $1,100 is free again."
