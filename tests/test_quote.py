"""`scripts/quote.py`, offline: a poor price warns, a very poor one is a safeguard the owner may
waive, only the venue's own limits refuse outright, and every Derive quote carries the
Virtuals platform fee the skill sets (derive.py PLATFORM_FEE_RATE).
"""
import contextlib
import datetime
import io
import json
import os
import pathlib
import sys
import time
import types
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"


def helper(name):
    mod = types.ModuleType(name)
    path = SCRIPTS / ("%s.py" % name)
    mod.__file__ = str(path)
    exec(compile(path.read_text(), str(path), "exec"), mod.__dict__)
    return mod


def inst(name, strike, minimum, step):
    return {"instrument_name": name, "minimum_amount": minimum, "amount_step": step,
            "base_fee": "0.5", "taker_fee_rate": "0.0003", "mark_price_fee_rate_cap": "0.125",
            "option_details": {"strike": strike, "expiry": 0, "option_type": "P"}}


def ticker(index, bid, bid_sz, ask, ask_sz, mark):
    return {"I": index, "b": bid, "B": bid_sz, "a": ask, "A": ask_sz, "M": mark,
            "option_pricing": {"bi": 0.7, "ai": 0.8, "i": 0.75, "d": -0.2}}


NVDA_150 = (inst("NVDA-20261125-150-P", 150, 1, 1), ticker(161.16, 2.74, 14, 3.84, 36, 3.26))


class DeriveQuoteTest(unittest.TestCase):
    def setUp(self):
        self.q = helper("quote")
        self.expiry = int(time.time()) + 30 * 86400

    def chain(self, i, t):
        self.q.load_chain = lambda *a, **k: (self.expiry, [i], {i["instrument_name"]: t})

    def test_a_bid_thinner_than_the_note_only_warns(self):
        # BTC, 2026-11-11: the best bid fell to 0.01 under a 0.01538 note at the same price.
        self.chain(inst("BTC-20261225-65000-P", 65000, 0.01, 0.00001),
                   ticker(73609, 999, 0.01, 1100, 2, 1034))
        q = self.q.build_quote("cash_secured_put", "BTC", 1000, strike=65000)
        self.assertTrue(q["tradeable"])
        self.assertEqual((q["reasons"], q["safeguards"]), ([], []))
        self.assertIn("the best bid is only 0.01 contracts and this note is 0.01538 - "
                      "it may fill part-way", q["warnings"])

    def test_a_thin_or_wide_book_carries_the_rfq_offer(self):
        self.chain(inst("BTC-20261225-65000-P", 65000, 0.01, 0.00001),
                   ticker(73609, 999, 0.01, 1100, 2, 1034))
        thin = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "BTC", 1000, strike=65000))
        self.assertEqual(thin["rfq_offer"], self.q.RFQ_OFFER)
        self.chain(inst("ZEC-20261127-900-P", 900, 1, 0.1), ticker(975.1, 47.6, 42.1, 70, 5, 57.2))
        wide = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "ZEC", 1000, strike=900))
        self.assertIn("rfq_offer", wide)
        self.chain(inst("ZEC-20261204-800-P", 800, 1, 0.1), ticker(975, 72, 40, 110, 5, 100))
        held = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "ZEC", 1600, strike=800))
        self.assertTrue(held["waivable"])
        self.assertIn("rfq_offer", held)

    def test_no_rfq_offer_for_a_clean_quote_the_smallest_order_or_a_refusal(self):
        # Fees alone are not a reason to ask the makers.
        self.chain(*NVDA_150)
        fees = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "NVDA", 296, strike=150))
        self.assertTrue(fees["warnings"])
        self.assertNotIn("rfq_offer", fees)
        self.chain(inst("ETH-20261225-1500-P", 1500, 0.1, 0.01), ticker(1750, 40, 50, 41, 50, 40.5))
        clean = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "ETH", 3000, strike=1500))
        self.assertEqual((clean["warnings"], clean["safeguards"]), ([], []))
        self.assertNotIn("rfq_offer", clean)
        # One contract of a wide market: the smallest order, which makers may not quote.
        self.chain(inst("ZEC-20261127-900-P", 900, 1, 0.1), ticker(975.1, 47.6, 42.1, 70, 5, 57.2))
        smallest = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "ZEC", 900, strike=900))
        self.assertEqual(smallest["size"], smallest["min_size"])
        self.assertTrue(any("wide" in w for w in smallest["warnings"]))
        self.assertNotIn("rfq_offer", smallest)
        self.chain(inst("ZEC-20261127-900-P", 900, 1, 0.1), ticker(975.1, 0, 0, 70, 5, 57.2))
        refused = self.q.offer_rfq(self.q.build_quote("cash_secured_put", "ZEC", 1000, strike=900))
        self.assertTrue(refused["reasons"])
        self.assertNotIn("rfq_offer", refused)

    def test_one_nvda_contract_warns_on_fees_and_leaves_a_small_spread_alone(self):
        # NVDA, 2026-11-16: 16% of the value is only $0.52 on one contract; fees are 20%.
        self.chain(*NVDA_150)
        q = self.q.build_quote("cash_secured_put", "NVDA", 296, strike=150)
        self.assertTrue(q["tradeable"])
        self.assertEqual(q["safeguards"], [])
        self.assertEqual(q["warnings"], ["fees are 20% of the premium: a bigger ticket or a "
                                         "longer tenor keeps more of it"])

    def test_a_spread_between_the_two_figures_warns(self):
        # ZEC, 2026-11-11: the 27 Nov $900 put gave up 17% of its value.
        self.chain(inst("ZEC-20261127-900-P", 900, 1, 0.1), ticker(975.1, 47.6, 42.1, 70, 5, 57.2))
        q = self.q.build_quote("cash_secured_put", "ZEC", 1000, strike=900)
        self.assertTrue(q["tradeable"])
        self.assertEqual(q["warnings"], ["the market is wide: selling here hands over 17% of the "
                                         "option's value ($10.56)"])

    def test_a_spread_past_the_safeguard_holds_until_waived(self):
        self.chain(inst("ZEC-20261204-800-P", 800, 1, 0.1), ticker(975, 72, 40, 110, 5, 100))
        q = self.q.build_quote("cash_secured_put", "ZEC", 800, strike=800)
        self.assertFalse(q["tradeable"])
        self.assertTrue(q["waivable"])
        self.assertEqual(q["reasons"], [])
        self.assertEqual(q["safeguards"], [{
            "id": "spread", "waived": False,
            "text": "the market is wide: selling here hands over 28% of the option's value "
                    "($28.00) (safeguard: 20%)"}])
        self.assertNotIn("waive", q)

        q = self.q.build_quote("cash_secured_put", "ZEC", 800, strike=800, waived=("spread",))
        self.assertTrue(q["tradeable"])
        self.assertFalse(q["waivable"])
        self.assertTrue(q["safeguards"][0]["waived"])
        self.assertEqual(q["waive"], "spread")

    def test_fees_past_the_safeguard_hold_until_waived(self):
        # The NVDA $140 put: one contract bids $0.87 and the base fee alone is $0.50.
        self.chain(inst("NVDA-20261125-140-P", 140, 1, 1), ticker(161.16, 0.87, 4, 1.78, 32, 1.31))
        q = self.q.build_quote("cash_secured_put", "NVDA", 140, strike=140)
        self.assertEqual([s["id"] for s in q["safeguards"]], ["fees"])
        self.assertTrue(q["waivable"])
        self.assertIn("the premium is only $0.87", q["warnings"])
        q = self.q.build_quote("cash_secured_put", "NVDA", 140, strike=140, waived=("fees", "spread"))
        self.assertTrue(q["tradeable"])
        self.assertEqual(q["waive"], "fees")

    def test_the_fee_guard_defaults_to_thirty_percent_and_an_env_fraction_overrides_it(self):
        for given, expected in ((None, 0.30), ("0.9", 0.9), ("1", 1.0), ("0", 0.30), ("1.5", 0.30), ("-0.2", 0.30),
                                ("abc", 0.30), ("nan", 0.30), ("", 0.30)):
            env = {} if given is None else {"DERIVE_FEE_GUARD_SHARE": given}
            with mock.patch.dict(os.environ, env, clear=False):
                if given is None:
                    os.environ.pop("DERIVE_FEE_GUARD_SHARE", None)
                self.assertEqual(self.q.fee_guard_share(), expected, given)
        self.chain(inst("NVDA-20261125-140-P", 140, 1, 1), ticker(161.16, 0.87, 4, 1.78, 32, 1.31))
        with mock.patch.dict(os.environ, {"DERIVE_FEE_GUARD_SHARE": "1"}):
            q = self.q.build_quote("cash_secured_put", "NVDA", 140, strike=140)
        self.assertEqual(q["safeguards"], [])

    def test_the_venue_minimum_and_no_bid_refuse_and_cannot_be_waived(self):
        self.chain(*NVDA_150)
        q = self.q.build_quote("cash_secured_put", "NVDA", 100, strike=150, waived=("spread", "fees"))
        self.assertFalse(q["tradeable"])
        self.assertFalse(q["waivable"])
        self.assertTrue(q["reasons"][0].startswith("collateral too small"))
        self.chain(inst("NVDA-20261125-200-P", 200, 1, 1), ticker(161.16, 0, 0, 0, 0, 39.15))
        q = self.q.build_quote("cash_secured_put", "NVDA", 400, strike=200, waived=("spread",))
        self.assertFalse(q["tradeable"])
        self.assertFalse(q["waivable"])
        self.assertTrue(q["reasons"][0].startswith("no live bid"))

    def test_a_buyer_hears_the_spread_too(self):
        self.chain(*NVDA_150)
        q = self.q.build_buy_quote("put", "NVDA", budget_usd=50, strike=150)
        self.assertTrue(q["tradeable"])
        self.assertIn("the market is wide: you would be paying 18% over fair value ($6.96)", q["warnings"])

    def test_the_command_line_names_only_known_safeguards(self):
        self.assertEqual(self.q.safeguard_list("Spread,fees"), ("spread", "fees"))
        with self.assertRaises(Exception):
            self.q.safeguard_list("depth")


def minimum_inst(strike, minimum):
    return {"instrument_name": "HYPE-20261127-%s-P" % strike, "minimum_amount": minimum,
            "amount_step": 1, "option_details": {"strike": strike, "expiry": 0}}


class MinimumTest(unittest.TestCase):
    """`quote.py minimum`: the smallest put on Derive, against a fixed chain."""

    def setUp(self):
        self.q = helper("quote")
        self.expiry = int(time.time()) + 25 * 86400
        chain = [minimum_inst(50, 10), minimum_inst(80, 10), minimum_inst(82.5, 10)]
        tickers = {i["instrument_name"]: {"I": 88.0} for i in chain}
        self.q.load_chain = lambda *a, **k: (self.expiry, chain, tickers)

    def test_the_rule_strike_and_the_lowest(self):
        m = self.q.build_minimum("hype")
        self.assertEqual((m["instrument"], m["min_size"], m["min_collateral_usd"]),
                         ("HYPE-20261127-80-P", 10, 800))
        self.assertEqual(m["lowest_strike"], {"instrument": "HYPE-20261127-50-P", "strike": 50,
                                              "min_size": 10, "min_collateral_usd": 500})
        self.assertEqual((m["venue"], m["settlement"], m["underlying"]), ("derive", "cash", "HYPE"))
        self.assertNotIn("net_premium_usd", m)
        self.assertNotIn("apr_pct", m)

    def test_a_named_strike(self):
        m = self.q.build_minimum("HYPE", strike=82.5)
        self.assertEqual(m["min_collateral_usd"], 825)

    def test_at_the_lowest_strike_it_is_not_repeated(self):
        self.assertIsNone(self.q.build_minimum("HYPE", strike=50)["lowest_strike"])


RISK_EXPIRY = 1797580800
RISK_ROWS = ((1450, 0.35), (1400, 0.25), (1350, 0.18), (1300, 0.14), (1250, 0.12),
             (1200, 0.11), (1150, 0.105), (1100, 0.09), (1050, 0.06))


def risk_helper(bid):
    mod = helper("quote")
    names = {k: "ETH-20261218-%d-P" % k for k, _ in RISK_ROWS}
    chain = [inst(names[k], k, 0.01, 0.01) for k, _ in RISK_ROWS]
    tickers = {names[k]: {"I": 1500, "b": bid, "B": 50, "a": bid * 1.1, "A": 50, "M": bid * 1.05,
                          "option_pricing": {"bi": 0.6, "ai": 0.7, "i": 0.65, "d": -d}}
               for k, d in RISK_ROWS}
    mod.load_chain = lambda *a, **k: (RISK_EXPIRY, chain, tickers)
    mod.platform_rate = lambda: 0.0
    mod.time = types.SimpleNamespace(time=lambda: RISK_EXPIRY - 9 * 86400)
    return mod


PUT_ARGS = ("quote", "--product", "cash_secured_put", "--underlying", "ETH", "--collateral", "5000")


def run_cli(h, *argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["quote.py", *argv]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            h.main()
            code = 0
        except SystemExit as exc:
            code = exc.code
    return code, (json.loads(out.getvalue()) if code == 0 else None), err.getvalue()


class StrategyRiskTest(unittest.TestCase):
    def test_the_table_holds_both_versions(self):
        table = helper("quote").STRATEGIES
        self.assertEqual(table["conservative"], {"tenor": "weekly", "min_below_pct": 10, "max_delta": 0.10,
                                                 "min_apr_pct": 8, "max_loss_share": 0.10})
        self.assertEqual(table["aggressive"], {"tenor": "weekly", "min_below_pct": 4, "max_delta": 0.30,
                                               "min_apr_pct": 15, "max_loss_share": 0.20})

    def test_risk_expands_to_the_versions_strike_rule(self):
        h = risk_helper(30)
        for risk, strike in (("conservative", 1100), ("aggressive", 1400)):
            code, q, err = run_cli(h, *PUT_ARGS, "--risk", risk)
            self.assertEqual(code, 0, err)
            self.assertEqual(q["instrument"], "ETH-20261218-%d-P" % strike)
            self.assertEqual(q["strategy"], {
                "name": "put-income", "risk": risk, "based_on": risk, "tenor": "weekly", "roll": "weekly",
                "min_below_pct": h.STRATEGIES[risk]["min_below_pct"],
                "max_delta": h.STRATEGIES[risk]["max_delta"],
                "min_apr_pct": h.STRATEGIES[risk]["min_apr_pct"], "below_floor": False})
            self.assertTrue(q["tradeable"])

    def test_without_risk_a_quote_has_no_strategy(self):
        code, q, _ = run_cli(risk_helper(30), *PUT_ARGS, "--tenor", "weekly", "--otm-pct", "10")
        self.assertEqual(code, 0)
        self.assertNotIn("strategy", q)

    def test_risk_with_any_rule_flag_exits_2(self):
        h = risk_helper(30)
        for flag in (("--tenor", "weekly"), ("--otm-pct", "10"), ("--delta", "0.2"), ("--strike", "1100")):
            code, _, err = run_cli(h, *PUT_ARGS, "--risk", "conservative", *flag)
            self.assertEqual(code, 2, flag)
            self.assertIn("--risk", err)
            self.assertIn(flag[0], err)
        code, _, err = run_cli(h, "quote", "--side", "buy", "--product", "put", "--underlying", "ETH",
                               "--size", "1", "--risk", "conservative")
        self.assertEqual(code, 2)
        self.assertIn("--risk", err)

    def test_below_floor_follows_the_net_yearly_rate(self):
        thin = run_cli(risk_helper(0.5), *PUT_ARGS, "--risk", "conservative")[1]
        self.assertLess(thin["apr_pct"], 8)
        self.assertTrue(thin["strategy"]["below_floor"])
        rich = run_cli(risk_helper(30), *PUT_ARGS, "--risk", "aggressive")[1]
        self.assertGreater(rich["apr_pct"], 15)
        self.assertFalse(rich["strategy"]["below_floor"])

    def test_the_floor_never_changes_what_is_tradeable(self):
        h = risk_helper(30)
        plain = run_cli(h, *PUT_ARGS, "--tenor", "weekly", "--otm-pct", "10", "--max-delta", "0.1")[1]
        risky = run_cli(h, *PUT_ARGS, "--risk", "conservative")[1]
        for key in ("tradeable", "reasons", "safeguards", "instrument", "size"):
            self.assertEqual(plain[key], risky[key], key)

    def test_own_limits_replace_only_the_versions_numbers_they_name(self):
        h = risk_helper(30)
        code, q, err = run_cli(h, *PUT_ARGS, "--risk", "aggressive", "--min-below-pct", "7")
        self.assertEqual(code, 0, err)
        self.assertEqual(q["instrument"], "ETH-20261218-1350-P")
        self.assertEqual(q["strategy"], {
            "name": "put-income", "risk": "custom", "based_on": "aggressive", "tenor": "weekly", "roll": "weekly",
            "min_below_pct": 7, "max_delta": 0.30, "min_apr_pct": 15, "below_floor": False})
        code, q, err = run_cli(h, *PUT_ARGS, "--risk", "conservative", "--max-delta", "0.2",
                               "--min-apr-pct", "12")
        self.assertEqual(code, 0, err)
        self.assertEqual((q["strategy"]["risk"], q["strategy"]["min_below_pct"], q["strategy"]["max_delta"],
                          q["strategy"]["min_apr_pct"]), ("custom", 10, 0.2, 12))

    def test_own_limits_equal_to_the_versions_keep_its_name(self):
        code, q, err = run_cli(risk_helper(30), *PUT_ARGS, "--risk", "aggressive", "--min-below-pct", "4",
                               "--max-delta", "0.3", "--min-apr-pct", "15")
        self.assertEqual(code, 0, err)
        self.assertEqual(q["strategy"]["risk"], "aggressive")

    def test_own_limits_outside_their_bounds_exit_2(self):
        h = risk_helper(30)
        for flag, why in ((("--min-below-pct", "0"), "1% to 25%"), (("--min-below-pct", "30"), "1% to 25%"),
                          (("--max-delta", "0.01"), "0.05 to 0.45"), (("--max-delta", "0.6"), "0.05 to 0.45"),
                          (("--min-apr-pct", "0"), "1% to 100%"), (("--min-apr-pct", "150"), "1% to 100%"),
                          (("--min-below-pct", "nan"), "1% to 25%")):
            code, _, err = run_cli(h, *PUT_ARGS, "--risk", "aggressive", *flag)
            self.assertEqual(code, 2, flag)
            self.assertIn(why, err)
        for argv in ((*PUT_ARGS, "--tenor", "weekly", "--min-below-pct", "7"),
                     (*PUT_ARGS, "--tenor", "weekly", "--min-apr-pct", "12"),
                     ("minimum", "--underlying", "ETH", "--max-delta", "0.2")):
            code, _, err = run_cli(h, *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("--risk", err)

    def test_own_limits_no_put_fits_is_refused_saying_so(self):
        h = risk_helper(30)
        with self.assertRaisesRegex(h.VenueError, "no strike .* delta of 0.05"):
            run_cli(h, *PUT_ARGS, "--risk", "aggressive", "--max-delta", "0.05")

    def test_minimum_takes_risk_too(self):
        h = risk_helper(30)
        code, m, err = run_cli(h, "minimum", "--underlying", "ETH", "--risk", "conservative")
        self.assertEqual(code, 0, err)
        self.assertEqual(m["instrument"], "ETH-20261218-1100-P")
        self.assertEqual(run_cli(h, "minimum", "--underlying", "ETH", "--risk", "aggressive")[1]["strike"], 1400)
        for flag in (("--tenor", "weekly"), ("--strike", "1100")):
            code, _, err = run_cli(h, "minimum", "--underlying", "ETH", "--risk", "aggressive", *flag)
            self.assertEqual(code, 2, flag)
            self.assertIn("--risk", err)
        code, m, err = run_cli(h, "minimum", "--underlying", "ETH", "--risk", "aggressive", "--min-below-pct", "7")
        self.assertEqual(code, 0, err)
        self.assertEqual(m["strike"], 1350)


def at(year, month, day, hour=8, minute=0):
    return int(datetime.datetime(year, month, day, hour, minute, tzinfo=datetime.timezone.utc).timestamp())


def listed(*expiries):
    return [{"option_details": {"expiry": e}} for e in expiries]


class RollExpiryTest(unittest.TestCase):
    def setUp(self):
        self.q = helper("quote")
        self.fridays = listed(at(2026, 12, 11), at(2026, 12, 18), at(2026, 12, 25), at(2027, 1, 1), at(2027, 1, 8))
        self.days = listed(*[at(2026, 12, d) for d in range(10, 20)])

    def test_weekly_on_a_wednesday_takes_the_friday_after_next(self):
        now = at(2026, 12, 9, 12)
        self.assertEqual(self.q.pick_expiry(self.fridays, "weekly", now, roll="weekly"), at(2026, 12, 18))
        self.assertEqual(self.q.pick_expiry(self.fridays, "weekly", now), at(2026, 12, 18))

    def test_daily_at_the_sale_time_takes_tomorrow(self):
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", at(2026, 12, 9, 8, 20), roll="daily"),
                         at(2026, 12, 10))

    def test_daily_after_eight_in_the_evening_skips_tomorrow(self):
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", at(2026, 12, 9, 21), roll="daily"),
                         at(2026, 12, 11))
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", at(2026, 12, 9, 19), roll="daily"),
                         at(2026, 12, 10))
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", at(2026, 12, 9, 20), roll="daily"),
                         at(2026, 12, 10))

    def test_monthly_takes_the_friday_nearest_28_days_out(self):
        self.assertEqual(self.q.pick_expiry(self.fridays, "weekly", at(2026, 12, 9, 12), roll="monthly"),
                         at(2027, 1, 8))

    def test_a_roll_with_no_expiry_far_enough_out_is_refused(self):
        with self.assertRaisesRegex(self.q.VenueError, "no expiry at least 12 hours out"):
            self.q.pick_expiry(listed(at(2026, 12, 10)), "weekly", at(2026, 12, 9, 22), roll="daily")
        with self.assertRaisesRegex(self.q.VenueError, "no expiry at least 24 hours out"):
            self.q.pick_expiry(listed(at(2026, 12, 10)), "weekly", at(2026, 12, 9, 12), roll="weekly")

    def test_the_tenor_path_is_unchanged_without_a_roll(self):
        now = at(2026, 12, 9, 12)
        self.assertEqual(self.q.pick_expiry(self.fridays, "monthly", now), at(2027, 1, 1))
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", at(2026, 12, 9, 21)), at(2026, 12, 19))
        self.assertEqual(self.q.pick_expiry(self.days, "weekly", now, on="2026-12-12"), at(2026, 12, 12))

    def test_the_rule_defaults_to_the_versions_tenor_and_keeps_its_name_on_any_roll(self):
        h = self.q
        self.assertEqual(h.put_income_rule("conservative")["roll"], "weekly")
        for roll in ("daily", "weekly", "monthly"):
            rule = h.put_income_rule("aggressive", roll=roll)
            self.assertEqual((rule["roll"], rule["risk"], rule["tenor"]), (roll, "aggressive", "weekly"))
        with self.assertRaisesRegex(ValueError, "daily, weekly or monthly"):
            h.put_income_rule("conservative", roll="quarterly")


class RollCliTest(unittest.TestCase):
    def setUp(self):
        self.h = risk_helper(30)
        self.asked = []
        load = self.h.load_chain
        self.h.load_chain = lambda *a, **k: self.asked.append(a) or load(*a, **k)

    def test_risk_with_a_roll_quotes_on_it_and_keeps_the_version(self):
        code, q, err = run_cli(self.h, *PUT_ARGS, "--risk", "conservative", "--roll", "daily")
        self.assertEqual(code, 0, err)
        self.assertEqual((q["strategy"]["roll"], q["strategy"]["risk"], q["strategy"]["tenor"]),
                         ("daily", "conservative", "weekly"))
        self.assertEqual(self.asked[0][5], "daily")

    def test_risk_alone_rolls_weekly(self):
        code, q, err = run_cli(self.h, *PUT_ARGS, "--risk", "aggressive")
        self.assertEqual(code, 0, err)
        self.assertEqual((q["strategy"]["roll"], self.asked[0][5]), ("weekly", "weekly"))

    def test_a_roll_alone_goes_with_the_dutys_own_flags(self):
        code, q, err = run_cli(self.h, *PUT_ARGS, "--roll", "monthly", "--otm-pct", "10", "--max-delta", "0.1")
        self.assertEqual(code, 0, err)
        self.assertNotIn("strategy", q)
        self.assertEqual(self.asked[0][5], "monthly")

    def test_minimum_takes_a_roll(self):
        code, m, err = run_cli(self.h, "minimum", "--underlying", "ETH", "--roll", "daily")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asked[0][5], "daily")
        code, m, err = run_cli(self.h, "minimum", "--underlying", "ETH", "--risk", "conservative", "--roll", "monthly")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asked[1][5], "monthly")

    def test_a_roll_is_refused_with_a_tenor_or_an_expiry(self):
        for head in (PUT_ARGS, ("minimum", "--underlying", "ETH")):
            for flag in (("--tenor", "weekly"), ("--expiry", "2026-12-18")):
                code, _, err = run_cli(self.h, *head, "--roll", "daily", *flag)
                self.assertEqual(code, 2, (head[0], flag))
                self.assertIn("--roll", err)
                self.assertIn(flag[0], err)

    def test_a_roll_is_refused_unless_it_sells_a_cash_secured_put(self):
        for argv in (("quote", "--side", "buy", "--product", "put", "--underlying", "ETH", "--size", "1"),
                     ("quote", "--product", "covered_call", "--underlying", "ETH", "--collateral", "5000"),
                     ("quote", "--side", "close", "--instrument", "ETH-20261218-1100-P", "--size", "1")):
            code, _, err = run_cli(self.h, *argv, "--roll", "daily")
            self.assertEqual(code, 2, argv)
            self.assertIn("--roll", err)

    def test_a_quarterly_roll_is_not_a_choice(self):
        code, _, err = run_cli(self.h, *PUT_ARGS, "--roll", "quarterly")
        self.assertEqual(code, 2)
        self.assertIn("--roll", err)


SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "quote.py"

ETH_CALL = "ETH-20261204-1900-C"
INST = {
    "instrument_name": ETH_CALL, "is_active": True,
    "option_details": {"strike": "1900", "expiry": 4_000_000_000, "option_type": "C"},
    "amount_step": "0.01", "minimum_amount": "0.01",
    "base_fee": "0.5", "taker_fee_rate": "0.0003", "mark_price_fee_rate_cap": "0.125",
}
TICKER = {"b": "48", "B": "10", "a": "50", "A": "10", "M": "49", "I": "2000",
          "option_pricing": {"bi": "0.60", "ai": "0.62", "i": "0.61", "d": "0.5"}}


def fee_helper(rate):
    mod = types.ModuleType("quote")
    mod.__file__ = str(SCRIPT)
    exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), mod.__dict__)
    mod.active_options = lambda cur, t: [INST]
    mod.tickers_for = lambda cur, expiry: {ETH_CALL: TICKER}
    mod.time = types.SimpleNamespace(time=lambda: 3_990_000_000)
    mod.platform_rate = lambda: rate
    return mod


def run(h, *argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["quote.py", *argv]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            h.main()
            code = 0
        except SystemExit as exc:
            code = exc.code
        except Exception as exc:  # noqa: BLE001 - as __main__ reports it
            err.write("error: %s\n" % exc)
            code = 1
    return code, out.getvalue(), err.getvalue()


CLOSE = ("quote", "--side", "close", "--instrument", ETH_CALL, "--size", "1")


class PlatformFeeTest(unittest.TestCase):
    def quote(self, rate, *argv):
        code, out, err = run(fee_helper(rate), "quote", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out), None

    def test_the_rate_is_charged_on_top_of_derives_fee(self):
        q, _ = self.quote(0.005, *CLOSE[1:])
        self.assertEqual((q["fee_usd"], q["venue_fee_usd"], q["platform_fee_usd"]), (1.34, 1.1, 0.24))
        self.assertEqual(q["net_proceeds_usd"], 46.66)  # 48 - 1.10 - 0.24

    def test_zero_is_derives_fee_alone(self):
        q, _ = self.quote(0, *CLOSE[1:])
        # 0.5 + min(0.0003 x 2000, 0.125 x 49) = 1.10
        self.assertEqual((q["fee_usd"], q["venue_fee_usd"], q["platform_fee_usd"]), (1.1, 1.1, 0))
        self.assertEqual(q["net_proceeds_usd"], 46.9)

    def test_the_rate_is_the_one_derive_py_charges(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import derive
        mod = types.ModuleType("quote")
        mod.__file__ = str(SCRIPT)
        exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), mod.__dict__)
        self.assertEqual(mod.platform_rate(), derive.PLATFORM_FEE_RATE)
        with mock.patch.object(derive, "PLATFORM_FEE_RATE", 0.5):
            self.assertEqual(mod.platform_rate(), 0.0)

    def test_every_total_carries_it(self):
        back, _ = self.quote(0.005, "--side", "buyback", "--instrument", ETH_CALL,
                             "--size", "1", "--premium-received", "60")
        self.assertEqual((back["fee_usd"], back["platform_fee_usd"]), (1.35, 0.25))
        self.assertEqual(back["total_cost_usd"], 51.35)  # 50 + 1.10 + 0.25
        self.assertEqual(back["result_usd"], 8.65)

    def test_a_derive_quote_carries_the_order_managers_settings(self):
        buy, _ = self.quote(0, "--side", "buy", "--product", "call", "--underlying", "ETH",
                            "--size", "1", "--strike", "1900")
        # Worked, a buy may pay what the ordinary one may: its ceiling per contract, today's ask kept
        # as FILL_NOW_PRICE.
        self.assertEqual(buy["worked"], {
            "params": {"INSTRUMENT": ETH_CALL, "ACTION": "buy", "SIZE": 1.0, "WORST_PRICE": 52.5,
                       "FEE_USD": 1.1, "SIZE_STEP": 0.01, "MIN_SIZE": 0.01, "TICK_SIZE": 0.1,
                       "MAKER_FEE_RATE": 0.0001, "DERIVE_SCRIPTS": str(SCRIPTS), "FILL_NOW_PRICE": 50},
            "fund_usdc": 55, "at_mark_saves_usd": 1.0, "saves_up_to_usd": 1.9, "saves_up_to_pct": 3.8,
            "price_saves_usd": 1.0, "fee_saves_usd": 0.9, "ask_over_fair_pct": 2.0, "recommended": False})
        self.assertEqual(buy["route_question"], "Which route? A plain yes buys now from the order book, at the ask.")
        back, _ = self.quote(0, *CLOSE[1:])
        self.assertEqual((back["worked"]["params"]["ACTION"], back["worked"]["params"]["WORST_PRICE"],
                          back["worked"]["fund_usdc"], back["worked"]["at_mark_saves_usd"]),
                         ("close", 48.0, 0, 1.0))

    def test_the_parts_add_up_to_the_fee(self):
        h = fee_helper(0)
        h.PLATFORM["rate"] = 0.005
        for premium, venue in ((18.22, 0.704), (5.0, 0.6234), (77.6, 0.561685)):
            parts = h.fee_fields(venue, h.platform_fee(premium))
            self.assertAlmostEqual(parts["venue_fee_usd"] + parts["platform_fee_usd"], parts["fee_usd"], places=9)

    def test_a_budget_buys_less_once_the_platform_fee_is_counted(self):
        args = ("--side", "buy", "--product", "call", "--underlying", "ETH", "--budget", "53.66", "--strike", "1900")
        free, _ = self.quote(0, *args)
        paid, _ = self.quote(0.005, *args)
        self.assertEqual(free["platform_fee_usd"], 0)
        self.assertEqual((free["size"], paid["size"]), (1, 0.99))
        self.assertEqual(paid["total_cost_usd"], round(paid["premium_usd"] + paid["fee_usd"], 2))
        self.assertLessEqual(paid["max_cost_usd"], 53.66)

    def test_reads_that_price_nothing_never_ask(self):
        for argv in (("chain", "--underlying", "ETH"),
                     ("minimum", "--underlying", "ETH")):
            h = fee_helper(0.005)
            h.run_quote = lambda p, a: {}
            h.chain_rows = h.build_minimum = lambda *a, **k: {}
            run(h, *argv)
            self.assertEqual(h.PLATFORM["rate"], 0.0, argv)

    def test_there_is_no_flag(self):
        code, _, err = run(fee_helper(0), *CLOSE, "--platform-fee-rate", "0")
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments", err)



class MarketQuoteTest(unittest.TestCase):
    def quote(self, *argv, **ticker):
        h = fee_helper(0)
        h.tickers_for = lambda cur, expiry: {ETH_CALL: dict(TICKER, **ticker)}
        code, out, err = run(h, "quote", *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_a_close_floor_sits_under_what_the_bid_nets_at_the_fee_ceiling(self):
        q = self.quote(*CLOSE[1:])
        self.assertEqual(q["min_proceeds_usd"], 44.53)
        self.assertEqual(q["market"]["worst_price"], 43.2)
        self.assertEqual(q["market"]["worst_net_usd"], 42.1)

    def test_a_buy_and_a_buy_back_carry_the_market_ceiling(self):
        buy = ("--side", "buy", "--product", "call", "--underlying", "ETH", "--size", "1", "--strike", "1900")
        back = self.quote("--side", "buyback", "--instrument", ETH_CALL, "--size", "1")
        for q in (back, self.quote(*buy)):
            self.assertEqual((q["market"]["worst_price"], q["market"]["max_cost_usd"]), (55.0, 56.13))
        capped = self.quote(*buy[:-4], "--budget", "53.66", "--strike", "1900")
        self.assertEqual((capped["market"]["worst_price"], capped["market"]["max_cost_usd"]), (52.5, 53.66))

    def test_fees_that_take_the_whole_bid_are_a_safeguard_not_a_refusal(self):
        args = CLOSE[1:]
        q = self.quote(*args, b="0.4", M="0.5")
        self.assertEqual((q["reasons"], [s["id"] for s in q["safeguards"]]), ([], ["fees"]))
        self.assertIsNone(q["min_proceeds_usd"])
        self.assertFalse(q["tradeable"])
        q = self.quote(*args, "--waive", "fees", b="0.4", M="0.5")
        self.assertTrue(q["tradeable"])
        self.assertEqual(q["waive"], "fees")

    def test_the_suggested_floor_is_one_the_book_can_meet(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import derive
        q = self.quote(*CLOSE[1:], b="0.70", M="0.75")
        inst = dict(INST, tick_size="0.1")
        ticker = dict(TICKER, b="0.70", M="0.75")
        ceiling = derive.fee_ceiling_usd(inst, 2000.0, 0.75, 1.0)
        plan = derive.plan_order(inst, ticker, 2000.0, ceiling, "sell", 1.0, net_min=q["min_proceeds_usd"],
                                 reduce_only=True)
        self.assertLessEqual(float(plan["limit_price"]), 0.7)


class OthersLineTest(unittest.TestCase):
    """A Derive reply ends offering the other venues that do the same open, by name alone."""

    def setUp(self):
        self.quote = helper("quote")

    def test_a_put_sale_names_the_other_two(self):
        self.assertEqual(self.quote.others_line("derive", "put_sale"),
                         "Paradex and Rysk sell puts too; want me to quote them?")

    def test_a_buy_names_the_one_other_venue(self):
        self.assertEqual(self.quote.others_line("derive", "buy"), "Paradex offers options too; want me to quote it?")


class BuyRoutes(unittest.TestCase):
    """The three ways to fill a Derive buy, and which one a plain yes takes."""

    def setUp(self):
        self.quote = helper("quote")

    def worked(self, gross, mark, ask, ceiling=None):
        q = {"warnings": []}
        inst = {"tick_size": "0.1", "amount_step": "0.01", "minimum_amount": "0.01", "maker_fee_rate": "0.0001"}
        self.quote.PLATFORM["rate"] = 0.0
        size = gross / ask
        q.update(self.quote.worked("buy", ETH_CALL, inst, size, ask, 1.0, mark, gross + 1, other=ask - 1,
                                   index=3000, venue_fee=1.0))
        over = ask / mark - 1
        q["worked"]["recommended"] = gross >= self.quote.WORK_RECOMMEND_MIN_USD and over >= \
            self.quote.WORK_RECOMMEND_OVER_FAIR
        return q

    def test_a_big_buy_well_over_fair_recommends_the_order_manager(self):
        self.assertTrue(self.worked(2000, 100, 106)["worked"]["recommended"])
        self.assertEqual(self.quote.route_question(True), "Which route? A plain yes starts the order manager.")

    def test_a_small_or_fair_buy_takes_the_book(self):
        self.assertFalse(self.worked(500, 100, 106)["worked"]["recommended"])
        self.assertFalse(self.worked(2000, 100, 102)["worked"]["recommended"])

    def test_a_ceiling_under_today_names_no_default(self):
        self.assertIn("pick one", self.quote.route_question(False, under_now=True))


class Listings(unittest.TestCase):
    def setUp(self):
        self.quote = helper("quote")

    def test_a_listing_prints_one_row_per_line_and_is_still_json(self):
        rows = [{"underlying": "ETH", "strike": 2300.0, "expiries": ["a", "b"]}, {"underlying": "BTC", "strike": 45000.0}]
        text = self.quote.shown(rows)
        self.assertEqual(len(text.splitlines()), len(rows) + 2)
        self.assertEqual(json.loads(text), [{"underlying": "ETH", "strike": 2300, "expiries": ["a", "b"]},
                                            {"underlying": "BTC", "strike": 45000}])
        self.assertIn("\n  ", self.quote.shown({"instrument": "ETH-20261225-2300-P", "size": 0.2}))


class Moneyness(unittest.TestCase):
    def test_pct_otm_is_positive_out_of_the_money_for_puts_and_calls(self):
        quote = helper("quote")
        self.assertEqual(quote.moneyness("P", 2000, 2047.7), (2.33, "otm"))
        self.assertEqual(quote.moneyness("C", 2100, 2000), (5.0, "otm"))
        self.assertEqual(quote.moneyness("P", 2100, 2000), (-5.0, "itm"))
        self.assertEqual(quote.moneyness("C", 1900, 2000), (-5.0, "itm"))


#: Derive's public/get_margin, live 2026-12-11 (ETH at $1,456): $1,000 of USDC alone, then with one
#: 0.1 ETH $1,500 put short, and $20 under that put. Each margin is headroom: collateral less requirement.
LIVE_MARGIN_ALONE = {"subaccount_id": 0, "pre_initial_margin": "1000", "pre_maintenance_margin": "1000",
                     "post_initial_margin": "1000", "post_maintenance_margin": "1000", "is_valid_trade": True}
LIVE_MARGIN_SHORT_PUT = {"subaccount_id": 0, "pre_initial_margin": "1000", "pre_maintenance_margin": "1000",
                         "post_initial_margin": "970.033489322335", "post_maintenance_margin": "978.770407108589",
                         "is_valid_trade": True}
LIVE_MARGIN_THIN = {"subaccount_id": 0, "pre_initial_margin": "-9.966510677665",
                    "pre_maintenance_margin": "-1.229592891411", "post_initial_margin": "-9.966510677665",
                    "post_maintenance_margin": "-1.229592891411", "is_valid_trade": False}
ETH_1500 = (inst("ETH-20261218-1500-P", 1500, 0.01, 0.01), ticker(1456.2, 80.3, 50, 82.1, 50, 81))


def engine(initial_per, maintenance_per=None, calls=None):
    """A get_margin answer from requirements per contract, as the live one scales."""
    def post(method, params):
        if calls is not None:
            calls.append((method, params))
        assert method == "public/get_margin", method
        held = float(params["simulated_collaterals"][0]["amount"])
        size = sum(abs(float(p["amount"])) for p in params["simulated_positions"] +
                   params.get("simulated_position_changes", []))
        return {"post_initial_margin": str(held - initial_per * size),
                "post_maintenance_margin": str(held - (maintenance_per or initial_per) * size)}
    return post


class PartCollateral(unittest.TestCase):
    def setUp(self):
        self.q = helper("quote")
        self.q.load_chain = lambda *a, **k: (int(time.time()) + 7 * 86400, [ETH_1500[0]],
                                             {ETH_1500[0]["instrument_name"]: ETH_1500[1]})
        self.q.post = engine(299.56, 212.19)

    def test_the_live_answer_reads_as_headroom(self):
        self.q.post = lambda method, params: LIVE_MARGIN_SHORT_PUT
        m = self.q.margin_of(1000, [], {"instrument": "ETH-20261218-1500-P", "size": -0.1})
        self.assertEqual(m, {"initial_usd": 29.97, "maintenance_usd": 21.23, "headroom_usd": 970.03,
                             "maintenance_headroom_usd": 978.77})
        self.q.post = lambda method, params: LIVE_MARGIN_ALONE
        self.assertEqual(self.q.margin_of(1000, [])["initial_usd"], 0)
        self.q.post = lambda method, params: LIVE_MARGIN_THIN
        self.assertLess(self.q.margin_of(20, [{"instrument": "ETH-20261218-1500-P", "size": -0.1}])["headroom_usd"], 0)

    def test_full_cover_is_unchanged(self):
        self.q.post = lambda *a: self.fail("full cover never reads the margin")
        self.assertEqual(self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500),
                         self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500, collateral_pct=100))

    def test_thirty_percent_sizes_on_the_posted_usdc_and_keeps_the_yearly_rate_on_full_cover(self):
        full = self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500)
        q = self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500, collateral_pct=30)
        self.assertTrue(q["tradeable"], q["reasons"])
        self.assertEqual(q["size"], 2.22)
        self.assertEqual(q["collateral"], {"asset": "USDC", "amount": 999, "usd": 999, "pct": 30, "full_usd": 3330})
        self.assertAlmostEqual(q["apr_pct"] / q["apr_on_collateral_pct"], 999 / 3330, places=3)
        self.assertEqual(q["margin"]["initial_usd"], 665.02)
        self.assertEqual((q["margin"]["min_collateral_usd"], q["margin"]["min_collateral_pct"], q["margin"]["buffer"]),
                         (997.53, 30, 1.5))
        self.assertEqual(q["margin"]["wipeout_price"], round(1500 - (999 + q["net_premium_usd"]) / 2.22, 2))
        self.assertEqual(q["bad_case"]["over_collateral_usd"], round(max(q["bad_case"]["loss_usd"] - 999, 0), 2))
        self.assertNotIn("over_collateral_usd", full["bad_case"])
        self.assertNotIn("worked", q)
        self.assertIn("worked", full)
        self.assertNotIn("margin", full)

    def test_under_the_margin_floor_is_refused_and_never_waivable(self):
        q = self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500, collateral_pct=25, waived=("spread", "fees"))
        self.assertFalse(q["tradeable"])
        self.assertFalse(q["waivable"])
        self.assertIn("collateral too thin", q["reasons"][0])
        self.assertIn("1.5x", q["reasons"][0])

    def test_an_unread_margin_refuses_anything_under_full_cover(self):
        def down(method, params):
            raise self.q.TransportError("HTTP 503")
        self.q.post = down
        q = self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500, collateral_pct=30)
        self.assertFalse(q["tradeable"] or q["waivable"])
        self.assertIn("margin could not be read", q["reasons"][0])
        self.assertTrue(self.q.build_quote("cash_secured_put", "ETH", 1000, strike=1500)["tradeable"])

    def test_the_minimum_at_part_collateral_is_the_greater_of_its_share_and_the_margin_floor(self):
        m = self.q.build_minimum("ETH", strike=1500, collateral_pct=10)
        self.assertEqual((m["full_collateral_usd"], m["min_collateral_usd"], m["min_collateral_pct"]),
                         (15, 4.5, 30))
        self.assertEqual(self.q.build_minimum("ETH", strike=1500)["min_collateral_usd"], 15)
        self.assertNotIn("min_collateral_pct", self.q.build_minimum("ETH", strike=1500))
        m = self.q.build_minimum("ETH", strike=1500, collateral_pct=50)
        self.assertEqual(m["min_collateral_usd"], 7.5)

    def test_part_collateral_makes_the_rule_custom_and_takes_only_a_put_sale(self):
        self.assertEqual(self.q.put_income_rule("conservative")["risk"], "conservative")
        self.assertEqual(self.q.put_income_rule("conservative", collateral_pct=100)["risk"], "conservative")
        rule = self.q.put_income_rule("conservative", collateral_pct=30)
        self.assertEqual((rule["risk"], rule["collateral_pct"], rule["based_on"]), ("custom", 30, "conservative"))
        with self.assertRaisesRegex(ValueError, "1% to 100%"):
            self.q.put_income_rule("conservative", collateral_pct=0)
        with self.assertRaises(self.q.VenueError):
            self.q.build_quote("covered_call", "ETH", 1000, collateral_pct=30)
        h = risk_helper(30)
        h.post = engine(50)
        code, q, err = run_cli(h, *PUT_ARGS, "--risk", "conservative", "--collateral-pct", "30")
        self.assertEqual(code, 0, err)
        self.assertEqual((q["strategy"]["risk"], q["strategy"]["collateral_pct"]), ("custom", 30))
        code, _, err = run_cli(h, "quote", "--side", "buy", "--product", "put", "--underlying", "ETH",
                               "--size", "1", "--collateral-pct", "30")
        self.assertEqual(code, 2)
        self.assertIn("--collateral-pct", err)
        code, _, err = run_cli(h, *PUT_ARGS, "--collateral-pct", "101")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
