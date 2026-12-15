"""`scripts/make_duty.py` and the program it files: the payload it prints and what it refuses to
build, then `scripts/duty_program.py` run against a fake duty runtime: what it tells the owner,
and when.
"""

import contextlib
import datetime
import io
import json
import os
import re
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


class Silencing(unittest.TestCase):
    TEMPLATES = os.path.join(SCRIPTS, "..", "templates")

    def test_two_templates_ship_and_put_delivery_takes_reports_positions(self):
        self.assertEqual(sorted(os.listdir(self.TEMPLATES)), ["derive-order-manager", "derive-put-delivery"])
        with open(os.path.join(self.TEMPLATES, "derive-put-delivery", "recipe.json")) as f:
            props = json.load(f)["params"]["properties"]
        self.assertEqual(props["REPORTS_POSITIONS"]["type"], "array")
        self.assertNotIn("maxItems", props["REPORTS_POSITIONS"])
        self.assertIn("At most 5", props["REPORTS_POSITIONS"]["description"])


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
        before = re.sub(r"ROLLS = int\(P\.get\(\"ROLLS\"\) or 0\)[^\n]*", "ROLLS = 0", before)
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


class PutIncomePreset(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": self.home.name})
        patch.start()
        self.addCleanup(patch.stop)

    def run_it(self, *args):
        base = ["--name", "Derive ETH put income", "--spec", "put $5,000 to work weekly", "--preset", "put-income",
                "--set-aside", "5000", "--need", "150"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(base + list(args))
        return code, (json.loads(out.getvalue()) if code == 0 else None), err.getvalue()

    def limits(self):
        day, epoch = later(90)
        return ("--wallet", "own", "--wallet-label", "eth-put-income", "--end-at", day, "--max-loss", "500",
                "--param", "UNDERLYING=ETH"), epoch

    def test_no_module_number_can_match_a_figure_in_the_offer(self):
        import ast
        args, _ = self.limits()
        for own in (("--risk", "conservative"), ("--risk", "aggressive"),
                    ("--risk", "conservative", "--roll", "daily"), ("--risk", "aggressive", "--roll", "monthly"),
                    ("--risk", "aggressive", "--min-below-pct", "7", "--max-delta", "0.2", "--min-apr-pct", "12")):
            code, answer, err = self.run_it(*own, *args)
            self.assertEqual(code, 0, err)
            risk = own
            tree = ast.parse(make_duty.read(answer["saved"]))
            numbers = [(n.targets[0].id, n.value.value) for n in tree.body
                       if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                       and n.targets[0].id.isupper() and isinstance(n.value, ast.Constant)
                       and isinstance(n.value.value, (int, float)) and not isinstance(n.value.value, bool)
                       and n.value.value not in (0, 1)]
            self.assertEqual(numbers, [], risk)

    def test_its_payload_pins_the_versions_numbers_and_sends_everything_home(self):
        import quote
        args, epoch = self.limits()
        for risk in ("conservative", "aggressive"):
            code, answer, err = self.run_it("--risk", risk, *args)
            self.assertEqual(code, 0, err)
            duty = answer["duty_create"]
            self.assertEqual((duty["fundUsdc"], duty["walletId"]), (5002, "eth-put-income"))
            table = quote.STRATEGIES[risk]
            params = json.loads(duty["params"])
            self.assertEqual({k: params[k] for k in ("STRATEGY", "RISK", "MIN_BELOW_PCT", "MAX_DELTA", "MIN_APR_PCT",
                                                     "REPORTS_OWN_POSITIONS", "WITHDRAW_ON_FINISH", "UNDERLYING",
                                                     "END_AT", "MAX_LOSS_USD", "WALLET_LABEL", "ROLL", "ROLLS")},
                             {"STRATEGY": "put-income", "RISK": risk, "MIN_BELOW_PCT": table["min_below_pct"],
                              "MAX_DELTA": table["max_delta"], "MIN_APR_PCT": table["min_apr_pct"],
                              "REPORTS_OWN_POSITIONS": True, "WITHDRAW_ON_FINISH": True, "UNDERLYING": "ETH",
                              "END_AT": epoch, "MAX_LOSS_USD": 500.0, "WALLET_LABEL": "eth-put-income",
                              "ROLL": "weekly", "ROLLS": 13})
            self.assertNotIn("TIMES", params)
            self.assertNotIn("WEEKS", params)
            self.assertEqual(duty["spendBasis"], {"perTrade": "NEED_USD", "times": "ROLLS"})
            self.assertEqual(duty["triggers"], [{"kind": "timer", "intervalSeconds": 300}])
            with open(os.path.join(SCRIPTS, "..", "SKILL.md"), encoding="utf-8") as f:
                version = re.search(r"^version:\s*(\S+)", f.read(), re.M).group(1)
            self.assertEqual(params["SKILL_VERSION"], version)
            self.assertEqual(json.loads(duty["statusTemplate"]), make_duty.STATUS)
            saved = make_duty.read(answer["saved"])
            self.assertIn("def observe():", saved)
            self.assertIn('ROLLS = int(P["ROLLS"])', saved)
            self.assertIn('ROLL = str(P["ROLL"])', saved)
            self.assertIn('"--roll", ROLL', saved)
            self.assertNotIn('"--tenor"', saved)
            self.assertIn("TIMES = 0\n", saved)
            self.assertIn('"--otm-pct", "%g" % BELOW, "--max-delta", "%g" % ODDS', saved)
            self.assertNotIn("NotImplementedError", saved)

    def test_own_limits_are_pinned_as_custom_with_the_rest_from_the_version(self):
        args, _ = self.limits()
        code, answer, err = self.run_it("--risk", "aggressive", "--min-below-pct", "7", "--min-apr-pct", "12", *args)
        self.assertEqual(code, 0, err)
        params = json.loads(answer["duty_create"]["params"])
        self.assertEqual({k: params[k] for k in ("RISK", "MIN_BELOW_PCT", "MAX_DELTA", "MIN_APR_PCT")},
                         {"RISK": "custom", "MIN_BELOW_PCT": 7, "MAX_DELTA": 0.30, "MIN_APR_PCT": 12})
        self.assertIn('replace("Custom", "your own limits")', make_duty.read(answer["saved"]))
        code, answer, err = self.run_it("--risk", "conservative", "--max-delta", "0.1", *args)
        self.assertEqual(json.loads(answer["duty_create"]["params"])["RISK"], "conservative")

    def test_own_limits_outside_their_bounds_file_nothing(self):
        args, _ = self.limits()
        for flag, why in ((("--min-below-pct", "40"), "1% to 25%"), (("--max-delta", "0.6"), "0.05 to 0.45"),
                          (("--max-delta", "0.01"), "0.05 to 0.45"), (("--min-apr-pct", "0"), "1% to 100%"),
                          (("--min-apr-pct", "inf"), "1% to 100%")):
            code, _, err = self.run_it("--risk", "aggressive", *flag, *args)
            self.assertEqual((code, why in err), (2, True), (flag, err))
        code, _, err = self.run_it("--min-below-pct", "7", *args)
        self.assertEqual((code, "needs --risk" in err), (2, True), err)

    def test_its_rolls_run_to_the_end_date_and_times_is_ignored(self):
        args, _ = self.limits()
        _, answer, _ = self.run_it("--risk", "aggressive", *args)
        self.assertEqual(json.loads(answer["duty_create"]["params"])["ROLLS"], 13)
        _, answer, _ = self.run_it("--risk", "aggressive", "--times", "3", *args)
        params = json.loads(answer["duty_create"]["params"])
        self.assertEqual(params["ROLLS"], 13)
        self.assertNotIn("TIMES", params)
        self.assertNotIn("untilDone", answer["duty_create"]["triggers"][0])

    def test_the_roll_sets_the_rolls_to_the_end_date_and_is_pinned(self):
        args, _ = self.limits()
        for roll, rolls in (("daily", 90), ("weekly", 13), ("monthly", 4)):
            code, answer, err = self.run_it("--risk", "conservative", "--roll", roll, *args)
            self.assertEqual(code, 0, err)
            params = json.loads(answer["duty_create"]["params"])
            self.assertEqual((params["ROLL"], params["ROLLS"], params["RISK"]), (roll, rolls, "conservative"))
            self.assertEqual(answer["duty_create"]["spendBasis"], {"perTrade": "NEED_USD", "times": "ROLLS"})
            saved = make_duty.read(answer["saved"])
            self.assertIn('ROLLS = int(P["ROLLS"])', saved)
            self.assertIn('"--roll", ROLL', saved)
        code, answer, _ = self.run_it("--risk", "aggressive", *args)
        self.assertEqual(json.loads(answer["duty_create"]["params"])["ROLL"], "weekly")

    def test_a_roll_never_makes_the_version_custom(self):
        args, _ = self.limits()
        code, answer, err = self.run_it("--risk", "aggressive", "--roll", "daily", *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(answer["duty_create"]["params"])["RISK"], "aggressive")

    def test_roll_refusals(self):
        args, _ = self.limits()
        code, _, err = self.run_it("--roll", "daily", *args)
        self.assertEqual((code, "needs --risk" in err), (2, True), err)
        for roll in ("quarterly", "hourly"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                self.run_it("--risk", "aggressive", "--roll", roll, *args)
            self.assertEqual(stop.exception.code, 2)
        for reserved in ("ROLL=daily", "ROLLS=5"):
            code, _, err = self.run_it("--risk", "aggressive", *args, "--param", reserved)
            self.assertEqual((code, "set by this script" in err), (2, True), reserved)
        rule = os.path.join(self.home.name, "rule.py")
        with open(rule, "w", encoding="utf-8") as f:
            f.write(RULE)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(["--name", "ETH puts", "--spec", "x", "--set-aside", "1000", "--need", "750",
                                   "--rule", rule, "--wallet-label", "w", "--param", "STRIKE=1500", "--roll", "daily"])
        self.assertEqual((code, "--preset put-income only" in err.getvalue()), (2, True))

    def test_refusals(self):
        args, _ = self.limits()
        own = ("--wallet", "own", "--wallet-label", "w")
        day, _ = later(90)
        param = ("--param", "UNDERLYING=ETH")
        for extra, why in (
            (args, "needs --risk conservative or aggressive"),
            (own + param + ("--risk", "aggressive", "--max-loss", "500"), "needs --end-at and --max-loss"),
            (own + param + ("--risk", "aggressive", "--end-at", day), "needs --end-at and --max-loss"),
            (own + ("--risk", "aggressive", "--end-at", day, "--max-loss", "500"), "UNDERLYING"),
            (own + ("--risk", "aggressive", "--end-at", day, "--max-loss", "500", "--param", "UNDERLYING=SOL"),
             "UNDERLYING"),
            (own + param + ("--risk", "aggressive", "--end-at", day, "--max-loss", "5001"), "--max-loss"),
            (own + param + ("--risk", "aggressive", "--end-at", day, "--max-loss", "0"), "--max-loss"),
            (own + param + ("--risk", "aggressive", "--end-at", "2020-01-01", "--max-loss", "500"), "already passed"),
            (own + param + ("--risk", "aggressive", "--end-at", "23 Feb", "--max-loss", "500"), "YYYY-MM-DD"),
            (own + param + ("--risk", "aggressive", "--end-at", day, "--max-loss", "500", "--every", "60"),
             "runs every 300 seconds"),
        ):
            code, _, err = self.run_it(*extra)
            self.assertEqual((code, why in err), (2, True), (extra, err))
        for reserved in ("RISK=aggressive", "STRATEGY=x", "MIN_APR_PCT=1", "MIN_BELOW_PCT=1", "MAX_DELTA=1",
                         "REPORTS_OWN_POSITIONS=false", "SKILL_VERSION=9", "CLOSE_INSTRUMENT=x", "CLOSE_MAX_COST=1"):
            code, _, err = self.run_it("--risk", "aggressive", *args, "--param", reserved)
            self.assertEqual((code, "set by this script" in err), (2, True), reserved)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
            self.run_it("--risk", "reckless", *args)
        self.assertEqual(stop.exception.code, 2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_it(*args, "--risk", "aggressive", "--rule", "x.py")

    def test_a_custom_rule_takes_no_risk_and_carries_none_of_the_put_income_settings(self):
        rule = os.path.join(self.home.name, "rule.py")
        with open(rule, "w", encoding="utf-8") as f:
            f.write(RULE)
        base = ["--name", "ETH puts", "--spec", "x", "--set-aside", "1000", "--need", "750", "--rule", rule,
                "--wallet-label", "w", "--param", "STRIKE=1500"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(make_duty.main(base + ["--risk", "aggressive"]), 2)
            self.assertIn("--preset put-income only", err.getvalue())
            out.seek(0)
            out.truncate(0)
            self.assertEqual(make_duty.main(base), 0)
        params = json.loads(json.loads(out.getvalue())["duty_create"]["params"])
        for key in ("STRATEGY", "RISK", "REPORTS_OWN_POSITIONS", "SKILL_VERSION", "MIN_APR_PCT"):
            self.assertNotIn(key, params)

    def test_its_rule_passes_the_builders_checks(self):
        make_duty.check_rule(make_duty.PUT_INCOME)
        make_duty.try_trigger(make_duty.PUT_INCOME, {"UNDERLYING": "ETH", "MIN_BELOW_PCT": 10})

    def test_a_custom_rule_still_passes_and_a_rule_may_not_redefine_the_programs_parts(self):
        make_duty.check_rule(RULE)
        for part in ("owner_close", "run_hook", "observe_notes", "holding_status", "clock"):
            with self.assertRaises(make_duty.Refused):
                make_duty.check_rule(RULE + "\ndef %s():\n    pass\n" % part)
        make_duty.check_rule(RULE + "\ndef observe():\n    return []\n\ndef receipt(argv, answer):\n    return None\n")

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


class PutIncomeStrike(unittest.TestCase):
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
            "NEED_USD": 750, "TIMES": 1, "DERIVE_PY": os.path.join(SCRIPTS, "derive.py")}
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
         "boundDutyId": None if world.get("unbound") else "svc"}]}
    bevo.balance = lambda: types.SimpleNamespace(cash_usd=world["cash"])
    bevo.notify = lambda text, quiet=False, push=None: notes.append(text)
    bevo.log = lambda text: None
    if world.get("sdk"):  # an SDK with copy trading's two calls; an older one has neither
        bevo.copy_report = lambda report: world.setdefault("reports", []).append(report)
        bevo.ready = lambda: world.__setitem__("ready_calls", world.get("ready_calls", 0) + 1)

    def status(state, **values):
        statuses.append(state)
        world["seen"].append(values.get("seen"))
        world.setdefault("values", []).append(values)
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
            yield types.SimpleNamespace(
                at=i, reached=lambda due: time.time() + TICK / 2 >= due)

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
        if world.get("on_read"):
            world["on_read"](world)
        if world.get("login_needed"):
            return {"venue": "derive", "action": "setup"}
        return {"venue": "derive", "available": True, "account": {
            "exists": world["free"] is not None, "freeForNewPutsUsd": world["free"] or 0,
            "lockedForPutsUsd": world.get("locked", 0), "positions": list(world["positions"]),
            **world.get("margin", {})}}

    def trading(argv):
        """derive.py's orders, always as its own wallet: run 1 of a key files its approval
        card, the next trades (its card is signed at once) with the next of world["fates"]: "executed", "dropped" (nothing took it at the bound),
        "unknown", "unread" (a read failed; nothing done) or "refused:<why>". A key that ran
        answers the same again; no fate left, it waits."""
        script, args = os.path.basename(argv[1]), list(argv[2:])
        # Its code never names a wallet: derive.py finds the one bound to the duty itself.
        assert "--wallet" not in args and "--auto-execute" not in args, args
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
            body = {"venue": script[:-3], "filled_size": 0.5, **world.get("answers", {}).get(args[0], {})}
            if world.get("copy"):
                body["copy"] = world["copy"]
            return types.SimpleNamespace(stdout=json.dumps(body), stderr="", returncode=0)
        if fate == "unknown":
            return types.SimpleNamespace(stdout="", stderr="anomaly: its outcome is unknown", returncode=3)
        why = fate.split(":", 1)[1] if fate.startswith("refused:") else \
            "nobody took it inside the approved bound. Nothing was sold."
        return types.SimpleNamespace(stdout="", stderr="refused: " + why, returncode=2)

    def fake_run(argv, **kwargs):
        sub = argv[2] if argv[0] == sys.executable and len(argv) > 2 else None
        if sub == "deposit":  # derive.py works out the venue's address and files the move itself
            assert "--plan" not in argv and "--wallet" not in argv, argv
            world.setdefault("plans", []).append(argv[2:])
            if world.get("plan_error"):
                return types.SimpleNamespace(stdout="", stderr="refused: " + world["plan_error"], returncode=2)
            amount, key = argv[argv.index("--amount") + 1], argv[argv.index("--idempotency-key") + 1]
            world.setdefault("deposit_keys", []).append(key)
            # `deposit_codes`: the next runs end with these exit codes (1 unread, 3 unclear, 2 refused).
            if world.get("deposit_codes"):
                code = world["deposit_codes"].pop(0)
                said = {1: "error: Derive did not answer", 2: "refused: the route lands short",
                        3: "anomaly: the send's outcome was not recorded"}[code]
                return types.SimpleNamespace(stdout="", stderr=said, returncode=code)
            # Its own wallet's deposit is a bridge to itself, then a send: `bridge_runs` runs of the
            # same key answer that the bridge is still landing before the send goes.
            runs = world.setdefault("deposit_runs", {})
            runs[key] = runs.get(key, 0) + 1
            if runs[key] <= world.get("bridge_runs", 0):
                return types.SimpleNamespace(stdout=json.dumps({"filed": True, "stage": "bridging"}), stderr="",
                                             returncode=0)
            if key in world.setdefault("deposited", []):
                return types.SimpleNamespace(stdout=json.dumps({"filed": True, "stage": "sent", "already_done": True}),
                                             stderr="", returncode=0)
            world["deposited"].append(key)
            commands.append("acp trade --token-in usdc --chain-in 8453 --amount-in %s --token-out usdc "
                            "--chain-out 1 --recipient %s --slippage 0.5 --idempotency-key %s --json"
                            % (amount, DEPOSIT_TO, key))
            world["cmd_ticks"].append(world["tick"])
            world["cash"] -= float(amount)
            world["landing"] = (world["tick"] + 2, float(amount) * 0.99)
            return types.SimpleNamespace(stdout=json.dumps({"filed": True, "stage": "sent"}), stderr="", returncode=0)
        if sub == "home":  # derive.py home: one bevo-wallet withdraw per chain, inside the skill
            assert "--wallet" not in argv, argv
            if world.get("wallet_unread"):
                return types.SimpleNamespace(stdout="", stderr="error: its wallet's balances could not be read",
                                             returncode=1)
            key = argv[argv.index("--idempotency-key") + 1]
            total, status = 0.0, "sent"
            for chain, held in sorted(usdc().items()):
                amount = int(held * 100) / 100
                if amount < 1:
                    continue
                commands.append("bevo-wallet withdraw --wallet eth-puts --amount %.2f --token usdc --chain-id %d "
                                "--idempotency-key %s:%d" % (amount, chain, key, chain))
                world["cmd_ticks"].append(world["tick"])
                if world.get("home_fails", 0) > 0:
                    world["home_fails"] -= 1
                    if world.get("sent_anyway"):  # it went through, but answered with an error
                        send_home(chain, amount)
                    status = "failed"
                    break
                if world.get("home_card"):
                    total, status = total + amount, "asked"
                    continue
                send_home(chain, amount)
                total += amount
            empty = all(v < 1 for v in usdc().values())
            answer = {"venue": "derive", "status": status, "usd": round(total, 2), "empty": empty}
            return types.SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=0)
        if sub == "deposit-sent":
            world.setdefault("noted", []).append(argv[2:])
            return types.SimpleNamespace(stdout=json.dumps({"ok": True, "noted": True}), stderr="", returncode=0)
        if sub == "account" and "--liquidations-since" in argv:
            world.setdefault("liquidation_reads", []).append(float(argv[argv.index("--liquidations-since") + 1]))
            found = world.get("liquidations")
            if found is None:
                return types.SimpleNamespace(stdout="", stderr="error: Derive did not answer", returncode=1)
            return types.SimpleNamespace(stdout=json.dumps({"venue": "derive", "liquidations": found}),
                                         stderr="", returncode=0)
        if sub == "account":
            return types.SimpleNamespace(stdout=json.dumps(account_py(argv[3:])), stderr="", returncode=0)
        if sub in ("setup", "open", "buy", "close", "cancel", "withdraw"):
            return trading(argv)
        if sub == "settlement":
            price = world.get("settle", {}).get(argv[argv.index("--instrument") + 1])
            return types.SimpleNamespace(stdout=json.dumps({"price": price}), stderr="", returncode=0)
        if sub == "ticker":
            return types.SimpleNamespace(stdout=json.dumps({"index": world.get("spot")}), stderr="", returncode=0)
        if argv[0] == sys.executable:  # quote(): the helper
            world["quotes"].append(" ".join(argv[2:]))
            return types.SimpleNamespace(stdout=json.dumps(world["quote"]), stderr="", returncode=0)
        # Its own code files no money move: deposits and sends home go through derive.py.
        raise AssertionError("the duty ran %s itself" % " ".join(argv))

    def answered(argv, timeout=300):
        """bevo.run over fake_run: the Result the Butler's runtime builds from the same process."""
        run_ = fake_run(list(argv), env={"BUTLER_OUTPUT": "json"})
        raw = None
        try:
            raw = json.loads(run_.stdout) if run_.stdout.strip() else None
        except ValueError:
            pass
        data = {k: v for k, v in raw.items() if k not in ("ok", "success", "error")} if isinstance(raw, dict) else {}
        ok = None
        if raw is None:
            code = "NO_JSON"
        else:
            flag = raw.get("ok", raw.get("success")) if isinstance(raw, dict) else None
            ok = flag if isinstance(flag, bool) else run_.returncode == 0
            code = None if ok else str(raw.get("error") or raw.get("status") or "")
        return types.SimpleNamespace(
            ok=ok, code=code, message=(run_.stderr or "").strip() or None, data=data, raw=raw,
            stderr=run_.stderr, exit_code=run_.returncode, get=lambda path, default=None: data.get(path, default))
    bevo.run = answered

    program = make_duty.read(make_duty.PROGRAM)
    code = make_duty.RULE.sub(lambda _: rule or PROGRAM_RULE, program)
    env = {"PARAMS": json.dumps({**SETTINGS, **settings})}
    with mock.patch.dict(sys.modules, {"bevo": bevo}), mock.patch.dict(os.environ, env), \
            mock.patch.object(time, "sleep", lambda _s: None), \
            mock.patch.object(time, "time", lambda: world.get("t0", 1e9) + world.get("tick", 0) * TICK):
        try:
            exec(compile(code, "duty.py", "exec"), {"WORLD": world, "__name__": "duty"})
        except Done:
            pass
    return notes, statuses, commands


def count(notes, words):
    return sum(1 for n in notes if words in n)


REPORT = {"schema": 1, "idempotencyKey": "derive-xyz:7:o-1", "venue": "derive-xyz", "verb": "open"}


class CopyTrading(unittest.TestCase):
    """A fill's `copy` report goes on to the Butler, and it says once a run that it can trade; an
    older SDK without either call runs as before."""

    def world(self, **more):
        return {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"],
                "copy": REPORT, **more}

    def test_the_report_is_passed_on_and_ready_is_said_once(self):
        world = self.world(sdk=True)
        notes, _, _ = run(world, 4)
        self.assertEqual(world["reports"], [REPORT])
        self.assertEqual(world["ready_calls"], 1)
        self.assertEqual(notes[-1], "DONE")

    def test_ready_is_said_again_by_a_restarted_run(self):
        world = self.world(sdk=True, met=lambda w: False)
        run(world, 3)
        run(world, 2, keep=True)
        self.assertEqual(world["ready_calls"], 2)

    def test_not_ready_says_nothing(self):
        world = self.world(sdk=True, free=None, met=lambda w: False)
        run(world, 3)
        self.assertNotIn("ready_calls", world)

    def test_an_older_sdk_trades_the_same(self):
        world = self.world()
        notes, _, commands = run(world, 4)
        self.assertEqual(kinds(commands), ["open"])
        self.assertEqual(notes[-1], "DONE")
        self.assertNotIn("reports", world)

    def test_a_fill_without_a_report_reports_nothing(self):
        world = self.world(sdk=True, copy=None)
        run(world, 4)
        self.assertNotIn("reports", world)


class NoDynamicSdkLookups(unittest.TestCase):
    """The Butler's duty lint refuses `getattr(bevo, ...)`, since it can reach any SDK call past the
    lint's own checks. A shipped duty program that uses it is refused at filing, and the Butler then
    patches the installed skill to get it through, which stops the Platforms sync reading Derive
    (its files no longer match the release). Every duty program the skill ships calls the SDK by name."""

    def test_no_shipped_duty_program_looks_up_the_sdk_by_name(self):
        import ast
        root = os.path.join(SCRIPTS, "..")
        programs = [os.path.join(SCRIPTS, "duty_program.py")]
        for dirpath, _, files in os.walk(os.path.join(root, "templates")):
            programs += [os.path.join(dirpath, f) for f in files if f == "duty.py"]
        self.assertGreater(len(programs), 1)
        for path in programs:
            with open(path) as f:
                tree = ast.parse(f.read())
            found = [
                n.lineno for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "getattr"
                and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "bevo"
            ]
            self.assertEqual(found, [], "%s: getattr(bevo, ...) at lines %s" % (os.path.relpath(path, root), found))


class TwoStepDeposit(unittest.TestCase):
    #: Runs of `deposit` one check makes while its bridge is landing.
    ONE_CHECK = 10

    def test_one_check_takes_a_deposit_through_its_bridge_and_a_slow_one_goes_on_at_the_next(self):
        for bridge_runs, checks in ((3, 1), (self.ONE_CHECK, 2)):
            world = {"free": None, "cash": 1020, "px": 1480, "met": lambda w: False, "bridge_runs": bridge_runs}
            run(world, 1)
            self.assertEqual("deposit_pending" in world["state"], checks == 2)
            if checks == 2:
                run(world, 1, keep=True)
            self.assertEqual(world["deposit_keys"], ["deposit:svc:0"] * (bridge_runs + 1))
            self.assertNotIn("deposit_pending", world["state"])
            self.assertEqual(len(world["deposited"]), 1)

    def test_the_same_key_is_run_until_the_bridge_has_landed_then_trades(self):
        world = {"free": None, "cash": 0, "px": 1480, "fates": ["executed"], "met": lambda w: True,
                 "bridge_runs": 2, "script": {1: {"cash": 1020}}}
        notes, statuses, commands = run(world, 10)
        self.assertEqual(kinds(commands), ["deposit", "open"])
        keys = [p[p.index("--idempotency-key") + 1] for p in world["plans"]]
        self.assertEqual(keys, ["deposit:svc:0"] * 3)
        self.assertEqual(world["state"].get("deposits"), 1)
        self.assertNotIn("deposit_pending", world["state"])
        self.assertIn("moving", statuses)
        self.assertEqual(notes[-1], "DONE")

    def test_its_trading_key_is_set_up_in_the_run_that_sends_not_the_one_that_bridges(self):
        def opens(w):
            if w.get("deposited") and w["free"] is None:
                w["sent_reads"] = w.get("sent_reads", 0) + 1
                if w["sent_reads"] >= 3:
                    w["free"], w["login_needed"] = 0.0, True
        world = {"free": None, "cash": 1020, "px": 1800, "met": lambda w: False, "on_read": opens,
                 "bridge_runs": self.ONE_CHECK}
        run(world, 1)
        self.assertEqual((world.get("logins"), world["state"]["deposit_pending"]["key"]), (None, "deposit:svc:0"))
        run(world, 1, keep=True)
        self.assertEqual(world.get("logins"), [True])

    def test_an_unclear_run_keeps_the_same_key_until_it_is_sent(self):
        for code in (1, 3):
            world = {"free": None, "cash": 0, "px": 1480, "fates": ["executed"], "met": lambda w: True,
                     "bridge_runs": self.ONE_CHECK, "deposit_codes": [], "script": {1: {"cash": 1020}, 2: {"deposit_codes": [code]}}}
            notes, _, commands = run(world, 10)
            self.assertEqual(world["deposit_keys"], ["deposit:svc:0"] * (self.ONE_CHECK + 2), code)
            self.assertEqual(kinds(commands), ["deposit", "open"], code)
            self.assertEqual(world["state"]["deposited"], 1020, code)

    def test_a_refused_step_drops_it_and_takes_it_off_what_was_deposited(self):
        world = {"free": None, "cash": 0, "px": 1480, "fates": [], "met": lambda w: False,
                 "bridge_runs": self.ONE_CHECK, "deposit_codes": [], "script": {1: {"cash": 1020}, 2: {"deposit_codes": [2]}}}
        notes, _, _ = run(world, 3)
        self.assertEqual(world["deposit_keys"], ["deposit:svc:0"] * (self.ONE_CHECK + 1))
        self.assertNotIn("deposit_pending", world["state"])
        self.assertEqual(world["state"]["deposited"], 0)
        self.assertEqual(count(notes, "did not go to Derive yet: the route lands short"), 1)


class OwnWallet(unittest.TestCase):
    def test_a_wallet_found_by_its_label_is_the_one_derive_py_acts_as(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"],
                 "unbound": True}
        notes, _, commands = run(world, 4, WALLET_LABEL="eth-puts")
        self.assertEqual(kinds(commands), ["open"])
        self.assertEqual(world["state"]["wallet"], OWN_ADDRESS)

    def test_deposits_then_ready_then_trades_once(self):
        world = {"free": None, "cash": 0, "px": 1800, "fates": ["executed"],
                 "met": lambda w: w["px"] < 1500, "script": {1: {"cash": 1020}, 6: {"px": 1480}}}
        notes, statuses, commands = run(world, 12)
        self.assertEqual(kinds(commands), ["deposit", "open"])
        self.assertEqual(commands[0], "acp trade --token-in usdc --chain-in 8453 --amount-in 1020 --token-out usdc "
                         "--chain-out 1 --recipient %s --slippage 0.5 --idempotency-key deposit:svc:0 --json" % DEPOSIT_TO)
        self.assertEqual(world["plans"][0], ["deposit", "--amount", "1020", "--idempotency-key", "deposit:svc:0"])
        self.assertTrue(commands[1].endswith("--idempotency-key trade:svc:0:0"))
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


    def test_its_trading_key_is_set_up_in_the_run_that_deposits(self):
        def opens(w):
            if w["cash"] == 0 and w["free"] is None and len(w["reads"]) >= 3:
                w["free"], w["login_needed"] = 0.0, True
        world = {"free": None, "cash": 1020, "px": 1800, "met": lambda w: False, "on_read": opens}
        _, statuses, commands = run(world, 1)
        self.assertEqual(kinds(commands), ["deposit"])
        self.assertEqual(world.get("logins"), [True])
        self.assertIn("moving", statuses)

    def test_never_deposits_in_the_run_that_trades(self):
        world = {"free": None, "cash": 1020, "px": 1480, "fates": ["executed"], "met": lambda w: True}
        _, _, commands = run(world, 8)
        self.assertEqual(kinds(commands), ["deposit", "open"])

    def test_short_is_said_once_asks_at_least_the_minimum_deposit_and_still_tries(self):
        # It deposits all of its cash, to the cent, and nothing under Derive's $11 minimum.
        world = {"free": None, "cash": 11.5, "px": 1480, "fates": ["executed", "executed"],
                 "met": lambda w: w["tick"] in (4, 9, 12, 16), "script": {7: {"cash": 10.9}, 11: {"cash": 15}}}
        notes, _, commands = run(world, 20, ALLOCATION_USD=11, NEED_USD=9.79, TIMES=2)
        self.assertEqual(count(notes, "may refuse it. It still sends the order"), 1)
        self.assertEqual(count(notes, "Top it up"), 0)
        self.assertEqual(count(notes, "It tries anyway"), 1)
        self.assertEqual([c.split()[7] for c in commands if c.startswith("acp trade ")], ["11.5"])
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
    def test_short_warns_once_then_tries_and_derive_decides(self):
        world = {"free": 300, "cash": 0, "px": 1800, "met": lambda w: w["tick"] == 3, "state0": FUNDED}
        notes, statuses, commands = run(world, 5)
        self.assertEqual(kinds(commands), ["open"])
        self.assertEqual(count(notes, "$300 free on"), 1)
        self.assertEqual(count(notes, "Top it up"), 0)
        self.assertEqual(count(notes, "It tries anyway"), 1)
        self.assertEqual(count(notes, "nothing traded"), 0)

    def test_a_balance_that_rounds_to_nothing_reads_as_zero_dollars(self):
        world = {"free": -0.2, "cash": 0, "px": 1800, "met": lambda w: w["tick"] == 3, "state0": FUNDED}
        notes, _, _ = run(world, 5)
        self.assertEqual(count(notes, "$0 free on"), 1)
        self.assertEqual(count(notes, "$-0"), 0)

    def test_a_refusal_for_funds_offers_the_top_up_as_an_option(self):
        no = "refused:insufficient margin for this order"
        world = {"free": 300, "cash": 0, "px": 1800, "met": lambda w: True, "state0": FUNDED, "fates": [no]}
        notes, _, _ = run(world, 3)
        self.assertEqual(count(notes, "If it is for funds, you can top it up by $450."), 1)

    SELL = PROGRAM_RULE.replace('''["open", "--instrument", "ETH-P", "--size", "0.5", "--min-premium", "40",
            "--max-collateral", "750"], "sell a 0.5 ETH $1,500 put"''', '''["close", "--instrument", "ETH-C", "--size",
            "0.15", "--min-proceeds", "0.39"], "sell 0.15 of ETH-C"''')

    def test_low_on_cash_it_closes_what_it_holds_without_a_short_note_and_still_tries_an_open(self):
        held = {"cash": 0, "px": 1480, "met": lambda w: True, "positions": [PUT], "state0": FUNDED}
        world = {**held, "free": 300, "fates": ["dropped", "executed"]}
        notes, _, commands = run(world, 12, self.SELL)
        self.assertEqual(kinds(commands), ["close", "close"])
        self.assertEqual((count(notes, "short"), count(notes, "done,")), (0, 1))
        world = {**held, "free": 300, "fates": ["executed"]}
        notes, statuses, commands = run(world, 4)
        self.assertEqual(kinds(commands), ["open"])  # Derive decides, the duty only warns
        self.assertEqual(count(notes, "may refuse it"), 1)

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
        self.assertIn("$247.49 went back to your AI Wallet. 1 trade(s) made.", notes[-2])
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
        self.assertEqual(amounts(world), [1009.79])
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
        # $1,020 deposited for $1,000 set aside: back to $1,000 is a $20 loss, past a $15 limit.
        world = {"free": None, "cash": 1020, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "script": {6: {"free": 1000.0}}}
        notes, statuses, commands = run(world, 90, ALLOCATION_USD=1000, NEED_USD=100,
                                        MAX_LOSS_USD=15, **HOME)
        self.assertEqual(world["state"]["deposited"], 1020)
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
        self.assertIn("$346.99 went back to your AI Wallet", notes[-2])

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
        self.assertIn("$336.99 went back to your AI Wallet", notes[-2])
        self.assertEqual(notes[-1], "DONE")

    def test_a_card_instead_of_a_send_is_left_for_the_owner(self):
        # Finishing withdraws a card still waiting, so it finishes only once the wallet is empty.
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"],
                 "home_card": True, "script": {9: {"cash": 0.5}}}
        notes, statuses, commands = run(world, 12, STOP=True, **HOME)
        self.assertEqual([c for c in commands if c.startswith("bevo-wallet")], [send("296.99", 0)])
        self.assertEqual(count(notes, "Approve the card to send it"), 1)
        self.assertEqual(count(notes, "did not go through"), 0)
        self.assertIn("$296.99 went back to your AI Wallet", notes[-2])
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


FRIDAY = 1796371200
WEEK = 7 * 86400


def friday(n):
    return FRIDAY + n * WEEK


def option(n, strike=1100):
    day = datetime.datetime.fromtimestamp(friday(n), datetime.timezone.utc).strftime("%Y%m%d")
    return "ETH-%s-%d-P" % (day, strike)


def short(n, strike=1100, size=4.54, cost=41.77, pnl=0.0):
    return {"instrument": option(n, strike), "size": -size, "strike": strike, "expirySec": friday(n),
            "costUsd": cost, "pnlUsd": pnl}


def offer(n, strike=1100, size=4.54, apr=22.0):
    return {"instrument": option(n, strike), "size": size, "min_premium_usd": 37.0,
            "collateral": {"amount": round(size * strike, 2)}, "apr_pct": apr, "tradeable": True,
            "waivable": False, "reasons": [], "safeguards": []}


FILL = {"filled_size": 4.54, "net_usd": 39.21, "premium_usd": 41.77, "fee_usd": 2.56, "platform_fee_usd": 0.0,
        "venue_fee_usd": 2.56}
PI = {"UNDERLYING": "ETH", "ALLOCATION_USD": 5000, "NEED_USD": 150, "ROLL": "weekly", "ROLLS": 13,
      "WITHDRAW_ON_FINISH": True,
      "WALLET_LABEL": "eth-puts", "MAX_LOSS_USD": 500, "STRATEGY": "put-income", "RISK": "conservative",
      "MIN_BELOW_PCT": 10, "MAX_DELTA": 0.1, "MIN_APR_PCT": 8, "REPORTS_OWN_POSITIONS": True,
      "SKILL_VERSION": "0.1.0"}


def seeded(n=0, strike=1100, size=4.54, net=39.21, fee=2.56):
    gross = round(net + fee, 2)
    return {**FUNDED, "ready": True, "done": 1,
            "pi": {"open": {option(n, strike): {"size": size, "net": net, "fee": fee, "gross": gross, "week": 1}},
                   "premium": gross, "fees": fee, "since": friday(n) - WEEK}}


def put_income(world, ticks, **settings):
    notes, statuses, commands = run(world, ticks, rule=make_duty.PUT_INCOME, **{**PI, **settings})
    for state in statuses:
        assert state in make_duty.STATUS, state
    return notes, statuses, commands


def opens(commands):
    return [c for c in commands if c.startswith("derive.py open")]


class PutIncome(unittest.TestCase):
    def test_funded_deposits_says_ready_and_sells_week_one_within_its_caps(self):
        world = {"t0": friday(0) - 6 * 86400, "free": None, "cash": 5100, "quote": offer(0), "fates": ["executed"],
                 "answers": {"open": FILL}, "script": {4: {"positions": [short(0)], "free": 54, "locked": 4994}}}
        notes, statuses, commands = put_income(world, 8)
        self.assertEqual(kinds(commands), ["deposit", "open"])
        self.assertEqual(commands[1], "derive.py open --instrument %s --size 4.54 --min-premium 37 "
                                      "--max-collateral 4994 --idempotency-key trade:svc:0:0" % option(0))
        self.assertIn("--collateral 5049.00 --roll weekly --otm-pct 10 --max-delta 0.1", world["quotes"][0])
        self.assertEqual(notes[:2], [
            "Derive ETH puts · Conservative: $5,049 is on Derive. Selling the first put now.",
            "Week 1: sold 4.54 ETH $1,100 put, expiring Fri 4 Dec 08:00 UTC, for $39.21 after $2.56 in fees "
            "(Derive's; no Virtuals platform fee). If ETH ends below $1,100 you pay the difference in cash."])
        self.assertEqual(count(notes, "Placing"), 0)
        self.assertEqual(count(notes, "done,"), 0)
        self.assertIn("holding", statuses)
        self.assertEqual(world["state"]["pi"]["open"][option(0)]["size"], 4.54)

    def test_a_put_that_expires_worthless_is_told_with_its_total_and_the_next_sells_twenty_minutes_on(self):
        world = {"t0": friday(0) - 6 * 86400, "free": None, "cash": 5100, "quote": offer(0),
                 "fates": ["executed", "executed"], "answers": {"open": FILL},
                 "script": {4: {"positions": [short(0)], "free": 54, "locked": 4994},
                            6: {"t0": friday(0) + 600 - 6 * TICK, "positions": [], "free": 5090, "locked": 0,
                                "settle": {option(0): "1480"}},
                            8: {"quote": offer(1)}}}
        notes, _, commands = put_income(world, 10)
        self.assertEqual(kinds(commands), ["deposit", "open", "open"])
        self.assertEqual(world["cmd_ticks"], [0, 2, 8])
        self.assertIn("Week 1: ETH settled at $1,480, above your $1,100 put. You kept $39.21. So far: +$39.21 on "
                      "$5,000 (1 of 1 weeks kept). The next put sells in about 10 minutes.", notes)
        self.assertIn("Week 2: rolled into the $1,100 put to 11 Dec for $39.21 after fees.", notes)
        self.assertEqual(count(notes, "ETH settled at"), 1)
        self.assertEqual(world["state"]["pi"]["kept"], 1)

    def test_the_at_risk_note_comes_once_and_an_assignment_costs_exactly_k_minus_s_times_the_size(self):
        world = {"t0": friday(0) - 60 * 3600, "free": 54, "cash": 0, "locked": 4994, "positions": [short(0)],
                 "state0": seeded(0), "spot": 1118, "quote": offer(1), "fates": ["executed"],
                 "script": {4: {"t0": friday(0) - 40 * 3600 - 4 * TICK},
                            8: {"t0": friday(0) + 600 - 8 * TICK, "positions": [], "free": 4821, "locked": 0,
                                "settle": {option(0): "1050"}}}}
        notes, _, commands = put_income(world, 11)
        alert = ("ETH is $1,118, 2% above your $1,100 put that settles Friday 08:00 UTC. Below it, you pay the "
                 "difference from the $4,994 locked. I'm holding it to expiry; ask me if you'd rather buy it back "
                 "now.")
        self.assertEqual(count(notes, "ETH is $1,118"), 1)
        self.assertIn(alert, notes)
        self.assertIn("Week 1: ETH settled at $1,050, under your $1,100 put. You paid $227 in cash (4.54 ETH x $50); "
                      "after the $39.21 premium, this week is -$187.79. So far: -$187.79. Derive settles in cash: "
                      "you hold USDC, not ETH. Loss limit $500; the next put sells with $4,812.21.", notes)
        self.assertEqual(world["state"]["pi"]["paid"], 227.0)
        self.assertLess(notes.index(alert), next(i for i, n in enumerate(notes) if "settled at" in n))
        self.assertEqual(len(opens(commands)), 1)

    def test_a_put_below_the_floor_is_held_with_one_note_until_it_pays_enough(self):
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0, apr=6.0),
                 "state0": {**FUNDED, "ready": True}, "fates": ["executed"], "answers": {"open": FILL},
                 "script": {5: {"quote": offer(0, apr=12.0)}}}
        notes, statuses, commands = put_income(world, 8)
        hold = ("This week's put is on hold: the rule's put pays 6% a year, under the 8% floor. Nothing is "
                "locked; I keep checking and sell when it pays more.")
        self.assertEqual(count(notes, hold), 1)
        self.assertEqual(count(notes, "on hold"), 1)
        self.assertEqual(world["cmd_ticks"], [5])
        self.assertEqual(kinds(commands), ["open"])
        self.assertEqual(statuses[:5], ["on_hold"] * 5)
        self.assertIn("Week 1: sold", notes[-1])
        self.assertNotIn("hold", world["state"])

    def test_put_income_never_stops_on_a_count_of_trades(self):
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0), "fates": ["executed"],
                 "answers": {"open": FILL}, "state0": {**FUNDED, "ready": True, "done": 20}}
        notes, _, commands = put_income(world, 3, ROLLS=13)
        self.assertEqual(len(opens(commands)), 1)
        self.assertNotIn("DONE", notes)
        self.assertNotIn("trade(s) made", " ".join(notes))

    def test_a_week_on_hold_does_not_run_past_the_end_date(self):
        start = friday(0) - 6 * 86400
        world = {"t0": start, "free": 5000, "cash": 0,
                 "quote": {**offer(0), "tradeable": False, "reasons": ["no live bid"]},
                 "state0": {**FUNDED, "ready": True}}
        notes, statuses, commands = put_income(world, 40, END_AT=start + 5 * TICK)
        self.assertEqual(opens(commands), [])
        self.assertIn("on_hold", statuses)
        self.assertIn("It reached its end date: no new puts.", " ".join(notes))
        self.assertEqual(kinds(commands)[:1], ["withdraw"])

    def test_a_quote_that_is_not_tradeable_is_held_with_its_own_reason(self):
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0,
                 "quote": {**offer(0), "tradeable": False, "reasons": ["no live bid on %s - nobody is buying "
                                                                       "this option right now" % option(0)]},
                 "state0": {**FUNDED, "ready": True}}
        notes, statuses, commands = put_income(world, 4)
        self.assertEqual(count(notes, "This week's put is on hold: no live bid on %s - nobody is buying this option "
                                      "right now. Nothing is locked" % option(0)), 1)
        self.assertEqual(commands, [])
        self.assertEqual(set(statuses), {"on_hold"})

    def test_an_owner_close_is_not_a_trade_says_once_when_nobody_fills_and_pauses_until_friday(self):
        held = option(0, 1400)
        world = {"t0": friday(0) - 44 * 3600, "free": 54, "cash": 0, "locked": 5600,
                 "positions": [short(0, 1400, 4.0, 148.54)], "state0": seeded(0, 1400, 4.0, 148.54, 0.0),
                 "quote": offer(1), "fates": ["dropped", "executed", "executed"],
                 "answers": {"close": {"total_cost_usd": 31.2}, "open": FILL},
                 "script": {7: {"positions": [], "locked": 0, "free": 5648},
                            9: {"t0": friday(0) + 1200 - 9 * TICK}}}
        notes, statuses, commands = put_income(world, 11, CLOSE_INSTRUMENT=held, CLOSE_MAX_COST=35)
        self.assertEqual(kinds(commands), ["close", "close", "open"])
        self.assertEqual(world["cmd_ticks"], [0, 6, 9])
        self.assertTrue(commands[0].startswith("derive.py close --instrument %s --size 4 --max-cost 35 "
                                               "--idempotency-key close:%s:0" % (held, held)))
        self.assertTrue(commands[1].endswith("--idempotency-key close:%s:1" % held))
        self.assertEqual(count(notes, "nobody sold %s back at $35.00 or less yet" % held), 1)
        self.assertIn("Bought back your $1,400 put for $31.20 (it brought in $148.54): +$117.34 on it. No new put "
                      "until Friday 08:20 UTC unless you stop me.", notes)
        self.assertEqual(world["state"]["pi_pause"], friday(0) + 1200)
        self.assertEqual(world["state"]["closed"], [held])
        self.assertEqual(world["state"]["done"], 2)
        self.assertIn("Paused after your close", world["seen"])
        self.assertEqual(count(notes, "settled at"), 0)
        self.assertIn("Week 2: rolled into", notes[-1])
        self.assertIn("holding", statuses)

    def test_the_loss_limit_ends_new_puts_sends_everything_home_and_sums_up(self):
        world = {"t0": friday(0) - 2 * 3600, "free": 6, "cash": 0, "locked": 4994, "positions": [short(0)],
                 "state0": seeded(0), "fates": ["executed"],
                 "script": {2: {"t0": friday(0) + 600 - 2 * TICK, "positions": [], "free": 4100, "locked": 0,
                                "settle": {option(0): "900"}}}}
        notes, _, commands = put_income(world, 90)
        self.assertIn("Week 1: ETH settled at $900, under your $1,100 put. You paid $908 in cash (4.54 ETH x $200); "
                      "after the $39.21 premium, this week is -$868.79. So far: -$868.79. Derive settles in cash: "
                      "you hold USDC, not ETH. Loss limit $500 reached, so no new puts after a final check.", notes)
        self.assertIn("Losses reached $900, past your $500 limit: no new puts. Nothing is open; sending $4,100 home.",
                      notes)
        self.assertEqual(kinds(commands), ["withdraw", "bevo-wallet"])
        self.assertEqual(notes[-1], "DONE")
        self.assertRegex(notes[-2], r"^1 week: 0 kept, 1 paid out\. Premium \$41\.77, paid \$908, fees \$2\.56: "
                                    r"-\$868\.79\. \$4,0\d\d\.\d\d went back to your AI Wallet\.$")
        self.assertNotIn("main wallet", " ".join(notes))

    def test_stopping_mid_put_still_tells_the_outcome_then_sends_everything_home(self):
        world = {"t0": friday(0) - 3600, "free": 6, "cash": 0, "locked": 4994, "positions": [short(0)],
                 "state0": seeded(0), "fates": ["executed"],
                 "script": {3: {"t0": friday(0) + 600 - 3 * TICK, "positions": [], "locked": 0, "free": 5040,
                                "settle": {option(0): "1480"}}}}
        notes, statuses, commands = put_income(world, 14, STOP=True)
        self.assertEqual(notes[0], "You stopped it: no new puts. Your $1,100 put to 4 Dec is still open; once it "
                                   "settles, everything goes home.")
        outcome = ("Week 1: ETH settled at $1,480, above your $1,100 put. You kept $39.21. So far: +$39.21 on "
                   "$5,000 (1 of 1 weeks kept).")
        self.assertEqual(notes[1], outcome)
        self.assertEqual(kinds(commands), ["withdraw", "bevo-wallet"])
        self.assertEqual(notes[-1], "DONE")
        self.assertRegex(notes[-2], r"^1 week: 1 kept, 0 paid out\. Premium \$41\.77, paid \$0, fees \$2\.56: "
                                    r"\+\$39\.21\. \$[\d,]+\.\d\d went back to your AI Wallet\.$")
        self.assertIn("finishing", statuses)

    def test_an_open_that_exits_three_is_counted_never_resent_and_still_reported_at_expiry(self):
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0), "fates": ["unknown"],
                 "state0": {**FUNDED, "ready": True},
                 "script": {3: {"positions": [short(0, cost=41.77)], "free": 6, "locked": 4994},
                            4: {"t0": friday(0) + 600 - 4 * TICK, "positions": [], "free": 5040, "locked": 0,
                                "settle": {option(0): "1480"}}}}
        notes, _, commands = put_income(world, 5)
        self.assertEqual(len(opens(commands)), 1)
        self.assertEqual(count(notes, "may have gone through"), 1)
        self.assertEqual(world["state"]["done"], 1)
        self.assertEqual(count(notes, "You kept $41.77"), 1)
        self.assertNotIn("key", world["state"])

    def test_a_restart_mid_week_repeats_no_note_and_keeps_the_ledger(self):
        world = {"t0": friday(0) - 40 * 3600, "free": 54, "cash": 0, "locked": 4994, "positions": [short(0)],
                 "state0": seeded(0), "spot": 1118, "quote": offer(1), "fates": [], "settle": {}}
        notes, _, _ = put_income(world, 3)
        self.assertEqual(count(notes, "ETH is $1,118"), 1)
        world["script"] = {5: {"t0": friday(0) + 600 - 5 * TICK, "positions": [], "free": 5040, "locked": 0,
                               "settle": {option(0): "1480"}}}
        again, _, _ = run(world, 3, rule=make_duty.PUT_INCOME, keep=True, **PI)
        self.assertEqual(count(again, "ETH is $1,118"), 0)
        self.assertEqual(count(again, "ETH settled at"), 1)
        last, _, _ = run(world, 2, rule=make_duty.PUT_INCOME, keep=True, **{**PI, "STOP": True})
        self.assertEqual(count(last, "ETH settled at"), 0)
        book = world["state"]["pi"]
        self.assertEqual((book["kept"], book["open"], book["done"]), (1, {}, [option(0)]))

    def test_a_settlement_unpublished_for_six_hours_is_told_once_then_the_outcome_follows(self):
        world = {"t0": friday(0) - 3600, "free": 6, "cash": 0, "locked": 4994, "positions": [short(0)],
                 "state0": seeded(0), "fates": [], "quote": offer(1),
                 "script": {1: {"t0": friday(0) + 600 - TICK}, 75: {"positions": [], "locked": 0, "free": 5040,
                                                                    "settle": {option(0): "1480"}}}}
        notes, _, _ = put_income(world, 80)
        late = [i for i, n in enumerate(notes) if "has not published ETH's settlement price" in n]
        done = [i for i, n in enumerate(notes) if "ETH settled at" in n]
        self.assertEqual((len(late), len(done)), (1, 1))
        self.assertLess(late[0], done[0])
        self.assertIn("Week 1: Derive has not published ETH's settlement price for your $1,100 put yet.", notes[late[0]])

    def test_a_partial_fill_uses_the_filled_size_and_the_net_premium(self):
        partial = {"filled_size": 2.0, "net_usd": 17.0, "premium_usd": 18.0, "fee_usd": 1.0}
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0), "fates": ["executed"],
                 "answers": {"open": partial}, "state0": {**FUNDED, "ready": True},
                 "script": {1: {"positions": [short(0, size=2.0, cost=18.0)], "free": 2800, "locked": 2200},
                            2: {"t0": friday(0) + 600 - 2 * TICK, "positions": [], "free": 4900, "locked": 0,
                                "settle": {option(0): "1050"}}}}
        notes, _, _ = put_income(world, 3)
        self.assertEqual(notes[0], "Week 1: sold 2 ETH $1,100 put, expiring Fri 4 Dec 08:00 UTC, for $17 after $1 in "
                                   "fees. If ETH ends below $1,100 you pay the difference in cash. Only 2 of the "
                                   "4.54 asked for filled.")
        self.assertIn("You paid $100 in cash (2 ETH x $50); after the $17 premium, this week is -$83.", notes[1])
        self.assertEqual(world["state"]["pi"]["paid"], 100.0)

    def test_a_platform_fee_is_named_when_there_is_one(self):
        taxed = {**FILL, "platform_fee_usd": 0.35, "venue_fee_usd": 2.21}
        world = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0), "fates": ["executed"],
                 "answers": {"open": taxed}, "state0": {**FUNDED, "ready": True}}
        notes, _, _ = put_income(world, 1)
        self.assertIn("for $39.21 after $2.56 in fees (Derive's $2.21, Virtuals platform fee $0.35).", notes[0])

    def test_four_kept_weeks_give_a_yearly_pace_with_its_condition_in_the_summary(self):
        book = {"open": {}, "done": [], "premium": 200.0, "fees": 12.0, "paid": 0.0, "bought": 0.0, "kept": 4,
                "owed": 0, "closed": 0, "since": friday(0) - 28 * 86400}
        world = {"t0": friday(0), "free": 5200, "cash": 0, "fates": ["executed"], "state0": {
            **FUNDED, "ready": True, "pi": book}}
        notes, _, _ = put_income(world, 40, STOP=True)
        self.assertRegex(notes[-2], r"^4 weeks: 4 kept, 0 paid out\. Premium \$200, paid \$0, fees \$12: \+\$188, "
                                    r"about 49% a year at that pace\. ")

    def test_every_status_state_has_a_line_and_the_new_ones_fit_the_board(self):
        program = make_duty.read(make_duty.PROGRAM)
        self.assertEqual(set(re.findall(r'bevo\.status\("(\w+)"', program)), set(make_duty.STATUS))
        holding = make_duty.STATUS["holding"].format(count="Day 365", put="$100,000 put 25 Dec", pnl="-$12,345")
        waiting = make_duty.STATUS["on_hold"].format(why="no tradeable quote", retry="08:25")
        self.assertEqual(waiting, "On hold: no tradeable quote · retry 08:25")
        for line in (holding, waiting, make_duty.STATUS["holding"], make_duty.STATUS["on_hold"]):
            self.assertLessEqual(len(line), 46, line)

    def test_no_program_parses_a_commands_output_or_gives_status_a_next_keyword(self):
        for risk in ("conservative", "aggressive"):
            with self.subTest(risk=risk):
                text = make_duty.read(make_duty.PROGRAM) + make_duty.PUT_INCOME
                self.assertNotIn("subprocess", text)
                self.assertEqual(re.findall(r"json\.loads\((?!os\.environ)[^)]*", text), [])
                self.assertEqual(re.findall(r"bevo\.status\([^)]*\bnext=", text), [])

    def test_its_holding_line_shows_the_week_put_and_result(self):
        world = {"t0": friday(0) - 3 * 86400, "free": 54, "cash": 0, "locked": 4994,
                 "positions": [short(0, pnl=-12.4)], "state0": seeded(0), "fates": []}
        _, statuses, _ = put_income(world, 2)
        self.assertEqual(statuses, ["holding", "holding"])
        self.assertEqual(world["values"][0]["count"], "Wk 1 of 13")
        self.assertEqual(make_duty.STATUS["holding"], "{count} · {put} · {pnl}")

    def daily_world(self, **more):
        return {"t0": friday(0) - 6 * 86400, "free": None, "cash": 5100, "quote": offer(0), "fates": ["executed"],
                "answers": {"open": FILL}, **more}

    def test_a_daily_roll_quotes_on_it_and_words_each_note_by_the_day(self):
        world = self.daily_world(script={4: {"positions": [short(0)], "free": 54, "locked": 4994}})
        notes, statuses, commands = put_income(world, 8, ROLL="daily", ROLLS=90)
        self.assertIn("--collateral 5049.00 --roll daily --otm-pct 10 --max-delta 0.1", world["quotes"][0])
        self.assertTrue(notes[1].startswith("Day 1: sold 4.54 ETH $1,100 put, expiring Fri 4 Dec 08:00 UTC"), notes[1])
        self.assertEqual(next(v["count"] for v in world["values"] if "count" in v), "Day 1 of 90")

    def test_a_daily_put_kept_or_assigned_and_a_daily_hold_say_day_and_today(self):
        world = {"t0": friday(0) + 600, "free": 4821, "cash": 0, "locked": 0, "positions": [], "state0": seeded(0),
                 "settle": {option(0): "1480"}, "quote": offer(1), "fates": []}
        notes, _, _ = put_income(world, 2, ROLL="daily", ROLLS=90)
        self.assertIn("Day 1: ETH settled at $1,480, above your $1,100 put. You kept $39.21. So far: +$39.21 on "
                      "$5,000 (1 of 1 days kept). The next put sells in about 10 minutes.", notes)
        world = {"t0": friday(0) + 600, "free": 4821, "cash": 0, "locked": 0, "positions": [], "state0": seeded(0),
                 "settle": {option(0): "1050"}, "quote": offer(1), "fates": []}
        notes, _, _ = put_income(world, 2, ROLL="daily", ROLLS=90)
        self.assertIn("Day 1: ETH settled at $1,050, under your $1,100 put. You paid $227 in cash (4.54 ETH x $50); "
                      "after the $39.21 premium, today's put is -$187.79. So far: -$187.79. Derive settles in cash: "
                      "you hold USDC, not ETH. Loss limit $500; the next put sells with $4,812.21.", notes)
        held = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0, apr=6.0),
                "state0": {**FUNDED, "ready": True}, "fates": []}
        notes, _, _ = put_income(held, 2, ROLL="daily", ROLLS=90)
        self.assertEqual(notes, ["Today's put is on hold: the rule's put pays 6% a year, under the 8% floor. "
                                 "Nothing is locked; I keep checking and sell when it pays more."])

    def test_a_monthly_roll_words_each_note_by_the_month(self):
        world = self.daily_world(script={4: {"positions": [short(0)], "free": 54, "locked": 4994}})
        notes, _, _ = put_income(world, 8, ROLL="monthly", ROLLS=4)
        self.assertIn("--roll monthly", world["quotes"][0])
        self.assertTrue(notes[1].startswith("Month 1: sold 4.54 ETH"), notes[1])
        self.assertEqual(next(v["count"] for v in world["values"] if "count" in v), "Mo 1 of 4")
        done = {"t0": friday(0) + 600, "free": 4821, "cash": 0, "locked": 0, "positions": [], "state0": seeded(0),
                "settle": {option(0): "1480"}, "quote": offer(1), "fates": []}
        notes, _, _ = put_income(done, 2, ROLL="monthly", ROLLS=4)
        self.assertIn("Month 1: ETH settled at $1,480, above your $1,100 put. You kept $39.21. So far: +$39.21 on "
                      "$5,000 (1 of 1 months kept).", notes[0])
        held = {"t0": friday(0) - 6 * 86400, "free": 5000, "cash": 0, "quote": offer(0, apr=6.0),
                "state0": {**FUNDED, "ready": True}, "fates": []}
        notes, _, _ = put_income(held, 1, ROLL="monthly", ROLLS=4)
        self.assertTrue(notes[0].startswith("This month's put is on hold: "), notes[0])

    def test_a_long_run_keeps_the_board_line_short(self):
        world = {"t0": friday(0) - 3 * 86400, "free": 54, "cash": 0, "locked": 4994,
                 "positions": [short(0, pnl=-12.4)], "state0": {**seeded(0), "done": 365}, "fates": []}
        put_income(world, 1, ROLL="daily", ROLLS=365)
        self.assertEqual(world["values"][0]["count"], "Day 365")
        line = make_duty.STATUS["holding"].format(**world["values"][0])
        self.assertLessEqual(len(line), 46, line)
        worst = make_duty.STATUS["holding"].format(count="Day 99 of 99", put="$100,000 put 25 Dec", pnl="-$12,345")
        self.assertLessEqual(len(worst), 46, worst)

    def test_the_yearly_pace_waits_for_the_rolls_the_period_needs(self):
        def wrap(kept, roll):
            book = {"open": {}, "done": [], "premium": 200.0, "fees": 12.0, "paid": 0.0, "bought": 0.0, "kept": kept,
                    "owed": 0, "closed": 0, "since": friday(0) - 28 * 86400}
            world = {"t0": friday(0), "free": 5200, "cash": 0, "fates": ["executed"], "state0": {
                **FUNDED, "ready": True, "pi": book}}
            return put_income(world, 40, STOP=True, ROLL=roll, ROLLS=10)[0][-2]
        self.assertNotIn("a year", wrap(4, "daily"))
        self.assertTrue(wrap(4, "daily").startswith("4 days: 4 kept"))
        self.assertIn("a year at that pace", wrap(28, "daily"))
        self.assertTrue(wrap(28, "daily").startswith("28 days: 28 kept"))
        self.assertNotIn("a year", wrap(1, "monthly"))
        self.assertTrue(wrap(1, "monthly").startswith("1 month: 1 kept"))
        self.assertIn("a year at that pace", wrap(2, "monthly"))
        self.assertTrue(wrap(2, "monthly").startswith("2 months: 2 kept"))

    def test_closing_early_pauses_until_the_next_window_by_roll(self):
        def close(roll):
            world = {"t0": friday(0) - 3 * 86400, "free": 54, "cash": 0, "locked": 4994,
                     "positions": [short(0)], "state0": seeded(0), "fates": ["executed"],
                     "answers": {"close": {"total_cost_usd": 19.5}}}
            notes, _, _ = put_income(world, 2, ROLL=roll, ROLLS=13, CLOSE_INSTRUMENT=option(0), CLOSE_MAX_COST=20)
            return next(n for n in notes if n.startswith("Bought back"))
        tail = " No new put until %s 08:20 UTC unless you stop me."
        self.assertTrue(close("weekly").endswith(tail % "Friday"))
        self.assertTrue(close("monthly").endswith(tail % "Friday"))
        self.assertTrue(close("daily").endswith(tail % "Tuesday"))

    def test_its_rule_never_sends_a_note_or_a_status_itself(self):
        for banned in ("bevo.notify", "bevo.status", "bevo.done", "main wallet", "guaranteed", "low risk"):
            self.assertNotIn(banned, make_duty.PUT_INCOME)
        self.assertIsNone(re.search(r"\bsafe\b", make_duty.PUT_INCOME))


class OwnerClose(unittest.TestCase):
    NAME = "ETH-20261204-1500-P"

    def world(self, **more):
        return {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: False, "positions": [PUT | {"instrument": self.NAME}],
                "state0": FUNDED, **more}

    def test_a_custom_rule_closes_the_short_at_the_ceiling_and_it_is_no_trade(self):
        world = self.world(fates=["executed"], answers={"close": {"total_cost_usd": 19.5}})
        notes, _, commands = run(world, 4, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20)
        self.assertEqual(commands, ["derive.py close --instrument %s --size 3.33 --max-cost 20 "
                                    "--idempotency-key close:%s:0" % (self.NAME, self.NAME)])
        self.assertEqual(notes[0], "ETH puts: bought back %s." % self.NAME)
        world = self.world(sdk=True, copy=REPORT, fates=["executed"])
        run(world, 4, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20)
        self.assertEqual(world["reports"], [REPORT])
        self.assertNotIn("done", world["state"])
        self.assertEqual(world["state"]["closed"], [self.NAME])

    def test_the_status_says_it_is_closing_while_nobody_fills_it(self):
        world = self.world(fates=["dropped"] * 3)
        _, statuses, _ = run(world, 1, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20)
        self.assertEqual(statuses, ["closing"])

    def test_it_runs_while_the_duty_winds_down_and_before_the_finish(self):
        world = self.world(fates=["executed", "executed"], answers={"close": {"total_cost_usd": 19.5}})
        notes, _, commands = run(world, 3, STOP=True, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20, **HOME)
        self.assertTrue(commands[0].startswith("derive.py close"))

    def test_nobody_filling_it_is_said_once_and_tried_again_every_thirty_minutes(self):
        world = self.world(fates=["dropped"] * 3)
        notes, _, commands = run(world, 14, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20)
        self.assertEqual(world["cmd_ticks"], [0, 6, 12])
        self.assertEqual([c.rsplit(":", 1)[1] for c in commands], ["0", "1", "2"])
        self.assertEqual(count(notes, "nobody sold %s back at $20.00 or less yet" % self.NAME), 1)
        self.assertNotIn("closed", world["state"])

    def test_nothing_is_sent_for_an_instrument_that_is_not_held_or_a_missing_ceiling(self):
        _, _, commands = run(self.world(fates=["executed"]), 3, CLOSE_INSTRUMENT="ETH-20261211-1500-P",
                             CLOSE_MAX_COST=20)
        self.assertEqual(commands, [])
        _, _, commands = run(self.world(fates=["executed"]), 3, CLOSE_INSTRUMENT=self.NAME)
        self.assertEqual(commands, [])

    def test_an_unclear_close_is_counted_and_never_sent_again(self):
        world = self.world(fates=["unknown"])
        notes, _, commands = run(world, 4, CLOSE_INSTRUMENT=self.NAME, CLOSE_MAX_COST=20)
        self.assertEqual(len(commands), 1)
        self.assertEqual(count(notes, "may have gone through"), 1)


class RuleHooks(unittest.TestCase):
    def test_a_rule_without_hooks_behaves_as_before(self):
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"]}
        notes, statuses, _ = run(world, 3)
        self.assertEqual(count(notes, "Placing: sell a 0.5 ETH $1,500 put"), 1)
        self.assertEqual(count(notes, "done, sell a 0.5 ETH $1,500 put. Trade 1 of 1."), 1)
        self.assertNotIn("holding", statuses)
        self.assertNotIn("on_hold", statuses)

    def test_a_failing_observe_never_stops_the_duty(self):
        rule = PROGRAM_RULE + "\ndef observe():\n    raise RuntimeError('broken')\n"
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"]}
        notes, _, commands = run(world, 3, rule=rule)
        self.assertEqual(len(commands), 1)
        self.assertEqual(count(notes, "done,"), 1)

    def test_observe_notes_are_sent_every_run_including_the_wind_down(self):
        rule = PROGRAM_RULE + "\ndef observe():\n    return [('looking %d' % WORLD['tick'], 'p')]\n"
        world = {"free": 300, "cash": 0, "px": 1480, "met": lambda w: False, "fates": ["executed"]}
        notes, _, _ = run(world, 4, rule=rule, STOP=True, **HOME)
        self.assertEqual([n for n in notes if n.startswith("looking")], ["looking 0", "looking 1", "looking 2",
                                                                       "looking 3"][:count(notes, "looking")])
        self.assertGreaterEqual(count(notes, "looking"), 2)

    def test_receipt_words_the_note_after_a_fill(self):
        rule = PROGRAM_RULE + "\ndef receipt(argv, answer):\n    return 'custom %s %s' % (argv[0], answer['filled_size'])\n"
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"]}
        notes, _, _ = run(world, 3, rule=rule)
        self.assertIn("custom open 0.5", notes)
        self.assertEqual(count(notes, "done,"), 0)

    def test_a_failing_receipt_falls_back_to_the_standard_note(self):
        rule = PROGRAM_RULE + "\ndef receipt(argv, answer):\n    raise ValueError('no')\n"
        world = {"free": 1000, "cash": 0, "px": 1480, "met": lambda w: True, "fates": ["executed"]}
        notes, _, _ = run(world, 3, rule=rule)
        self.assertEqual(count(notes, "done, sell a 0.5 ETH $1,500 put. Trade 1 of 1."), 1)


class PartCollateralPreset(PutIncomePreset):
    def test_the_preset_writes_full_cover_when_none_is_named(self):
        args, _ = self.limits()
        code, answer, err = self.run_it("--risk", "conservative", *args)
        self.assertEqual(code, 0, err)
        params = json.loads(answer["duty_create"]["params"])
        self.assertEqual((params["COLLATERAL_PCT"], params["RISK"]), (100, "conservative"))
        self.assertNotIn("flagship", make_duty.read(answer["saved"]).lower())

    def test_a_share_is_custom_named_in_the_spec_and_passed_to_quote_and_open(self):
        args, _ = self.limits()
        base = ["--name", "Derive ETH put income", "--preset", "put-income", "--set-aside", "5000", "--need", "150",
                "--risk", "conservative", "--collateral-pct", "30", *args]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(base + ["--spec", "weekly puts, 30% collateral, I know Derive can close it out"])
        self.assertEqual(code, 0, err.getvalue())
        answer = json.loads(out.getvalue())
        params = json.loads(answer["duty_create"]["params"])
        self.assertEqual((params["COLLATERAL_PCT"], params["RISK"]), (30, "custom"))
        saved = make_duty.read(answer["saved"])
        self.assertIn('part = ["--collateral-pct", "%g" % PCT] if PCT < 100 else []', saved)
        self.assertIn('"--max-delta", "%g" % ODDS, *part)', saved)
        self.assertIn('"--max-collateral", "%g" % q["collateral"]["amount"], *part]', saved)
        code, _, err = self.run_it("--risk", "conservative", "--collateral-pct", "30", *args)
        self.assertEqual(code, 2)
        self.assertIn('"30%"', err)
        code, _, err = self.run_it("--risk", "conservative", "--collateral-pct", "0", *args)
        self.assertEqual(code, 2)

    def test_a_rule_of_its_own_must_pass_the_share_on_its_open(self):
        rule = os.path.join(self.home.name, "rule.py")
        with open(rule, "w") as f:
            f.write(RULE)
        base = ["--name", "ETH puts", "--spec", "sell a put at 40% collateral", "--wallet-label", "eth-puts",
                "--set-aside", "1000", "--need", "750", "--rule", rule]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = make_duty.main(base + ["--collateral-pct", "40"])
        self.assertEqual(code, 2)
        self.assertIn("without --collateral-pct", err.getvalue())
        with open(rule, "w") as f:
            f.write(RULE.replace('str(q["collateral"]["amount"])]', 'str(q["collateral"]["amount"]), "--collateral-pct", "40"]'))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = make_duty.main(base + ["--collateral-pct", "40"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(json.loads(out.getvalue())["duty_create"]["params"])["COLLATERAL_PCT"], 40)


class MarginWatch(unittest.TestCase):
    PART = {"COLLATERAL_PCT": 30, "RISK": "custom"}

    def held(self, **more):
        return {"t0": friday(0) - 3 * 86400, "free": 10, "cash": 0, "locked": 1498, "positions": [short(0)],
                "state0": seeded(0), "quote": offer(1), "spot": 2000, **more}

    def test_full_cover_reads_and_does_as_before(self):
        world = self.held()
        notes, statuses, commands = put_income(world, 3)
        self.assertTrue(all("--collateral-pct" not in r for r in world["reads"]))
        self.assertNotIn("margin_low", statuses)

    def test_under_derives_margin_it_says_so_once_and_never_funds_itself(self):
        world = self.held(margin={"usdc": 1500, "marginHeadroomUsd": -40.0, "underLiquidation": False})
        notes, statuses, commands = put_income(world, 4, **self.PART)
        self.assertTrue(all(r[r.index("--collateral-pct") + 1] == "30" for r in world["reads"]))
        self.assertEqual(count(notes, "under Derive's margin"), 1)
        self.assertIn("Top it up by $810", next(n for n in notes if "under Derive's margin" in n))
        self.assertIn("margin_low", statuses)
        self.assertEqual(commands, [])
        world["margin"]["marginHeadroomUsd"] = 5.0
        put_income(world, 1, keep=True, **self.PART)
        world["margin"]["marginHeadroomUsd"] = -40.0
        notes, _, _ = put_income(world, 1, keep=True, **self.PART)
        self.assertEqual(count(notes, "under Derive's margin"), 1)

    def test_an_unread_margin_with_a_put_open_is_said_once_and_trades_nothing(self):
        world = self.held(margin={"usdc": 1500})
        notes, statuses, commands = put_income(world, 3, **self.PART)
        self.assertEqual(count(notes, "did not give its margin"), 1)
        self.assertEqual(opens(commands), [])

    def test_a_close_out_is_said_once_then_it_finishes_and_never_settles_it(self):
        world = self.held(margin={"usdc": 1500, "marginHeadroomUsd": 50.0, "underLiquidation": False},
                          fates=["executed"], settle={option(0): "1480"},
                          liquidations=[{"subaccountId": 1, "instruments": [option(0)], "at": friday(0) - 86400}],
                          script={2: {"positions": [], "free": 1300, "locked": 0},
                                  4: {"t0": friday(0) + 3600 - 4 * TICK}})
        notes, statuses, commands = put_income(world, 9, **self.PART)
        self.assertEqual(count(notes, "closed out"), 1)
        self.assertIn("closed_out", statuses)
        self.assertEqual(kinds(commands)[:1], ["withdraw"])
        self.assertEqual(opens(commands), [])
        self.assertEqual(count(notes, "settled at"), 0)
        self.assertEqual(world["state"]["pi"]["closed_out"], 1)
        self.assertNotIn(option(0), world["state"]["pi"]["open"])
        self.assertIn("liquidation record names it", next(n for n in notes if "closed out" in n))

    def test_derive_s_liquidation_flag_alone_is_a_close_out(self):
        world = self.held(margin={"usdc": 1500, "marginHeadroomUsd": -50.0, "underLiquidation": True},
                          fates=["executed"])
        notes, statuses, commands = put_income(world, 3, **self.PART)
        self.assertEqual(count(notes, "closed out"), 1)
        self.assertIn("closed_out", statuses)
        self.assertNotIn("liquidation_reads", world)

    def test_a_put_bought_back_from_chat_is_never_a_close_out_and_the_duty_keeps_running(self):
        world = self.held(margin={"usdc": 1500, "marginHeadroomUsd": 50.0, "underLiquidation": False},
                          settle={option(0): "1480"}, liquidations=[],
                          script={2: {"positions": [], "free": 5000, "locked": 0},
                                  4: {"t0": friday(0) + 3600 - 4 * TICK}})
        notes, statuses, commands = put_income(world, 9, **self.PART)
        self.assertEqual(count(notes, "on margin before it expired"), 0)
        self.assertEqual(count(notes, "bought back outside this duty"), 1)
        self.assertIn("not closed out by Derive. It keeps running", next(n for n in notes if "outside" in n))
        self.assertNotIn("closed_out", statuses)
        self.assertNotIn("closed_out", world["state"])
        self.assertNotIn("finishing", world["state"])
        self.assertNotIn("withdraw", kinds(commands))
        self.assertNotIn("DONE", notes)
        self.assertEqual(count(notes, "settled at"), 0)
        self.assertEqual((world["state"]["pi"]["closed_out"], world["state"]["pi"]["closed"]), (0, 1))
        self.assertNotIn(option(0), world["state"]["pi"]["open"])
        self.assertEqual(len(world["liquidation_reads"]), 1)

    def test_derive_s_record_unread_holds_with_one_note_and_never_finishes(self):
        world = self.held(margin={"usdc": 1500, "marginHeadroomUsd": 50.0, "underLiquidation": False},
                          script={2: {"positions": [], "free": 5000, "locked": 0}})
        notes, statuses, commands = put_income(world, 6, **self.PART)
        self.assertEqual(count(notes, "liquidation record could not be read"), 1)
        self.assertNotIn("closed_out", statuses)
        self.assertNotIn("finishing", world["state"])
        self.assertEqual(commands, [])
        self.assertGreaterEqual(len(world["liquidation_reads"]), 2)
        self.assertIn(option(0), world["state"]["pi"]["open"])
        world["liquidations"] = []
        notes, statuses, commands = put_income(world, 1, keep=True, **self.PART)
        self.assertEqual(count(notes, "bought back outside this duty"), 1)
        self.assertNotIn("finishing", world["state"])
        self.assertNotIn(option(0), world["state"]["pi"]["open"])


@unittest.skipUnless(os.environ.get("DERIVE_LIVE") == "1", "DERIVE_LIVE=1 reads Derive's public API")
class PutIncomeLiveReads(unittest.TestCase):
    def read(self, *args):
        run_ = subprocess.run([sys.executable, os.path.join(SCRIPTS, "derive.py"), *args], capture_output=True,
                              text=True, timeout=120)
        if run_.returncode == 1 and "lists no strike" in run_.stderr:
            self.skipTest(run_.stderr.strip())
        self.assertEqual(run_.returncode, 0, run_.stderr)
        return json.loads(run_.stdout)

    def test_each_version_quotes_a_weekly_put_by_its_own_numbers(self):
        import quote
        for risk, table in quote.STRATEGIES.items():
            q = self.read("quote", "--product", "cash_secured_put", "--underlying", "ETH", "--collateral", "5000",
                          "--risk", risk)
            self.assertEqual(q["strategy"]["risk"], risk)
            self.assertGreaterEqual(q["pct_otm"], table["min_below_pct"] - 0.01)
            self.assertLessEqual(abs(q["delta"]), table["max_delta"])
            self.assertIsInstance(q["strategy"]["below_floor"], bool)

    def test_the_reads_the_rule_makes_answer_in_the_shapes_it_expects(self):
        name = self.read("minimum", "--underlying", "ETH", "--risk", "conservative")["instrument"]
        self.assertGreater(float(self.read("ticker", "--instrument", name)["index"]), 0)
        self.assertIn("price", self.read("settlement", "--instrument", name))

if __name__ == "__main__":
    unittest.main()
