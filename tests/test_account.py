"""`scripts/account.py`: the Derive account read straight from Derive, under the vault's key, offline."""
import contextlib
import io
import json
import pathlib
import sys
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import account  # noqa: E402
import derive  # noqa: E402
import fake_vault  # noqa: E402
import rail as venue  # noqa: E402

WALLET = "0xb44319fAf78219000Fe37395FC22f182feEB2108"
L1_USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
#: 2026-11-25 00:00 UTC: an expiry at 08:00 on 27 Nov is 56 hours away ("in 2 days").
NOW_SEC = 1795564800
NOW_MS = NOW_SEC * 1000
DAY = 86400


def universes():
    usdc = {"name": "USDC", "address": "0x57B03E14d409ADC7fAb6CFc44b5886CAD2D5f02b",
            "erc20": {"underlying_erc20": L1_USDC, "decimals": 6}}
    return [{"risk_universe_id": 1, "name": "PRIME", "managers": [{"manager_id": 1, "margin_type": "SM", "collaterals": [usdc]}]},
            {"risk_universe_id": 3, "name": "ALT", "managers": [{"manager_id": 3, "margin_type": "SM", "collaterals": [usdc]}]}]


def prime():
    return {"subaccount_id": 10, "manager_id": 1, "risk_universe_id": 1, "subaccount_value": "512.5",
            "collaterals": [{"asset_name": "USDC", "amount": "500.25"}, {"asset_name": "ETH", "amount": "0.5"}],
            "positions": [
                {"instrument_name": "ETH-20261127-2650-C", "amount": "0.3", "average_price": "6.010561821776",
                 "mark_price": "1.4110832e-05"},
                {"instrument_name": "ETH-20261211-1600-P", "amount": "-0.1", "average_price": "42.6802156343",
                 "mark_price": "60.565075076822"},
                {"instrument_name": "ETH-20261211-3000-C", "amount": "-0.2", "average_price": "10", "mark_price": "8"},
                {"instrument_name": "ETH-PERP", "amount": "1", "average_price": "3000", "mark_price": "3100"}],
            "open_orders": [
                {"order_id": "o-1", "instrument_name": "ETH-20261211-1500-P", "direction": "sell", "amount": "0.1",
                 "filled_amount": "0", "limit_price": "20", "order_status": "open", "reduce_only": False},
                {"order_id": "o-2", "instrument_name": "ETH-20261211-2000-C", "direction": "buy", "amount": "0.5",
                 "filled_amount": "0.2", "limit_price": "12.5", "order_status": "open", "reduce_only": False},
                {"order_id": "o-3", "instrument_name": "ETH-20261211-2000-C", "direction": "buy", "amount": "1",
                 "filled_amount": "1", "limit_price": "12.5", "order_status": "filled"}]}


def alt():
    return {"subaccount_id": 11, "manager_id": 3, "risk_universe_id": 3, "subaccount_value": "26.78",
            "collaterals": [{"asset_name": "USDC", "amount": "20.559"}],
            "positions": [{"instrument_name": "SOL-20261127-70-P", "amount": "2.8", "average_price": "2.600425532898",
                           "mark_price": "2.220574144258"}]}


class World:
    """What Derive and Ethereum answer, recording every call."""

    def __init__(self):
        self.subaccounts = {10: prime(), 11: alt(), 12: {"subaccount_id": 12, "manager_id": 0}}
        self.derive_ids = [10, 11, 12]
        self.l1_usdc = 12_345_678
        self.fail = set()
        self.calls = []

    def http(self, url, body=None, headers=None, not_found=None):
        self.calls.append((url, body, headers))
        host = urllib.parse.urlsplit(url).netloc
        if host in self.fail or any(f in url for f in self.fail):
            raise venue.Unreadable("%s answered HTTP 503: down" % host)
        if "derive.xyz" in url:
            method = url.split("/v3/")[1]
            if method == "public/get_risk_universes":
                return {"result": universes()}
            if method == "public/get_subaccounts":
                return {"result": {"wallet": body["wallet"], "subaccount_ids": self.derive_ids}}
            if method == "private/get_subaccount":
                assert headers["X-DeriveWallet"] == WALLET, headers
                assert headers["X-DeriveTimestamp"] == str(NOW_SEC * 1000), headers
                assert venue.recover_address(venue.eip191_digest(headers["X-DeriveTimestamp"]),
                                            headers["X-DeriveSignature"]) == fake_vault.address_of(1), headers
                return {"result": self.subaccounts[body["subaccount_id"]]}
            if method == "private/get_open_orders":
                return {"result": {"orders": []}}
            raise AssertionError(url)
        if body and body.get("method") == "eth_call":
            call = body["params"][0]
            assert call["to"] == L1_USDC, call
            return {"result": "0x" + self.l1_usdc.to_bytes(32, "big").hex()}
        raise AssertionError(url)


class Case(unittest.TestCase):
    def setUp(self):
        self.world = World()
        derive._PUBLIC.clear()
        self.vault = fake_vault.install(self)
        for patch in (mock.patch.object(venue, "http_json", self.world.http),
                      mock.patch.object(venue, "wallet_of_owner", lambda: WALLET),
                      mock.patch.object(account.time, "time", lambda: NOW_SEC)):
            patch.start()
            self.addCleanup(patch.stop)
        self.vault.put(WALLET, {"key": "0x1", "session_key": fake_vault.address_of(1), "expiry_sec": NOW_SEC + 80 * DAY})

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = account.main(list(argv))
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()


class Formatting(unittest.TestCase):
    def test_numbers_print_as_the_servers_javascript_prints_them(self):
        self.assertEqual(account.js_str(175.0), "175")
        self.assertEqual(account.js_str(0.3), "0.3")
        self.assertEqual(account.js_str(0.00005), "0.00005")
        self.assertEqual(account.js_str(1e-7), "1e-7")
        self.assertEqual(account.js_str(1.4110832e-06), "0.0000014110832")
        self.assertEqual(account.money(2.675), "$2.68")
        self.assertEqual(account.money(1234.5), "$1,234.50")
        self.assertEqual(account.usd(160), "$160")
        self.assertEqual(account.usd(15.6), "$15.6")
        self.assertEqual(account.usd(None), "?")
        self.assertEqual(account.dollars(2650), "$2,650")
        self.assertEqual(account.dollars(72.5), "$72.50")
        self.assertEqual(account.general(1234.5678, True), "1,234.57")
        self.assertEqual(account.cents(0.125), 0.13)
        self.assertEqual(account.down_to_cent(14.599), 14.59)

    def test_expires_in_counts_hours_under_two_days_then_whole_days(self):
        expiry = NOW_SEC + 30 * 3600
        self.assertEqual(account.expires_in(expiry, NOW_MS), "in 30 hours")
        self.assertEqual(account.expires_in(NOW_SEC + 3600, NOW_MS), "in 1 hour")
        self.assertEqual(account.expires_in(NOW_SEC + 600, NOW_MS), "in 1 hours")
        self.assertEqual(account.expires_in(NOW_SEC + 56 * 3600, NOW_MS), "in 2 days")
        self.assertEqual(account.expires_in(NOW_SEC + 16 * DAY + 8 * 3600, NOW_MS), "in 16 days")
        self.assertEqual(account.expires_in(NOW_SEC, NOW_MS), "expired")

    def test_september_is_sept_as_the_servers_en_gb_date(self):
        self.assertEqual(account.day(1789804800), "19 Sept 2026")


class Summaries(unittest.TestCase):
    def parts(self, name):
        return account.derive_parts(name)

    def test_a_bought_option_paid_worth_and_down(self):
        p = account.describe_position({"instrument_name": "ETH-20261204-1800-C", "amount": "0.17",
                                       "average_price": "53.657731223029", "mark_price": "26.87672697979"},
                                      self.parts("ETH-20261204-1800-C"), NOW_MS)
        self.assertEqual((p["valueUsd"], p["costUsd"], p["pnlUsd"]), (4.57, 9.12, -4.55))
        self.assertEqual(p["summary"], "Bought 0.17 ETH of the $1,800 call expiring 4 Dec 2026 (in 9 days), paid $9.12, "
                                       "worth $4.57 at mark, down $4.55")
        self.assertEqual((p["size"], p["sizeUnit"], p["contractSize"], p["strike"]), (0.17, "ETH", 1, 1800))

    def test_a_sold_put_received_and_buying_back_at_mark(self):
        p = account.describe_position({"instrument_name": "ETH-20261211-1600-P", "amount": "-0.1",
                                       "average_price": "42.6802156343", "mark_price": "30"},
                                      self.parts("ETH-20261211-1600-P"), NOW_MS)
        self.assertEqual(p["summary"], "Sold 0.1 ETH of the $1,600 put expiring 11 Dec 2026 (in 16 days), received $4.27, "
                                       "buying it back is about $3.00 at mark, up $1.27")
        self.assertEqual(p["pnlUsd"], 1.27)

    def test_no_mark_is_unknown_never_worthless(self):
        p = account.describe_position({"instrument_name": "SOL-20261127-70-P", "amount": "2.8", "average_price": "2.6"},
                                      self.parts("SOL-20261127-70-P"), NOW_MS)
        self.assertIsNone(p["valueUsd"])
        self.assertIsNone(p["pnlUsd"])
        self.assertEqual(p["summary"], "Bought 2.8 SOL of the $70.00 put expiring 27 Nov 2026 (in 2 days), paid $7.28")


class DeriveAccount(Case):
    def test_totals_across_subaccounts_free_is_each_ones_floor_less_locked_and_resting(self):
        body = account.read_derive(WALLET)
        a = body["account"]
        self.assertEqual([s["subaccountId"] for s in a["accounts"]], [10, 11])
        self.assertEqual([s["universe"] for s in a["accounts"]], ["PRIME", "ALT"])
        p, s = a["accounts"]
        # PRIME: 500.25 USDC, a sold 1600 put locks 160, a resting 1500 put sale 150 and a buy 0.3 x 12.5.
        self.assertEqual(p["lockedForPutsUsd"], 160)
        self.assertEqual(p["reservedForOrdersUsd"], 153.75)
        self.assertEqual(p["freeForNewPutsUsd"], 186.5)
        self.assertEqual(p["assets"], {"ETH": {"held": 0.5, "lockedForCalls": 0.2}})
        self.assertEqual(s["freeForNewPutsUsd"], 20.55)
        self.assertEqual(a["usdc"], 500.25 + 20.559)
        self.assertEqual(a["freeForNewPutsUsd"], 207.05)
        self.assertEqual(a["lockedForPutsUsd"], 160)
        self.assertEqual(a["subaccountId"], 10)
        self.assertEqual(a["worthUsd"], 539.28)
        self.assertEqual([x["instrument"] for x in a["positions"]],
                         ["ETH-20261127-2650-C", "ETH-20261211-1600-P", "ETH-20261211-3000-C", "SOL-20261127-70-P"])
        self.assertEqual([o["orderId"] for o in a["openOrders"]], ["o-1", "o-2"])
        self.assertEqual(a["openOrders"][1]["platformLine"], {
            "title": "Buying 0.3 ETH 2,000 call", "subtitle": "ETH-20261211-2000-C", "valueUsd": 3.75,
            "status": "Resting", "details": [{"label": "Limit", "value": "$12.50 each"},
                                             {"label": "Filled", "value": "0.2 of 0.5"},
                                             {"label": "Held back", "value": "$3.75"}]})
        self.assertEqual(body["ethereum"], {"usdc": "12.345678"})

    def test_lines_list_positions_and_resting_orders_by_the_id_cancel_takes(self):
        out = account.read(WALLET)
        self.assertTrue(out["available"])
        self.assertIn("Derive subaccount 10: 520.809 USDC, $207.05 free for new puts ($160 locked for open puts)",
                      out["lines"])
        self.assertIn("resting orders ($153.75 held back until they fill or are cancelled):", out["lines"])
        self.assertIn("  o-1: sell 0.1 ETH-20261211-1500-P at $20.00 or more, 0 filled", out["lines"])
        self.assertEqual(out["lines"][-1], "USDC on Ethereum: 12.345678")

    def test_a_subaccount_read_without_orders_asks_for_them(self):
        account.read_derive(WALLET)
        asked = [c[1] for c in self.world.calls if "private/get_open_orders" in c[0]]
        self.assertEqual(asked, [{"subaccount_id": 11}])

    def test_no_derive_account_needs_no_login(self):
        self.world.derive_ids = []
        body = account.read_derive(WALLET)
        self.assertFalse(body["account"]["exists"])
        self.assertEqual(body["account"]["accounts"], [])

    def test_no_trading_key_answers_setup_and_reads_nothing_private(self):
        self.vault.items.clear()
        self.vault.calls.clear()
        venue._SESSIONS.clear()
        out = account.read(WALLET)
        self.assertEqual((out["available"], out["action"]), (False, "setup"))
        self.assertNotIn("account", out)
        self.assertIn("a deposit or the first trade sets one up", out["lines"][0])
        self.assertFalse(any("private/" in str(c[0]) for c in self.world.calls))
        self.assertEqual([c[0] for c in self.vault.calls if c[0] == "set"], [])

    def test_an_expiring_key_is_not_read_with(self):
        self.vault.put(WALLET, {"key": "0x1", "session_key": fake_vault.address_of(1), "expiry_sec": NOW_SEC + 60})
        self.assertEqual(account.read(WALLET)["action"], "setup")

    def test_the_vault_key_signs_the_reads(self):
        account.read_derive(WALLET)
        sent = [c[2] for c in self.world.calls if "private/get_subaccount" in c[0]]
        stamp = sent[0]["X-DeriveTimestamp"]
        self.assertEqual(stamp, str(NOW_SEC * 1000))
        self.assertEqual(venue.recover_address(venue.eip191_digest(stamp), sent[0]["X-DeriveSignature"]),
                         fake_vault.address_of(1))

    def test_an_unreadable_ethereum_balance_is_null_not_zero(self):
        self.world.fail = {"publicnode.com", "llamarpc.com", "cloudflare-eth.com"}
        body = account.read_derive(WALLET)
        self.assertIsNone(body["ethereum"]["usdc"])
        self.assertTrue(body["account"]["exists"])



class Main(Case):
    def test_compact_lists_each_position_once_with_its_subaccount(self):
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(out["venue"], "derive")
        self.assertEqual(out["account"]["freeForNewPutsUsd"], 207.05)
        self.assertEqual([(p["instrument"], p["subaccountId"]) for p in out["account"]["positions"]][-1],
                         ("SOL-20261127-70-P", 11))
        self.assertNotIn("positions", out["account"]["accounts"][0])
        self.assertNotIn("lines", out)
        self.assertNotIn("signerReady", json.dumps(out))
        self.assertNotIn("platformFeeRate", json.dumps(out))

    def test_full_keeps_every_subaccounts_rows_and_the_lines(self):
        code, out, _ = self.run_main("--full")
        self.assertEqual(code, 0)
        self.assertIn("positions", out["account"]["accounts"][0])
        self.assertTrue(out["lines"])

    def test_derive_down_is_an_error_never_an_empty_account_and_exits_1(self):
        self.world.fail = {"api.derive.xyz"}
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        self.assertNotIn("account", out)
        self.assertIn("This is NOT an empty account.", out["lines"][0])

    def test_another_butler_wallet_reads_its_own_account(self):
        other = "0x" + "33" * 20
        self.world.derive_ids = []
        code, out, _ = self.run_main("--wallet", other)
        self.assertEqual(code, 0)
        self.assertEqual(out["wallet"], venue.checksummed(other))
        self.assertEqual(self.run_main("--wallet", "eth-puts")[0], 2)

    def test_a_duty_filed_before_this_skill_may_still_pass_no_login(self):
        self.assertEqual(self.run_main("--no-login")[0], 0)


class Compact(unittest.TestCase):
    def body(self):
        put = {"instrument": "ETH-20261204-1400-P", "size": 0.1, "summary": "Bought 0.1 ETH of the $1,400 put"}
        sol = {"instrument": "SOL-20261127-70-P", "size": 2.8, "summary": "Bought 2.8 SOL of the $70.00 put"}
        order = {"orderId": "o1", "instrument": "SOL-20261127-70-P", "accountId": 2}
        subs = [{"subaccountId": 1, "universe": "PRIME", "usdc": 200.0, "positions": [put], "openOrders": []},
                {"subaccountId": 2, "universe": "SOL", "usdc": 6.3, "positions": [sol], "openOrders": [order]}]
        return {"venue": "derive", "name": "Derive", "available": True, "wallet": WALLET,
                "ethereum": {"usdc": "1"}, "lines": ["wallet ... (Derive)"],
                "account": {"exists": True, "usdc": 206.3, "positions": [put, sol], "openOrders": [order],
                            "accounts": subs}}

    def test_each_position_once_and_no_lines(self):
        out = account.compact(self.body())
        d = out["account"]
        self.assertEqual([(p["instrument"], p["subaccountId"]) for p in d["positions"]],
                         [("ETH-20261204-1400-P", 1), ("SOL-20261127-70-P", 2)])
        self.assertEqual(d["accounts"], [{"subaccountId": 1, "universe": "PRIME", "usdc": 200.0},
                                         {"subaccountId": 2, "universe": "SOL", "usdc": 6.3}])
        self.assertEqual(d["openOrders"][0]["accountId"], 2)
        self.assertNotIn("lines", out)

    def test_an_unread_account_keeps_its_reason(self):
        body = {"venue": "derive", "available": False, "error": "down", "lines": ["NOT an empty account"]}
        self.assertEqual(account.compact(body)["lines"], ["NOT an empty account"])

    def test_the_layout_is_the_same_json_with_one_line_per_position(self):
        out = account.compact(self.body())
        text = account.layout(out)
        self.assertEqual(json.loads(text), out)
        rows = [line for line in text.splitlines() if '"instrument"' in line]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(line.strip().startswith("{") for line in rows))


class PartCollateral(Case):
    def margins(self):
        self.world.subaccounts[10].update(initial_margin="250", maintenance_margin="300", is_under_liquidation=False)

    def test_at_a_share_puts_lock_that_share_and_free_is_capped_by_derives_headroom(self):
        self.margins()
        a = account.read_derive(WALLET, pct=30)["account"]
        p, s = a["accounts"]
        self.assertEqual((p["lockedForPutsUsd"], p["freeForNewPutsUsd"]), (48, 250))
        self.assertEqual({k: p[k] for k in ("collateralPct", "fullCoverUsd", "marginHeadroomUsd",
                                            "maintenanceHeadroomUsd", "underLiquidation")},
                         {"collateralPct": 30, "fullCoverUsd": 160, "marginHeadroomUsd": 250,
                          "maintenanceHeadroomUsd": 300, "underLiquidation": False})
        self.assertEqual((s["freeForNewPutsUsd"], s["marginHeadroomUsd"], s["underLiquidation"]), (20.55, None, None))
        self.assertEqual((a["collateralPct"], a["fullCoverUsd"], a["marginHeadroomUsd"], a["underLiquidation"]),
                         (30, 160, None, None))
        self.world.subaccounts[11]["initial_margin"] = "-5"
        self.world.subaccounts[10]["is_under_liquidation"] = True
        a = account.read_derive(WALLET, pct=30)["account"]
        self.assertEqual((a["marginHeadroomUsd"], a["underLiquidation"]), (245, True))
        self.assertEqual(a["accounts"][1]["freeForNewPutsUsd"], -5)

    def test_full_cover_reads_exactly_as_before(self):
        self.margins()
        self.assertEqual(account.read_derive(WALLET), account.read_derive(WALLET, pct=100))
        a = account.read_derive(WALLET)["account"]
        for view in [a] + a["accounts"]:
            self.assertFalse({"collateralPct", "fullCoverUsd", "marginHeadroomUsd", "underLiquidation"} & set(view))
        self.assertEqual(a["accounts"][0]["freeForNewPutsUsd"], 186.5)

    def test_the_two_views_free_the_same_usdc(self):
        for raw in (self.world.subaccounts[10], self.world.subaccounts[11]):
            mine = derive.subaccount_view({**raw, "open_orders": raw.get("open_orders") or []})
            theirs = account.derive_subaccount_view({**raw, "open_orders": raw.get("open_orders") or []})
            self.assertEqual((mine["free_usd"], mine["locked_for_puts_usd"]),
                             (theirs["freeForNewPutsUsd"], theirs["lockedForPutsUsd"]))

    def test_the_command_takes_the_share(self):
        self.margins()
        code, body, err = self.run_main("--collateral-pct", "30", "--full")
        self.assertEqual(code, 0, err)
        self.assertEqual(body["account"]["collateralPct"], 30)
        code, _, err = self.run_main("--collateral-pct", "0")
        self.assertEqual(code, 2)
        self.assertIn("1% to 100%", err)

if __name__ == "__main__":
    unittest.main()
