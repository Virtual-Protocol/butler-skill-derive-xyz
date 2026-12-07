"""`scripts/make_duty.py` and the program it files: the payload it prints and what it refuses to
build, then `scripts/duty_program.py` run against a fake duty runtime: what it tells the owner,
and when.
"""

import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, SCRIPTS)
import make_duty  # noqa: E402

RULE = '''STRIKE = float(P["STRIKE"])


def trigger():
    spot = quote("minimum", "--underlying", "ETH").get("spot")
    if spot is None:
        return False, "ETH unread"
    return spot < STRIKE, "ETH at $%s" % format(spot, ",.0f")


def order():
    q = quote("quote", "--product", "cash_secured_put", "--underlying", "ETH", "--collateral", "750")
    if q.get("error") or not q.get("tradeable"):
        return None, "the quote is not tradeable"
    return ["open", "--instrument", q["instrument"], "--size", str(q["size"]), "--min-premium",
            str(q["min_premium_usd"]), "--max-collateral", str(q["collateral"]["amount"])], "sell a put"
'''


class Build(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": self.home.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.rule = os.path.join(self.home.name, "rule.py")
        self.write(RULE)

    def write(self, text):
        with open(self.rule, "w", encoding="utf-8") as f:
            f.write(text)

    def run_it(self, *args):
        base = ["--name", "Sell ETH puts below $1,500", "--spec", "sell puts if ETH drops below 1500",
                "--set-aside", "1000", "--need", "750", "--rule", self.rule]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(base + list(args))
        return code, (json.loads(out.getvalue()) if code == 0 else None), err.getvalue()

    def test_own_wallet_payload(self):
        code, answer, _ = self.run_it("--wallet", "own", "--wallet-label", "eth-puts", "--param", "STRIKE=1500")
        self.assertEqual(code, 0)
        duty = answer["duty_create"]
        self.assertEqual(duty["walletId"], "eth-puts")
        self.assertEqual(duty["fundUsdc"], 1002)
        self.assertNotIn("pocketUsdc", duty)
        self.assertNotIn("code", duty)
        self.assertEqual(duty["title"], "{NAME}")
        self.assertEqual(duty["triggers"], [{"kind": "timer", "intervalSeconds": 300, "untilDone": True}])
        self.assertEqual(duty["spendBasis"], {"perTrade": "NEED_USD", "times": "TIMES"})
        self.assertEqual(json.loads(duty["statusTemplate"]), make_duty.STATUS)
        self.assertEqual(json.loads(duty["params"]), {
            "NAME": "Sell ETH puts below $1,500",
            "ALLOCATION_USD": 1000.0, "NEED_USD": 750.0, "TIMES": 1,
            "DERIVE_PY": os.path.join(os.path.realpath(SCRIPTS), "derive.py"), "WALLET_LABEL": "eth-puts",
            "STRIKE": 1500})
        self.assertEqual(duty["codePath"], "duties/sell-eth-puts-below/duty.py")

    def test_the_saved_program_is_the_template_with_the_rule_in_it(self):
        _, answer, _ = self.run_it("--wallet", "own", "--wallet-label", "w", "--param", "STRIKE=1500")
        saved = make_duty.read(answer["saved"])
        template = make_duty.read(make_duty.PROGRAM)
        before, after = make_duty.RULE.split(template)
        self.assertTrue(saved.startswith(before))
        self.assertTrue(saved.endswith(after))
        self.assertIn('STRIKE = float(P["STRIKE"])', saved)
        self.assertNotIn("NotImplementedError", saved)
        self.assertIn("script(DERIVE_PY, *argv)", saved)
        self.assertNotIn("acp options", saved)

    def test_funding_is_the_amount_set_aside_plus_two_percent_at_most_two_dollars(self):
        for aside, need, fund in (("11", "9.79", 12), ("15", "10", 16), ("100", "80", 102), ("500", "80", 502)):
            _, answer, _ = self.run_it("--wallet", "own", "--wallet-label", "w", "--set-aside", aside,
                                       "--need", need, "--param", "STRIKE=1")
            self.assertEqual(answer["duty_create"]["fundUsdc"], fund)

    def test_it_always_trades_from_its_own_wallet(self):
        for wallet in ((), ("--wallet", "own")):
            code, answer, _ = self.run_it(*wallet, "--wallet-label", "eth-puts", "--param", "STRIKE=1500")
            self.assertEqual(code, 0)
            duty = answer["duty_create"]
            self.assertEqual((duty["walletId"], duty["fundUsdc"]), ("eth-puts", 1002))
            self.assertNotIn("pocketUsdc", duty)
            self.assertNotIn("OWN_WALLET", json.loads(duty["params"]))
            self.assertIn("one funding card for $1002", answer["say"])
        for args in (("--wallet", "main", "--wallet-label", "w"), ("--wallet", "main", "--free", "1000"),
                     ("--wallet-label", "w", "--free", "1000"), ("--wallet-label", "w", "--card-each-trade"),
                     ()):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                self.run_it(*args, "--param", "STRIKE=1500")
            self.assertEqual(stop.exception.code, 2)

    def test_a_set_time_runs_every_minute(self):
        _, answer, _ = self.run_it("--wallet-label", "w", "--every", "60", "--param", "STRIKE=1500")
        self.assertEqual(answer["duty_create"]["triggers"][0]["intervalSeconds"], 60)
        self.assertNotIn("VENUE", json.loads(answer["duty_create"]["params"]))

    def refused(self, *args):
        code, _, err = self.run_it(*args)
        self.assertEqual(code, 2)
        return err

    def test_refusals(self):
        own = ("--wallet", "own", "--wallet-label", "w")
        self.assertIn("38 characters", self.refused(*own, "--name", "x" * 39))
        self.assertIn("more than the", self.refused(*own, "--need", "1200"))
        self.assertIn("--wallet-label", self.refused("--wallet-label", " "))
        small = self.refused(*own, "--set-aside", "8", "--need", "5")
        self.assertIn("minimum deposit", small)
        self.assertIn("trade it in chat", small)
        self.assertIn("set by this script", self.refused(*own, "--param", "NEED_USD=1"))
        self.assertIn("no figures", self.refused(*own, "--slug", "eth-puts-2"))
        self.assertIn("single quotes", self.refused(*own, "--name", "ETH call at ,850"))
        self.assertIn("single quotes", self.refused(*own, "--spec", "when ETH goes above ,740, buy"))

    def test_rule_refusals(self):
        own = ("--wallet", "own", "--wallet-label", "w")
        for text, why in (
            ("def trigger():\n    return True, 'x'\n", "defines no order()"),
            ("def trigger(:\n", "not valid Python"),
            (RULE + "\ndef short(a, b, c):\n    pass\n", "redefines short"),
            ("def trigger():\n    return True, 'x'\n\ndef order():\n    return ['buy'], 'x'\n", "quote("),
            (RULE + "\nimport bevo\nbevo.notify('hi')\n", "bevo.notify"),
            (RULE.replace('"sell a put"', '"python3 x"'), "python3"),
            (RULE.replace('"--min-premium",', '"--limit",'), "without --min-premium"),
            (RULE + "\nHOUR = time.gmtime().tm_hour\n", "compare timestamps"),
            (RULE.replace('"--max-collateral"', '"--min-price"').replace('"--min-premium",', '"--min-premium", "--max-collateral",'), "--min-price"),
            (RULE.replace("return spot < STRIKE,", "return {'otm': 10} if spot < STRIKE else None,"), "trigger() answered"),
            ("def trigger():\n    return True, 'x'\n\ndef order():\n    q = quote('quote')\n    return ['buy', '--instrument', 'i'], 'x'\n", "without --max-cost"),
        ):
            self.write(text)
            self.assertIn(why, self.refused(*own, "--param", "STRIKE=1500"))
        self.write(RULE + "\nHOME = 'bevo-wallet withdraw'\n")
        self.assertIn("sends the money home itself", self.refused(*own, "--param", "STRIKE=1500"))


def later(days):
    when = datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=days)
    return when.isoformat(), int(datetime.datetime(when.year, when.month, when.day,
                                                   tzinfo=datetime.timezone.utc).timestamp())


class AutoRollPreset(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": self.home.name})
        patch.start()
        self.addCleanup(patch.stop)

    def run_it(self, *args):
        base = ["--name", "Weekly ETH puts", "--spec", "put $5,000 on auto-roll", "--preset", "auto-roll",
                "--set-aside", "5000", "--need", "150", "--times", "14"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(base + list(args))
        return code, (json.loads(out.getvalue()) if code == 0 else None), err.getvalue()

    def test_its_payload_trades_from_its_own_wallet_and_sends_everything_home(self):
        day, epoch = later(90)
        code, answer, err = self.run_it("--wallet", "own", "--wallet-label", "weekly-eth-puts",
                                        "--end-at", day, "--max-loss", "500", "--param", "UNDERLYING=ETH")
        self.assertEqual(code, 0, err)
        duty = answer["duty_create"]
        self.assertEqual(duty["fundUsdc"], 5002)
        self.assertEqual(duty["walletId"], "weekly-eth-puts")
        params = json.loads(duty["params"])
        self.assertEqual({k: params[k] for k in ("UNDERLYING", "END_AT", "MAX_LOSS_USD",
                                                 "WITHDRAW_ON_FINISH", "WALLET_LABEL", "TIMES")},
                         {"UNDERLYING": "ETH", "END_AT": epoch, "MAX_LOSS_USD": 500.0,
                          "WITHDRAW_ON_FINISH": True, "WALLET_LABEL": "weekly-eth-puts", "TIMES": 14})
        saved = make_duty.read(answer["saved"])
        self.assertIn("def put_line(name):", saved)
        self.assertIn('"--otm-pct", "%g" % BELOW, "--max-delta", "%g" % ODDS', saved)
        self.assertEqual(json.loads(duty["statusTemplate"]), make_duty.STATUS)

    def test_refusals(self):
        own = ("--wallet", "own", "--wallet-label", "w")
        day, _ = later(90)
        limits = ("--end-at", day, "--max-loss", "500")
        for args, why in (
            (own + ("--param", "UNDERLYING=ETH"), "needs --end-at and --max-loss"),
            (own + ("--param", "UNDERLYING=ETH", "--end-at", day), "needs --end-at and --max-loss"),
            (own + limits, "UNDERLYING"),
            (own + ("--param", "UNDERLYING=ETH", "--end-at", day, "--max-loss", "6000"), "--max-loss"),
            (own + ("--param", "UNDERLYING=ETH", "--end-at", "2020-01-01", "--max-loss", "500"), "already passed"),
            (own + ("--param", "UNDERLYING=ETH", "--end-at", "23 Feb", "--max-loss", "500"), "YYYY-MM-DD"),
            (own + limits + ("--param", "UNDERLYING=ETH", "--every", "60"), "runs every 300 seconds"),
        ):
            code, _, err = self.run_it(*args)
            self.assertEqual((code, why in err), (2, True), (args, err))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_it(*own, *limits, "--param", "UNDERLYING=ETH", "--rule", "x.py")

    def test_its_trades_run_to_the_end_date_when_times_is_left_out(self):
        day, _ = later(90)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(["--name", "Weekly ETH puts", "--spec", "x", "--preset", "auto-roll",
                                   "--wallet", "own", "--wallet-label", "w", "--set-aside", "5000",
                                   "--need", "150", "--end-at", day, "--max-loss", "500",
                                   "--param", "UNDERLYING=ETH"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(json.loads(json.loads(out.getvalue())["duty_create"]["params"])["TIMES"], 14)

    def test_a_custom_rule_carries_its_loss_limit_and_its_way_home(self):
        rule = os.path.join(self.home.name, "rule.py")
        with open(rule, "w", encoding="utf-8") as f:
            f.write(RULE)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(["--name", "ETH puts", "--spec", "x", "--set-aside", "1000", "--need", "750",
                                   "--rule", rule, "--wallet-label", "w", "--max-loss", "200",
                                   "--withdraw-on-finish", "--param", "STRIKE=1500"])
        self.assertEqual(code, 0, err.getvalue())
        params = json.loads(json.loads(out.getvalue())["duty_create"]["params"])
        self.assertEqual((params["MAX_LOSS_USD"], params["WITHDRAW_ON_FINISH"]), (200.0, True))


class AutoRollStrike(unittest.TestCase):
    """quote.py's --otm-pct with --max-delta: the strike nearest spot at least that far out of
    the money, with a small enough delta and a bid."""

    def chain(self, rows):
        insts = [{"instrument_name": "ETH-20261204-%d-P" % k, "option_details": {"strike": k}}
                 for k, _, _ in rows]
        tickers = {"ETH-20261204-%d-P" % k: {"b": b, "option_pricing": {"d": -d}} for k, d, b in rows}
        return insts, tickers

    def test_the_strike_it_picks(self):
        import quote
        insts, tickers = self.chain([(1400, 0.07, 2.0), (1450, 0.10, 0), (1500, 0.137, 15.0),
                                     (1550, 0.18, 21.0), (1600, 0.24, 31.0)])
        pick = quote.strike_for(insts, tickers, "P", 1731.0, 8.0, None, None, 0.15)
        self.assertEqual(pick["option_details"]["strike"], 1500)  # 1550: delta too big; 1600: too near
        pick = quote.strike_for(insts, tickers, "P", 1731.0, 8.0, None, None, 0.12)
        self.assertEqual(pick["option_details"]["strike"], 1400)  # 1450 has no bid
        with self.assertRaises(quote.VenueError):
            quote.strike_for(insts, tickers, "P", 1731.0, 30.0, None, None, 0.15)

    def test_an_unread_delta_is_skipped_never_read_as_zero(self):
        import quote
        insts, tickers = self.chain([(1500, 0.137, 15.0), (1550, 0.18, 21.0), (1580, 0.2, 25.0)])
        for unread in ("NaN", "", None):
            tickers["ETH-20261204-1580-P"]["option_pricing"]["d"] = unread
            pick = quote.strike_for(insts, tickers, "P", 1731.0, 8.0, None, None, 0.15)
            self.assertEqual(pick["option_details"]["strike"], 1500, unread)
        del tickers["ETH-20261204-1580-P"]["option_pricing"]
        self.assertEqual(quote.strike_for(insts, tickers, "P", 1731.0, 8.0, None, None, 0.15)
                         ["option_details"]["strike"], 1500)


PROGRAM_RULE = '''
def trigger():
    return WORLD["met"](WORLD), "ETH at $%d" % WORLD["px"]


def order():
    if WORLD.get("noquote", 0) > 0:
        WORLD["noquote"] -= 1
        return None, "the quote failed (venue unreachable)"
    quote  # the helper is there for a real rule
    return ["open", "--instrument", "ETH-P", "--size", "0.5", "--min-premium", "40",
            "--max-collateral", "750"], "sell a 0.5 ETH $1,500 put"
'''
#: Its own wallet, bound to it.
OWN_ADDRESS = "0x00000000000000000000000000000000000000e7"
#: The venue's deposit address for its own wallet, as derive.py deposit --plan answers it.
DEPOSIT_TO = "0x00000000000000000000000000000000000000d1"
SETTINGS = {"NAME": "ETH puts", "ALLOCATION_USD": 1000,
            "NEED_USD": 750, "TIMES": 1, "DERIVE_PY": "/x/derive.py"}
TICK = 300


class Done(Exception):
    pass


def run(world, ticks, rule=None, keep=False, **settings):
    """Runs the program for `ticks` runs five minutes apart; returns (notes, statuses, commands).
    keep=True carries on from the state of an earlier run, as a restarted duty does."""
    notes, statuses, commands = [], [], []
    world.setdefault("fates", [])
    world.setdefault("ledger", {})
    world.setdefault("cmd_ticks", [])
    world.setdefault("refuse", [])
    world.setdefault("positions", [])
    world.setdefault("seen", [])
    world.setdefault("quotes", [])
    bevo = types.ModuleType("bevo")
    bevo.BevoError = Exception
    bevo.SERVICE_ID = "svc"
    bevo.state = world["state"] = world["state"] if keep else dict(world.get("state0", {}))
    bevo.key = lambda *parts: ":".join(str(p) for p in parts)
    bevo.read = lambda path, q=None: {"wallets": [
        {"label": "other", "chainType": "ethereum", "status": "active", "address": "0x" + "1" * 40,
         "boundDutyId": None},
        {"label": "eth-puts", "chainType": "ethereum", "status": "active", "address": OWN_ADDRESS,
         "boundDutyId": "svc"}]}
    bevo.balance = lambda: types.SimpleNamespace(cash_usd=world["cash"])
    bevo.notify = lambda text, quiet=False, push=None: notes.append(text)
    bevo.log = lambda text: None

    def status(state, **values):
        statuses.append(state)
        world["seen"].append(values.get("seen"))
    bevo.status = status

    def done(text):
        notes.append(text)
        notes.append("DONE")
        raise Done()

    def ticker():
        for i in range(world.get("tick", -1) + 1 if keep else 0, (world.get("tick", -1) + 1 if keep else 0) + ticks):
            world["tick"] = i
            landing = world.get("landing")
            if landing and i >= landing[0]:
                world["free"], world["landing"] = (world["free"] or 0) + landing[1], None
            arriving = world.get("arriving")
            if arriving and i >= arriving[0]:
                world["cash"], world["arriving"] = world["cash"] + arriving[1], None
            world.update(world.get("script", {}).get(i, {}))
            yield i

    bevo.done, bevo.ticks = done, ticker

    def usdc():
        """Its wallet's USDC by chain: world["usdc"] when a test splits it, else all on Ethereum."""
        return world["usdc"] if "usdc" in world else {1: world["cash"]}

    def send_home(chain, amount):
        held = usdc()
        held[chain] = round(held[chain] - amount, 6)
        world["cash"] = sum(held.values()) if "usdc" in world else held[1]
        world.setdefault("sent", []).append((chain, amount))

    def account_py(args):
        """derive.py account: its account, as the venue answers it."""
        world.setdefault("reads", []).append(args)
        if world.get("login_needed"):
            return {"venue": "derive", "action": "setup"}
        return {"venue": "derive", "available": True, "account": {
            "exists": world["free"] is not None, "freeForNewPutsUsd": world["free"] or 0,
            "lockedForPutsUsd": world.get("locked", 0), "positions": list(world["positions"])}}

    def trading(argv):
        """derive.py's orders, always as its own wallet: run 1 of a key files its approval
        card, the next trades (its card is signed at once) with the next of world["fates"]: "executed", "dropped" (nothing took it at the bound),
        "unknown", "unread" (a read failed; nothing done) or "refused:<why>". A key that ran
        answers the same again; no fate left, it waits."""
        script, args = os.path.basename(argv[1]), list(argv[2:])
        assert args[args.index("--wallet") + 1] == OWN_ADDRESS
        del args[args.index("--wallet"):args.index("--wallet") + 2]
        args.remove("--auto-execute")
        if args == ["setup"]:
            world.setdefault("logins", []).append(True)
            world["login_needed"] = False
            return types.SimpleNamespace(stdout=json.dumps({"ready": True}), stderr="", returncode=0)
        key = args[args.index("--idempotency-key") + 1]
        waiting = types.SimpleNamespace(stdout=json.dumps({"waiting_for": "approval", "card_line": "Approve it."}),
                                        stderr="", returncode=0)
        if key not in world["ledger"]:
            if key not in world.setdefault("cards", []):
                world["cards"].append(key)
                return waiting
            if key not in world.setdefault("tried", []):
                world["tried"].append(key)
                commands.append(" ".join([script] + args))
                world["cmd_ticks"].append(world["tick"])
            if not world["fates"]:
                return waiting
            fate = world["fates"].pop(0)
            if args[0] == "withdraw" and fate == "executed":
                amount = float(args[args.index("--amount") + 1])
                world.setdefault("withdrawn", []).append(amount)
                world["free"] -= amount
                world["arriving"] = (world["tick"] + 2, amount * 0.99)
            elif fate == "executed":
                world["free"] -= settings.get("NEED_USD", SETTINGS["NEED_USD"])
            if fate == "unread":
                return types.SimpleNamespace(stdout="", stderr="error: Derive did not answer", returncode=1)
            world["ledger"][key] = fate
        fate = world["ledger"][key]
        if fate == "executed":
            return types.SimpleNamespace(stdout=json.dumps({"venue": script[:-3], "filled_size": 0.5}),
                                         stderr="", returncode=0)
        if fate == "unknown":
            return types.SimpleNamespace(stdout="", stderr="anomaly: its outcome is unknown", returncode=3)
        why = fate.split(":", 1)[1] if fate.startswith("refused:") else \
            "nobody took it inside the approved bound. Nothing was sold."
        return types.SimpleNamespace(stdout="", stderr="refused: " + why, returncode=2)

    def fake_run(argv, **kwargs):
        sub = argv[2] if argv[0] == sys.executable and len(argv) > 2 else None
        if sub == "deposit":  # where its deposit lands
            assert "--plan" in argv
            world.setdefault("plans", []).append(argv[2:])
            if world.get("plan_error"):
                return types.SimpleNamespace(stdout="", stderr="refused: " + world["plan_error"], returncode=2)
            amount = argv[argv.index("--amount") + 1]
            plan = {"amount_in": amount, "chain_out": 1, "recipient": DEPOSIT_TO, "slippage": "0.5"}
            return types.SimpleNamespace(stdout=json.dumps({"filed": False, "plan": plan}), stderr="", returncode=0)
        if sub == "account":
            return types.SimpleNamespace(stdout=json.dumps(account_py(argv[3:])), stderr="", returncode=0)
        if sub in ("setup", "open", "buy", "close", "cancel", "withdraw"):
            return trading(argv)
        if argv[0] == sys.executable:  # quote(): the helper
            world["quotes"].append(" ".join(argv[2:]))
            return types.SimpleNamespace(stdout=json.dumps(world["quote"]), stderr="", returncode=0)
        if argv[:2] == ["bevo-wallet", "list"]:  # a read: not one of the commands it files
            assert kwargs["env"]["BUTLER_OUTPUT"] == "json"
            rows = [{"chainId": c, "symbol": "USDC", "amount": "%.6f" % v} for c, v in usdc().items()]
            rows.append({"chainId": 1, "symbol": "ETH", "amount": "0.01"})
            answer = {"wallets": [{"label": "other", "balances": []},
                                  {"label": "eth-puts", "status": "active",
                                   "balances": None if world.get("wallet_unread") else rows}]}
            return types.SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=0)
        commands.append(" ".join(argv))
        world["cmd_ticks"].append(world["tick"])
        if argv[0] == "bevo-wallet":
            assert kwargs["env"]["BUTLER_OUTPUT"] == "json"
            chain, amount = int(argv[argv.index("--chain-id") + 1]), float(argv[argv.index("--amount") + 1])
            if world.get("home_fails", 0) > 0:
                world["home_fails"] -= 1
                if world.get("sent_anyway"):  # it went through, but answered with an error
                    send_home(chain, amount)
                answer = {"status": "unknown_outcome", "ok": False, "error": "unreachable"}
                return types.SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=1)
            if world.get("home_card"):
                answer = {"status": "manual_signing_required", "ok": True, "asked": True}
                return types.SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=0)
            send_home(chain, amount)
            answer = {"status": "executed", "ok": True, "asked": False, "executed": True}
            return types.SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=0)
        assert argv[:2] == ["acp", "trade"], argv  # its deposit, to the venue's address for its wallet
        amount = float(argv[argv.index("--amount-in") + 1])
        world["cash"] -= amount
        world["landing"] = (world["tick"] + 2, amount * 0.99)
        return types.SimpleNamespace(stdout="{}", stderr="", returncode=0)

    program = make_duty.read(make_duty.PROGRAM)
    code = make_duty.RULE.sub(lambda _: rule or PROGRAM_RULE, program)
    env = {"PARAMS": json.dumps({**SETTINGS, **settings})}
    with mock.patch.dict(sys.modules, {"bevo": bevo}), mock.patch.dict(os.environ, env), \
            mock.patch.object(subprocess, "run", fake_run), mock.patch.object(time, "sleep", lambda _s: None), \
            mock.patch.object(time, "time", lambda: world.get("t0", 1e9) + world.get("tick", 0) * TICK):
        try:
            exec(compile(code, "duty.py", "exec"), {"WORLD": world, "__name__": "duty"})
        except Done:
            pass
    return notes, statuses, commands


def count(notes, words):
    return sum(1 for n in notes if words in n)


class OwnWallet(unittest.TestCase):
    def test_deposits_then_ready_then_trades_once(self):
        world = {"free": None, "cash": 0, "px": 1800, "fates": ["executed"],
                 "met": lambda w: w["px"] < 1500, "script": {1: {"cash": 1020}, 6: {"px": 1480}}}
        notes, statuses, commands = run(world, 12)
        self.assertEqual(kinds(commands), ["deposit", "open"])
        self.assertEqual(commands[0], "acp trade --token-in usdc --chain-in 8453 --amount-in 1019 --token-out usdc "
                         "--chain-out 1 --recipient %s --slippage 0.5 --idempotency-key deposit:svc:0 --json" % DEPOSIT_TO)
        self.assertEqual(world["plans"][0], ["deposit", "--amount", "1019", "--idempotency-key",
                                             "deposit:svc:0", "--plan", "--wallet", OWN_ADDRESS, "--auto-execute"])
        self.assertTrue(commands[1].endswith("--idempotency-key trade:svc:0:0"))
        self.assertEqual(world["plans"][0][-3:], ["--wallet", OWN_ADDRESS, "--auto-execute"])
        order = [next(i for i, n in enumerate(notes) if w in n) for w in ("ready on Derive", "Placing", "done,")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(notes[-1], "DONE")
        self.assertIn("setting_up", statuses)

    def test_a_fill_is_timed_for_the_rule_and_a_miss_is_not(self):
        missed = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["dropped"] * 3}
        run(missed, 3)
        self.assertNotIn("traded_at", missed["state"])
        filled = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"]}
        run(filled, 3)
        self.assertGreater(filled["state"]["traded_at"], 0)


    def test_never_deposits_in_the_run_that_trades(self):
        world = {"free": None, "cash": 1020, "px": 1480, "fates": ["executed"], "met": lambda w: True}
        _, _, commands = run(world, 8)
        self.assertEqual(kinds(commands), ["deposit", "open"])

    def test_short_is_said_once_and_asks_at_least_the_minimum_deposit(self):
        # $11 deposits only from $11.50: it keeps $0.50 so gathering its cash is never cut short.
        world = {"free": None, "cash": 11.5, "px": 1480, "fates": ["executed", "executed"],
                 "met": lambda w: w["tick"] in (4, 9, 12, 16), "script": {7: {"cash": 11.2}, 11: {"cash": 15}}}
        notes, _, commands = run(world, 20, ALLOCATION_USD=11, NEED_USD=9.79, TIMES=2)
        self.assertEqual(count(notes, "Top it up by $12 and it carries on"), 1)
        self.assertEqual(count(notes, "so nothing traded. Top it up"), 1)
        self.assertEqual([c.split()[7] for c in commands if c.startswith("acp trade ")], ["11", "14"])
        self.assertEqual(count(notes, "done,"), 2)

    def test_its_trading_key_is_set_up_hands_free_when_its_account_first_needs_one(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "fates": ["executed"], "met": lambda w: True,
                 "login_needed": True, "state0": FUNDED}
        notes, _, commands = run(world, 2)
        self.assertEqual(world["logins"], [True])
        self.assertEqual(count(notes, "done,"), 1)

    def test_a_wallet_never_funded_is_said_once_after_thirty_minutes(self):
        world = {"free": None, "cash": 0, "px": 1480, "fates": ["executed"],
                 "met": lambda w: w["tick"] >= 16, "script": {12: {"cash": 1020}}}
        notes, statuses, _ = run(world, 20)
        self.assertEqual(count(notes, "its wallet is still empty"), 1)
        self.assertIn("unfunded", statuses)
        self.assertEqual(notes[-1], "DONE")
        self.assertLess(statuses.index("setting_up"), statuses.index("unfunded"))


class Orders(unittest.TestCase):
    def test_warns_once_when_short_and_its_wallet_is_empty(self):
        world = {"free": 300, "cash": 0, "px": 1800, "met": lambda w: w["tick"] == 3, "state0": FUNDED}
        notes, statuses, commands = run(world, 5)
        self.assertEqual(commands, [])
        self.assertEqual(count(notes, "Top it up by $450"), 1)
        self.assertEqual(count(notes, "so nothing traded"), 1)
        self.assertEqual(statuses[-1], "short")

    def test_a_card_still_waiting_is_never_counted_as_done(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": []}
        notes, statuses, _ = run(world, 4)
        self.assertEqual(world["cards"], ["trade:svc:0:0"])
        self.assertEqual(count(notes, "Placing"), 1)
        self.assertEqual(statuses[-3:], ["placed"] * 3)
        self.assertEqual(count(notes, "done,"), 0)
        self.assertNotIn("DONE", notes)

    def test_an_order_refused_outright_is_never_counted(self):
        no = "refused:--instrument must be a Derive option name like ETH-20261030-2300-P"
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True,
                 "fates": [no] * 3 + ["executed"]}
        notes, _, commands = run(world, 20)
        self.assertEqual(count(notes, "was refused (--instrument must be a Derive option name"), 1)
        self.assertEqual(count(notes, "may have gone through"), 0)
        self.assertEqual(len(commands), 4)
        self.assertEqual(count(notes, "done,"), 1)

    def test_a_read_that_failed_runs_the_same_key_again(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["unread", "executed"]}
        notes, _, commands = run(world, 4)
        self.assertEqual(commands, ["derive.py open --instrument ETH-P --size 0.5 --min-premium 40 "
                                    "--max-collateral 750 --idempotency-key trade:svc:0:0"])
        self.assertEqual(count(notes, "done,"), 1)

    def test_a_key_that_already_ran_answers_what_it_did(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": [],
                 "ledger": {"trade:svc:0:0": "executed"}}
        notes, _, commands = run(world, 2)
        self.assertEqual(commands, [])
        self.assertEqual(count(notes, "done,"), 1)

    def test_a_missed_order_is_said_once_and_retried_under_new_keys(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True,
                 "fates": ["dropped"] * 5 + ["executed"]}
        notes, _, commands = run(world, 14)
        self.assertEqual(count(notes, "did not fill at its bound"), 1)
        self.assertEqual([c.rsplit(":", 1)[1] for c in commands], ["0", "1", "2", "3", "4", "5"])
        self.assertEqual(count(notes, "done,"), 1)

    def test_a_failing_quote_is_said_once_on_the_third_failure(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True,
                 "fates": ["executed"], "noquote": 5}
        notes, statuses, _ = run(world, 10)
        self.assertEqual(count(notes, "the quote failed"), 1)
        self.assertIn("retrying", statuses)
        self.assertEqual(notes[-1], "DONE")

    def test_an_unclear_order_is_counted_and_never_sent_again(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["unknown"]}
        notes, _, commands = run(world, 4)
        self.assertEqual(len(commands), 1)
        self.assertEqual(count(notes, "may have gone through"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_every_status_it_writes_has_its_line(self):
        program = make_duty.read(make_duty.PROGRAM)
        import re
        self.assertEqual(set(re.findall(r'bevo\.status\("(\w+)"', program)), set(make_duty.STATUS))


PUT = {"instrument": "ETH-20261204-1500-P", "size": -3.33}
HOME = {"WITHDRAW_ON_FINISH": True, "WALLET_LABEL": "eth-puts", "TIMES": 5}
FUNDED = {"deposits": 1, "deposit_at": 0, "free_before": 0}  # its own wallet, deposited long ago
CHECK = "Checking its balance after a settlement"
def send(amount, n, chain=1):
    return ("bevo-wallet withdraw --wallet eth-puts --amount %s --token usdc --chain-id %d "
            "--idempotency-key home:svc:%d:%d" % (amount, chain, n, chain))


def kinds(commands):
    """What each command was: a deposit is its `acp trade` to the venue's address."""
    return ["bevo-wallet" if c.startswith("bevo-wallet") else "deposit" if c.startswith("acp trade ")
            else c.split()[1] for c in commands]


def amounts(world):
    return world.get("withdrawn", [])


class Finishing(unittest.TestCase):
    def test_an_end_date_stops_new_trades_then_sends_everything_home(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: w["tick"] == 0,
                 "fates": ["executed", "executed"]}
        notes, statuses, commands = run(world, 8, END_AT=1e9 + 3 * TICK, **HOME)
        self.assertEqual(kinds(commands), ["open", "withdraw", "bevo-wallet"])
        self.assertIn("withdraw --amount 249.99 --idempotency-key withdraw:svc:0", commands[1])
        self.assertEqual(commands[2], send("247.49", 0))
        self.assertEqual(count(notes, "it reached its end date, so it makes no new trades"), 1)
        self.assertIn("$247.49 went back to your main wallet. 1 trade(s) made.", notes[-2])
        self.assertEqual(notes[-1], "DONE")
        self.assertIn("home", statuses)

    def test_what_it_holds_settles_before_the_money_moves(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "positions": [PUT], "locked": 700, "script": {4: {"positions": [], "locked": 0}}}
        notes, statuses, commands = run(world, 9, STOP=True, **HOME)
        self.assertEqual(statuses[:4], ["finishing"] * 4)
        self.assertEqual(kinds(commands), ["withdraw", "bevo-wallet"])
        self.assertEqual(world["cmd_ticks"][0], 4)
        self.assertEqual(count(notes, "you stopped it, so it makes no new trades"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_collateral_still_locked_keeps_it_waiting(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "locked": 700, "script": {3: {"locked": 0, "free": 1000}}}
        _, statuses, commands = run(world, 7, STOP=True, **HOME)
        self.assertEqual(statuses[:3], ["finishing"] * 3)
        self.assertEqual(amounts(world), [999.99])

    def test_a_last_trade_that_has_not_shown_yet_is_waited_for(self):
        # Review 1: the put shows two runs after its fill; the wind-down must not finish before it settles.
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: w["tick"] == 0,
                 "fates": ["executed", "executed"],
                 "script": {2: {"positions": [PUT], "free": 250, "locked": 750},
                            6: {"positions": [], "free": 1010, "locked": 0}}}
        notes, statuses, commands = run(world, 10, **{**HOME, "TIMES": 1})
        self.assertEqual(kinds(commands), ["open", "withdraw", "bevo-wallet"])
        self.assertEqual(world["cmd_ticks"][1], 6)
        self.assertEqual(amounts(world), [1009.99])
        self.assertGreaterEqual(statuses.count("finishing"), 4)  # landing, then held, then settled
        self.assertIn("all 1 trade(s) made.", notes[-2])

    def test_a_deposit_still_landing_is_waited_for(self):
        # Review 2: the end date comes one run after the deposit; nothing may be left on the venue.
        world = {"free": None, "cash": 1020, "px": 1480, "met": lambda w: False, "fates": ["executed"]}
        notes, statuses, commands = run(world, 8, END_AT=1e9 + 1 * TICK, **HOME)
        self.assertEqual(kinds(commands), ["deposit", "withdraw", "bevo-wallet"])
        self.assertEqual(amounts(world), [1008.8])
        self.assertIn("finishing", statuses)
        self.assertEqual(notes[-1], "DONE")

    def test_settled_cash_that_lands_after_the_withdrawal_goes_too(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False,
                 "fates": ["executed", "executed"], "script": {2: {"free": 4000.0}}}
        notes, _, commands = run(world, 10, STOP=True, **HOME)
        self.assertEqual(amounts(world), [299.99, 3999.99])  # no haircut after a success
        self.assertEqual(kinds(commands), ["withdraw", "withdraw", "bevo-wallet"])
        self.assertEqual(notes[-1], "DONE")

    def test_the_loss_limit_counts_only_with_nothing_open_and_after_six_hours(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: w["tick"] == 0,
                 "fates": ["executed", "executed"], "state0": FUNDED,
                 "script": {1: {"positions": [PUT], "free": 50, "locked": 900},
                            3: {"positions": [], "free": 700, "locked": 0}}}
        notes, statuses, commands = run(world, 80, ALLOCATION_USD=1000, NEED_USD=100,
                                        MAX_LOSS_USD=200, **HOME)
        self.assertNotIn(CHECK, world["seen"][:2])  # $50 free while the put is open: not a loss
        self.assertEqual(world["seen"].count(CHECK), 72)  # six hours of five-minute runs
        self.assertEqual(count(notes, "Top it up"), 0)
        self.assertEqual(kinds(commands), ["open", "withdraw", "bevo-wallet"])
        self.assertEqual(amounts(world), [699.99])
        self.assertEqual(count(notes, "its losses reached $200, so it makes no new trades"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_a_shortfall_from_late_settled_cash_is_not_a_loss(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: w["tick"] in (0, 4, 8),
                 "fates": ["executed", "executed"], "state0": FUNDED,
                 "script": {1: {"positions": [PUT], "free": 50, "locked": 900},
                            3: {"positions": [], "free": 50, "locked": 0},
                            6: {"free": 950}}}
        notes, statuses, commands = run(world, 10, ALLOCATION_USD=1000, NEED_USD=100,
                                        MAX_LOSS_USD=200, **HOME)
        self.assertIn(CHECK, world["seen"])
        self.assertEqual(world["cmd_ticks"], [0, 8])  # nothing traded while checking (tick 4)
        self.assertEqual(count(notes, "losses reached"), 0)

    def test_a_loss_counts_from_what_it_deposited(self):
        # $1,019 deposited for $1,000 set aside: back to $1,000 is a $19 loss, past a $15 limit.
        world = {"free": None, "cash": 1020, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "script": {6: {"free": 1000.0}}}
        notes, statuses, commands = run(world, 90, ALLOCATION_USD=1000, NEED_USD=100,
                                        MAX_LOSS_USD=15, **HOME)
        self.assertEqual(world["state"]["deposited"], 1019)
        self.assertEqual(count(notes, "its losses reached $15, so it makes no new trades"), 1)
        self.assertEqual(kinds(commands), ["deposit", "withdraw", "bevo-wallet"])

    def test_stop_false_does_not_stop_it(self):
        # Review 7.
        for no in ("false", "0", False):
            world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: w["tick"] == 1, "fates": ["executed"]}
            notes, statuses, commands = run(world, 3, STOP=no, **{**HOME, "TIMES": 2})
            self.assertEqual(kinds(commands), ["open"], no)
            self.assertEqual(count(notes, "you stopped it"), 0)

    def test_its_last_trade_hands_over_to_the_wind_down(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True,
                 "fates": ["executed", "executed"]}
        notes, _, commands = run(world, 10, **{**HOME, "TIMES": 1})
        self.assertEqual(kinds(commands), ["open", "withdraw", "bevo-wallet"])
        self.assertIn("all 1 trade(s) made.", notes[-2])

    def test_without_the_wind_down_an_end_date_stops_at_once(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: False}
        notes, _, commands = run(world, 5, END_AT=1e9 + 2 * TICK)
        self.assertEqual(commands, [])
        self.assertEqual(notes[-2:], ["ETH puts: it reached its end date.", "DONE"])

    def test_a_refused_withdrawal_is_said_once_and_tried_again(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False,
                 "fates": ["refused:a deposit is still landing", "executed"]}
        notes, _, commands = run(world, 10, STOP=True, **HOME)
        self.assertEqual([c.rsplit(" ", 1)[1] for c in commands if c.startswith("derive.py withdraw")],
                         ["withdraw:svc:0", "withdraw:svc:1"])
        self.assertEqual([c.split()[3] for c in commands if c.startswith("derive.py withdraw")],
                         ["299.99", "299.99"])
        self.assertEqual(count(notes, "was refused (a deposit is still landing)"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_only_more_than_is_free_asks_for_less(self):
        # Review 8: the haircut is for the server's own "only $N is free", nothing else.
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False,
                 "fates": ["refused:only $299.98 is free; the rest backs open notes until they settle", "executed"]}
        notes, _, commands = run(world, 10, STOP=True, **HOME)
        self.assertEqual([c.split()[3] for c in commands if c.startswith("derive.py withdraw")],
                         ["299.99", "298.49"])
        self.assertEqual(notes[-1], "DONE")

    def test_an_unclear_withdrawal_is_tried_again_after_an_hour(self):
        # Review 3: unclear, and the money still on the venue: never stuck, never sent twice at once.
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False,
                 "fates": ["unknown", "executed"]}  # never ran, but its answer was unclear
        notes, _, commands = run(world, 20, STOP=True, **HOME)
        self.assertEqual([c.rsplit(" ", 1)[1] for c in commands if c.startswith("derive.py withdraw")],
                         ["withdraw:svc:0", "withdraw:svc:1"])
        self.assertGreaterEqual(world["cmd_ticks"][1] - world["cmd_ticks"][0], 12)
        self.assertEqual(count(notes, "is unclear"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_cash_already_in_its_wallet_does_not_count_as_arrived(self):
        # Review 4: $50 sat in its wallet; it waits for the withdrawal itself before sending.
        world = {"free": 300, "cash": 50, "px": 1480, "met": lambda w: False, "fates": ["executed"]}
        notes, _, commands = run(world, 8, STOP=True, **HOME)
        self.assertEqual(world["cmd_ticks"][1], 2)  # sent once the withdrawal landed, not at once
        self.assertIn("$346.99 went back to your main wallet", notes[-2])

    def test_a_send_that_went_through_with_an_error_is_not_resent(self):
        # Review 5.
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "home_fails": 1, "sent_anyway": True}
        notes, _, commands = run(world, 14, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")], [send("296.99", 0)])
        self.assertEqual(count(notes, "did not go through"), 0)
        self.assertEqual(notes[-1], "DONE")

    def test_sending_home_is_tried_again_and_said_once(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "home_fails": 1}
        notes, _, commands = run(world, 14, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")],
                         [send("296.99", 0), send("296.99", 1)])
        self.assertEqual(count(notes, "did not go through"), 1)
        self.assertEqual(notes[-1], "DONE")

    def test_a_restart_mid_wind_down_carries_on_where_it_was(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"]}
        run(world, 2, STOP=True, **HOME)  # withdrawal filed, then the duty restarts
        notes, _, commands = run(world, 6, keep=True, STOP=True, **HOME)
        self.assertEqual(amounts(world), [299.99])  # never filed twice
        self.assertEqual(kinds(commands), ["bevo-wallet"])
        self.assertEqual(count(notes, "so it makes no new trades"), 0)  # said before the restart
        self.assertEqual(notes[-1], "DONE")

    def test_each_chain_is_sent_home_with_the_amount_read_from_the_wallet(self):
        # Its Base change from the deposit and the Ethereum withdrawal, each its own send; dust stays.
        world = {"free": 300, "cash": 40.0, "usdc": {8453: 40.0, 1: 0.0, 42161: 0.4},
                 "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "script": {2: {"usdc": {8453: 40.0, 1: 296.991234, 42161: 0.4}, "cash": 336.991234}}}
        notes, _, commands = run(world, 8, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")],
                         [send("296.99", 0), send("40.00", 0, 8453)])
        self.assertEqual(world["sent"], [(1, 296.99), (8453, 40.0)])
        self.assertIn("$336.99 went back to your main wallet", notes[-2])
        self.assertEqual(notes[-1], "DONE")

    def test_a_card_instead_of_a_send_is_left_for_the_owner(self):
        # Finishing withdraws a card still waiting, so it finishes only once the wallet is empty.
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "home_card": True, "script": {9: {"cash": 0.5}}}
        notes, statuses, commands = run(world, 12, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")], [send("296.99", 0)])
        self.assertEqual(count(notes, "Approve the card to send it"), 1)
        self.assertEqual(count(notes, "did not go through"), 0)
        self.assertIn("$296.99 went back to your main wallet", notes[-2])
        self.assertEqual(notes[-1], "DONE")

    def test_an_unread_wallet_sends_nothing(self):
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "wallet_unread": True}
        notes, _, commands = run(world, 6, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")], [])
        self.assertEqual(count(notes, "did not go through"), 1)
        self.assertNotEqual(notes[-1], "DONE")

    def test_nothing_to_send_home_finishes_quietly(self):
        world = {"free": 0, "cash": 0, "px": 1480, "met": lambda w: False}
        notes, _, commands = run(world, 3, STOP=True, **HOME)
        self.assertEqual(commands, [])
        self.assertIn("Nothing was left to send home", notes[-2])


class AutoRoll(unittest.TestCase):
    QUOTE = {"instrument": "ETH-20261204-1500-P", "size": 3.33, "min_premium_usd": 48.88,
             "collateral": {"amount": 4995}, "apr_pct": 34.0, "tradeable": True, "waivable": False}
    SETTINGS = {"UNDERLYING": "ETH", "ALLOCATION_USD": 5000, "NEED_USD": 150, "TIMES": 3,
                "WITHDRAW_ON_FINISH": True, "WALLET_LABEL": "weekly-eth-puts"}
    EXPIRY = 1796371200  # 4 Dec 2026, 08:00 UTC

    def test_sells_holds_waits_for_settlement_then_sells_the_next(self):
        # Runs every five minutes from 04:40 UTC on 4 Dec: funded at once, on Derive two runs later,
        # the put shows from run 4, expires at 08:00 (run 40) and settles at 08:10 (run 42).
        world = {"t0": self.EXPIRY - 40 * TICK, "free": None, "cash": 5100, "quote": self.QUOTE,
                 "fates": ["executed", "executed"],
                 "script": {4: {"positions": [PUT], "free": 54, "locked": 4995},
                            42: {"positions": [], "free": 5040, "locked": 0}}}
        notes, statuses, commands = run(world, 46, rule=make_duty.AUTO_ROLL, **self.SETTINGS)
        self.assertEqual(kinds(commands), ["deposit", "open", "open"])
        self.assertTrue(commands[1].endswith(
            "open --instrument ETH-20261204-1500-P --size 3.33 --min-premium 48.88 "
            "--max-collateral 4995 --idempotency-key trade:svc:0:0"))
        self.assertTrue(commands[2].endswith("--idempotency-key trade:svc:1:0"))
        self.assertEqual(world["cmd_ticks"][2], 44)  # 08:20: twenty minutes after expiry
        self.assertIn("--collateral 5048.01 --tenor weekly --otm-pct 8 --max-delta 0.15", world["quotes"][0])
        self.assertIn("Its new put is on its way", world["seen"])  # the put not yet in the account
        self.assertIn("Holding $1,500 put, 4 Dec", world["seen"])
        self.assertIn("Its last put is settling", world["seen"])
        self.assertEqual(count(notes, "Placing: sell 3.33 ETH $1,500 put, 4 Dec for at least $48.88, "
                                      "about 34% a year"), 2)
        self.assertEqual(count(notes, "Top it up"), 0)  # its collateral is locked, not short

    def test_collateral_still_locked_means_still_settling(self):
        world = {"t0": self.EXPIRY + 3600, "free": 54, "cash": 0, "quote": self.QUOTE, "fates": [],
                 "locked": 4995, "state0": FUNDED, "script": {3: {"locked": 0, "free": 5040}}}
        notes, statuses, commands = run(world, 5, rule=make_duty.AUTO_ROLL, **self.SETTINGS)
        self.assertEqual(world["seen"][:3], ["Its last put is settling"] * 3)
        self.assertEqual(world["cmd_ticks"], [3])

    def test_its_rule_passes_the_builders_checks(self):
        make_duty.check_rule(make_duty.AUTO_ROLL)


if __name__ == "__main__":
    unittest.main()
