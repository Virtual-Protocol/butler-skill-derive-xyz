"""A duty's own money moves, offline: derive.py finds the wallet bound to the duty, bridges its USDC to itself
and sends it on to Derive, and sends it home, all without the duty's code naming a wallet."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest import mock

import test_rail as tr  # puts scripts/ on the path
from test_rail import DERIVE_DEPOSIT, KEY, WALLET, trade
import derive  # noqa: E402
import rail  # noqa: E402

DUTY_WALLET = "0x2222222222222222222222222222222222222222"
IN_DUTY = {"BEVO_SERVICE_ID": "svc-1"}
OWN_ROW = {"walletId": "w-1", "label": "eth-puts", "address": DUTY_WALLET, "chainType": "ethereum",
           "status": "active", "boundDutyId": "svc-1"}

class World(tr.World):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.wallets = []  # `bevo-read get /wallets`; None = the read fails
        self.balances = {}  # {chain id: USDC} of the duty's own wallet, for `bevo-wallet list`
        self.withdraw_fails = False
        self.sent = []  # (token, to, amount, key, hands-free) of each `bevo-wallet send-transaction`
        self.ledger = {}  # `bevo-read request <key>` answers; executed when not named
        self.send_answer = None  # `bevo-wallet send-transaction`'s answer; executed when None

    def run(self, argv, **kw):
        if argv[:3] == ["bevo-read", "get", "/wallets"]:
            if self.wallets is None:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="error: unreachable")
            body = {"wallets": self.wallets}
        elif argv[:3] == ["bevo-wallet", "list", "--fresh"]:
            rows = [{"chainId": c, "symbol": "USDC", "amount": "%.6f" % v} for c, v in self.balances.items()]
            rows.append({"chainId": 1, "symbol": "ETH", "amount": "0.01"})
            body = {"wallets": [{"label": "main", "address": WALLET, "balances": []},
                                {"label": "eth-puts", "address": DUTY_WALLET, "status": "active", "balances": rows}]}
        elif argv[:2] == ["bevo-wallet", "withdraw"]:
            if self.withdraw_fails:
                body = {"ok": False, "error": "unreachable"}
            else:
                chain, amount = int(argv[argv.index("--chain-id") + 1]), float(argv[argv.index("--amount") + 1])
                self.balances[chain] = round(self.balances[chain] - amount, 6)
                body = {"ok": True, "asked": False}
        elif argv[:2] == ["bevo-wallet", "send-transaction"]:
            data = argv[argv.index("--data") + 1]
            amount = int(data[-64:], 16) / 1e6
            self.balances[1] = round(self.balances.get(1, 0) - amount, 6)
            self.sent.append((argv[argv.index("--to") + 1], "0x" + data[34:74], amount,
                              argv[argv.index("--idempotency-key") + 1], "--auto-execute" in argv))
            # As the server answers a send made at once.
            body = self.send_answer or {"transactionHash": "0x" + "ab" * 32,
                                        "idempotencyKey": argv[argv.index("--idempotency-key") + 1]}
        elif argv[:2] == ["bevo-read", "request"]:
            body = self.ledger.get(argv[2], {"state": "executed"})
        else:
            return super().run(argv, **kw)
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")


def run(world, *argv, command="deposit", env=None, state_dir=None):
    out, err = io.StringIO(), io.StringIO()
    argv = [a for a in argv if a != "deposit"]
    with (contextlib.nullcontext(state_dir) if state_dir else tempfile.TemporaryDirectory()) as state, \
            mock.patch.object(rail, "subprocess", types.SimpleNamespace(run=world.run,
                                                                        TimeoutExpired=subprocess.TimeoutExpired)), \
            mock.patch.object(rail, "derive_prime", world.prime), mock.patch.object(rail, "STATE_DIR", state), \
            mock.patch.object(rail, "watch", lambda out, key: out), mock.patch.dict(rail.WALLET, {"override": None}), \
            mock.patch.object(rail, "AUTO_EXECUTE", False), mock.patch.object(rail, "IN_DUTY", False), \
            mock.patch("urllib.request.urlopen", world.urlopen), \
            mock.patch.dict(os.environ, env or {}), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        if not env:
            os.environ.pop("BEVO_SERVICE_ID", None)
        try:
            code = derive.main([command, *argv])
        except SystemExit as exc:
            code = exc.code
    return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()


class InADuty(unittest.TestCase):
    """A duty's code names no wallet: derive.py finds the one bound to the duty itself, and never
    falls back to the main wallet when it cannot tell."""

    def test_a_duty_with_its_own_wallet_deposits_from_it(self):
        world = World()
        world.wallets = [{**OWN_ROW, "boundDutyId": "svc-2", "address": WALLET}, OWN_ROW]
        world.balances = {8453: 25.0}
        code, out, _ = run(world, "--amount", "25", *KEY, env=IN_DUTY)
        self.assertEqual(code, 0)
        self.assertEqual(world.prime_wallet, DUTY_WALLET)
        self.assertEqual(out["stage"], "bridging")
        self.assertNotIn(["bevo-read", "me"], world.calls)

    def two_step(self, amount, balances, runs=1, **patches):
        """`derive.py deposit` in a duty, run `runs` times under one key with the wallet's USDC by chain."""
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        world = World()
        world.wallets, world.balances = [OWN_ROW], balances
        go = lambda: run(world, "--amount", str(amount), *KEY, env=IN_DUTY, state_dir=state.name)  # noqa: E731
        return world, go, [go() for _ in range(runs)]

    def test_a_duty_bridges_to_itself_then_sends_to_derive_once_it_lands(self):
        world, go, outs = self.two_step(30, {8453: 30.0, 1: 0.0}, runs=2)
        self.assertEqual([(c, o["stage"]) for c, o, _ in outs], [(0, "bridging")] * 2)
        # No recipient: its own wallet on Ethereum, so no card for the owner.
        self.assertEqual(world.trades, [trade("1", amount="30")[:-2] + ["ot:eth:1:deposit:bridge", "--json"]])
        world.balances = {8453: 0.0, 1: 29.87}
        code, out, _ = go()
        self.assertEqual((code, out["stage"], out["amount_usd"]), (0, "sent", 29.87))
        sent = [(rail.USDC_ETHEREUM, DERIVE_DEPOSIT.lower(), 29.87, "ot:eth:1:deposit:send", True)]
        self.assertEqual((go()[1]["already_done"], world.sent, len(world.trades)), (True, sent, 1))

    def test_each_step_is_noted_so_the_portfolio_counts_the_deposit_as_on_its_way(self):
        import transit
        noted = []
        with mock.patch.object(transit, "note_deposit", lambda wallet, send=None: noted.append((wallet, send))):
            world, go, _ = self.two_step(30, {8453: 30.0, 1: 0.0})
            self.assertEqual(noted, [(DUTY_WALLET, None)])
            world.balances = {8453: 0.0, 1: 29.87}
            self.assertEqual(go()[1]["stage"], "sent")
        # The send is noted with Derive's deposit address, for `depositTo`; a plain send has no tradeId.
        wallet, send = noted[1]
        self.assertEqual((wallet, send["key"], send["usd"], send["chainId"], send["address"], send["wallet"]["balance"]),
                         (DUTY_WALLET, "ot:eth:1:deposit", 29.87, 1, DERIVE_DEPOSIT, 29.87))
        self.assertIn("txHash", send)

    def test_cash_on_ethereum_is_sent_without_a_bridge(self):
        world, _, [(code, out, _)] = self.two_step(40, {1: 40.0})
        self.assertEqual((out["stage"], world.trades, [s[2] for s in world.sent]), ("sent", [], [40.0]))

    def test_a_failed_bridge_or_one_landing_under_derives_floor_sends_nothing(self):
        world, go, _ = self.two_step(30, {8453: 30.0})
        world.ledger["ot:eth:1:deposit:bridge"] = {"state": "failed"}
        self.assertEqual([go()[0] for _ in range(2)], [2, 2])
        world, go, _ = self.two_step(12, {8453: 12.0})
        world.balances = {1: 9.5}
        with mock.patch.object(rail, "BRIDGE_LANDS", 0.5):
            code, _, err = go()
        self.assertEqual((code, "under the $10 Derive keeps" in err, world.sent), (2, True, []))

    BRIDGE = "ot:eth:1:deposit:bridge"
    CARD = {"state": "manual", "approvalStatus": "pending", "approvalId": 18245}

    def test_a_bridge_that_became_a_card_waits_on_it_then_bridges_once_signed_and_lands(self):
        world, go, _ = self.two_step(30, {8453: 30.0, 1: 0.0})
        world.ledger[self.BRIDGE] = self.CARD
        outs = [go() for _ in range(2)]
        self.assertEqual([(c, o["stage"], o["waiting_on"], o["approval_id"]) for c, o, _ in outs],
                         [(0, "waiting", "bridge", 18245)] * 2)
        world.ledger[self.BRIDGE] = {"state": "executed"}
        self.assertEqual(go()[1]["stage"], "bridging")
        world.balances = {8453: 0.0, 1: 29.87}
        self.assertEqual(go()[1]["stage"], "sent")
        self.assertEqual((len(world.trades), [s[2] for s in world.sent]), (1, [29.87]))

    def test_time_spent_as_a_card_does_not_count_against_the_bridges_wait(self):
        clock = [1_000_000.0]
        with mock.patch("time.time", lambda: clock[0]):
            world, go, _ = self.two_step(30, {8453: 30.0, 1: 0.0})
            world.ledger[self.BRIDGE] = self.CARD
            clock[0] += rail.BRIDGE_WAIT_SEC * 3
            self.assertEqual(go()[1]["stage"], "waiting")
            world.ledger[self.BRIDGE] = {"state": "executed"}
            self.assertEqual(go()[1]["stage"], "bridging")
            clock[0] += rail.BRIDGE_WAIT_SEC - 60
            self.assertEqual(go()[1]["stage"], "bridging")
            clock[0] += 120
            code, _, err = go()
        self.assertEqual((code, "has not reached Ethereum" in err, world.sent), (2, True, []))

    def test_a_bridge_card_unread_once_it_was_pending_still_waits(self):
        world, go, _ = self.two_step(30, {8453: 30.0, 1: 0.0})
        world.ledger[self.BRIDGE] = self.CARD
        go()
        with mock.patch.object(rail, "BRIDGE_WAIT_SEC", -1), \
                mock.patch.object(rail, "read_request", side_effect=rail.Unreadable("down")):
            self.assertEqual(go()[1]["stage"], "waiting")

    def test_a_bridge_card_rejected_ends_the_deposit_as_before(self):
        world, go, _ = self.two_step(30, {8453: 30.0, 1: 0.0})
        world.ledger[self.BRIDGE] = self.CARD
        go()
        world.ledger[self.BRIDGE] = {**self.CARD, "approvalStatus": "rejected"}
        code, _, err = go()
        self.assertEqual((code, "was not done (rejected)" in err), (2, True))
        self.assertEqual((go()[0], world.sent, len(world.trades)), (2, [], 1))

    def test_a_send_card_answers_its_approval_id(self):
        world, go, _ = self.two_step(40, {1: 40.0}, runs=0)
        world.send_answer = {"status": "manual_signing_required", "approvalId": 9}
        world.ledger["ot:eth:1:deposit:send"] = {"state": "manual", "approvalStatus": "pending", "approvalId": 9}
        self.assertEqual([(o["waiting_on"], o["approval_id"]) for _, o, _ in (go(), go())], [("send", 9)] * 2)

    def test_a_send_that_became_a_card_is_not_done_until_its_card_executes(self):
        world, go, [(code, out, _)] = self.two_step(40, {1: 40.0})
        self.assertEqual((code, out["stage"]), (0, "sent"))
        world, go, _ = self.two_step(40, {1: 40.0}, runs=0)
        world.send_answer = {"status": "manual_signing_required", "approvalId": 9}
        world.ledger["ot:eth:1:deposit:send"] = {"state": "manual", "approvalStatus": "pending"}
        self.assertEqual([go()[1]["stage"] for _ in range(2)], ["waiting"] * 2)
        world.ledger["ot:eth:1:deposit:send"] = {"state": "executed", "response": {"status": "executed"}}
        self.assertEqual((go()[1]["stage"], go()[1].get("already_done")), ("sent", True))
        self.assertEqual(len(world.sent), 1)

    def test_a_send_card_refused_ends_the_deposit_and_says_so(self):
        world, go, _ = self.two_step(40, {1: 40.0}, runs=0)
        world.send_answer = {"status": "manual_signing_required", "approvalId": 9}
        world.ledger["ot:eth:1:deposit:send"] = {"state": "manual", "approvalStatus": "pending"}
        go()
        world.ledger["ot:eth:1:deposit:send"] = {"state": "manual", "approvalStatus": "failed",
                                                 "approvalFailureReason": "published for copying"}
        code, _, err = go()
        self.assertEqual((code, "published for copying" in err, len(world.sent)), (2, True, 1))
        self.assertEqual(go()[0], 2)

    def test_a_send_whose_outcome_was_not_recorded_is_never_filed_again(self):
        with mock.patch.object(rail, "file_signature", side_effect=rail.Unreadable("timed out")):
            world, go, [(code, _, _)] = self.two_step(40, {1: 40.0})
        self.assertEqual([go()[1]["error"]["code"] for _ in range(2)], ["may_have_acted"] * 2)
        self.assertEqual((code, world.sent), (1, []))

    def test_a_chat_deposit_still_pays_derive_directly(self):
        world = World()
        code, out, _ = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 0)
        self.assertEqual(world.trades, [trade("1", DERIVE_DEPOSIT)])
        self.assertEqual(world.sent, [])

    def test_a_duty_without_a_wallet_of_its_own_moves_nothing_and_never_acts_as_the_main_wallet(self):
        world = World()
        world.wallets = [{**OWN_ROW, "boundDutyId": None, "label": "other"}]
        code, out, err = run(world, "--amount", "25", *KEY, env=IN_DUTY)
        self.assertEqual((code, out["ok"]), (2, False))
        self.assertIn("no Butler wallet of its own", err)
        self.assertEqual(world.trades, [])
        self.assertNotIn(["bevo-read", "me"], world.calls)

    def test_the_wallet_filed_under_its_label_is_its_own_as_the_duty_program_finds_it(self):
        labelled = {**OWN_ROW, "boundDutyId": None}
        env = {**IN_DUTY, "PARAMS": json.dumps({"WALLET_LABEL": "eth-puts"})}
        world = World()
        world.wallets, world.balances = [labelled], {1: 40.0}
        code, out, _ = run(world, "--amount", "40", *KEY, env=env)
        self.assertEqual((code, out["stage"]), (0, "sent"))
        self.assertEqual(world.prime_wallet, DUTY_WALLET)
        self.assertEqual(rail.own_wallet_row([labelled], "svc-1", "eth-puts"), labelled)
        # Bound to another duty, or two of them: not its own.
        self.assertIsNone(rail.own_wallet_row([{**labelled, "boundDutyId": "svc-2"}], "svc-1", "eth-puts"))
        self.assertIsNone(rail.own_wallet_row([labelled, {**labelled, "address": WALLET}], "svc-1", "eth-puts"))
        # The bound wallet wins over a labelled one.
        self.assertEqual(rail.own_wallet_row([labelled, {**OWN_ROW, "address": WALLET}], "svc-1", "eth-puts")
                         ["address"], WALLET)

    def test_an_unread_wallet_list_moves_nothing_and_never_guesses_the_main_wallet(self):
        world = World()
        world.wallets = None
        code, out, err = run(world, "--amount", "25", *KEY, env=IN_DUTY)
        self.assertEqual(code, 1)
        self.assertIn("/wallets", err)
        self.assertEqual(world.trades, [])
        self.assertNotIn(["bevo-read", "me"], world.calls)

    def test_outside_a_duty_the_wallet_list_is_never_read(self):
        world = World()
        code, _, _ = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 0)
        self.assertEqual(world.prime_wallet, WALLET)
        self.assertFalse([c for c in world.calls if c[:3] == ["bevo-read", "get", "/wallets"]])

    def test_home_sends_each_chain_from_its_own_wallet(self):
        world = World()
        world.wallets, world.balances = [OWN_ROW], {1: 296.995, 8453: 40.0, 10: 0.5}
        code, out, _ = run(world, "--idempotency-key", "home:svc-1:0", command="home", env=IN_DUTY)
        self.assertEqual(code, 0)
        self.assertEqual((out["status"], out["usd"], out["empty"]), ("sent", 336.99, True))
        sends = [c for c in world.calls if c[:2] == ["bevo-wallet", "withdraw"]]
        self.assertEqual([(c[c.index("--amount") + 1], c[c.index("--idempotency-key") + 1]) for c in sends],
                         [("296.99", "home:svc-1:0:1"), ("40.00", "home:svc-1:0:8453")])
        self.assertTrue(all(c[c.index("--wallet") + 1] == "eth-puts" for c in sends))

    def test_a_failed_send_says_whether_the_wallet_is_empty(self):
        world = World()
        world.wallets, world.balances, world.withdraw_fails = [OWN_ROW], {1: 50.0}, True
        code, out, _ = run(world, "--idempotency-key", "home:svc-1:0", command="home", env=IN_DUTY)
        self.assertEqual(code, 0)
        self.assertEqual((out["status"], out["empty"]), ("failed", False))

    def test_home_outside_a_duty_is_refused(self):
        world = World()
        code, _, err = run(world, "--idempotency-key", "home:x:0", command="home")
        self.assertEqual(code, 2)
        self.assertIn("only inside that duty", err)
        self.assertFalse([c for c in world.calls if c[:2] == ["bevo-wallet", "withdraw"]])


if __name__ == "__main__":
    unittest.main()
