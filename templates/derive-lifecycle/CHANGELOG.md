# Changelog

A template takes its skill's version (`derive-lifecycle@<derive-xyz version>`).

## derive-xyz 0.1.0

- **A put-income duty's wallet is left to that duty.** A Butler wallet bound to a live duty whose
  `PARAMS` set `REPORTS_OWN_OPTIONS: true` is not read here, so its puts are not told twice. A
  disabled duty's wallet, and any wallet when `/duties` cannot be read, is reported as before.
- **Push lines that say what happened.** The heads-up, the outcome and the alarm each carry
  their own lock-screen line ("ETH $2,450 put, 30 Oct settled: you pay $50.00"), where the
  push used to name only the duty.
- **Filed with the first trade's card**, not after the trade is confirmed, which happens in the
  background once the owner approves, after the chat turn has ended.
- **An account that could not be read is not "No options held".** With the main account unread
  (no trading key, Derive down) and nothing tracked from an earlier run, the status is
  "Couldn't read the account", as it already was when the helper failed outright.
- **Plain words for a sold option.** The day-before heads-up and the outcome say "put" or
  "call", never "note", and say what Derive's cash settlement does: under the strike "you pay
  the difference, about $25.00, out of your collateral", not "you may end up buying ETH".
- **From options-trading's `options-lifecycle@13`, Derive only.** Paradex and Rysk are gone,
  along with Rysk's paid-out outcome. Reads go through the derive-xyz skill's `derive.py`
  (`account --full`, `ticker`, `settlement`) in `DERIVE_SCRIPTS`, or
  `DERIVE_SCRIPTS` when given.
- **Butler wallets are found by their Derive Platforms row**, which the skill's portfolio
  sync writes, in place of the `serverKept` rows options-account wrote. The main wallet's own
  row is not read twice.
- An account Butler holds no trading key for answers `action: setup` and is unread: nothing
  changes, as with `needs_login` before.
