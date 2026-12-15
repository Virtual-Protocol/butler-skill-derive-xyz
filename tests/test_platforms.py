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
import tempfile
import types
import unittest
from unittest import mock

import test_derive as td
from test_derive import venue as rail
import account
import derive
import portfolio
import transit
import venue

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
WALLET = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"


REAL_LANDING = transit.landing
#: A teardown also asks Derive for deposits on their way in; these tests are about the rest.
NO_DEPOSITS = mock.patch.object(transit, "deposits_in_transit",
                                lambda *a, **k: {"usd": 0.0, "items": [], "unreadable": None, "held": []})


def setUpModule():
    patch = mock.patch.object(transit, "landing", lambda *a, **k: None)
    patch.start()
    unittest.addModuleCleanup(patch.stop)


class Platforms(td.Harness):
    def setUp(self):
        super().setUp()
        self.synced = []
        which = mock.patch.object(rail.shutil, "which", lambda name: "/bin/" + name)
        which.start()
        self.addCleanup(which.stop)

    def run_cli(self, world, *argv, preview=True):
        if preview and argv[:1] == ("withdraw",) and "--preview" not in argv and "--auto-execute" not in argv:
            self.run_cli(world, *argv, "--preview", preview=False)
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

    def synced_now(self):
        """Each refresh as the sync it runs, the delay (seconds, 0 for at once) first."""
        syncs = [a for a in self.synced if "watch-balance" not in a]
        return [(float(a[3]), a[4:]) if a[0] == rail.sys.executable else (0, a) for a in syncs]

    def background(self, world, *argv):
        """The background run that finishes an approved card (rail.watch), as the Butler starts it."""
        with mock.patch.dict(os.environ, {rail.WATCH_ENV: "1"}), mock.patch.object(rail, "notify", lambda line: None):
            return self.run_cli(world, *argv)

    def test_a_chat_command_leaves_the_refresh_to_the_butler(self):
        world = td.World()
        code, out, _ = self.run_cli(world, *td.OPEN)
        self.assertEqual((code, out["ok"], out["waiting_for"]), (0, True, "approval"))
        world.sign()
        code, out, err = self.run_cli(world, *td.OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [], "the Butler syncs 8 s after a chat command itself")
        self.assertEqual([a[-3:] for a in self.synced if "watch-balance" in a],
                         [["watch-balance", "--wallet", td.OWNER]], "its settlement is watched for")

    def test_the_background_run_refreshes_once_derive_lists_the_fill_and_never_on_a_replay(self):
        world = td.World()
        self.run_cli(world, *td.OPEN)
        world.sign()
        code, out, err = self.background(world, *td.OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [(rail.SETTLE_SEC, self.sync())])
        self.background(world, *td.OPEN)
        self.assertEqual(len(self.synced_now()), 1, "a replay refreshes nothing")

    def test_an_accepted_withdrawal_in_chat_refreshes_at_once(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: {"status": "requested", "operation_id": "op-9"}
        args = ["withdraw", "--amount", "5", "--idempotency-key", "k:chat"]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        code, out, _ = self.run_cli(world, *args)
        self.assertEqual(code, 0)
        self.assertEqual(self.synced_now(), [(0, self.sync())])

    def test_a_refused_trade_refreshes_nothing_and_says_so_on_stdout(self):
        world = td.World()
        code, out, err = self.run_cli(world, *[a if a != "300" else "299" for a in td.OPEN])
        self.assertEqual(code, 2)
        self.assertEqual((out["ok"], out["error"]["code"]), (False, "refused"))
        self.assertIn(out["error"]["message"], err)
        self.assertEqual(self.synced, [])

    def test_a_withdrawal_finished_in_the_background_refreshes_once(self):
        world = td.World(subs=[td.sub(7, 1, 30)])
        args = ["withdraw", "--amount", "25", "--idempotency-key", "k:pw"]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        code, out, err = self.background(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [(0, self.sync())])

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
            rail.note_expiries(td.OWNER, held)
            rail.note_expiries(td.OWNER, held)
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

    def test_a_duty_trade_refreshes_its_own_wallets_row_the_butler_does_not(self):
        refreshed = []
        args = types.SimpleNamespace(op="open", idempotency_key="k:open", dry_run=False)
        with mock.patch.object(rail, "_attempt", lambda run, a, an: (0, {"order_id": "o-1"}, None, False)), \
                mock.patch.object(rail, "refresh_platforms", lambda w, delay=0: refreshed.append((w, delay))), \
                mock.patch.dict(rail.WALLET, {"override": td.OWNER}), \
                mock.patch.object(rail, "IN_DUTY", True), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rail.serve(lambda a: None, args, Exception), 0)
        self.assertEqual(refreshed, [(rail.checksummed(td.OWNER), rail.SETTLE_SEC)])
        refreshed.clear()
        with mock.patch.object(rail, "_attempt", lambda run, a, an: (0, {"waiting_for": "signature"}, None, False)), \
                mock.patch.object(rail, "refresh_platforms", lambda w, delay=0: refreshed.append((w, delay))), \
                mock.patch.object(rail, "watch", lambda out, key: out), \
                mock.patch.object(rail, "IN_DUTY", True), \
                contextlib.redirect_stdout(io.StringIO()):
            rail.serve(lambda a: None, args, Exception)
        self.assertEqual(refreshed, [])

    def test_outside_a_butler_nothing_is_kept_or_run(self):
        with mock.patch.object(rail.shutil, "which", lambda name: None), \
                mock.patch.object(rail, "subprocess", types.SimpleNamespace(Popen=lambda *a, **k: 1 / 0)):
            rail.refresh_platforms(td.OWNER, rail.SETTLE_SEC)
            rail.watch_balance(td.OWNER, deposit=True, usdc=20)
        self.assertFalse(os.path.exists(rail._watch_path(td.OWNER)))


class WithdrawAll(td.Harness):
    def withdraw_once(self, world, key="k:w"):
        args = ["withdraw", "--amount", "5", "--idempotency-key", key]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        return self.run_cli(world, *args)

    def records(self):
        return transit._read()["records"].get(td.OWNER.lower(), [])

    def test_an_accepted_withdrawal_is_recorded_with_its_block_and_operation_id(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: {"status": "requested", "operation_id": "op-9"}
        code, out, _ = self.withdraw_once(world)
        self.assertEqual(code, 0)
        [rec] = self.records()
        self.assertEqual((rec["amountUsd"], rec["maxFeeUsd"], rec["operationId"], rec["block"]), (5.0, 1.0, "op-9", 20_000_000))
        self.assertGreater(rec["at"], 1_700_000_000)

    def test_a_send_whose_outcome_is_unknown_keeps_the_record(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: td.urllib.error.URLError("reset")
        code, _, err = self.withdraw_once(world)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.records()), 1)

    def test_an_answered_refusal_removes_the_record(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: {"error": {"code": 11000, "message": "nope"}}
        code, _, err = self.withdraw_once(world)
        self.assertEqual(code, 2)
        self.assertEqual(self.records(), [])

    def test_a_ledger_that_cannot_be_written_refuses_the_withdrawal_unsent(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        with mock.patch.object(transit, "_write", side_effect=OSError("read-only")):
            code, _, err = self.withdraw_once(world)
        self.assertEqual(code, 2)
        self.assertIn("could not be recorded", err)
        self.assertEqual(world.calls("private/withdraw"), [])

    def test_a_failed_operation_id_note_is_reported_in_the_output(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        with mock.patch.object(transit, "attach", lambda *a: False):
            code, out, _ = self.withdraw_once(world)
        self.assertEqual((code, out["transit_record_updated"]), (0, False))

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


@NO_DEPOSITS
class Teardown(unittest.TestCase):
    def run_withdraw(self, views):
        calls = []
        reads = iter(views)
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: (calls.append(argv), ({}, None))[1]):
            out = venue.withdraw(WALLET, True)
        return out, calls

    def test_it_withdraws_with_all_so_no_sub_cent_dust_is_left(self):
        out, calls = self.run_withdraw([view(12.34), view(12.34)])
        [argv] = calls
        self.assertEqual(argv[:2], ("withdraw", "--all"))
        self.assertNotIn("--amount", argv)
        self.assertEqual(out["pending"][0]["key"], "cash")

    def test_the_answer_says_empty_and_what_it_sent(self):
        out, _ = self.run_withdraw([view(12.34), view(12.34)])
        self.assertEqual((out["empty"], out["withdrawalSent"]), (True, out["pending"][0]["valueUsd"]))
        self.assertNotIn("_sent", out)
        out, _ = self.run_withdraw([None])
        self.assertEqual((out["empty"], out["withdrawalSent"]), (True, 0))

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
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: None), \
                mock.patch.object(venue.transit, "in_transit", lambda a, n, account=True, deadline=None: {"usd": 0.0, "items": [], "unreadable": None}):
            out = venue.precheck(WALLET)
        self.assertEqual((out["readable"], out["freeUsd"], out["positions"]), (True, 0, []))


@NO_DEPOSITS
class TeardownAnswer(unittest.TestCase):
    """What a duty teardown (no key) answers beside its rows: the standard's `empty`, `withdrawalSent` and
    `holdUntil`."""
    NOW = 1_800_000_000
    NAME = "ETH-20261225-3000-C"
    INST = {**td.Pricing.INST, "instrument_name": NAME, "amount_step": "0.01"}

    def position(self, size, expiry=None, name=NAME):
        return {"instrument": name, "size": size, "valueUsd": 3.76,
                "expirySec": self.NOW + 864000 if expiry is None else expiry}

    def teardown(self, views, everything=True, withdrawn=None, deposits=None, ticker=None):
        reads = iter(views)
        book = (self.INST, ticker or {"M": "19.8", "a": "21.1", "A": "39", "b": "18.0", "B": "39"}, 2800.0, 0.5)
        answers = {"withdraw": {} if withdrawn is None else withdrawn,
                   "close": {"filled_size": 0.19, "total_cost_usd": 4.1}}
        with contextlib.ExitStack() as patches:
            patches.enter_context(mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)))
            patches.enter_context(mock.patch.object(venue, "_helper",
                                                    lambda address, *argv, **kw: (answers.get(argv[0], {}), None)))
            patches.enter_context(mock.patch.object(venue, "_book", lambda n, size: (book, None)))
            if deposits is not None:
                read = deposits if callable(deposits) else (lambda *a, **k: deposits)
                patches.enter_context(mock.patch.object(transit, "deposits_in_transit", read))
            return venue.withdraw(WALLET, everything, now=lambda: self.NOW)

    def test_what_it_sent_is_net_of_derive_s_fee_and_the_cash_row_says_the_same(self):
        for answer, net in (({"withdrawn_usdc": "12.34", "derive": {"fee": "0.4"}}, 11.94),
                            ({"withdrawn_usdc": "12.34", "derive": {}}, 11.34),
                            ({"withdrawn_usdc": "0.5", "derive": {"fee": "0.4"}}, 0.1),
                            ({}, 11.34)):
            out = self.teardown([view(12.34), view(12.34)], withdrawn=answer)
            self.assertEqual((out["withdrawalSent"], out["pending"][0]["valueUsd"], out["empty"]), (net, net, True),
                             answer)

    def test_a_deposit_on_its_way_into_derive_keeps_it_not_empty(self):
        on_way = {"usd": 25.0, "unreadable": None, "held": [],
                  "items": [{"kind": "deposit", "amountUsd": 25.0, "at": self.NOW, "txHash": "0xabc", "actionId": 9}]}
        out = self.teardown([None], deposits=on_way)
        self.assertEqual((out["empty"], out["withdrawalSent"]), (False, 0))
        self.assertEqual([(p["key"], p["valueUsd"]) for p in out["pending"]], [(venue._move_id("dep", "0xabc"), 25.0)])
        out = self.teardown([view(12.34), view(12.34)], deposits=on_way)
        self.assertEqual(([p["key"] for p in out["pending"]], out["empty"]),
                         (["cash", venue._move_id("dep", "0xabc")], False))

    def test_deposits_that_cannot_be_checked_keep_it_not_empty(self):
        def down(*a, **k):
            raise transit.Failed("timeout")
        for answer in ({"usd": 0.0, "items": [], "unreadable": "rate limited", "held": []}, down):
            out = self.teardown([None], deposits=answer)
            self.assertEqual((out["empty"], out["pending"][0]["key"], out["pending"][0]["valueUsd"]),
                             (False, "deposit", None))

    def test_a_credited_deposit_changes_nothing(self):
        done = {"usd": 0.0, "unreadable": None, "held": [],
                "items": [{"kind": "deposit", "amountUsd": 25.0, "at": self.NOW, "deliveredAt": self.NOW + 60}]}
        out = self.teardown([None], deposits=done)
        self.assertEqual((out["empty"], out["pending"]), (True, []))

    def test_hold_until_follows_the_latest_option_kept_until_it_settles(self):
        later = self.position(0.5, expiry=self.NOW + 2_000_000, name="ETH-20270101-3000-P")
        out = self.teardown([view(12.34, positions=[self.position(-0.19), later]), view(3)], everything=False)
        self.assertEqual([k["reason"] for k in out["kept"]], ["position_kept", "position_kept"])
        self.assertEqual((out["holdUntil"], out["empty"]), (self.NOW + 2_000_000 + venue.SETTLE_MARGIN_SEC, False))
        far = self.teardown([view(12.34, positions=[self.position(-1.9)]), view(12.34)],
                            ticker={"M": "19.8", "a": "23.0", "A": "39", "b": "18.0", "B": "39"})
        self.assertEqual((far["kept"][0]["reason"], far["holdUntil"]),
                         ("price_too_far", self.NOW + 864000 + venue.SETTLE_MARGIN_SEC))
        expired = self.teardown([view(12.34, positions=[self.position(-0.19, expiry=self.NOW - 60)]), view(3)])
        self.assertEqual(expired["holdUntil"], self.NOW - 60 + venue.SETTLE_MARGIN_SEC)

    def test_a_key_is_accepted_only_on_withdraw_and_only_in_its_shape(self):
        key = "copyexit:stop_1-a"
        base = ["withdraw", "--address", WALLET, "--all", "--json"]
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": WALLET}):
            self.assertEqual(venue._args(base + ["--idempotency-key", key])[3], key)
            self.assertEqual(venue._args(base + ["--idempotency-key", "a" * 96])[3], "a" * 96)
            self.assertIsNone(venue._args(base)[3])
            for bad in ("", "a" * 97, "copy exit", "copyexit/1", "k.1", "k\n"):
                with self.assertRaises(rail.Refused, msg=bad):
                    venue._args(base + ["--idempotency-key", bad])
            with self.assertRaises(rail.Refused):
                venue._args(["precheck", "--address", WALLET, "--idempotency-key", key])
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(venue.main(base + ["--idempotency-key", "bad key"]), 1)

    def test_a_solana_wallet_under_a_key_answers_empty_with_nothing_sent(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = venue.main(["withdraw", "--address", "4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T", "--all",
                               "--json", "--idempotency-key", "copyexit:stop_1-a"])
        self.assertEqual(code, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual((out["empty"], out["withdrawalSent"], out["moved"]), (True, 0, []))

    def test_no_hold_until_when_nothing_waits_for_a_date(self):
        self.assertNotIn("holdUntil", self.teardown([view(12.34), view(12.34)]))
        closed = self.teardown([view(12.34, positions=[self.position(-0.19)]), view(12.34)])
        self.assertEqual((closed["moved"][0]["key"], closed["empty"]), (self.NAME, True))
        self.assertNotIn("holdUntil", closed)


@NO_DEPOSITS
class Closing(unittest.TestCase):
    NOW = 1_800_000_000
    NAME = "ETH-20261225-3000-C"
    INST = {**td.Pricing.INST, "instrument_name": NAME, "amount_step": "0.01"}

    def tearDown(self):
        derive.PLATFORM_FEE_RATE = 0.0

    def position(self, size, name=None, expiry=None, value=3.76):
        return {"instrument": name or self.NAME, "size": size, "valueUsd": value,
                "expirySec": self.NOW + 864000 if expiry is None else expiry}

    def ticker(self, mark=19.8, ask="21.1", ask_size="39", bid="18.0", bid_size="39"):
        return {"M": str(mark), "a": ask, "A": ask_size, "b": bid, "B": bid_size}

    def run_all(self, positions, books, answers=None, orders=(), clock=None, views=None):
        calls, booked = [], []
        reads = iter(views or [view(12.34, orders=orders, positions=positions), view(12.34)])
        replies = iter(answers or [])

        def helper(address, *argv, **kw):
            calls.append((argv, kw))
            return (next(replies, {"filled_size": abs(positions[0]["size"]) if positions else 0, "total_cost_usd": 4.1,
                                   "net_usd": 4.1}), None) if argv[0] == "close" else ({}, None)

        def book(name, n):
            booked.append(name)
            result = books[name]
            return result if isinstance(result, tuple) and len(result) == 2 and result[0] is None else (
                (self.INST, result, 2800.0, 0.5), None)

        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), \
                mock.patch.object(venue, "_helper", helper), mock.patch.object(venue, "_book", book):
            out = venue.withdraw(WALLET, True, now=clock or (lambda: self.NOW))
        return out, calls, booked

    def test_a_sold_call_within_the_rule_is_bought_back_between_the_cancel_and_the_withdrawal(self):
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0,
                 "instrument": self.NAME, "limitPricePerUnitUsd": 2}
        out, calls, _ = self.run_all([self.position(-0.19)], {self.NAME: self.ticker()}, orders=[order])
        self.assertEqual([c[0][0] for c in calls], ["cancel", "close", "withdraw"])
        argv = calls[1][0]
        limit = derive.num(derive.floor_to_tick(max(19.8 * 1.1, 19.8 + 1 / 0.19), "0.1"))
        self.assertEqual(argv[argv.index("--max-cost") + 1], repr(limit * 0.19 + 0.5))
        self.assertEqual(limit, 25.0)
        self.assertIn("teardown:%d:close:%s:x" % (self.NOW, self.NAME), argv)
        self.assertEqual(out["moved"][0]["key"], self.NAME)
        self.assertEqual(out["moved"][0]["valueUsd"], 4.1)
        self.assertIsNone(out["moved"][0]["txHash"])
        self.assertEqual(out["kept"], [])

    def test_over_both_limits_it_is_kept_with_the_reason_and_the_expiry(self):
        out, calls, _ = self.run_all([self.position(-1.9)], {self.NAME: self.ticker(ask="23.0")})
        self.assertEqual(calls, [])
        self.assertEqual((out["pending"][0]["key"], out["pending"][0]["valueUsd"]), ("cash", 12.34))
        self.assertIn("once every position is closed", out["pending"][0]["title"])
        [row] = out["kept"]
        self.assertEqual(row["reason"], "price_too_far")
        self.assertIn("ask 23.0 vs mark 19.8: +16%", row["title"])
        self.assertTrue(row["title"].endswith("expires " + account.day(self.NOW + 864000)))
        self.assertLessEqual(len(row["title"]), 200)

    def test_over_ten_percent_but_within_a_dollar_for_the_whole_position_it_closes(self):
        out, calls, _ = self.run_all([self.position(-0.19)], {self.NAME: self.ticker(ask="23.0")})
        self.assertEqual(calls[0][0][0], "close")
        self.assertEqual(out["kept"], [])

    def test_no_ask_or_one_smaller_than_the_position_is_no_counterparty(self):
        for books in (self.ticker(ask="0"), self.ticker(ask_size="0.1"), self.ticker(mark=0)):
            out, calls, _ = self.run_all([self.position(-0.19)], {self.NAME: books})
            self.assertEqual(out["kept"][0]["reason"], "no_counterparty")
            self.assertNotIn("close", [c[0][0] for c in calls])

    def test_a_long_sells_back_with_min_proceeds_and_one_whose_fees_exceed_the_bid_is_kept(self):
        n, name = 0.5, "ETH-20261225-3000-P"
        out, calls, _ = self.run_all([self.position(n, name)], {name: self.ticker(mark=10, bid="9.5", bid_size="3")})
        argv = calls[0][0]
        floor = derive.num(derive.ceil_to_tick(max(min(9.0, 10 - 2.0), 0.1, 0.51 / n), "0.1"))
        self.assertEqual(argv[argv.index("--min-proceeds") + 1], repr(floor * n - 0.5))
        self.assertEqual(out["moved"][0]["key"], name)
        out, calls, _ = self.run_all([self.position(1, name)], {name: self.ticker(mark=0.4, bid="0.3", bid_size="3")})
        self.assertEqual((out["kept"][0]["reason"], [c[0][0] for c in calls]), ("no_counterparty", []))
        self.assertEqual(out["pending"][0]["key"], "cash")
        out, calls, _ = self.run_all([self.position(1, name)], {name: self.ticker(mark=10, bid="6.0", bid_size="3")})
        self.assertEqual(out["kept"][0]["reason"], "price_too_far")

    def test_an_expired_option_is_kept_without_reading_its_book(self):
        out, calls, booked = self.run_all([self.position(-0.19, expiry=self.NOW - 60)], {})
        self.assertEqual(booked, [])
        self.assertEqual(out["kept"][0]["reason"], "position_kept")
        self.assertIn("settles to cash, next run withdraws", out["kept"][0]["title"])

    def test_cash_is_withdrawn_once_when_every_position_closed(self):
        out, calls, _ = self.run_all([self.position(-0.19)], {self.NAME: self.ticker()})
        self.assertEqual([c[0][0] for c in calls], ["close", "withdraw"])
        self.assertEqual(out["pending"][0]["title"], venue.CASH_TITLE)

    def test_cash_closes_nothing_and_reads_no_book(self):
        reads = iter([view(12.34, positions=[self.position(-0.19)]), view(12.34)])
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), \
                mock.patch.object(venue, "_book", side_effect=AssertionError), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: ({}, None)):
            out = venue.withdraw(WALLET, False, now=lambda: self.NOW)
        self.assertEqual(out["kept"][0]["reason"], "position_kept")
        self.assertEqual(out["moved"], [])

    def test_a_refused_close_is_kept_and_the_cash_waits_for_the_next_pass(self):
        calls = []

        def helper(address, *argv, **kw):
            calls.append(argv[0])
            return (None, "derive.py exited 3") if argv[0] == "close" else ({}, None)

        reads = iter([view(12.34, positions=[self.position(-0.19)]), view(12.34)])
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), \
                mock.patch.object(venue, "_book", lambda n, size: ((self.INST, self.ticker(), 2800.0, 0.5), None)), \
                mock.patch.object(venue, "_helper", helper):
            out = venue.withdraw(WALLET, True, now=lambda: self.NOW)
        self.assertEqual(calls, ["close"])
        self.assertEqual(out["kept"][0]["reason"], "close_failed")
        self.assertEqual(out["pending"][0]["title"], venue.CASH_ONCE_TITLE)

    def test_a_partial_fill_is_moved_and_the_remainder_kept(self):
        out, _, _ = self.run_all([self.position(-0.2)], {self.NAME: self.ticker()},
                                 answers=[{"filled_size": 0.12, "total_cost_usd": 2.5}])
        self.assertEqual((out["moved"][0]["valueUsd"], len(out["kept"])), (2.5, 1))
        self.assertEqual(out["kept"][0]["key"], self.NAME)

    def test_shorts_close_before_longs_one_at_a_time(self):
        put = "ETH-20261225-3000-P"
        out, calls, booked = self.run_all([self.position(1, put), self.position(-0.19)],
                                          {self.NAME: self.ticker(), put: self.ticker(mark=10, bid="9.5", bid_size="3")})
        self.assertEqual(booked, [self.NAME, put])

    def test_past_the_close_deadline_what_is_left_is_pending_and_no_subprocess_outlives_the_hard_stop(self):
        times = iter([self.NOW, self.NOW, self.NOW + venue.CLOSE_BY + 1])
        last = [self.NOW + venue.CLOSE_BY + 1]
        clock = lambda: next(times, last[0])
        out, calls, booked = self.run_all([self.position(-0.19)], {self.NAME: self.ticker()}, clock=clock)
        self.assertEqual(booked, [])
        self.assertEqual(out["pending"][0]["key"], self.NAME)
        self.assertIn("close-out continues next run", out["pending"][0]["title"])
        seen = []
        run = lambda cmd, **kw: seen.append(kw["timeout"]) or types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
        with mock.patch.object(venue.subprocess, "run", run):
            venue._helper(WALLET, "withdraw", "--all", timeout=60, deadline=self.NOW + venue.HARD_STOP, now=lambda: self.NOW + 89)
            got, why = venue._helper(WALLET, "withdraw", "--all", timeout=60, deadline=self.NOW + venue.HARD_STOP,
                                     now=lambda: self.NOW + 108)
        self.assertEqual(seen, [venue.HARD_STOP - 89])
        self.assertIsNone(got)
        self.assertIn("no time left", why)

    def test_past_the_budget_after_a_close_there_is_no_re_read_and_no_more_helper_calls(self):
        clock = [self.NOW]
        reads, calls = [], []

        def read(address, signed=False):
            reads.append(1)
            return view(12.34, positions=[self.position(-0.19)])

        def helper(address, *argv, **kw):
            calls.append(argv[0])
            clock[0] = self.NOW + venue.BUDGET + 1
            return {"filled_size": 0.19, "total_cost_usd": 4.1}, None

        with mock.patch.object(venue, "_read", read), mock.patch.object(venue, "_helper", helper), \
                mock.patch.object(venue, "_book", lambda n, size: ((self.INST, self.ticker(), 2800.0, 0.5), None)):
            out = venue.withdraw(WALLET, True, now=lambda: clock[0])
        self.assertEqual((reads, calls), ([1], ["close"]))
        self.assertEqual(out["moved"][0]["key"], self.NAME)
        self.assertEqual(out["pending"][0]["key"], "cash")

    def test_a_close_without_a_filled_size_is_not_reported_moved(self):
        out, _, _ = self.run_all([self.position(-0.19)], {self.NAME: self.ticker()}, answers=[{"total_cost_usd": 4.1}])
        self.assertEqual(out["moved"], [])
        self.assertEqual((out["kept"][0]["reason"], "fill unknown" in out["kept"][0]["title"]), ("close_failed", True))

    def test_the_same_option_in_two_subaccounts_gets_two_keys(self):
        one, two = dict(self.position(-0.19), subaccountId=7), dict(self.position(-0.19), subaccountId=8)
        out, calls, _ = self.run_all([one, two], {self.NAME: self.ticker()})
        keys = [c[0][c[0].index("--idempotency-key") + 1] for c in calls if c[0][0] == "close"]
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2)

    def test_an_option_with_an_order_that_would_not_cancel_is_not_closed_this_run(self):
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0,
                 "instrument": self.NAME, "limitPricePerUnitUsd": 2}
        calls = []

        def helper(address, *argv, **kw):
            calls.append(argv[0])
            return (None, "derive.py exited 3") if argv[0] == "cancel" else ({}, None)

        reads = iter([view(12.34, orders=[order], positions=[self.position(-0.19)]), view(12.34)])
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), mock.patch.object(venue, "_helper", helper), \
                mock.patch.object(venue, "_book", side_effect=AssertionError):
            out = venue.withdraw(WALLET, True, now=lambda: self.NOW)
        self.assertEqual(calls, ["cancel"])
        self.assertIn("an order on it could not be cancelled", [k["title"] for k in out["kept"]][-1])

    def test_a_failed_re_read_after_a_close_keeps_the_rows_and_reports_the_cash_pending(self):
        def reads():
            yield view(12.34, positions=[self.position(-0.19)])
            raise venue.rail.Unreadable("rate limited")

        feed = reads()
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(feed)), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: ({"filled_size": 0.19, "total_cost_usd": 4.1}, None)), \
                mock.patch.object(venue, "_book", lambda n, size: ((self.INST, self.ticker(), 2800.0, 0.5), None)):
            out = venue.withdraw(WALLET, True, now=lambda: self.NOW)
        self.assertEqual(out["moved"][0]["key"], self.NAME)
        self.assertEqual(out["pending"][0]["key"], "cash")

    def test_every_position_title_names_the_option(self):
        out, _, _ = self.run_all([self.position(-1.9)], {self.NAME: self.ticker(ask="23.0")})
        self.assertTrue(out["kept"][0]["title"].startswith("Sold 1.9 " + self.NAME))
        self.assertLessEqual(len(out["kept"][0]["title"]), 200)

    def test_the_bound_is_what_derive_plans_and_an_ask_past_it_is_refused(self):
        for rate in (0.0, 0.005):
            derive.PLATFORM_FEE_RATE = rate
            n, ticker = 0.19, self.ticker()
            ceiling = derive.fee_ceiling_usd(self.INST, 2800.0, 19.8, n)
            flag, bound = venue.fair_close(-n, ticker, "0.1", ceiling, derive.platform_fee_rate())
            self.assertEqual(flag, "--max-cost")
            plan = derive.plan_order(self.INST, ticker, 2800.0, ceiling, "buy", n, max_cost=bound, reduce_only=True)
            self.assertLessEqual(derive.num(plan["limit_price"]), 25.0)
            far = {**ticker, "a": "25.1"}
            with self.assertRaises(derive.NotFilled):
                derive.plan_order(self.INST, far, 2800.0, ceiling, "buy", n, max_cost=bound, reduce_only=True)
            flag, floor = venue.fair_close(n, self.ticker(mark=10, bid="9.5", bid_size="3"), "0.1", ceiling,
                                           derive.platform_fee_rate())
            self.assertEqual(flag, "--min-proceeds")
            plan = derive.plan_order(self.INST, self.ticker(mark=10, bid="9.5", bid_size="3"), 2800.0, ceiling, "sell",
                                     n, net_min=floor, reduce_only=True)
            self.assertGreaterEqual(derive.num(plan["limit_price"]), 8.0)


class InTransit(unittest.TestCase):
    NOW = 1_800_000_000
    LATEST = 20_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(rail, "STATE_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.logs, self.history, self.chain_down, self.blocks, self.history_calls = [], [], False, {}, []
        self.receipts = {}
        quiet = mock.patch.object(transit, "_pending_deposits", lambda a, d, n: [])
        quiet.start()
        self.addCleanup(quiet.stop)

    def chain(self, method, params, deadline, now):
        if self.chain_down:
            raise transit.Failed("rpc down")
        if method == "eth_blockNumber":
            return hex(self.LATEST)
        if method == "eth_getLogs":
            lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
            return [l for l in self.logs if lo <= int(l["blockNumber"], 16) <= hi]
        if method == "eth_getTransactionReceipt":
            return self.receipts.get(params[0])
        return {"timestamp": hex(self.blocks.get(int(params[0], 16), self.NOW))}

    def history_of(self, address):
        self.history_calls.append(address)
        if self.history is None:
            raise transit.Failed("history down")
        return transit.parse_history(self.history)

    def run_it(self, account=True):
        with mock.patch.object(transit, "_chain", self.chain), mock.patch.object(transit, "_history", self.history_of):
            return transit.in_transit(WALLET, lambda: self.NOW, account=account)

    def add(self, amount=25.0, ago=600, op="op-1", block=19_999_000):
        rec = {"id": "r-%s" % op, "amountUsd": amount, "maxFeeUsd": 1.0, "at": self.NOW - ago, "operationId": op,
               "block": block, "scanned": None}
        transit._update(lambda d: d["records"].setdefault(WALLET.lower(), []).append(rec))

    def land(self, usd, block=19_999_500, tx="0xaa"):
        self.logs.append({"blockNumber": hex(block), "data": hex(int(usd * 1e6)), "transactionHash": tx, "logIndex": "0x0"})

    def left(self):
        return [r for r in transit._read()["records"].get(WALLET.lower(), []) if not r.get("deliveredAt")]

    def pending(self, got):
        return round(sum(i["amountUsd"] for i in got["items"] if not i.get("deliveredAt")), 6)

    def receipt(self, tx, usd, to=None, payer=None, status="0x1"):
        pad = lambda a: "0x" + a[2:].lower().rjust(64, "0")
        self.receipts[tx] = {"status": status, "logs": [{
            "address": transit.USDC, "transactionHash": tx, "logIndex": "0x7", "data": hex(int(usd * 1e6)),
            "topics": [transit.TRANSFER_TOPIC, pad(payer or transit.PAYOUT_ADDRESSES[0]), pad(to or WALLET)]}]}

    def test_derive_s_payout_tx_hash_confirmed_on_chain_proves_it_before_any_status(self):
        tx = "0x" + "ab" * 32
        self.add()
        self.history = [{"operation_id": "op-1", "batch_status": "Pending", "amount": "25", "tx_hash": tx}]
        self.receipt(tx, 24.0)
        self.assertEqual(self.pending(self.run_it()), 0.0)
        self.assertEqual(self.left(), [])
        self.assertIn("%s:0x7" % tx, [c["id"] for c in transit._read()["consumed"][WALLET.lower()]])

    def test_a_tx_hash_paying_someone_else_or_the_wrong_amount_or_reverted_proves_nothing(self):
        for i, kw in enumerate(({"to": "0x" + "1" * 40}, {"usd": 3.0}, {"status": "0x0"})):
            tx = "0x" + ("%02x" % i) * 32
            self.receipts, self.history = {}, [{"operation_id": "op-1", "batch_status": "Pending", "amount": "25", "tx_hash": tx}]
            transit._update(lambda d: d["records"].pop(WALLET.lower(), None))
            self.add()
            self.receipt(tx, kw.get("usd", 24.0), to=kw.get("to"), status=kw.get("status", "0x1"))
            self.assertEqual(self.pending(self.run_it()), 25.0, kw)

    def test_two_withdrawals_of_the_same_amount_are_each_proved_by_their_own_tx_hash(self):
        a, b = "0x" + "aa" * 32, "0x" + "bb" * 32
        self.add(op="op-1", ago=900)
        self.add(op="op-2", ago=600)
        self.history = [{"operation_id": "op-1", "batch_status": "Pending", "amount": "25", "tx_hash": a},
                        {"operation_id": "op-2", "batch_status": "Pending", "amount": "25", "tx_hash": b}]
        self.receipt(a, 24.0)
        got = self.run_it()
        self.assertEqual((self.pending(got), [r["operationId"] for r in self.left()]), (25.0, ["op-2"]))
        self.receipt(b, 24.0)
        self.assertEqual(self.pending(self.run_it()), 0.0)

    def test_clear_accepts_a_tx_hash_confirmed_on_chain(self):
        tx = "0x" + "cd" * 32
        self.add()
        self.history = [{"operation_id": "op-1", "batch_status": "Pending", "amount": "25", "tx_hash": tx}]
        self.receipt(tx, 24.5)
        with mock.patch.object(transit, "_chain", self.chain), mock.patch.object(transit, "_history", self.history_of):
            done, why = transit.clear(WALLET, "r-op-1", lambda: self.NOW)
        self.assertEqual((done, self.left()), (True, []))
        self.assertIn("payout transaction", why)

    def test_a_recorded_withdrawal_is_in_transit_until_its_usdc_lands(self):
        self.add()
        got = self.run_it()
        self.assertEqual((got["usd"], got["unreadable"], len(got["items"])), (25.0, None, 1))
        self.LATEST += 40
        self.land(24.5, block=self.LATEST - 5)
        got = self.run_it()
        self.assertEqual((self.pending(got), got["unreadable"], self.left()), (0.0, None, []))

    def test_it_is_scanned_from_the_block_it_was_recorded_in_and_resumes(self):
        self.add(block=19_990_000)
        self.run_it()
        self.assertEqual(self.left()[0]["scanned"], self.LATEST)
        self.LATEST += 100
        self.land(24.5, block=self.LATEST - 5)
        self.assertEqual(self.pending(self.run_it()), 0.0)

    def test_an_old_record_is_still_found_beyond_one_chunk(self):
        self.add(ago=40000, block=19_950_000)
        self.land(24.9, block=19_960_000)
        self.assertEqual(self.pending(self.run_it()), 0.0)

    def test_settled_in_derive_s_history_alone_confirms_it(self):
        self.add()
        self.history = [{"operation_id": "op-1", "batch_status": "Settled", "amount": "25"}]
        self.assertEqual(self.pending(self.run_it()), 0.0)
        self.assertEqual(self.left(), [])

    def test_the_history_is_not_read_when_the_chain_confirms_everything(self):
        self.add()
        self.land(24.5)
        self.run_it()
        self.assertEqual(self.history_calls, [])

    def test_an_amount_outside_the_fee_window_or_before_the_record_does_not_match(self):
        self.add()
        self.land(23.9)
        self.land(25.5, tx="0xbb")
        self.land(25.0, block=18_000_000, tx="0xcc")
        self.assertEqual(self.pending(self.run_it()), 25.0)

    def test_one_transfer_confirms_one_record_across_calls(self):
        self.add(ago=900, op="a")
        self.add(ago=600, op="b")
        self.land(24.8)
        self.assertEqual(self.pending(self.run_it()), 25.0)
        self.assertEqual(self.pending(self.run_it()), 25.0)
        self.assertEqual(len(self.left()), 1)
        self.LATEST += 100
        self.land(24.8, block=self.LATEST - 5, tx="0xdd")
        self.assertEqual(self.pending(self.run_it()), 0.0)

    def test_consumed_transfers_are_pruned_after_a_week(self):
        self.add()
        self.land(24.8)
        self.run_it()
        self.assertEqual(len(transit._read()["consumed"][WALLET.lower()]), 1)
        later = lambda: self.NOW + 8 * 86400
        transit._apply(WALLET.lower(), set(), set(), {}, set(), later)
        self.assertEqual(transit._read()["consumed"], {})

    def test_an_error_status_is_unreadable_and_names_the_amount(self):
        self.add()
        self.history = [{"operation_id": "op-1", "batch_status": "RejectedError"}]
        got = self.run_it()
        self.assertIn("Derive withdrawal of $25.00 failed (status RejectedError); check Derive", got["unreadable"])

    def test_unconfirmed_after_an_hour_is_unreadable(self):
        self.add(ago=3700)
        got = self.run_it()
        self.assertIn("not seen on Ethereum after 1 h", got["unreadable"])
        self.assertIn("$25.00 sent at", got["unreadable"])

    def test_both_sources_failing_with_records_is_unreadable_never_zero(self):
        self.add()
        self.chain_down, self.history = True, None
        got = self.run_it()
        self.assertIsNotNone(got["unreadable"])
        self.assertEqual(got["usd"], 25.0)

    def test_without_a_ledger_a_pending_history_entry_counts(self):
        self.history = [{"operation_id": "x", "batch_status": "Pending", "amount": "12.5", "timestamp": self.NOW - 100},
                        {"operation_id": "y", "batch_status": "Settled", "amount": "7", "timestamp": self.NOW - 100},
                        {"operation_id": "z", "batch_status": "SigError", "amount": "9", "timestamp": self.NOW - 100},
                        {"operation_id": "w", "batch_status": "Pending", "amount": "3", "timestamp": self.NOW - 90000}]
        got = self.run_it()
        self.assertEqual((got["usd"], got["unreadable"]), (12.5, None))

    def test_without_a_ledger_and_nothing_pending_it_is_zero(self):
        self.history = [{"operation_id": "y", "batch_status": "Settled", "amount": "7", "timestamp": self.NOW - 100}]
        self.assertEqual(self.run_it(), {"usd": 0.0, "items": [], "unreadable": None})

    def test_without_a_ledger_an_unreadable_history_is_unreadable_but_only_for_a_wallet_with_an_account(self):
        self.history = None
        self.assertIn("can't check Derive withdrawals", self.run_it()["unreadable"])
        self.history_calls.clear()
        self.assertEqual(self.run_it(account=False), {"usd": 0.0, "items": [], "unreadable": None})
        self.assertEqual(self.history_calls, [])

    def test_history_rows_are_read_tolerantly(self):
        rows = transit.parse_history({"events": [{"op_uuid": "a", "status": "Pending", "amount_usd": "3", "timestamp_ms": 1.8e12,
                                                  "tx_hash": "0xAB"}]})
        self.assertEqual(rows, [{"op": "a", "status": "Pending", "amount": 3.0, "tx": "0xab", "at": 1.8e9}])
        self.assertEqual(transit.parse_history({"nothing": 1}), [])

    def test_clear_needs_proof_and_removes_a_record_with_it(self):
        self.add()
        with mock.patch.object(transit, "_chain", self.chain), mock.patch.object(transit, "_history", self.history_of):
            self.history = []
            self.assertFalse(transit.clear(WALLET, "r-op-1", lambda: self.NOW)[0])
            self.assertEqual(len(self.left()), 1)
            self.land(24.5)
            self.assertTrue(transit.clear(WALLET, "r-op-1", lambda: self.NOW)[0])
            self.assertEqual(self.left(), [])

    def test_clear_accepts_a_settled_history(self):
        self.add()
        self.history = [{"operation_id": "op-1", "batch_status": "Settled"}]
        with mock.patch.object(transit, "_chain", self.chain), mock.patch.object(transit, "_history", self.history_of):
            self.assertTrue(transit.clear(WALLET, "r-op-1", lambda: self.NOW)[0])

    def test_the_ledger_follows_the_skill_data_dir_so_every_home_shares_it(self):
        with mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": self.tmp.name + "/data"}):
            self.assertEqual(transit._path(), self.tmp.name + "/data/derive-xyz/withdrawals.json")

    def test_concurrent_writers_lose_no_record(self):
        import threading
        threads = [threading.Thread(target=lambda i=i: self.add(op="t%d" % i)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(self.left()), 8)

    def test_precheck_reports_what_is_in_transit_and_blocks_on_unreadable(self):
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: view(0)), mock.patch.object(
                venue.transit, "in_transit", lambda a, n, account=True, deadline=None: {
                    "usd": 25.0, "items": [{"amountUsd": 25.0, "at": self.NOW - 60, "id": "r"}], "unreadable": None}):
            self.assertEqual(venue.precheck(WALLET)["inTransitUsd"], 25.0)
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: view(0)), mock.patch.object(
                venue.transit, "in_transit", lambda a, n, account=True, deadline=None: {"usd": 0, "items": [], "unreadable": "stuck"}):
            out = venue.precheck(WALLET)
        self.assertEqual((out["readable"], out["reason"]), (False, "stuck"))


class DepositsInTransit(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(rail, "STATE_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.pending, self.actions, self.reads = [], {}, []

    def entry(self, status, usd, action_id=None, at=None, **extra):
        return {"action_id": action_id, "action_type": "Deposit", "asset": "0x57B03E14d409ADC7fAb6CFc44b5886CAD2D5f02b",
                "amount": str(int(usd * 1e6)), "status": status, "below_min_deposit": False, "deposit_type": "standard",
                "manager_id": 0, "subaccount_id": 7, "timestamp": (at or self.NOW - 300) * 1000,
                "updated_at_ms": (at or self.NOW - 300) * 1000, "tx_hash": "0x" + "ee" * 32, **extra}

    def pending_of(self, address, deadline, now):
        self.reads.append(address)
        if isinstance(self.pending, Exception):
            raise self.pending
        return self.pending

    def run_it(self, account=True):
        with mock.patch.object(transit, "_pending_deposits", self.pending_of), \
                mock.patch.object(transit, "_applied_actions", lambda since, d, n: self.actions), \
                mock.patch.object(transit, "_history", lambda a: []):
            return transit.in_transit(WALLET, lambda: self.NOW, account=account)

    def test_a_deposit_at_the_deposit_address_not_yet_credited_is_in_transit(self):
        self.pending = [self.entry("detected", 25.0), self.entry("confirmed", 40.0, action_id=9)]
        self.actions = {9: "instant_fallback"}
        got = self.run_it()
        self.assertEqual((got["usd"], got["unreadable"]), (65.0, None))
        self.assertEqual([i["kind"] for i in got["items"]], ["deposit", "deposit"])

    def test_a_credited_deposit_derive_still_lists_counts_nothing(self):
        self.pending = [self.entry("confirmed", 151.896772, action_id=14289), self.entry("reverted", 9.0),
                        self.entry("pending", 12.0, below_min_deposit=True)]
        self.actions = {14289: "applied"}
        self.assertEqual(self.run_it()["usd"], 0.0)

    def test_deposits_under_the_minimum_are_held_not_in_transit(self):
        self.pending = [self.entry("below_min", 3.0), self.entry("confirmed", 2.0, action_id=4, below_min_deposit=True)]
        got = self.run_it()
        self.assertEqual(got["usd"], 0.0)
        with mock.patch.object(venue.transit, "in_transit", lambda a, n, account=True, deadline=None: got):
            out = venue.close_out(WALLET, None, now=lambda: self.NOW)
        self.assertEqual([(h["key"], h["valueUsd"]) for h in out["held"]],
                         [("deposit_below_minimum", 3.0), ("deposit_forfeited", 2.0)])

    def test_a_status_this_skill_does_not_know_is_unreadable_never_zero(self):
        self.pending = [self.entry("settling", 25.0)]
        got = self.run_it()
        self.assertIn("does not know (settling)", got["unreadable"])
        self.pending = [self.entry("reverted", 25.0), self.entry("bridging", 25.0)]
        self.assertEqual((self.run_it()["usd"], self.run_it()["unreadable"]), (0.0, None))

    def test_action_id_zero_is_still_looked_up(self):
        self.pending = [self.entry("confirmed", 25.0, action_id=0)]
        self.actions = {0: "applied"}
        self.assertEqual(self.run_it()["usd"], 0.0)

    def test_the_note_is_renewed_while_a_deposit_is_still_waiting(self):
        transit.note_deposit(WALLET, lambda: self.NOW - transit.DEPOSIT_RECENT_SEC + 60)
        self.pending = [self.entry("detected", 25.0)]
        self.run_it(account=False)
        self.assertTrue(transit.deposit_recent(WALLET, lambda: self.NOW + transit.DEPOSIT_RECENT_SEC - 60))

    def test_withdrawals_and_deposits_share_the_caller_s_deadline(self):
        seen = []
        with mock.patch.object(transit, "withdrawals_in_transit",
                               lambda a, n, account, deadline: seen.append(deadline) or {"usd": 0.0, "items": [], "unreadable": None}), \
                mock.patch.object(transit, "deposits_in_transit",
                                  lambda a, n, deadline: seen.append(deadline) or {"usd": 0.0, "items": [], "unreadable": None, "held": []}):
            transit.in_transit(WALLET, lambda: self.NOW, account=True, deadline=self.NOW + 7)
        self.assertEqual(seen, [self.NOW + 7, self.NOW + 7])

    def test_a_failed_read_is_unreadable_never_zero(self):
        self.pending = transit.Failed("Derive down")
        got = self.run_it()
        self.assertIn("can't check Derive deposits", got["unreadable"])
        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: view(0)), mock.patch.object(
                venue.transit, "in_transit", lambda a, n, account=True, deadline=None: got):
            self.assertFalse(venue.precheck(WALLET)["readable"])

    def test_an_unpriced_asset_still_on_its_way_is_unreadable(self):
        self.pending = [self.entry("pending", 1.0, asset="0x" + "12" * 20)]
        self.assertIn("cannot price", self.run_it()["unreadable"])

    def test_read_only_for_a_wallet_with_an_account_or_a_recent_deposit(self):
        self.assertEqual(self.run_it(account=False)["usd"], 0.0)
        self.assertEqual(self.reads, [])
        transit.note_deposit(WALLET, lambda: self.NOW - 60)
        self.pending = [self.entry("detected", 25.0)]
        self.assertEqual(self.run_it(account=False)["usd"], 25.0)
        transit.note_deposit(WALLET, lambda: self.NOW - transit.DEPOSIT_RECENT_SEC - 1)
        self.reads.clear()
        self.run_it(account=False)
        self.assertEqual(self.reads, [])

    def test_the_wire_shapes_derive_answers(self):
        calls = []

        def http_json(url, body=None, headers=None, not_found=None, timeout=20):
            calls.append((url, body))
            if url.endswith("get_pending_deposits"):
                return {"result": {"wallet": WALLET, "pending_deposits": [self.entry("confirmed", 5.0, action_id=3)]}}
            return {"result": {"actions": [{"action_id": 3, "status": "applied"}],
                               "pagination": {"num_pages": 1, "count": 1}}}

        with mock.patch.object(transit.rail, "http_json", http_json):
            got = transit.deposits_in_transit(WALLET, lambda: self.NOW)
        self.assertEqual(got["usd"], 0.0)
        self.assertEqual(calls[0], ("https://api.derive.xyz/v3/public/get_pending_deposits", {"wallet": WALLET}))
        self.assertEqual(calls[1][1]["page"], 1)


class Moves(unittest.TestCase):
    NOW = 1_800_000_000
    LATEST = 20_000_000
    TX = "0x" + "ab" * 32
    LANDED_TX = "0x" + "cd" * 32
    DEPOSIT_TX = "0x" + "ee" * 32
    DEPOSIT_TO = "0x" + "d0" * 20
    KEY = "deposit:svc:0"
    FIRST = {"chainId": 1, "token": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "balance": 10.3,
             "at": "2027-01-15T07:49:59+00:00"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(rail, "STATE_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.logs, self.blocks, self.history, self.pending = [], {}, [], []
        self.balance, self.balance_down, self.clock, self.actions = 10.3, False, self.NOW, {}

    def chain(self, method, params, deadline, now):
        if method == "eth_blockNumber":
            return hex(self.LATEST)
        if method == "eth_getLogs":
            lo, hi = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
            return [l for l in self.logs if lo <= int(l["blockNumber"], 16) <= hi]
        if method == "eth_getTransactionReceipt":
            return None
        if method == "eth_call":
            if self.balance_down:
                raise transit.Failed("rpc down")
            return hex(int(self.balance * 1e6))
        return {"timestamp": hex(self.blocks.get(int(params[0], 16), self.NOW))}

    def patched(self):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(transit, "_chain", self.chain))
        stack.enter_context(mock.patch.object(transit, "_history", lambda a: transit.parse_history(self.history)))
        stack.enter_context(mock.patch.object(transit, "_pending_deposits", lambda a, d, n: self.pending))
        stack.enter_context(mock.patch.object(transit, "_applied_actions", lambda since, d, n: self.actions))
        stack.enter_context(mock.patch.object(transit, "landing", REAL_LANDING))
        stack.enter_context(mock.patch.object(venue, "_read", lambda address, before=None, signed=False: before(False, False)))
        return stack

    def close_out(self):
        with self.patched():
            return venue.close_out(WALLET, None, now=lambda: self.clock)

    def precheck(self):
        with self.patched():
            return venue.precheck(WALLET, now=lambda: self.clock)

    def withdrawal(self, amount=25.0, ago=600, baseline=True):
        rec = {"id": "r-op-1", "amountUsd": amount, "maxFeeUsd": 1.0, "at": self.NOW - ago, "operationId": "op-1",
               "block": 19_999_000, "scanned": None}
        if baseline:
            rec["wallet"] = {"balance": 10.3, "at": self.NOW - ago - 1}
        transit._update(lambda d: d["records"].setdefault(WALLET.lower(), []).append(rec))
        self.history = [{"operation_id": "op-1", "batch_status": "Pending", "amount": str(amount), "tx_hash": self.TX}]

    def deposit(self, usd, sent=25.0, trade_id="trade-77"):
        transit.note_deposit(WALLET, lambda: self.NOW - 900, send={"key": self.KEY, "usd": sent, "chainId": 1,
                                                                 "address": self.DEPOSIT_TO})
        if trade_id:
            self.assertTrue(transit.note_trade(WALLET, self.KEY, trade_id, lambda: self.NOW - 890))
        self.pending = [{"action_id": None, "asset": transit.DEPOSIT_USDC, "amount": str(int(usd * 1e6)),
                         "status": "detected", "below_min_deposit": False, "timestamp": (self.NOW - 300) * 1000,
                         "tx_hash": self.DEPOSIT_TX}]

    def test_a_pending_withdrawal_is_an_out_move_with_the_wallet_read_after_it(self):
        self.withdrawal()
        out = self.close_out()
        self.assertEqual(out["moves"], [{
            "id": "wd:r-op-1", "dir": "out", "usd": 25.0, "startedAt": "2027-01-15T07:50:00+00:00", "maxFeeUsd": 1.0,
            "txHash": self.TX, "wallet": {"chainId": 1, "token": transit.USDC, "balance": 10.3,
                                          "at": "2027-01-15T07:49:59+00:00"}}])
        self.assertEqual((out["inTransitUsd"], out["landing"]["balance"]), (25.0, 10.3))
        self.assertEqual(out["moves"][0]["maxFeeUsd"], float(derive.WITHDRAW_MAX_FEE_USD))

    def test_a_landed_withdrawal_stays_delivered_for_30_minutes_then_is_dropped(self):
        self.withdrawal()
        self.close_out()
        self.LATEST += 40
        self.logs.append({"blockNumber": hex(self.LATEST - 5), "data": hex(int(24.5 * 1e6)),
                          "transactionHash": self.LANDED_TX, "logIndex": "0x0"})
        self.blocks[self.LATEST - 5] = self.NOW - 120
        self.balance = 34.8
        self.clock = self.NOW + 60
        out = self.close_out()
        move = out["moves"][0]
        self.assertEqual(move, {"id": "wd:r-op-1", "dir": "out", "usd": 25.0, "startedAt": "2027-01-15T07:50:00+00:00",
                                "maxFeeUsd": 1.0, "txHash": self.LANDED_TX, "deliveredAt": "2027-01-15T07:58:00+00:00",
                                "wallet": self.FIRST})
        self.assertEqual(out["inTransitUsd"], 0)
        self.assertNotIn("landing", out)
        self.assertEqual({s["key"]: s["state"] for s in out["steps"]}["withdraw"], "skipped")
        self.clock = self.NOW + 1500
        later = self.close_out()["moves"][0]
        self.assertEqual((later["deliveredAt"], later["wallet"]), ("2027-01-15T07:58:00+00:00", self.FIRST))
        self.clock = self.NOW + 1700
        out = self.close_out()
        self.assertEqual((out["moves"], out["inTransitUsd"]), ([], 0))
        self.assertEqual(transit._read()["records"], {})

    def test_a_pending_deposit_is_an_in_move_with_the_trade_that_sent_it(self):
        self.deposit(24.8)
        out = self.close_out()
        self.assertEqual(out["moves"], [{"id": "dep:" + self.DEPOSIT_TX, "dir": "in", "usd": 24.8,
                                         "startedAt": "2027-01-15T07:55:00+00:00", "txHash": self.DEPOSIT_TX,
                                         "tradeId": "trade-77"}])
        self.assertEqual(out["depositTo"], [{"chainId": 1, "address": self.DEPOSIT_TO}])
        self.assertNotIn("wallet", out["moves"][0])

    def credit(self, ago=60):
        self.pending = [dict(self.pending[0], status="confirmed", action_id=9)]
        self.actions = {9: {"status": "applied", "at": self.NOW - ago}}

    def test_a_credited_deposit_stays_listed_delivered_for_30_minutes_out_of_in_transit(self):
        self.deposit(24.8)
        self.assertNotIn("deliveredAt", self.close_out()["moves"][0])
        self.credit()
        out = self.close_out()
        self.assertEqual(out["moves"], [{"id": "dep:" + self.DEPOSIT_TX, "dir": "in", "usd": 24.8,
                                         "startedAt": "2027-01-15T07:55:00+00:00", "txHash": self.DEPOSIT_TX,
                                         "tradeId": "trade-77", "deliveredAt": "2027-01-15T07:59:00+00:00"}])
        self.assertEqual(out["inTransitUsd"], 0)
        self.assertNotIn("landing", out)
        self.assertEqual({s["key"]: s["state"] for s in out["steps"]}["withdraw"], "skipped")
        self.clock = self.NOW + 1739
        self.assertEqual(self.close_out()["moves"][0]["deliveredAt"], "2027-01-15T07:59:00+00:00")
        self.clock = self.NOW + 1740
        self.assertEqual((self.close_out()["moves"], self.close_out()["inTransitUsd"]), ([], 0))

    def test_a_deposit_credited_before_it_was_ever_seen_pending_is_listed_delivered(self):
        self.deposit(24.8)
        self.credit(ago=600)
        out = self.precheck()
        self.assertEqual((out["moves"][0]["deliveredAt"], out["moves"][0]["tradeId"], out["inTransitUsd"]),
                         ("2027-01-15T07:50:00+00:00", "trade-77", 0))
        self.assertLessEqual(out["moves"][0]["startedAt"], out["moves"][0]["deliveredAt"])
        self.assertEqual(out["moves"], self.close_out()["moves"])
        self.actions = {9: "applied"}
        self.assertEqual(self.close_out()["moves"], [])

    def test_the_credit_time_is_the_applied_action_s_update(self):
        body = {"result": {"actions": [{"action_id": 9, "status": "applied", "updated_at": 1796976134428}],
                           "pagination": {"num_pages": 1}}}
        with mock.patch.object(transit.rail, "http_json", lambda *a, **k: body):
            got = transit._applied_actions(0, self.NOW + 20, lambda: self.NOW)
        self.assertEqual(got, {9: {"status": "applied", "at": 1796976134.428}})

    def own_send(self, usd=24.8, tx=DEPOSIT_TX, ago=60):
        send = {"key": "ot:x:deposit", "usd": usd, "chainId": 1, "address": self.DEPOSIT_TO,
                "wallet": {"balance": 30.0, "at": self.NOW - ago - 5}}
        if tx:
            send["txHash"] = tx
        transit.note_deposit(WALLET, lambda: self.NOW - ago, send=send)

    def derive_lists(self, usd=24.8, tx=DEPOSIT_TX):
        self.pending = [{"action_id": None, "asset": transit.DEPOSIT_USDC, "amount": str(int(usd * 1e6)),
                         "status": "detected", "below_min_deposit": False, "timestamp": (self.NOW - 30) * 1000,
                         "tx_hash": tx}]

    def test_its_own_send_is_an_in_move_from_the_send_with_the_wallet_read_before_it(self):
        self.own_send()
        out = self.close_out()
        baseline = {"chainId": 1, "token": transit.USDC, "balance": 30.0, "at": "2027-01-15T07:58:55+00:00"}
        self.assertEqual(out["moves"], [{"id": "dep:" + self.DEPOSIT_TX, "dir": "in", "usd": 24.8,
                                         "startedAt": "2027-01-15T07:59:00+00:00", "txHash": self.DEPOSIT_TX,
                                         "wallet": baseline}])
        self.assertEqual(out["inTransitUsd"], 24.8)
        # Derive lists it: its row stands for the send, one move under the same id, never two.
        self.derive_lists()
        out = self.close_out()
        self.assertEqual([(m["id"], m["usd"], m["wallet"]) for m in out["moves"]],
                         [("dep:" + self.DEPOSIT_TX, 24.8, baseline)])
        self.assertEqual(out["inTransitUsd"], 24.8)

    def test_its_own_send_without_a_hash_is_matched_by_amount_and_time(self):
        self.own_send(tx=None)
        self.assertEqual(self.close_out()["inTransitUsd"], 24.8)
        self.derive_lists(usd=24.8)
        out = self.close_out()
        self.assertEqual((len(out["moves"]), out["inTransitUsd"]), (1, 24.8))

    def test_its_own_send_derive_never_lists_is_dropped_after_30_minutes(self):
        self.own_send()
        self.clock = self.NOW - 60 + transit.OWN_SEND_LIST_SEC
        self.assertEqual(len(self.close_out()["moves"]), 1)
        self.clock += 1
        self.assertEqual(self.close_out()["moves"], [])

    def test_a_credited_deposit_is_no_longer_listed_as_landing(self):
        self.deposit(24.8)
        with self.patched():
            self.assertTrue(derive.deposit_listed(WALLET))
            self.credit()
            self.assertFalse(derive.deposit_listed(WALLET))

    def test_a_deposit_no_trade_explains_carries_no_trade_id(self):
        self.deposit(5.0)
        self.assertNotIn("tradeId", self.close_out()["moves"][0])
        self.deposit(24.8, trade_id=None)
        self.assertNotIn("tradeId", self.close_out()["moves"][0])
        self.assertFalse(transit.note_trade(WALLET, "other:key", "t-9", lambda: self.NOW))

    def test_in_transit_is_the_sum_of_the_moves_and_precheck_agrees_with_close_out(self):
        self.withdrawal(amount=12.345)
        self.deposit(24.8)
        full, pre = self.close_out(), self.precheck()
        self.assertEqual([m["dir"] for m in full["moves"]], ["out", "in"])
        self.assertEqual(full["inTransitUsd"], round(sum(m["usd"] for m in full["moves"]), 2))
        self.assertEqual(full["inTransitUsd"], 37.15)
        self.assertEqual(len({m["id"] for m in full["moves"]}), 2)
        for k in ("moves", "inTransitUsd", "depositTo", "landing", "steps"):
            self.assertEqual(pre[k], full[k], k)

    def test_a_failed_balance_read_leaves_out_only_the_wallet(self):
        self.withdrawal(baseline=False)
        self.balance_down = True
        out = self.close_out()
        self.assertNotIn("wallet", out["moves"][0])
        self.assertEqual((out["moves"][0]["id"], out["moves"][0]["txHash"], out["inTransitUsd"]), ("wd:r-op-1", self.TX, 25.0))
        self.assertNotIn("landing", out)

    def test_a_reading_taken_after_the_withdrawal_started_is_never_its_baseline(self):
        self.withdrawal(baseline=False)
        out = self.close_out()
        self.assertNotIn("wallet", out["moves"][0])
        self.assertEqual(out["landing"]["balance"], 10.3)
        self.assertNotIn("wallet", transit._read()["records"][WALLET.lower()][0])
        transit.note_baseline(WALLET, "r-op-1", 10.3, self.NOW)
        self.assertNotIn("wallet", transit._read()["records"][WALLET.lower()][0])
        self.assertTrue(transit.note_baseline(WALLET, "r-op-1", 9.0, self.NOW - 700))
        self.assertEqual(transit._read()["records"][WALLET.lower()][0]["wallet"], {"balance": 9.0, "at": self.NOW - 700})

    def test_begin_stores_the_wallet_balance_read_before_the_withdrawal_as_its_baseline(self):
        with self.patched():
            rid = transit.begin(WALLET, 25.0, 1.0, now=lambda: self.NOW)
        [rec] = transit._read()["records"][WALLET.lower()]
        self.assertEqual(rec["id"], rid)
        self.assertEqual(rec["wallet"], {"balance": 10.3, "at": self.NOW})
        self.assertLessEqual(rec["wallet"]["at"], rec["at"])

    def test_begin_without_a_balance_reading_starts_nothing(self):
        self.balance_down = True
        with self.patched(), self.assertRaisesRegex(rail.Unreadable, "nothing was withdrawn"):
            transit.begin(WALLET, 25.0, 1.0, now=lambda: self.NOW)
        self.assertEqual(transit._read()["records"].get(WALLET.lower(), []), [])

    def test_the_baseline_is_the_first_reading_even_once_a_later_one_holds_the_landed_money(self):
        self.withdrawal()
        self.assertEqual(self.close_out()["moves"][0]["wallet"], self.FIRST)
        self.balance, self.clock = 34.8, self.NOW + 60
        out = self.close_out()
        self.assertEqual((out["moves"][0]["wallet"], out["landing"]["balance"]), (self.FIRST, 34.8))
        self.assertEqual(transit._read()["records"][WALLET.lower()][0]["wallet"], {"balance": 10.3, "at": self.NOW - 601})

    def test_in_transit_leaves_out_delivered_moves_and_the_withdraw_step_matches_it(self):
        self.withdrawal()
        self.close_out()
        rec = {"id": "r-op-2", "amountUsd": 7.5, "maxFeeUsd": 1.0, "at": self.NOW - 60, "operationId": "op-2",
               "block": 19_999_900, "scanned": None}
        transit._update(lambda d: d["records"][WALLET.lower()].append(rec))
        self.history.append({"operation_id": "op-2", "batch_status": "Pending", "amount": "7.5"})
        self.LATEST += 40
        self.logs.append({"blockNumber": hex(self.LATEST - 5), "data": hex(int(24.5 * 1e6)),
                          "transactionHash": self.LANDED_TX, "logIndex": "0x0"})
        self.clock = self.NOW + 60
        full, pre = self.close_out(), self.precheck()
        undelivered = [m for m in full["moves"] if not m.get("deliveredAt")]
        self.assertEqual([m["id"] for m in full["moves"]], ["wd:r-op-1", "wd:r-op-2"])
        self.assertEqual((full["inTransitUsd"], round(sum(m["usd"] for m in undelivered), 2)), (7.5, 7.5))
        self.assertEqual((pre["inTransitUsd"], pre["moves"]), (7.5, full["moves"]))
        withdraw = {s["key"]: s for s in pre["steps"]}["withdraw"]
        self.assertEqual((withdraw["state"], withdraw["usd"]), ("current", 7.5))

    def test_the_cli_notes_a_duty_s_deposit_trade(self):
        transit.note_deposit(WALLET, send={"key": self.KEY, "usd": 25.0, "chainId": 1, "address": self.DEPOSIT_TO})
        with mock.patch.object(rail, "IN_DUTY", False), mock.patch.object(rail, "AUTO_EXECUTE", False), \
                mock.patch.dict(rail.WALLET, {"override": None}), \
                contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()):
            code = derive.main(["deposit-sent", "--idempotency-key", self.KEY, "--trade-id", "trade-77",
                                "--wallet", WALLET, "--auto-execute"])
        self.assertEqual((code, json.loads(printed.getvalue())["tradeId"]), (0, "trade-77"))
        self.assertEqual(transit._read()["sends"][WALLET.lower()][0]["tradeId"], "trade-77")
        with mock.patch.object(rail, "IN_DUTY", False), mock.patch.object(rail, "AUTO_EXECUTE", False), \
                mock.patch.dict(rail.WALLET, {"override": None}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(derive.main(["deposit-sent", "--idempotency-key", self.KEY, "--trade-id", "bad id!",
                                          "--wallet", WALLET, "--auto-execute"]), 2)


class ReadOrder(unittest.TestCase):
    NOW = 1_800_000_000

    def credited_between_reads(self):
        state = {"credited": False}

        def moving(address, now, account=True, deadline=None):
            usd = 0.0 if state["credited"] else 25.0
            items = [] if state["credited"] else [{"kind": "deposit", "amountUsd": 25.0, "at": self.NOW - 60}]
            return {"usd": usd, "items": items, "unreadable": None}

        def credit_then_view(*a, **k):
            state["credited"] = True
            return {"account": {"exists": True, "freeForNewPutsUsd": 25.0, "positions": [], "openOrders": [],
                                "usdc": 25.0, "worthUsd": 25.0, "accounts": []}}
        return moving, credit_then_view

    def test_precheck_reads_money_in_transit_before_the_account(self):
        moving, view = self.credited_between_reads()
        with mock.patch.object(venue.portfolio, "read_only", lambda: None), \
                mock.patch.object(venue.account, "derive_subaccount_ids", lambda a: [7]), \
                mock.patch.object(venue, "keyless", lambda a: False), \
                mock.patch.object(venue.account, "read_derive", view), \
                mock.patch.object(venue.transit, "in_transit", moving):
            out = venue.precheck(WALLET, now=lambda: self.NOW)
        self.assertEqual((out["freeUsd"], out["inTransitUsd"]), (25.0, 25.0))

    def test_the_portfolio_stamps_checked_at_after_both_reads_and_the_delivered_moves_precede_it(self):
        moving = lambda address, now, account=True, deadline=None: {
            "usd": 25.0, "unreadable": None,
            "items": [{"kind": "deposit", "amountUsd": 25.0, "at": self.NOW - 60, "deliveredAt": self.NOW - 30}]}
        view = lambda *a, **k: {"account": {"exists": True, "freeForNewPutsUsd": 25.0, "positions": [],
                                            "openOrders": [], "usdc": 25.0, "worthUsd": 25.0, "accounts": []}}
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio, "_login", lambda a: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: [7]), \
                mock.patch.object(portfolio.account, "read_derive", view), \
                mock.patch.object(portfolio, "venue_inputs", lambda *a: ([], [])), \
                mock.patch.object(portfolio.time, "time", lambda: self.NOW + 5), \
                mock.patch.object(venue.transit, "in_transit", moving):
            out = portfolio.read(WALLET)
        self.assertEqual(out["checkedAt"], venue._iso(self.NOW + 5))
        [move] = out["closeOut"]["moves"]
        self.assertLessEqual(move["deliveredAt"], out["checkedAt"])
        self.assertEqual((out["closeOut"]["freeUsd"], out["closeOut"]["inTransitUsd"]), (25.0, 0))

    def test_the_portfolio_reads_money_in_transit_before_the_account(self):
        moving, view = self.credited_between_reads()
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio, "_login", lambda a: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: [7]), \
                mock.patch.object(portfolio.account, "read_derive", view), \
                mock.patch.object(portfolio, "venue_inputs", lambda *a: ([], [])), \
                mock.patch.object(venue.transit, "in_transit", moving):
            out = portfolio.read(WALLET)
        self.assertEqual((out["closeOut"]["freeUsd"], out["closeOut"]["inTransitUsd"]), (25.0, 25.0))


class CloseOutSteps(unittest.TestCase):
    NOW = 1_800_000_000
    QUIET = {"usd": 0.0, "items": [], "unreadable": None}

    def steps(self, view_, moving=None, book=None):
        with mock.patch.object(venue.transit, "in_transit", lambda a, n, account=True, deadline=None: moving or self.QUIET), \
                mock.patch.object(venue, "_book", book or (lambda n, s: (None, ("not_closable", "no book")))):
            return {s["key"]: s for s in venue.close_out(WALLET, view_, now=lambda: self.NOW)["steps"]}

    def test_nothing_to_do_reports_every_step_skipped_in_withdraw_all_order(self):
        with mock.patch.object(venue.transit, "in_transit", lambda a, n, account=True, deadline=None: self.QUIET):
            out = venue.close_out(WALLET, None, now=lambda: self.NOW)
        self.assertEqual([(s["key"], s["state"]) for s in out["steps"]],
                         [("cancel_orders", "skipped"), ("close_positions", "skipped"), ("withdraw", "skipped")])

    def test_orders_come_first_and_the_rest_waits(self):
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0, "status": "open",
                 "reduceOnly": False, "instrument": "ETH-20271225-3000-C", "limitPricePerUnitUsd": 2}
        got = self.steps(view(50, orders=[order, dict(order, orderId="o-2")]))
        self.assertEqual((got["cancel_orders"]["state"], got["cancel_orders"]["count"]), ("current", 2))
        self.assertEqual((got["withdraw"]["state"], got["withdraw"]["usd"]), ("pending", 50.0))

    def test_a_held_position_carries_its_reason_and_hold(self):
        far = {"instrument": "ETH-20271225-3000-C", "size": -1, "valueUsd": -20.0, "markPerUnitUsd": 20.0,
               "expirySec": self.NOW + 86400}
        book = lambda n, s: ((CloseOut.INST, {"M": "20", "a": "40", "A": "5", "b": "1", "B": "5"}, 2800.0, 0.5), None)
        got = self.steps(view(10, positions=[far]), book=book)
        close = got["close_positions"]
        self.assertEqual((close["state"], close["count"], close["reason"]), ("current", 1, "price_too_far"))
        self.assertEqual(close["holdUntil"], "2027-01-16T08:00:00+00:00")
        self.assertEqual(got["withdraw"]["state"], "pending")
        thin = self.steps(view(10, positions=[far]))
        self.assertEqual(thin["close_positions"]["reason"], "no_counterparty")

    def test_an_open_withdrawal_is_the_current_step_since_its_record(self):
        moving = {"usd": 25.0, "unreadable": None,
                  "items": [{"amountUsd": 25.0, "at": self.NOW - 600, "operationId": "op", "id": "r"},
                            {"kind": "deposit", "amountUsd": 5.0, "at": self.NOW - 60}]}
        got = self.steps(view(0), moving)
        self.assertEqual((got["withdraw"]["state"], got["withdraw"]["usd"]), ("current", 25.0))
        got = self.steps(view(8), moving)
        self.assertEqual(got["withdraw"]["usd"], 33.0)
        self.assertEqual(got["withdraw"]["since"], "2027-01-15T07:50:00+00:00")

    def test_dust_skips_the_withdrawal_with_its_reason(self):
        got = self.steps(view(0.5))
        self.assertEqual((got["withdraw"]["state"], got["withdraw"]["reason"]), ("skipped", "below_minimum"))


@NO_DEPOSITS
class CloseOut(unittest.TestCase):
    NOW = 1_800_000_000
    WITHDRAWING = {"usd": 25.0, "items": [{"amountUsd": 25.0, "at": NOW - 600, "operationId": "op", "id": "r"}],
                   "unreadable": None}
    NAME = "ETH-20261225-3000-C"
    LATER = "ETH-20271225-3000-P"
    INST = {**td.Pricing.INST, "instrument_name": NAME, "amount_step": "0.01"}
    QUIET = {"usd": 0.0, "items": [], "unreadable": None}

    def tearDown(self):
        derive.PLATFORM_FEE_RATE = 0.0

    def account(self, free=12.34):
        sold = {"instrument": self.NAME, "size": -0.19, "valueUsd": -3.76, "markPerUnitUsd": 19.8,
                "entryPricePerUnitUsd": 15.0, "expirySec": self.NOW + 864000}
        bought = {"instrument": self.LATER, "size": 0.5, "valueUsd": 5.0, "markPerUnitUsd": 10.0,
                  "entryPricePerUnitUsd": 8.0, "expirySec": self.NOW + 86400 * 400}
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0, "status": "open", "reduceOnly": False,
                 "instrument": self.NAME, "limitPricePerUnitUsd": 2}
        return {"exists": True, "freeForNewPutsUsd": free, "positions": [sold, bought], "openOrders": [order]}

    def book(self, name, n):
        if name == self.NAME:
            ticker = {"M": "19.8", "a": "21.1", "A": "39", "b": "18.0", "B": "39"}
        else:
            ticker = {"M": "10", "a": "10.5", "A": "3", "b": "6.0", "B": "3"}
        return (self.INST, ticker, 2800.0, 0.5), None

    def patched(self, view, moving=None):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(venue, "_read", lambda address, before=None, signed=False: view))
        stack.enter_context(mock.patch.object(venue, "_book", self.book))
        stack.enter_context(mock.patch.object(
            venue.transit, "in_transit", lambda a, n, account=True, deadline=None: moving or self.QUIET))
        stack.enter_context(mock.patch.object(venue.time, "time", lambda: self.NOW))
        return stack

    def test_the_close_out_view_carries_prices_expiry_and_the_hold(self):
        with self.patched(None):
            out = venue.close_out(WALLET, self.account(), now=lambda: self.NOW)
        self.assertEqual((out["freeUsd"], out["inTransitUsd"]), (12.34, 0))
        sold, bought = out["positions"]
        self.assertEqual((sold["key"], sold["size"], sold["fairPrice"], sold["fairSource"]), (self.NAME, -0.19, 19.8, "mark"))
        self.assertEqual((sold["closePrice"], sold["entryPrice"], sold["closable"]), (21.1, 15.0, True))
        self.assertEqual(sold["expiresAt"], "2027-01-25T08:00:00+00:00")
        self.assertEqual((bought["closePrice"], bought["closable"]), (6.0, False))
        self.assertEqual(out["holdUntil"], bought["expiresAt"])
        self.assertEqual(out["orders"][0]["key"], "o-1")
        self.assertEqual(out["held"], [])

    STAGING_PUTS = [
        {"instrument": "ETH-20261218-1350-P", "size": -0.1, "valueUsd": 9.4, "markPerUnitUsd": 94.0,
         "entryPricePerUnitUsd": 70.0, "expirySec": 1_800_000_000 + 86400 * 7},
        {"instrument": "ETH-20261218-1250-P", "size": -0.1, "valueUsd": 2.5, "markPerUnitUsd": 25.0,
         "entryPricePerUnitUsd": 20.0, "expirySec": 1_800_000_000 + 86400 * 7}]

    def staging(self, usdc=101.8, puts=None, orders=()):
        puts = [dict(p) for p in (self.STAGING_PUTS if puts is None else puts)]
        return {"exists": True, "usdc": usdc, "freeForNewPutsUsd": 69.46, "positions": puts,
                "openOrders": list(orders), "accounts": [{"usdc": usdc, "positions": puts}]}

    def entry(self, view):
        with self.patched(None):
            out = venue.close_out(WALLET, view, now=lambda: self.NOW)
        total = out["freeUsd"] + sum(p["valueUsd"] for p in out["positions"]) + sum(
            o["reservedUsd"] or 0 for o in out["orders"])
        return out, round(total, 2)

    def test_the_staging_account_is_worth_its_usdc_less_the_buy_backs_never_the_sum_of_collateral_shares(self):
        out, total = self.entry(self.staging())
        self.assertEqual(out["freeUsd"], 89.9)
        self.assertEqual([p["valueUsd"] for p in out["positions"]], [0.0, 0.0])
        self.assertEqual(total, 89.9)
        self.assertLess(total, 101.8)
        self.assertEqual([p["title"] for p in out["positions"]],
                         ["Sold 0.1 ETH-20261218-1350-P", "Sold 0.1 ETH-20261218-1250-P"])
        self.assertEqual([p["size"] for p in out["positions"]], [-0.1, -0.1])
        self.assertEqual(out["held"], [])
        withdraw = {s["key"]: s for s in out["steps"]}["withdraw"]
        self.assertEqual(withdraw["usd"], 89.9)

    def test_a_rising_mark_lowers_the_total(self):
        _, before = self.entry(self.staging())
        worse = [dict(p, valueUsd=p["valueUsd"] * 2) for p in self.STAGING_PUTS]
        _, after = self.entry(self.staging(puts=worse))
        self.assertLess(after, before)
        self.assertEqual(round(before - after, 2), 11.9)

    def test_a_bought_option_adds_its_mark_value_and_a_sold_one_adds_nothing(self):
        bought = {"instrument": "ETH-20261225-3000-P", "size": 0.5, "valueUsd": 5.0, "markPerUnitUsd": 10.0,
                  "entryPricePerUnitUsd": 8.0, "expirySec": self.NOW + 86400 * 400}
        out, total = self.entry(self.staging(puts=self.STAGING_PUTS + [bought]))
        self.assertEqual([p["valueUsd"] for p in out["positions"]], [0.0, 0.0, 5.0])
        self.assertEqual(total, 94.9)

    def test_resting_orders_are_counted_once_not_in_cash_and_in_their_reserve(self):
        order = {"orderId": "o-1", "accountId": 7, "side": "buy", "size": 1, "filledSize": 0, "status": "open",
                 "reduceOnly": False, "instrument": "ETH-20261225-3000-C", "limitPricePerUnitUsd": 2}
        out, total = self.entry(self.staging(orders=[order]))
        self.assertEqual(out["orders"][0]["reservedUsd"], 2.0)
        self.assertEqual((out["freeUsd"], total), (87.9, 89.9))

    def test_an_account_whose_buy_backs_exceed_its_usdc_counts_no_cash_and_says_so(self):
        out, total = self.entry(self.staging(usdc=8.0))
        self.assertEqual((out["freeUsd"], total), (0, 0.0))
        [row] = [h for h in out["held"] if h["key"] == "underwater"]
        self.assertIn("$11.90", row["title"])
        self.assertIn("$8.00", row["title"])
        self.assertEqual(row["valueUsd"], 0)

    def test_the_staging_entry_as_it_is_posted(self):
        out, _ = self.entry(self.staging())
        posted = {"freeUsd": out["freeUsd"], "positions": [{k: p[k] for k in ("key", "title", "valueUsd", "closable")}
                                                           for p in out["positions"]]}
        self.assertEqual(posted["freeUsd"], 89.9)

    def test_withdraw_takes_the_whole_usdc_once_nothing_is_left_open(self):
        calls = []
        reads = iter([{"exists": True, "usdc": 101.8, "freeForNewPutsUsd": 69.46, "positions": [dict(self.STAGING_PUTS[0])],
                       "openOrders": []},
                      {"exists": True, "usdc": 92.4, "freeForNewPutsUsd": 30.0, "positions": [], "openOrders": []}])

        def helper(address, *argv, **kw):
            calls.append(argv[0])
            return ({"filled_size": 0.1, "total_cost_usd": 9.4}, None) if argv[0] == "close" else ({}, None)

        with mock.patch.object(venue, "_read", lambda address, before=None, signed=False: next(reads)), \
                mock.patch.object(venue, "_helper", helper), mock.patch.object(venue, "_book", self.book):
            out = venue.withdraw(WALLET, True, now=lambda: self.NOW)
        self.assertEqual(calls, ["close", "withdraw"])
        self.assertEqual((out["pending"][0]["key"], out["pending"][0]["valueUsd"]), ("cash", 91.4))

    def test_an_empty_side_has_no_close_price_and_no_hold_when_everything_closes(self):
        view = self.account()
        view["positions"] = view["positions"][:1]
        with self.patched(None), mock.patch.object(
                venue, "_book", lambda n, s: ((self.INST, {"M": "19.8", "a": "0", "A": "0"}, 2800.0, 0.5), None)):
            out = venue.close_out(WALLET, view, now=lambda: self.NOW)
        self.assertEqual((out["positions"][0]["closePrice"], out["positions"][0]["closable"]), (None, False))
        view["positions"][0]["size"] = -0.19
        with self.patched(None):
            out = venue.close_out(WALLET, view, now=lambda: self.NOW)
        self.assertIsNone(out["holdUntil"])

    def staging_view(self, **margins):
        sub = {"subaccount_id": 7, "manager_id": 1, "subaccount_value": "99.51",
               "collaterals": [{"asset_name": "USDC", "amount": "103.01"}],
               "positions": [{"instrument_name": "ETH-20261225-1350-P", "amount": "-0.1", "average_price": "30",
                              "mark_price": "20"},
                             {"instrument_name": "ETH-20261225-1300-P", "amount": "-0.1", "average_price": "25",
                              "mark_price": "15"}],
               "open_orders": [], **margins}
        return account.derive_account_of([account.derive_subaccount_view(sub, self.NOW * 1000)], {})

    def test_the_entry_no_longer_carries_an_account_block(self):
        view = self.staging_view(initial_margin="40", maintenance_margin="70")
        with self.patched(view, self.QUIET):
            out = venue.close_out(WALLET, view, now=lambda: self.NOW)
            pre = venue.precheck(WALLET, now=lambda: self.NOW)
        self.assertNotIn("account", out)
        self.assertNotIn("account", pre)

    def test_the_portfolio_summary_is_the_margin_lines_from_the_account_read(self):
        view = self.staging_view(initial_margin="40", maintenance_margin="70")
        out = portfolio.to_portfolio(WALLET, view)
        got = {line["key"]: line for line in out["summary"]}
        self.assertEqual(list(got), ["cash", "maintenance_margin", "margin_used", "available"])
        self.assertEqual([(l["kind"], l["show"]) for l in out["summary"]],
                         [("usd", "card"), ("usd", "card"), ("pct", "card"), ("usd", "card")])
        self.assertEqual({k: l["value"] for k, l in got.items()},
                         {"cash": 103.01, "maintenance_margin": 29.51, "margin_used": 29.7, "available": 73.5})
        self.assertEqual(out["valueUsd"], 99.51)
        positions = sum(p["valueUsd"] for p in out["positions"])
        self.assertAlmostEqual(got["cash"]["value"] + positions, out["valueUsd"], places=2)

    def test_negative_usdc_keeps_the_summary_adding_up(self):
        sub = {"subaccount_id": 7, "manager_id": 1, "subaccount_value": "17.5",
               "collaterals": [{"asset_name": "USDC", "amount": "-12.5"}],
               "positions": [{"instrument_name": "ETH-20261225-1350-C", "amount": "1", "average_price": "25",
                              "mark_price": "30"}],
               "open_orders": [], "initial_margin": "5", "maintenance_margin": "8"}
        view = account.derive_account_of([account.derive_subaccount_view(sub, self.NOW * 1000)], {})
        out = portfolio.to_portfolio(WALLET, view)
        got = {line["key"]: line["value"] for line in out["summary"]}
        self.assertEqual(got["cash"], -12.5)
        self.assertGreaterEqual(got["available"], 0)
        positions = sum(p["valueUsd"] for p in out["positions"])
        self.assertLessEqual(abs(got["cash"] + positions - out["valueUsd"]), 0.05)

    def test_unread_margin_leaves_the_summary_values_null_and_no_account_means_no_summary(self):
        out = portfolio.to_portfolio(WALLET, self.staging_view())
        got = {line["key"]: line["value"] for line in out["summary"]}
        self.assertEqual(got, {"cash": 103.01, "maintenance_margin": None, "margin_used": None, "available": None})
        none = portfolio.to_portfolio(WALLET, {"exists": False, "accounts": [], "positions": [], "openOrders": []})
        self.assertNotIn("summary", none)

    def test_position_lines_carry_the_figures_and_never_a_collateral_line(self):
        view = self.staging_view(initial_margin="40", maintenance_margin="70")
        sold = portfolio.to_portfolio(WALLET, view)["positions"][0]
        self.assertEqual([(l["key"], l["kind"], l["show"]) for l in sold["lines"]],
                         [("buyback_now", "usd", "card"), ("premium_received", "usd", "card"),
                          ("expires", "time", "card")])
        self.assertEqual(sold["lines"][0]["value"], 2.0)
        self.assertEqual(sold["lines"][1]["value"], 3.0)
        self.assertEqual(sold["lines"][2]["value"], "2026-12-25T08:00:00Z")
        self.assertTrue(sold["details"])
        for line in sold["lines"]:
            self.assertNotIn("ollateral", line["label"] + line["key"])
        row = {"instrument_name": "ETH-20261225-1350-C", "amount": "0.1", "average_price": "30", "mark_price": "20"}
        p = account.describe_position(row, account.derive_parts("ETH-20261225-1350-C"))
        bought = portfolio._position(p, 7)
        self.assertEqual([l["key"] for l in bought["lines"]], ["paid", "expires"])
        self.assertEqual(bought["lines"][0]["value"], 3.0)

    def test_precheck_prints_the_numbers_close_out_does(self):
        view = self.account()
        with self.patched(view, self.WITHDRAWING):
            pre = venue.precheck(WALLET, now=lambda: self.NOW)
            full = venue.close_out(WALLET, view, now=lambda: self.NOW)
        self.assertEqual((pre["freeUsd"], pre["inTransitUsd"], pre["orders"]),
                         (full["freeUsd"], full["inTransitUsd"], full["orders"]))
        self.assertEqual(pre["positions"], [{k: p[k] for k in venue.POSITION_FIELDS if p.get(k) is not None}
                                            for p in full["positions"]])
        self.assertTrue(all("size" in p and "fairPrice" in p for p in pre["positions"]))
        self.assertEqual(set(pre), {"venue", "readable", "reason", "freeUsd", "inTransitUsd", "positions", "orders", "steps",
                                    "moves"})
        self.assertEqual(pre["moves"], full["moves"])
        self.assertEqual(pre["steps"], full["steps"])

    def test_money_in_transit_carries_the_wallet_usdc_seen_with_it(self):
        view = self.account()
        seen = {"chainId": 1, "token": transit.USDC, "balance": 10.3}
        with self.patched(view, self.WITHDRAWING), \
                mock.patch.object(transit, "landing", lambda *a, **k: seen):
            pre = venue.precheck(WALLET, now=lambda: self.NOW)
            full = venue.close_out(WALLET, view, now=lambda: self.NOW)
        self.assertEqual((pre["landing"], full["landing"]), (seen, seen))
        with self.patched(view), mock.patch.object(transit, "landing", lambda *a, **k: seen):
            self.assertNotIn("landing", venue.close_out(WALLET, view, now=lambda: self.NOW))

    def test_the_landing_balance_is_the_wallets_usdc_on_ethereum(self):
        calls = []

        def chain(method, params, deadline, now):
            calls.append((method, params))
            return hex(150_830_000)

        with mock.patch.object(transit, "_chain", chain):
            got = REAL_LANDING(WALLET, self.NOW + 20, lambda: self.NOW)
        self.assertEqual(got, {"chainId": 1, "token": transit.USDC, "balance": 150.83})
        self.assertEqual(calls[0][1][0]["to"], transit.USDC)
        self.assertTrue(calls[0][1][0]["data"].endswith(WALLET[2:].lower()))

        def broken(*a):
            raise transit.Failed("down")

        with mock.patch.object(transit, "_chain", broken):
            self.assertIsNone(REAL_LANDING(WALLET, self.NOW + 20, lambda: self.NOW))

    def portfolio_read(self, view):
        with self.patched(None), mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: [7]), \
                mock.patch.object(portfolio.account, "derive_read_cred", lambda a: portfolio.account.NEEDS_SETUP), \
                mock.patch.object(portfolio.account, "read_derive",
                                  lambda a, ids=None, universes=True: {"account": view}), \
                mock.patch.object(portfolio.market, "ticker", lambda i: {"index": "2900"}), \
                mock.patch.object(portfolio.account, "derive_settlements", lambda a, t: []):
            return portfolio.read(WALLET)

    def test_portfolio_and_precheck_report_the_same_numbers_for_one_account(self):
        view = {**self.account(), "usdc": 12.34, "worthUsd": 20.0, "accounts": []}
        out = self.portfolio_read(view)
        self.assertEqual(out["status"], "done")
        self.assertNotIn("closeOut", out["data"])
        with self.patched(view):
            pre = venue.precheck(WALLET, now=lambda: self.NOW)
        close = out["closeOut"]
        self.assertEqual((close["freeUsd"], close["inTransitUsd"], close["orders"]),
                         (pre["freeUsd"], pre["inTransitUsd"], pre["orders"]))
        self.assertEqual([(p["key"], p["closable"]) for p in close["positions"]],
                         [(p["key"], p["closable"]) for p in pre["positions"]])

    def test_a_sold_put_reads_as_premium_buy_back_and_full_collateral_with_no_available_cash(self):
        row = {"instrument_name": "ETH-20261211-1450-P", "amount": "-0.1", "average_price": "4.8598",
               "mark_price": "5.63"}
        p = account.describe_position(row, account.derive_parts("ETH-20261211-1450-P"))
        out = portfolio.to_portfolio(WALLET, {"exists": True, "usdc": 152.43, "worthUsd": 151.87,
                                             "freeForNewPutsUsd": 7.43,
                                             "accounts": [{"subaccountId": 126014, "positions": [p]}]})
        self.assertEqual((out["valueUsd"], out["availableUsd"]), (151.87, None))
        pos = out["positions"][0]
        self.assertEqual((pos["market"], pos["side"], pos["size"], pos["valueUsd"], pos["entryPrice"]),
                         ("ETH $1,450 put", "sold", 0.1, -0.56, None))
        self.assertEqual({d["label"]: d["value"] for d in pos["details"]}, {
            "Expires": "11 Dec 2026 08:00 UTC", "Premium received": "$0.49 ($4.86/ETH × 0.1)",
            "Buy back now": "$0.56 ($5.63/ETH × 0.1)"})

    def test_puts_share_one_cross_margin_account_so_no_put_claims_its_own_collateral(self):
        rows = [("ETH-20261225-1200-P", "-0.13"), ("ETH-20261225-1150-P", "-0.1"), ("ETH-20261225-1000-P", "-0.2")]
        positions = [account.describe_position({"instrument_name": name, "amount": size, "average_price": "5",
                                                "mark_price": "5"}, account.derive_parts(name))
                     for name, size in rows]
        for usdc in (97.58, 1000):
            out = portfolio.to_portfolio(WALLET, {"exists": True, "usdc": usdc, "worthUsd": usdc, "accounts": [
                {"subaccountId": 7, "usdc": usdc, "reservedForOrdersUsd": 0.0, "positions": positions}]})
            self.assertEqual([d["label"] for pos in out["positions"] for d in pos["details"]
                              if "ollateral" in d["label"]], [])

    def test_a_never_used_wallet_reads_not_used_without_a_close_out_or_any_price_read(self):
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: []), \
                mock.patch.object(portfolio, "_login", lambda a: None), \
                mock.patch.object(portfolio.transit, "_read", lambda: {"records": {}, "consumed": {}}), \
                mock.patch.object(venue, "close_out", side_effect=AssertionError("read")), \
                mock.patch.object(venue, "_book", side_effect=AssertionError("read")):
            out = portfolio.read(WALLET)
        self.assertEqual(out, {"ok": True, "status": "not_used"})

    def test_a_wallet_with_a_withdrawal_on_its_way_is_never_not_used(self):
        ledger = {"records": {WALLET.lower(): [{"id": "r", "amountUsd": 25.0}]}, "consumed": {}}
        moving = {"usd": 25.0, "items": [{"amountUsd": 25.0, "at": self.NOW - 60, "id": "r"}], "unreadable": None}
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: []), \
                mock.patch.object(portfolio, "_login", lambda a: None), \
                mock.patch.object(portfolio.transit, "_read", lambda: ledger), \
                mock.patch.object(venue.transit, "in_transit", lambda a, n, account=True, deadline=None: moving):
            out = portfolio.read(WALLET)
        self.assertEqual((out["status"], out["data"]["valueUsd"], out["data"]["positions"]), ("done", 0.0, []))
        self.assertEqual((out["closeOut"]["inTransitUsd"], out["closeOut"]["positions"]), (25.0, []))

    def test_an_unexpected_failure_also_says_a_known_account(self):
        with mock.patch.object(portfolio, "read", side_effect=RuntimeError("boom")), \
                mock.patch.object(portfolio.rail, "load_cred", lambda a: {"keys": ["0xab"]}), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            portfolio.main(["--address", WALLET])
        out = json.loads(printed.getvalue())
        self.assertEqual((out["error"]["code"], out["knownAccount"]), ("UNEXPECTED", True))

    def test_a_failed_read_says_the_wallet_has_an_account_only_when_the_skill_knows_it(self):
        failed = portfolio.Failure("VENUE_DOWN", "down")
        for known, record in ((True, {"keys": ["0xab"]}), (False, {"keys": []})):
            with mock.patch.object(portfolio, "read", side_effect=failed), \
                    mock.patch.object(portfolio.rail, "load_cred", lambda a, r=record: r), \
                    mock.patch.object(portfolio.transit, "_read", lambda: {"records": {}, "consumed": {}}), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                portfolio.main(["--address", WALLET])
            self.assertEqual(json.loads(printed.getvalue()).get("knownAccount"), True if known else None)
        with mock.patch.object(portfolio, "read", side_effect=failed), \
                mock.patch.object(portfolio.rail, "load_cred", lambda a: {"keys": []}), \
                mock.patch.object(portfolio.transit, "_read",
                                  lambda: {"records": {WALLET.lower(): [{"id": "r"}]}, "consumed": {}}), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            portfolio.main(["--address", WALLET])
        self.assertTrue(json.loads(printed.getvalue())["knownAccount"])


class Notices(unittest.TestCase):
    EXPIRY = 1798185600
    INSTRUMENT = "ETH-20261225-3000-P"

    def view(self, size, cost, instrument=None, sub=7):
        name = instrument or self.INSTRUMENT
        row = {"instrument_name": name, "amount": str(size), "average_price": str(cost / abs(size)),
               "mark_price": str(cost / abs(size))}
        return {"accounts": [{"subaccountId": sub, "positions": [
            account.describe_position(row, account.derive_parts(name))]}]}

    def settled(self, size, price, pnl, instrument=None, sub=7):
        parts = account.derive_parts(instrument or self.INSTRUMENT)
        return {"instrument": instrument or self.INSTRUMENT, "subaccountId": sub, "size": size, "price": price,
                "value": None, "pnl": pnl, "expirySec": parts["expirySec"]}

    def test_a_sold_put_within_a_day_gets_one_heads_up_keyed_by_option_and_subaccount(self):
        now = self.EXPIRY - 5 * 3600
        notices, awake = portfolio.notices_of(self.view(-0.5, 120), [], {self.INSTRUMENT: 2800.0}, now)
        self.assertEqual([n["key"] for n in notices], ["expiring:7:" + self.INSTRUMENT])
        n = notices[0]
        self.assertEqual((n["subject"], n["expiresAt"]), (self.INSTRUMENT, "2026-12-25T08:00:00Z"))
        self.assertIn("under your $3,000", n["text"]["en"])
        self.assertIn("about $100.00", n["text"]["en"])
        self.assertNotIn("·", n["text"]["en"][:3])
        self.assertEqual(set(n["text"]), {"en", "ko", "zh"})
        self.assertEqual(n["push"]["en"], "Your ETH option on Derive settles within a day")
        self.assertEqual(awake, "2026-12-25T15:00:00Z")

    def test_no_heads_up_before_the_last_day_or_without_a_spot(self):
        far = portfolio.notices_of(self.view(-0.5, 120), [], {self.INSTRUMENT: 2800.0}, self.EXPIRY - 30 * 3600)
        self.assertEqual(far[0], [])
        blind = portfolio.notices_of(self.view(-0.5, 120), [], {}, self.EXPIRY - 3600)
        self.assertEqual(blind[0], [])

    def test_a_settled_option_is_told_from_the_history_for_72_hours_with_the_derived_net(self):
        now = self.EXPIRY + 3600
        row = self.settled(-0.5, 2600.0, -150.0)
        notices, _ = portfolio.notices_of({"accounts": []}, [row], {}, now)
        self.assertEqual([n["key"] for n in notices], ["settled:7:" + self.INSTRUMENT])
        text = notices[0]["text"]["en"]
        self.assertIn("settled at $2,600", text)
        self.assertIn("$200.00 more", text)
        self.assertIn("-$150.00", text)
        self.assertEqual(notices[0]["expiresAt"], "2026-12-28T08:00:00Z")
        self.assertEqual(portfolio.notices_of({"accounts": []}, [row], {}, self.EXPIRY + 73 * 3600)[0], [])

    def test_a_bought_call_that_paid_reports_what_it_paid_and_cost(self):
        name = "ETH-20261225-3000-C"
        row = self.settled(0.5, 3400.0, 150.0, name)
        notices, _ = portfolio.notices_of({"accounts": []}, [row], {}, self.EXPIRY + 600)
        text = notices[0]["text"]["en"]
        self.assertIn("it paid $200.00", text)
        self.assertIn("$50.00 it cost: +$150.00", text)

    def test_a_failed_history_read_drops_only_the_settled_notices(self):
        now = self.EXPIRY - 3600
        notices, awake = portfolio.notices_of(self.view(-0.5, 120), None, {self.INSTRUMENT: 3100.0}, now)
        self.assertEqual([n["key"] for n in notices], ["expiring:7:" + self.INSTRUMENT])
        self.assertTrue(awake)

    def test_push_lines_carry_no_figures_and_at_most_ten_notices_have_unique_keys(self):
        rows = [self.settled(-1, 2500.0, 10.0, sub=d) for d in range(1, 16)]
        notices, awake = portfolio.notices_of({"accounts": []}, rows, {}, self.EXPIRY)
        self.assertEqual(len(notices), 10)
        self.assertEqual(len({n["key"] for n in notices}), 10)
        self.assertIsNone(awake)
        for n in notices:
            self.assertFalse(any(portfolio.FIGURE.search(line) for line in n["push"].values()), n["push"])
            self.assertTrue(all(0 < len(t) <= 1000 for t in n["text"].values()))

    def test_a_put_five_days_out_gets_a_heads_up_only_under_preview(self):
        now = self.EXPIRY - 5 * 86400
        spots = {self.INSTRUMENT: 2800.0}
        self.assertEqual(portfolio.notices_of(self.view(-0.5, 120), [], spots, now)[0], [])
        notices, _ = portfolio.notices_of(self.view(-0.5, 120), [], spots, now, preview=True)
        self.assertEqual([n["key"] for n in notices], ["preview:expiring:7:" + self.INSTRUMENT])
        self.assertIn("under your $3,000", notices[0]["text"]["en"])

    def test_preview_without_a_spot_sends_no_heads_up(self):
        notices, _ = portfolio.notices_of(self.view(-0.5, 120), [], {}, self.EXPIRY - 5 * 86400, preview=True)
        self.assertEqual(notices, [])

    def test_preview_settled_notice_is_the_real_one_with_a_preview_key(self):
        now = self.EXPIRY + 3600
        row = self.settled(-0.5, 2600.0, -150.0)
        real, _ = portfolio.notices_of({"accounts": []}, [row], {}, now)
        shown, _ = portfolio.notices_of({"accounts": []}, [row], {}, now, preview=True)
        self.assertEqual(shown[0]["key"], "preview:" + real[0]["key"])
        self.assertEqual({k: v for k, v in shown[0].items() if k != "key"},
                         {k: v for k, v in real[0].items() if k != "key"})

    def test_preview_reads_at_most_ten_tickers_nearest_first(self):
        rows = ["ETH-202612%02d-3000-P" % day for day in range(25, 13, -1)]
        asked = []
        view = {"accounts": [{"subaccountId": 7, "positions": [
            {"instrument": n, "size": -1, "costUsd": 10.0} for n in rows]}]}
        now = min(portfolio.record(n, -1, 10.0)["expiry"] for n in rows) - 3600
        with mock.patch.object(portfolio.market, "ticker", lambda n: asked.append(n) or {"index": "2800"}), \
                mock.patch.object(portfolio.account, "derive_settlements", lambda a, t: []):
            _, spots = portfolio.venue_inputs(WALLET, view, now, preview=True)
            self.assertEqual(len(asked), 10)
            self.assertEqual(asked, sorted(asked, key=lambda n: portfolio.record(n, -1, 10.0)["expiry"]))
            asked.clear()
            portfolio.venue_inputs(WALLET, view, now)
            self.assertEqual(asked, ["ETH-20261214-3000-P"])

    def test_a_notice_carries_placed_from_when_known_and_not_otherwise(self):
        now = self.EXPIRY - 5 * 3600
        spots = {self.INSTRUMENT: 2800.0}
        duty = {"dutyId": "11111111-2222-3333-4444-555555555555"}
        known = portfolio.notices_of(self.view(-0.5, 120), [], spots, now,
                                     placed=lambda s: duty if s == self.INSTRUMENT else None)[0]
        self.assertEqual(known[0]["placedFrom"], duty)
        bare = portfolio.notices_of(self.view(-0.5, 120), [], spots, now, placed=lambda s: None)[0]
        self.assertNotIn("placedFrom", bare[0])
        self.assertNotIn("placedFrom", portfolio.notices_of(self.view(-0.5, 120), [], spots, now)[0][0])
        row = self.settled(-0.5, 2600.0, -150.0)
        settled = portfolio.notices_of({"accounts": []}, [row], {}, self.EXPIRY + 600, placed=lambda s: duty)[0]
        self.assertEqual(settled[0]["placedFrom"], duty)

    def test_a_position_past_expiry_without_a_settlement_tells_nothing(self):
        self.assertEqual(portfolio.notices_of(self.view(1, 40), [], {}, self.EXPIRY + 7 * 3600)[0], [])
        self.assertEqual(portfolio.notices_of(self.view(1, 40), [], {}, self.EXPIRY + 7 * 3600, preview=True)[0], [])

    def test_every_language_has_every_wording(self):
        self.assertEqual({lang: set(words) for lang, words in portfolio.WORDS.items()}["ko"],
                         set(portfolio.WORDS["en"]))
        self.assertEqual(set(portfolio.WORDS["zh"]), set(portfolio.WORDS["en"]))
        for table in portfolio.PUSH.values():
            self.assertEqual(set(table), {"en", "ko", "zh"})

    def test_the_settlement_history_is_read_for_the_wallet_under_its_trading_key(self):
        calls = []
        cred = {"wallet": WALLET, "session_key": "0x" + "ab" * 20, "expiry_sec": 9e12}
        body = {"settlements": [
            {"instrument_name": self.INSTRUMENT, "subaccount_id": 7, "amount": "-0.5", "expiry": self.EXPIRY,
             "settlement_price": "2600", "settlement_value": "-200", "option_settlement_pnl": "-150"},
            {"instrument_name": self.INSTRUMENT, "subaccount_id": 8, "amount": "-0.5", "expiry": 1000},
            {"instrument_name": "garbage", "amount": "1", "expiry": self.EXPIRY}]}
        with mock.patch.object(account, "derive_read_cred", lambda w: cred), \
                mock.patch.object(account.rail, "login_headers", lambda c: {"X-DeriveSignature": "0xs"}), \
                mock.patch.object(account.derive, "rpc", lambda m, p, h=None: calls.append((m, p, h)) or body):
            rows = account.derive_settlements(WALLET, self.EXPIRY - 100)
        self.assertEqual(calls[0][:2], ("private/get_option_settlement_history", {"wallet": WALLET}))
        self.assertEqual(calls[0][2]["X-DeriveSignature"], "0xs")
        self.assertEqual(rows, [{"instrument": self.INSTRUMENT, "subaccountId": 7, "size": -0.5, "price": 2600.0,
                                 "value": -200.0, "pnl": -150.0, "expirySec": self.EXPIRY}])
        with mock.patch.object(account, "derive_read_cred", lambda w: account.NEEDS_SETUP):
            with self.assertRaises(account.Refused):
                account.derive_settlements(WALLET, 0)

    def test_a_done_report_carries_notices_and_a_failed_read_still_reports_the_account(self):
        view = self.view(-0.5, 120)
        view.update(usdc=0, worthUsd=10)
        body = {"account": {"exists": True, **view}}
        now = self.EXPIRY - 3600
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(portfolio.account, "derive_subaccount_ids", lambda a, h=None: [7]), \
                mock.patch.object(portfolio.account, "derive_read_cred", lambda a: portfolio.account.NEEDS_SETUP), \
                mock.patch.object(portfolio.account, "read_derive", lambda a, ids=None, universes=True: body), \
                mock.patch.object(portfolio.time, "time", lambda: now), \
                mock.patch.object(portfolio.market, "ticker", lambda i: {"index": "2900"}), \
                mock.patch.object(portfolio.account, "derive_settlements",
                                  mock.Mock(side_effect=portfolio.rail.Unreadable("down"))), \
                mock.patch.object(transit, "_pending_deposits", lambda a, d, n: []):
            out = portfolio.read(WALLET)
        self.assertEqual((out["ok"], out["status"]), (True, "done"))
        self.assertEqual([n["key"] for n in out["notices"]], ["expiring:7:" + self.INSTRUMENT])
        self.assertEqual(out["awakeUntil"], "2026-12-25T15:00:00Z")
        self.assertIn("data", out)


class RateLimited(unittest.TestCase):
    SUB = {"subaccount_id": 7, "manager_id": 1, "collaterals": [{"asset_name": "USDC", "amount": "100"}],
           "positions": [], "open_orders": [], "subaccount_value": "100"}

    def read(self, throttles, keyed=True):
        calls, waits, clock = [], [], [0.0]
        answers = {"private/get_subaccounts": {"subaccount_ids": [7]}, "private/get_subaccount": self.SUB,
                   "public/get_subaccounts": {"subaccount_ids": []},
                   "private/get_option_settlement_history": {"settlements": []},
                   "private/get_withdrawal_history": {"withdrawals": []}}

        def rpc(method, params, headers=None):
            calls.append(method)
            if method == "private/get_subaccounts" and calls.count(method) <= throttles:
                raise derive.DeriveError(method, -32000, "Retry after 2316 ms", True)
            return answers[method]

        def sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds
        cred = {"wallet": WALLET, "session_key": "0x" + "ab" * 20, "expiry_sec": 9e12} if keyed else account.NEEDS_SETUP
        with mock.patch.object(portfolio, "read_only", lambda: None), \
                mock.patch.object(derive, "_rpc", rpc), \
                mock.patch.object(account, "ethereum_usdc", lambda w: {"usdc": None}), \
                mock.patch.object(account, "derive_read_cred", lambda w: cred), \
                mock.patch.object(account.rail, "login_headers", lambda c: {"X-DeriveSignature": "0xs"}), \
                mock.patch("time.sleep", sleep), mock.patch("time.monotonic", lambda: clock[0]), \
                mock.patch.object(transit, "_pending_deposits", lambda a, d, n: []):
            try:
                return portfolio.read(WALLET), calls, waits
            except portfolio.Failure as exc:
                return exc, calls, waits

    def test_a_read_throttled_twice_waits_as_asked_and_returns_the_portfolio(self):
        out, calls, waits = self.read(2)
        self.assertEqual((out["ok"], out["status"], out["data"]["valueUsd"]), (True, "done", 100.0))
        self.assertEqual([round(w, 3) for w in waits], [2.366, 2.366])
        self.assertEqual(calls, ["private/get_subaccounts"] * 3 + ["private/get_withdrawal_history",
                                                                 "private/get_subaccount",
                                                                 "private/get_option_settlement_history"])
        self.assertIsNone(derive._RATE_UNTIL[0])

    def test_a_read_throttled_past_the_budget_is_rate_limited_within_it(self):
        out, calls, waits = self.read(100)
        self.assertIsInstance(out, portfolio.Failure)
        self.assertEqual(out.code, "RATE_LIMITED")
        self.assertGreater(len(waits), derive.RATE_RETRIES)
        self.assertLessEqual(sum(waits), portfolio.RATE_BUDGET_SECONDS)
        self.assertEqual(set(calls), {"private/get_subaccounts"})
        self.assertIsNone(derive._RATE_UNTIL[0])

    def test_a_wallet_without_a_key_asks_derive_keylessly(self):
        out, calls, waits = self.read(0, keyed=False)
        self.assertEqual((out["status"], calls, waits), ("not_used", ["public/get_subaccounts"], []))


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


class LinkInstall(unittest.TestCase):
    NAMED = re.compile(r"(references/[\w./-]+\.md|scripts/[\w./-]+\.(?:md|py|mjs))")

    def test_every_script_is_named_where_a_link_install_finds_it(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        seen, queue = set(), ["SKILL.md"]
        while queue:
            path = queue.pop()
            if path in seen or not (root / path).is_file():
                continue
            seen.add(path)
            if path.endswith(".md"):
                queue.extend(self.NAMED.findall((root / path).read_text()))
        scripts = {
            "scripts/" + p.name
            for p in (root / "scripts").iterdir()
            if p.suffix in (".py", ".mjs") and not p.name.startswith("_")
        }
        self.assertEqual(sorted(scripts - seen), [])


class OldAccount(td.Harness):
    """An account opened before this skill (Butler's old options rail): no trading key here."""
    PUT = "ETH-20991231-2000-P"
    MARGIN = {"subaccount_id": 7, "risk_universe_id": 1, "margin_type": "SM", "subaccount_value": "20",
              "collaterals": [{"asset_name": "USDC", "amount": "230", "open_orders_margin": "-12.5"}],
              "positions": [{"instrument_name": PUT, "amount": "-0.1", "average_price": "15", "mark_price": "10",
                             "open_orders_margin": "0"}]}

    def precheck(self, margin):
        seen = {}

        def moving(a, n, account=True, deadline=None):
            seen["account"] = account
            return {"usd": 0.0, "items": [], "unreadable": None}

        def rpc(method, params, headers=None):
            self.assertEqual((method, headers), ("public/margin_watch", None))
            return margin
        with mock.patch.object(venue.portfolio, "read_only", lambda: None), \
                mock.patch.object(venue.account, "derive_subaccount_ids", lambda a: [7]), \
                mock.patch.object(venue, "keyless", lambda a: True), \
                mock.patch.object(venue.account, "ethereum_usdc", lambda w: {"usdc": None}), \
                mock.patch.object(venue.account.derive, "rpc", rpc), \
                mock.patch.object(venue, "_book", lambda n, s: (None, ("not_closable", "no book"))), \
                mock.patch.object(venue.transit, "in_transit", moving):
            return venue.precheck(WALLET), seen

    def test_precheck_reads_it_with_no_login(self):
        out, seen = self.precheck(self.MARGIN)
        self.assertTrue(out["readable"], out)
        # $230 USDC, less the sold put's buy-back at mark ($1) and what resting orders hold back ($12.50).
        self.assertEqual(out["freeUsd"], 216.5)
        self.assertEqual([p["key"] for p in out["positions"]], [self.PUT])
        self.assertEqual(out["orders"], [{"key": "orders:7", "title": venue.UNSEEN_ORDERS_TITLE % 7,
                                          "reservedUsd": 12.5}])
        # Derive's withdrawal history needs a login: the ledger and the chain alone.
        self.assertFalse(seen["account"])

    def test_an_emptied_old_account_reads_empty(self):
        out, _ = self.precheck({**self.MARGIN, "collaterals": [], "positions": []})
        self.assertEqual((out["readable"], out["freeUsd"], out["positions"], out["orders"]), (True, 0, [], []))

    def test_withdraw_outside_its_duty_keeps_it_refused(self):
        with mock.patch.object(venue.portfolio, "read_only", lambda: None), \
                mock.patch.object(venue.account, "derive_subaccount_ids", lambda a: [7]), \
                mock.patch.object(venue, "keyless", lambda a: True), \
                mock.patch.object(rail, "AUTO_EXECUTE", False):
            out = venue.withdraw(WALLET, True)
        self.assertEqual([(k["key"], k["reason"]) for k in out["kept"]], [("account", "refused")])
        self.assertEqual((out["moved"], out["pending"]), ([], []))

    def test_withdraw_in_its_duty_reads_under_the_wallet_s_own_login(self):
        seen = []

        def read_derive(address, headers=None):
            seen.append(headers)
            return {"account": {"exists": True, "freeForNewPutsUsd": 0.0, "positions": [], "openOrders": []}}
        with mock.patch.object(venue.portfolio, "read_only", lambda: None), \
                mock.patch.object(venue.account, "derive_subaccount_ids", lambda a: [7]), \
                mock.patch.object(venue, "keyless", lambda a: True), \
                mock.patch.object(venue.rail, "owner_login", lambda w: {"X-DeriveWallet": w}), \
                mock.patch.dict(venue._OWNER_LOGIN, clear=True), \
                mock.patch.object(venue.account, "read_derive", read_derive):
            venue.withdraw(WALLET, True)
        self.assertEqual(seen, [{"X-DeriveWallet": WALLET}] * 2)
