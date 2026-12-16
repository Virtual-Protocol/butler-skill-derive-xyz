# derive-put-delivery

Watches one cash-secured put the owner **sold** on Derive (`derive.py open`) to its outcome and, if it is assigned, **buys the asset** the put agreed to buy. Derive settles in cash, so without the buy an assigned put leaves the owner holding the loss in USDC and none of the asset. The derive-xyz skill files it only when the owner asked, before the open, to end up owning the asset, and sets `REPORTS_POSITIONS` to the put so the skill's portfolio sync leaves its notices to this duty.

## How it is filed

Filed with `recipe: "derive-put-delivery"` only once the open has filled (the second run of `derive.py open` answers its fill), with settings from that answer, never the quote: `INSTRUMENT` as filled, `STRIKE` from it, `SIZE` = `filled_size`, `PREMIUM_USD` = `net_usd`, `COLLATERAL_USD` = `STRIKE` x `SIZE`. `TOKEN_ID` is the token to buy, from its `/token-search` row (`native:8453` for ETH on Base). `spendBasis: {"perTrade": "COLLATERAL_USD", "times": 1}`: the buy never costs more than the collateral, so the pocket card opens on it.

## What it does

| When | The owner gets |
| --- | --- |
| `HEADS_UP_HOURS` before expiry, once | where the asset is on Derive's own index, and which way the note is leaning |
| after expiry, once Derive publishes the price | what they kept, or what they agreed to buy; then the duty finishes |
| after an assigned put | a spot buy of SIZE x the settlement price of the `TOKEN_ID` token, through `acp trade`, keyed `note:<duty>:deliver` |

## What it will not do

- **Say "you now own" without a filled buy.** A pending, refused or unknown buy is reported as such.
- **Buy without a settlement price.** No price yet: it waits, saying so once past 6 hours. An unreadable read is reported as broken.
- **Retry the buy.** One key; an unclear answer goes to `exec_status`.
- **Buy for a put it did not see held.** Bought back before expiry, it ends after two account reads in a row without it; missing at the last read before expiry, it reports and does not buy.
- **Buy by ticker.** Only the `TOKEN_ID` pin, on its own chain.
- **Move collateral.** Withdrawing it is a separate `derive.py withdraw`.
- **File a card to read.** An account Butler holds no trading key for (`action: setup`) is unread, and the put is held.

## Settings

| Name | Unit | Means |
| --- | --- | --- |
| `INSTRUMENT` | Derive's name | a put, as filled: `ETH-20261030-2450-P` |
| `UNDERLYING` | ticker | the prefix of `INSTRUMENT` |
| `TOKEN_ID` | pin | `native:<chainId>` or `<address>:<chainId>`: the one token the buy trades |
| `STRIKE` | US dollars | the price agreed to buy at |
| `SIZE` | units of the underlying | as filled |
| `PREMIUM_USD` | US dollars | kept, net of the fee |
| `COLLATERAL_USD` | US dollars | USDC locked behind the put; sizes the pocket |
| `HEADS_UP_HOURS` | hours, default `24` | how long before expiry the heads-up is sent |
| `DERIVE_SCRIPTS` | path | the skill's scripts folder |
| `LANGUAGE` | `en`, `ko` or `zh` | the language every note is written in, for good: the chat's when it is filed; unset, the owner's app language |

## Where it reads

Every read is the derive-xyz skill's `derive.py` in `DERIVE_SCRIPTS`, straight from Derive: `account --full` for whether the put is still held, `ticker` for the heads-up's index, `settlement` for the outcome. A command that cannot read Derive is a broken read, never "no price yet".

## Trigger

`{"kind": "timer", "intervalSeconds": 900}`.
