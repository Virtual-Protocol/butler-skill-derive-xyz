"""What the Butler's platforms sync and teardown rely on: the Platforms row is refreshed
(`bevo-platforms sync --venue --wallet`) once per change to what a Derive account holds,
`withdraw --all` leaves no sub-cent dust, the teardown (venue.py) uses it, and every script
the skill names ships."""
import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import types
import unittest
from unittest import mock

import test_derive as td
from test_derive import venue as rail
import derive
import venue

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
WALLET = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"


class Platforms(td.Harness):
    def setUp(self):
        super().setUp()
        self.synced = []
        which = mock.patch.object(rail.shutil, "which", lambda name: "/bin/" + name)
        which.start()
        self.addCleanup(which.stop)

    def run_cli(self, world, *argv):
        derive._PUBLIC.clear()
        out, err = io.StringIO(), io.StringIO()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired,
                                     DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))
        with mock.patch.object(rail, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = derive.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else None), err.getvalue()

    def sync(self, wallet=td.OWNER):
        return ["bevo-platforms", "sync", "--venue", rail.HUB_NAME, "--wallet", wallet]

    def book(self):
        with open(os.path.join(rail.STATE_DIR, rail.PLATFORMS_FILE)) as fh:
            return json.load(fh)

    def synced_now(self):
        """Each refresh as the sync it runs, the delay (seconds, 0 for at once) first."""
        syncs = [a for a in self.synced if "watch-balance" not in a]
        return [(float(a[3]), a[4:]) if a[0] == rail.sys.executable else (0, a) for a in syncs]

    def test_a_trade_refreshes_once_derive_lists_it_and_never_on_a_replay(self):
        world = td.World()
        code, out, _ = self.run_cli(world, *td.OPEN)
        self.assertEqual((code, out["ok"], out["waiting_for"]), (0, True, "approval"))
        self.assertEqual(self.synced, [])
        world.sign()
        code, out, err = self.run_cli(world, *td.OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [(rail.SETTLE_SEC, self.sync())])
        self.assertEqual([a[-3:] for a in self.synced if "watch-balance" in a],
                         [["watch-balance", "--wallet", td.OWNER]], "its settlement is watched for")
        code, out, _ = self.run_cli(world, *td.OPEN)
        self.assertTrue(out["already_done"])
        self.assertEqual(len(self.synced), 2)

    def test_a_refused_trade_refreshes_nothing_and_says_so_on_stdout(self):
        world = td.World(subs=[td.sub(7, 1, 10)])
        code, out, err = self.run_cli(world, *td.OPEN)
        self.assertEqual(code, 2)
        self.assertEqual((out["ok"], out["error"]["code"]), (False, "refused"))
        self.assertIn(out["error"]["message"], err)
        self.assertEqual(self.synced, [])

    def test_a_withdrawal_refreshes_once_it_is_sent(self):
        world = td.World(subs=[td.sub(7, 1, 30)])
        args = ["withdraw", "--amount", "25", "--idempotency-key", "k:pw"]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [(rail.SETTLE_SEC, self.sync())])

    def test_an_account_read_refreshes_only_when_what_it_holds_changed(self):
        wallet = td.OWNER
        held = {"exists": True, "accounts": [{"subaccountId": 7, "usdc": 20.0}], "positions": [], "openOrders": []}
        bought = {**held, "positions": [{"instrument": td.PUT, "size": -0.1}]}
        with mock.patch.object(rail, "subprocess", types.SimpleNamespace(
                DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))):
            rail.account_read(wallet, held)
            self.assertEqual(self.synced, [], "a wallet's first read only records")
            rail.account_read(wallet, bought)
            self.assertEqual(self.synced_now(), [(0, self.sync())], "an order that filled later")
            rail.balance_changed(wallet)
            self.assertEqual(len(self.synced), 2)
            rail.account_read(wallet, bought)
            self.assertEqual(len(self.synced), 2, "an action that changed nothing Derive lists")
            rail.balance_changed(wallet)
            rail.account_read(wallet, held)
            self.assertEqual(len(self.synced), 4, "the read after an action still compares with before it")
            rail.account_read(wallet, held)
            self.assertEqual(len(self.synced), 4)
            rail.deposit_filed(wallet, held)
            rail.account_read(wallet, {**held, "accounts": [{"subaccountId": 7, "usdc": 31.0}]})
            self.assertEqual(len(self.synced), 5, "the read that first sees a deposit credited refreshes")
            other = "0x" + "2" * 40
            rail.balance_changed(other)
            rail.account_read(other, held)
            self.assertEqual(len(self.synced), 7, "an action on a wallet never read before: its next read refreshes")

    def watcher(self, reads, plan, ledger=None):
        """Runs the balance watcher over `reads` (account views) from `plan`; the refreshes it made."""
        rail._write_watch(td.OWNER, plan)
        reads, clock = iter(reads), [1000.0]
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))
        with mock.patch.object(rail, "subprocess", fake), \
                mock.patch.object(rail, "read_request", lambda key, route: ledger or {"approvalStatus": "approved"}):
            rail.balance_watch_loop(td.OWNER, lambda: next(reads), now=lambda: clock[0],
                                    sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertFalse(os.path.exists(rail._watch_path(td.OWNER)), "the watcher clears its plan when done")
        return self.synced_now()

    def view(self, usdc, orders=()):
        return {"exists": True, "usdc": usdc, "accounts": [{"subaccountId": 7, "usdc": usdc}], "positions": [],
                "openOrders": list(orders)}

    def test_the_watcher_refreshes_once_a_deposit_is_credited_then_stops(self):
        syncs = self.watcher([self.view(20), self.view(20), self.view(31)],
                             {"deposit_until": 1e9, "deposit_from": 20, "deposit_key": "k:deposit"})
        self.assertEqual(syncs, [(0, self.sync())])

    def test_a_deposit_credited_before_the_first_read_still_refreshes(self):
        rail.account_read(td.OWNER, self.view(20))
        syncs = self.watcher([self.view(31)], {"deposit_until": 1e9, "deposit_from": 20})
        self.assertEqual(syncs, [(0, self.sync())])

    def test_a_deposit_whose_card_was_rejected_is_no_longer_followed(self):
        syncs = self.watcher([self.view(20)], {"deposit_until": 1e9, "deposit_from": 20, "deposit_key": "k:d"},
                             ledger={"approvalStatus": "rejected"})
        self.assertEqual(syncs, [])

    def test_the_watcher_follows_a_resting_order_until_it_is_off_the_book(self):
        order = lambda filled: {"orderId": "o-1", "filledSize": filled}
        syncs = self.watcher([self.view(20, [order(0)]), self.view(20, [order(0)]), self.view(18, [order(0.1)]),
                              self.view(15)], {"orders": {"o-1": 1e9}})
        self.assertEqual(len(syncs), 2, "the partial fill, then the rest")

    def test_the_watcher_gives_up_on_an_order_past_its_deadline(self):
        order = {"orderId": "o-1", "filledSize": 0}
        syncs = self.watcher([self.view(20, [order])] * 400, {"orders": {"o-1": 1000.0 + 3600}})
        self.assertEqual(syncs, [])

    def test_a_held_option_s_settlement_refreshes_once_without_reading_the_account(self):
        reads = []
        rail._write_watch(td.OWNER, {"at": [5000.0]})
        clock = [1000.0]
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))
        with mock.patch.object(rail, "subprocess", fake):
            rail.balance_watch_loop(td.OWNER, lambda: reads.append(1), now=lambda: clock[0],
                                    sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertEqual((reads, self.synced_now(), clock[0]), ([], [(0, self.sync())], 5000.0))

    def test_an_account_read_asks_for_each_held_option_s_settlement(self):
        spawned = []
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL,
                                     Popen=lambda argv, **kw: spawned.append(argv) or types.SimpleNamespace(pid=os.getpid()))
        held = {**self.view(20), "positions": [{"instrument": td.PUT, "size": -0.1, "expirySec": 4102444800}]}
        with mock.patch.object(rail, "subprocess", fake):
            rail.account_read(td.OWNER, held)
            rail.account_read(td.OWNER, held)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(rail._read_watch(td.OWNER)["at"], [4102444800 + rail.SETTLE_AFTER_SEC])

    def test_one_watcher_per_wallet(self):
        spawned = []
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL,
                                     Popen=lambda argv, **kw: spawned.append(argv) or types.SimpleNamespace(pid=os.getpid()))
        with mock.patch.object(rail, "subprocess", fake):
            rail.watch_balance(td.OWNER, deposit=True, usdc=20, deposit_key="k:1")
            rail.watch_balance(td.OWNER, order="o-9", until=2e9)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][-3:], ["watch-balance", "--wallet", td.OWNER])
        plan = rail._read_watch(td.OWNER)
        self.assertEqual((plan["deposit_from"], list(plan["orders"])), (20, ["o-9"]))

    def test_entries_unused_for_90_days_are_dropped(self):
        held = {"exists": False}
        with mock.patch.object(rail, "subprocess", types.SimpleNamespace(
                DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))):
            with mock.patch("time.time", lambda: 1_000):
                rail.account_read("0x" + "1" * 40, held)
            with mock.patch("time.time", lambda: 1_000 + rail.PLATFORMS_KEEP_SEC + 1):
                rail.account_read(td.OWNER, held)
        self.assertEqual(list(self.book()), [td.OWNER.lower()])

    def test_outside_a_butler_nothing_is_kept_or_run(self):
        with mock.patch.object(rail.shutil, "which", lambda name: None), \
                mock.patch.object(rail, "subprocess", types.SimpleNamespace(Popen=lambda *a, **k: 1 / 0)):
            rail.account_read(td.OWNER, {"exists": False})
            rail.balance_changed(td.OWNER)
        self.assertFalse(os.path.exists(os.path.join(rail.STATE_DIR, rail.PLATFORMS_FILE)))


class WalletCash(unittest.TestCase):
    def cash(self, body):
        with mock.patch.object(rail, "run_json", lambda argv, what: body):
            return rail.wallet_stablecoins()

    def test_the_headline_is_used_when_it_reads_cash(self):
        self.assertEqual(self.cash({"cashUsd": 12.5, "spot": {"tokens": []}}), 12.5)

    def test_an_unverified_read_falls_back_to_the_known_stablecoin_rows(self):
        tokens = [
            {"symbol": "USDC", "chainId": 42161, "tokenAddress": "0xaf88d065e77c8cc2239327c5edb3a432268e5831",
             "balance": 35.939025, "verified": None},
            {"symbol": "USDC", "chainId": 8453, "tokenAddress": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
             "balance": 0.5},
            {"symbol": "USDC", "chainId": 56, "tokenAddress": "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",
             "balance": 1.34},
            {"symbol": "USDC", "chainId": 42161, "tokenAddress": "0x" + "1" * 40, "balance": 1000},
        ]
        self.assertAlmostEqual(self.cash({"cashUsd": 0, "spot": {"tokens": tokens}}), 36.439025)


class WithdrawAll(td.Harness):
    def signed_withdrawal(self, world, *args):
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        return self.run_cli(world, *args)

    def withdrawn(self, world):
        [(_, body, _)] = [h for h in world.http if h[0] == "private/withdraw"]
        return body["amount_in_underlying"]

    def test_all_takes_every_unit_of_usdc_from_an_account_with_nothing_open(self):
        world = td.World(subs=[td.sub(7, 1, "12.3456789")])
        code, out, err = self.signed_withdrawal(world, "withdraw", "--all", "--idempotency-key", "k:all")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.withdrawn(world), "12.345678")
        typed = json.loads(world.flag(world.card("sign-typed-data"), "--data"))
        self.assertEqual(typed["message"]["data"], derive.encode_withdrawal(td.USDC, "1", td.OWNER, "12.345678", 6))

    def test_all_takes_whole_cents_while_a_position_holds_the_account_open(self):
        position = {"instrument_name": td.PUT, "amount": "-0.001", "average_price": "20", "mark_price": "20"}
        world = td.World(subs=[td.sub(7, 1, "12.3456789", positions=[position])])
        code, out, err = self.signed_withdrawal(world, "withdraw", "--all", "--idempotency-key", "k:all2")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.withdrawn(world), "9.34")

    def test_all_and_amount_are_one_or_the_other(self):
        world = td.World()
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in (["--all", "--amount", "5"], []):
                code, _, _ = self.run_cli(world, "withdraw", *argv, "--idempotency-key", "k:x")
                self.assertEqual(code, 2, argv)

    def test_a_key_used_for_all_is_not_reused_for_an_amount(self):
        world = td.World(subs=[td.sub(7, 1, "20")])
        self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:same")
        code, _, err = self.run_cli(world, "withdraw", "--amount", "5", "--idempotency-key", "k:same")
        self.assertEqual(code, 2)
        self.assertIn("another action", err)

    def test_an_amount_takes_up_to_six_decimals(self):
        world = td.World(subs=[td.sub(7, 1, "20")])
        code, _, err = self.run_cli(world, "withdraw", "--amount", "5.1234567", "--idempotency-key", "k:d")
        self.assertEqual(code, 2)
        self.assertIn("6 decimals", err)
        code, out, err = self.signed_withdrawal(world, "withdraw", "--amount", "5.123456", "--idempotency-key", "k:e")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.withdrawn(world), "5.123456")


def view(free, orders=(), positions=()):
    return {"exists": True, "freeForNewPutsUsd": free, "openOrders": list(orders), "positions": list(positions)}


class Teardown(unittest.TestCase):
    def run_withdraw(self, views):
        calls = []
        reads = iter(views)
        with mock.patch.object(venue, "_read", lambda address: next(reads)), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: (calls.append(argv), ({}, None))[1]):
            out = venue.withdraw(WALLET, True)
        return out, calls

    def test_it_withdraws_with_all_so_no_sub_cent_dust_is_left(self):
        out, calls = self.run_withdraw([view(12.34), view(12.34)])
        [argv] = calls
        self.assertEqual(argv[:2], ("withdraw", "--all"))
        self.assertNotIn("--amount", argv)
        self.assertEqual(out["pending"][0]["key"], "cash")

    def test_resting_orders_are_cancelled_before_the_withdrawal(self):
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0,
                 "instrument": "ETH-20261225-3000-P", "limitPricePerUnitUsd": 2}
        out, calls = self.run_withdraw([view(5, orders=[order]), view(12)])
        self.assertEqual([c[0] for c in calls], ["cancel", "withdraw"])

    def test_no_more_than_derive_s_fee_is_kept_not_withdrawn(self):
        out, calls = self.run_withdraw([view(0.8), view(0.8)])
        self.assertEqual(calls, [])
        self.assertEqual(out["kept"][0]["reason"], "below_minimum")

    def test_it_runs_only_for_the_wallet_the_butler_pinned(self):
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": "0x" + "1" * 40}):
            self.assertEqual(venue.main(["withdraw", "--address", WALLET, "--all", "--json"]), 1)

    def test_a_solana_wallet_or_no_account_reads_empty(self):
        self.assertEqual(venue._args(["precheck", "--address", "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T"])[1], None)
        with mock.patch.object(venue, "_read", lambda address: None):
            out = venue.precheck(WALLET)
        self.assertEqual((out["readable"], out["freeUsd"], out["positions"]), (True, 0, []))


class ListingTest(unittest.TestCase):
    def test_scripts_compile(self):
        for path in SCRIPTS.glob("*.py"):
            compile(path.read_text(), str(path), "exec")


class InstalledTest(unittest.TestCase):
    """The skill runs its scripts where they are installed, and never writes one."""

    def text(self):
        return {p.relative_to(ROOT).as_posix(): p.read_text()
                for p in [ROOT / "SKILL.md", *sorted((ROOT / "references").rglob("*.md"))]}

    def test_every_named_script_ships(self):
        # derive.py's modules (rail.py, quote.py, ...) are reached through it, never named.
        named = set()
        for body in self.text().values():
            named |= set(re.findall(r"scripts/([a-z_]+\.(?:py|mjs))", body))
        shipped = {p.name for p in SCRIPTS.iterdir() if p.suffix in (".py", ".mjs")}
        self.assertLessEqual(named, shipped)

    def test_nothing_is_written_to_tmp(self):
        for rel, body in self.text().items():
            self.assertNotIn("/tmp/", body, rel)
            self.assertNotIn("PYEOF", body, rel)


if __name__ == "__main__":
    unittest.main()
