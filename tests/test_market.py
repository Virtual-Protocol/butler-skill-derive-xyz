"""`scripts/market.py`: one option's ticker and settlement, read keyless from Derive, offline;
derive.py's dispatch to it; and the duty flags every trading command takes."""
import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import derive  # noqa: E402
import market  # noqa: E402
import quote  # noqa: E402
import rail as venue  # noqa: E402


class World:
    """The venues' public answers, by URL."""

    def __init__(self):
        self.calls = []
        self.derive = {
            "get_ticker": {"result": {"I": "1677.7", "M": "1322.2", "b": "0", "a": "1330", "t": 1795534799578}},
            "get_option_settlement_prices": {"result": {"expiries": [
                {"utc_expiry_sec": 1791360000, "price": "2618.56"}, {"utc_expiry_sec": 1791446400, "price": "0"}]}},
        }

    def http(self, url, body=None, headers=None, not_found=None):
        self.calls.append((url, body))
        if url.startswith(market.DERIVE_PUBLIC):
            return self.derive[url[len(market.DERIVE_PUBLIC):]]
        raise AssertionError(url)


class Case(unittest.TestCase):
    def setUp(self):
        self.world = World()
        patch = mock.patch.object(venue, "http_json", self.world.http)
        patch.start()
        self.addCleanup(patch.stop)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = market.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()


class Ticker(Case):
    def test_derive_is_its_public_ticker_with_no_bid_as_null(self):
        code, out, _ = self.cli("ticker", "--instrument", "eth-20261127-3000-p")
        self.assertEqual((code, out), (0, {"instrument": "ETH-20261127-3000-P", "index": "1677.7", "mark": "1322.2",
                                           "bid": None, "ask": "1330", "asOf": 1795534799578}))
        self.assertEqual(self.world.calls[0][1], {"instrument_name": "ETH-20261127-3000-P"})

    def test_an_option_derive_does_not_know_is_exit_2(self):
        self.world.derive["get_ticker"] = {"error": {"code": -32602, "message": "Invalid params",
                                                     "data": "Ticker not found for instrument"}}
        self.assertEqual(self.cli("ticker", "--instrument", "ETH-20261127-3001-P")[0], 2)

    def test_derive_down_is_exit_1(self):
        self.world.derive["get_ticker"] = {"error": {"code": -32000, "message": "busy"}}
        self.assertEqual(self.cli("ticker", "--instrument", "ETH-20261127-3000-P")[0], 1)

    def test_a_name_from_another_venue_is_exit_2(self):
        self.assertEqual(self.cli("ticker", "--instrument", "ETH-USD-27NOV26-3000-P")[0], 2)
        self.assertEqual(self.world.calls, [])


class Settlement(Case):
    def test_derive_by_underlying_and_expiry_or_by_name(self):
        self.assertEqual(self.cli("settlement", "--underlying", "ETH", "--expiry", "1791360000")[1], {"price": "2618.56"})
        self.assertEqual(self.cli("settlement", "--instrument", "ETH-20261007-2500-P")[1], {"price": "2618.56"})

    def test_a_zero_or_missing_price_is_not_settled_yet(self):
        self.assertEqual(self.cli("settlement", "--underlying", "ETH", "--expiry", "1791446400")[1], {"price": None})
        self.assertEqual(self.cli("settlement", "--underlying", "ETH", "--expiry", "1")[1], {"price": None})

class Dispatch(Case):
    """derive.py is the one command the skill runs; the reads reach their own modules."""

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = derive.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_ticker_reaches_market(self):
        code, out, _ = self.run_main("ticker", "--instrument", "ETH-20261127-3000-P")
        self.assertEqual((code, json.loads(out)["mark"]), (0, "1322.2"))

    def test_markets_reaches_the_listing(self):
        rows = [{"underlying": "ETH", "name": "Ethereum", "kind": "crypto", "expiries": []}]
        with mock.patch.object(quote, "listed", lambda: rows):
            code, out, _ = self.run_main("markets")
        self.assertEqual((code, json.loads(out)), (0, rows))

    def test_markets_for_one_underlying_is_refused(self):
        code, out, err = self.run_main("markets", "--underlying", "ETH")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("chain --underlying", err)


class DutyFlags(unittest.TestCase):
    """--wallet and --auto-execute on every derive.py command."""

    def test_every_command_takes_them(self):
        wallet = "0x00000000000000000000000000000000000000e7"
        for op in ("login", "orders"):
            seen = {}

            def record(args):
                seen.update(wallet=venue.WALLET["override"], auto=venue.AUTO_EXECUTE)
                return {}
            with mock.patch.object(derive, op, record), mock.patch.dict(venue.WALLET, {"override": None}), \
                    mock.patch.object(venue, "AUTO_EXECUTE", False), mock.patch.object(venue, "IN_DUTY", False), \
                    contextlib.redirect_stdout(io.StringIO()):
                derive.main([op, "--wallet", wallet, "--auto-execute"])
            self.assertEqual(seen, {"wallet": wallet, "auto": True}, op)

    def test_a_wallet_that_is_not_an_address_is_refused(self):
        with mock.patch.dict(venue.WALLET, {"override": None}), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(derive.main(["orders", "--wallet", "eth-puts"]), 2)


if __name__ == "__main__":
    unittest.main()
