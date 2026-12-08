"""duty.py run against scripted accounts, clocks and settlements.

    python3 -m unittest discover -s tests -v

The first half is the stand-in for the `bevo` SDK the tests run duty.py against:

A scripted stand-in for the `bevo` SDK, for running duty.py offline.

`run(times, world, ...)` installs a fresh fake as `bevo`, sets PARAMS, and steps the
clock through `times`, one tick each. `World` is what the reads answer from: the main
wallet's Derive account, each Butler wallet's own with its Derive Platforms row, an index
per underlying and the settlements published so far.
A test changes the world between runs and carries `fake.state` across them.
"""

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

SITE = "https://www.derive.xyz"
MAIN = "0x9999000000000000000000000000000000000009"
SKILLS_DIR = "/skills"
DERIVE_PY = "/skills/derive-xyz/scripts/derive.py"
#: ETH-20261030 at 08:00 UTC.
EXPIRY = 1793347200


def _words():
    """duty.py's WORDS, read without running it."""
    for node in ast.parse((ROOT / "duty.py").read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "WORDS":
            return ast.literal_eval(node.value)
    raise AssertionError("duty.py has no WORDS")


WORDS = _words()
NOTES = WORDS["en"]
SEPARATOR = " · "


class BevoError(Exception):
    pass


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


def position(instrument, size, cost=None, **fields):
    """An account's row for one option held: positive `size` is bought, negative sold."""
    row = {"instrument": instrument, "size": size, "costUsd": cost}
    row.update(fields)
    return row


def put(size=-0.5, cost=20.5, strike=2450, **fields):
    return position("ETH-20261030-%d-P" % strike, size, cost, underlying="ETH", strike=strike,
                    type="P", expirySec=EXPIRY, **fields)


def call(size=0.2, cost=4.0, strike=2600, **fields):
    return position("ETH-20261030-%d-C" % strike, size, cost, underlying="ETH", strike=strike,
                    type="C", expirySec=EXPIRY, **fields)


class World:
    def __init__(self, derive=(), wallets=(), index=None, settled=None, unreadable=(), duties=None):
        #: The main wallet's positions on Derive; None for a wallet with no account.
        self.main = list(derive) if derive is not None else None
        #: [{"id", "label", "address", "positions", "row": True}]: a Butler wallet's own
        #: account; `row` False drops its Platforms row, as for a wallet never traded.
        self.wallets = [dict(w) for w in wallets]
        self.index = dict({"ETH": 2500.0} if index is None else index)
        #: (underlying, expiry) -> the settlement price.
        self.settled = dict(settled or {})
        #: Paths, "venue:derive" (the main account unread) or wallet ids ("wallet:<id>") that fail.
        self.unreadable = set(unreadable)
        #: The /duties list; None leaves it unreadable.
        self.duties = duties
        self.reads = []

    def account(self, positions):
        return {"exists": positions is not None, "positions": list(positions or [])}

    def read(self, path, params):
        self.reads.append((path, dict(params or {})))
        if path in self.unreadable:
            raise BevoError("unreadable")
        params = params or {}
        if path == "account":
            assert params.get("full") is True
            head = {"venue": "derive", "name": "Derive", "site": SITE}
            if "wallet" not in params:
                if "venue:derive" in self.unreadable:
                    return dict(head, wallet=MAIN, available=False, error="timeout")
                return dict(head, wallet=MAIN, available=True, account=self.account(self.main))
            wallet = next(w for w in self.wallets if w["address"] == params["wallet"])
            if "wallet:" + wallet["id"] in self.unreadable:
                raise BevoError("unreadable")
            return dict(head, wallet=wallet["address"], available=True, account=self.account(wallet["positions"]))
        if path == "/platform-balances":
            return {"platforms": [
                {"name": "Derive", "siteUrl": SITE, "siteHost": "www.derive.xyz", "account": w["address"].lower()}
                for w in self.wallets if w.get("row", True)
            ] + [{"name": "Derive", "siteUrl": SITE, "siteHost": "www.derive.xyz", "account": MAIN},
                 {"name": "Aster", "siteUrl": "https://www.asterdex.com", "account": "0xabc"}]}
        if path == "/wallets":
            return {"wallets": [{"walletId": w["id"], "label": w["label"], "address": w["address"],
                                 "chainType": "ethereum", "status": "active",
                                 "boundDutyId": w.get("bound")} for w in self.wallets]
                    + [{"walletId": "main", "label": "Main", "address": MAIN}]}
        if path == "/duties":
            if self.duties is None:
                raise BevoError("unreadable")
            return {"duties": self.duties}
        if path == "ticker":
            name = params["instrument"]
            value = self.index.get(name.split("-")[0])
            return {"instrument": name, "index": None if value is None else str(value)}
        if path == "settlement":
            return {"price": self.settled.get((params["underlying"], int(params["expiry"])))}
        raise BevoError("no fixture for %s" % path)


class FakeBevo:
    BevoError = BevoError

    def __init__(self, times, world, state):
        self.times = list(times)
        self.world = world
        self.state = dict(state)
        self.now = self.times[0]
        self.logs, self.notes, self.statuses, self.pushes, self.named = [], [], [], [], []

    def log(self, message):
        self.logs.append(str(message))

    def notify(self, text, quiet=False, push=None, **values):
        """A named note is rendered the way the container renders it, in English."""
        if values:
            note = NOTES[text]
            self.named.append(text)
            text, push = fill(note["text"], values), fill(note.get("push") or "", values) or None
        self.notes.append(str(text))
        self.pushes.append(push)
        return {"ok": True}

    def status(self, next, last=None, next_at=None, **values):
        self.statuses.append((next, values))

    def read(self, path, params=None):
        if path == "/me":
            return getattr(self.world, "me", None) or {}
        return self.world.read(path, params)

    def spawned(self, argv, **_kwargs):
        """`subprocess.run`: the skill's `derive.py account`, `ticker` and `settlement`, answered by
        the world under the command's name, flags as params."""
        assert argv[1] == DERIVE_PY, argv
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

    def platform_balances(self):
        return self.read("/platform-balances").get("platforms", [])

    def ticks(self):
        for at in self.times:
            self.now = at
            yield {"kind": "timer"}


def run(times, world, settings=None, state=None):
    fake = FakeBevo(times, world, state or {})
    sys.modules["bevo"] = fake
    spec = importlib.util.spec_from_file_location("duty_under_test", ROOT / "duty.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch("time.time", lambda: fake.now), mock.patch("subprocess.run", fake.spawned), \
            mock.patch.dict(os.environ, {"PARAMS": json.dumps({"DERIVE_SCRIPTS": SKILLS_DIR + "/derive-xyz/scripts", **(settings or {})})}):
        spec.loader.exec_module(module)
    return fake


DAY = 86400
EARLY = EXPIRY - 5 * DAY
EVE = EXPIRY - 20 * 3600
AFTER = EXPIRY + 30 * 60
QUARTER = 900

WALLET = {"id": "w-1", "label": "eth-put-order", "address": "0xAbC0000000000000000000000000000000000001",
          "positions": []}


def held(fake):
    return sorted(fake.state.get("held") or {})


class WhatItWatches(unittest.TestCase):
    def test_nothing_is_set_and_every_position_is_watched(self):
        fake = run([EARLY], World(derive=[put(), call()]))
        self.assertEqual(held(fake), ["main|derive|ETH-20261030-2450-P|sold", "main|derive|ETH-20261030-2600-C|bought"])
        self.assertEqual(fake.notes, [])
        self.assertEqual(fake.statuses[-1], ("watching", {"count": 2, "when": "30 Oct"}))

    def test_no_positions_is_a_quiet_idle_watch(self):
        fake = run([EARLY], World())
        self.assertEqual((fake.notes, fake.statuses[-1]), ([], ("none", {})))

    def test_the_main_wallet_is_read_once_not_again_by_its_platforms_row(self):
        world = World(derive=[put()])
        run([EARLY], world)
        self.assertEqual([p for p, _ in world.reads if p == "account"], ["account"])

    def test_scripts_follow_derive_scripts_when_given(self):
        world = World(derive=[put()])
        fake = FakeBevo([EARLY], world, {})
        sys.modules["bevo"] = fake
        seen = []
        spec = importlib.util.spec_from_file_location("duty_under_test", ROOT / "duty.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch("time.time", lambda: fake.now), \
                mock.patch("subprocess.run", lambda argv, **k: seen.append(argv[1]) or fake.spawned(
                    [argv[0], DERIVE_PY] + argv[2:], **k)), \
                mock.patch.dict(os.environ, {"PARAMS": json.dumps({"DERIVE_SCRIPTS": "/elsewhere"})}):
            spec.loader.exec_module(module)
        self.assertEqual(set(seen), {"/elsewhere/derive.py"})

    def test_a_butler_wallets_own_account_is_found_by_its_platforms_row(self):
        world = World(wallets=[dict(WALLET, positions=[put(size=0.1, cost=1.12, strike=1300)])])
        fake = run([EARLY], world)
        self.assertEqual(held(fake), ["w-1|derive|ETH-20261030-1300-P|bought"])
        self.assertIn(("account", {"full": True, "wallet": WALLET["address"]}), world.reads)

    def test_a_wallet_with_no_platforms_row_is_never_read(self):
        world = World(wallets=[dict(WALLET, positions=[put()], row=False)])
        fake = run([EARLY], world)
        self.assertEqual(held(fake), [])
        self.assertNotIn("walletId", str(world.reads))

    def test_with_no_wallet_rows_the_wallet_list_is_not_read(self):
        world = World(derive=[put()])
        run([EARLY], world)
        self.assertNotIn("/wallets", [path for path, _ in world.reads])

    def test_a_put_another_duty_delivers_is_left_alone(self):
        fake = run([EVE], World(derive=[put(), call()]), {"EXCEPT": ["eth-20261030-2450-p"]})
        self.assertEqual(held(fake), ["main|derive|ETH-20261030-2600-C|bought"])
        self.assertEqual(len(fake.notes), 1)

    def test_a_live_self_reporting_duty_wallet_is_left_to_that_duty(self):
        duty = {"id": "d-1", "enabled": True, "env": {"PARAMS": json.dumps({"REPORTS_OWN_OPTIONS": True})}}
        world = World(wallets=[dict(WALLET, positions=[put()], bound="d-1")], duties=[duty])
        fake = run([EARLY], world)
        self.assertEqual(held(fake), [])
        self.assertNotIn(("account", {"full": True, "wallet": WALLET["address"]}), world.reads)

    def test_a_disabled_self_reporting_duty_wallet_is_still_reported(self):
        duty = {"id": "d-1", "enabled": False, "env": {"PARAMS": json.dumps({"REPORTS_OWN_OPTIONS": True})}}
        world = World(wallets=[dict(WALLET, positions=[put()], bound="d-1")], duties=[duty])
        self.assertEqual(held(run([EARLY], world)), ["w-1|derive|ETH-20261030-2450-P|sold"])

    def test_a_duty_that_does_not_report_its_own_leaves_its_wallet_reported(self):
        duty = {"id": "d-1", "enabled": True, "env": {"PARAMS": "{}"}}
        world = World(wallets=[dict(WALLET, positions=[put()], bound="d-1")], duties=[duty])
        self.assertEqual(held(run([EARLY], world)), ["w-1|derive|ETH-20261030-2450-P|sold"])

    def test_an_unread_duty_list_reports_the_wallet_as_before(self):
        world = World(wallets=[dict(WALLET, positions=[put()], bound="d-1")])
        self.assertEqual(held(run([EARLY], world)), ["w-1|derive|ETH-20261030-2450-P|sold"])

    def test_a_row_that_does_not_say_what_it_is_is_skipped(self):
        fake = run([EARLY], World(derive=[position("ETH-PERP", 1.0, 10.0)]))
        self.assertEqual(held(fake), [])
        self.assertIn("not watched", fake.logs[-1])


class TheDayBefore(unittest.TestCase):
    def test_a_sold_put_above_its_strike(self):
        fake = run([EVE, EVE + QUARTER], World(derive=[put()]))
        self.assertEqual(fake.notes, ["ETH-20261030-2450-P: ETH is at $2,500, above your $2,450: if it ends there "
                                      "you keep the whole premium and your collateral is free again · It settles "
                                      "in about 20 hours."])

    def test_a_sold_put_under_its_strike(self):
        fake = run([EVE], World(derive=[put()], index={"ETH": 2400.0}))
        self.assertIn("ETH is at $2,400, under your $2,450: if it ends there you pay the difference, about "
                      "$25.00, out of your collateral", fake.notes[0])
        self.assertNotIn("note", fake.notes[0])

    def test_a_bought_call_out_of_the_money(self):
        fake = run([EVE], World(derive=[call()]))
        self.assertIn("so it is out of the money: it pays nothing unless ETH ends past $2,600", fake.notes[0])

    def test_a_bought_call_in_the_money(self):
        fake = run([EVE], World(derive=[call()], index={"ETH": 2700.0}))
        self.assertIn("so it is in the money: if it ends here it pays about $20.00 · It cost $4.00", fake.notes[0])

    def test_no_index_waits_and_tells_on_the_next_run(self):
        world = World(derive=[put()], index={})
        fake = run([EVE], world)
        self.assertEqual(fake.notes, [])
        world.index = {"ETH": 2500.0}
        fake = run([EVE + QUARTER], world, state=fake.state)
        self.assertEqual(len(fake.notes), 1)

    def test_heads_up_hours_moves_it(self):
        fake = run([EXPIRY - 40 * 3600], World(derive=[put()]), {"HEADS_UP_HOURS": 48})
        self.assertEqual(len(fake.notes), 1)


class Settlement(unittest.TestCase):
    def after(self, first, settled, world_now=None, times=(AFTER,)):
        world = first.world if world_now is None else world_now
        world.main = []  # Derive takes an expired position out of the account
        for wallet in world.wallets:
            wallet["positions"] = []
        world.settled = settled
        return run(list(times), world, state=first.state)

    def test_a_sold_put_that_expires_worthless(self):
        first = run([EARLY], World(derive=[put()]))
        fake = self.after(first, {("ETH", EXPIRY): 2500.0})
        self.assertEqual(fake.notes, ["ETH-20261030-2450-P: ETH settled at $2,500, above your $2,450. Your $1,225.00 "
                                      "of collateral is free cash in your Derive account again · You keep the "
                                      "$20.50 premium."])
        self.assertEqual(held(fake), [])
        self.assertEqual(fake.statuses[-1], ("none", {}))

    def test_a_sold_put_assigned_is_a_loss_in_cash(self):
        first = run([EARLY], World(derive=[put()]))
        fake = self.after(first, {("ETH", EXPIRY): 2350.0})
        self.assertIn("under your $2,450. You agreed to buy 0.5 ETH at $2,450, which is $50.00 more than they "
                      "are worth today · After the premium: -$29.50 · Derive settles in cash, so you hold the loss "
                      "in cash, not the ETH", fake.notes[0])

    def test_a_bought_call_that_pays(self):
        first = run([EARLY], World(derive=[call()]))
        fake = self.after(first, {("ETH", EXPIRY): 2700.0})
        self.assertIn("ETH settled at $2,700, past your $2,600: it paid $20.00 into your Derive account · "
                      "Against the $4.00 it cost: +$16.00.", fake.notes[0])

    def test_a_bought_call_that_expires_worthless(self):
        first = run([EARLY], World(derive=[call()]))
        fake = self.after(first, {("ETH", EXPIRY): 2500.0})
        self.assertIn("short of your $2,600: it expired worthless · You paid $4.00 for it.", fake.notes[0])

    def test_a_sold_call(self):
        first = run([EARLY], World(derive=[call(size=-1.0, cost=30.0)]))
        fake = self.after(first, {("ETH", EXPIRY): 2700.0})
        self.assertIn("Your 1 ETH was sold at $2,600, giving up $100.00 of further upside · You keep the $30.00 "
                      "premium.", fake.notes[0])

    def test_a_butler_wallets_position_names_its_account(self):
        world = World(wallets=[dict(WALLET, positions=[put(size=0.1, cost=1.12, strike=1300)])])
        first = run([EARLY], world)
        fake = self.after(first, {("ETH", EXPIRY): 1200.0})
        self.assertTrue(fake.notes[0].startswith("eth-put-order · ETH-20261030-1300-P: "), fake.notes[0])
        self.assertIn("it paid $10.00 into your Derive account · Against the $1.12 it cost: +$8.88.", fake.notes[0])

    def test_it_is_told_from_what_was_last_seen_even_if_the_wallet_row_is_gone(self):
        world = World(wallets=[dict(WALLET, positions=[put(size=0.1, cost=1.12, strike=1300)])])
        first = run([EARLY], world)
        world.wallets = []
        fake = self.after(first, {("ETH", EXPIRY): 1200.0})
        self.assertEqual(len(fake.notes), 1)

    def test_inside_the_grace_it_waits_quietly(self):
        first = run([EARLY], World(derive=[put()]))
        fake = self.after(first, {("ETH", EXPIRY): 2500.0}, times=[EXPIRY + 300])
        self.assertEqual(fake.notes, [])
        self.assertEqual(fake.statuses[-1], ("settling", {"count": 1}))

    def test_no_price_yet_waits_and_says_so_once_after_six_hours(self):
        first = run([EARLY], World(derive=[put()]))
        fake = self.after(first, {}, times=[AFTER, EXPIRY + 7 * 3600, EXPIRY + 8 * 3600])
        self.assertEqual(len(fake.notes), 1)
        self.assertIn("it expired 7 hours ago and Derive has not published a settlement price yet", fake.notes[0])
        self.assertEqual(held(fake), ["main|derive|ETH-20261030-2450-P|sold"])
        fake = self.after(fake, {("ETH", EXPIRY): 2500.0}, times=[EXPIRY + 9 * 3600])
        self.assertEqual(len(fake.notes), 1)
        self.assertEqual(held(fake), [])

    def test_two_positions_settle_in_one_run_each_with_its_own_note(self):
        first = run([EARLY], World(derive=[put(), call()]))
        fake = self.after(first, {("ETH", EXPIRY): 2500.0})
        self.assertEqual(len(fake.notes), 2)

    def test_the_cost_missing_from_the_account_is_left_out_not_guessed(self):
        first = run([EARLY], World(derive=[call(cost=None)]))
        fake = self.after(first, {("ETH", EXPIRY): 2500.0})
        self.assertTrue(fake.notes[0].endswith("it expired worthless"), fake.notes[0])
        self.assertEqual(fake.pushes, ["ETH-20261030-2600-C settled: expired worthless"])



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
        fake = run([EVE], World(derive=[put()]), {"LANGUAGE": "ko"})
        self.assertEqual(fake.notes, ["ETH-20261030-2450-P: ETH 가격 $2,500, 행사가 $2,450보다 높아요. 이대로 끝나면 "
                                      "프리미엄을 전부 갖고 담보도 다시 풀려요 · 약 20시간 뒤 결제돼요."])
        self.assertEqual(fake.pushes, ["ETH-20261030-2450-P 약 20시간 뒤 결제: ETH $2,500, 행사가 위"])

    def test_chinese_from_the_app_language_when_none_was_filed(self):
        world = World(derive=[put()])
        world.me = {"user": {"locale": "zh-CN"}}
        first = run([EARLY], world)
        fake = Settlement.after(self, first, {("ETH", EXPIRY): 2350.0})
        self.assertTrue(fake.notes[0].startswith("ETH-20261030-2450-P：ETH 结算价 $2,350，低于你的行权价 $2,450。"),
                        fake.notes[0])
        self.assertEqual(fake.pushes, ["ETH-20261030-2450-P 已结算：你需支付 $50.00 · 总计 -$29.50"])

    def test_the_filed_language_beats_the_app_language(self):
        world = World(derive=[put()])
        world.me = {"user": {"locale": "ko-KR"}}
        fake = run([EVE], world, {"LANGUAGE": "en"})
        self.assertTrue(fake.notes[0].startswith("ETH-20261030-2450-P: ETH is at $2,500"), fake.notes)

    def test_an_unreadable_app_language_is_english(self):
        fake = run([EVE], World(derive=[put()]))
        self.assertTrue(fake.notes[0].startswith("ETH-20261030-2450-P: ETH is at"), fake.notes)

class PushLines(unittest.TestCase):
    """What the owner reads on the lock screen: the note's own words never ride a push."""

    after = Settlement.after

    def test_the_heads_up_says_which_side_of_the_strike(self):
        above = run([EVE], World(derive=[put()]))
        self.assertEqual(above.pushes, ["ETH-20261030-2450-P settles in ~20 h: ETH $2,500, above your strike"])
        under = run([EVE], World(derive=[put()], index={"ETH": 2400.0}))
        self.assertEqual(under.pushes[0][-17:], "under your strike")
        bought = run([EVE], World(derive=[call()]))
        self.assertTrue(bought.pushes[0].endswith("out of the money"), bought.pushes)

    def test_the_outcome_says_what_it_did(self):
        for held, price, says in (
                (put(), 2350.0, "ETH-20261030-2450-P settled: you pay $50.00 · -$29.50 overall"),
                (put(), 2500.0, "ETH-20261030-2450-P settled: you kept the premium · $20.50"),
                (call(), 2700.0, "ETH-20261030-2600-C settled: paid you $20.00 · +$16.00 overall"),
                (call(), 2500.0, "ETH-20261030-2600-C settled: expired worthless · -$4.00 overall")):
            first = run([EARLY], World(derive=[held]))
            fake = self.after(first, {("ETH", EXPIRY): price})
            self.assertEqual(fake.pushes, [says])

    def test_the_alarm_says_it_is_still_watching(self):
        first = run([EARLY], World(derive=[put()]))
        fake = self.after(first, {}, times=[AFTER, EXPIRY + 7 * 3600])
        self.assertEqual(fake.pushes, ["ETH-20261030-2450-P: no settlement price yet; still watching"])


class ClosedOrUnreadable(unittest.TestCase):
    def test_a_position_gone_twice_running_is_dropped_without_a_note(self):
        world = World(derive=[put()])
        first = run([EARLY], world)
        world.main = []
        once = run([EARLY + QUARTER], world, state=first.state)
        self.assertEqual(held(once), ["main|derive|ETH-20261030-2450-P|sold"])
        twice = run([EARLY + 2 * QUARTER], world, state=once.state)
        self.assertEqual((held(twice), twice.notes), ([], []))

    def test_one_empty_read_then_back_is_still_watched(self):
        world = World(derive=[put()])
        first = run([EARLY], world)
        world.main = []
        once = run([EARLY + QUARTER], world, state=first.state)
        world.main = [put()]
        back = run([EARLY + 2 * QUARTER, EARLY + 3 * QUARTER], world, state=once.state)
        self.assertEqual(back.state["held"]["main|derive|ETH-20261030-2450-P|sold"]["gone"], 0)

    def test_an_unreadable_venue_keeps_what_it_held(self):
        world = World(derive=[put()])
        first = run([EARLY], world)
        world.unreadable = {"venue:derive"}
        fake = run([EARLY + i * QUARTER for i in range(1, 5)], world, state=first.state)
        self.assertEqual(held(fake), ["main|derive|ETH-20261030-2450-P|sold"])

    def test_an_account_never_read_is_not_no_options_held(self):
        fake = run([EARLY], World(derive=[put()], unreadable={"venue:derive"}))
        self.assertEqual(fake.statuses[-1], ("unreadable", {}))
        self.assertEqual(held(fake), [])

    def test_an_unreadable_wallet_keeps_what_it_held(self):
        world = World(wallets=[dict(WALLET, positions=[put(size=0.1, cost=1.12)])])
        first = run([EARLY], world)
        world.unreadable = {"wallet:w-1"}
        fake = run([EARLY + i * QUARTER for i in range(1, 5)], world, state=first.state)
        self.assertEqual(len(held(fake)), 1)

    def test_no_account_read_at_all_changes_nothing(self):
        world = World(derive=[put()])
        first = run([EARLY], world)
        world.unreadable = {"account"}
        fake = run([EARLY + QUARTER], world, state=first.state)
        self.assertEqual(fake.statuses[-1], ("unreadable", {}))
        self.assertEqual(len(held(fake)), 1)

    def test_a_part_close_is_watched_at_what_is_left(self):
        world = World(derive=[put()])
        first = run([EARLY], world)
        world.main = [put(size=-0.2, cost=8.2)]
        fake = run([EARLY + QUARTER], world, state=first.state)
        rec = fake.state["held"]["main|derive|ETH-20261030-2450-P|sold"]
        self.assertEqual((rec["size"], rec["usd"]), (-0.2, 8.2))

    def test_a_crash_in_one_run_does_not_end_the_watch(self):
        world = World(derive=[{"instrument": "ETH-20261030-2450-P", "size": "x"}, put()])
        fake = run([EARLY, EARLY + QUARTER], world)
        self.assertEqual(len(held(fake)), 1)


if __name__ == "__main__":
    unittest.main()
