"""What the staging QA round of 14 Dec 2026 found, each pinned: a withdrawal sent twice, one never
sent after a restart, a card in the wrong language, a deposit refused for want of a key, and figures
a reply had to work out for itself."""
import json
import os
import time
import types
import unittest
from unittest import mock

import test_derive as td
import test_quote as tq
import test_watch as tw
from test_derive import venue as rail
import account
import derive


class TheOwnersLanguage(unittest.TestCase):
    """The app's language is read again within a minute: a card filed after the owner switches it is in
    the new one, while the wallet stays kept for a day."""

    def setUp(self):
        self.tmp = td.tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(rail, "STATE_DIR", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        rail._LANG.clear()
        self.addCleanup(rail._LANG.clear)
        with open(os.path.join(self.tmp.name, "owner.json"), "w") as fh:
            json.dump({"wallet": td.OWNER.lower(), "locale": "en", "at": time.time() - 120}, fh)
        self.reads = []

    def me(self, argv, what):
        self.reads.append(argv)
        return {"user": {"agentWalletAddress": td.OWNER.lower(), "locale": "ko"}}

    def test_a_switch_in_the_app_reaches_the_next_card(self):
        with mock.patch.object(rail, "run_json", self.me):
            self.assertEqual(rail.wallet_of_owner(), rail.checksummed(td.OWNER))
            self.assertEqual(self.reads, [])
            self.assertEqual(rail.lang(), "ko")
        self.assertEqual(len(self.reads), 1)


class ARunTheButlerRestartKilled(tw.Base):
    """A card's background run is kept as owed until it ends, and the next command restarts it if the
    Butler was restarted in between (TC-16: signed, then nothing for 35 minutes)."""

    def owed_path(self):
        return rail.approval_path("k:buy")[:-5] + ".owed"

    def test_a_filed_card_keeps_its_run_owed_with_the_chat_it_reports_to(self):
        with mock.patch.dict(os.environ, {"BEVO_SESSION_ID": "agent:main:bevo:main:abc", "BEVO_READ_TOKEN": "t"}):
            self.serve([tw.WAITING])
        with open(self.owed_path()) as fh:
            owed = json.load(fh)
        self.assertEqual(owed["key"], "k:buy")
        self.assertEqual(owed["env"], {"BEVO_SESSION_ID": "agent:main:bevo:main:abc"})

    def test_a_dead_run_is_restarted_once_with_its_own_command_and_chat(self):
        with mock.patch.dict(os.environ, {"BEVO_SESSION_ID": "agent:main:bevo:main:abc"}):
            self.serve([tw.WAITING])
        argv, _ = self.spawned[0]
        with mock.patch.object(rail, "_alive", lambda pid: False):
            self.assertEqual(rail.resume_watches(), ["k:buy"])
        again, env = self.spawned[1]
        self.assertEqual(again, argv)
        self.assertEqual((env[rail.WATCH_ENV], env["BEVO_SESSION_ID"]), ("1", "agent:main:bevo:main:abc"))

    def test_a_live_run_is_left_alone_and_a_stale_one_forgotten(self):
        self.serve([tw.WAITING])
        with mock.patch.object(rail, "_alive", lambda pid: True):
            self.assertEqual(rail.resume_watches(), [])
        with mock.patch.object(rail, "_alive", lambda pid: False):
            self.assertEqual(rail.resume_watches(now=lambda: time.time() + rail.WATCH_MAX_SEC + 3600), [])
        self.assertFalse(os.path.exists(self.owed_path()))
        self.assertEqual(len(self.spawned), 1)

    def test_a_run_that_ended_is_no_longer_owed(self):
        self.serve([tw.WAITING])
        self.serve([tw.BOUGHT], background=True)
        self.assertFalse(os.path.exists(self.owed_path()))

    def test_a_duty_or_the_run_itself_restarts_nothing(self):
        self.serve([tw.WAITING])
        with mock.patch.object(rail, "_alive", lambda pid: False):
            with mock.patch.object(rail, "AUTO_EXECUTE", True):
                self.assertEqual(rail.resume_watches(), [])
            with mock.patch.dict(os.environ, {rail.WATCH_ENV: "1"}):
                self.assertEqual(rail.resume_watches(), [])


class AWithdrawal(td.Harness):
    """TC-14: the owner hears where, when and the fee before any card, and the same money is never
    withdrawn twice because Derive's balance had not moved yet."""

    def args(self, key, *more):
        return ["withdraw", "--amount", "5", "--idempotency-key", key, *more]

    def send(self, world, key, *more):
        self.run_cli(world, *self.args(key, *more))
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        return self.run_cli(world, *self.args(key, *more))

    def test_no_card_before_its_terms_are_said(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        code, out, err = self.run_cli(world, *self.args("k:w"), preview=False)
        self.assertEqual(code, 2)
        self.assertIn("--preview", err)
        self.assertEqual(world.filed, [])

    def test_the_preview_says_ethereum_the_time_and_the_fee_and_files_nothing(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        code, out, _ = self.run_cli(world, *self.args("k:w", "--preview"), preview=False)
        self.assertEqual(code, 0)
        self.assertEqual((out["filed"], out["network"], out["amount_usdc"]), (False, "Ethereum", "5"))
        for words in ("on Ethereum", "usually lands in 5-10 minutes", "about $1", "a Derive login"):
            self.assertIn(words, out["say_first"])
        self.assertEqual(world.filed, [])

    def test_a_second_withdrawal_while_the_first_waits_for_its_cards_is_refused(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        self.run_cli(world, *self.args("k:w1"))
        filed = len(world.filed)
        code, _, err = self.run_cli(world, *self.args("k:w2"))
        self.assertEqual(code, 2)
        self.assertIn("already waits for its cards (--idempotency-key k:w1)", err)
        self.assertEqual(len(world.filed), filed)

    def first_sent(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: {"status": "requested", "operation_id": 7576740}
        code, _, err = self.send(world, "k:w1")
        self.assertEqual(code, 0, err)
        return world

    def test_one_on_its_way_blocks_another_however_long_it_takes(self):
        world = self.first_sent()
        world.history = [{"operation_id": "7576740", "status": "Requested", "amount": "5",
                          "timestamp": int(time.time() * 1000)}]
        with mock.patch.object(derive.transit, "_scan", lambda *a: (set(), set(), {}, None)):
            code, _, err = self.run_cli(world, *self.args("k:w2"))
        self.assertEqual(code, 2)
        self.assertIn("has not landed on Ethereum yet", err)
        self.assertIn("Derive operation 7576740", err)

    def test_once_derive_says_it_settled_another_may_go(self):
        world = self.first_sent()
        world.history = [{"operation_id": "7576740", "status": "Settled", "amount": "5",
                          "timestamp": int(time.time() * 1000)}]
        with mock.patch.object(derive.transit, "_scan", lambda *a: (set(), set(), {}, None)):
            code, _, err = self.send(world, "k:w2")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/withdraw")), 2)

    def test_unreadable_proof_blocks_and_the_owner_can_still_ask_again(self):
        world = self.first_sent()
        world.d_private_get_withdrawal_history = lambda p: td.urllib.error.URLError("down")
        with mock.patch.object(derive.transit, "_scan", lambda *a: (set(), set(), {}, "Ethereum unreachable")):
            code, _, err = self.run_cli(world, *self.args("k:w2"))
        self.assertEqual(code, 2)
        self.assertIn("could not be checked", err)
        with mock.patch.object(derive.transit, "_scan", lambda *a: (set(), set(), {}, "Ethereum unreachable")):
            code, _, err = self.send(world, "k:w3", "--another")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/withdraw")), 2)

    def test_the_account_shows_it_on_its_way_until_it_lands(self):
        world = td.World(subs=[td.sub(7, 1, "12.34")])
        world.d_private_withdraw = lambda p: {"status": "requested", "operation_id": 7576740}
        with mock.patch.object(derive.transit, "_scan", lambda *a: (set(), set(), {}, None)):
            self.send(world, "k:w1")
        on_the_way = account.withdrawals_on_the_way(td.OWNER)
        [item] = on_the_way["items"]
        self.assertEqual((item["amountUsd"], str(item["operationId"])), (5.0, "7576740"))
        self.assertIn("never send it again", on_the_way["line"])


class ADepositWithNoKey(unittest.TestCase):
    """TC-03: an account Derive already holds, with no trading key here, files the key's two cards
    and then the deposit card by itself, instead of refusing."""

    def test_the_key_cards_come_first_and_the_deposit_follows(self):
        reads = [{"action": "setup"}, {"account": {"subaccountId": 116580}}]
        with mock.patch("account.read_derive", lambda wallet: reads.pop(0)), \
                mock.patch.object(rail, "derive_session_key", lambda wallet: {"waiting_for": "signature"}):
            sub, waiting, view = rail.derive_prime(td.OWNER)
        self.assertIsNone(sub)
        self.assertEqual(waiting["card_line"], rail.DEPOSIT_SETUP_LINE)
        with mock.patch("account.read_derive", lambda wallet: reads.pop(0)), \
                mock.patch.object(rail, "derive_session_key", lambda wallet: {"session_key": "0x1"}):
            sub, waiting, _ = rail.derive_prime(td.OWNER)
        self.assertEqual((sub, waiting), (116580, None))

    def test_a_duty_s_plan_or_a_dry_run_still_files_nothing(self):
        for mode in ("plan", "dry"):
            with mock.patch("account.read_derive", lambda wallet: {"action": "setup"}), \
                    mock.patch.object(rail, "derive_session_key", lambda wallet: 1 / 0):
                with self.assertRaisesRegex(rail.Refused, "run `setup` first"):
                    rail.derive_prime(td.OWNER, mode)

    def test_the_owner_hears_when_the_deposit_card_is_filed(self):
        with mock.patch.object(rail, "lang", lambda: "en"):
            line = rail.outcome_line({"deposit_address": "0xabc", "filed": True, "amount_usd": 25.0})
        self.assertIn("$25.00 deposit card", line)

    def test_under_the_minimum_the_refusal_says_what_to_offer(self):
        with self.assertRaisesRegex(rail.Refused, r"minimum deposit is \$11 .*under \$10.*ask the owner whether to deposit \$11.*only on their yes"):
            rail.deposit(5, "k:deposit")


class FiguresTheReplyNeverWorksOut(unittest.TestCase):
    def setUp(self):
        self.q = tq.helper("quote")
        self.expiry = int(time.time()) + 11 * 86400

    def chain(self, i, t):
        self.q.load_chain = lambda *a, **k: (self.expiry, [i], {i["instrument_name"]: t})

    def test_a_sold_put_says_what_it_costs_under_the_strike(self):
        # TC-22: 0.14 ETH of the $1,200 put; a reply said $29 at $1,170, which is about $4.
        self.chain(tq.inst("ETH-20261225-1200-P", 1200, 0.1, 0.01), tq.ticker(1472.7, 9.6, 117, 10.4, 50, 10))
        q = self.q.build_quote("cash_secured_put", "ETH", 170, strike=1200)
        self.assertEqual(q["size"], 0.14)
        self.assertEqual((q["below_strike"]["price"], q["below_strike"]["pay_usd"]), (1116.0, 11.76))
        self.assertIn("If ETH ends at $1,116", q["below_strike"]["line"])

    def test_the_smallest_is_derives_minimum_size_never_the_budget(self):
        # TC-21: "the smallest call, at most $5" was quoted at 2.52 ETH.
        self.chain(tq.inst("ETH-20261215-1550-C", 1550, 0.1, 0.01), tq.ticker(1477, 1.4, 50, 1.5, 50, 1.45))
        q = self.q.build_buy_quote("call", "ETH", want_size="min", strike=1550, own_ceiling=5)
        self.assertEqual(q["size"], 0.1)

    def test_half_of_what_it_costs_is_worked_on_the_tick_and_checked_against_the_band(self):
        # TC-08: "half of what it costs now" with the ask at $54.40 was filed at $54.20.
        inst = dict(tq.inst("ETH-20270101-1400-P", 1400, 0.1, 0.01), tick_size="0.1")
        half = self.q.limit_at_share("buy", 54.4, 0.5, inst, {"minp": "0", "maxp": "500"})
        self.assertEqual((half["price"], half["in_band"]), (27.2, True))
        self.assertIn("50% of the ask ($54.4 now) is $27.2", half["line"])
        banded = self.q.limit_at_share("buy", 54.4, 0.5, inst, {"minp": "33.8", "maxp": "500"})
        self.assertEqual((banded["price"], banded["in_band"], banded["band_price"]), (27.2, False, 33.8))

    def test_size_min_and_limit_share_go_only_where_they_mean_something(self):
        for argv in (("quote", "--side", "close", "--instrument", "ETH-20261218-1100-P", "--size", "min"),
                     ("quote", "--side", "close", "--instrument", "ETH-20261218-1100-P", "--size", "1",
                      "--limit-share", "0.5")):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                self.q.main(list(argv))


class TheExpiryNotice(unittest.TestCase):
    def test_hours_read_as_english(self):
        import portfolio
        rec = portfolio.record("ETH-20261214-1500-C", 0.1, 0.56)
        for left, words in ((3600, "about 1 hour."), (600, "under an hour."), (5 * 3600, "about 5 hours.")):
            name, values = portfolio.heads_up_of(rec, 1483, rec["expiry"] - left)
            self.assertTrue(portfolio.fill(portfolio.WORDS["en"][name], values).endswith("It settles in " + words))


if __name__ == "__main__":
    unittest.main()
