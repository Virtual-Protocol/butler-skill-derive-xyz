# derive-xyz

The `derive-xyz` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
options on [Derive](https://www.derive.xyz) (sell a cash-secured put for income, buy a
call or a put, close early, rest an order at the owner's price, deposit, check and
withdraw), and duties that trade options by themselves. This README is for the people
maintaining the repo. A butler receives `SKILL.md`, `references/**/*.md`,
`scripts/**/*.py` and `scripts/**/*.mjs`.

- **Version:** 0.3.3 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `derive-xyz`. Not listed in the hub's `skills.json` yet.
- **Split from** `options-trading` 2.19.0, which served Derive, Paradex and Rysk from one
  skill. Paradex and Rysk become `paradex-trade` and `rysk-finance`. This skill fires only
  when the owner names Derive.

## Where things live

This skill talks to Derive's API (`api.derive.xyz/v3`) itself. **Butler's server holds no
Derive code.** Every Derive detail (quotes, the account read, the trading key, orders,
RFQs, subaccount transfers, withdrawals) is `scripts/derive.py <command>`. The rails it
uses are generic:

| Rail | Used for |
| --- | --- |
| `request` | a card's outcome |
| `acp trade` | the deposit (to the account's own deposit address on Ethereum), and home to Base after a withdrawal |
| `acp wallet sign-message` | the wallet's Derive login (a key's registration and every withdrawal) |
| `bevo-wallet sign-typed-data` | the owner's approval card for every trade, cancel and withdrawal (`VenueAction`), the trading key's registration, and the Derive withdrawal itself |
| `bevo-wallet signer` | which wallet signs here |
| The Butler's vault (`BEVO_SIGNER`'s `getSecret` / `updateSecret` / `keygen` / `signWith` / `dropKey`) | the trading key: made, kept and signed with inside the vault, one venue credential per wallet, `derive.<wallet>` |

The skills contract says a signing skill should not need `acp`; this one declares it, as
`aster-dex`, `ondoperps-xyz` and `outcome-xyz` do, for the deposit and the login.

## The trading key

Derive accepts orders signed by a session key the wallet registers. The skill holds one
per wallet, made by `derive.py setup` (or the first trade): an `acp wallet sign-message`
login card and a `bevo-wallet sign-typed-data` card that registers the key with scopes 6,
10, 12 and 13 (order book and RFQ for options, transfers between the wallet's own
subaccounts) plus `account_info`. **It cannot withdraw**: a withdrawal is a fresh login
and a Derive action signed by the wallet itself.

The key is made inside the vault item `derive.<wallet>`, labelled `Derive trading key
(trading wallet)` or `(duty wallet)`, and never leaves it: the vault signs Derive's actions
and the key's login with it (`keygen`, `signWith`), and the skill sees only its address and
its signatures, each checked to recover to that address before it is sent. No login is kept: each account read
signs a fresh one in the vault. A setup that
replaces a key, or one stopped by a refused card, drops the other key (`dropKey`).
`scripts/session.mjs` is the only code that talks to the vault; it answers on a descriptor
`rail.py` opens, never on stdout. An image whose vault cannot sign (`VAULT_SIGNS`) is refused
as `signer_outdated`. A key file `options-trading` keeps in `~/.options-trading/` is never
read: that key sat where the model could read it, so the owner sets up a new one here.

| If this leaks | It can |
| --- | --- |
| The trading key (until it expires or is revoked) | trade options and move USDC between the wallet's own subaccounts; never withdraw |
| The copy verifier's read-only key (`copy-grant`; made in the verifier, which has no vault, and held by it alone) | read the account; never trade, move or withdraw |

A read never files a card. A wallet whose Derive account exists but whose key is not in
the vault reads as `action: setup`; one with no Derive account at all reads as
`exists: false`, keyless.

## The approval card

Every trade, cancel and withdrawal is two runs of one command. Run 1 reads the account,
works out the exact order and files a `bevo-wallet sign-typed-data` card of it:

- domain `derive.xyz`, version 1, chain 8453, `verifyingContract` `0x` + 32 zeros +
  `64657269` (`deri`: a tag naming the skill, not a contract);
- primary type `VenueAction`: `summary` (the action), up to eight rows as named string
  fields, and the binding fields `key`, `detailsHash` (keccak of the rows and the exact
  order payload) and `deadline` (25 minutes).

Run 2, once the owner's signature over exactly those fields verifies, signs the order with
the trading key and prints the fill. A watcher started by run 1 does run 2 the moment the
card is signed. In a duty, `--auto-execute` files the card from the duty's own wallet,
which signs at once.

## Duties

Templates, each a complete folder in `templates/` (`recipe.json`, `duty.py`,
`README.md`, `CHANGELOG.md`, `tests/`). A template's version is the skill's. Each takes
`DERIVE_SCRIPTS`, the skill's scripts folder, since a duty's HOME is its run directory.

- **`derive-put-delivery`:** one per sold put whose owner asked, before the open, to end
  up owning the asset; buys it with `acp trade` if assigned. Its filing sets
  `REPORTS_POSITIONS` to the put, so the portfolio sync stays silent about it.
- **`derive-order-manager`:** works one order for a better price than the book from the
  duty's own wallet (`references/order-manager.md`). Its settings are a quote's
  `worked.params`.

A duty that trades on a rule (`references/duty.md`) is built by `scripts/make_duty.py`
from `scripts/duty_program.py`, with the rule between its marks; `--preset put-income
--risk conservative|aggressive` sells a put a week, or a day or a month with `--roll daily|monthly`.

**Put income** (`references/duty.md`): a put sold every week (or day or month, as the owner chooses with `--roll`) from the duty's own AI duty
wallet, cash-settled, until an end date, a loss limit or a stop (never a count of trades). The `STRATEGIES` table in
`scripts/quote.py` holds both versions and `make_duty.py` pins its numbers into the duty:

| | Conservative | Aggressive |
| --- | --- | --- |
| Strike at least below spot | 10% | 4% |
| Delta at most | 0.10 | 0.30 |
| Yearly premium floor | 8% | 15% |
| Default loss limit | 10% of the amount set aside | 20% |

A put paying under the floor is not sold that roll. The duty reports its own puts, so
the portfolio sync sends no expiry notice for its wallet. An early close is `duty_update` with `CLOSE_INSTRUMENT`
and `CLOSE_MAX_COST`.

**Deleting a duty** closes its Derive account out through `metadata.butler.venue`
(`scripts/venue.py`, virtuals-agent `docs/skills-contract.md`):

- `precheck` reports free USDC, each option (`closable` while it has not expired), resting orders and
  what they hold back. A withdrawal Derive accepted is recorded (`scripts/transit.py`) and
  counts as `inTransitUsd` until its USDC lands on Ethereum or Derive marks it settled (then it leaves
  `inTransitUsd` but stays listed in `moves` as delivered for 30 minutes); one
  that failed or is not seen after an hour makes the wallet unreadable. A balance no larger than Derive's $1 withdrawal fee is a `held`
  row. A wallet with no Derive account is empty; one whose key is not in the vault is
  unreadable, never empty.
- `withdraw` cancels every resting order, then with `--all` closes each option at market, sold
  notes first, one at a time (IOC, reduce-only, signed by the duty's wallet), then withdraws
  the free USDC to the duty's own wallet on Ethereum with `derive.py withdraw --all` (USDC's 6
  decimals, no sub-cent dust), reported `pending` (on its way to the wallet; `precheck` counts it in
  transit until it lands). The cash leaves once, after every position is
  closed, so Derive's withdrawal fee is paid once: while any option is still open (kept, expired
  and awaiting settlement, or not yet closed), the cash is `pending` ("cash comes out once every
  position is closed") and the next pass withdraws everything in one go. An option is closed when the top of the
  book is within 10% of Derive's mark, or costs no more than $1 over it (under it, for a bought
  option) for the whole position, and never past that limit. Otherwise it is `kept` with the
  reason (`price_too_far`, `no_counterparty`, `not_closable`, `close_failed`, `unreadable`) and its
  expiry; an option left alone settles to cash at expiry, and the Butler runs the teardown again
  on each sync. `--cash` closes nothing. It runs only for the wallet the Butler pinned
  (`BEVO_SIGNER_ADDRESS`).
- Every `withdraw` answer carries `empty` and `withdrawalSent` (`SKILL_STANDARD.md` venue contract),
  and `holdUntil` when an option is kept until it settles. `empty` is true only when nothing is left at
  Derive for the wallet: no option, no resting order, no free cash, nothing `kept` but a balance under
  the $1 fee (`below_minimum`), and no deposit still on its way into Derive; cash already sent counts as
  gone. Each `withdraw` reads Derive's pending deposits (the source `precheck`'s `inTransitUsd` uses): an
  undelivered one is a `pending` row with its amount, and a failed read a `pending` row `deposit` with
  `valueUsd: null`, so either keeps `empty` false. `withdrawalSent` is the USD sent toward the wallet
  less Derive's fee (the fee Derive reports, else its $1 cap), the same figure as the cash row's
  `valueUsd`: this run's alone without a key, every run's under a key. `holdUntil` (unix seconds) is the
  latest expiry plus two hours, the time Derive takes to credit a settled option, of each option kept
  that cannot be closed now (`position_kept`, `price_too_far`, `no_counterparty`, `not_closable`); never
  with `empty: true`.
- Under `--idempotency-key <key>` (`^[A-Za-z0-9:_-]{1,96}$`; anything else is refused, exit 1) it runs
  as below for a copy's Stop: each close labelled from the key, nothing sent twice under it, and
  `withdrawalSent` over every run. Only a copy's Stop (key `copyexit:<stopId>`, or a wallet a copy-setup
  ran for) also waits for the copy's first deposit and forgets its setup once empty; any other key on a
  wallet with no Derive account is empty unless Derive lists a deposit on its way.

**Stopping a copy** runs the same `withdraw`, with `--idempotency-key` (`Stop` in `venue.py`;
`derive.py copy-exit` is an alias). What differs:

- The answer adds `ok`, `empty`, `withdrawalSent` (USD sent under the key over every run, net of
  Derive's fee) and, when a held option turns to cash on a date, `holdUntil` (unix seconds: the latest
  expiry plus two hours).
- Each close carries the label `cp-` + the first 20 hex of sha256(the key), and cancels and closes are
  signed by the trading key alone. The wallet signs the withdrawal, and a trading key only when the copy
  was stopped before it had one.
- Nothing is sent twice under the key: each step's key is kept before it is sent, and a withdrawal whose
  outcome was lost is settled from the account's balance, never repeated.
- When only options that cannot be closed now are left (`price_too_far`, `no_counterparty`,
  `not_closable`, expired, or a close that failed three runs), the free cash leaves now and the rest in a
  later run. While a close is unfinished, or filled in this run, the cash waits for the next one.
- `empty` is true once a fresh read shows no position, order or free cash over $1, and no deposit is on
  its way: none that Derive lists, none setup has sent and not seen credited, and, for a wallet with no
  Derive account, 15 minutes with nothing seen moving. Cash already sent to the wallet counts as gone.
- Called with only the key, as a copy program runs its old `exit`, it runs only in a duty
  (`BEVO_SERVICE_ID`), takes the duty's own wallet and `--all`, and answers one line with `holdUntil`
  null when there is none.

The copy commands keep their progress beside the ledger below (`copy-*.json`).

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (USDC bridged from the wallet to Derive's deposit address on Ethereum, then credited) | `derive.py deposit` as a card in chat; a duty's own run (`move_in` in `duty_program.py`: `derive.py deposit`, a bridge to its own wallet on Ethereum, then a send from there) | a few minutes (bridge, then Derive's credit) | Two legs. The bridge leg, from the wallet to the deposit address, is covered by the server's own transfer record, not by this skill: `inTransitUsd` leaves out the time between the wallet's send and Derive's `detected`. A duty's own send from its wallet on Ethereum (no `acp trade`, so no transfer record covers it) is listed as an `in` move from the send, with `wallet` (its USDC on Ethereum read before the send), until Derive lists the deposit (matched by transaction hash, else by amount and time) or for at most 30 minutes; Derive's row then carries the same id and baseline. From the moment the money is at the deposit address until Derive credits it, `public/get_pending_deposits` lists it (`detected`, `pending`, `confirmed`) and it counts in `inTransitUsd`; a `confirmed` entry is over once `public/get_onchain_action_history` shows its action `applied` (Derive keeps listing a credited deposit for a day or more, so the list alone never decides). `reverted` never arrives and `bridging` is the bridge leg, so neither counts; any other status the skill does not know makes the venue unreadable. A deposit under Derive's minimum is reported in `held`, not in transit: `below_min` (waiting for a later deposit to top it up) and `below_min_deposit: true` (kept by Derive's security module). Read before the account itself, so a credit between the two reads counts twice rather than not at all; read for a wallet with an account or a deposit sent from it in the last 2 h (renewed while Derive still lists one waiting); a failed read is unreadable, never 0 |
| Withdrawal (to the wallet on Ethereum) | `derive.py withdraw`; the teardown's `venue.py withdraw --all` (one withdrawal, after every position is closed; reported `pending`, and summed in `withdrawalSent`) | about 10 minutes (observed 9–11; Derive says up to 20) | the payout `tx_hash` from Derive's history, confirmed on Ethereum; else a matching USDC transfer from the payout address; else Derive's `Settled` status. Unproven after 1 h is unreadable, never 0 |

A withdrawal is written to the ledger **before** it is sent (`withdrawals.json` under
`$BEVO_SKILL_DATA_DIR/derive-xyz`, the one directory a chat command, a duty run and the portfolio sync
share whatever their HOME is) and removed only if Derive answers that it refused. While a record is
open, `precheck` reports its amount as `inTransitUsd`, which keeps the duty from being deleted and its
wallet from being swept before the money lands. Observed 2026-12-10: withdrawal sent 15:43:41 UTC, payout
transaction in the wallet 15:52:48 UTC; Derive's history row carried `batch_status: "Settled"` and a
`tx_hash` equal to that Ethereum transaction.

A record is over when any of these shows it, surest first:

1. the `tx_hash` Derive's withdrawal history gives for its operation, read as an Ethereum receipt that
   succeeded and pays the wallet from the payout address for the amount asked less up to the fee
   (read first when two or more withdrawals are open, otherwise only when the chain scan below finds nothing);
2. an Ethereum USDC transfer to the wallet from Derive's payout address
   (`0x2e7df4faf35a1599979c7e764444e112d936ec42`) for the amount asked less up to the fee, in a block at or
   after the block the withdrawal was recorded in (one transfer closes one record, and a used transfer is
   remembered for a week);
3. Derive's withdrawal history showing its operation `Settled`.

If neither shows it an hour after it was sent, or Derive reports a failed batch (`*Error`), or both
sources cannot be read, `precheck` says the wallet is unreadable and names it ("Derive withdrawal of $25.00
sent at 10:41 UTC not seen on Ethereum after 1 h"), so the owner sees the delete refused with that line and
nothing is swept. With no record at all, a wallet that has a Derive account is still checked against the
last 24 hours of Derive's history. Someone who has checked Derive and Etherscan clears a stuck record with
`python3 scripts/transit.py clear --address <wallet> --id <record id>`, which removes it only when it finds
the proof itself.

### Moves

`closeOut` and `venue.py precheck` list every unfinished movement once in `moves` (the `SKILL_STANDARD.md`
venue contract; the rule bevo-server applies is in its `docs/butler.md` § Money in transit).
`inTransitUsd` is the sum of the `usd` of the moves **without** `deliveredAt` (each rounded to the cent): a
Butler or server that ignores `moves` falls back to `inTransitUsd` and `landing`, and would count a landed
withdrawal twice otherwise. `landing` is sent only while that sum is above 0. The `withdraw` step's usd uses
the same undelivered amount.

| Field | Withdrawal (`dir: "out"`) | Deposit at Derive (`dir: "in"`) |
| --- | --- | --- |
| `id` | `wd:<ledger record id>` (`wd:op-<operation id>` for one found only in Derive's history), stable | `dep:<tx hash>` (`dep:action-<id>` without one), stable |
| `usd` | the amount asked | the amount Derive lists |
| `startedAt` | when the withdrawal was recorded | Derive's timestamp for the deposit |
| `maxFeeUsd` | `WITHDRAW_MAX_FEE_USD` ($1) | - |
| `txHash` | Derive's payout transaction, once its history or the chain gives it (at most 120 characters, else left out) | the deposit transaction (same limit) |
| `deliveredAt` | when it was proven landed (the payout block's time; the time of the proof for a `Settled` status) | when Derive credited it: the `updated_at` of its `applied` action in `public/get_onchain_action_history` |
| `wallet` | `{chainId: 1, token: USDC, balance, at}`: the wallet's USDC on Ethereum read just before the withdrawal was sent to Derive (`at` no later than `startedAt`), stored on its ledger record and sent unchanged on every later reading, delivered included; a withdrawal never starts without one (that read failing exits 1 before Derive is asked, and the same key tries again); only an older record lacks it and is sent without `wallet`, since a reading taken after `startedAt` is never a baseline | - |
| `tradeId` | - | the `acp trade` id that sent it, when known |

A withdrawal proven landed is not dropped at once: its record stays as delivered for 30 minutes and is
listed with `deliveredAt` and its `usd` (so bevo-server can match it against its wallet read), but no longer
counted in `inTransitUsd`, then dropped. A delivered withdrawal is not the current `withdraw` step. No move
carries `venue` (Derive pays out only to the wallet).

A deposit is listed from the moment Derive lists it pending until 30 minutes after Derive credits it. Once
its action is `applied` it carries `deliveredAt` (the action's `updated_at`), keeps its `usd`, `txHash` and
`tradeId`, is part of `freeUsd` (Derive's balance holds it) and is no longer in `inTransitUsd` or the
`withdraw` step; after 30 minutes it is dropped. This holds when Derive credited the deposit before the skill
ever saw it pending: Derive keeps listing a credited deposit for a day or more, so its `confirmed` entry and
`applied` action (with the noted send for `tradeId`) give the delivered move on the first reading that sees
it. A credited deposit whose action carries no `updated_at` is not listed.

A deposit `derive.py deposit` plans or files is noted in the same ledger with its key, amount and Derive's
deposit address (the plan's recipient, which becomes `depositTo: [{chainId: 1, address}]`). A duty's
own deposit (`move_in`, through `derive.py deposit`) is noted the same way once its send from its own
wallet on Ethereum goes, with no `tradeId`: that last leg is a plain send, not an `acp trade`. A caller that
sent a planned deposit with `acp trade` itself notes its id with
`derive.py deposit-sent --idempotency-key <key> --trade-id <id>`, and a chat deposit auto-executed by
`acp trade` notes it directly. A pending deposit gets that `tradeId` when it matches a noted send one to one,
oldest first: listed no more than 2 minutes before the send, for 90% to 100% of the amount sent. Notes are
kept for 24 h; the deposit address is kept.

## The platforms row

`scripts/portfolio.py` answers Butler's hourly sync (`portfolio/v1`): the wallet's Derive
worth, one position per option (`subaccount:instrument`) and each resting order. It
never files a card or writes the vault: no key is `NO_CREDENTIAL`, no account is
`not_used`. It replaces the `options-account` duty, whose alert on a resting order left
behind the market is gone. `icon` is `assets/icon.png`, Derive's mark on an opaque tile.

On a `done` envelope it adds a top-level `closeOut` (next to `data`, never inside it): the wallet's cash
(`freeUsd`, see "What the venue entry is worth" in `references/venue.md`), `inTransitUsd`, each position with its size, Derive's mark per unit (`fairPrice`, `fairSource: "mark"`),
`closePrice` (the best ask for a short, the best bid for a long, `null` when that side is empty),
`entryPrice`, `expiresAt` and `closable` (the same fair-close rule `withdraw --all` uses), the resting
orders, `held`, and `holdUntil`, the latest expiry among options that cannot be closed now. It lists each
movement in `moves` (see "Money in transit") and Derive's deposit address in `depositTo`. While money is in
transit it also carries `landing` (deprecated, kept one release for older servers): the wallet's USDC on
Ethereum (`chainId`, `token`, `balance`) read with it. It also carries a top-level `checkedAt`, stamped after both the money in transit and the
account were read, so the delivered moves it lists are already in its `freeUsd`. An error
envelope carries `knownAccount: true` when this butler holds a trading key or a withdrawal record for the
wallet. A wallet that never used Derive stays `not_used`, with no price read. `venue.py precheck` prints the
same numbers from the same function (`venue.close_out`), so the two never disagree.

Between hourly syncs the Butler refreshes the row itself, 8 s after a chat command or a
duty's note that runs this skill. What it cannot see happens after the command returned, and
only that is refreshed here (`bevo-platforms sync --venue derive-xyz --wallet <wallet>`, in the
background, never failing the command):

- the background run that carries out an approved card (`open`, `buy`, `close`, `cancel`,
  `withdraw`), 15 s after it is done, once Derive lists the fill. Never on a replay.
- an accepted `deposit` or `withdraw`, at once, in a chat run as well as the background run.
- one balance watcher per wallet: a deposit until Derive credits it (no longer once its card is
  turned down), a resting order until it leaves the book (at most 3 days), and once 30 minutes
  after each held option's expiry (registered by trades and by every `account` read).

Outside a Butler (no `bevo-platforms` on `PATH`) nothing is run.

## Notices

`scripts/portfolio.py` returns only the events that happen later and either need the owner to act or
settle their money. Who placed the option (the AI Wallet in chat or a duty) never decides it. Order
fills, cancels and expiries are the chat reply or the account read, never a notice.

| Event | Why it is told | Key |
| --- | --- | --- |
| An option held expires within 24 hours | The owner may want to close or roll it before it settles | `expiring:<subaccount>:<instrument>` |
| An option settled, kept or paid | Every settlement is told: it is the final result of money put in | `settled:<subaccount>:<instrument>` |

Each notice carries `placedFrom` (`{dutyId}` or `{sessionKey}`) when the run that placed the option
recorded it: `rail.py` keeps one file per wallet and instrument under
`$BEVO_SKILL_DATA_DIR/derive-xyz/placed-from/`, until four days after expiry. Without that variable
nothing is recorded and the notices carry no `placedFrom`.

## Open before release

- The Virtuals platform fee on Derive starts at 0 (`PLATFORM_FEE_RATE` in `scripts/derive.py`).

- Confirm Derive market orders (`--order market`) on staging.

- `bevo-wallet sign-typed-data` from chat and `acp wallet sign-message` must be released
  on every butler that installs this skill.
- An options ask that names no venue: this skill runs nothing and asks which venue; no skill
  takes it by default.
- **Needs a Butler server from 2026-12-07 or later**, which signs a skill's typed data with long
  `bytes` fields (Derive's `Action`: the trading key's registration and every withdrawal) and
  takes this skill's Platforms rows for derive.xyz once its venue-sync switch is on, retiring
  the rows the server and `options-trading` wrote before.
- A duty's own wallet deposits in two hands-free steps: `acp trade` to itself on Ethereum (no
  `--recipient`, which would file an owner card), then a USDC send from it to Derive's deposit
  address. Not yet checked with a live duty that the funding card is the only card.
- Ran live 2026-12-07 on a test owner's main wallet: `setup`, `account`, `quote`, `buy`,
  `close`, resting orders and `cancel`, RFQ buy and sell-back (each finished by the background
  run once the card was approved), `deposit`, `withdraw --all`, `venue.py precheck`, and the
  Platforms sync and refreshes. Not yet run live: duties on their own wallets.
- **Put income, owner-run on staging with real money (Derive is mainnet only, about $200 per
  version):** approve or decline the funding card; start Conservative (2 weeks, $20 loss
  limit) and approve funding; watch the deposit (approve a deposit card if one appears and
  report it), the key registration and the first put; wait for one Friday expiry; ask "buy it
  back now, at most $X"; say STOP and watch the withdrawal, the money home and the delete;
  optionally repeat with Aggressive; a second staging account starts the same preset to check
  the copy. At release, tag the skill and list `derive-xyz` in `butler-skills` `skills.json`.

## Safety model

- **The model never picks a number.** It passes an intent to the helper and offers only
  the fields of a quote that is `tradeable: true`. A refused quote's `reasons` are told
  as written.
- **Four checks before anything is filed** (`SKILL.md`): the owner chose it, they hold
  what they are closing, they said yes to the dollar figure, and the quote was taken
  after their last answer.
- **One idempotency key per trade**: the same key never trades twice. Exit 3 or an
  unclear answer is never re-run: read the account.
- **Full collateral by default.** A put's size is what the collateral fully covers. Part
  collateral (`--collateral-pct N`) is the owner's choice after the warning that Derive may close
  it out and that the whole Derive account it posts from is at risk; IOC or RFQ only, a put only,
  and a duty watches the margin each run and never funds itself.
- **Derive decides, the skill warns.** No order is refused on a free-USDC or collateral figure
  of ours. Where a trade or withdrawal would leave a subaccount under full cover (or posts part
  collateral), `derive.py` asks Derive's margin engine (`public/get_margin`) for the whole
  subaccount after it and attaches `margin`: the initial and maintenance margin, the share of
  USDC used, about where Derive could start closing positions, and warnings (over Derive's
  margin; under our suggested 1.5x buffer or 0.5x cushion). Margin unread: it says so and the
  order still goes. A buy-back's only bound is its ceiling. A Derive rejection is reported with
  Derive's reason (`references/venue.md` § Margin).
- **Book prices, bound checks.** Every book order is priced from the current book (a sale just
  under the best bid, a buy just over the best ask). The owner's bound is a check and a clamp
  only: a book that cannot meet it is refused before any card, saying what it pays against it.
  `--order market` (Derive's `order_type: "market"`) is the owner's choice in chat, never a duty's.

A quote sorts what stands in a trade's way three ways: venue limits (`reasons`), which
nothing waives; safeguards (`safeguards`, `waivable: true`), held until the owner's yes
and re-quoted with `--waive <ids>`; and warnings, said as written.

| Check | Warns past | Safeguard past | Side |
| --- | --- | --- | --- |
| spread (`1 - bid/mark`, `ask/mark - 1`) | 10% | 20% (`spread`) | sell, buy |
| fees / premium | 15% | 30% (`fees`), or `DERIVE_FEE_GUARD_SHARE` | sell, buy |
| premium | under $1 | - | sell |
| depth < size | yes | - | all |
| book misses the bound | - | refused before the card | all |

`DERIVE_FEE_GUARD_SHARE` is the fees safeguard as a fraction of the premium, above 0 and at most 1
(`0.9` holds a trade back only past 90%); anything else means the default 30%. Set it fleet-wide through
bevo-server's `BUTLER_EXTRA_ENV`, or for one Butler through `hosted_agents.extra_env`.

## Measurements

Derive v3 mainnet, October to November 2026. Re-measure before relying on a spread or a
depth; nothing a butler reads states these figures except the $11 minimum deposit.

- **Fees:** $0.50 + min(0.03% of index notional, 12.5% of mark value) per order. The
  Virtuals platform fee goes as Derive's `extra_fee` (`PLATFORM_FEE_RATE`, 0 for now).
- **Minimums:** ETH 0.1 contracts on a 0.01 step, BTC 0.01 on 0.00001.
- **Funding:** $11 minimum deposit (Derive keeps one arriving under $10), credited about
  2 minutes after it is mined. A withdrawal usually lands in 5-10 minutes, less a fee capped at
  $1; the `:home` trade has a $2 minimum.
- **Reference fixture:** `ETH-20261030-2300-P` (bid 26.7, mark 28.6, index 2578.7) sells
  2.17 contracts on $5,000 for $57.94 gross, $2.18 fee, $55.76 net, about 17.8% a year.
- **Margin** (`public/get_margin`, keyless, 2026-12-11, ETH at $1,456): a 0.1 ETH $1,500 put
  short needs about $30 initial and $21 maintenance margin, against $150 of full cover; the
  answers are headroom (collateral less requirement), recorded in `tests/test_quote.py`.

## Testing

```sh
python3 scripts/derive.py chain
python3 scripts/derive.py screen --collateral 5000
python3 scripts/derive.py quote --product cash_secured_put --underlying ETH --collateral 5000
python3 scripts/derive.py quote --product cash_secured_put --underlying ETH --collateral 5000 --risk conservative
python3 scripts/derive.py quote --product cash_secured_put --underlying ETH --collateral 5000 --risk aggressive
python3 scripts/derive.py quote --product cash_secured_put --underlying ETH --collateral 1500 --collateral-pct 30
python3 scripts/derive.py minimum --underlying ETH --collateral-pct 30
python3 scripts/derive.py quote --side buyback --instrument ETH-20261127-1500-P --size 1
python3 scripts/make_duty.py --help
python3 scripts/derive.py quote --side buy --product call --underlying ETH --budget 200
python3 scripts/derive.py quote --side close --instrument ETH-20261127-2600-C --size 1
python3 scripts/derive.py ticker ETH-20261127-2600-C
```

Run `account`, `portfolio.py` or `venue.py` only in a fake home (`HOME=$(mktemp -d)`):
a first read moves a legacy key into the vault.

```sh
python3 -m unittest discover -s tests
for t in templates/*/; do python3 -m unittest discover -s "$t/tests"; done
curl -sSLO https://virtual-protocol.github.io/butler-skills/tools/validate.py
python3 validate.py --standalone .
```

`SKILL.md`'s body is capped at 12,000 characters and its description at 200. A template
`README.md` is loaded into the model's context on every `recipe_show`; keep it under
4,096 bytes.

## Releasing

1. Bump `version` in `SKILL.md` and add the `CHANGELOG.md` entry. Templates take it.
2. Merge to `main` and tag `vX.Y.Z`. A published `name@version` is immutable.
3. In `butler-skills`, point `skills.json` (`derive-xyz`) at the new tag.

## Layout

```
SKILL.md                    the procedure a butler follows
references/
  account.md                the account read, subaccounts, withdrawals, a duty's wallet
  selling.md, buying.md     what to say and ask for each kind of trade
  resting.md                a resting order at the owner's price, and cancelling it
  rfq.md                    an RFQ to the market makers, when the owner asks for one
  duty.md                   a duty whose own code trades
  order-manager.md          an order worked for a better price
  helper.md                 the helper's commands, lines and fields
  venue.md                  Derive's facts, deposit and withdrawal
scripts/
  derive.py                 the one entry point: reads, setup, deposit, orders, withdraw
  quote.py, market.py       quotes and market reads (run through derive.py)
  account.py                the account read
  rail.py                   the trading key, the vault, the approval card, deposits
  verifier_key.py           the copy verifier's read-only key, outside the vault (it has none)
  session.mjs               the only code that talks to the vault: keygen, sign, the session
  portfolio.py              the hourly platforms sync, and the expiry notices it returns
                            (with BEVO_NOTICE_PREVIEW=1, a staging chat sync, a preview of every one)
  venue.py                  a duty wallet's teardown, and a copy's Stop
  transit.py                withdrawals sent from Derive and not yet arrived
  make_duty.py, duty_program.py   a duty that trades on a rule
templates/
  derive-put-delivery/      watch one sold put, buying the asset if assigned
  derive-order-manager/     work one order for a better price
```

## Secret scan

Every commit runs `.githooks/secret-scan.sh` (enable it once with `git config core.hooksPath .githooks`; needs `brew install gitleaks`), and CI runs the same check on every push and PR. It blocks credential files, provider tokens, wallet private keys for any chain and seed phrases. What it checks and how to add an exception: bevo-server `docs/secret-scan.md`.
