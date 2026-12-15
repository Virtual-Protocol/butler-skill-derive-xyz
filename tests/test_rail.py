"""`derive.py deposit` (rail.deposit): one `acp trade` to Derive's own deposit address, offline."""
import contextlib
import io
import json
import os
import shutil
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.error
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import derive  # noqa: E402
import fake_vault  # noqa: E402
import rail  # noqa: E402

WALLET = "0x1111111111111111111111111111111111111111"
DERIVE_DEPOSIT = "0x4Ec5a5e61f77525435a1A56D4dc510A4e29d1f37"
DIRECT = "Spend 25 USDC -> receive ~24.9 USDC (min 24.78 after 0.5% slippage)"


class World:
    """What `acp`, `bevo-read` and Derive answer, recording every call."""

    def __init__(self, sub=7, preview=DIRECT, derive=None):
        self.sub, self.preview, self.derive = sub, preview, derive
        self.calls, self.http = [], []
        self.needs_setup = False

    def run(self, argv, **kw):
        self.calls.append(list(argv))
        if argv[:2] == ["bevo-read", "me"]:
            body = {"user": {"agentWalletAddress": WALLET}}
        elif argv[:2] == ["acp", "trade"] and "--dry-run" in argv:
            body = {"dryRun": True, "summary": self.preview}
        elif argv[:2] == ["acp", "trade"]:
            body = {"status": "pending_approval", "approvalId": 42}
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")

    def urlopen(self, request, timeout=None):
        url = request.full_url
        params = json.loads(request.data) if request.data else None
        self.http.append((url, params, dict(request.header_items())))
        if "register_deposit_address" in url:
            if isinstance(self.derive, Exception):
                raise self.derive
            body = self.derive or {"result": {**params, "deposit_address": DERIVE_DEPOSIT}}
        else:
            raise AssertionError(url)
        return io.BytesIO(json.dumps(body).encode())

    def prime(self, wallet, mode="file"):
        self.prime_wallet = wallet
        if self.needs_setup:
            raise rail.Refused("Derive holds an account for this wallet: run `setup` first; nothing was filed")
        return self.sub, None, {"exists": self.sub is not None}

    @property
    def trades(self):
        return [c for c in self.calls if c[:2] == ["acp", "trade"] and "--dry-run" not in c]

    def urls(self, part):
        return [(u, p, h) for u, p, h in self.http if part in u]


def run(world, *argv):
    out, err = io.StringIO(), io.StringIO()
    argv = [a for a in argv if a != "deposit"]
    with tempfile.TemporaryDirectory() as state, \
            mock.patch.object(rail, "subprocess", types.SimpleNamespace(run=world.run,
                                                                        TimeoutExpired=subprocess.TimeoutExpired)), \
            mock.patch.object(rail, "derive_prime", world.prime), mock.patch.object(rail, "STATE_DIR", state), \
            mock.patch.object(rail, "watch", lambda out, key: out), mock.patch.dict(rail.WALLET, {"override": None}), \
            mock.patch.object(rail, "AUTO_EXECUTE", False), mock.patch.object(rail, "IN_DUTY", False), \
            mock.patch("urllib.request.urlopen", world.urlopen), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = derive.main(["deposit", *argv])
        except SystemExit as exc:
            code = exc.code
    return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()


KEY = ["--idempotency-key", "ot:eth:1:deposit"]


def trade(chain_out, recipient=None, amount="25"):
    argv = ["acp", "trade", "--token-in", "usdc", "--chain-in", "8453", "--amount-in", amount,
            "--token-out", "usdc", "--chain-out", chain_out]
    return argv + (["--recipient", recipient] if recipient else []) + [
        "--slippage", "0.5", "--idempotency-key", "ot:eth:1:deposit", "--json"]


def frontmatter_name():
    head = open(os.path.join(os.path.dirname(__file__), os.pardir, "SKILL.md"), encoding="utf-8").read()
    meta = re.search(r"^metadata:\s*(\{.*\})\s*$", head.split("\n---", 1)[0], re.M)
    return json.loads(meta.group(1))["butler"]["portfolio"]["name"]


class Purpose(unittest.TestCase):
    FLAGS = ["--purpose", "deposit", "--venue", "Derive"]

    def test_the_name_is_the_frontmatter_portfolio_name(self):
        self.assertEqual(frontmatter_name(), "Derive")
        self.assertEqual(rail.venue_name(), frontmatter_name())

    def test_flag_set_appends_purpose_and_venue_as_separate_elements(self):
        with mock.patch.dict(os.environ, {"BUTLER_TRADE_PURPOSE": "1"}):
            world = World()
            code, out, _ = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 0)
        want = trade("1", DERIVE_DEPOSIT)
        at = want.index("--slippage")
        self.assertEqual(world.trades, [want[:at] + self.FLAGS + want[at:]])

    def test_unset_zero_or_other_values_are_unchanged(self):
        for env in (None, "0", "true"):
            with mock.patch.dict(os.environ):
                os.environ.pop("BUTLER_TRADE_PURPOSE", None)
                if env is not None:
                    os.environ["BUTLER_TRADE_PURPOSE"] = env
                world = World()
                run(world, "--amount", "25", *KEY)
            self.assertEqual(world.trades, [trade("1", DERIVE_DEPOSIT)])

    def test_a_bridge_to_the_wallet_itself_is_a_move_never_tagged_a_deposit(self):
        with mock.patch.dict(os.environ, {"BUTLER_TRADE_PURPOSE": "1"}):
            self.assertNotIn("--purpose", rail.trade_argv("10", 1, "k:bridge"))
            tagged = rail.trade_argv("10", 1, "k:send", "0x" + "1" * 40)
        self.assertEqual(tagged[tagged.index("--recipient"):tagged.index("--slippage")],
                         ["--recipient", "0x" + "1" * 40] + self.FLAGS)

    def test_the_plan_for_a_duty_carries_the_flags_only_when_set(self):
        with mock.patch.dict(os.environ, {"BUTLER_TRADE_PURPOSE": "1"}):
            code, out, _ = run(World(), "--amount", "25", "--plan", *KEY)
        self.assertEqual(out["plan"]["purpose_args"], self.FLAGS)
        with mock.patch.dict(os.environ, {"BUTLER_TRADE_PURPOSE": "0"}):
            code, out, _ = run(World(), "--amount", "25", "--plan", *KEY)
        self.assertNotIn("purpose_args", out["plan"])


class Derive(unittest.TestCase):
    def test_one_trade_from_any_chain_to_derives_own_address(self):
        world = World()
        code, out, _ = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 0)
        self.assertEqual(world.trades, [trade("1", DERIVE_DEPOSIT)])
        self.assertEqual(out["deposit_address"], DERIVE_DEPOSIT)
        self.assertEqual(out["lands_at_least_usd"], 24.78)
        self.assertIn("your Derive account's own deposit address", out["card_line"])

    def test_asks_derive_keylessly_for_prime_or_the_first_deposits_address(self):
        for sub, params in ((7, {"wallet": WALLET, "subaccount_id": 7}),
                            (None, {"wallet": WALLET, "subaccount_id": 0, "manager_id": 1})):
            world = World(sub=sub)
            run(world, "--amount", "25", *KEY)
            url, sent, headers = world.urls("register_deposit_address")[0]
            self.assertEqual(sent, params)
            self.assertTrue(headers.get("User-agent"))
            self.assertFalse({k.lower() for k in headers} - {"user-agent", "accept", "content-type"})

    def test_previews_before_filing_and_files_with_the_key(self):
        world = World()
        run(world, "--amount", "25", *KEY)
        trades = [c for c in world.calls if c[:2] == ["acp", "trade"]]
        self.assertIn("--dry-run", trades[0])
        self.assertNotIn("--idempotency-key", trades[0])
        self.assertNotIn("--dry-run", trades[1])
        self.assertIn("--json", trades[1])

    def test_a_gathered_route_is_held_to_its_estimate_less_slippage(self):
        world = World(preview="≈ receive 9.9 USDC (estimate across legs, before per-leg fees/slippage)")
        code, _, err = run(world, "--amount", "11", *KEY)
        self.assertEqual(code, 2)
        self.assertIn("deposit at least $12", err)
        self.assertEqual(world.trades, [])

    def test_a_route_with_no_arrival_to_check_is_never_filed(self):
        world = World(preview="In: usdc on Base\nOut: usdc on Ethereum")
        code, _, err = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 2)
        self.assertIn("no arrival", err)
        self.assertEqual(world.trades, [])

    def test_derives_answer_for_another_wallet_or_an_error_files_nothing(self):
        other = {"result": {"wallet": "0x" + "22" * 20, "subaccount_id": 7, "deposit_address": DERIVE_DEPOSIT}}
        for answer in (other, {"error": {"code": 14001, "message": "Subaccount not found"}},
                       urllib.error.URLError("down")):
            world = World(derive=answer)
            code, _, _ = run(world, "--amount", "25", *KEY)
            self.assertEqual(code, 1, answer)
            self.assertEqual(world.trades, [])


    def test_an_account_with_no_trading_key_files_nothing(self):
        world = World()
        world.needs_setup = True
        code, out, err = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 2)
        self.assertEqual((out["ok"], out["error"]["code"]), (False, "refused"))
        self.assertIn("run `setup` first", out["error"]["message"])
        self.assertIn("run `setup` first", err)
        self.assertEqual(world.trades, [])

    def test_a_duty_s_own_wallet_deposits_to_its_own_address(self):
        other = "0x2222222222222222222222222222222222222222"
        world = World()
        code, out, _ = run(world, "--amount", "25", "--wallet", other, "--auto-execute", *KEY)
        self.assertEqual(code, 0)
        self.assertEqual(world.prime_wallet.lower(), other)
        self.assertNotIn(["bevo-read", "me"], world.calls)
        self.assertEqual(world.urls("register_deposit_address")[0][1]["wallet"].lower(), other)


class NeverShort(unittest.TestCase):
    def test_under_the_minimum_reads_nothing(self):
        world = World()
        code, _, err = run(world, "--amount", "10.5", *KEY)
        self.assertEqual(code, 2)
        self.assertIn("minimum deposit is $11", err)
        self.assertEqual(world.calls, [])

    def test_a_wallet_short_of_the_amount_files_nothing_and_says_what_it_holds(self):
        world = World(preview="Dry run: would FAIL as-is. ⚠ Would fail: Not enough USDC: you have 24.9, "
                              "this needs 25.")
        code, _, err = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 2)
        self.assertIn("Not enough USDC: you have 24.9", err)
        self.assertEqual(world.trades, [])
        self.assertNotIn(["bevo-read", "assets"], [c[:2] for c in world.calls])

    def test_a_route_the_bot_would_refuse_is_never_filed(self):
        world = World(preview="⚠ Would fail: no route")
        code, _, err = run(world, "--amount", "25", *KEY)
        self.assertEqual(code, 2)
        self.assertIn("would fail", err)


class Plan(unittest.TestCase):
    """--plan: everything but the trade, which a duty files in its own code."""

    def test_files_no_trade_and_hands_back_its_recipient_and_chain(self):
        world = World()
        code, out, _ = run(world, "--amount", "25", "--plan", *KEY)
        self.assertEqual(code, 0)
        self.assertEqual(world.trades, [])
        self.assertFalse(out["filed"])
        self.assertEqual(out["plan"], {"amount_in": "25", "chain_out": 1, "recipient": DERIVE_DEPOSIT,
                                       "slippage": "0.5"})

    def test_a_plan_starts_the_balance_watch_and_notes_the_deposit_for_the_duty_s_own_trade(self):
        import transit
        world, watched, noted = World(), [], []
        with mock.patch.object(rail, "watch_balance", lambda wallet, **kw: watched.append((wallet, kw))), \
                mock.patch.object(transit, "note_deposit", lambda wallet, send=None: noted.append((wallet, send))):
            code, out, _ = run(world, "--amount", "25", "--plan", *KEY)
        self.assertEqual((code, out["filed"]), (0, False))
        self.assertEqual(noted, [(WALLET, {"key": "ot:eth:1:deposit", "usd": 25.0, "chainId": 1,
                                           "address": out["deposit_address"]})])
        self.assertEqual(len(watched), 1)
        self.assertEqual(watched[0][0], WALLET)
        self.assertEqual((watched[0][1]["deposit"], watched[0][1]["deposit_key"]), (True, "ot:eth:1:deposit"))

    def test_a_dry_run_starts_no_watch(self):
        import transit
        world, watched = World(), []
        with mock.patch.object(rail, "watch_balance", lambda wallet, **kw: watched.append(wallet)), \
                mock.patch.object(transit, "note_deposit", lambda wallet, send=None: 1 / 0):
            code, _, _ = run(world, "--amount", "25", "--dry-run", *KEY)
        self.assertEqual((code, watched), (0, []))


class TradingKeyInTheVault(unittest.TestCase):
    """The key lives in Butler's vault, which signs; options-trading's old key file is only deleted."""

    def setUp(self):
        self.vault = fake_vault.install(self)
        self.legacy = tempfile.TemporaryDirectory()
        self.addCleanup(self.legacy.cleanup)
        patch = mock.patch.object(rail, "LEGACY_CRED_DIR", self.legacy.name)
        patch.start()
        self.addCleanup(patch.stop)

    def old_file(self, expiry_sec):
        path = pathlib.Path(self.legacy.name) / ("derive-trade-%s.json" % WALLET.lower())
        path.write_text(json.dumps({"wallet": WALLET, "session_key": "0x" + "ab" * 20, "key": "0x1234",
                                    "expiry_sec": expiry_sec, "header": {"timestamp": "1", "signature": "0xsig"}}))
        return path

    def test_an_old_key_file_is_never_imported_and_left_to_its_own_skill(self):
        path = self.old_file(int(rail.time.time()) + 60 * 86400)
        self.assertEqual(rail.load_cred(WALLET), {"keys": []})
        self.assertTrue(path.exists())
        self.assertEqual([c for c in self.vault.calls if c[0] != "read"], [])
        self.assertEqual(self.vault.keys[WALLET.lower()], {})

    def test_a_session_whose_key_the_vault_no_longer_holds_is_not_set_up(self):
        self.vault.put(WALLET, {"session_key": "0x" + "cd" * 20, "expiry_sec": 4102444800})
        self.assertNotIn("session_key", rail.load_cred(WALLET))

    def test_a_login_header_left_by_an_older_version_is_deleted_on_read(self):
        self.vault.put(WALLET, {"session_key": "0x" + "cd" * 20, "expiry_sec": 4102444800,
                                "header": {"timestamp": "1", "signature": "0xsig"}})
        rail.load_cred(WALLET)
        self.assertNotIn("header", self.vault.items[WALLET])

    def test_no_python_state_holds_a_key(self):
        address = rail.vault_keygen(WALLET)
        rail.save_cred(WALLET, {"session_key": address, "expiry_sec": 4102444800})
        rail._SESSIONS.clear()
        cred = rail.load_cred(WALLET)
        self.assertEqual(cred["session_key"], address)
        self.assertEqual(set(cred), {"wallet", "session_key", "expiry_sec", "keys"})
        secret = "%x" % self.vault.keys[WALLET.lower()][address.lower()]
        self.assertNotIn(secret, json.dumps([cred, rail._SESSIONS, self.vault.items]))
        signature = rail.vault_sign_message(WALLET, address, "1764000000000")
        self.assertEqual(rail.recover_address(rail.eip191_digest("1764000000000"), signature), address)

    def test_a_signature_that_recovers_to_another_key_is_refused(self):
        address = rail.vault_keygen(WALLET)
        self.vault.forge = 0x1234
        with self.assertRaises(rail.Unreadable):
            rail.vault_sign_message(WALLET, address, "1764000000000")

    def test_a_key_never_goes_into_the_session(self):
        with self.assertRaises(rail.Refused):
            rail._vault("set", WALLET, json.dumps({"key": "0x1234"}))
        with self.assertRaises(rail.Refused):
            rail._vault("set", WALLET, json.dumps({"pending": {"key": "0x1234", "address": "0x" + "ab" * 20}}))
        self.assertEqual(self.vault.items[WALLET.lower()], {})

    def test_saving_drops_what_the_new_value_leaves_out(self):
        rail.save_cred(WALLET, {"pending": {"tag": "t"}})
        rail.save_cred(WALLET, {"session_key": "0x" + "ef" * 20, "expiry_sec": 1})
        self.assertNotIn("pending", self.vault.items[WALLET.lower()])


@unittest.skipUnless(shutil.which("node"), "needs node")
class SessionScript(unittest.TestCase):
    """rail._vault against the real session.mjs and tests/dev-signer.mjs's file vault."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault_file = pathlib.Path(self.tmp.name) / "vault.json"
        env = {"DERIVE_XYZ_SIGNER": str(pathlib.Path(__file__).with_name("dev-signer.mjs")),
               "DEV_SIGNER_VAULT": str(self.vault_file)}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        rail._SESSIONS.clear()
        self.addCleanup(rail._SESSIONS.clear)

    def stored(self):
        return json.loads(self.vault_file.read_text())

    def test_a_key_made_in_the_vault_signs_there_and_nothing_is_printed(self):
        self.assertEqual(rail.load_cred(WALLET), {"keys": []})
        rail._SESSIONS.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            address = rail.vault_keygen(WALLET)
            cred = {"wallet": WALLET, "session_key": address, "expiry_sec": 4102444800}
            rail.save_cred(WALLET, cred)
            rail._SESSIONS.clear()
            got = rail.load_cred(WALLET)
            signature = rail.vault_sign_message(WALLET, address, "1764000000000")
            typed = rail.derive_action(7, "1764000000000123456", rail.DERIVE_MATCHING, "0x12", 1764000300,
                                       WALLET, address)
            action = rail.vault_sign_action(WALLET, address, typed)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual((got["session_key"], got["expiry_sec"]), (address, 4102444800))
        self.assertEqual(got["keys"], [address.lower()])
        self.assertEqual(rail.recover_address(rail.eip191_digest("1764000000000"), signature), address)
        self.assertEqual(rail.recover_address(rail.derive_action_digest(typed), action), address)
        self.assertEqual(list(self.stored()), ["derive." + WALLET.lower()])
        rail.vault_dropkey(WALLET, address)
        with self.assertRaises(rail.Refused):
            rail.vault_sign_message(WALLET, address, "1764000000000")

    def test_an_unknown_field_or_a_key_is_refused(self):
        for patch in ({"secret": "x"}, {"key": "0x1234"}, {"pending": {"key": "0x1234"}}):
            with self.assertRaises(rail.Refused, msg=patch):
                rail._vault("set", WALLET, json.dumps(patch))
        self.assertFalse(self.vault_file.exists())

    def test_a_legacy_key_in_the_vault_is_lifted_and_never_read_back(self):
        secret = 0x4C0883A69102937D6231471B5DBB6204FE5129617082792AE468D01A3F362318
        address = fake_vault.address_of(secret)
        value = {"session": {"key": hex(secret), "address": address, "expirySec": 4102444800,
                             "header": {"timestamp": "1", "signature": "0x"}}}
        self.vault_file.write_text(json.dumps({"derive." + WALLET.lower(): {
            "label": "Derive", "kind": "venue_credentials", "value": json.dumps(value)}}))
        reply = rail._vault("read", WALLET)
        self.assertNotIn("key", reply["session"])
        self.assertEqual(reply["keys"], [address.lower()])
        self.assertNotIn("%x" % secret, json.dumps(reply))
        signature = rail.vault_sign_message(WALLET, address, "1")
        self.assertEqual(rail.recover_address(rail.eip191_digest("1"), signature), address)

    def test_an_image_whose_vault_cannot_sign_is_refused(self):
        old = pathlib.Path(self.tmp.name) / "old-signer.mjs"
        old.write_text(pathlib.Path(__file__).with_name("dev-signer.mjs").read_text()
                       .replace("export const VAULT_SIGNS = true;", ""))
        with mock.patch.dict(os.environ, {"DERIVE_XYZ_SIGNER": str(old)}):
            with self.assertRaises(rail.Refused) as raised:
                rail._vault("read", WALLET)
        self.assertEqual(str(raised.exception), rail.VAULT_REFUSALS["signer_outdated"])


class PlacedFrom(unittest.TestCase):
    DUTY = "11111111-2222-3333-4444-555555555555"
    NAME = "ETH-20261225-3000-P"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {"BEVO_SKILL_DATA_DIR": self.tmp.name, "BEVO_SESSION_ID": "", "BEVO_TURN_SESSION_KEY": ""}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.dir = pathlib.Path(self.tmp.name) / "derive-xyz" / "placed-from"

    def test_the_source_is_a_duty_key_else_the_chat_key_else_none(self):
        self.assertIsNone(rail.placed_from())
        os.environ["BEVO_TURN_SESSION_KEY"] = "agent:main:bevo:chat-1"
        self.assertEqual(rail.placed_from(), {"sessionKey": "agent:main:bevo:chat-1"})
        os.environ["BEVO_SESSION_ID"] = "agent:main:bevo:duty:" + self.DUTY
        self.assertEqual(rail.placed_from(), {"dutyId": self.DUTY})
        os.environ["BEVO_SESSION_ID"] = "agent:main:bevo:main"
        self.assertEqual(rail.placed_from(), {"sessionKey": "agent:main:bevo:chat-1"})

    def test_a_remembered_source_is_read_back_per_wallet_and_instrument_until_it_lapses(self):
        os.environ["BEVO_SESSION_ID"] = "agent:main:bevo:duty:" + self.DUTY
        rail.remember_placed_from(WALLET, self.NAME, time.time() + 100)
        self.assertEqual(rail.placed_from_of(WALLET.upper().replace("0X", "0x"), self.NAME), {"dutyId": self.DUTY})
        self.assertIsNone(rail.placed_from_of(WALLET, "ETH-20261225-2000-P"))
        self.assertEqual([p.suffix for p in self.dir.iterdir()], [".json"])
        row = json.loads(next(self.dir.iterdir()).read_text())
        self.assertEqual(set(row), {"placedFrom", "at", "until"})
        later = time.time() + 200
        with mock.patch.object(rail.time, "time", lambda: later):
            self.assertIsNone(rail.placed_from_of(WALLET, self.NAME))

    def test_a_write_prunes_expired_files_and_keeps_at_most_the_cap(self):
        os.environ["BEVO_TURN_SESSION_KEY"] = "agent:main:bevo:chat-1"
        rail.remember_placed_from(WALLET, "ETH-20201225-3000-P", time.time() - 1)
        with mock.patch.object(rail, "PLACED_FROM_CAP", 2):
            for n in range(4):
                rail.remember_placed_from(WALLET, "ETH-2026122%d-3000-P" % n, time.time() + 100)
        self.assertIsNone(rail.placed_from_of(WALLET, "ETH-20201225-3000-P"))
        self.assertEqual(len(list(self.dir.iterdir())), 2)

    def test_nothing_is_written_without_the_data_dir_or_a_source(self):
        rail.remember_placed_from(WALLET, self.NAME, time.time() + 100)
        self.assertFalse(self.dir.exists())
        os.environ["BEVO_TURN_SESSION_KEY"] = "agent:main:bevo:chat-1"
        del os.environ["BEVO_SKILL_DATA_DIR"]
        rail.remember_placed_from(WALLET, self.NAME, time.time() + 100)
        self.assertIsNone(rail.placed_from_of(WALLET, self.NAME))


if __name__ == "__main__":
    unittest.main()
