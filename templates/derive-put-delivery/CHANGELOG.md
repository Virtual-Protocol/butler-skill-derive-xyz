# Changelog

A template takes its skill's version (`derive-put-delivery@<derive-xyz version>`).

## derive-xyz 0.3.0

- Unchanged: it works full cover only. The skill's part collateral (`--collateral-pct`) is not
  passed to it.

## derive-xyz 0.1.0

- **Push lines that say what happened** for the heads-up and both alarms. (Its final outcome is
  `bevo.done`, whose push the runtime words.)
- **Never buys twice.** Before buying the asset on assignment it reads the duty list, and
  leaves the buy to another live duty already set to deliver the same option (an old
  `options-put-delivery`, or a second of these), saying so. An unreadable list buys nothing
  that run.
- **Plain words.** The heads-up and the outcome say "put", never "note".
- **From options-trading's `options-put-delivery@2`, Derive only.** `VENUE` and the Paradex
  path (a Paradex market's own expiry, settlement by the option's name) are gone. Reads go
  through the derive-xyz skill's `derive.py` (`account --full`, `ticker`, `settlement`) at
  `DERIVE_SCRIPTS`.
- An account Butler holds no trading key for (`action: setup`) is unread, never "not held":
  the put is not taken for bought back.
