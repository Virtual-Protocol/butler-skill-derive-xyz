# Changelog

A template takes its skill's version (`derive-put-delivery@<derive-xyz version>`).

## derive-xyz 0.1.0

- **From options-trading's `options-put-delivery@2`, Derive only.** `VENUE` and the Paradex
  path (a Paradex market's own expiry, settlement by the option's name) are gone. Reads go
  through the derive-xyz skill's `derive.py` (`account --full`, `ticker`, `settlement`) at
  `DERIVE_SCRIPTS`.
- An account Butler holds no trading key for (`action: setup`) is unread, never "not held":
  the put is not taken for bought back.
