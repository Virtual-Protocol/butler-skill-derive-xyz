# derive-lifecycle

Watches **every Derive option the owner holds** to its outcome: sold or bought, in the main wallet's Derive account and in every Butler wallet's own. One duty per owner, with nothing to set. The derive-xyz skill files it once, in the turn its first trade's card is filed, and never per trade.

## How it is filed

`{"recipe": "derive-lifecycle", "movesFunds": false, "title": "Derive options to expiry", "triggers": [{"kind": "timer", "intervalSeconds": 900}]}`, with no `params`. A sold put whose owner asked to end up owning the asset is filed as `derive-put-delivery`, and its name is added to `EXCEPT` here so only that duty reports on it.

## What it does

| When | The owner gets |
| --- | --- |
| every run | nothing: it reads what each account holds and remembers each option's size and what it cost or brought in (`costUsd`, fees included) |
| `HEADS_UP_HOURS` before an option's expiry, once | where the asset is on Derive's own index, and which way the option is leaning |
| after expiry, once Derive publishes the price | a sold note: what they kept, or what they agreed to buy or sell, as a loss in cash; a bought option: what it paid against what it cost, or that it expired worthless. Told from what the account last showed |

**Where it looks.** Every read is the derive-xyz skill's `derive.py`, straight from Derive, found at `DERIVE_SCRIPTS`. `derive.py account --full` answers for the main wallet. A Butler wallet's own Derive account (a duty trading from its own wallet, such as `derive-order-manager`) is found by its Derive Platforms row (the skill's portfolio sync writes one for each wallet holding a Derive account), matched to the wallet by address in `/wallets`, and read with `derive.py account --full --wallet <address>`. Its notes name that wallet. A wallet bound to a live duty whose `PARAMS` carry `REPORTS_OWN_OPTIONS: true` (put income) is skipped, since that duty reports its own puts; if `/duties` cannot be read, the wallet is reported as before. Prices are `derive.py ticker` (the heads-up) and `derive.py settlement` (the outcome). It never files a card: an account Butler holds no trading key for (`action: setup`) is unread, and changes nothing.

## What it will not do

- **Spend anything.** It runs no command that moves money and gets no pocket.
- **Say "you now own" after an assigned put.** Derive settles in cash: the owner holds the loss in USDC, not the asset.
- **Guess a settlement.** No price yet: it waits, saying so once past 6 hours.
- **Report a close.** A position gone before expiry on two reads in a row is dropped quietly; the close had its own note. One empty read, or an account that cannot be read, changes nothing.
- **Finish.** With nothing held it idles, and picks up the next option by itself.
- **Watch what it never saw.** An option opened and closed, or expired, between two runs is not reported. A Butler wallet's account is seen only once the Platforms sync has written its row (hourly, or right after the skill acts on it).

## Settings

| Name | Unit | Means |
| --- | --- | --- |
| `HEADS_UP_HOURS` | hours, default `24` | how long before expiry each heads-up is sent |
| `EXCEPT` | list of option names, default none | options another duty reports on (`derive-put-delivery`) |
| `DERIVE_SCRIPTS` | path | the skill's scripts folder |
| `LANGUAGE` | `en`, `ko` or `zh` | the language every note is written in, for good: the chat's when it is filed; unset, the owner's app language |

## Trigger

`{"kind": "timer", "intervalSeconds": 900}`. Settlement is usually published within minutes of expiry, so a 15-minute timer reports it within the half hour.
