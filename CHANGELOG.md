# Changelog

## 0.1.0

The Derive half of `options-trading` 2.19.0 as a skill of its own, built like `aster-dex`
and `ondoperps-xyz`.

- **One entry point.** `scripts/derive.py <command>`: the reads (`chain`, `screen`,
  `minimum`, `quote`, `ticker`, `settlement`, `account`), `setup`, `deposit`, `open`,
  `buy`, `close`, `cancel`, `orders` and `withdraw`. No `--venue`.
- **The trading key is in the vault**, as `derive.<wallet>`, through `scripts/session.mjs`.
  One key per wallet; the read-only key is gone, and a read never files a card: a wallet
  with a Derive account and no key answers `action: setup`. A key in
  `~/.options-trading` is moved into the vault on first read.
- **The approval card is typed data** (`VenueAction` on domain `derive.xyz`), filed with
  `bevo-wallet sign-typed-data`; it replaces the "Butler approval" text card. The trading
  key's registration and the withdrawal are typed-data cards too.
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
- **The Platforms row is refreshed between hourly syncs** (`bevo-platforms sync --venue
  --wallet`, in the background): 15 s after an approved `open`, `buy`, `close`, `cancel` or
  `withdraw` is carried out (Derive lists a fill's position seconds after its cash), and when
  an `account` read first sees the holdings change (a deposit credited, a resting order
  filled, an option settled). Never on a replay; state ages out after 90 days.
- **`withdraw --all`**, or `--amount` to 6 decimals, exactly one of them. `--all` takes every
  unit of USDC from an account with nothing open, so no sub-cent dust is left as a row; the
  teardown (`venue.py withdraw`) and a duty's money home use it.
- **Every answer carries `ok`**; a refusal is `{ok: false, error: {code, message}}` on stdout
  as well as its line on stderr, the shape a duty's `bevo.run` reads.
- **A card the server never filed is asked anew.** `bevo-read request` answering `not_found`
  (exit 1) was read as an unreadable ledger, so a setup whose card was refused at filing
  failed the same way on every later run.
- `metadata.butler.portfolio.icon`: `assets/icon.png`, Derive's mark on an opaque tile.
- **A balance watcher** (one background run per wallet) refreshes the row when a deposit is
  credited (and stops if its card is turned down), each time a resting order fills until it
  leaves the book (at most 3 days), and 30 minutes after each held option's expiry.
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
