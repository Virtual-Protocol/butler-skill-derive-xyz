"""Copy trading on Derive, offline: the doorbell a duty's fill rings, the commands a copy duty runs, its
exit (`venue.py withdraw` under a key), and what the verifier reads and is granted."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

import test_derive as td  # puts scripts/ on the path
from test_derive import (OPEN, OTHER_KEY, OWNER, OWNER_KEY, PUT, TRADE_KEY, TRADE_SIGNER, Harness, World, kind_of,
                         sub)
import derive  # noqa: E402
import fake_vault  # noqa: E402
import rail  # noqa: E402
import venue  # noqa: E402
import verifier_key  # noqa: E402

# --- copy trading: the `copy` report a duty's fill carries, and the commands a copy duty runs ---

CALL = "ETH-20261225-3600-C"
IN_DUTY = {"BEVO_SERVICE_ID": "svc-1"}


def position(name, amount, entry=None, mark=None):
    row = {"instrument_name": name, "amount": str(amount)}
    row.update({k: str(v) for k, v in (("average_price", entry), ("mark_price", mark)) if v is not None})
    return row


def key_row(expiry):
    return {"wallet": OWNER, "session_key": TRADE_SIGNER, "key": hex(TRADE_KEY), "expiry_sec": expiry}


TICKER = {"I": "3000", "M": "20", "a": "21", "A": "1000", "b": "19", "B": "1000", "maxp": "100", "minp": "0.1"}


def pending(usd, status="detected", **more):
    """A row of Derive's public pending deposits: money at the deposit address it has not credited yet."""
    return {"asset": derive.transit.DEPOSIT_USDC, "amount": str(int(usd * 1e6)), "status": status,
            "timestamp": int(derive.time.time() * 1000), "tx_hash": "0x1", **more}


class DutyWorld(World):
    """A duty's own run: its wallet (the owner's key here) signs every card at once; Derive fills each
    order at its limit and records it in its documented history shapes."""

    def __init__(self, *args, wallet_usdc=None, fills=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.ticker = self.ticker if kwargs.get("ticker") else dict(TICKER)
        self.pending_deposits, self.settlement_prices = [], {}
        self.wallet_usdc = {8453: 200.0} if wallet_usdc is None else wallet_usdc
        self.fills, self.no_signing, self.history_fails = fills, False, False
        self.trades, self.deposits, self.withdrawals = [], [], []
        self.pages, self.flow_key, self.flow_reads = None, True, []
        self.unbound, self.transfers, self.registered = [], [], []
        self.vault_actions, self.public_trades, self.eth = [], [], 3000
        self.order_answer = self.order_answer or self.fill_and_hold

    def fill_and_hold(self, p):
        amount = float(p["amount"]) if self.fills else 0.0
        order_id = "o-%d" % len(self.calls("private/order"))
        if amount:
            gross = float(p["limit_price"]) * amount
            usdc = self.subs[p["subaccount_id"]]["collaterals"][0]
            usdc["amount"] = str(float(usdc["amount"]) + (-(gross + 0.6) if p["direction"] == "buy" else gross - 0.6))
            self.trade_row(p["subaccount_id"], p["instrument_name"], p["direction"], p["limit_price"], amount,
                           order_id=order_id, hold=True)
        return {"order": {"order_id": order_id, "filled_amount": str(amount), "order_fee": "0.6",
                          "order_status": "filled" if amount else "cancelled", "limit_price": p["limit_price"]},
                "trades": [{"trade_price": p["limit_price"], "trade_amount": str(amount)}] if amount else []}

    def trade_row(self, sid, name, direction, price, amount, order_id="", quote_id=None, role="taker", at=None,
                  hold=True, **more):
        """A row as private/get_trade_history documents it; `hold` moves the position as Derive shows it."""
        at = at if at is not None else int(derive.time.time() * 1000) + len(self.trades)
        self.trades.append({"trade_id": "t-%04d" % (len(self.trades) + 1), "subaccount_id": sid,
                            "order_id": order_id, "quote_id": quote_id, "rfq_id": None, "block_trade_id": None,
                            "instrument_name": name, "direction": direction, "trade_price": str(price),
                            "trade_amount": str(amount), "trade_fee": "0.6", "extra_fee": "0",
                            "expected_rebate": "0", "index_price": "3000", "mark_price": "20", "label": "",
                            "op_uuid": "op", "timestamp": at, "liquidity_role": role, "is_transfer": False,
                            "realized_pnl": "0", "realized_pnl_excl_fees": "0", "batch_status": "Settled",
                            "tx_hash": None, **more})
        if hold:
            self.hold(sid, name, amount if direction == "buy" else -amount)

    def hold(self, sid, name, delta):
        held = self.subs[sid]["positions"]
        row = next((r for r in held if r["instrument_name"] == name), None)
        if row is None:
            held.append(position(name, delta))
        else:
            row["amount"] = str(round(float(row["amount"]) + delta, 9))
            if abs(float(row["amount"])) < 1e-12:
                held.remove(row)

    def d_private_get_trade_history(self, p):
        if self.history_fails:
            return {"error": {"code": -32000, "message": "Internal error"}}
        rows = [t for t in self.trades if t["subaccount_id"] == p["subaccount_id"]
                and t["timestamp"] >= (p.get("from_timestamp") or 0)
                and (not p.get("order_id") or t["order_id"] == p["order_id"])]
        size, page = p.get("page_size") or 100, p.get("page", 1)
        pages = self.pages or max(1, -(-len(rows) // size))
        return {"subaccount_id": p["subaccount_id"], "trades": rows[(page - 1) * size:page * size],
                "pagination": {"num_pages": pages, "count": len(rows)}}

    def d_private_get_deposit_history(self, p):
        self.flow_reads.append(p)
        return {"deposits": self.deposits} if self.flow_key else {}

    def d_private_get_withdrawal_history(self, p):
        self.flow_reads.append(p)
        return {"withdrawals": self.withdrawals} if self.flow_key else {}

    def d_public_get_subaccounts(self, p):
        return {"wallet": p["wallet"], "subaccount_ids": sorted(self.subs) + self.unbound}

    def d_private_get_erc20_transfer_history(self, p):
        self.flow_reads.append(p)
        return {"transfers": self.transfers}

    def d_private_get_vault_request_history(self, p):
        return {"wallet": p["wallet"], "actions": self.vault_actions, "pagination": {"num_pages": 1, "count": 0}}

    def d_public_get_all_currencies(self, p):
        return [{"currency": "ETH", "spot_price": str(self.eth), "spot": [{"name": "ETH"}]},
                {"currency": "WEETH", "spot_price": "3300", "spot": [{"name": "WEETH"}]}]

    def d_public_get_trade_history(self, p):
        return {"trades": [t for t in self.public_trades if t["trade_id"] == p["trade_id"]]}

    def d_public_get_pending_deposits(self, p):
        if isinstance(self.pending_deposits, Exception):
            return self.pending_deposits
        return {"pending_deposits": self.pending_deposits}

    def d_public_get_liquidation_history(self, p):
        return {"auctions": [], "pagination": {"num_pages": 0, "count": 0}}

    def d_public_get_option_settlement_prices(self, p):
        return {"expiries": [{"utc_expiry_sec": e, "price": str(v)} for e, v in self.settlement_prices.items()]}

    def d_private_set_session_key(self, p):
        if not self.subs:
            # As Derive answers a wallet it holds no account for.
            return {"error": {"code": 14000, "message": "Requested account does not exist."}}
        self.registered.append(p)
        return {"public_session_key": p["public_session_key"], "subaccount_ids": sorted(self.subs)}

    def d_private_withdraw(self, p):
        main = self.subs[p["subaccount_id"]]["collaterals"][0]
        main["amount"] = str(round(float(main["amount"]) - float(p["amount_in_underlying"]), 6))
        return {"status": "requested"}

    def run(self, argv, **kw):
        argv = list(argv)
        if argv[:3] == ["bevo-read", "get", "/wallets"]:
            body = {"wallets": [{"label": "copy", "address": OWNER, "chainType": "ethereum", "status": "active",
                                 "boundDutyId": "svc-1"}]}
        elif argv[:3] == ["bevo-wallet", "list", "--fresh"]:
            body = {"wallets": [{"label": "copy", "address": OWNER, "status": "active", "balances": [
                {"chainId": c, "symbol": "USDC", "amount": str(v)} for c, v in self.wallet_usdc.items()]}]}
        elif "--auto-execute" in argv and argv[:2] in (["acp", "wallet"], ["bevo-wallet", "sign-typed-data"]):
            if self.no_signing:  # a copy that is copying: the server signs nothing
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="refused: copying")
            self.filed.append(argv)
            self.sign(argv, OWNER_KEY)
            key = self.flag(argv, "--idempotency-key")
            body = {"status": "signed", **self.cards[key]["approvalOutcome"]}
            # As the server records a signature it made at once: no card, so no approvalOutcome.
            self.cards[key] = {"state": "executed", "approvalStatus": None, "response": body}
        else:
            return super().run(argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")


class InDuty(Harness):
    def setUp(self):
        super().setUp()
        # copy-setup's in-run wait reads this clock, which only its own sleeps move.
        self.clock, self.slept = [0.0], []
        for p in (mock.patch.dict(os.environ, IN_DUTY), mock.patch.object(derive, "COPYING", False),
                  mock.patch.object(derive, "COPY_RUN_WAIT_SEC", 0),
                  # For good it would disarm the fake vault for every later test of the process.
                  mock.patch.object(venue.portfolio, "read_only", lambda: None),
                  mock.patch("account.ethereum_usdc", lambda wallet: {"usdc": None}),
                  mock.patch.object(derive, "landing_clock", lambda: self.clock[0]),
                  mock.patch.object(derive, "landing_sleep",
                                    lambda s: self.slept.append(s) or self.clock.__setitem__(0, self.clock[0] + s))):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, world, *argv, code=0):
        self.vault.signs = 0  # the vault's signs a minute: each command is a run of its own
        got, out, err = self.run_cli(world, *argv)
        self.assertEqual(got, code, err)
        return out

    def age(self, kind, key, field, sec):
        """Moves a time kept in a copy command's state `sec` seconds back."""
        st = derive.CopyState(kind, key)
        st.data[field] -= sec
        st.save()


class LeaderReport(InDuty):
    """A duty's confirmed fill rings the doorbell: `copy` is the schema and copy-watch's key."""

    def trade(self, world, argv):
        self.assertEqual(self.cli(world, *argv)["waiting_for"], "approval")
        return self.cli(world, *argv)

    def test_a_fill_rings_with_its_key_alone(self):
        out = self.trade(DutyWorld(subs=[sub(7, 1, 1000)]), OPEN)
        self.assertEqual(out["copy"], {"schema": 1, "idempotencyKey": "derive-xyz:7:o-1"})
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.2)])])
        out = self.trade(world, ["close", "--instrument", PUT, "--size", "0.1", "--max-cost", "5",
                                 "--idempotency-key", "k:c"])
        self.assertEqual(out["copy"], {"schema": 1, "idempotencyKey": "derive-xyz:7:o-1"})
        self.assertEqual(derive.amount_text(1000000.0), "1000000")  # never 1e+06 in a key
        self.assertIsNone(derive.leader_report(7, {"filled": 0.0, "order_id": "o-1"}))

    def test_no_wallet_read_and_no_doorbell_outside_a_duty(self):
        with mock.patch.object(rail, "wallet_usdc", side_effect=AssertionError("read")):
            self.assertIn("copy", self.trade(DutyWorld(), OPEN))
        os.environ.pop("BEVO_SERVICE_ID")
        world, argv = World(), OPEN[:-1] + ["k:chat"]
        self.run_cli(world, *argv)
        world.sign()
        self.assertNotIn("copy", self.run_cli(world, *argv)[1])


def copy_action(**changes):
    return json.dumps({"v": 3, "verb": "open", "venue": "derive-xyz", "market": "options", "mode": "market",
                       "instrument": {"positionKey": PUT}, "side": "short",
                       "size": {"basis": "cash", "cashFraction": 0.25}, "leaderFill": {"priceUsd": 20.0},
                       "book": {"cashUsd": 0.0}, **changes})


CLOSE_ALL = {"verb": "close", "size": {"basis": "position", "positionFraction": 1}}


class CopyCommand(InDuty):
    def copy(self, world, act=None, key="copy:d1:sig:12", code=0):
        return self.cli(world, "copy", "--action", act or copy_action(), "--idempotency-key", key, code=code)

    def test_a_short_put_is_sized_to_its_share_placed_once_and_signed_by_the_key_alone(self):
        world = DutyWorld(subs=[sub(7, 1, 1200)])
        world.no_signing = True
        out = self.copy(world)
        self.assertEqual(out, {"ok": True, "status": "executed",
                               "fill": {"quantity": 0.1, "amountUsd": 1.9, "price": 19.0, "venueRef": "o-1"}})
        [o] = world.calls("private/order")
        # 25% of the $1,200 at Derive locks $300: 0.1 of the 3,000 put, at the leader's $20 less 5% or more.
        self.assertEqual((o["direction"], o["amount"], o["limit_price"], o["signer"], o["label"]),
                         ("sell", "0.1", "19", TRADE_SIGNER,
                          "cp-" + hashlib.sha256(b"copy:d1:sig:12").hexdigest()[:20]))
        self.assertEqual((self.copy(world), world.filed, len(world.calls("private/order"))), (out, [], 1))
        self.assertNotIn("copy", rail.load_approval("copy:d1:sig:12:trade")["outcome"])

    def test_a_long_an_rfq_and_closes(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        self.copy(world, copy_action(instrument={"positionKey": CALL}, side="long",
                                     size={"basis": "cash", "cashFraction": 0.1}, book={"cashUsd": 0}), key="l")
        self.assertEqual([(o["direction"], o["amount"], o["limit_price"]) for o in world.calls("private/order")],
                         [("buy", "4.53", "21")])
        quote = {"best_quote": {"quote_id": "q1", "status": "open", "direction": "buy", "legs": [
            {"instrument_name": PUT, "amount": "0.1", "price": "19.5", "direction": "sell"}]}, "estimated_fee": "0.5"}
        world = DutyWorld(subs=[sub(7, 1, 1200)], quotes=[quote])
        self.assertEqual(self.copy(world, copy_action(mode="rfq"))["status"], "executed")
        self.assertEqual((world.calls("private/order"), len(world.calls("private/execute_quote"))), ([], 1))
        self.assertEqual(world.calls("private/send_rfq")[0]["label"], derive.order_label("copy:d1:sig:12", "cp-"))
        world = DutyWorld(subs=[sub(7, 1, 2000, positions=[position(PUT, -0.4)])])
        self.copy(world, copy_action(verb="close", size={"basis": "position", "positionFraction": 0.5}), key="c1")
        self.copy(world, copy_action(verb="close", size={"basis": "position", "positionFraction": 0.9995}), key="c2")
        self.assertEqual([(o["direction"], o["amount"], o.get("reduce_only")) for o in world.calls("private/order")],
                         [("buy", "0.2", True), ("buy", "0.2", True)])

    def test_an_open_is_held_to_the_leader_and_the_mark_whichever_guards_the_copy_more(self):
        # Mark 20. A sale after a leader who sold at 15 takes at least 18 (the mark less 10%).
        for bid, status in (("18", "executed"), ("17.9", "skipped")):
            world = DutyWorld(subs=[sub(7, 1, 12000)],
                              ticker={"I": "3000", "M": "20", "a": "21", "b": bid, "maxp": "100", "minp": "0.1"})
            self.assertEqual(self.copy(world, copy_action(leaderFill={"priceUsd": 15.0}), key="s:" + bid)["status"],
                             status, bid)
        # A buy after a leader who paid 25 pays at most 22 (the mark plus 10%), not 26.25.
        for ask, status in (("22", "executed"), ("22.1", "skipped")):
            world = DutyWorld(subs=[sub(7, 1, 1000)],
                              ticker={"I": "3000", "M": "20", "a": ask, "b": "19", "maxp": "100", "minp": "0.1"})
            self.assertEqual(self.copy(world, copy_action(side="long", leaderFill={"priceUsd": 25.0}),
                                       key="b:" + ask)["status"], status, ask)

    def test_a_cheap_option_is_bought_across_its_spread_for_at_most_a_dollar_over_the_mark(self):
        # As seen live: the ask 8% over the mark, and the copy held to 5% never filled.
        cheap = {"I": "1459", "M": "7.767", "a": "8.4", "b": "7.9", "A": "3", "B": "2", "maxp": "40", "minp": "0.1"}
        world = DutyWorld(subs=[sub(7, 1, 14.9)], ticker=cheap)
        self.copy(world, copy_action(instrument={"positionKey": CALL}, side="long", leaderFill={"priceUsd": 8.4},
                                     size={"basis": "cash", "cashFraction": 0.267}), key="c")
        [o] = world.calls("private/order")
        self.assertEqual((o["direction"], o["amount"], o["limit_price"]), ("buy", "0.37", "8.7"))
        # The leader who paid far over is followed for a dollar over the mark in all, not per contract.
        world = DutyWorld(subs=[sub(7, 1, 14.9)], ticker=cheap)
        self.copy(world, copy_action(instrument={"positionKey": CALL}, side="long", leaderFill={"priceUsd": 20.0},
                                     size={"basis": "cash", "cashFraction": 0.267}), key="d")
        [o] = world.calls("private/order")
        self.assertLessEqual((float(o["limit_price"]) - 7.767) * float(o["amount"]), 1)

    def test_skips_and_each_answer_kept_under_its_key(self):
        cases = [("nothing_held", [], copy_action(**CLOSE_ALL)),
                 ("nothing_held", [position(PUT, 0.3)], copy_action(**CLOSE_ALL)),
                 ("price_unknown", [], copy_action(leaderFill={})),
                 ("below_minimum", [], copy_action(size={"basis": "cash", "cashFraction": 0.001})),
                 ("fraction_unknown", [], copy_action(size={"basis": "cash", "cashFraction": 1.5})),
                 ("unsupported", [], copy_action(instrument={"positionKey": CALL})),
                 ("unsupported", [], "not json"),
                 ("expired", [], copy_action(expiresAt="2020-01-01T00:00:00Z"))]
        for i, (reason, held, act) in enumerate(cases):
            world = DutyWorld(subs=[sub(7, 1, 1000, positions=held)])
            out = self.copy(world, act, key="k:%d" % i)
            self.assertEqual(out, {"ok": True, "status": "skipped", "reason": reason}, reason)
            self.assertEqual((self.copy(world, copy_action(), key="k:%d" % i), world.calls("private/order")),
                             (out, []), reason)
        world = DutyWorld(subs=[sub(7, 1, 20)])
        self.assertEqual(self.copy(world, copy_action(book={"cashUsd": 10000}), key="s")["reason"], "venue_cash_short")
        world = DutyWorld(subs=[sub(7, 1, 1000)], fills=False)
        missed = self.copy(world, key="n")
        self.assertEqual(missed["reason"], "not_filled")
        self.assertIn("nobody took it at", missed["detail"])
        tried, world.fills = len(world.calls("private/order")), True
        self.assertEqual((self.copy(world, key="n"), len(world.calls("private/order"))), (missed, tried))

    def fill_on(self, world, nth):
        """Nobody takes an order before the `nth`."""
        def sleep(sec):
            self.slept.append(sec)
            self.clock[0] += sec
            world.fills = len(world.calls("private/order")) >= nth - 1
        world.fills = nth <= 1
        return mock.patch.object(derive, "landing_sleep", sleep)

    def test_an_open_nobody_took_goes_again_at_the_same_bound_until_its_minute_or_its_expiry_is_up(self):
        world = DutyWorld(subs=[sub(7, 1, 1200)])
        with self.fill_on(world, 3):
            out = self.copy(world)
        orders = world.calls("private/order")
        self.assertEqual((out["status"], len(orders), self.slept), ("executed", 3, [derive.COPY_RETRY_SEC] * 2))
        self.assertEqual(len({o["label"] for o in orders}), 1)  # the label names the copied action's fills
        self.assertEqual(len({o["limit_price"] for o in orders}), 1)
        self.assertEqual(self.copy(world), out)
        self.slept.clear()
        world = DutyWorld(subs=[sub(7, 1, 1200)], fills=False)
        self.assertEqual(self.copy(world, key="never")["reason"], "not_filled")
        self.assertEqual(sum(self.slept), derive.COPY_OPEN_RETRY_SEC)
        world = DutyWorld(subs=[sub(7, 1, 1200)], fills=False)
        with mock.patch.object(derive, "expired", lambda a: len(world.calls("private/order")) >= 2):
            self.assertEqual(self.copy(world, copy_action(expiresAt="2099-01-01T00:00:00Z"), key="late")["reason"],
                             "not_filled")
        self.assertEqual(len(world.calls("private/order")), 2)

    def test_a_close_nobody_took_widens_its_bound_by_steps_and_a_resend_carries_on(self):
        # Mark 20, and 4 sold back: a dollar over the whole is $0.25 each, so the share of the mark counts.
        act = dict(CLOSE_ALL)
        for ask, retry, orders in (("22", 0, 1), ("22.9", 0, 1), ("24.9", 0, 1), ("25.1", 0, 0), ("25.1", 2, 1),
                                   ("28.1", 9, 0)):
            world = DutyWorld(subs=[sub(7, 1, 20000, positions=[position(PUT, -4)])],
                              ticker={"I": "3000", "M": "20", "a": ask, "b": "19", "maxp": "100", "minp": "0.1"})
            out = self.copy(world, copy_action(**act, retry=retry), key="w:%s:%d" % (ask, retry))
            self.assertEqual((out["status"], len(world.calls("private/order"))),
                             ("executed" if orders else "skipped", orders), (ask, retry, out))
        self.assertIn("inside your ceiling", out["detail"])

    def test_an_order_that_may_have_traded_or_was_refused_for_cash_is_never_tried_again(self):
        world = DutyWorld(subs=[sub(7, 1, 1200)])
        for exc, reason in ((derive.Anomaly("its outcome is unknown"), "unclear"),
                            (derive.Refused("only $3.00 is free"), "venue_cash_short"),
                            (derive.Refused("the key was refused"), "not_filled")):
            with mock.patch.object(derive, "trade", side_effect=exc) as trade:
                self.assertEqual(self.copy(world, key="x:" + str(exc))["reason"], reason)
            self.assertEqual((trade.call_count, self.slept), (1, []))

    def test_a_copied_open_never_measures_past_its_share_fees_included(self):
        cheap = {"I": "3000", "M": "0.5", "a": "0.5", "b": "0.4", "maxp": "100", "minp": "0.1"}
        cases = [(cheap, CALL, "long", 0.5), (None, CALL, "long", 20.0), (None, PUT, "short", 20.0)]
        for i, (ticker, name, side, price) in enumerate(cases):
            for fraction in (0.01, 0.3, 1.0):
                world = DutyWorld(subs=[sub(7, 1, 1000)], ticker=ticker, wallet_usdc={})

                def fill(p, world=world):
                    n, at = float(p["amount"]), float(p["limit_price"])
                    mark = float(world.ticker["M"])
                    fee = 0.5 + min(0.9 * n, 0.125 * mark * n)
                    usdc = world.subs[7]["collaterals"][0]
                    gross = at * n
                    usdc["amount"] = str(float(usdc["amount"])
                                         + (-(gross + fee) if p["direction"] == "buy" else gross - fee))
                    world.trade_row(7, name, p["direction"], at, n, order_id="o-1", trade_fee=str(fee),
                                    label=p["label"])
                    return {"order": {"order_id": "o-1", "filled_amount": p["amount"], "order_fee": str(fee),
                                      "order_status": "filled", "limit_price": p["limit_price"]},
                            "trades": [{"trade_price": p["limit_price"], "trade_amount": p["amount"]}]}
                world.order_answer = fill
                cursor = self.cli(world, "copy-watch")["cursor"]
                act = copy_action(instrument={"positionKey": name}, side=side, leaderFill={"priceUsd": price},
                                  size={"basis": "cash", "cashFraction": fraction}, book={"cashUsd": 500.0})
                got = self.copy(world, act, key="s:%d:%s" % (i, fraction))
                if got["status"] == "skipped":
                    self.assertEqual(fraction, 0.01, got)  # too small to trade
                    self.assertIn(got["reason"], ("below_minimum", "venue_cash_short"))
                    continue
                [seen] = self.cli(world, "copy-watch", "--cursor", cursor)["fills"]
                # The share of the copy's whole cash: at Derive before it, plus the book's. Only what is
                # at Derive can be spent.
                whole = seen["venueCashBeforeUsd"] + 500.0
                share = seen["spendUsd"] / whole
                self.assertLessEqual(share, fraction * 1.0001, (i, fraction))
                self.assertGreater(share, min(fraction, seen["venueCashBeforeUsd"] / whole) * 0.8, (i, fraction))

    def test_an_open_is_sized_on_the_copy_s_whole_cash_and_spends_only_what_is_at_derive(self):
        # $600 at Derive and $600 elsewhere (the wallet and the copy's other skills): 25% of $1,200
        # locks $300, 0.1 of the 3,000 put; venue cash alone would have made it 0.05.
        sizes = []
        for key, fraction, book in (("w1", 0.25, 600.0), ("w2", 1.0, 600.0), ("w3", 0.25, None)):
            world = DutyWorld(subs=[sub(7, 1, 600)])
            self.copy(world, copy_action(size={"basis": "cash", "cashFraction": fraction}, book={"cashUsd": book}),
                      key=key)
            sizes += [o["amount"] for o in world.calls("private/order")]
        # All of it at 100% is capped at the $600 at Derive; an unread book counts as nothing.
        self.assertEqual(sizes, ["0.1", "0.2", "0.05"])

    def test_the_copy_s_share_is_the_leader_s_up_to_the_whole_percent(self):
        for given, want in ((49.5, 50), (50, 50), (0.2, 1), (100, 100), (120, 100), ("50", 100), (None, 100), (True, 100)):
            self.assertEqual(derive.copy_pct({"collateralPct": given}), want, given)
        self.assertEqual(derive.copy_reason(Exception("Derive refused: insufficient margin")), "margin")

    def test_an_open_against_the_side_it_holds_is_skipped(self):
        for held, act in ((position(PUT, 0.3), copy_action()),
                          (position(PUT, -0.3), copy_action(side="long"))):
            world = DutyWorld(subs=[sub(7, 1, 1000), sub(8, 1, 0, positions=[held])])
            self.assertEqual(self.copy(world, act, key="o:%s" % held["amount"])["reason"], "opposite_held")
            self.assertEqual(world.calls("private/order"), [])

    def test_a_close_is_bounded_at_the_mark_wherever_the_leader_filled(self):
        for i, (held, side, leader) in enumerate(((-0.1, "short", 2.0), (0.1, "long", 90.0), (0.1, "long", None))):
            world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, held)])])
            act = copy_action(side=side, leaderFill={"priceUsd": leader} if leader else {}, **CLOSE_ALL)
            self.assertEqual(self.copy(world, act, key="x:%d" % i)["status"], "executed")
            [o] = world.calls("private/order")
            self.assertEqual((o["direction"], o["limit_price"], o["reduce_only"]),
                             ("buy", "21.7", True) if side == "short" else ("sell", "18.4", True))
        cheap = {"I": "3000", "M": "0.1", "a": "0.2", "b": "0.1", "maxp": "100", "minp": "0.1"}
        for held, side, limit in ((-0.1, "short", "0.4"), (0.1, "long", "0.1")):
            world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, held)])], ticker=cheap)
            self.copy(world, copy_action(side=side, **CLOSE_ALL), key="t:%s" % side)
            self.assertEqual([o["limit_price"] for o in world.calls("private/order")], [limit], side)

    def test_an_unclear_outcome_is_answered_from_what_was_recorded(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        out = {"filled_size": 0.1, "premium_usd": 0.0, "avg_price": 0.03, "order_id": "o-1"}
        with mock.patch.object(derive, "trade", side_effect=derive.Anomaly("sold under the floor", out)):
            first = self.copy(world, key="a1")
        self.assertEqual(first["fill"], {"quantity": 0.1, "amountUsd": 0.003, "price": 0.03, "venueRef": "o-1"})
        with mock.patch.object(derive, "trade", side_effect=derive.Anomaly("may have traded")):
            self.assertEqual(self.copy(world, key="a2")["reason"], "unclear")
        self.assertEqual((self.copy(world, key="a1"), self.copy(world, key="a2")["reason"]), (first, "unclear"))
        self.assertEqual(derive.executed({"filled_size": 1, "avg_price": 1e-9})["fill"]["amountUsd"], 1e-6)

    def test_a_failed_run_is_exit_1_and_a_saved_trade_past_its_signal_is_never_sent(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        for failure in (rail.Unreadable("Derive did not answer"), KeyError("order")):
            with mock.patch.object(derive, "execute_trade", side_effect=failure):
                self.assertEqual(self.copy(world, key="f", code=1)["error"]["code"], "unreadable")
        self.assertEqual((self.copy(world, key="f")["status"], len(world.calls("private/order"))), ("executed", 1))
        soon = derive.time.strftime("%Y-%m-%dT%H:%M:%SZ", derive.time.gmtime(derive.time.time() + 60))
        with mock.patch.object(derive, "trade", side_effect=rail.Unreadable("down")):
            self.copy(world, copy_action(expiresAt=soon), key="late", code=1)
        with mock.patch.object(derive, "expired", lambda action: bool(action.get("expiresAt"))):
            self.assertEqual(self.copy(world, copy_action(expiresAt=soon), key="late")["reason"], "expired")
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_a_key_in_its_renewal_window_is_used_and_a_lapsed_one_files_nothing(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.no_signing = True
        self.vault.put(OWNER, key_row(int(derive.time.time()) + 5 * 86400))
        self.assertEqual(self.copy(world, key="r1")["status"], "executed")
        self.vault.put(OWNER, key_row(1))
        self.assertEqual((self.copy(world, key="r2")["reason"], world.filed), ("not_ready", []))

    def test_a_vault_signing_too_often_is_run_again_never_a_skipped_action(self):
        world = DutyWorld(subs=[sub(7, 1, 1200)])
        for left in (0, 1, 1):  # busy at the read's login, at the trade's, and as the order is signed
            with mock.patch.object(fake_vault, "SIGNS_PER_MINUTE", left):
                got, out, _ = self.run_signing(world, "copy", "--action", copy_action(), "--idempotency-key", "busy")
            self.assertEqual((got != 0, out["ok"], world.calls("private/order")), (True, False, []), left)
        self.assertEqual((self.copy(world, key="busy")["status"], len(world.calls("private/order"))), ("executed", 1))

    def run_signing(self, world, *argv):
        self.vault.signs = 0
        return self.run_cli(world, *argv)

    def test_an_approval_is_written_whole(self):
        rail.save_approval({"key": "k:whole", "status": "filed"})
        with mock.patch("json.dump", side_effect=OSError("disk full")), self.assertRaises(OSError):
            rail.save_approval({"key": "k:whole", "status": "done"})
        self.assertEqual(rail.load_approval("k:whole")["status"], "filed")

    def test_outside_a_copy_duty_each_copy_command_is_refused(self):
        os.environ.pop("BEVO_SERVICE_ID")
        for argv in (["copy", "--action", copy_action()], ["copy-exit"], ["copy-setup"]):
            out = self.cli(World(), *argv, "--idempotency-key", "k", code=2)
            self.assertEqual((out["ok"], out["error"]["code"]), (False, "refused"))
        self.assertFalse(self.cli(World(), "copy-watch", code=2)["ok"])


class CopySetup(InDuty):
    def setup_run(self, world, key="copysetup:d1"):
        return self.cli(world, "copy-setup", "--idempotency-key", key)

    def deposits(self, *answers):
        calls = []

        def deposit(amount, key, mode):
            calls.append((amount, key))
            answer = answers[min(len(calls), len(answers)) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return calls, mock.patch.object(rail, "deposit", deposit)

    def reason(self, world, key="copysetup:d1"):
        out = self.setup_run(world, key)
        return "ready" if out["ready"] else out.get("reason") or "fatal:" + out["fatal"]

    def test_it_deposits_all_its_cash_waits_for_it_and_then_stays_ready(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 49.874, 1: 0.5})
        calls, patch = self.deposits({"stage": "bridging"}, {"stage": "sent", "amount_usd": 50.37})
        with patch:
            self.assertEqual([self.reason(world), self.reason(world)], ["setting_up"] * 2)
            world.wallet_usdc = {}
            self.assertEqual(self.reason(world), "setting_up")
            world.subs = {7: sub(7, 1, 50.37)}
            self.assertEqual(self.reason(world), "ready")
        self.assertEqual(calls, [(50.37, "copysetup:d1:deposit:0")] * 2)
        world.subs = {7: sub(7, 1, 40, positions=[position("ETH-20261225-400-P", -0.1, mark=2)])}
        self.assertEqual(self.reason(world), "ready")  # its cash now backs a put: still ready

    def test_a_bridge_waiting_on_its_card_is_setting_up_and_not_yet_bridged(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        waiting = {"stage": "waiting", "waiting_on": "bridge", "approval_id": 18245}
        calls, patch = self.deposits({"stage": "bridging"}, waiting, {"stage": "bridging"})
        with patch:
            outs = [self.setup_run(world) for _ in range(3)]
        self.assertEqual([o["reason"] for o in outs], ["setting_up"] * 3)
        self.assertEqual(list(outs[-1]["stages"]), ["cash", "bridge"])
        self.assertEqual(set(calls), {(40.0, "copysetup:d1:deposit:0")})
        self.assertEqual(sum(self.slept), 3 * derive.COPY_LANDING_WAIT_SEC)

    def test_one_run_takes_a_deposit_from_its_bridge_to_ready(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={8453: 30.0})
        calls, patch = self.deposits({"stage": "bridging"}, {"stage": "bridging"},
                                     {"stage": "sent", "amount_usd": 30.0})
        with patch, self.credit_after(world, 5, {7: sub(7, 1, 30.0)}):
            out = self.setup_run(world)
        self.assertTrue(out["ready"])
        self.assertEqual(list(out["stages"]), ["cash", "bridge", "bridged", "sent", "credited", "key", "ready"])
        self.assertEqual(self.slept, [derive.COPY_LANDING_POLL_SEC] * 5)
        self.assertEqual(calls, [(30.0, "copysetup:d1:deposit:0")] * 3)

    def test_a_new_copy_wallet_deposits_before_its_trading_key_and_sets_the_key_up_after(self):
        self.vault.items.clear()  # a new copy wallet: no trading key yet
        world = DutyWorld(subs=[], wallet_usdc={8453: 30.0})
        calls, patch = self.deposits({"stage": "sent", "amount_usd": 30.0})
        with patch:
            self.assertEqual(self.reason(world), "setting_up")
            self.assertEqual(world.calls("private/set_session_key"), [])
            world.wallet_usdc, world.subs = {}, {7: sub(7, 1, 30.0)}
            self.assertEqual(self.reason(world), "ready")
        self.assertEqual((len(calls), len(world.registered)), (1, 1))

    def credit_after(self, world, polls, subs):
        """Derive shows the deposit after the run's `polls`-th wait."""
        def sleep(sec):
            self.slept.append(sec)
            self.clock[0] += sec
            if len(self.slept) == polls:
                world.wallet_usdc, world.subs = {}, subs
        return mock.patch.object(derive, "landing_sleep", sleep)

    def test_a_run_waits_for_its_deposit_to_land_then_sets_the_key_up_and_is_ready(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={8453: 30.0})
        calls, patch = self.deposits({"stage": "sent", "amount_usd": 30.0})
        with patch, self.credit_after(world, 3, {7: sub(7, 1, 30.0)}):
            got, out, err = self.run_cli(world, "copy-setup", "--idempotency-key", "copysetup:d1")
        self.assertEqual((got, out["ready"], len(calls), len(world.registered)), (0, True, 1, 1))
        self.assertEqual(self.slept, [derive.COPY_LANDING_POLL_SEC] * 3)
        self.assertEqual(list(out["stages"]), ["cash", "sent", "credited", "key", "ready"])
        self.assertTrue(set(out["stages"]) <= set(derive.COPY_STAGES))
        for name, at in out["stages"].items():
            self.assertRegex(at, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertIn("copy-setup: %s at %s" % (name, at), err)
        again = self.setup_run(world)
        self.assertEqual((again, len(calls)), (out, 1))

    def test_a_deposit_slower_than_the_wait_is_setting_up_and_never_filed_twice(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0, 1: 0.2})
        passes = derive.COPY_LANDING_WAIT_SEC // derive.COPY_LANDING_POLL_SEC + 1
        calls, patch = self.deposits(*[{"stage": "bridging"}] * passes, {"stage": "sent", "amount_usd": 40.2})
        with patch:
            first = self.setup_run(world)
            self.assertEqual((first["reason"], list(first["stages"])), ("setting_up", ["cash", "bridge"]))
            self.assertEqual((sum(self.slept), len(calls)), (derive.COPY_LANDING_WAIT_SEC, passes))
            out = self.setup_run(world)
            self.assertEqual(out["reason"], "setting_up")
            self.assertEqual(sum(self.slept), 2 * derive.COPY_LANDING_WAIT_SEC)
            self.assertEqual(list(out["stages"]), ["cash", "bridge", "bridged", "sent"])
            self.assertEqual({k: out["stages"][k] for k in first["stages"]}, first["stages"])
            world.wallet_usdc = {}
            again = self.setup_run(world)
            self.assertEqual((again["reason"], again["stages"]), ("setting_up", out["stages"]))
            with self.credit_after(world, len(self.slept) + 1, {7: sub(7, 1, 40.2)}):
                self.assertTrue(self.setup_run(world)["ready"])
        self.assertEqual(calls, [(40.2, "copysetup:d1:deposit:0")] * (passes + 1))

    def test_a_failed_read_mid_wait_answers_setting_up(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 30.0})
        _, patch = self.deposits({"stage": "sent", "amount_usd": 30.0})
        reads = []

        def ids(wallet):
            reads.append(wallet)
            if len(reads) > 1:
                raise rail.Unreadable("Derive did not answer")
            return []
        with patch, mock.patch("account.derive_subaccount_ids", ids):
            out = self.setup_run(world)
        self.assertEqual((out["reason"], list(out["stages"]), len(reads)), ("setting_up", ["cash", "sent"], 2))

    def test_ready_counts_what_the_account_is_worth(self):
        world = DutyWorld(subs=[sub(7, 1, 5, positions=[position(CALL, 1, mark=30)])], wallet_usdc={})
        self.assertEqual(self.reason(world), "ready")

    def test_a_deposit_sent_or_unclear_is_waited_for_never_filed_again_or_called_too_small(self):
        world = DutyWorld(subs=[], wallet_usdc={1: 40.0})
        calls, patch = self.deposits(rail.MayHaveActed("not recorded"))
        with patch:
            self.assertEqual([self.reason(world), self.reason(world)], ["setting_up"] * 2)
        world.wallet_usdc = {}
        self.age("setup", "copysetup:d1", "first_at", derive.COPY_FUNDING_WAIT_SEC + 1)
        st = derive.CopyState("setup", "copysetup:d1")
        st.data["sent"]["at"] -= derive.COPY_CREDIT_WAIT_SEC + 1
        st.save()
        self.assertEqual((self.reason(world), len(calls)), ("setting_up", 1))

    def test_too_little_is_fatal_only_after_the_funding_wait_and_dust_is_not_funding(self):
        for cash in (10.5, 0.4, 0):
            world = DutyWorld(subs=[], wallet_usdc={8453: cash} if cash else {})
            key = "copysetup:%s" % cash
            self.assertEqual(self.reason(world, key), "setting_up")
            self.assertNotIn("funded_at", derive.CopyState("setup", key).data)
            self.age("setup", key, "first_at", derive.COPY_FUNDING_WAIT_SEC + 1)
            self.assertEqual(self.reason(world, key), "fatal:below_minimum")

    def test_a_budget_caps_what_it_deposits_across_every_deposit_under_the_key(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 20.0})
        sent = lambda amount, key, mode: {"stage": "sent", "amount_usd": amount}  # noqa: E731
        calls = []
        with mock.patch.object(rail, "deposit", lambda a, k, m: calls.append((a, k)) or sent(a, k, m)):
            run = lambda: self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "50")  # noqa
            self.assertEqual(run()["budgetUsd"], 50.0)
            # The first $20 is credited; $100 more arrives, of which the budget allows $30.
            world.wallet_usdc, world.subs = {8453: 100.0}, {7: sub(7, 1, 19.5)}
            self.assertEqual(run()["reason"], "setting_up")
            world.wallet_usdc, world.subs = {8453: 70.0}, {7: sub(7, 1, 49.0)}
            self.assertTrue(run()["ready"])
        self.assertEqual(calls, [(20.0, "copysetup:d1:deposit:0"), (30.0, "copysetup:d1:deposit:1")])

    def test_a_landed_bridge_counts_against_the_budget_once_even_when_its_send_was_refused(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        calls = []

        def deposit(amount, key, mode):
            calls.append((amount, key))
            if len(calls) == 1:
                # Its $40 reached Ethereum, then the send to Derive was refused: the cash stays in the wallet.
                rail.save_approval({"key": key, "status": "ended", "payload": {
                    "amount": "40", "stage": "send", "bridge": "40", "sending": "39.8"}})
                raise rail.Refused("the send of its USDC to Derive was not done (rejected)")
            # A bridge that landed and was then sent counts the deposit once, not its bridge on top.
            rail.save_approval({"key": key, "status": "done", "payload": {
                "amount": "%g" % amount, "stage": "send", "bridge": "5", "sending": "%g" % amount}})
            return {"stage": "sent", "amount_usd": amount}
        run = lambda: self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "60")  # noqa
        with mock.patch.object(rail, "deposit", deposit):
            self.assertEqual(run()["reason"], "setting_up")
            self.assertEqual(derive.CopyState("setup", "copysetup:d1").data["moved"], 40.0)
            # The bridged $39.80 is still in the wallet and $30 more arrives: only $20 of the budget is left.
            world.wallet_usdc = {1: 39.8, 8453: 30.0}
            self.assertEqual(run()["reason"], "setting_up")
            world.wallet_usdc, world.subs = {1: 19.8, 8453: 30.0}, {7: sub(7, 1, 19.9)}
            for _ in range(3):
                run()
        self.assertEqual(calls, [(40.0, "copysetup:d1:deposit:0"), (20.0, "copysetup:d1:deposit:1")])
        self.assertEqual(derive.CopyState("setup", "copysetup:d1").data["moved"], 60.0)

    def test_a_first_deposit_under_the_budget_waits_for_the_rest_until_the_funding_wait_lapses(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 20.0})
        calls, patch = self.deposits({"stage": "sent", "amount_usd": 20.0})
        run = lambda: self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "50")  # noqa
        with patch:
            self.assertEqual(run()["reason"], "setting_up")
            world.wallet_usdc, world.subs = {}, {7: sub(7, 1, 19.9)}
            # $30 of the budget is left, enough for another deposit: still setting up while it may come.
            self.assertEqual(run()["reason"], "setting_up")
            self.age("setup", "copysetup:d1", "first_at", derive.COPY_FUNDING_WAIT_SEC + 1)
            self.assertTrue(run()["ready"])
        self.assertEqual(calls, [(20.0, "copysetup:d1:deposit:0")])

    def test_a_budget_is_resumed_under_its_key_and_a_rerun_with_another_keeps_the_first(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 100.0, 1: 0.4})
        calls, patch = self.deposits({"stage": "bridging"}, {"stage": "sent", "amount_usd": 40.0})
        with patch:
            first = self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "40.009")
            got, again, err = self.run_cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "90")
        self.assertEqual((first["reason"], got, again["budgetUsd"]), ("setting_up", 0, 40.0))
        self.assertIn("copy-setup: copysetup:d1 keeps the budget of its first run, $40.00", err)
        self.assertEqual(calls, [(40.0, "copysetup:d1:deposit:0")] * 2)

    def test_a_budget_under_the_copy_minimum_is_fatal_at_once_and_moves_nothing(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 100.0})
        calls, patch = self.deposits({"stage": "sent", "amount_usd": 10.99})
        with patch:
            out = self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1", "--usd", "10.99")
        self.assertEqual((out["ok"], out["ready"], out["fatal"], calls), (True, False, "below_minimum", []))
        for bad in ("-1", "nan", "inf", "ten"):
            out = self.cli(world, "copy-setup", "--idempotency-key", "k:%s" % bad, "--usd", bad, code=2)
            self.assertEqual(out["ok"], False)

    def test_with_no_budget_a_setup_answers_none_and_takes_the_whole_wallet(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 75.0})
        calls, patch = self.deposits({"stage": "bridging"})
        with patch:
            out = self.setup_run(world)
        self.assertEqual((set(calls), "budgetUsd" in out), ({(75.0, "copysetup:d1:deposit:0")}, False))

    def test_a_deposit_refused_three_times_is_fatal(self):
        _, patch = self.deposits(rail.Refused("the route lands short"))
        with patch:
            self.assertEqual([self.reason(DutyWorld(subs=[])) for _ in range(3)],
                             ["setting_up", "setting_up", "fatal:deposit_failed"])


class CopyExit(InDuty):
    def exit_run(self, world, key="copyexit:s1"):
        return self.cli(world, "copy-exit", "--idempotency-key", key)

    def test_a_copy_with_no_derive_account_is_empty_once_no_deposit_is_on_its_way(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={})
        setup = derive.CopyState("setup", "copysetup:d1")
        setup.data["sent"] = {"amount": 30.0, "at": derive.time.time(), "equity_before": 0.0}
        setup.save()
        link = derive.CopyState("wallet", OWNER.lower())
        link.data["setup"] = "copysetup:d1"
        link.save()
        self.assertEqual(self.exit_run(world)["empty"], False)  # its deposit is still landing
        setup.data["sent"]["at"] -= derive.COPY_CREDIT_WAIT_SEC + 1
        setup.save()
        self.assertEqual(self.exit_run(world)["empty"], True)
        self.assertEqual(world.calls("private/set_session_key"), [])

    def test_setup_and_exit_in_different_state_dirs_never_read_a_deposit_on_its_way_as_empty(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        with mock.patch.object(rail, "deposit", lambda amount, key, mode: {"stage": "sent", "amount_usd": 40}):
            self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1")
        world.wallet_usdc = {}  # sent toward Derive, which holds no account for the wallet yet
        world.pending_deposits = [pending(40)]
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(elsewhere, ignore_errors=True))
        with mock.patch.object(rail, "STATE_DIR", elsewhere):
            self.assertFalse(self.exit_run(world)["empty"])  # Derive lists it, not yet credited
            world.pending_deposits = urllib.error.URLError("down")
            self.assertFalse(self.exit_run(world)["empty"])  # unread is never read as none
            world.pending_deposits = []  # still bridging, say: nothing shows it
            self.assertFalse(self.exit_run(world)["empty"])
            self.age("exit", "copyexit:s1", "seen_at", derive.DEPOSIT_UNSEEN_SEC)
            self.assertTrue(self.exit_run(world)["empty"])
        # In the setup's own state dir, its progress alone says the deposit is still landing.
        self.assertFalse(self.exit_run(world, "copyexit:s2")["empty"])

    def test_with_the_shared_data_dir_setup_s_progress_is_found_whatever_the_home(self):
        self.vault.items.clear()
        shared, homes = tempfile.TemporaryDirectory(), [tempfile.TemporaryDirectory() for _ in range(2)]
        for d in (shared, *homes):
            self.addCleanup(d.cleanup)
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        with mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": shared.name}):
            with mock.patch.object(rail, "STATE_DIR", homes[0].name), \
                    mock.patch.object(rail, "deposit", lambda amount, key, mode: {"stage": "bridging"}):
                self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1")
            world.wallet_usdc = {}  # on the bridge, which shows nowhere
            with mock.patch.object(rail, "STATE_DIR", homes[1].name):
                later = derive.time.time() + derive.DEPOSIT_UNSEEN_SEC * 2
                for at in (derive.time.time(), later, later):
                    self.assertFalse(self.stop(world, "copyexit:s1", now=lambda: at)["empty"])

    def test_a_deposit_derive_lists_keeps_an_emptied_account_open(self):
        world = DutyWorld(subs=[sub(7, 1, 0)], wallet_usdc={})
        world.pending_deposits = [pending(25, "confirmed")]
        self.assertFalse(self.exit_run(world)["empty"])
        world.pending_deposits = urllib.error.URLError("down")
        self.assertFalse(self.exit_run(world)["empty"])
        world.pending_deposits = []
        self.assertTrue(self.exit_run(world)["empty"])

    def test_with_no_account_usdc_a_setup_would_deposit_is_on_its_way_until_it_has_sat(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        link = derive.CopyState("wallet", OWNER.lower())
        link.data["setup"] = "copysetup:d1"
        link.save()
        derive.CopyState("setup", "copysetup:d1").save()
        self.assertFalse(self.exit_run(world)["empty"])
        self.age("exit", "copyexit:s1", "cash_since", derive.DEPOSIT_UNSEEN_SEC)
        self.assertTrue(self.exit_run(world)["empty"])
        world.wallet_usdc = {8453: 10.0}  # less than a setup deposits
        self.assertTrue(self.exit_run(world, "copyexit:s2")["empty"])

    def test_a_run_killed_mid_withdrawal_counts_it_once_and_never_sends_again(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        real = derive.withdraw

        def killed(args):
            real(args)
            raise SystemExit(1)  # killed after Derive took it, before the exit wrote it down
        with mock.patch.object(derive, "withdraw", killed):
            self.run_cli(world, "copy-exit", "--idempotency-key", "copyexit:k")
        self.assertEqual(derive.CopyState("exit", "copyexit:k").data["card"], "copyexit:k:withdraw:0")
        out = self.exit_run(world, "copyexit:k")
        self.assertEqual((out["withdrawalSent"], len(world.calls("private/withdraw"))), (299.0, 1))
        world.subs[7]["collaterals"][0]["amount"] = "0"
        again = self.exit_run(world, "copyexit:k")
        self.assertEqual((again["withdrawalSent"], again["empty"], len(world.calls("private/withdraw"))),
                         (299.0, True, 1))

    def test_a_run_killed_as_it_sends_takes_the_unclear_path(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        real = rail.mark_approval

        def mark(state, status, **kw):
            real(state, status, **kw)
            if status == "executing":
                raise SystemExit(1)
        with mock.patch.object(rail, "mark_approval", mark):
            self.run_cli(world, "copy-exit", "--idempotency-key", "copyexit:m")
        out = self.exit_run(world, "copyexit:m")
        self.assertEqual((out["empty"], out["withdrawalSent"], len(world.calls("private/withdraw"))), (False, 0, 0))
        self.assertIn("maybe", derive.CopyState("exit", "copyexit:m").data)

    def test_an_order_not_cancelled_keeps_derive_s_reason(self):
        order = {"order_id": "o-rest", "instrument_name": CALL, "direction": "buy", "amount": "0.1",
                 "filled_amount": "0", "limit_price": "1", "order_status": "open"}
        world = DutyWorld(subs=[sub(7, 1, 0.5, orders=[order])])
        world.d_private_cancel = lambda p: {"error": {"code": 11006, "message": "Does not exist"}}
        [kept] = [k for k in self.exit_run(world)["kept"] if k["key"] == "o-rest"]
        self.assertEqual(kept["reason"], "close_failed")
        self.assertIn("Does not exist", kept["title"])

    def test_it_buys_back_what_it_sold_and_withdraws_everything_once(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1)])])
        out = self.exit_run(world)
        [o] = world.calls("private/order")
        self.assertEqual((o["direction"], o["amount"], o["limit_price"]), ("buy", "0.1", "21.7"))  # just over the ask
        # The run that closes withdraws nothing: the next one takes the close's cash too, for one fee.
        self.assertEqual((out["empty"], out["withdrawalSent"], world.calls("private/withdraw")), (False, 0, []))
        out = self.exit_run(world)
        [sent] = world.calls("private/withdraw")
        self.assertEqual(sent["recipient"], OWNER)
        # Net of Derive's fee: up to $1 when its answer names none. Never empty in the run that withdrew.
        top = ("ok", "empty", "holdUntil", "withdrawalSent")
        self.assertEqual({k: out[k] for k in top}, {"ok": True, "empty": False, "holdUntil": None,
                                                    "withdrawalSent": float(sent["amount_in_underlying"]) - 1})
        again = self.exit_run(world)
        self.assertEqual(({k: again[k] for k in top}, len(world.calls("private/withdraw"))),
                         ({**{k: out[k] for k in top}, "empty": True}, 1))

    def test_a_close_credited_late_still_leaves_in_one_withdrawal(self):
        world = DutyWorld(subs=[sub(7, 1, 7.35, positions=[position(CALL, 0.1)])])
        self.exit_run(world)
        world.subs[7]["collaterals"][0]["amount"] = "9.1"  # the sale, credited after that run's read
        self.exit_run(world)
        [sent] = world.calls("private/withdraw")
        self.assertEqual(float(sent["amount_in_underlying"]), 9.1)
        self.assertTrue(self.exit_run(world)["empty"])

    def test_what_a_close_brings_in_after_the_withdrawal_read_is_withdrawn_next_run(self):
        world = DutyWorld(subs=[sub(7, 1, 30)])
        self.assertFalse(self.exit_run(world)["empty"])
        world.subs[7]["collaterals"][0]["amount"] = "3.74"  # the close's proceeds, credited late
        self.age("exit", "copyexit:s1", "withdraw_at", venue.WITHDRAW_GAP_SEC + 1)
        self.assertFalse(self.exit_run(world)["empty"])
        self.assertEqual(len(world.calls("private/withdraw")), 2)
        self.assertTrue(self.exit_run(world)["empty"])

    def test_what_nobody_bids_for_or_still_settling_is_held_to_a_time_ahead(self):
        world = DutyWorld(subs=[sub(7, 1, 500, positions=[position(CALL, 0.5)])],
                          ticker={"I": "3000", "M": "1", "maxp": "100", "minp": "0.1"})
        out = self.exit_run(world)
        self.assertEqual((world.calls("private/order"), out["empty"], out["holdUntil"]),
                         ([], False, derive.parse_option(CALL)["expiry_sec"] + 7200))
        world = DutyWorld(subs=[sub(7, 1, 500, positions=[position("ETH-20201225-3000-P", -0.1)])])
        with mock.patch.object(derive, "instrument_of", lambda name: {}):
            self.assertGreater(self.exit_run(world, "k2")["holdUntil"], derive.time.time())

    def test_not_empty_while_a_deposit_lands_or_a_withdrawal_is_unclear(self):
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        for answer in ({"stage": "bridging"}, {"stage": "sent", "amount_usd": 40}):
            with mock.patch.object(rail, "deposit", lambda amount, key, mode: answer):
                self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1")
            self.assertFalse(self.exit_run(world)["empty"])
        st = derive.CopyState("setup", "copysetup:d1")
        st.data["sent"]["at"] -= derive.COPY_CREDIT_WAIT_SEC + 1
        st.save()
        world.wallet_usdc = {}  # the deposit took the wallet's USDC
        self.assertTrue(self.exit_run(world)["empty"])
        world = DutyWorld(subs=[sub(7, 1, 300)])
        world.d_private_withdraw = lambda p: urllib.error.URLError("timed out")
        self.assertEqual([(o["empty"], o["withdrawalSent"]) for o in (self.exit_run(world, "u"),
                                                                      self.exit_run(world, "u"))], [(False, 0)] * 2)
        world.subs[7]["collaterals"][0]["amount"] = "0"  # a later read finds it gone: it was sent
        self.assertEqual((self.exit_run(world, "u")["withdrawalSent"], len(world.calls("private/withdraw"))), (299.0, 1))

    def test_a_stop_soon_after_its_deposit_is_empty_once_that_money_has_left(self):
        for ready in (True, False):  # stopped after setup was ready, or once credited and before that
            with self.subTest(ready=ready):
                key, stop = "copysetup:%s" % ready, "copyexit:%s" % ready
                world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
                with mock.patch.object(rail, "deposit", lambda a, k, m: {"stage": "sent", "amount_usd": 40}):
                    self.cli(world, "copy-setup", "--idempotency-key", key)
                world.wallet_usdc, world.subs = {}, {7: sub(7, 1, 40)}
                if ready:
                    self.assertTrue(self.cli(world, "copy-setup", "--idempotency-key", key)["ready"])
                self.assertFalse(self.exit_run(world, stop)["empty"])  # it withdrew in this run
                self.assertEqual(len(world.calls("private/withdraw")), 1)
                world.subs[7]["collaterals"][0]["amount"] = "0"
                self.assertTrue(self.exit_run(world, stop)["empty"])

    def test_withdrawal_sent_is_everything_withdrawn_under_the_key(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        self.assertEqual(self.exit_run(world)["withdrawalSent"], 299.0)
        world.subs[7]["collaterals"][0]["amount"] = "50"  # a settlement lands
        with mock.patch.object(venue, "WITHDRAW_GAP_SEC", 0):
            self.assertEqual(self.exit_run(world)["withdrawalSent"], 348.0)

    def test_after_an_exit_a_new_setup_waits_ten_minutes_then_deposits_afresh(self):
        world = DutyWorld(subs=[sub(7, 1, 40)], wallet_usdc={})
        self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1:0")
        self.exit_run(world)
        self.assertTrue(self.exit_run(world)["empty"])
        world.wallet_usdc, calls = {8453: 35.0}, []
        deposit = lambda amount, key, mode: calls.append(key) or {"stage": "sent", "amount_usd": amount}  # noqa
        with mock.patch.object(rail, "deposit", deposit):
            # The server's next key: the hold is the wallet's, so the withdrawal is never sent back.
            self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1:1")
            self.assertEqual(calls, [])
            self.age("wallet", OWNER.lower(), "exited_at", derive.COPY_EXIT_HOLD_SEC + 1)
            self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1:1")
        self.assertEqual(calls, ["copysetup:d1:1:deposit:0"])


    def test_every_close_carries_the_stop_s_one_label_and_only_the_withdrawal_is_signed(self):
        order = {"order_id": "o-rest", "instrument_name": CALL, "direction": "buy", "amount": "0.1",
                 "filled_amount": "0", "limit_price": "1", "order_status": "open"}
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1), position(CALL, 0.2)],
                                    orders=[order])])
        self.cli(world, "copy-exit", "--idempotency-key", "copyexit:4")
        label = "cp-" + hashlib.sha256(b"copyexit:4").hexdigest()[:20]
        sent = world.calls("private/order")
        self.assertEqual([(p["label"], p["reduce_only"]) for p in sent], [(label, True)] * 2)
        self.assertEqual(len({p["nonce"] for p in sent}), 2)
        self.assertEqual([p["order_id"] for p in world.calls("private/cancel")], ["o-rest"])
        self.assertEqual([kind_of(a) for a in world.filed if "VenueAction" in " ".join(a)], [])
        self.cli(world, "copy-exit", "--idempotency-key", "copyexit:4")
        self.assertEqual(len(world.calls("private/order")), 2)  # nothing is closed twice

    def test_free_cash_never_waits_behind_an_option_that_cannot_be_closed_now(self):
        nobody = {**TICKER, "b": "0", "B": "0"}
        far = {**TICKER, "b": "5"}
        for i, (ticker, reason) in enumerate(((nobody, "no_counterparty"), (far, "price_too_far"))):
            world = DutyWorld(subs=[sub(7, 1, 500, positions=[position(CALL, 0.5)])], ticker=ticker)
            key = "copyexit:held%d" % i
            out = self.exit_run(world, key)
            self.assertEqual((world.calls("private/order"), len(world.calls("private/withdraw"))), ([], 1), reason)
            self.assertEqual((out["kept"][0]["reason"], out["empty"], out["withdrawalSent"], out["holdUntil"]),
                             (reason, False, 499.0, derive.parse_option(CALL)["expiry_sec"] + venue.SETTLE_MARGIN_SEC))
            world.ticker = dict(TICKER)  # somebody bids: it is sold, and what that brought in follows
            self.exit_run(world, key)
            self.assertEqual((len(world.calls("private/order")), len(world.calls("private/withdraw"))), (1, 1))
            self.age("exit", key, "withdraw_at", venue.WITHDRAW_GAP_SEC + 1)
            self.assertFalse(self.exit_run(world, key)["empty"])
            self.assertTrue(self.exit_run(world, key)["empty"])
            self.assertEqual(len(world.calls("private/withdraw")), 2)

    def test_a_close_that_keeps_failing_holds_the_cash_for_a_few_runs_only(self):
        world = DutyWorld(subs=[sub(7, 1, 500, positions=[position(PUT, -0.1)])], fills=False)
        for n in range(1, venue.STOP_TRIES):
            out = self.exit_run(world)
            self.assertEqual((out["kept"][0]["reason"], [p["title"] for p in out["pending"]], out["holdUntil"]),
                             ("close_failed", [venue.CASH_ONCE_TITLE], None), n)
        self.assertEqual(world.calls("private/withdraw"), [])
        out = self.exit_run(world)
        self.assertEqual((len(world.calls("private/withdraw")), out["empty"], bool(out["holdUntil"])), (1, False, True))

    def test_past_its_time_a_close_is_left_for_the_next_run_and_the_cash_with_it(self):
        world = DutyWorld(subs=[sub(7, 1, 500, positions=[position(PUT, -0.1)])])
        real = derive.time.time
        late = [0.0]
        saw = venue.Stop.saw

        def slow(stop, view):
            saw(stop, view)
            late[0] = venue.CLOSE_BY + 1
        with mock.patch.object(venue.Stop, "saw", slow):
            out = self.stop(world, "copyexit:late", now=lambda: real() + late[0])
        self.assertEqual((world.calls("private/order"), world.calls("private/withdraw")), ([], []))
        self.assertEqual((out["empty"], [p["key"] for p in out["pending"]]), (False, [PUT, "cash"]))

    def stop(self, world, key, **kw):
        """venue.stop_copy itself, with a clock."""
        derive._PUBLIC.clear()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(rail, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                contextlib.redirect_stderr(io.StringIO()):
            return venue.stop_copy(OWNER, key, True, **kw)

    def test_a_copy_stopped_before_its_key_was_set_up_sets_one_up_to_get_its_money_out(self):
        self.vault.items.clear()
        self.vault.keys.clear()
        rail._SESSIONS.clear()
        world = DutyWorld(subs=[sub(7, 1, 40)])
        self.exit_run(world)
        self.assertEqual((len(world.registered), len(world.calls("private/withdraw"))), (1, 1))

    def test_cash_already_on_its_way_to_the_wallet_counts_as_gone(self):
        world = DutyWorld(subs=[sub(7, 1, 40)])
        self.exit_run(world)
        self.assertEqual([r["amountUsd"] for r in derive.transit._read()["records"][OWNER.lower()]], [40.0])
        self.assertTrue(self.exit_run(world)["empty"])
        self.assertEqual(len(derive.transit._read()["records"][OWNER.lower()]), 1)  # the ledger still tracks it

    def test_a_withdrawal_whose_own_record_is_gone_is_read_from_the_ledger_never_sent_again(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        real = derive.withdraw

        def killed(args):
            real(args)
            raise SystemExit(1)
        with mock.patch.object(derive, "withdraw", killed):
            self.run_cli(world, "copy-exit", "--idempotency-key", "copyexit:g")
        rail.drop_approval("copyexit:g:withdraw:0")  # its approval was kept in another HOME
        out = self.exit_run(world, "copyexit:g")
        self.assertEqual((out["withdrawalSent"], len(world.calls("private/withdraw"))), (299.0, 1))
        self.assertTrue(self.exit_run(world, "copyexit:g")["empty"])

    def test_a_perp_or_an_asset_left_in_the_account_is_never_empty(self):
        world = DutyWorld(subs=[sub(7, 1, 0.5)])
        world.subs[7]["collaterals"].append({"asset_name": "ETH", "amount": "0.5", "mark_value": "1500"})
        world.subs[7]["positions"].append({"instrument_name": "ETH-PERP", "amount": "0.5", "average_price": "3000",
                                           "unrealized_pnl": "5", "initial_margin": "-100"})
        out = self.exit_run(world)
        self.assertFalse(out["empty"])
        self.assertEqual({k["key"]: k["title"].split(": ", 1)[1] for k in out["kept"] if k["key"] != "dust"},
                         {"ETH-PERP": venue.PERP_KEPT, "collateral:ETH": venue.ASSET_KEPT})

    def test_a_retry_after_a_lost_answer_is_a_new_reduce_only_order(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1)])])
        world.order_answer = lambda p: urllib.error.URLError("lost")
        for _ in range(2):
            self.cli(world, "copy-exit", "--idempotency-key", "copyexit:5")
        keys = derive.CopyState("exit", "copyexit:5").data["closes"]
        self.assertEqual(keys, {PUT: 2})
        self.assertEqual([p["reduce_only"] for p in world.calls("private/order")], [True, True])


def flow(kind, amount, status="Settled", **more):
    base = {"amount": str(amount), "asset": "USDC", "batch_status": status, "batch_uuid": "b", "fee": "0.5",
            "operation_id": "op", "subaccount_id": 7, "timestamp": 5, "wallet": OWNER}
    extra = {"d": {"is_fallback": False, "new_subaccount": False}, "w": {"erc20_address": "0x", "recipient": OWNER},
             "t": {"from_subaccount_id": 7, "from_wallet": OWNER, "to_subaccount_id": 8}}[kind]
    return {**base, **extra, **more}


MARGIN_OK = {"post_initial_margin": "500", "post_maintenance_margin": "700", "is_valid_trade": True}


class PartCollateralMirror(InDuty):
    """A part-collateral leader followed end to end: the leader's reading, the platform's sizing of it (an
    open's spend at most its cash before it plus $1; its share of cash; a copy's own fill at most 5% over
    its action's share), the copy's order, and the copy's own reading judged against its action."""

    def watch(self, world, cursor=None):
        return self.cli(world, "copy-watch", *(["--cursor", cursor] if cursor else []))

    @staticmethod
    def share(fill, wallet=0.0):
        spend, cash = fill["spendUsd"], fill["venueCashBeforeUsd"] + wallet
        assert spend > 0 and spend <= fill["venueCashBeforeUsd"] + 1, ("the server drops this open", fill)
        return 1.0 if cash <= 0 or spend >= cash else min(1.0, spend / cash)

    @staticmethod
    def state(world):
        usdc = float(world.subs[7]["collaterals"][0]["amount"])
        held = sum(-float(p["amount"]) for p in world.subs[7]["positions"])
        return usdc, round(held, 9)

    def leader_sells(self, world, cursor, size, premium=20):
        usdc = world.subs[7]["collaterals"][0]
        usdc["amount"] = str(float(usdc["amount"]) + premium * size - 0.6)
        world.trade_row(7, PUT, "sell", premium, size, order_id="o-%d" % len(world.trades))
        out = self.watch(world, cursor)
        [fill] = out["fills"]
        return fill, out["cursor"]

    def copier_follows(self, world, fill, n, wallet=0.0):
        """The copy's sale for the leader's `fill`, and its own fill's share as the server reads it."""
        fraction = self.share(fill, 0.0)
        cursor = getattr(world, "cursor", None) or self.watch(world)["cursor"]
        before = len(world.calls("private/order"))
        act = copy_action(instrument=fill["instrument"], size={"basis": "cash", "cashFraction": fraction},
                          book={"cashUsd": wallet})
        out = self.cli(world, "copy", "--action", act, "--idempotency-key", "copy:d1:sig:%s" % n)
        orders = world.calls("private/order")[before:]
        if not orders:
            return 0.0, out, fraction, None
        read = self.watch(world, cursor)
        [own], world.cursor = read["fills"], read["cursor"]
        judged = self.share(own, wallet)
        # The server stops a copy whose own fill reads past its action's share by more than 5%.
        self.assertLessEqual(judged, fraction * 1.05 + 1e-9, (n, own, fraction))
        return float(orders[0]["amount"]), out, fraction, own

    def worlds(self, leader_usdc, copier_usdc, copier_held=0.0):
        leader = DutyWorld(subs=[sub(7, 1, leader_usdc)])
        held = [position(PUT, -copier_held, mark=20)] if copier_held else []
        copier = DutyWorld(subs=[sub(7, 1, copier_usdc, positions=held)])
        copier.d_public_get_margin = lambda p: MARGIN_OK
        return leader, copier, self.watch(leader)["cursor"]

    def test_a_copy_that_followed_every_open_holds_the_leader_s_puts_per_dollar(self):
        # The leader: $1,000, three sales of 0.2 of the 3,000 put (cover $600 each): full cover, then
        # 83%, then 56%. Without the share the second and third spend more than its cash and are dropped.
        leader, copier, cursor = self.worlds(1000, 2000)
        sold = []
        for n in range(3):
            fill, cursor = self.leader_sells(leader, cursor, 0.2)
            size, out, fraction, own = self.copier_follows(copier, fill, n)
            sold.append(size)
            self.assertEqual(out["status"], "executed", (n, out))
        l_usdc, l_held = self.state(leader)
        c_usdc, c_held = self.state(copier)
        self.assertEqual(l_held, 0.6)
        # Twice the money, about twice the puts, and never posted thinner than the leader.
        self.assertTrue(1.14 <= c_held <= 1.2, (sold, c_held))
        self.assertGreaterEqual(c_usdc / (3000 * c_held), l_usdc / (3000 * l_held) - 1e-9)

    def test_a_small_open_by_a_leader_deep_in_part_collateral_is_a_small_open_for_a_late_copy(self):
        # The leader holds 0.5 of the put on $1,000 and sells 0.01 more. A copy that holds nothing sells
        # about as little, at full cover: never the 1.01 that "all of its cash at 66%" would be.
        leader = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.5, mark=20)])])
        copier = DutyWorld(subs=[sub(7, 1, 2000)])
        copier.d_public_get_margin = lambda p: MARGIN_OK
        fill, _ = self.leader_sells(leader, self.watch(leader)["cursor"], 0.01)
        self.assertLess(self.share(fill), 0.03)
        size, out, fraction, own = self.copier_follows(copier, fill, 0)
        self.assertLessEqual(size, 0.02)
        if own:
            self.assertNotIn("collateralPct", own["instrument"])  # the copy's own account is at full cover
        c_usdc, c_held = self.state(copier)
        self.assertGreaterEqual(c_usdc, 3000 * c_held)

    def test_a_copy_holding_less_than_the_leader_is_never_taken_past_its_action(self):
        # Copies at every stage of having followed, with and without cash beside Derive: each own fill
        # reads within its action, and no copy ends posted thinner than the leader's reported share.
        for held in (0.0, 0.1, 0.3, 0.5, 0.8, 1.0):
            for wallet in (0.0, 700.0):
                leader = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.4, mark=20)])])
                copier = DutyWorld(subs=[sub(7, 1, 2000, positions=[position(PUT, -held, mark=20)] if held else [])])
                copier.d_public_get_margin = lambda p: MARGIN_OK
                fill, _ = self.leader_sells(leader, self.watch(leader)["cursor"], 0.2)
                pct = fill["instrument"]["collateralPct"]
                size, out, fraction, own = self.copier_follows(copier, fill, "%s-%s" % (held, wallet), wallet)
                self.assertEqual(out["status"], "executed", (held, wallet, out))
                c_usdc, c_held = self.state(copier)
                if size and c_held > held:
                    self.assertGreaterEqual(c_usdc / (3000 * c_held) * 100, min(100, pct) - 1e-6, (held, wallet, size))

    def test_a_full_cover_leader_is_copied_exactly_as_before(self):
        leader, copier, cursor = self.worlds(1000, 2000)
        fill, cursor = self.leader_sells(leader, cursor, 0.1)
        self.assertEqual((fill["spendUsd"], "collateralPct" in fill["instrument"]), (300, False))
        size, out, fraction, own = self.copier_follows(copier, fill, 0)
        self.assertEqual((size, fraction), (0.2, 0.3))
        self.assertEqual(copier.calls("public/get_margin"), [])


class CopyWatch(InDuty):
    def watch(self, world, cursor=None, code=0):
        return self.cli(world, "copy-watch", *(["--cursor", cursor] if cursor else []), code=code)

    def now_ms(self, ahead=0):
        return int(derive.time.time() * 1000) + ahead

    def refs(self, out):
        return [(f["idempotencyKey"], f["verb"], f["side"], f["fill"]["quantity"]) for f in out["fills"]]

    def test_the_first_run_gives_the_account_and_a_cursor_never_history(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1, mark=20)])])
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-old", at=self.now_ms(-60000), hold=False)
        world.deposits = [flow("d", 1200), flow("d", 50, "SettlingError"), flow("d", 70, is_fallback=True),
                          flow("d", 9, asset="ETH")]
        world.withdrawals = [flow("w", 200), flow("w", 30, "ExecutingError")]
        other = "0x" + "3" * 40
        world.transfers = [flow("t", 25, is_outgoing=True, to_wallet=other), flow("t", 10, is_outgoing=True,
                                                                                  to_wallet=OWNER.lower()),
                           flow("t", 5, is_outgoing=False, to_wallet=OWNER), flow("t", 7, "DaError", is_outgoing=True,
                                                                                  to_wallet=other)]
        world.unbound = [99]
        out = self.watch(world)
        self.assertEqual((out["fills"], out["equityUsd"], out["cashUsd"]), ([], 998.0, 700.0))
        self.assertEqual(out["flows"], {"depositedUsd": 1200.0, "withdrawnUsd": 199.5, "transferredOutUsd": 25.0})
        self.assertEqual(out["subaccounts"], {"total": 2, "readable": 1})
        self.assertEqual({k: out["positions"][0][k] for k in ("positionKey", "market", "side", "quantity")},
                         {"positionKey": PUT, "market": "options", "side": "short", "quantity": 0.1})
        self.assertEqual(derive.decode_cursor(out["cursor"])["t"], world.trades[0]["timestamp"])
        self.assertEqual(self.watch(world)["flows"], out["flows"])  # read whole every run, never cached
        self.assertTrue(all(r == {"wallet": OWNER, "start_timestamp": 0} for r in world.flow_reads))

    def test_failed_reads_are_exit_1_never_zero_or_cut(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.flow_key = False
        self.assertIn("deposits", self.watch(world, code=1)["error"]["message"])
        world.flow_key, world.deposits = True, [flow("d", 1)] * 1000
        self.assertIn("cap", self.watch(world, code=1)["error"]["message"])
        world.deposits = []
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
        world.pages = derive.WATCH_MAX_PAGES + 1
        self.assertIn("pages", self.watch(world, cursor, code=1)["error"]["message"])
        world.pages, world.history_fails = None, True
        self.assertEqual(self.watch(world, cursor, code=1)["error"]["code"], "unreadable")

    def test_a_fill_has_the_key_and_shares_the_duty_s_own_report_has(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)], wallet_usdc={8453: 150.0, 1: 50.0})
        world.no_signing = False
        cursor = self.watch(world)["cursor"]
        self.cli(world, *OPEN)
        report = self.cli(world, *OPEN)["copy"]
        world.no_signing = True
        out = self.watch(world, cursor)
        [fill] = out["fills"]
        self.assertEqual(fill["idempotencyKey"], report["idempotencyKey"])
        self.assertEqual((fill["verb"], fill["side"], fill["route"]), ("open", "short", "ioc"))
        self.assertNotIn("cashFraction", fill)
        # The server adds the wallet's own $200 to the cash at Derive: the same quarter as before.
        self.assertEqual(round(fill["spendUsd"] / (fill["venueCashBeforeUsd"] + 200), 6), 0.25)
        self.assertEqual(self.watch(world, out["cursor"])["fills"], [])
        self.assertEqual(self.watch(world, cursor)["fills"], [fill])  # an old cursor given again

    def test_a_close_with_derive_s_pnl_and_a_trade_through_zero(self):
        world = DutyWorld(subs=[sub(7, 1, 3000, positions=[position(PUT, -0.2), position(CALL, 0.1)])])
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "buy", 12, 0.1, order_id="o-9", realized_pnl="0.85")
        world.trade_row(7, CALL, "sell", 20, 0.3, order_id="o-7")
        out = self.watch(world, cursor)
        self.assertEqual(self.refs(out), [("derive-xyz:7:o-9", "close", "short", 0.1),
                                          ("derive-xyz:7:o-7", "close", "long", 0.1),
                                          ("derive-xyz:7:o-7:flip", "open", "short", 0.2)])
        self.assertEqual([f.get("positionFraction") for f in out["fills"]], [0.5, 1.0, None])
        self.assertEqual(out["fills"][0]["fill"]["realisedUsd"], 0.85)
        # o-7's one $0.60 fee is split by quantity between the close and the new short.
        self.assertEqual([f["fill"]["feeUsd"] for f in out["fills"]], [0.6, 0.2, 0.4])
        self.assertNotIn("spendUsd", out["fills"][2])  # a sold call: listed, with no cash share
        self.assertNotIn("venueCashBeforeUsd", out["fills"][2])

    def test_an_option_that_settled_is_a_close_at_its_settlement_value(self):
        old = "ETH-20261201-3000-P"
        expiry = derive.parse_option(old)["expiry_sec"]
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(old, -0.2, entry=40), position(PUT, -0.1)])])
        cursor = self.watch(world)["cursor"]
        world.hold(7, old, 0.2)  # gone, with no trade row: Derive settled it
        self.assertEqual(self.watch(world, cursor)["fills"], [])  # no settlement price yet: it waits
        world.settlement_prices = {expiry: 2900}
        out = self.watch(world, cursor)
        [fill] = out["fills"]
        self.assertEqual((fill["idempotencyKey"], fill["verb"], fill["side"], fill["settled"], fill["route"]),
                         ("derive-xyz:7:settle:" + old, "close", "short", True, "settlement"))
        self.assertEqual(fill["positionFraction"], 1.0)
        # A sold 3000 put settled at 2900 owes 100 a unit: sold at 40, 60 lost on each of 0.2.
        self.assertEqual({k: fill["fill"][k] for k in ("price", "amountUsd", "quantity", "realisedUsd", "feeUsd")},
                         {"price": 100.0, "amountUsd": 20.0, "quantity": 0.2, "realisedUsd": -12.0, "feeUsd": 0.0})
        self.assertNotIn("7|" + old, derive.decode_cursor(out["cursor"])["p"])
        self.assertEqual(self.watch(world, out["cursor"])["fills"], [])  # reported once

        # With trades in the same read: the settlement follows them.
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(old, 0.5, entry=10)])])
        world.settlement_prices = {expiry: 3100}
        cursor = self.watch(world)["cursor"]
        world.hold(7, old, -0.5)
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-5")
        out = self.watch(world, cursor)
        self.assertEqual(self.refs(out), [("derive-xyz:7:o-5", "open", "short", 0.1),
                                          ("derive-xyz:7:settle:" + old, "close", "long", 0.5)])
        # A 3000 put at 3100 is worthless: the 10 paid on each of 0.5 is lost.
        self.assertEqual((out["fills"][1]["fill"]["price"], out["fills"][1]["fill"]["realisedUsd"]), (0.0, -5.0))

    def test_positions_that_do_not_match_yet_are_read_again_and_after_ten_minutes_taken(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1)])])
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-2", hold=False)
        self.assertIn("do not match", self.watch(world, cursor, code=1)["error"]["message"])
        world.hold(7, PUT, -0.1)
        self.assertEqual(self.refs(self.watch(world, cursor)), [("derive-xyz:7:o-2", "open", "short", 0.1)])
        world.hold(7, PUT, -0.2)  # arrived with no trade row: taken as it is once the trades are old
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-3")
        self.watch(world, cursor, code=1)
        for t in world.trades:
            t["timestamp"] -= derive.WATCH_REBASE_SEC * 1000 + 1
        self.assertEqual(len(self.watch(world, cursor)["fills"]), 2)

    def test_how_fills_group_and_key(self):
        world = DutyWorld(subs=[sub(7, 1, 9000)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        world.trade_row(7, PUT, "sell", 20, 0.2, order_id="o-1", at=t)
        world.trade_row(7, PUT, "sell", 19, 0.1, order_id="o-1", at=t + 1)
        world.trade_row(7, PUT, "sell", 20, 0.2, quote_id="q-1", order_id="o-q", at=t + 2)
        world.trade_row(7, PUT, "sell", 21, 0.1, order_id="o-5", at=t + 3)
        world.trade_row(7, PUT, "sell", 21, 0.2, order_id="o-5", role="maker", at=t + 4)
        world.trade_row(7, PUT, "buy", 20, 0.1, order_id="o-x", is_transfer=True, at=t + 5)
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-gone", role="maker", at=t + 6)
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-gone2", at=t + 7)
        out = self.watch(world, cursor)
        self.assertEqual([(f["idempotencyKey"], f["route"], f["fill"]["quantity"]) for f in out["fills"]],
                         [("derive-xyz:7:o-1", "ioc", 0.3), ("derive-xyz:7:q-1", "rfq", 0.2),
                          ("derive-xyz:7:o-5", "ioc", 0.1), ("derive-xyz:7:o-5:0.3", "gtc", 0.2),
                          ("derive-xyz:7:o-gone:0.1", "gtc", 0.1), ("derive-xyz:7:o-gone2", "ioc", 0.1)])
        self.assertEqual(world.calls("private/get_order"), [])  # keyed from the rows alone
        self.assertEqual(out["fills"][0]["fill"]["amountUsd"], 5.9)
        # Free now ($9,000 less 0.9 of the put locked) walked back through each fill.
        nets = [(4.7, 900), (3.4, 600), (1.5, 300), (3.6, 600), (1.4, 300), (1.4, 300)]
        before = 9000 - 2700 - sum(net - lock for net, lock in nets)
        self.assertEqual((out["fills"][0]["spendUsd"], out["fills"][0]["venueCashBeforeUsd"]), (900, round(before, 6)))
        # A GTC's part that filled at once (a taker) is keyed as the leader's own doorbell keys it.
        report = derive.leader_report(7, {"filled": 0.1, "order_id": "o-5"})
        self.assertEqual(report["idempotencyKey"], out["fills"][2]["idempotencyKey"])

    def test_a_resting_order_s_fills_are_read_once_for_all_its_pieces(self):
        world = DutyWorld(subs=[sub(7, 1, 100000)])
        cursor = self.watch(world)["cursor"]
        for i in range(20):
            world.trade_row(7, PUT, "sell", 20, 0.01, order_id="o-5", role="maker", at=self.now_ms(i))
        out = self.watch(world, cursor)
        self.assertEqual(len(out["fills"]), 20)
        self.assertEqual(out["fills"][-1]["idempotencyKey"], "derive-xyz:7:o-5:0.2")
        self.assertEqual(len([p for p in world.calls("private/get_trade_history") if p.get("order_id")]), 1)

    def test_an_answer_stays_small_cut_on_a_timestamp(self):
        world = DutyWorld(subs=[sub(7, 1, 10 ** 7)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        for i in range(65):
            world.trade_row(7, PUT, "sell", 20, 0.01, order_id="o-%d" % i, at=t + i)
        first = self.watch(world, cursor)
        self.assertEqual([f["fill"]["venueRef"] for f in first["fills"]][::59], ["o-0", "o-59"])
        rest = self.watch(world, first["cursor"])
        self.assertEqual([f["fill"]["venueRef"] for f in rest["fills"]], ["o-%d" % i for i in range(60, 65)])
        self.assertEqual(self.watch(world, rest["cursor"])["fills"], [])
        with mock.patch.object(derive, "WATCH_MAX_BYTES", 3000):
            small = self.watch(world, cursor)
        self.assertLess(len(json.dumps(small["fills"]) + json.dumps(small["positions"])), 3000 + 1500)
        with mock.patch.object(derive, "WATCH_MAX_BYTES", 100):
            out = self.watch(world, cursor)
        self.assertEqual(("positions" in out, len(out["fills"])), (False, 1))

    def test_a_trade_listed_late_inside_the_overlap_is_returned_once(self):
        world = DutyWorld(subs=[sub(7, 1, 3000)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1", at=t)
        out = self.watch(world, cursor)
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-2", at=t - 1000)
        late = self.watch(world, out["cursor"])
        self.assertEqual(([f["fill"]["venueRef"] for f in late["fills"]], self.watch(world, late["cursor"])["fills"]),
                         (["o-2"], []))

    def test_a_part_collateral_open_reports_the_share_it_posted(self):
        # $150 of USDC behind a put whose full cover is $300: it posted 50%, so it spent $150, all it had free.
        world = DutyWorld(subs=[sub(7, 1, 150)])
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
        [fill] = self.watch(world, cursor)["fills"]
        self.assertEqual((fill["instrument"]["collateralPct"], fill["spendUsd"], fill["venueCashBeforeUsd"]),
                         (50.0, 150.0, 150.0))
        self.assertEqual(fill["instrument"]["positionKey"], PUT)
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
        [fill] = self.watch(world, cursor)["fills"]
        self.assertNotIn("collateralPct", fill["instrument"])  # full cover: as before
        self.assertEqual(fill["spendUsd"], 300)

    def liquidated(self, auctions, code=0, transfer_row=False, taken=0.1):
        """A sold 0.1 put that Derive's auction takes `taken` of. As live (checked 2026-12-15): the position
        just changes, no trade row shows it, and only public/get_liquidation_history names the bid."""
        world = DutyWorld(subs=[sub(7, 1, 150, positions=[position(PUT, -0.1, mark=20)])])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        world.hold(7, PUT, taken)
        if transfer_row:
            world.trade_row(7, PUT, "buy", 25, taken, at=t, is_transfer=True, hold=False)
        world.d_public_get_liquidation_history = (
            (lambda p: auctions(t, p)) if callable(auctions) else (lambda p: urllib.error.HTTPError(
                "https://api.derive.xyz", 503, "down", {}, io.BytesIO(b""))))
        return self.watch(world, cursor, code=code), t

    @staticmethod
    def auction(t, names, op="op-1", sid=7):
        return {"auctions": [{"auction_id": "%d-%d" % (sid, t // 1000 - 30), "auction_type": "solvent", "subaccount_id": sid,
                              "start_timestamp": t - 30000, "bids": [{"operation_id": op, "timestamp": t,
                              "percent_liquidated": "1", "bidder_id": 9, "amounts_liquidated": names}]}],
                "pagination": {"num_pages": 1, "count": 1}}

    def test_a_position_derive_liquidated_is_a_forced_close(self):
        out, t = self.liquidated(lambda t, p: self.auction(t, {PUT: "0.1", "USDC": "-4.2"}))
        [fill] = out["fills"]
        self.assertEqual((fill["verb"], fill["side"], fill["route"], fill["forced"], fill["positionFraction"]),
                         ("close", "short", "liquidation", True, 1.0))
        self.assertEqual(fill["idempotencyKey"], "derive-xyz:7:liq:op-1:" + PUT)
        self.assertEqual((fill["fill"]["quantity"], fill["fill"]["venueRef"], "price" in fill["fill"]), (0.1, "op-1", False))
        self.assertNotIn("copyable", fill)

    def test_a_partial_liquidation_closes_its_share_once(self):
        world_out, t = self.liquidated(lambda t, p: self.auction(t, {PUT: "0.04"}), taken=0.04)
        [fill] = world_out["fills"]
        self.assertEqual(fill["positionFraction"], 0.4)

    def test_a_transfer_row_for_the_same_bid_is_not_a_second_close(self):
        out, _ = self.liquidated(lambda t, p: self.auction(t, {PUT: "0.1"}), transfer_row=True)
        self.assertEqual([f["route"] for f in out["fills"]], ["liquidation"])

    def test_a_move_no_auction_explains_is_never_a_close(self):
        # No auction names the put, or the history is unread: no fill is made up, and the cursor keeps the
        # positions it had, so a later read still finds the move.
        for auctions in (lambda t, p: {"auctions": [], "pagination": {"num_pages": 0, "count": 0}}, None):
            out, _ = self.liquidated(auctions)
            self.assertEqual(out["fills"], [])
        # An auction of another option leaves the put's move unexplained: exit 1, read again.
        self.liquidated(lambda t, p: self.auction(t, {CALL: "0.1"}), code=1)

    def test_the_auction_history_is_read_only_when_positions_moved_unexplained(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.d_public_get_liquidation_history = lambda p: (_ for _ in ()).throw(AssertionError("read"))
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
        self.assertEqual(len(self.watch(world, cursor)["fills"]), 1)

    def test_an_open_reads_no_wallet_the_server_adds_its_cash(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        cursor = self.watch(world)["cursor"]
        with mock.patch.object(rail, "wallet_usdc", side_effect=AssertionError("read the wallet")):
            world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
            [fill] = self.watch(world, cursor)["fills"]
        self.assertEqual(fill["spendUsd"], 300)  # a sold put locks its strike

    def test_every_instrument_s_trades_are_carried_and_only_options_are_copyable(self):
        world = DutyWorld(subs=[sub(7, 1, 9000)])
        world.subs[7]["collaterals"].append({"asset_name": "WETH", "amount": "0.1", "mark_value": "300"})
        cursor = self.watch(world)["cursor"]
        world.trade_row(7, "ETH-PERP", "buy", 3000, 0.5, order_id="o-p", mark_price="2990")
        world.trade_row(7, "ETH-USDC", "buy", 3000, 0.1, order_id="o-s", hold=False, mark_price="2000")
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1", mark_price="25")
        world.trade_row(7, "ETH-USDC", "sell", 10, 0.1, order_id="o-t", hold=False)
        out = self.watch(world, cursor)
        self.assertEqual([(f["market"], f["verb"], f["side"], f.get("copyable"), f["fill"]["markPrice"])
                          for f in out["fills"]],
                         [("perps", "open", "long", False, 2990.0), ("spot", "open", "long", False, 2000.0),
                          ("options", "open", "short", None, 25.0), ("spot", "close", "long", False, 20.0)])
        self.assertEqual([f["instrument"] for f in out["fills"][:2]],
                         [{"positionKey": "ETH-PERP"}, {"positionKey": "ETH-USDC"}])
        self.assertTrue(all("cashFraction" not in f for f in out["fills"] if f["market"] != "options"))
        self.assertEqual([(p["positionKey"], p["market"]) for p in out["positions"]],
                         [(PUT, "options"), ("ETH-PERP", "perps")])
        self.assertEqual(out["equityUsd"], 9300.0)  # the WETH at its mark too
        self.assertEqual(self.watch(world, out["cursor"])["fills"], [])

    def test_a_mark_is_weighted_and_the_legs_of_one_quote_have_keys_of_their_own(self):
        world = DutyWorld(subs=[sub(7, 1, 9000)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        world.trade_row(7, PUT, "sell", 20, 0.3, order_id="o-1", at=t, mark_price="20")
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1", at=t + 1, mark_price="40")
        for name in (PUT, CALL):
            world.trade_row(7, name, "buy" if name == CALL else "sell", 20, 0.1, quote_id="q-9", at=t + 2)
        world.trade_row(7, PUT, "sell", 20, 0.1, block_trade_id="b-1", at=t + 3)
        out = self.watch(world, cursor)
        self.assertEqual(out["fills"][0]["fill"]["markPrice"], 25.0)
        # A sale of 0.4 at 20 against a mark of 25: $2 given away, 20%, so not off the mark.
        self.assertEqual(out["fills"][0]["fill"]["adverseUsd"], 2.0)
        self.assertNotIn("offMark", out["fills"][0])
        self.assertEqual([f["idempotencyKey"] for f in out["fills"]],
                         ["derive-xyz:7:o-1", "derive-xyz:7:q-9:" + PUT, "derive-xyz:7:q-9:" + CALL,
                          "derive-xyz:7:b-1"])

    def test_a_fill_far_worse_than_the_mark_is_off_it_and_one_better_gives_nothing_away(self):
        world = DutyWorld(subs=[sub(7, 1, 9000)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        world.trade_row(7, PUT, "sell", 10, 1, order_id="o-1", at=t, mark_price="20")
        world.trade_row(7, CALL, "buy", 10, 1, order_id="o-2", at=t + 1, mark_price="20")
        world.trade_row(7, PUT, "sell", 19.5, 1, order_id="o-3", at=t + 2, mark_price="20")
        fills = self.watch(world, cursor)["fills"]
        self.assertEqual([(f["fill"].get("adverseUsd"), f.get("offMark")) for f in fills],
                         [(10.0, True), (0.0, None), (0.5, None)])

    def test_every_asset_that_left_for_someone_else_is_counted_at_a_price_that_stays(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        other = "0x" + "3" * 40
        world.transfers = [flow("t", "0.1", is_outgoing=True, to_wallet=other, asset="ETH", operation_id="a")]
        world.withdrawals = [flow("w", 40, recipient=other, operation_id="b"),
                             flow("w", "0.01", asset="WEETH", operation_id="c"), flow("w", 20)]
        out = self.watch(world)
        self.assertEqual(out["flows"], {"depositedUsd": 0.0, "withdrawnUsd": 52.5, "transferredOutUsd": 340.0})
        world.eth = 9000
        self.assertEqual(self.watch(world, out["cursor"])["flows"], out["flows"])
        world.transfers.append(flow("t", 5, is_outgoing=True, to_wallet=other, asset="NOPE", operation_id="d"))
        world.subs[7]["collaterals"][0]["amount"] = "999"  # what leaves moves a balance: the histories are read
        self.assertTrue(self.watch(world, out["cursor"])["flows"]["unvaluedOut"])

    def test_a_vault_deposit_is_something_that_left_unvalued(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.vault_actions = [{"event_type": "vault_deposit", "status": "cancelled"}]
        self.assertNotIn("unvaluedOut", self.watch(world)["flows"])
        world.vault_actions.append({"event_type": "vault_deposit", "status": "applied"})
        self.assertTrue(self.watch(world)["flows"]["unvaluedOut"])

    def test_positions_moved_to_another_wallet_under_their_mark_and_extra_fees_count_as_taken_out(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, 1)]), sub(8, 1, 0)])
        cursor = self.watch(world)["cursor"]
        t = self.now_ms()
        # To its own subaccount, to another wallet at 5 under a mark of 20, and one with a builder's fee.
        world.trade_row(7, PUT, "sell", 0, 0.2, at=t, is_transfer=True)
        world.trade_row(8, PUT, "buy", 0, 0.2, at=t, is_transfer=True)
        world.trades[1]["trade_id"] = world.trades[0]["trade_id"]
        world.trade_row(7, PUT, "sell", 5, 0.4, at=t + 1, is_transfer=True)
        world.public_trades = [dict(world.trades[-1], wallet=OWNER),
                               dict(world.trades[-1], subaccount_id=99, direction="buy", wallet="0x" + "3" * 40)]
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1", at=t + 2, extra_fee="2.5")
        out = self.watch(world, cursor)
        self.assertEqual(out["flows"]["transferredOutUsd"], 8.5)
        self.assertNotIn("unvaluedOut", out["flows"])
        self.assertEqual(len(out["fills"]), 1)
        after = self.watch(world, out["cursor"])  # carried in the cursor, counted once
        self.assertEqual(after["flows"]["transferredOutUsd"], 8.5)
        self.assertEqual(self.watch(world, cursor)["flows"]["transferredOutUsd"], 8.5)
        world.trade_row(7, PUT, "sell", 0, 0.1, is_transfer=True, mark_price=None)
        out = self.watch(world, after["cursor"])
        self.assertTrue(out["flows"]["unvaluedOut"])
        self.assertTrue(self.watch(world, out["cursor"])["flows"]["unvaluedOut"])

    def test_the_cursor_never_passes_4096_and_never_drops_what_left(self):
        state = {"t": 1, "p": {"7|%s" % os.urandom(20).hex(): 1.5 for _ in range(300)}, "s": {}, "o": {},
                 "x": 12.5, "u": 1, "v": {os.urandom(6).hex(): 123456.123456 for _ in range(derive.WATCH_FROZEN_MAX)}}
        text = derive.encode_cursor(state)
        self.assertLessEqual(len(text), 4096)
        got = derive.decode_cursor(text)
        self.assertEqual((got["x"], got["u"], got["v"]), (12.5, 1, state["v"]))

    def test_keys_and_accounts(self):
        self.assertTrue(self.watch(DutyWorld(subs=[]))["notUsed"])
        self.vault.items.clear()
        rail._SESSIONS.clear()
        del self.vault.calls[:]
        legacy = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(legacy))
        with open(os.path.join(legacy, "derive-trade-%s.json" % OWNER.lower()), "w") as fh:
            json.dump(key_row(4102444800), fh)
        with mock.patch.object(rail, "LEGACY_CRED_DIR", legacy):
            self.assertTrue(self.watch(DutyWorld())["notUsed"])  # the old key file is never moved in
        self.assertFalse([c for c in self.vault.calls if c[0] == "set"])
        self.vault.put(OWNER, key_row(1))
        self.assertEqual(self.watch(DutyWorld(), code=1)["error"]["code"], "no_credential")

    def test_a_fault_is_one_line_and_it_works_in_a_copy(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        stdout = io.StringIO()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(derive, "equity_usd", side_effect=ZeroDivisionError("x")), \
                mock.patch.object(rail, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(derive.main(["copy-watch"]), 1)
        [line] = stdout.getvalue().strip().splitlines()
        self.assertIn("ZeroDivisionError", json.loads(line)["error"]["message"])
        with mock.patch.object(derive, "COPYING", True):
            self.assertIn("cursor", self.watch(world))

    def settled(self, cursor):
        """The cursor as it reads WATCH_FLOWS_SETTLE_SEC after the balances last moved."""
        state = derive.decode_cursor(cursor)
        state["m"] -= derive.WATCH_FLOWS_SETTLE_SEC
        return derive.encode_cursor(state)

    def test_the_cursor_carries_the_subaccounts_and_the_histories_are_read_only_when_balances_move(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.deposits = [flow("d", 1000)]
        out = self.watch(world)
        self.assertEqual(derive.decode_cursor(out["cursor"])["a"], [7])
        counts = lambda: (len(world.calls("public/get_subaccounts")), len(world.flow_reads),  # noqa: E731
                          len(world.calls("private/get_vault_request_history")))
        cursor = self.settled(out["cursor"])
        before = counts()
        again = self.watch(world, cursor)
        self.assertEqual((counts(), again["flows"], again["cursor"]), (before, out["flows"], cursor))
        world.deposits.append(flow("d", 50))
        world.subs[7]["collaterals"][0]["amount"] = "1050"
        moved = self.watch(world, again["cursor"])
        self.assertEqual(moved["flows"]["depositedUsd"], 1050.0)
        # Money moved: the four histories, and the subaccount list, are read again.
        self.assertEqual(counts(), (before[0] + 1, before[1] + 3, before[2] + 1))
        self.assertEqual(self.watch(world, self.settled(moved["cursor"]))["flows"], moved["flows"])
        self.assertEqual(counts(), (before[0] + 1, before[1] + 3, before[2] + 1))

    def test_a_cursor_too_big_leaves_out_what_only_spares_reads_first(self):
        import random
        rng = random.Random(1)
        state = {"t": 1, "p": {"7|%s" % PUT: -0.1}, "e": {"7|%s" % PUT: 20.0}, "o": {"7:o-1": 0.1},
                 "a": [rng.randrange(1 << 40) for _ in range(800)], "b": "ab", "f": [1.0, 0.0, 0.0], "m": 5}
        kept = derive.decode_cursor(derive.encode_cursor(state))
        self.assertEqual({k for k in state if k not in kept}, {"a", "b", "f", "m"})

    def test_the_histories_are_read_again_for_a_while_after_the_balances_move(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        world.deposits = [flow("d", 1000)]
        cursor = self.settled(self.watch(world)["cursor"])
        world.subs[7]["collaterals"][0]["amount"] = "1050"  # credited; Derive's history lists it late
        lagging = self.watch(world, cursor)
        self.assertEqual(lagging["flows"]["depositedUsd"], 1000.0)
        world.deposits.append(flow("d", 50))
        caught_up = self.watch(world, lagging["cursor"])  # no balance moved since, still read again
        self.assertEqual(caught_up["flows"]["depositedUsd"], 1050.0)
        reads = len(world.flow_reads)
        world.deposits.append(flow("d", 7))
        quiet = self.watch(world, self.settled(caught_up["cursor"]))
        self.assertEqual((quiet["flows"]["depositedUsd"], len(world.flow_reads)), (1050.0, reads))

    def test_the_subaccount_list_is_read_again_every_ten_minutes(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        cursor = self.watch(world)["cursor"]
        world.unbound = [99]  # listed by Derive, with no balance this key reads
        self.assertEqual(self.watch(world, cursor)["subaccounts"]["total"], 1)
        state = derive.decode_cursor(cursor)
        state["r"] -= derive.WATCH_SUBACCOUNTS_SEC
        out = self.watch(world, derive.encode_cursor(state))
        self.assertEqual(out["subaccounts"]["total"], 2)
        self.assertEqual(derive.decode_cursor(out["cursor"])["a"], [7, 99])

    def test_derive_s_rate_limit_is_read_again_shortly_not_a_failed_read(self):
        world = DutyWorld(subs=[sub(7, 1, 1000)])
        slow = {"error": {"code": -32000, "message": "Rate limit exceeded", "data": "Retry after 2316 ms"}}
        with mock.patch.object(world, "d_private_get_subaccount", lambda p: slow):
            out = self.watch(world, code=1)
        self.assertEqual((out["ok"], out["retry"], out["error"]["code"]), (False, True, "rate_limited"))
        with mock.patch.object(world, "d_private_get_subaccount",
                               lambda p: {"error": {"code": -32000, "message": "Internal error"}}):
            out = self.watch(world, code=1)
        self.assertEqual(out["error"]["code"], "unreadable")
        self.assertNotIn("retry", out)

    def test_subaccounts_are_read_one_after_another(self):
        world = DutyWorld(subs=[sub(7, 1, 1000), sub(8, 1, 5)])
        with mock.patch.object(rail, "parallel", side_effect=AssertionError("read at once")):
            self.assertEqual(self.watch(world)["subaccounts"], {"total": 2, "readable": 2})


class Verifier(InDuty):
    """The platform verifier: no Butler command, no vault, nothing kept between runs but the cursor."""

    def setUp(self):
        super().setUp()
        os.environ.pop("BEVO_SERVICE_ID")
        self.read_key = 0x1234567
        for p in (mock.patch.dict(os.environ, {"BEVO_VERIFY": "1", "BEVO_VERIFY_WALLET": OWNER,
                                                "BEVO_VERIFY_CREDENTIAL": self.credential([7])}),
                  mock.patch.object(rail, "_vault", side_effect=AssertionError("the vault"))):
            p.start()
            self.addCleanup(p.stop)

    def credential(self, subaccounts, key=None, expiry=4102444800):
        return json.dumps({"key": hex(key or self.read_key), "address": fake_vault.address_of(key or self.read_key),
                           "expirySec": expiry, "subaccounts": subaccounts})

    def world(self, **kw):
        world = DutyWorld(**kw)
        world.run = lambda argv, **k: self.fail("ran %s" % argv[:2])  # no Butler command at all
        return world

    def fresh(self):
        rail.STATE_DIR = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(rail.STATE_DIR, ignore_errors=True))

    def test_it_reads_with_the_read_only_key_and_the_cursor_carries_everything(self):
        world = self.world(subs=[sub(7, 1, 1000), sub(8, 1, 50)])
        out = self.cli(world, "copy-watch")
        self.assertEqual(out["subaccounts"], {"total": 2, "readable": 1})  # the key reads only subaccount 7
        self.assertEqual(out["cashUsd"], 1000.0)
        reader = fake_vault.address_of(self.read_key)
        self.assertEqual({rail.recover_address(rail.eip191_digest(h["X-derivetimestamp"]), h["X-derivesignature"])
                          for m, _, h in world.http if m.startswith("private/")}, {reader})
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1", label="copy:d1:sig:3", role="maker")
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-2")
        self.fresh()
        out = self.cli(world, "copy-watch", "--cursor", out["cursor"])
        self.assertEqual([(f["idempotencyKey"], f.get("clientRef")) for f in out["fills"]],
                         [("derive-xyz:7:o-1:0.1", "copy:d1:sig:3"), ("derive-xyz:7:o-2", None)])
        # $400 free now, worked back through two sold puts ($298.60 each, net).
        self.assertEqual((out["fills"][0]["spendUsd"], out["fills"][0]["venueCashBeforeUsd"]), (300, round(400 + 2 * 298.6, 6)))
        self.fresh()
        self.assertEqual(self.cli(world, "copy-watch", "--cursor", out["cursor"])["fills"], [])
        self.assertLessEqual(len(out["cursor"]), derive.WATCH_CURSOR_MAX)

    def test_it_answers_rate_limited_soon_and_never_looks_past_derive(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        slow = {"error": {"code": -32000, "message": "Rate limit exceeded", "data": "Retry after 1200 ms"}}
        clock, slept = [0.0], []
        fake = types.SimpleNamespace(time=derive.time.time, strftime=derive.time.strftime, gmtime=derive.time.gmtime,
                                     monotonic=lambda: clock[0],
                                     sleep=lambda s: slept.append(s) or clock.__setitem__(0, clock[0] + s))
        with mock.patch.object(world, "d_private_get_subaccount", lambda p: slow), \
                mock.patch.object(derive, "time", fake):
            out = self.cli(world, "copy-watch", code=1)
        self.assertEqual((out["retry"], out["error"]["code"]), (True, "rate_limited"))
        self.assertLessEqual(sum(slept), derive.VERIFY_RATE_SEC)
        self.assertEqual(world.calls("public/get_pending_deposits"), [])

    def test_a_missing_or_lapsed_key_is_no_credential_and_only_watch_and_grant_run(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        world.trade_row(7, PUT, "sell", 20, 0.1, order_id="o-1")
        older = self.cli(world, "copy-watch", "--cursor", "v2:%d:1" % (world.trades[0]["timestamp"] - 1))
        self.assertEqual([f["fill"]["venueRef"] for f in older["fills"]], ["o-1"])  # read on from its time
        self.assertEqual(self.cli(world, "copy-watch", "--cursor", "v9:x", code=2)["error"]["code"], "refused")
        for cred in ("", self.credential([7], expiry=1)):
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": cred}):
                self.assertEqual(self.cli(world, "copy-watch", code=1)["error"]["code"], "no_credential")
        self.assertEqual(self.cli(world, "copy-setup", "--idempotency-key", "k", code=2)["ok"], False)
        os.environ.pop("BEVO_VERIFY")
        self.assertIn("verifier", self.cli(world, "copy-grant", code=2)["error"]["message"])

    def test_a_key_derive_refuses_at_any_read_is_no_credential(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        for method in ("d_private_get_subaccount", "d_private_get_deposit_history",
                       "d_private_get_vault_request_history"):
            with mock.patch.object(world, method, lambda p: {"error": {"code": 14030, "message": "Session key expired"}}):
                self.assertEqual(self.cli(world, "copy-watch", code=1)["error"]["code"], "no_credential", method)

    def test_the_fallback_subaccount_is_read_and_a_new_one_is_not(self):
        world = self.world(subs=[sub(7, 1, 1000), sub(9, 0, 0)])
        with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": self.credential([7, 9])}):
            self.assertEqual(self.cli(world, "copy-watch")["subaccounts"], {"total": 2, "readable": 2})
            world.subs[10] = sub(10, 1, 5)
            self.assertEqual(self.cli(world, "copy-watch")["subaccounts"], {"total": 3, "readable": 2})

    def grant_all(self, world):
        argv = []
        while True:
            out = self.cli(world, "copy-grant", *argv)
            ask = out.get("needsSignature")
            if not ask:
                return out
            sig = fake_vault.sign_message(OWNER_KEY, ask["payload"]) if ask["kind"] == "personalMessage" else \
                fake_vault.sign_digest(OWNER_KEY, rail.derive_action_digest(ask["payload"]))
            argv = ["--resume", out["pending"], "--signature", sig]

    def test_a_wallet_with_no_derive_account_is_granted_and_reads_as_not_used(self):
        for refuses in (False, True):
            world = self.world(subs=[])
            if not refuses:
                world.d_private_set_session_key = lambda p: (
                    world.registered.append(p) or {"public_session_key": p["public_session_key"], "subaccount_ids": []})
            derive._PUBLIC.clear()
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": ""}):
                cred = self.grant_all(world)["credential"]
            self.assertEqual(cred.get("noAccount", False), refuses)
            for text in (json.dumps(cred), ""):
                with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": text}):
                    self.assertTrue(self.cli(world, "copy-watch")["notUsed"])
                    self.assertTrue(self.cli(world, "copy-watch", "--cursor", "v2:5:1")["notUsed"])
            world.subs = {7: sub(7, 1, 40)}
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": json.dumps(cred)}):
                if refuses:
                    self.assertEqual(self.cli(world, "copy-watch", code=1)["error"]["code"], "no_credential")
                else:
                    self.assertEqual(self.cli(world, "copy-watch")["subaccounts"], {"total": 1, "readable": 1})

    def test_a_refused_registration_with_an_account_is_still_a_failure(self):
        world = self.world(subs=[sub(7, 1, 40)])
        world.d_private_set_session_key = lambda p: {"error": {"code": 14014, "message": "Signature invalid"}}
        out = self.cli(world, "copy-grant")
        sig = fake_vault.sign_message(OWNER_KEY, out["needsSignature"]["payload"])
        out = self.cli(world, "copy-grant", "--resume", out["pending"], "--signature", sig)
        sig = fake_vault.sign_digest(OWNER_KEY, rail.derive_action_digest(out["needsSignature"]["payload"]))
        self.cli(world, "copy-grant", "--resume", out["pending"], "--signature", sig, code=1)

    def grant(self, world, *argv):
        out = self.cli(world, "copy-grant", *argv)
        ask = out.get("needsSignature")
        if not ask:
            return out
        if ask["kind"] == "personalMessage":
            sig = fake_vault.sign_message(OWNER_KEY, ask["payload"])
        else:
            sig = fake_vault.sign_digest(OWNER_KEY, rail.derive_action_digest(ask["payload"]))
        return ask, out["pending"], sig

    def test_a_grant_asks_for_the_login_then_the_key_and_answers_a_read_only_credential(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": ""}):
            ask, pending, sig = self.grant(world)
            self.assertEqual(ask["kind"], "personalMessage")
            ask, pending, sig = self.grant(world, "--resume", pending, "--signature", sig)
            self.assertEqual(ask["kind"], "typedData")
            out = self.grant(world, "--resume", pending, "--signature", sig)
        cred = out["credential"]
        [reg] = world.registered
        self.assertEqual((reg["protocol_scopes"], reg["offchain_scopes"], reg["public_session_key"], reg["signer"]),
                         ([], ["account_info"], cred["address"], OWNER))
        self.assertEqual(fake_vault.address_of(int(cred["key"], 16)), cred["address"])
        self.assertEqual((cred["subaccounts"], cred["expirySec"] - derive.time.time() > 364 * 86400), ([7], True))
        with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": json.dumps(cred)}):
            self.assertIn("cursor", self.cli(world, "copy-watch"))

    def test_a_grant_resumes_from_bevo_verify_pending_and_refuses_a_different_resume(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        with mock.patch.dict(os.environ, {"BEVO_VERIFY_CREDENTIAL": ""}):
            ask, pending, sig = self.grant(world)
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_PENDING": pending}):
                other = self.cli(world, "copy-grant", "--resume", "x" + pending, "--signature", sig, code=2)
                self.assertIn("differ", other["error"]["message"])
                ask, pending, sig = self.grant(world, "--signature", sig)
            self.assertEqual(ask["kind"], "typedData")
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_PENDING": "not-a-pending"}):
                bad = self.cli(world, "copy-grant", "--signature", sig, code=2)
                self.assertIn("not one copy-grant gave", bad["error"]["message"])
            with mock.patch.dict(os.environ, {"BEVO_VERIFY_PENDING": pending}):
                out = self.grant(world, "--resume", pending, "--signature", sig)
        self.assertEqual(out["credential"]["subaccounts"], [7])
        self.assertEqual(len(world.registered), 1)

    def test_a_new_grant_retires_the_key_it_replaces_and_a_wrong_signature_registers_nothing(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        ask, pending, sig = self.grant(world)
        bad = self.cli(world, "copy-grant", "--resume", pending, "--signature", fake_vault.sign_message(OTHER_KEY, "x"),
                       code=2)
        self.assertIn("nothing was registered", bad["error"]["message"])
        ask, pending, sig = self.grant(world, "--resume", pending, "--signature", sig)
        ask, pending, sig = self.grant(world, "--resume", pending, "--signature", sig)
        self.assertIn("20 minutes", ask["purpose"])
        self.grant(world, "--resume", pending, "--signature", sig)
        new, old = world.registered
        self.assertEqual(old["public_session_key"], fake_vault.address_of(self.read_key))
        self.assertLess(old["expiry_sec"] - derive.time.time(), 21 * 60)
        self.assertNotEqual(new["public_session_key"], old["public_session_key"])

    def test_a_new_subaccount_is_counted_in_the_read_that_sees_money_move_with_no_public_call_otherwise(self):
        world = self.world(subs=[sub(7, 1, 1000)])
        out = self.cli(world, "copy-watch")
        listed = len(world.calls("public/get_subaccounts"))
        self.fresh()
        out = self.cli(world, "copy-watch", "--cursor", out["cursor"])
        self.assertEqual((len(world.calls("public/get_subaccounts")), out["subaccounts"]),
                         (listed, {"total": 1, "readable": 1}))
        world.subs[10] = sub(10, 1, 100)  # funded from 7: the key, bound at its grant, cannot read it
        world.subs[7]["collaterals"][0]["amount"] = "900"
        self.fresh()
        self.assertEqual(self.cli(world, "copy-watch", "--cursor", out["cursor"])["subaccounts"],
                         {"total": 2, "readable": 1})


class VenueExit(InDuty):
    """`venue.py withdraw` as the close-out runs it: its own argv, the pinned signer, one JSON answer."""

    def setUp(self):
        super().setUp()
        pin = mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": OWNER})
        pin.start()
        self.addCleanup(pin.stop)

    def venue(self, world, *argv, code=0):
        derive._PUBLIC.clear()
        self.vault.signs = 0
        out, err = io.StringIO(), io.StringIO()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(rail, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = venue.main(list(argv))
        self.assertEqual(got, code, err.getvalue())
        text = out.getvalue().strip()
        return json.loads(text.splitlines()[-1]) if text else None

    def withdraw(self, world, *more, mode="--all"):
        return self.venue(world, "withdraw", "--walletid", "w1", "--address", OWNER, mode, "--json", *more)

    def test_under_a_key_it_closes_with_the_key_s_label_and_never_sends_twice(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1)])])
        first = self.withdraw(world, "--idempotency-key", "copyexit:s7")
        label = "cp-" + hashlib.sha256(b"copyexit:s7").hexdigest()[:20]
        self.assertEqual([(o["label"], o["reduce_only"]) for o in world.calls("private/order")], [(label, True)])
        self.assertEqual((first["ok"], first["empty"], world.calls("private/withdraw")), (True, False, []))
        self.assertNotIn("holdUntil", first)
        first = self.withdraw(world, "--idempotency-key", "copyexit:s7")
        second = self.withdraw(world, "--idempotency-key", "copyexit:s7")
        self.assertEqual((len(world.calls("private/order")), len(world.calls("private/withdraw"))), (1, 1))
        self.assertEqual((first["empty"], second["empty"]), (False, True))
        self.assertEqual([(p["key"], p["valueUsd"]) for p in first["pending"]], [("cash", first["withdrawalSent"])])
        self.assertEqual(second["withdrawalSent"], first["withdrawalSent"])  # cumulative under the key, not again
        # The old alias runs the same exit on the same key's state: nothing more is sent.
        self.assertEqual(self.cli(world, "copy-exit", "--idempotency-key", "copyexit:s7")["withdrawalSent"],
                         first["withdrawalSent"])
        self.assertEqual(len(world.calls("private/withdraw")), 1)

    def test_with_no_key_it_is_the_teardown_signed_by_its_own_commands(self):
        ran = []
        with mock.patch.object(venue, "_helper", lambda address, *argv, **kw: ran.append(argv) or ({}, None)):
            out = self.withdraw(DutyWorld(subs=[sub(7, 1, 300)]))
        self.assertEqual(set(out), {"venue", "mode", "moved", "pending", "kept", "empty", "withdrawalSent"})
        self.assertEqual([a[:2] for a in ran], [("withdraw", "--all")])
        self.assertEqual((out["empty"], out["withdrawalSent"]), (True, out["pending"][0]["valueUsd"]))

    def test_a_key_that_is_no_copy_s_closes_out_a_plain_duty_wallet_and_leaves_copy_state_alone(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        with mock.patch.object(derive, "forget_setup", side_effect=AssertionError("not a copy")):
            first = self.withdraw(world, "--idempotency-key", "dutydelete:d1")
            again = self.withdraw(world, "--idempotency-key", "dutydelete:d1")
        self.assertEqual(len(world.calls("private/withdraw")), 1)
        self.assertEqual((first["ok"], first["withdrawalSent"], again["withdrawalSent"]), (True, 299.0, 299.0))
        self.assertTrue(again["empty"])

    def test_a_plain_duty_wallet_with_no_derive_account_waits_only_for_a_deposit_derive_lists(self):
        self.vault.items.clear()
        world = DutyWorld(subs=[], wallet_usdc={8453: 40.0})
        out = self.withdraw(world, "--idempotency-key", "dutydelete:d2")
        self.assertEqual((out["empty"], out["pending"], out["withdrawalSent"]), (True, [], 0))
        # A copy's Stop reads the same USDC as a first deposit that may still be on its way.
        self.assertFalse(self.withdraw(world, "--idempotency-key", "copyexit:d2")["empty"])
        world.pending_deposits = [pending(40)]
        out = self.withdraw(world, "--idempotency-key", "dutydelete:d3")
        self.assertEqual((out["empty"], [p["title"] for p in out["pending"]]), (False, [venue.DEPOSIT_TITLE]))
        world.pending_deposits = urllib.error.URLError("down")
        out = self.withdraw(world, "--idempotency-key", "dutydelete:d4")
        self.assertEqual((out["empty"], [p["key"] for p in out["pending"]]), (False, ["deposit"]))

    def test_under_a_key_with_cash_nothing_is_closed(self):
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1)])])
        out = self.withdraw(world, "--idempotency-key", "copyexit:s8", mode="--cash")
        self.assertEqual((world.calls("private/order"), len(world.calls("private/withdraw"))), ([], 1))
        self.assertEqual((out["kept"][0]["reason"], out["empty"]), ("position_kept", False))

    def test_the_old_exit_call_fills_in_the_wallet_and_takes_everything(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        out = self.venue(world, "withdraw", "--idempotency-key", "copyexit:s1")
        self.assertEqual((out["ok"], out["mode"], out["empty"], out["withdrawalSent"], out["holdUntil"]),
                         (True, "all", False, 299.0, None))
        self.assertEqual(world.calls("private/withdraw")[0]["recipient"], OWNER)
        # No signer pinned: the duty's own wallet, as copy-exit finds it.
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": ""}):
            out = self.venue(world, "withdraw", "--idempotency-key", "copyexit:s1")
        self.assertEqual((out["empty"], out["withdrawalSent"]), (True, 299.0))
        # The duty's own wallet decides; a pinned signer is only a cross-check, and never fills it in.
        for env, words in (({"BEVO_SERVICE_ID": ""}, "BEVO_SERVICE_ID"),
                           ({"BEVO_SERVICE_ID": "", "BEVO_SIGNER_ADDRESS": ""}, "BEVO_SERVICE_ID"),
                           ({"BEVO_SIGNER_ADDRESS": "0x" + "4" * 40}, "pinned")):
            with mock.patch.dict(os.environ, env):
                refused = self.venue(world, "withdraw", "--idempotency-key", "copyexit:s1", code=2)
            self.assertEqual((refused["ok"], words in refused["error"]["message"]), (False, True))
        self.assertEqual(len(world.calls("private/withdraw")), 1)
        self.assertEqual(self.venue(world, "withdraw", "--idempotency-key", "bad key!", code=2)["error"]["code"],
                         "refused")

    def test_a_withdrawal_that_became_a_card_waits_for_it(self):
        world = DutyWorld(subs=[sub(7, 1, 300)])
        signs = world.run

        def run(argv, **kw):
            if "--auto-execute" in argv and argv[:2] in (["acp", "wallet"], ["bevo-wallet", "sign-typed-data"]):
                return World.run(world, [a for a in argv if a != "--auto-execute"], **kw)
            return signs(argv, **kw)

        world.run = run
        out = self.withdraw(world, "--idempotency-key", "copyexit:c1")
        filed = len(world.filed)
        self.assertEqual((out["empty"], out["withdrawalSent"], [p["key"] for p in out["pending"]]),
                         (False, 0, ["cash"]))
        with mock.patch.object(venue, "WITHDRAW_GAP_SEC", 0):
            out = self.withdraw(world, "--idempotency-key", "copyexit:c1")
        self.assertEqual((len(world.filed), out["empty"], world.calls("private/withdraw")), (filed, False, []))
        for argv in world.filed:
            world.sign(argv)
        out = self.withdraw(world, "--idempotency-key", "copyexit:c1")
        self.assertEqual((len(world.calls("private/withdraw")), out["withdrawalSent"]), (1, 299.0))

    def test_copy_watch_s_account_is_one_shape_and_adds_up_to_its_equity(self):
        order = {"order_id": "o-rest", "instrument_name": CALL, "direction": "buy", "amount": "0.1",
                 "filled_amount": "0", "limit_price": "1", "order_status": "open"}
        world = DutyWorld(subs=[sub(7, 1, 1000, positions=[position(PUT, -0.1, mark=20)], orders=[order])])
        world.subs[7]["collaterals"].append({"asset_name": "ETH", "amount": "0.5", "mark_value": "1500"})
        watch = self.cli(world, "copy-watch")
        a = watch["account"]
        # As the close-out view counts it: a sold put is worth 0 and its $2 buy-back comes out of free USDC.
        self.assertEqual((a["freeUsd"], a["inTransitUsd"]), (997.9, 0))
        self.assertEqual([(p["key"], p["valueUsd"], p["closable"]) for p in a["positions"]],
                         [(PUT, 0.0, False), ("collateral:ETH", 1500.0, False)])
        self.assertEqual([(o["key"], o["reservedUsd"]) for o in a["orders"]], [("o-rest", 0.1)])
        equity = a["freeUsd"] + a["inTransitUsd"] + sum(p["valueUsd"] for p in a["positions"]) + \
            sum(o["reservedUsd"] for o in a["orders"])
        self.assertAlmostEqual(equity, watch["equityUsd"], places=6)
        self.assertEqual(watch["cashUsd"], 699.9)  # the old reading fields stay for now

    def test_a_part_collateral_put_still_adds_up_to_its_equity(self):
        # $150 posted for a put whose full cover is $300: the account is worth its USDC less the buy-back.
        world = DutyWorld(subs=[sub(7, 1, 150, positions=[position(PUT, -0.1, mark=20)])])
        watch = self.cli(world, "copy-watch")
        a = watch["account"]
        self.assertEqual((a["freeUsd"], [p["valueUsd"] for p in a["positions"]]), (148.0, [0.0]))
        self.assertAlmostEqual(a["freeUsd"] + sum(p["valueUsd"] for p in a["positions"]), watch["equityUsd"], places=6)

    def test_a_perp_is_worth_its_margin_and_p_and_l_never_less_than_nothing(self):
        def account(pnl, margin):
            row = {"instrument_name": "ETH-PERP", "amount": "0.5", "average_price": "3000", "unrealized_pnl": str(pnl)}
            row = {**row, "initial_margin": str(margin)} if margin is not None else row
            got = self.cli(DutyWorld(subs=[sub(7, 1, 1000, positions=[row])]), "copy-watch")["account"]
            [p] = got["positions"]
            return got["freeUsd"], p["valueUsd"]
        # Derive gives the margin as a negative requirement, and counts it in the USDC.
        self.assertEqual(account(20, -100), (900.0, 120.0))
        self.assertEqual(account(-150, -100), (900.0, 0.0))
        self.assertEqual(account(-150, None), (1000.0, None))


class VerifierKey(unittest.TestCase):
    """A raw key is usable only in the verifier, and only to log in."""

    def test_outside_the_verifier_it_signs_nothing(self):
        for env in ({}, {"BEVO_VERIFY": "0"}, IN_DUTY):
            with mock.patch.dict(os.environ, env, clear=True):
                for call in (verifier_key.new_key, lambda: verifier_key.address_of(TRADE_KEY),
                             lambda: verifier_key.sign_login(TRADE_KEY, "1764000000000"),
                             lambda: derive.VerifierReader(OWNER, {"key": hex(TRADE_KEY)})):
                    with self.assertRaises(rail.Refused):
                        call()

    def test_in_the_verifier_it_signs_a_login_and_nothing_else(self):
        with mock.patch.dict(os.environ, {"BEVO_VERIFY": "1"}):
            signature = verifier_key.sign_login(TRADE_KEY, "1764000000000")
            self.assertEqual(signature, fake_vault.sign_message(TRADE_KEY, "1764000000000"))
            self.assertEqual(verifier_key.address_of(TRADE_KEY), TRADE_SIGNER)
            reader = derive.VerifierReader(OWNER, {"key": hex(TRADE_KEY)})
            for call in (lambda: verifier_key.sign_login(TRADE_KEY, "Transfer all"),
                         lambda: reader.sign_action(7, derive.MODULES["trade"], "0x", 60)):
                with self.assertRaises(rail.Refused):
                    call()

    def test_no_other_script_reaches_it(self):
        for name in os.listdir(td.SCRIPTS):
            if name.endswith((".py", ".mjs")) and name not in ("verifier_key.py", "derive.py"):
                self.assertNotIn("verifier_key", (td.SCRIPTS / name).read_text(), name)


class Signs(InDuty):
    """Each copy phase asks the wallet to sign only Derive's Action for its own module: the session-key
    module in setup and grant, the withdrawal module in exit. The server does not check this, so
    the registry review relies on it."""

    MATCHING = {"name": "Matching", "version": "1.0", "chainId": 1,
                "verifyingContract": "0xeB8d770ec18DB98Db922E9D83260A585b9F0DeAD"}
    SESSION_KEY_MODULE = "0xe330CF64ff6EbF41699aad344Cb21d78db1D2bb6"
    WITHDRAWAL_MODULE = "0x9d0E8f5b25384C7310CB8C6aE32C8fbeb645d083"

    def setUp(self):
        super().setUp()
        rule = lambda module: {"primaryType": "Action", "domain": self.MATCHING, "message": {"module": [module]}}
        self.signs = {"setup": [rule(self.SESSION_KEY_MODULE)], "exit": [rule(self.WITHDRAWAL_MODULE)],
                      "grant": [rule(self.SESSION_KEY_MODULE)]}

    def matches(self, typed, phase):
        return any(typed["primaryType"] == r["primaryType"]
                   and all(str(typed["domain"].get(k)).lower() == str(v).lower() for k, v in r["domain"].items())
                   and all(str(typed["message"].get(k)).lower() in [str(v).lower() for v in allowed]
                           for k, allowed in r["message"].items())
                   for r in self.signs[phase])

    def asked(self, world):
        """(typed data, personal messages) the wallet was asked to sign, and forgets them."""
        typed = [json.loads(world.flag(a, "--data")) for a in world.filed if "--data" in a and kind_of(a) != "sign-message"]
        typed = [t for t in typed if "primaryType" in t]
        messages = [world.flag(a, "--message") for a in world.filed if kind_of(a) == "sign-message"]
        self.assertEqual(len(typed) + len(messages), len(world.filed))
        world.filed = []
        return typed, messages

    def check(self, phase, typed, messages):
        self.assertTrue(typed and messages, phase)
        for t in typed:
            self.assertTrue(self.matches(t, phase), (phase, t))
        for m in messages:
            self.assertRegex(m, r"^\d{13}$")
            self.assertLess(abs(int(m) - derive.time.time() * 1000), 600_000)

    def test_setup_exit_and_grant_sign_only_what_their_phase_declares(self):
        world = DutyWorld(subs=[sub(7, 1, 50)], wallet_usdc={})
        self.vault.items.clear()
        rail._SESSIONS.clear()
        self.cli(world, "copy-setup", "--idempotency-key", "copysetup:d1")
        setup, messages = self.asked(world)
        self.check("setup", setup, messages)

        world.subs = {7: sub(7, 1, 1000, positions=[position(PUT, -0.1)], orders=[
            {"order_id": "o-rest", "instrument_name": CALL, "direction": "buy", "amount": "0.1",
             "filled_amount": "0", "limit_price": "1", "order_status": "open"}])}
        for _ in range(2):  # closes, then withdraws
            self.cli(world, "copy-exit", "--idempotency-key", "copyexit:9")
        exit_, messages = self.asked(world)
        self.check("exit", exit_, messages)
        [withdrawal] = exit_
        self.assertFalse(self.matches(withdrawal, "setup") or self.matches(withdrawal, "grant"))
        self.assertFalse(self.matches(setup[0], "exit"))

        os.environ.pop("BEVO_SERVICE_ID")
        old = json.dumps({"key": hex(0x77), "expirySec": 4102444800, "subaccounts": [7]})
        with mock.patch.dict(os.environ, {"BEVO_VERIFY": "1", "BEVO_VERIFY_WALLET": OWNER,
                                          "BEVO_VERIFY_CREDENTIAL": old}):
            typed, messages, argv = [], [], []
            while True:
                out = self.cli(world, "copy-grant", *argv)
                ask = out.get("needsSignature")
                if not ask:
                    break
                if ask["kind"] == "personalMessage":
                    messages.append(ask["payload"])
                    sig = fake_vault.sign_message(OWNER_KEY, ask["payload"])
                else:
                    typed.append(ask["payload"])
                    sig = fake_vault.sign_digest(OWNER_KEY, rail.derive_action_digest(ask["payload"]))
                argv = ["--resume", out["pending"], "--signature", sig]
        self.assertEqual(len(typed), 2)  # the new key, and the one it retires
        self.check("grant", typed, messages)
        self.assertFalse(any(self.matches(withdrawal, p) for p in ("setup", "grant")))


class SkillDoorbellAndReady(unittest.TestCase):
    """The skill rings the doorbell and says ready itself, only in a leader's duty: never from a chat,
    a copy, or the verifier, and once per duty version for ready."""

    LEADER = {"BEVO_SESSION_ID": "agent:main:bevo:duty:d-1", "BEVO_SERVICE_ID": "d-1", "BEVO_DUTY_VERSION": "3"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch_state = mock.patch.object(rail, "STATE_DIR", self.tmp.name)
        patch_state.start()
        self.addCleanup(patch_state.stop)
        self.addCleanup(setattr, derive, "COPYING", False)

    def env(self, extra=None, drop=()):
        env = {k: v for k, v in os.environ.items()
               if k not in ("BEVO_SESSION_ID", "BEVO_SERVICE_ID", "BEVO_COPY_SKILLS", "BEVO_VERIFY", "BEVO_DUTY_VERSION")}
        env.update(self.LEADER)
        env.update(extra or {})
        for k in drop:
            env.pop(k, None)
        return mock.patch.dict(os.environ, env, clear=True)

    def test_only_a_leader_s_own_duty_run_speaks(self):
        with self.env():
            self.assertTrue(derive.leader_duty())
        with self.env(drop=("BEVO_SESSION_ID",)):
            self.assertFalse(derive.leader_duty())  # a chat
        with self.env({"BEVO_SESSION_ID": "agent:main:bevo:chat:1"}):
            self.assertFalse(derive.leader_duty())
        with self.env({"BEVO_COPY_SKILLS": "[{}]"}):
            self.assertFalse(derive.leader_duty())  # a copy duty
        with self.env({"BEVO_VERIFY": "1"}):
            self.assertFalse(derive.leader_duty())
        with self.env():
            derive.COPYING = True
            self.assertFalse(derive.leader_duty())

    def test_a_ring_goes_through_the_launcher_and_never_raises(self):
        launcher = os.path.join(self.tmp.name, "bevo-copy")
        with open(launcher, "w") as fh:
            fh.write("#!/bin/sh\necho \"[$1]\" >> \"$0.log\"\necho \'{\"sent\": true}\'\n")
        os.chmod(launcher, 0o755)
        with self.env({"PATH": self.tmp.name + os.pathsep + os.environ.get("PATH", "")}):
            derive.ring_doorbell()
            self.assertEqual(derive.bevo_copy("ready"), {"sent": True})
        with open(launcher + ".log") as fh:
            self.assertEqual(fh.read().split(), ["[doorbell]", "[ready]"])
        with self.env({"PATH": self.tmp.name}), mock.patch.object(derive.shutil, "which", return_value=None):
            self.assertIsNone(derive.bevo_copy("doorbell"))  # an image without the launcher
        with mock.patch.object(derive.shutil, "which", return_value="/x"), \
                mock.patch.object(derive.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 4)):
            self.assertIsNone(derive.bevo_copy("doorbell"))
        with self.env(drop=("BEVO_SESSION_ID",)), mock.patch.object(derive, "bevo_copy") as said:
            derive.ring_doorbell()
            said.assert_not_called()

    def test_ready_is_said_once_per_version_and_only_with_cash_to_trade(self):
        funded = {"exists": True, "free_usd": 25.0}
        with self.env(), mock.patch.object(derive, "bevo_copy", return_value={"sent": True}) as said:
            derive.note_ready({"exists": True, "free_usd": 5.0})
            said.assert_not_called()  # under Derive's minimum
            derive.note_ready(funded)
            derive.note_ready(funded)
            self.assertEqual(said.call_count, 1)
        with self.env({"BEVO_DUTY_VERSION": "4"}), mock.patch.object(derive, "bevo_copy", return_value={"sent": True}) as said:
            derive.note_ready(funded)  # a code change: asked again
            self.assertEqual(said.call_count, 1)
        with self.env(drop=("BEVO_SESSION_ID",)), mock.patch.object(derive, "bevo_copy") as said:
            derive.note_ready(funded)
            said.assert_not_called()

    def test_a_ready_not_taken_is_asked_again_later_not_on_every_read(self):
        funded = {"exists": True, "free_usd": 25.0}
        with self.env({"BEVO_DUTY_VERSION": "7"}), \
                mock.patch.object(derive, "bevo_copy", return_value={"sent": False, "reason": "unreachable"}) as said:
            derive.note_ready(funded)
            derive.note_ready(funded)
            self.assertEqual(said.call_count, 1)
            with mock.patch.object(derive.time, "time", return_value=__import__("time").time() + derive.READY_RETRY_SEC + 1):
                derive.note_ready(funded)
            self.assertEqual(said.call_count, 2)


if __name__ == "__main__":
    unittest.main()
