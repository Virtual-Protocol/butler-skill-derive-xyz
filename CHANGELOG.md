# Changelog

## 0.1.0

The first release listed in the Butler skills registry. It holds everything below, built and tested
on staging under pre-release numbers (0.2.0 to 0.3.3) that were never listed.

- Comments, docs and tests describe Butler's server and runtime generically.
- A copy duty is known by `BEVO_COPY_SKILLS`, the list the runtime gives it; `BEVO_COPY_SKILL` is no
  longer read. The check read only that older variable, so a copy's `copy-setup` told the runtime
  `bevo-copy ready` as if it were a leader. Copy trades and a copy's Stop were not affected: they
  already run as copies.

## Pre-release builds (never listed)

### 0.3.3

- **An old options duty's wallet comes home through its teardown.** An account Butler's old options
  rail opened has no trading key here, and a teardown's vault makes none. `venue.py precheck` now reads
  it with no login (Derive's public margin read: cash and options; resting orders show as one row per
  subaccount where they hold margin back), so the teardown sees it and goes on to `withdraw`. `withdraw`
  logs in with the wallet's own signature and has the wallet sign each cancel's approval, close,
  transfer and the withdrawal itself, which its tearing-down duty gives at once. Outside a duty's run it
  signs nothing and keeps the account (`refused`).
- **Under a teardown's pinned vault a key still valid is used to its end**, never renewed (renewing
  needs a new key, which that vault refuses). A copy stopped before it had a trading key now exits the
  same way, with the wallet's own signatures.
- **A free Butler wallet (its duty deleted) is closed out from a chat**: `--wallet <label>` on `setup`,
  `cancel`, `close` and `withdraw`, every card that wallet's own. A wallet bound to a duty is still
  refused: delete or stop that duty, and its teardown brings the money home. `account --wallet` reads
  an account this skill holds no key for without a login.
- No step points at the retired `acp options` any more.

### 0.3.2

- **A duty teardown answers the venue contract in full** (`SKILL_STANDARD.md`). `empty` stays false
  while a deposit is on its way into Derive: each undelivered one is a `pending` row with its amount, and
  deposits that cannot be checked a `pending` row `deposit` with `valueUsd: null`. `withdrawalSent` and
  the cash row are what reaches the wallet, less the fee Derive reports (its $1 cap when it gives none),
  as a copy's Stop already counted. `holdUntil` comes with an option kept that cannot be closed now: its
  expiry plus two hours, as for a copy's Stop.
- **Any `--idempotency-key` gets the keyed exit, not only a copy's Stop.** Only a copy's Stop (key
  `copyexit:<stopId>`, or a wallet a copy-setup ran for) waits for the copy's first deposit and forgets
  its setup once empty; under any other key a wallet with no Derive account is empty unless Derive lists
  a deposit on its way, and its own USDC is not read as one.
- **A deposit's card says where the money goes** on a Butler that sets `BUTLER_TRADE_PURPOSE=1`: the
  trade to Derive's deposit address carries `--purpose deposit --venue Derive` (the name from `SKILL.md`'s
  `portfolio.name`), so the card reads "Deposit … to Derive". A duty's bridge to its own wallet is a move
  and carries neither flag. An older Butler gets the plain command.

### 0.3.1

Copy trading, behind the platform's switch: nothing here runs until the platform turns copying on.

- **Copy trading** (`metadata.butler.copy`, `references/duty.md` § Copy trading): another owner's copy
  duty can follow a duty that trades options here. Minimum $11, Derive's own minimum deposit.
  - `copy-setup` funds the copy and sets up its trading key, resumable under its key; `--usd N` moves at
    most $N in all. It is ready once $10 shows on Derive and nothing more can be deposited.
  - `copy` sizes one copied action on the copy's whole cash and places it once, labelled with the
    action's key and signed by the trading key alone. Opens are held to 5% off the leader and to the
    teardown's fair-close edge (10% off the mark, or $1 for the whole order if that is more), closes to
    that edge.
  - `copy-watch` reads, for the platform's verifier, what a wallet holds and did: equity, positions,
    deposits and withdrawals (`withdrawnUsd` net of Derive's fee), and each fill with its mark, fee and
    price verdict. `copy-grant` makes the read-only key it reads with. That key never sees Butler's
    vault, which the verifier has none of; `scripts/verifier_key.py` signs with it there and nowhere else.
  - A filled trade in a leader's duty rings the doorbell, and the duty is said ready once it can trade.
- **One exit for a copy's Stop.** `venue.py withdraw` takes `--idempotency-key`: the same steps and
  fair-close rule, each close labelled with the key, nothing sent twice under it, and the answer adds
  `ok`, `empty`, `withdrawalSent` and `holdUntil`. A copy's free cash does not wait behind an option that
  cannot be closed now; while a close is only unfinished it does, so the usual exit pays one fee. A
  deposit Derive still lists, or one setup sent, is never read as empty. `copy-exit` runs the same code.
  Without the option a teardown is unchanged.
- **A duty's own wallet deposits in two hands-free steps:** a bridge of its USDC to itself on Ethereum,
  then, run again under the same key once it has landed, a send to Derive's deposit address. A trade
  with a recipient files a card for the owner, which a duty cannot wait on. `derive.py home` sends the
  money back. In chat a deposit is one card, as before.
- **A duty's code names no wallet.** derive.py finds the one bound to the duty (or filed under its
  `WALLET_LABEL`); a duty with none may only read.
- **Requests go through `HTTPS_PROXY` / `HTTP_PROXY`** when set.
- **A copied order nobody took goes again.** An open every 10 s for up to a minute, never past its expiry,
  at the same price limit. A close four times, its limit widening from 10% off Derive's mark to 25%, and to
  40% when the platform sends it again later (`retry` on the action). One that may have traded is never
  sent twice. A skipped answer adds `detail`, what Derive or the skill said.
- **A copy's setup follows its deposit in one run**, from the bridge until Derive shows the cash, for up to
  240 s. A duty's own deposit goes on through its bridge the same way, for up to 90 s.
- **A duty low on cash can close what it holds.** The free cash its next trade needs was asked of a close too.
- An early buy-back is reported like any other fill, so copies of the duty follow it at once.
- **A duty's own deposit counts as on its way from the send.** Its last leg is a plain send from its
  wallet on Ethereum, not an `acp trade`, so `moves` lists it as an `in` move from the send with
  `wallet` (its USDC on Ethereum read before the send) until Derive lists the deposit, or for at most
  30 minutes. A copy's setup deposits the same way.
- **A credited deposit no longer holds a copy's Stop.** Derive's credited deposit stays listed,
  delivered, for 30 minutes (0.3.0); the Stop and setup now wait only for one still on its way.
- **The teardown's answer says `empty` and `withdrawalSent`** without a key too (this run's send), as
  the venue contract asks.
- **Part-collateral duties are copied at their share.** A leader's sold put posted on part collateral
  was reported as spending its full strike x size, more than its cash, so the server dropped the
  signal. Now the open carries `instrument.collateralPct`, the share its subaccount posts after it
  (its USDC over its sold puts' full cover, from Derive's own figures), `spendUsd` is that share of
  the put's strike x size, and `venueCashBeforeUsd` all the USDC there. The copy sells the size whose
  own reading comes to the action's fraction (the server holds its fill to that), capped so it is
  never posted thinner than the leader; a copy that holds less than the leader did sells at full
  cover. Derive's margin refusal is skipped `margin`.
- **A position Derive liquidated is a forced close.** A liquidation shows in no trade history: the
  position just changes. When positions moved unexplained, or an option was transferred, `copy-watch`
  reads `public/get_liquidation_history` and reports each bid's change to a position as a close with
  `forced: true` and `route: "liquidation"`. With nothing to explain the move, nothing is made up.
- **A duty's close-out check reads Derive's record again.** `account --liquidations-since` called
  `private/get_liquidation_history`, which Derive does not serve (HTTP 404, checked live 2026-12-15),
  so a part-collateral duty never read the record: every put that went before expiry read as
  "record unread", with no new put after. It now reads `public/get_liquidation_history` (no key).
- **`copy-watch`'s account adds up at any share of collateral.** A sold put is worth 0 and its
  buy-back comes out of the free USDC, as the close-out view counts it; a part-collateral account
  read high by the unposted cover before.
- **A duty built here is accepted as built.** Its program called the SDK's `ready` and `copy_report`
  through `getattr(bevo, ...)`, which the Butler's duty lint refuses, so the Butler patched the
  installed skill to file the duty, and the Platforms sync then stopped reading Derive (the skill no
  longer matched its release). Both are now called by name; an older SDK without them logs and
  carries on as before.

### 0.3.0

- **The Platforms portfolio carries display lines.** `data.summary` is `cash`, `maintenance_margin`, `margin_used` (percentage points) and `available` (cash less maintenance margin, never below 0), all shown on the card and null when Derive sent no margin figure; with the positions they add up to `valueUsd`. Each position has `lines`: a sold option `buyback_now`, `premium_received`, `expires` (ISO 8601); a bought one `paid`, `expires`. No collateral line. `details` stays for one release.
- **The venue entry no longer carries an `account` block** (it was added and withdrawn within this release): `close_out` and `precheck` money figures are unchanged, and `scripts/account.py` keeps its margin fields.
- **A venue entry no longer counts the same USDC twice.** The server adds `freeUsd` + each position's `valueUsd` + each order's `reservedUsd`; a sold put's `valueUsd` was its share of the USDC collateral pool while `freeUsd` also came out of that pool (staging: free $69.46 + puts $51.59 and $49.07 read $170 for a $101.8 deposit). Now a bought option is worth its mark x size and a sold option 0, its buy-back cost comes out of `freeUsd` (USDC less buy-backs less order reserves, never below 0, an `underwater` `held` row when the buy-backs exceed the USDC). A sold option's title is just `Sold 0.1 ETH-...-P`; its buy-back is the row's `closePrice` x negative `size`. The entry sums to Derive's subaccount value. `withdraw --all` and the withdraw step take the raw USDC left after the buy-backs, not the margin headroom.
- **Derive decides; the skill only warns.** No order or withdrawal is refused any more on a free-USDC or collateral figure of ours: the open's "only $X is free" check, the buy's and funding's "others have only $X free to move", the withdrawal's "free to withdraw" check, the 1.5x `MARGIN_BUFFER` floor and the 0.5x cushion are gone as stops (staging: a 40% put's buy-back, cost about $1.82, was refused as "$0.00 needed, -$58.43 free" because the put was counted at full cover). Where a trade or withdrawal would leave its subaccount under full cover, or posts part collateral, `derive.py` asks `public/get_margin` for the whole subaccount after it and answers `margin` (run 1, run 2 and the outcome): `initial_margin_usd`, `maintenance_margin_usd`, `usdc`, `usage_pct`, `closes_below_usd` (about where Derive could start closing positions), `warnings` (over Derive's margin; under our suggested 1.5x buffer or 0.5x cushion) and `text`. Margin unread: `{unknown: true, text}` and the order still goes. A buy-back's only bound is its `--max-cost`; nothing is moved for it. Funding moves what the other accounts hold free and lets Derive decide. The quote's margin floor and unread margin are `warnings`, no longer `reasons`. Fully covered trades file and answer exactly as before.
- **Free USDC under full cover is Derive's.** Where a subaccount's USDC is short of its puts' strike x size, `free_usd` / `freeForNewPutsUsd` is Derive's own initial-margin headroom from `private/get_subaccount`, never a negative figure of ours; unread, the old figure stays and only sizes what funding moves.
- **The position card shows what is posted.** A sold put in a subaccount under full cover reads "Collateral posted $P (N% of $X)": the subaccount's USDC (less resting orders) shared across its puts by strike x size, never more than it holds. Fully covered puts still read "Full collateral needed".
- A position's details no longer show the Derive subaccount id; it is the same for every position of a wallet and meant nothing to an owner.
- **A put may be posted on part collateral, the owner's choice after a warning.** `--collateral-pct N` (1 to 100; 100, full cover, when left out) on `quote`, `minimum`, `open`, `account` and `make_duty.py`; a duty carries it as `COLLATERAL_PCT`, which put income always writes (100 unless named) so the money review sees it. Posted USDC is strike x size x N/100. Our suggested floor is Derive's own initial margin x 1.5 (`MARGIN_BUFFER`) from `public/get_margin`, a warning only. The quote adds `collateral.pct`, `collateral.full_usd`, a `margin` block (`initial_usd`, `maintenance_usd`, `min_collateral_usd`, `min_collateral_pct`, `buffer`, `wipeout_price`), `apr_on_collateral_pct` and `bad_case.over_collateral_usd`, and drops `worked`. Put income at a share is `custom`.
- **`open` reads the whole subaccount against Derive's margin**, before the card and again before the order, as a warning (above). IOC or RFQ only, puts only. The card's Collateral row reads "posted, N% of $X; Derive may close it out", and in chat run 1 answers `disclosure`: the whole Derive account is at risk, not just the posted share.
- **A duty watches its margin.** While a part-collateral put is open it reads `account --collateral-pct` each run: under Derive's margin it says once per episode to top up (a card from the AI Wallet) or buy back (`margin_low`); a close-out by Derive is said once, booked (never settled later) and the duty finishes and sends what is left home (`closed_out`); margin unread, one note and no new put. A close-out is concluded only from Derive's own evidence: the account's `is_under_liquidation`, or Derive's liquidation history (`account --liquidations-since`, `private/get_liquidation_history`) naming the put. A put gone any other way (staging: the owner bought a duty's 40% put back from chat, and the duty ended on a false close-out and sent $95.67 home) is said once as bought back outside the duty, booked as closed, and the duty keeps running; Derive's record unread, one note, no new put, asked again next run, never a finish. It never funds itself. Old duties, at 100, read and do exactly as before.
- **Part collateral counts what is really there.** The close-out view splits a subaccount's USDC across its sold puts, each capped at its full cover; a settled put's "free again" figure is capped by the cash held. Full cover reads as before.
- **A withdrawal never starts without its baseline.** When the wallet's USDC on Ethereum cannot be read before a withdrawal (or `withdraw --all`), it exits 1 before Derive is asked; the same key tries again. The in-transit move always carries its `wallet` baseline, so the server never counts landed money twice.
- **A withdrawal's wallet baseline is read before the money moves.** `withdraw` reads the wallet's USDC on Ethereum before it sends the withdrawal to Derive and stores that reading on the record as the move's `wallet` baseline, with `at` no later than `startedAt`. A reading taken later (the one a close-out makes while the money is in transit) is only a fallback and is never stored or sent as a baseline when it is later than `startedAt`: the move is then sent without `wallet`. When the first read fails, no baseline is stored.
- **A deposit or withdrawal refreshes Platforms at once, in chat too.** After a `deposit` or `withdraw` is accepted, the row is refreshed with no delay, in a chat run as well as in the background run that finishes a card. Other commands keep the 15 s delayed refresh in the background run.
- **The portfolio read says when it was checked.** The `done` envelope carries `checkedAt`, stamped after the money in transit and the account were both read. Moves read as delivered were read before the account, so they are already in `freeUsd`; a move that lands between the two reads still shows as in transit.
- **Every movement is listed once, in `moves`.** `closeOut` and `venue.py precheck` carry `moves`, one entry per unfinished movement with a stable `id`: a withdrawal is `dir: "out"` with `usd`, `startedAt`, `maxFeeUsd` ($1), `txHash` once known and `wallet` (the first reading of the wallet's USDC on Ethereum taken after the withdrawal's state was checked, stored on its record and sent unchanged afterwards, delivered included; left out alone while no reading has succeeded); a deposit Derive lists as pending is `dir: "in"` with `usd`, `startedAt`, `txHash` and `tradeId` when it was sent with `acp trade`. A withdrawal proven landed, and a deposit Derive credited (even one it credited before the skill saw it pending), is kept listed with `deliveredAt` (the payout block's time; the credit's applied-action time) and its `usd` for 30 minutes, then dropped. `inTransitUsd` is the sum of `moves.usd` without `deliveredAt`, and `landing` is sent only while that is above 0, so an older server that ignores `moves` never counts landed money twice; the `withdraw` step's usd matches it. `depositTo` names Derive's deposit address from the deposit plan. A duty's own deposit notes its `acp trade` id with the new `derive.py deposit-sent`. `landing` is still sent, deprecated.
- **Money that landed is not counted twice.** While money is in transit, `closeOut` and `venue.py precheck` carry `landing`, the wallet's USDC on Ethereum read with it. Butler counts only the part of `inTransitUsd` the wallet's live balance has not yet grown by, so a withdrawal that landed between two readings no longer shows in both the wallet and in transit. A failed balance read leaves `landing` out.

### 0.2.1

Fixes from the staging QA round of 14 Dec 2026 (0.2.0).

- **A withdrawal is never sent twice.** On staging, a $5 withdrawal went out twice. The first card's background run had sent it, but Derive's balance had not moved yet, so the chat filed a second withdrawal under a new key. Now `withdraw` refuses a new withdrawal while another from the same wallet still waits for its cards, or is still on its way. A withdrawal Derive accepted is recorded with its operation id, and counts as on its way until Derive's withdrawal history says it settled or its USDC lands on Ethereum, never by Derive's balance or a timer. If neither can be read, it still counts. The refusal names the earlier key, or the amount, time and Derive operation. A second withdrawal goes through only with `--another`, when the owner asks for it after hearing this. `account` lists money that left Derive and has not landed yet in `withdrawalsOnTheWay`, with a line to say.
- **An approved card is carried out after a restart.** A card's background run is now kept as owed until it ends. The next `derive.py` command restarts a run that died, for example when the Butler was redeployed while the owner signed. On staging, a signed withdrawal sat for 35 minutes after a redeploy. The restarted run reports to the chat that filed the card.
- **The approval message is answered by running the same command again.** When the app says a Derive card was approved, the Butler now runs the same command with the same key, once. That command finishes the action or says how it ended. The Butler no longer improvises with `bevo-read`, `ps` or a new key (SKILL.md step 8).
- **The terms come before a withdrawal's cards.** `withdraw --preview` files nothing and returns `say_first`: the money lands on Ethereum, usually in 5-10 minutes, and Derive keeps a fee of about $1. In a chat, `withdraw` refuses to file until the preview has run for the same key and amount. Duties are unchanged. Every arrival time now reads "usually 5-10 minutes", measured on Ethereum for three staging withdrawals (5-7 minutes each).
- **A deposit sets up the trading key itself.** For an account Derive already holds but this Butler has no key for, `deposit` used to refuse. Now it files the key's two one-time cards, and its background run files the deposit card once both are signed, as a first trade does. The deposit refusal under $11 now names Derive's $11 minimum and says to offer $11.
- **Cards follow an app language switch within a minute.** The owner's language was kept for a day with their wallet, so a card filed after switching to Korean came out in English. The language is now read again after 60 seconds.
- **Which venue, when the owner names none.** The skill no longer asks "which venue?" on its own. With no venue named, it goes ahead on Derive (saying so) when no other installed skill trades options, and asks once, naming only the installed venues, when another does. A venue the owner named is always used.
- **No other venues in a Derive offer.** The quote's `others_line` ("Paradex and Rysk sell puts too…") is removed. A sale's offer now ends on the ownership question, with no list of choices after it.
- **Figures a reply used to work out itself now come from the quote.** A sold put's quote carries `below_strike`: what the owner pays if the price ends about 7% under the strike. On staging, a reply said $29 where the real figure was about $4. `quote --limit-share 0.5` works out "half of what it costs now" on Derive's tick and says whether Derive's price band takes it. On staging, a reply set $54.20 for half of $54.40. `quote --size min` is Derive's smallest size, for "the smallest call", where a reply had quoted 2.52 ETH from the budget.
- **The expiry notice reads "in about 1 hour" or "in under an hour"**, never "in about 1 hours".

### 0.2.0

- **The close-out says what is left to do.** `closeOut` and `venue.py precheck` carry `steps`, in the order `withdraw --all` runs them: `cancel_orders` (count), `close_positions` (count; a kept option gives `price_too_far` or `no_counterparty` and `holdUntil`), `withdraw` (USD; `current` with `since` while a withdrawal is on its way). They are worked out from the current reading, so the two always agree, and a venue with nothing to do reports every step `skipped`.

- **A deposit Derive has not credited counts as in transit.** Money already at the account's deposit address is read from Derive's pending deposits, checked against its applied actions, and counted in `inTransitUsd` until Derive credits it; a failed read is unreadable, never 0. A deposit status the skill does not know is unreadable, and money in transit is read before the account, so a credit in between can only count twice. A deposit under Derive's minimum is shown in `held`. A wallet with no account yet but a deposit sent in the last 2 h is no longer `not_used`. The bridge leg before the deposit address is Butler's to hold.

- **A duty's own deposit refreshes Platforms.** `deposit --plan` now starts the same balance watch as a filed deposit, so the duty's own `acp trade` refreshes the row once Derive credits it; a trade that is refused ends the watch.

- **The portfolio read carries the close-out view.** A `done` envelope adds a top-level `closeOut` (free cash, in transit, each position with its mark, the closing side of the book, entry price, expiry and whether the fair-close rule can close it now, resting orders, `held`, `holdUntil`), and an error envelope adds `knownAccount: true` when this butler holds a trading key or a withdrawal record for the wallet. `venue.py precheck` is now a thin wrapper over the same function (`venue.close_out`), so the two always agree. A wallet that never used Derive stays `not_used` and reads no price.

- **The fees safeguard is back at 30% and can be tuned.** The temporary 90% L4 setting is reverted. `DERIVE_FEE_GUARD_SHARE` (a fraction above 0 and at most 1; anything else means 30%) overrides it, fleet-wide through the Butler's environment or per Butler.

- **Money leaving Derive counts as in transit.** A withdrawal is recorded when Derive accepts it and stays in `inTransitUsd` until its USDC lands on Ethereum or Derive marks it settled, so a duty can't be deleted while its money is on the way. The surest proof is checked first: the payout `tx_hash` from Derive's history, confirmed as a successful Ethereum transfer to the wallet; with two withdrawals open it is read before the amount match, so two of the same size are never confused.

- **A duty's close-out closes options at a fair price.** `venue.py withdraw --all` buys back or sells each option at market when the book is within 10% of Derive's mark or no more than $1 off it for the whole position, never past that limit; otherwise it keeps it, says why, and retries on the next pass. The cash leaves once, after every position is closed, so Derive's withdrawal fee is paid once; while any option is kept, the cash waits for the next pass. `--cash` still closes nothing.

- **The Platforms read rides out Derive's rate limit.** On staging the hourly sync failed most hours with
  `RATE_LIMITED`, so the app showed no Derive row. A read now waits as often as Derive asks (up to 20 s in
  all, inside the sync's 30 s), and only then reports `RATE_LIMITED`. It makes fewer calls: the subaccount
  list is read once, under the wallet's trading key when it has one (Derive's per-wallet limit, not the
  per-IP one staging Butlers share), and the risk universes, which the row never shows, are not read.

- **Orders are priced from the book, and the owner's bound is only a check.** A sale used to be priced
  backwards from the least the owner would take (on staging, a floor of $0.20 became a limit of 7.5 while
  the best bid was 2.7, so nothing could fill). Now a sale goes just under the best bid and a buy just over
  the best ask; a bound the book cannot meet is refused before any card, saying what the book pays. New
  `--order market` (Derive's market order, the owner's choice in chat, refused in a duty); quotes carry a
  `market` block. A close whose fees take the whole bid is now a `fees` safeguard, not a refusal, and the
  suggested floors are set at Derive's fee ceiling.

- **The login header is no longer kept in the vault:** each account read signs a fresh one in the vault.

- **The skill never holds a key.** The trading key is made inside Butler's vault
  (`keygen`) and the vault signs with it (`signWith`): Derive's actions, and the key's login. The
  skill keeps only its address and checks every signature recovers to it. The session in
  `derive.<wallet>` no longer carries `key` or `pending.key`. A renewed key, or one a refused setup
  left, is dropped from the vault (`dropKey`). An image whose vault cannot sign is refused as
  `signer_outdated`, and must be redeployed. A key file in `~/.options-trading` is never
  imported; it stays for the options-trading skill that owns it.

- **Signatures follow the server's rule: chat asks, duties sign.** A signature started from chat is
  always a card; a duty's own code signs without asking. Setup in chat is two cards again (the
  login, then the trading key). Card titles now come from each signature's purpose, reworded as a
  short sentence of what is signed.

### 0.1.0

The Derive half of `options-trading` 2.19.0 as a skill of its own, built like `aster-dex`
and `ondoperps-xyz`.

- **Expiry notices come from the portfolio sync; the `derive-lifecycle` template is removed.**
  `scripts/portfolio.py` returns `notices` (a heads-up within a day of an option's expiry and
  the outcome from Derive's `private/get_option_settlement_history`, each once, in en, ko and zh)
  and `awakeUntil`, seven hours past the latest expiry held. The wording moved from the old template. A duty's
  `REPORTS_OWN_POSITIONS` (renamed from `REPORTS_OWN_OPTIONS`) or `REPORTS_POSITIONS` (new, on
  `derive-put-delivery`, replacing its `EXCEPT` in `derive-lifecycle`) silences them. SKILL.md
  step 7 is gone and the steps after it are renumbered.
- **Notices record where they were placed from.** `rail.py` keeps `placedFrom` per wallet and
  instrument when an order is accepted; the portfolio notices carry it.
- **`pct_otm` is positive out of the money** for puts and calls, with a `moneyness` field.
- **A staging notice preview.** With `BEVO_NOTICE_PREVIEW=1` in its environment (set by the
  Butler only on a staging chat-asked sync) `scripts/portfolio.py` returns a notice for every
  unexpired option held, and every key prefixed `preview:`.
  Without it nothing changes.
- **The put-income roll is the owner's to name**: `--roll daily|weekly|monthly` on `quote`,
  `minimum` and `make_duty.py` (`ROLL_PERIODS` in `quote.py`: nearest to 1, 9 or 28 days out, at
  least 12, 24 or 24 hours away), weekly when unnamed, never `custom`. A duty carries `ROLL` and
  `ROLLS` (the rolls to `--end-at`, wording only), replacing `WEEKS`; its status line is
  `{count} · {put} · {pnl}`. Weekly duties read exactly as before.
- **One entry point.** `scripts/derive.py <command>`: the reads (`chain`, `screen`,
  `minimum`, `quote`, `ticker`, `settlement`, `account`), `setup`, `deposit`, `open`,
  `buy`, `close`, `cancel`, `orders` and `withdraw`. No `--venue`.
- **The trading key is in the vault**, as `derive.<wallet>`, through `scripts/session.mjs`.
  It lasts a year and is renewed in its last 30 days.
  One key per wallet; the read-only key is gone, and a read never files a card: a wallet
  with a Derive account and no key answers `action: setup`. A key in
  `~/.options-trading` is moved into the vault on first read.
- **The approval card is typed data** (`VenueAction` on domain `derive.xyz`), filed with
  `bevo-wallet sign-typed-data`; it replaces the "Butler approval" text card. The trading
  key's registration and the withdrawal are typed-data cards too. The key's card reads
  Action, Permitted, Not permitted, Key and Valid until ("8 Dec 2027 (365 days)"); the
  withdrawal's reads Action, Amount, To (the full recipient address), Network, Fee and, when
  USDC is gathered, Gathers first. Every value starts with a capital and fits Butler's
  row limits.
- **`scripts/portfolio.py`** answers the hourly platforms sync, replacing the
  `options-account` duty.
- **`scripts/venue.py`** closes a duty wallet out on delete: cancels resting orders and
  withdraws free USDC. It never sells an option at the market.
- **Templates** `derive-lifecycle`, `derive-put-delivery` and `derive-order-manager`
  (from `options-lifecycle@12`, `options-put-delivery@2` and `options-order-manager@3`),
  Derive only, each taking `DERIVE_SCRIPTS`. A quote's `worked.params` carries it.
- `SKILL.md` fires only when Derive is named.
- **Put income**, a weekly put sold from a duty's own AI duty wallet in a Conservative or an
  Aggressive version: `make_duty.py --preset put-income --risk ...` pins the numbers of the
  `STRATEGIES` table in `quote.py` (`quote --risk` quotes by it and adds a `strategy` block);
  the duty tells the owner of each put itself, holds a put whose premium is under the version's
  floor, closes a put early on `CLOSE_INSTRUMENT` and `CLOSE_MAX_COST`, and stops at a loss
  limit. It replaces `--preset auto-roll`. `derive-lifecycle` skips its wallet.
  The owner may name their own limits in place of the version's (`--min-below-pct`,
  `--max-delta`, `--min-apr-pct` on `quote`, `minimum` and `make_duty.py`), each refused outside
  `OWN_LIMITS`; such a duty is pinned with `RISK` `custom`.
- **The Platforms row is refreshed for what the Butler cannot see.** The Butler syncs 8 s
  after a chat command or a duty note that runs this skill; the skill adds the background run
  that carries out an approved card (15 s after, once Derive lists the fill) and a balance
  watcher per wallet for a deposit crediting, a resting order filling and an option settling.
- **A deposit moves all of the wallet's cash, to the cent.** No $0.50 is kept back for
  gathering (it costs a few cents, which the bot takes out of the amount), and a duty no
  longer rounds down to whole dollars. A wallet holding exactly the amount deposits it.
- **`withdraw --all`**, or `--amount` to 6 decimals, exactly one of them. `--all` takes every
  unit of USDC from an account with nothing open, so no sub-cent dust is left as a row; the
  teardown (`venue.py withdraw`) and a duty's money home use it.
- **Every answer carries `ok`**; a refusal is `{ok: false, error: {code, message}}` on stdout
  as well as its line on stderr, the shape a duty's `bevo.run` reads.
- **A card the server never filed is asked anew.** `bevo-read request` answering `not_found`
  (exit 1) was read as an unreadable ledger, so a setup whose card was refused at filing
  failed the same way on every later run.
- `metadata.butler.portfolio.icon`: `assets/icon.png`, Derive's mark on an opaque tile.
- **A key's approval remembers how it ended.** A refused, rejected, lapsed or unfilled action is
  kept, not forgotten, so running the same command again says what happened and files no
  second card (the benchmark's "did it go through?" filed one). A new attempt is a new key.
- **RFQ:** a maker quote dearer than the order book (Derive's taker protection, code 11110) is
  said as such, with both prices, not as "no maker quoted".
- **`markets` and `screen` read Derive concurrently**: 7.9 s to 1.5 s, and 18.7 s to 2.7 s.
- **Deposit:** when `bevo-read assets` reads $0 cash because the token registry lookup failed,
  the wallet's own USDC/USDT rows (known contracts only) are counted instead.
- **One disclosure and one yes per order, as the other venue skills do.** The three-question
  first-time check is gone (nothing recorded whether an owner had traded before, so it was
  asked unevenly): its facts are statements in every offer, and the one question is the
  ownership question (selling) or the yes to the dollar figure (buying). A yes that does not
  pick the order book or RFQ files on the book.
- An options ask that names no venue runs nothing from this skill and asks which venue.
- **Nothing strands money from the old options-trading skill.** In a chat, `--wallet` is now
  refused for everything but reads: every chat card is the main wallet's, so a deposit there
  would have put the main wallet's money in an account this skill cannot take it out of. An
  old options duty's wallet is emptied through Butler's options rail (`references/account.md`).
  Old read-only options duties are deleted without asking; money-moving ones are asked about,
  and never doubled by a new duty on the same instrument (`references/duty.md`).
- **Cards and notes in the owner's language** (en, ko, zh, from `bevo-read me`): every card's
  summary, rows, reading and purpose, the trading key's and the withdrawal's cards, and the
  background run's outcome notes. Signed field names stay English. Checked live: a Korean and
  a Chinese card were filed and shown whole.
- **Three ways to fill a Derive buy, as options-trading 2.18.4 offered them:** order book,
  RFQ or the order manager, with `worked.saves_up_to_usd`, `recommended` (a buy of $1,000 or
  more with the ask 5% or more over Derive's fair price, and a main wallet that can fund it)
  and `route_question`, which says where a plain yes goes. `quote --side buy --max-cost` takes
  the owner's own ceiling, which also bounds the order manager.
- **Steady income pitches auto-roll first**, as options-trading did.
- **Listings print one row per line** (`markets` 229 lines to 20, `chain` 730 to 54, `screen`
  18 quotes on 18 lines): layout only, every row keeps every field.
- **A trade turn reads one reference.** Each quote's line now sits in `selling.md` or
  `buying.md`, so `helper.md` is read for a listing, a safeguard or a field, not before every
  quote.
- **`derive-lifecycle` is filed with the first trade's card**, in that turn, when no live one
  watches the account, so the heads-up and the outcome reach an owner who never asked for them.
- **Every duty notice is in the language of the chat that filed it, from the skill's own
  reviewed words.** Each template's `duty.py` carries its notes in en, ko and zh and takes a
  `LANGUAGE` setting (the chat's; unset, the owner's app language); `recipe.json` has no `notes`,
  so filing stores no wording and the Butler translates nothing. Values (the option's Derive
  name, prices, sizes, the owner's labels) are never translated. Results are signed (`+$16.00`,
  `-$29.50`), and a part whose value is unknown is left out, not guessed. The tests check every
  language for the same notes and values, and every push against the lock screen.
- **Every notice that is not a duty's last has a lock-screen line** that says what happened (`ETH-20261030-2450-P
  settled: you pay $50.00 · -$29.50 overall`), not the duty's name and "has an update".
