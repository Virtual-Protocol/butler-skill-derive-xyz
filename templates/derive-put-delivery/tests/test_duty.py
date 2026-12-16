"""duty.py run against scripted reads, clocks and acp answers.

    python3 -m unittest discover -s tests -v

The first half is the stand-in for the `bevo` SDK the tests run duty.py against:

A scripted stand-in for the `bevo` SDK, for running duty.py offline.

`run(...)` installs a fresh fake as `bevo`, sets PARAMS, pins the clock to each
tick's time, intercepts `subprocess.run`, executes duty.py to the end of its
ticks (or to `bevo.done()`), and returns the fake for assertions.
"""

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

EXPIRY = 1793347200  # ETH-20261030-2450-P: 2026-10-30T08:00:00Z

PUT = {
    "INSTRUMENT": "ETH-20261030-2450-P",
    "UNDERLYING": "ETH",
    "TOKEN_ID": "native:8453",
    "STRIKE": 2450,
    "SIZE": 2.04,
    "PREMIUM_USD": 55.17,
    "COLLATERAL_USD": 4998,
}


def _words():
    """duty.py's WORDS, read without running it."""
    for node in ast.parse((ROOT / "duty.py").read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "WORDS":
            return ast.literal_eval(node.value)
    raise AssertionError("duty.py has no WORDS")


WORDS = _words()
NOTES = WORDS["en"]
SEPARATOR = " · "


def fill(template, values):
    """The container's fill: a " · " part that names a missing value is left out, and numbers
    are written en-US with at most 2 decimals."""
    out = []
    for part in template.split(SEPARATOR):
        missing = False

        def value(match):
            nonlocal missing
            v = values.get(match.group(1))
            if v is None or v == "":
                missing = True
                return ""
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return format(v, ",") if float(v).is_integer() else format(round(v, 2), ",")
            return str(v)

        text = re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", value, part)
        if not missing and text.strip():
            out.append(text.strip())
    return SEPARATOR.join(out)


class BevoError(Exception):
    pass


class FakeBevo:
    BevoError = BevoError
    SERVICE_ID = "svc-1"

    def __init__(self, times, reads, acp, statuses, state):
        self.times = list(times)
        self.reads = dict(reads)
        self.acp_replies = list(acp)
        self.statuses = dict(statuses)
        self.state = dict(state)
        self.now = None
        self.logs, self.notes, self.fails, self.dones = [], [], [], []
        self.pushes, self.named = [], []
        self.lines = []
        self.read_calls, self.acp_calls = [], []

    def log(self, message):
        self.logs.append(str(message))

    def render(self, name, values):
        """A named note, rendered the way the container renders it, in English."""
        self.named.append(name)
        note = NOTES[name]
        return fill(note["text"], values), fill(note.get("push") or "", values) or None

    def notify(self, text, quiet=False, push=None, **values):
        if values:
            text, push = self.render(text, values)
        self.notes.append(str(text))
        self.pushes.append(push)
        return {"ok": True}

    def fail(self, reason):
        self.fails.append(str(reason))

    def done(self, summary=None, **values):
        if values:
            summary, push = self.render(summary, values)
            self.pushes.append(push)
        self.dones.append(summary)
        raise SystemExit(0)

    def read(self, path, params=None):
        if path != "/me":  # the owner's language, read once for the notes: not what these tests count
            self.read_calls.append((path, dict(params or {})))
        value = self.reads.get(path)
        if callable(value):
            value = value(params or {})
        if isinstance(value, BaseException):
            raise value
        if value is None:
            raise BevoError("no fixture for %s" % path)
        return value

    def status(self, next, last=None, next_at=None, **values):
        self.lines.append((next, values))

    def skill(self, argv):
        """The skill's `derive.py account`, `ticker` and `settlement`, answered from the read
        fixtures keyed by the command's name, their flags as params."""
        assert argv[1] == "/skills/derive-xyz/scripts/derive.py", argv
        args = list(argv[2:])
        path = args.pop(0)
        params = {}
        while args:
            flag = args.pop(0)[2:]
            params[flag] = args.pop(0) if args and not args[0].startswith("--") else True
        try:
            body = self.read(path, params)
        except BevoError as exc:
            return subprocess.CompletedProcess(argv, 1, "", "error: %s" % exc)
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")

    def exec_status(self, key, route="trade"):
        return self.statuses.get(key, {"state": "not_found"})

    def ticks(self):
        for at in self.times:
            self.now = at
            yield {"kind": "timer"}

    def _run(self, argv, **_kwargs):
        if argv[0] != "acp":
            return self.skill(argv)
        self.acp_calls.append(list(argv))
        stdout = self.acp_replies.pop(0) if self.acp_replies else ""
        return subprocess.CompletedProcess(argv, 0, stdout, "")


def run(params, times, reads=None, acp=(), statuses=None, state=None, name="ETH note"):
    fake = FakeBevo(times, {"/duties": {"duties": []}, **(reads or {})}, acp, statuses or {}, state or {})
    sys.modules["bevo"] = fake
    os.environ["PARAMS"] = json.dumps({"DERIVE_SCRIPTS": "/skills/derive-xyz/scripts", **params})
    os.environ["BEVO_SERVICE_NAME"] = name
    spec = importlib.util.spec_from_file_location("duty_under_test", ROOT / "duty.py")
    module = importlib.util.module_from_spec(spec)
    real_time = time.time
    with mock.patch("time.time", lambda: fake.now if fake.now is not None else real_time()), \
            mock.patch("subprocess.run", fake._run):
        try:
            spec.loader.exec_module(module)
        except SystemExit:
            pass
    return fake


def hours(n):
    return int(n * 3600)


def answer(**fields):
    return json.dumps(fields)


SOURCE = (Path(__file__).resolve().parent.parent / "duty.py").read_text()
ASKS = re.compile(r"\?|\bsay the word\b|\bwant me to\b|\bshall i\b|\bshould i\b|\breply\b", re.I)

SETTLED_AT = EXPIRY + hours(1)
KEY = "note:svc-1:deliver"


def priced(value):
    return {"ticker": {"instrument": "ETH-20261030-2450-P", "index": value, "mark": "12.3"}}


def settled(value):
    return {"settlement": {"price": value}}


def held(*rows):
    return {"account": {"available": True, "account": {"exists": True, "positions": list(rows)}}}


SOLD = held({"instrument": PUT["INSTRUMENT"], "size": -2.04})


class HeadsUp(unittest.TestCase):
    def test_once_inside_the_window(self):
        fake = run(PUT, [EXPIRY - hours(30), EXPIRY - hours(20), EXPIRY - hours(19)], dict(priced("2705.5"), **SOLD))
        self.assertEqual(len(fake.notes), 1)
        self.assertEqual(fake.notes, ["ETH note · ETH-20261030-2450-P: ETH is at $2,706, above your $2,450: if it "
                                      "ends there you keep the whole premium and your collateral is free again · "
                                      "It settles in about 20 hours."])

    def test_the_push_says_which_side(self):
        above = run(PUT, [EXPIRY - hours(20)], dict(priced("2705.5"), **SOLD))
        self.assertEqual(above.pushes, ["ETH-20261030-2450-P settles in ~20 h: ETH $2,706, above your strike"])
        under = run(PUT, [EXPIRY - hours(5)], dict(priced("2300"), **SOLD))
        self.assertEqual(under.pushes, ["ETH-20261030-2450-P settles in ~5 h: ETH $2,300, under your strike"])

    def test_under_the_strike_says_it_will_buy(self):
        fake = run(PUT, [EXPIRY - hours(5)], dict(priced("2300"), **SOLD))
        self.assertIn("you may end up buying ETH at $2,450; if it settles there, I will buy the ETH",
                      fake.notes[0])


class Settlement(unittest.TestCase):
    def test_out_of_the_money_keeps_everything_and_buys_nothing(self):
        fake = run(PUT, [SETTLED_AT], settled("2600"), acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertIn("You kept your $4,998.00 and the $55.17 premium, so there was nothing to buy",
                      fake.dones[0])

    def test_at_the_strike_buys_nothing(self):
        fake = run(PUT, [SETTLED_AT], settled("2450"), acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])

    def test_unpublished_buys_nothing_and_says_so_once_after_six_hours(self):
        fake = run(PUT, [SETTLED_AT, EXPIRY + hours(7), EXPIRY + hours(8)], settled(None),
                   acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertEqual(len(fake.notes), 1)
        self.assertEqual(fake.dones, [])

    def test_a_broken_read_never_buys(self):
        fake = run(PUT, [SETTLED_AT, EXPIRY + hours(7)], {"settlement": BevoError("503")},
                   acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertIn("I will buy nothing until I can", fake.notes[0])

    def test_a_zero_price_never_buys(self):
        fake = run(PUT, [SETTLED_AT], settled("0"), acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertEqual(fake.dones, [])


class Delivery(unittest.TestCase):
    def test_buys_size_times_settlement_of_the_pinned_token_with_one_literal_key(self):
        fake = run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [[
            "acp", "trade", "--token-in", "usdc", "--chain-in", "8453",
            "--amount-in", "4488.00", "--token-out", "eth", "--chain-out", "8453",
            "--idempotency-key", KEY,
        ]])
        self.assertIn("You agreed to buy 2.04 ETH at $2,450", fake.dones[0])
        self.assertIn("you now own about 2.04 ETH", fake.dones[0])

    def test_an_old_options_duty_on_the_same_put_buys_it_not_this_one(self):
        old = {"id": "old-1", "name": "options-put-delivery", "enabled": True,
               "env": {"RECIPE": "options-put-delivery@2",
                       "PARAMS": json.dumps({"VENUE": "derive", "INSTRUMENT": PUT["INSTRUMENT"]})}}
        fake = run(PUT, [SETTLED_AT], {**settled("2200"), "/duties": {"duties": [old]}},
                   acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertIn("rather than buy it twice", fake.dones[0])

    def test_a_disabled_or_other_instrument_duty_does_not_stop_it(self):
        others = [{"id": "a", "enabled": False, "env": {"RECIPE": "options-put-delivery@2",
                                                        "PARAMS": json.dumps({"INSTRUMENT": PUT["INSTRUMENT"]})}},
                  {"id": "b", "enabled": True, "env": {"RECIPE": "derive-put-delivery@0.1.0",
                                                       "PARAMS": json.dumps({"INSTRUMENT": "ETH-20261225-1000-P"})}}]
        fake = run(PUT, [SETTLED_AT], {**settled("2200"), "/duties": {"duties": others}},
                   acp=[answer(executed=True)])
        self.assertEqual(len(fake.acp_calls), 1)

    def test_an_unreadable_duty_list_buys_nothing_and_tries_again(self):
        fake = run(PUT, [SETTLED_AT], {**settled("2200"), "/duties": BevoError("down")},
                   acp=[answer(executed=True)])
        self.assertEqual((fake.acp_calls, fake.dones), ([], []))

    def test_the_buy_never_costs_more_than_the_collateral(self):
        fake = run(PUT, [SETTLED_AT], settled("2449.99"), acp=[answer(executed=True)])
        argv = fake.acp_calls[0]
        self.assertLessEqual(float(argv[argv.index("--amount-in") + 1]), PUT["COLLATERAL_USD"])

    def test_an_approval_card_is_pending_not_owned(self):
        fake = run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(asked=True, status="manual")])
        self.assertIn("waiting on your approval", fake.dones[0])
        self.assertNotIn("you now own", fake.dones[0])

    def test_an_unreadable_answer_is_unknown_and_checked_not_retried(self):
        fake = run(PUT, [SETTLED_AT, SETTLED_AT + 900], settled("2200"), acp=["Error: socket hang up"],
                   statuses={KEY: {"state": "in_flight"}})
        self.assertEqual(len(fake.acp_calls), 1)
        self.assertIn("not certain whether the ETH purchase went through", fake.dones[0])
        self.assertTrue(any("exec_status: in_flight" in line for line in fake.logs))

    def test_a_refusal_holds_the_loss_in_cash(self):
        fake = run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(error="wallet_short")])
        self.assertIn("could not buy the ETH", fake.dones[0])

    def test_a_token_pin_is_bought_by_its_address_on_its_own_chain(self):
        cbbtc = "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf"
        btc = dict(PUT, INSTRUMENT="BTC-20261030-75000-P", UNDERLYING="BTC",
                   TOKEN_ID=cbbtc + ":8453", STRIKE=75000, SIZE=0.06, COLLATERAL_USD=4500)
        fake = run(btc, [SETTLED_AT], settled("70000"), acp=[answer(executed=True)])
        argv = fake.acp_calls[0]
        self.assertEqual(argv[argv.index("--token-out") + 1], cbbtc)
        self.assertEqual(argv[argv.index("--chain-out") + 1], "8453")
        self.assertEqual(argv[argv.index("--amount-in") + 1], "4200.00")  # 0.06 x 70,000

class ClosedEarly(unittest.TestCase):
    def test_a_note_bought_back_early_finishes_and_never_buys(self):
        fake = run(PUT, [EXPIRY - hours(5), EXPIRY - hours(5) + 900, SETTLED_AT],
                   dict(priced("2300"), **settled("2200"), **held()), acp=[answer(executed=True)])
        self.assertEqual(len(fake.dones), 1)
        self.assertIn("was bought back before expiry, so there is nothing left to watch or buy", fake.dones[0])
        self.assertEqual(fake.acp_calls, [])

    def test_missing_at_the_last_check_before_expiry_never_buys(self):
        # Bought back in the final 15 minutes: one empty read, then expiry.
        fake = run(PUT, [EXPIRY - 600, SETTLED_AT], dict(settled("2200"), **held()),
                   acp=[answer(executed=True)])
        self.assertEqual(fake.acp_calls, [])
        self.assertIn("missing from your Derive account at my last check before expiry", fake.dones[0])
        self.assertIn("did not buy the ETH", fake.dones[0])

    def test_a_blip_then_held_still_buys(self):
        queue = [held()["account"], SOLD["account"]]
        reads = dict(priced("2300"), **settled("2200"))
        reads["account"] = lambda _params: queue.pop(0) if len(queue) > 1 else queue[0]
        fake = run(PUT, [EXPIRY - 1800, EXPIRY - 900, SETTLED_AT], reads, acp=[answer(executed=True)])
        self.assertEqual(len(fake.acp_calls), 1)

    def test_an_account_with_no_trading_key_is_unread_never_closed(self):
        reads = dict(priced("2300"))
        reads["account"] = {"available": False, "action": "setup"}
        fake = run(PUT, [EXPIRY - hours(30), EXPIRY - hours(29)], reads)
        self.assertEqual(fake.dones, [])
        self.assertNotIn("not_held_reads", {k: v for k, v in fake.state.items() if v})

    def test_an_unreadable_account_still_buys(self):
        reads = dict(priced("2300"), **settled("2200"))
        reads["account"] = BevoError("503")
        fake = run(PUT, [EXPIRY - 900, SETTLED_AT], reads, acp=[answer(executed=True)])
        self.assertEqual(len(fake.acp_calls), 1)


class Settings(unittest.TestCase):
    def assert_paused(self, params, why):
        fake = run(params, [SETTLED_AT], settled("2200"), acp=[answer(executed=True)])
        self.assertIn("does nothing until its settings are fixed", fake.notes[0])
        self.assertIn(why, fake.notes[0])
        self.assertEqual(fake.read_calls, [])
        self.assertEqual(fake.acp_calls, [])

    def test_only_a_put(self):
        self.assert_paused(dict(PUT, INSTRUMENT="ETH-20261030-2450-C"), "is a call")

    def test_a_pin_is_required_and_must_be_one(self):
        for pin in ["", "ETH", "stock:ETH:0", "native:base"]:
            self.assert_paused(dict(PUT, TOKEN_ID=pin), "is not a pinned token")

    def test_the_underlying_must_match_the_instrument(self):
        self.assert_paused(dict(PUT, UNDERLYING="BTC"), "not an option on UNDERLYING BTC")


class Boundary(unittest.TestCase):
    def test_every_other_command_is_the_skills_own_script_and_never_asks_to_log_in(self):
        reads = dict(priced("2300"), **held({"instrument": "ETH-20261030-2450-P", "size": -0.5}))
        fake = run(PUT, [EXPIRY - hours(5)], reads)
        self.assertEqual([path for path, _ in fake.read_calls], ["account", "ticker"])
        self.assertEqual(fake.read_calls[0][1], {"full": True})

    def test_its_one_acp_call_carries_a_literal_idempotency_key(self):
        calls = [n for n in ast.walk(ast.parse(SOURCE))
                 if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"
                 and isinstance(n.args[0], ast.List) and isinstance(n.args[0].elts[0], ast.Constant)
                 and n.args[0].elts[0].value == "acp"]
        self.assertEqual(len(calls), 1)
        literals = [e.value for e in calls[0].args[0].elts if isinstance(e, ast.Constant)]
        self.assertEqual(literals[:2], ["acp", "trade"])
        self.assertIn("--idempotency-key", literals)

    def test_no_note_asks_the_owner_anything(self):
        worlds = [
            run(PUT, [EXPIRY - hours(5)], dict(priced("2300"), **SOLD)),
            run(PUT, [SETTLED_AT], settled("2600")),
            run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(executed=True)]),
            run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(asked=True)]),
            run(PUT, [SETTLED_AT], settled("2200"), acp=["?"]),
            run(PUT, [SETTLED_AT, EXPIRY + hours(7)], settled(None)),
            run(PUT, [SETTLED_AT, EXPIRY + hours(7)], {"settlement": BevoError("x")}),
        ]
        for fake in worlds:
            for text in fake.notes + [d for d in fake.dones if d]:
                self.assertIsNone(ASKS.search(text), text)



class Languages(unittest.TestCase):
    """Every note in en, ko and zh, from duty.py's own reviewed table: the same notes, the same
    values, and a push that fits the lock screen."""

    #: The longest values a note is filled with.
    LONG = {"option": "BTC-20261231-100000-P", "asset": "BTC", "wallet": "weekly-btc-puts",
            "duty": "weekly-btc-puts", "hours": 168, "size": "12.34", "done": "12.34",
            "until": "23:59 UTC", "stopped_at": "23:59 UTC", "other": "weekly-btc-puts"}

    def test_every_language_words_every_note_with_the_same_values(self):
        names = lambda text: set(re.findall(r"\{(\w+)\}", text or ""))
        for lang, notes in WORDS.items():
            self.assertEqual(set(notes), set(NOTES), lang)
            for name, note in notes.items():
                for field in ("text", "push"):
                    self.assertEqual(names(note.get(field)), names(NOTES[name].get(field)), (lang, name, field))

    def test_a_push_fits_the_lock_screen_with_the_longest_values(self):
        for lang, notes in WORDS.items():
            for name, note in notes.items():
                if note.get("push"):
                    values = {k: self.LONG.get(k, "-$123,456.78") for k in re.findall(r"\{(\w+)\}", note["push"])}
                    self.assertLessEqual(len(fill(note["push"], values)), 80, (lang, name))

    def test_every_note_is_sent_and_only_through_the_table(self):
        source = (ROOT / "duty.py").read_text()
        self.assertEqual(set(re.findall(r'\btell(?:_done)?\("([a-z_]+)"', source)), set(NOTES))
        self.assertEqual(re.findall(r"bevo\.(?:notify|done)\(", source), ["bevo.notify(", "bevo.done("])

    def test_korean_as_filed(self):
        fake = run(dict(PUT, LANGUAGE="ko"), [SETTLED_AT], settled("2200"), acp=[answer(executed=True)])
        self.assertEqual(fake.dones, ["ETH note · ETH-20261030-2450-P: ETH 결제가 $2,200, 행사가 $2,450보다 낮아요. "
                                      "2.04 ETH만큼을 $2,450에 사기로 했는데, 현재 가치보다 $510.00 비싸요 · 프리미엄 "
                                      "$55.17 반영 후: -$454.83 · 제가 대신 ETH 코인을 샀고, 이제 약 2.04 ETH만큼 보유하고 "
                                      "있어요 · 나머지 담보는 Derive 계정의 자유 현금이에요."])

    def test_chinese_from_the_app_language_when_none_was_filed(self):
        fake = run(PUT, [EXPIRY - hours(5)], dict(priced("2300"), **SOLD, **{"/me": {"user": {"locale": "zh-CN"}}}))
        self.assertTrue(fake.notes[0].startswith("ETH note · ETH-20261030-2450-P：ETH 现价 $2,300，低于你的行权价 $2,450"),
                        fake.notes[0])
        self.assertEqual(fake.pushes, ["ETH-20261030-2450-P 约 5 小时后结算：ETH $2,300，低于行权价"])

    def test_a_finished_note_has_no_push_of_its_own(self):
        fake = run(PUT, [SETTLED_AT], settled("2600"))
        self.assertEqual(len(fake.dones), 1)
        self.assertEqual(fake.pushes, [])

    def test_an_assignment_reads_whole(self):
        fake = run(PUT, [SETTLED_AT], settled("2200"), acp=[answer(executed=True)])
        self.assertEqual(fake.dones, ["ETH note · ETH-20261030-2450-P: ETH settled at $2,200, under your $2,450. "
                                      "You agreed to buy 2.04 ETH at $2,450, which is $510.00 more than they are "
                                      "worth today · After the $55.17 premium: -$454.83 · I have bought the ETH "
                                      "for you, so you now own about 2.04 ETH · The rest of your collateral is "
                                      "free cash in your Derive account."])


if __name__ == "__main__":
    unittest.main()
