"""`scripts/derive.py`: Derive trades signed in the container after the owner's approval card, offline."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import rail as venue  # noqa: E402
import derive  # noqa: E402
import fake_vault  # noqa: E402

OWNER_KEY = 0x59C6995E998F97A5A0044966F0945389DC9E86DAE88C7A8412F4603B6B78690D
OWNER = fake_vault.address_of(OWNER_KEY)
TRADE_KEY = 0x4C0883A69102937D6231471B5DBB6204FE5129617082792AE468D01A3F362318
TRADE_SIGNER = fake_vault.address_of(TRADE_KEY)
OTHER_KEY = 0x8B3A350CF5C34C9194CA85829A2DF0EC3153BE0318B5E2D3348E872092EDFFBA
ASSET = "0x4bb4c3cdc7562f08e9910a0c7d8bb7e108861eb4"
USDC = "0x6879287835a86f50f784313dbed5e5ccc5bb8481"
PUT = "ETH-20261225-3000-P"
SOL_PUT = "SOL-20261225-150-P"

# From viem + bevo-server's own encoders (script/spikes/duty-live/derive-vectors.ts): fixed key,
# nonce 1764000000000123456, expiry 1764000300, owner 0x1111..., subaccount 12345 (0 for the key).
VECTOR_KEY = 0x4C0883A69102937D6231471B5DBB6204FE5129617082792AE468D01A3F362318
VECTOR_OWNER = "0x1111111111111111111111111111111111111111"
VECTORS = {
    "order": ("trade", "0x0000000000000000000000004bb4c3cdc7562f08e9910a0c7d8bb7e108861eb40000000000000000000000000000000000000000800000000000000000000000000000000000000000000000000000000000000000000000ad78ebc5ac620000000000000000000000000000000000000000000000000000016345785d8a0000000000000000000000000000000000000000000000000000a0cd4b1c0473800000000000000000000000000000000000000000000000000000000000000030390000000000000000000000000000000000000000000000000000000000000000",
              "0xdf46cb8c27a629201abb46090e01389223c797d11169ff7f6b428725be6a34e8",
              "0xcd107dd7d244127f72c141b51b0a664aac36a7510367067733c172584ae4a60750ceb66367e2446df1b81cb083c05039b961283aa8fb686c212463f3c148cc4f1c"),
    "order_bid": ("trade", "0x0000000000000000000000004bb4c3cdc7562f08e9910a0c7d8bb7e108861eb400000000000000000000000000000000000000000000000000000000000000070000000000000000000000000000000000000000000000000429d069189e00000000000000000000000000000000000000000000000000001bc16d674ec800000000000000000000000000000000000000000000000000000de0b79c7c09100000000000000000000000000000000000000000000000000000000000000000630000000000000000000000000000000000000000000000000000000000000001",
                  "0x1e0cdc04308af11902831f4e738cb01d11b4587cbf43ffb121df686ef86558e8",
                  "0xa4e757f2878f53579ae8998c3f8d86e9a9bd89d668939ed41c321bd89681c5a77ed16df54e0ea2316c15ca4b003535272901f312bd5cbd3cdcebe74001a376021c"),
    "transfer_existing": ("transfer", "0x00000000000000000000000000000000000000000000000000000000000000de00000000000000000000000000000000000000000000000000000000000000000000000000000000000000006879287835a86f50f784313dbed5e5ccc5bb84810000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000ab407c9eb05200000000000000000000000000000000000000000000000000000000000000000000",
                          "0xf3258940f2b130197ddf75d0176f740ad952dca9a831909a2a1ed490db149c71",
                          "0xfb22c5dd2e9a421bcb74424f6169b5febe0ead49cc2589ceee78a329ae220e7c012e4b454d6826d85ae052a1a75680b8d1fe6c57c4bd66ebab750d59a3f466a81c"),
    "transfer_new": ("transfer", "0x000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000030000000000000000000000006879287835a86f50f784313dbed5e5ccc5bb8481000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000045871874b4b500000000000000000000000000000000000000000000000000000de0b6b3a7640000",
                     "0x86213db532af66eb02da17491215a209a73e9ed5ff21d23ee1d10819627ca9aa",
                     "0x44bf670a01a9a5bf3b8dae02308ce36236bb321f86051451f92f8fff65bf5b6838c0fc57eab79a1ca396048d619957ea1d60a21c73b7a8a89958a31f43c0c5771b"),
    "withdraw": ("withdrawal", "0x0000000000000000000000006879287835a86f50f784313dbed5e5ccc5bb84810000000000000000000000000000000000000000000000000de0b6b3a7640000000000000000000000000000111111111111111111111111111111111111111100000000000000000000000000000000000000000000000000000000018519600000000000000000000000000000000000000000000000000000000000000000",
                 "0xcad91a62785061609190b504f8bb12c4b68c410e393f8306923c1670720bedb6",
                 "0xc33d21f78720249e70e98814c31a8236e2f744650103cd900087f29dbfc8be7e70ca186747a0d5edabc5ef680eea8bf9092e35d3817e3dd12a037edbb230949c1c"),
    "rfq": ("rfq", "0x9f9cba0a5a8fe3d060c2f784123e953a7cbbbef0af12e73fb56fbe28fc72b258000000000000000000000000000000000000000000000000112210253e6b7000",
            "0x278f19eaf6fe1e2f0e4268969003d6aed93adc27dfeacdfeeb0d2d7fe1406b08",
            "0x8fb6c45e5b0a98876e2f9120f566d3eed6f3a22ea0112169fd10975412a6ac16333bc4bdb04032c60a0d05dc00816e2c41167bff25985340e654ae10e872c2ba1b"),
    "rfq_buy": ("rfq", "0x9f9cba0a5a8fe3d060c2f784123e953a7cbbbef0af12e73fb56fbe28fc72b2580000000000000000000000000000000000000000000000001bc16d674ec80000",
                "0x3ec0ea0dc7229e8d444de891f58d0e5d61b81a780cd05a81adb5ea114755d55d",
                "0x15754da7755ba0d92e731b842fc9fdc75644fe90688aef2f9b81d116ec0068516d9fdd31da074a6316cbe7c986a3bc6126a0e38c50e402898ddfe3c950b3ea8c1b"),
    "session_key": ("session", "0x0000000000000000000000002c7536e3605d9c16a7a3d7b1898e529396a65c2300000000000000000000000000000000000000000000000000000000699b28000000000000000000000000000000000000000000000000000000000000000080000000000000000000000000000000000000000000000000000000000000012000000000000000000000000000000000000000000000000000000000000000040000000000000000000000000000000000000000000000000000000000000006000000000000000000000000000000000000000000000000000000000000000a000000000000000000000000000000000000000000000000000000000000000c000000000000000000000000000000000000000000000000000000000000000d0000000000000000000000000000000000000000000000000000000000000000",
                    "0x8b4821637cd56998bdf1cae89d6493ac96cbe6ed13f96b606d4391853737f6d0",
                    "0xe4459c1d569c8f027d3ed9a076f89829ed8718ab18f48635ae9fa611e81440ec36252aa238df22f64f62bbb9d340e56e31d668310f7d6de095d69e96dc4b378f1b"),
}
# The typed approval card, hashed and signed by viem (bevo-server's node_modules) for OWNER_KEY.
APPROVAL_ROWS = [["Action", "Sell 0.10 ETH-20261225-3000-P (opens a put)"], ["Venue", "Derive"],
                 ["Platform fee", "$0.00 (Virtuals)"]]
APPROVAL_VECTOR = ("0xf88201abf4d0ce2648ce36c736dc9c08e57dffeea1ec187426d98643d09389d5",
                   "0x68eb67f1782e683a86de3d63330123e97fe3a056caeef79b9b0cc381534a07a747019ab5aeffc5d20529142bbee51c5be8"
                   "b65dbb0759e93ad2c7d6a6b695ec221b")


class Vectors(unittest.TestCase):
    def test_action_data_digest_and_signature_match_viem(self):
        A = "0x4bb4c3cdc7562f08e9910a0c7d8bb7e108861eb4"
        legs = lambda d: [{"instrument_name": PUT, "asset": A, "sub_id": "123", "price": "12.3", "amount": "0.1",
                           "direction": d}]
        signer = fake_vault.address_of(VECTOR_KEY)
        built = {
            "order": derive.encode_trade(A, "39614081257132168796771975168", "12.5", "0.1", "11.587", 12345, False),
            "order_bid": derive.encode_trade(A, "7", "0.3", "2", "1.000001", 99, True),
            "transfer_existing": derive.encode_transfer(222, 0, USDC, "12.34", "0.00"),
            "transfer_new": derive.encode_transfer(0, 3, USDC, "5.01", "1.00"),
            "withdraw": derive.encode_withdrawal(USDC, "1", VECTOR_OWNER, "25.5", 6),
            "rfq": derive.encode_rfq_execute("sell", "1.234567", legs("buy")),
            "rfq_buy": derive.encode_rfq_execute("buy", "2", legs("sell")),
            "session_key": venue.abi_session_key_data(signer, 1771776000, [6, 10, 12, 13]),
        }
        for name, (module, data, digest, signature) in VECTORS.items():
            self.assertEqual(built[name], data, name)
            owner_signs = name in ("withdraw", "session_key")
            typed = venue.derive_action(0 if name == "session_key" else 12345, "1764000000000123456",
                                        venue.DERIVE_SET_SESSION_KEY_MODULE if module == "session"
                                        else derive.MODULES[module], data, 1764000300, VECTOR_OWNER,
                                        VECTOR_OWNER if owner_signs else signer)
            got = venue.derive_action_digest(typed)
            self.assertEqual("0x" + got.hex(), digest, name)
            self.assertEqual(fake_vault.sign_digest(VECTOR_KEY, got), signature, name)
            self.assertEqual(venue.recover_address(got, signature), signer, name)

    def test_approval_digest_and_signature_match_viem_and_recover(self):
        digest, signature = APPROVAL_VECTOR
        typed = venue.approval_typed(APPROVAL_ROWS, "ot:derive:1:open", venue.details_hash(APPROVAL_ROWS, {"a": 1}),
                                     1764000300)
        got = venue.approval_digest(typed)
        self.assertEqual("0x" + got.hex(), digest)
        self.assertEqual(fake_vault.sign_digest(OWNER_KEY, got), signature)
        self.assertEqual(venue.recover_address(got, signature), OWNER)
        typed["message"]["summary"] = "Sell 1 ETH-20261225-3000-P (opens a put)"
        self.assertNotEqual(venue.recover_address(venue.approval_digest(typed), signature), OWNER)
        self.assertIsNone(venue.recover_address(got, "0x1234"))

    def test_decimals_are_signed_exactly_or_refused(self):
        self.assertEqual(derive.format_units(derive.to_e18("12.50", "x")), "12.5")
        self.assertEqual(derive.format_units(derive.to_e18("100", "x")), "100")
        self.assertEqual(derive.format_units(-derive.to_e18("0.1", "x")), "-0.1")
        with self.assertRaises(ValueError):
            derive.to_e18("0.0000000000001", "x")
        with self.assertRaises(ValueError):
            derive.encode_transfer(1, 3, USDC, "5", "0")


class Pricing(unittest.TestCase):
    """Each figure is what bevo-server's optionsExecution.ts/deriveRfq.ts return for the same inputs."""

    INST = {"base_fee": "0.5", "taker_fee_rate": "0.0003", "mark_price_fee_rate_cap": "0.125", "tick_size": "0.1"}

    def tearDown(self):
        derive.PLATFORM_FEE_RATE = 0.0

    def test_fees_ticks_and_max_fee(self):
        ceiling = derive.fee_ceiling_usd(self.INST, 3012.34, 41.27, 0.3)
        self.assertAlmostEqual(derive.taker_fee_usd(self.INST, 3012.34, 0.3, 41.27), 0.7711106, places=9)
        self.assertAlmostEqual(ceiling, 0.786532812, places=9)
        sell = derive.ceil_to_tick((10 + ceiling) / 0.3, "0.1")
        self.assertEqual(sell, "36.0")
        self.assertEqual(derive.floor_to_tick((15 - ceiling) / 0.3, "0.1"), "47.3")
        self.assertEqual(derive.signed_max_fee_per_unit(self.INST, 3012.34, 36.0, 0.3, ceiling / 0.3), "6.425922")
        self.assertEqual(derive.signed_max_fee_per_unit(self.INST, 2500, 5, 0.1, 0.2), "14.375000")
        self.assertEqual([derive.ceil_to_tick(12.3400001, "0.1"), derive.ceil_to_tick(12.3, "0.1"),
                          derive.floor_to_tick(12.39, "0.1"), derive.floor_to_tick(12.4, "0.05"),
                          derive.ceil_to_tick(0.00051, "0.0001")], ["12.4", "12.3", "12.3", "12.40", "0.0006"])

    def test_platform_fee_is_off_by_default_and_matches_the_server_when_set(self):
        ticker = {"a": "42.1", "b": "40.3"}
        self.assertEqual(derive.order_platform_fee("buy", 45, 0.3, ticker), 0)
        derive.PLATFORM_FEE_RATE = 0.005
        self.assertEqual([derive.platform_fee_usd(77.6), derive.order_platform_fee("buy", 45, 0.3, ticker),
                          derive.order_platform_fee("sell", 38, 0.3, ticker), derive.order_platform_fee("sell", 38, 0.3, {})],
                         [0.388, 0.06315, 0.06045, 0.057])
        derive.PLATFORM_FEE_RATE = 5
        self.assertEqual(derive.platform_fee_usd(100), 0)

    def test_an_rfq_quote_is_held_to_the_bound_fee_included(self):
        answer = lambda price, fee, sugg: {"best_quote": {"status": "open", "direction": "buy", "quote_id": "q", "legs": [
            {"instrument_name": "ETH-X", "price": price, "amount": "0.3", "direction": "buy"}]},
            "estimated_fee": fee, "suggested_max_fee": sugg}
        ok, _ = derive.quote_in_bound(answer("40", "1.1", "5"), "sell", 0.3, "ETH-X", 10, 2)
        self.assertEqual(ok["max_fee"], "2.000000")
        none, why = derive.quote_in_bound(answer("36", "1.1", "0"), "sell", 0.3, "ETH-X", 10, 2)
        self.assertIsNone(none)
        self.assertEqual(why, "the best quote pays $9.70 after fees, under the approved $10.00")


class ApprovalCard(unittest.TestCase):
    """What bevo-server files as a skill's own action (docs/butler-sign.md), and nothing else."""

    ROWS = [("Action", "Sell 0.1 ETH"), ("Venue", "Derive"), ("Platform fee", "$0.00 (Virtuals)")]

    def typed(self, rows):
        return venue.approval_typed(rows, "k:1", "0x" + "00" * 32, 1764000300)

    def test_a_good_card_is_the_servers_shape(self):
        typed = self.typed(self.ROWS)
        self.assertEqual(typed["domain"], {"name": "derive.xyz", "version": "1", "chainId": 8453,
                                           "verifyingContract": "0x" + "0" * 32 + "64657269"})
        self.assertEqual(typed["primaryType"], "VenueAction")
        fields = typed["types"]["VenueAction"]
        self.assertEqual([f["name"] for f in fields],
                         ["summary", "venue", "platformFee", "key", "detailsHash", "deadline"])
        self.assertEqual([f["type"] for f in fields][-3:], ["string", "bytes32", "uint64"])
        self.assertEqual(typed["message"]["summary"], "Sell 0.1 ETH")
        self.assertEqual((typed["message"]["platformFee"], typed["message"]["deadline"]), ("$0.00 (Virtuals)", "1764000300"))
        self.assertNotRegex(typed["message"]["summary"].lower(), "butler|bevo|virtuals")
        most = self.typed([("Action", "x")] + [("Row %s" % chr(65 + i), "x") for i in range(7)])
        self.assertLessEqual(len(most["types"]["VenueAction"]), 12)

    def test_what_the_server_refuses_is_never_filed(self):
        bad = [
            self.ROWS + [("lower", "x")],
            self.ROWS + [("Venue", "again")],
            self.ROWS + [("Platform Fee", "same field name")],
            self.ROWS + [("Key", "a binding field's name")],
            self.ROWS + [("Long", "x" * 81)],
            self.ROWS + [("Empty", "")],
            self.ROWS + [("Line", "a\nb")],
            self.ROWS + [("L" + "x" * 40, "label too long")],
            [("Action", "x")],
            [("Venue", "Derive"), ("Action", "x")],
            [("Action", "x")] + [("Row %s" % chr(65 + i), "x") for i in range(8)],
        ]
        for rows in bad:
            with self.assertRaises(venue.Refused, msg=rows):
                self.typed(rows)

    def test_only_the_wallets_signature_over_the_stored_action_in_time(self):
        rows, payload = [list(r) for r in self.ROWS], {"op": "open", "size": "0.1"}
        typed = venue.approval_typed(rows, "k:1", venue.details_hash(rows, payload), 2000)
        state = {"rows": rows, "payload": payload, "typed": typed, "expires_sec": 2000}
        good = {"signature": fake_vault.sign_digest(OWNER_KEY, venue.approval_digest(typed))}
        venue.verify_approval(state, OWNER, good, now=1000)
        cases = [
            (state, {"signature": fake_vault.sign_digest(OTHER_KEY, venue.approval_digest(typed))}, 1000, "not signed by"),
            ({**state, "payload": {**payload, "size": "1"}}, good, 1000, "not the one the card showed"),
            ({**state, "rows": rows[:-1] + [["Platform fee", "$9.00 (Virtuals)"]]}, good, 1000, "not the one the card"),
            (state, good, 2000, "expired"),
        ]
        for st, outcome, now, why in cases:
            with self.assertRaises(venue.Refused) as raised:
                venue.verify_approval(st, OWNER, outcome, now=now)
            self.assertIn(why, str(raised.exception))


# --- the world: acp/bevo-read and Derive, faked ------------------------------------------------

def inst_for(name):
    underlying = name.split("-")[0]
    return {"instrument_name": name, "is_active": True, "minimum_amount": "0.01", "amount_step": "0.01",
            "tick_size": "0.1", "base_fee": "0.5", "taker_fee_rate": "0.0003", "mark_price_fee_rate_cap": "0.125",
            "base_asset_address": ASSET, "base_asset_sub_id": "123",
            "risk_universe_id": 3 if underlying == "SOL" else 1}


UNIVERSES = [
    {"risk_universe_id": 1, "name": "PRIME", "managers": [{"manager_id": 1, "margin_type": "SM", "collaterals": [
        {"name": "USDC", "address": USDC, "min_deposit_usd": "5",
         "erc20": {"underlying_erc20": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "decimals": 6}}]}]},
    {"risk_universe_id": 3, "name": "ALT", "managers": [{"manager_id": 3, "margin_type": "SM", "collaterals": [
        {"name": "USDC", "address": USDC, "min_deposit_usd": "5"}]}]},
]


def sub(sid, manager, usdc, positions=(), orders=()):
    return {"subaccount_id": sid, "manager_id": manager, "risk_universe_id": manager,
            "collaterals": [{"asset_name": "USDC", "amount": str(usdc)}], "positions": list(positions),
            "open_orders": list(orders)}


def kind_of(argv):
    """sign-message (the login), approval (the owner's VenueAction card) or sign-typed-data (Derive's Action)."""
    if argv[:3] == ["acp", "wallet", "sign-message"]:
        return "sign-message"
    typed = json.loads(argv[argv.index("--data") + 1])
    return "approval" if typed.get("primaryType") == "VenueAction" else "sign-typed-data"


class World:
    def __init__(self, subs=None, ticker=None, order_answer=None, quotes=None):
        self.subs = {s["subaccount_id"]: s for s in (subs if subs is not None else [sub(7, 1, 1000)])}
        self.ticker = ticker or {"I": "3000", "M": "20", "a": "21", "b": "19", "maxp": "100", "minp": "0.1"}
        self.order_answer = order_answer
        self.quotes = list(quotes or [])
        self.cards, self.filed, self.http = {}, [], []
        self.next_sub = 50

    # acp and bevo-read
    def run(self, argv, **kw):
        argv = list(argv)
        if argv[:2] == ["bevo-read", "me"]:
            body = {"user": {"agentWalletAddress": OWNER.lower(), "locale": getattr(self, "locale", "en")}}
        elif argv[:2] == ["bevo-wallet", "list"]:
            body = {"wallets": getattr(self, "wallets", [])}
        elif argv[:3] == ["acp", "wallet", "sign-message"] or argv[:2] == ["bevo-wallet", "sign-typed-data"]:
            self.filed.append(argv)
            if getattr(self, "no_wallet_flag", False) and "--wallet" in argv:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr="[wallet] unknown option: --wallet")
            auto = getattr(self, "auto_key", None)
            if auto and "--auto-execute" in argv:
                self.sign(argv, key=auto, auto=True)
                outcome = self.cards[self.flag(argv, "--idempotency-key")]["response"]
                body = {"status": "signed", "ok": True, "signature": outcome["signature"]}
            else:
                body = {"status": "manual_signing_required", "approvalId": len(self.filed)}
        elif argv[:2] == ["bevo-read", "request"]:
            body = self.cards.get(argv[2], {"state": "manual", "approvalStatus": "pending"})
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")

    def flag(self, argv, name):
        return argv[argv.index(name) + 1]

    def card(self, kind="approval"):
        return [a for a in self.filed if kind_of(a) == kind][-1]

    def sign(self, argv=None, key=OWNER_KEY, edit=None, auto=False):
        """The owner signs the last filed card (or `argv`): EIP-191 of its message, or EIP-712 of its
        data (the approval card's own VenueAction, or Derive's Action). `edit` changes the typed data first."""
        argv = argv or self.filed[-1]
        if kind_of(argv) == "sign-message":
            signature = fake_vault.sign_message(key, self.flag(argv, "--message"))
        else:
            typed = json.loads(self.flag(argv, "--data"))
            if edit:
                edit(typed)
            digest = (venue.approval_digest if typed["primaryType"] == "VenueAction" else venue.derive_action_digest)
            signature = fake_vault.sign_digest(key, digest(typed))
        self.cards[self.flag(argv, "--idempotency-key")] = (
            {"state": "executed", "approvalStatus": None, "response": {"signature": signature}} if auto else
            {"state": "manual", "approvalStatus": "confirmed", "approvalOutcome": {"signature": signature}})

    # Derive
    def urlopen(self, request, timeout=None):
        method = request.full_url.split("/v3/")[1]
        params = json.loads(request.data) if request.data else {}
        self.http.append((method, params, dict(request.header_items())))
        handler = getattr(self, "d_" + method.replace("/", "_"), None)
        if handler is None:
            raise AssertionError(method)
        result = handler(params)
        if isinstance(result, Exception):
            raise result
        body = result if isinstance(result, dict) and "error" in result else {"result": result}
        return io.BytesIO(json.dumps(body).encode())

    def d_public_get_instrument(self, p):
        return inst_for(p["instrument_name"])

    def d_public_get_ticker(self, p):
        return self.ticker

    def d_public_get_risk_universes(self, p):
        return UNIVERSES

    def d_private_get_subaccounts(self, p):
        return {"wallet": p["wallet"], "subaccount_ids": sorted(self.subs)}

    def d_private_get_subaccount(self, p):
        return json.loads(json.dumps(self.subs[p["subaccount_id"]]))

    def d_private_transfer_spot(self, p):
        amount = float(p["amount"])
        src = self.subs[p["subaccount_id"]]
        src["collaterals"][0]["amount"] = str(float(src["collaterals"][0]["amount"]) - amount)
        if p["new_subaccount_manager"]:
            self.next_sub += 1
            self.subs[self.next_sub] = sub(self.next_sub, p["new_subaccount_manager"], amount)
        else:
            dst = self.subs[p["to_subaccount_id"]]
            dst["collaterals"][0]["amount"] = str(float(dst["collaterals"][0]["amount"]) + amount)
        return {"status": "ok"}

    def d_private_order(self, p):
        if self.order_answer is not None:
            return self.order_answer(p) if callable(self.order_answer) else self.order_answer
        return {"order": {"order_id": "o-1", "filled_amount": p["amount"], "order_fee": "0.6",
                          "order_status": "filled", "limit_price": p["limit_price"]},
                "trades": [{"trade_price": p["limit_price"], "trade_amount": p["amount"]}]}

    def d_private_get_order(self, p):
        return {"order_id": p["order_id"], "instrument_name": PUT, "direction": "sell", "amount": "0.1",
                "filled_amount": "0", "limit_price": "20", "order_status": "open"}

    def d_private_cancel(self, p):
        return {"order_id": p["order_id"], "order_status": "cancelled"}

    def d_private_withdraw(self, p):
        return {"status": "requested"}

    def d_private_get_withdrawal_history(self, p):
        return {"events": getattr(self, "history", [])}

    def d_private_send_rfq(self, p):
        return {"rfq_id": "r-1"}

    def d_private_rfq_get_best_quote(self, p):
        return self.quotes.pop(0) if self.quotes else {}

    def d_private_execute_quote(self, p):
        return {"quote_id": p["quote_id"], "status": "filled", "fill_pct": "1",
                "legs": [{"price": p["legs"][0]["price"]}], "fee": "0.55"}

    def d_private_cancel_batch_rfqs(self, p):
        return {"cancelled_ids": ["r-1"]}

    def d_private_set_session_key(self, p):
        return {"public_session_key": p["public_session_key"]}

    def calls(self, method):
        return [p for m, p, _ in self.http if m == method]


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = fake_vault.install(self)
        patches = [mock.patch.object(venue, "STATE_DIR", self.tmp.name), mock.patch("time.sleep", lambda s: None),
                   mock.patch.object(venue, "watch", lambda out, key: out),
                   mock.patch.object(derive.transit, "_chain", lambda *a, **k: "0x1312d00"),
                   mock.patch.object(venue, "AUTO_EXECUTE", False), mock.patch.object(venue, "IN_DUTY", False),
                   mock.patch.dict(venue.WALLET, {"override": None})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        derive._PUBLIC.clear()
        self.trade_key()

    def trade_key(self):
        self.vault.put(OWNER, {"wallet": OWNER, "session_key": TRADE_SIGNER, "key": hex(TRADE_KEY),
                               "expiry_sec": 4102444800})

    def run_cli(self, world, *argv, preview=True):
        if preview and argv[:1] == ("withdraw",) and "--preview" not in argv and "--auto-execute" not in argv:
            self.run_cli(world, *argv, "--preview", preview=False)
        derive._PUBLIC.clear()
        out, err = io.StringIO(), io.StringIO()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(venue, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = derive.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else None), err.getvalue()


OPEN = ["open", "--instrument", PUT, "--size", "0.1", "--min-premium", "1.2", "--max-collateral", "300",
        "--idempotency-key", "ot:derive:1:open"]


def rows_of(argv):
    """The card's rows as the owner reads them: the summary is the Action, the rest its reading."""
    typed = json.loads(argv[argv.index("--data") + 1])
    return {"Action": typed["message"]["summary"], **json.loads(argv[argv.index("--reading") + 1])}


class TwoRuns(Harness):
    def test_the_first_run_files_the_approval_and_signs_nothing(self):
        world = World()
        code, out, _ = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0)
        self.assertEqual(out["waiting_for"], "approval")
        card = world.card()
        typed = json.loads(world.flag(card, "--data"))
        self.assertEqual((world.flag(card, "--chain-id"), typed["domain"]["chainId"]), ("8453", 8453))
        self.assertEqual(typed["message"]["key"], "ot:derive:1:open")
        rows = rows_of(card)
        # Every row the owner reads is a field they sign.
        self.assertEqual({venue._field_name(label): value for label, value in rows.items() if label != "Action"},
                         {k: v for k, v in typed["message"].items()
                          if k not in ("summary", "key", "detailsHash", "deadline")})
        self.assertEqual(rows["Action"], "Sell 0.10 %s (opens a put)" % PUT)
        self.assertEqual(rows["Order"], "IOC limit sell 0.10 at 18.4 or more each (bid now 19.0)")
        self.assertEqual(rows["You receive"], "At least $1.20 after fees")
        self.assertEqual(rows["Collateral"], "$300.00 USDC locked until it settles")
        self.assertEqual(rows["Account"], "Derive subaccount 7 (PRIME)")
        self.assertEqual(rows["Platform fee"], "$0.00 (Virtuals)")
        self.assertNotIn("Moves first", rows)
        self.assertEqual(world.calls("private/order"), [])
        self.assertEqual(world.calls("private/transfer_spot"), [])

        code, out, _ = self.run_cli(world, *OPEN)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertEqual(len(world.filed), 1)
        self.assertEqual(world.calls("private/order"), [])

    def test_once_signed_it_places_exactly_the_approved_order_signed_by_the_trading_key(self):
        world = World()
        self.run_cli(world, *OPEN)
        world.sign()
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        [order] = world.calls("private/order")
        self.assertEqual({k: order[k] for k in ("subaccount_id", "instrument_name", "direction", "limit_price", "amount",
                                                "order_type", "time_in_force", "referral_code", "signer")},
                         {"subaccount_id": 7, "instrument_name": PUT, "direction": "sell", "limit_price": "18.4",
                          "amount": "0.1", "order_type": "limit", "time_in_force": "ioc", "referral_code": "virtuals",
                          "signer": TRADE_SIGNER})
        self.assertNotIn("reduce_only", order)
        self.assertNotIn("extra_fee", order)
        data = derive.encode_trade(ASSET, "123", "18.4", "0.10", order["max_fee"], 7, False)
        typed = venue.derive_action(7, order["nonce"], derive.MODULES["trade"], data, order["signature_expiry_sec"],
                                    OWNER, TRADE_SIGNER)
        self.assertEqual(venue.recover_address(venue.derive_action_digest(typed), order["signature"]), TRADE_SIGNER)
        _, _, headers = [h for h in world.http if h[0] == "private/order"][0]
        self.assertEqual(headers["X-derivewallet"], OWNER)
        self.assertEqual(out["filled_size"], 0.1)
        self.assertEqual(out["net_usd"], 1.24)
        self.assertEqual(out["collateral"], "$300.00 USDC")
        self.assertEqual((out["venue_fee_usd"], out["platform_fee_usd"]), (0.6, 0.0))

        code, again, _ = self.run_cli(world, *OPEN)
        self.assertTrue(again["already_done"])
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_a_signature_by_another_key_or_of_other_terms_is_refused_and_nothing_is_signed(self):
        for sign in (dict(key=OTHER_KEY), dict(edit=lambda t: t["message"].update(summary="something else"))):
            world = World()
            self.run_cli(world, *OPEN)
            world.sign(**sign)
            code, _, err = self.run_cli(world, *OPEN)
            self.assertEqual(code, 2, sign)
            self.assertIn("not signed by your wallet", err)
            self.assertEqual(world.calls("private/order"), [])
            self.assertEqual(venue.load_approval("ot:derive:1:open")["status"], "ended")
            venue.drop_approval("ot:derive:1:open")

    def test_a_stored_action_edited_after_the_card_is_refused(self):
        world = World()
        self.run_cli(world, *OPEN)
        world.sign()
        state = venue.load_approval("ot:derive:1:open")
        state["payload"] = {**state["payload"], "tampered": True}
        venue.save_approval(state)
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        self.assertIn("not the one the card showed", err)
        self.assertEqual(world.calls("private/order"), [])

    def test_a_rejected_or_expired_card_does_nothing(self):
        world = World()
        self.run_cli(world, *OPEN)
        world.cards[world.flag(world.card(), "--idempotency-key")] = {"approvalStatus": "rejected"}
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        self.assertEqual(world.calls("private/order"), [])
        # Run again, the key remembers it was turned down: no second card for the owner.
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual((code, len(world.filed)), (2, 1))
        self.assertIn("never filed again", err)
        venue.drop_approval("ot:derive:1:open")

        world = World()
        self.run_cli(world, *OPEN)
        world.sign()
        state = venue.load_approval("ot:derive:1:open")
        state["expires_sec"] = 1
        venue.save_approval(state)
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        self.assertIn("expired", err)
        self.assertEqual(world.calls("private/order"), [])

    def test_the_same_key_for_another_trade_is_refused(self):
        world = World()
        self.run_cli(world, *OPEN)
        code, _, err = self.run_cli(world, *[a if a != "1.2" else "1.0" for a in OPEN])
        self.assertEqual(code, 2)
        self.assertIn("another trade", err)

    def test_an_order_whose_outcome_is_unknown_is_never_sent_twice(self):
        world = World(order_answer=lambda p: urllib.error.URLError("reset"))
        self.run_cli(world, *OPEN)
        world.sign()
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 3)
        self.assertIn("may have taken the order", err)
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 3)
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_nothing_filled_is_refused_and_the_approval_spent(self):
        world = World(order_answer={"order": {"order_id": "o", "filled_amount": "0", "order_status": "cancelled"}})
        self.run_cli(world, *OPEN)
        world.sign()
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        self.assertIn("Nothing was sold", err)
        self.assertEqual(venue.load_approval("ot:derive:1:open")["status"], "ended")
        # "Did it go through?": the same command says what happened and files no second card.
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual((code, out["ok"], len(world.filed)), (2, False, 1))
        self.assertIn("Nothing was sold", err)
        self.assertIn("never filed again", err)
        self.assertEqual(len(world.calls("private/order")), 1)


class Bounds(Harness):
    def test_collateral_above_the_approved_maximum_files_nothing_and_short_usdc_only_warns(self):
        world = World()
        code, _, err = self.run_cli(world, *[a if a != "300" else "299" for a in OPEN])
        self.assertEqual(code, 2)
        self.assertIn("above the approved", err)
        self.assertEqual(world.filed, [])
        world = MarginWorld(subs=[sub(7, 1, 200)])
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertEqual(out["margin"]["initial_margin_usd"], 20.0)
        self.assertIn("Derive's margin after this: initial $20.00", out["margin"]["text"])
        world = World()
        code, out, err = self.run_cli(world, *OPEN[:-1], "ot:derive:9:open")
        self.assertEqual(code, 0, err)
        self.assertNotIn("margin", out)

    def test_a_buy_ceiling_rounds_down_and_the_price_band_refuses(self):
        world = World()
        buy = ["buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "3", "--idempotency-key", "k:buy"]
        self.run_cli(world, *buy)
        rows = rows_of(world.card())
        self.assertEqual(rows["Order"], "IOC limit buy 0.10 at 21.7 or less each (ask now 21.0)")
        self.assertEqual(rows["You pay"], "At most $3.00, fees included")
        world = World()
        self.run_cli(world, *buy[:5], "--max-cost", "2.75", "--idempotency-key", "k:clamp")
        # (2.75 - 0.6018) / 0.1 = 21.48 -> 21.4, never up: the ceiling narrows the allowance.
        self.assertIn("at 21.4 or less", rows_of(world.card())["Order"])
        world = World(ticker={"I": "3000", "M": "20", "a": "21", "b": "19", "minp": "30"})
        code, _, err = self.run_cli(world, *buy[:-1] + ["k:buy2"])
        self.assertEqual(code, 2)
        self.assertIn("price band", err)

    def test_a_floor_the_book_cannot_meet_files_nothing(self):
        held = sub(7, 1, 1000, positions=[{"instrument_name": PUT, "amount": "0.1", "average_price": "15"}])
        world = World(subs=[held], ticker={"I": "3000", "M": "3", "a": "3.1", "b": "2.7"})
        code, _, err = self.run_cli(world, "close", "--instrument", PUT, "--size", "0.1", "--min-proceeds", "0.2",
                                    "--idempotency-key", "k:floor")
        self.assertEqual(code, 2)
        for text in ("nobody", "$0.20", "-$0.28"):
            self.assertIn(text, err)
        self.assertEqual(world.filed, [])
        self.assertEqual(world.calls("private/order"), [])

    def test_a_market_sell_back_has_no_floor_and_reaches_under_the_bid(self):
        held = sub(7, 1, 1000, positions=[{"instrument_name": PUT, "amount": "0.1", "average_price": "15"}])
        close = ["close", "--instrument", PUT, "--size", "0.1", "--order", "market", "--idempotency-key", "k:mkt"]
        world = World(subs=[held], ticker={"I": "3000", "M": "3", "a": "3.1", "b": "2.7"})
        self.run_cli(world, *close)
        self.assertEqual(rows_of(world.card())["Order"], "Market sell 0.10 now at the bid (2.7), none under 2.3, reduce-only")
        world.sign()
        code, _, err = self.run_cli(world, *close)
        self.assertEqual(code, 0, err)
        [order] = world.calls("private/order")
        self.assertEqual((order["order_type"], order["time_in_force"], order["reduce_only"], order["limit_price"]),
                         ("market", "ioc", True, "2.3"))
        world = World(subs=[held], ticker={"I": "3000", "M": "3", "a": "3.1", "b": "2.7", "minp": "2.5"})
        self.run_cli(world, *close[:-1] + ["k:mkt2"])
        self.assertIn("none under 2.5", rows_of(world.card())["Order"])
        world = World(subs=[held], ticker={"I": "3000", "M": "20", "a": "21", "b": "19", "minp": "25"})
        code, _, err = self.run_cli(world, "close", "--instrument", PUT, "--size", "0.1", "--min-proceeds", "1",
                                    "--idempotency-key", "k:band")
        self.assertEqual(code, 2)
        self.assertIn("price band", err)
        self.assertEqual(world.filed, [])

    def test_a_market_buy_needs_a_ceiling_and_shows_the_book(self):
        buy = ["buy", "--instrument", PUT, "--size", "0.1", "--order", "market", "--idempotency-key", "k:mb"]
        world = World()
        code, _, err = self.run_cli(world, *buy)
        self.assertEqual(code, 2)
        self.assertEqual(world.filed, [])
        self.run_cli(world, *buy[:-2], "--max-cost", "3", "--idempotency-key", "k:mb2")
        rows = rows_of(world.card())
        self.assertEqual(rows["Order"], "Market buy 0.10 now at the ask (21.0), none over 23.1")
        self.assertTrue(rows["You pay"].startswith("About $2.10 at the ask now"))
        self.assertTrue(rows["You pay"].endswith("at most $3.00"))

    def test_a_ceiling_under_the_ask_is_refused_before_any_card(self):
        world = World()
        code, _, err = self.run_cli(world, "buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "2.6",
                                    "--idempotency-key", "k:cap")
        self.assertEqual(code, 2)
        self.assertIn("nobody on Derive's book sells inside your ceiling", err)
        self.assertEqual(world.filed, [])

    def test_the_order_is_never_re_priced_after_the_card(self):
        world = World()
        self.run_cli(world, *OPEN)
        world.sign()
        world.ticker = {"I": "3000", "M": "20", "a": "11", "b": "10"}
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(world.calls("private/order")[0]["limit_price"], "18.4")

    def test_a_fill_under_the_approved_limit_is_an_anomaly(self):
        world = World(order_answer=lambda p: {
            "order": {"order_id": "o-1", "filled_amount": p["amount"], "order_fee": "0.6", "order_status": "filled"},
            "trades": [{"trade_price": "18.0", "trade_amount": p["amount"]}]})
        self.run_cli(world, *OPEN)
        world.sign()
        code, _, _ = self.run_cli(world, *OPEN)
        self.assertEqual(code, 3)

    def test_a_market_order_is_refused_in_a_duty(self):
        world = World()
        code, _, err = self.run_cli(world, "buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "3",
                                    "--order", "market", "--wallet", self.OTHER, "--auto-execute",
                                    "--idempotency-key", "k:duty")
        self.assertEqual(code, 2)
        self.assertEqual(world.http, [])

    OTHER = "0x" + "ab" * 20

    def test_book_limit_reaches_past_the_book_and_stays_in_the_band(self):
        band = {"minp": "2.5", "maxp": "22"}
        self.assertEqual(derive.book_limit("sell", 19.0, "0.1", {}, 0.03, 2), 18.4)
        self.assertEqual(derive.book_limit("sell", 2.7, "0.1", {}, 0.10, 4), 2.3)
        self.assertEqual(derive.book_limit("sell", 2.7, "0.1", band, 0.10, 4), 2.5)
        self.assertEqual(derive.book_limit("sell", 0.2, "0.1", {}, 0.10, 4), 0.1)
        self.assertEqual(derive.book_limit("buy", 21.0, "0.1", {}, 0.03, 2), 21.7)
        self.assertEqual(derive.book_limit("buy", 21.0, "0.1", {}, 0.10, 4), 23.1)
        self.assertEqual(derive.book_limit("buy", 21.0, "0.1", band, 0.10, 4), 22.0)

    def test_a_resting_close_is_refused_and_a_close_is_reduce_only(self):
        held = sub(7, 1, 1000, positions=[{"instrument_name": PUT, "amount": "0.2", "average_price": "15"}])
        world = World(subs=[held])
        code, _, err = self.run_cli(world, "close", "--instrument", PUT, "--size", "0.1", "--min-price", "20",
                                    "--order", "gtc", "--idempotency-key", "k:c")
        self.assertEqual(code, 2)
        self.assertIn("cannot keep a close waiting", err)
        close = ["close", "--instrument", PUT, "--size", "0.1", "--min-proceeds", "1", "--idempotency-key", "k:c2"]
        self.run_cli(world, *close)
        self.assertIn("reduce-only", rows_of(world.card())["Order"])
        world.sign()
        code, out, err = self.run_cli(world, *close)
        self.assertEqual(code, 0, err)
        self.assertTrue(world.calls("private/order")[0]["reduce_only"])
        self.assertEqual(world.calls("private/order")[0]["direction"], "sell")

    def test_an_accepted_order_remembers_where_it_was_placed_from(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        duty = "11111111-2222-3333-4444-555555555555"
        env = {"BEVO_SKILL_DATA_DIR": data.name, "BEVO_SESSION_ID": "agent:main:bevo:duty:" + duty}
        world = World()
        resting = ["open", "--instrument", PUT, "--size", "0.1", "--max-collateral", "300", "--order", "gtc",
                   "--min-price", "25", "--idempotency-key", "k:pf"]
        with mock.patch.dict(os.environ, env):
            self.run_cli(world, *resting)
            world.sign()
            code, _, err = self.run_cli(world, *resting)
            self.assertEqual(code, 0, err)
            self.assertEqual(venue.placed_from_of(OWNER, PUT), {"dutyId": duty})
            self.assertIsNone(venue.placed_from_of(OWNER, "ETH-20261225-2000-P"))

    def test_a_post_only_that_would_cross_is_refused(self):
        world = World(order_answer={"error": {"code": 11008, "message": "post only would cross"}})
        resting = ["open", "--instrument", PUT, "--size", "0.1", "--max-collateral", "300", "--order", "post-only",
                   "--min-price", "25", "--idempotency-key", "k:po"]
        self.run_cli(world, *resting)
        self.assertEqual(rows_of(world.card())["You receive"], "$25.0 per contract or more, before fees")
        world.sign()
        code, _, err = self.run_cli(world, *resting)
        self.assertEqual(code, 2)
        self.assertIn("post-only refused it", err)
        order = world.calls("private/order")[0]
        self.assertEqual(order["time_in_force"], "post_only")
        # Signed to live until the option expires, not the IOC's five minutes.
        self.assertGreater(order["signature_expiry_sec"], derive.parse_option(PUT)["expiry_sec"] - 60)


class Funding(Harness):
    def test_an_alt_option_opens_the_alt_subaccount_from_prime_first(self):
        world = World(subs=[sub(7, 1, 1000)])
        args = ["open", "--instrument", SOL_PUT, "--size", "0.1", "--min-premium", "0.1", "--max-collateral", "15",
                "--idempotency-key", "k:sol"]
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        rows = rows_of(world.card())
        self.assertEqual(rows["Account"], "A new Derive ALT subaccount")
        self.assertEqual(rows["Moves first"], "Up to $15.00 USDC into it from your other Derive accounts")
        self.assertEqual(world.calls("private/transfer_spot"), [])
        world.sign()
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        [transfer] = world.calls("private/transfer_spot")
        self.assertEqual((transfer["subaccount_id"], transfer["to_subaccount_id"], transfer["new_subaccount_manager"],
                          transfer["amount"], transfer["max_fee_usd"], transfer["signer"]),
                         (7, 0, 3, "15.00", "1.00", TRADE_SIGNER))
        self.assertEqual(world.calls("private/order")[0]["subaccount_id"], 51)
        self.assertEqual(out["moved_first"], {"usd": 15.0, "created_subaccount": True, "account": "ALT"})

    def test_only_the_gap_moves_and_a_shortfall_moves_what_there_is(self):
        world = World(subs=[sub(7, 1, 1000), sub(9, 3, 4)])
        args = ["open", "--instrument", SOL_PUT, "--size", "0.1", "--min-premium", "0.1", "--max-collateral", "15",
                "--idempotency-key", "k:sol2"]
        self.run_cli(world, *args)
        self.assertEqual(rows_of(world.card())["Moves first"], "Up to $11.00 USDC into it from your other Derive accounts")
        world.sign()
        self.run_cli(world, *args)
        [transfer] = world.calls("private/transfer_spot")
        self.assertEqual((transfer["to_subaccount_id"], transfer["amount"], transfer["max_fee_usd"]), (9, "11.00", "0.00"))
        world = World(subs=[sub(7, 1, 5)])
        code, _, err = self.run_cli(world, "buy", "--instrument", SOL_PUT, "--size", "0.1", "--max-cost", "15",
                                    "--idempotency-key", "k:sol3")
        self.assertEqual(code, 2)
        self.assertIn("takes Derive's $5.01 minimum", err)
        self.assertEqual(world.filed, [])
        world = World(subs=[sub(7, 1, 1000), sub(9, 3, 4)])
        world.subs[7]["positions"] = [{"instrument_name": PUT, "amount": "-0.33", "average_price": "20"}]
        args = ["buy", "--instrument", SOL_PUT, "--size", "0.1", "--max-cost", "15", "--idempotency-key", "k:sol5"]
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(rows_of(world.card())["Moves first"], "Up to $10.00 USDC into it from your other Derive accounts")

    def test_a_gap_grown_past_the_approved_move_trades_nothing(self):
        world = World(subs=[sub(7, 1, 1000), sub(9, 3, 4)])
        args = ["open", "--instrument", SOL_PUT, "--size", "0.1", "--min-premium", "0.1", "--max-collateral", "15",
                "--idempotency-key", "k:sol4"]
        self.run_cli(world, *args)
        world.sign()
        world.subs[9]["collaterals"][0]["amount"] = "1"
        code, _, err = self.run_cli(world, *args)
        self.assertEqual(code, 2)
        self.assertIn("more than the $11.00 you approved", err)
        self.assertEqual(world.calls("private/order"), [])
        self.assertEqual(world.calls("private/transfer_spot"), [])


class Rfq(Harness):
    def test_takes_the_first_quote_inside_the_bound_and_cancels_the_rfq(self):
        quote = lambda price: {"best_quote": {"status": "open", "direction": "sell", "quote_id": "q-" + price, "legs": [
            {"instrument_name": PUT, "price": price, "amount": "0.10", "direction": "sell"}]}, "estimated_fee": "0.5"}
        world = World(quotes=[quote("40"), quote("20")])
        args = ["buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "3", "--order", "rfq",
                "--idempotency-key", "k:rfq"]
        self.run_cli(world, *args)
        self.assertNotIn("Max fee", rows_of(world.card()))
        world.sign()
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        [execute] = world.calls("private/execute_quote")
        self.assertEqual((execute["quote_id"], execute["direction"], execute["max_fee"]), ("q-20", "buy", "1"))
        data = derive.encode_rfq_execute("buy", "1", [{"instrument_name": PUT, "asset": ASSET, "sub_id": "123",
                                                       "price": "20", "amount": "0.10", "direction": "sell"}])
        typed = venue.derive_action(7, execute["nonce"], derive.MODULES["rfq"], data, execute["signature_expiry_sec"],
                                    OWNER, TRADE_SIGNER)
        self.assertEqual(venue.recover_address(venue.derive_action_digest(typed), execute["signature"]), TRADE_SIGNER)
        self.assertEqual(len(world.calls("private/cancel_batch_rfqs")), 1)
        self.assertEqual(out["route"], "rfq")
        self.assertEqual(out["total_cost_usd"], 2.55)


class Languages(Harness):
    """Every word the owner reads on a card or a note is in their app language; what is signed still
    checks, and the signed field names stay English."""

    def card_for(self, locale):
        world = World()
        world.locale = locale
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        return world, world.card()

    def test_a_korean_card_says_it_in_korean_and_still_trades(self):
        world, card = self.card_for("ko-KR")
        typed = json.loads(world.flag(card, "--data"))
        self.assertEqual(typed["message"]["summary"], "%s 0.10 매도 (풋 신규)" % PUT)
        reading = json.loads(world.flag(card, "--reading"))
        self.assertEqual(reading["받는 금액"], "수수료 후 최소 $1.20")
        self.assertEqual(reading["담보"], "$300.00 USDC, 정산 시까지 묶임")
        self.assertEqual(world.flag(card, "--purpose"), "이 Derive 매도 승인")
        # The signed field names are the English ones bevo-server takes; every value fits the card.
        names = [f["name"] for f in typed["types"]["VentureAction" if False else "VenueAction"]]
        self.assertIn("youReceive", names)
        self.assertTrue(all(0 < len(v) <= 80 for k, v in typed["message"].items() if k not in ("detailsHash",)))
        world.sign()
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_a_chinese_card_and_its_note(self):
        world, card = self.card_for("zh-CN")
        typed = json.loads(world.flag(card, "--data"))
        self.assertEqual(typed["message"]["summary"], "卖出 0.10 %s（开仓看跌期权）" % PUT)
        self.assertIn("订单", json.loads(world.flag(card, "--reading")))
        line = venue.outcome_line({"op": "open", "instrument": PUT, "filled_size": 0.1, "avg_price": 18.1,
                                   "net_usd": 1.21, "side": "sell"})
        self.assertEqual(line, "完成：在 Derive 卖出 0.1 %s，每张 $18.10；扣费后您收到 $1.21。" % PUT)

    def test_an_unknown_or_unread_language_is_english(self):
        world, card = self.card_for("fr")
        self.assertEqual(json.loads(world.flag(card, "--data"))["message"]["summary"],
                         "Sell 0.10 %s (opens a put)" % PUT)
        with mock.patch.object(venue, "owner_profile", lambda: (_ for _ in ()).throw(RuntimeError("down"))):
            self.assertEqual(venue.say("n_done"), "Done: what you approved on Derive went through.")

    def test_every_language_has_every_word(self):
        for code in ("ko", "zh"):
            self.assertEqual(set(venue.WORDS[code]), set(venue.WORDS["en"]), code)


class AnotherWallet(Harness):
    OTHER = "0x2222222222222222222222222222222222222222"

    def row(self, bound=None, label="old-options"):
        return {"walletId": "w-9", "label": label, "chainType": "ethereum", "address": self.OTHER.lower(),
                "status": "active", "boundDutyId": bound}

    def test_a_chat_never_acts_for_a_wallet_bound_to_a_duty(self):
        for argv in (["deposit", "--amount", "20", "--idempotency-key", "k:d"],
                     ["withdraw", "--all", "--idempotency-key", "k:w"],
                     ["setup"],
                     OPEN[:-2] + ["--idempotency-key", "k:o"],
                     ["cancel", "--order-id", "o-1", "--idempotency-key", "k:c"]):
            world = World()
            world.wallets = [self.row(bound="duty-1")]
            code, out, err = self.run_cli(world, *argv, "--wallet", "old-options")
            self.assertEqual(code, 2, argv)
            self.assertEqual((out["ok"], out["error"]["code"]), (False, "refused"))
            self.assertIn("Delete or stop that duty: its teardown brings the money home", err)
            self.assertNotIn("acp options", err)
            self.assertEqual((world.filed, world.http), ([], []), argv)

    def test_a_wallet_no_list_names_is_refused(self):
        world = World()
        world.wallets = [self.row()]
        code, out, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:w", "--wallet", "nope")
        self.assertEqual(code, 2)
        self.assertIn("no Butler EVM wallet is named nope", err)
        self.assertEqual(world.filed, [])

    def test_a_free_wallet_is_only_closed_out_from_a_chat(self):
        for argv in (["deposit", "--amount", "20", "--idempotency-key", "k:d"], OPEN[:-2] + ["--idempotency-key", "k:o"],
                     ["buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "5", "--idempotency-key", "k:b"]):
            world = World()
            world.wallets = [self.row()]
            code, out, err = self.run_cli(world, *argv, "--wallet", "old-options")
            self.assertEqual(code, 2, argv)
            self.assertIn("only closes out", err)
            self.assertEqual(world.filed, [], argv)

    def test_a_free_wallet_s_cards_are_its_own(self):
        world = World()
        world.wallets = [self.row()]
        code, out, err = self.run_cli(world, "setup", "--wallet", "old-options")
        self.assertEqual((code, out["waiting_for"]), (0, "signature"), err)
        self.assertEqual(len(world.filed), 2)
        for argv in world.filed:
            self.assertEqual(argv[argv.index("--wallet") + 1], "w-9")
            self.assertNotIn("--auto-execute", argv)
        typed = json.loads(world.card("sign-typed-data")[world.card("sign-typed-data").index("--data") + 1])
        self.assertEqual(typed["message"]["owner"], venue.checksummed(self.OTHER))

    def test_a_runtime_that_cannot_name_the_wallet_files_nothing_as_the_main_one(self):
        world = World()
        world.wallets = [self.row()]
        world.no_wallet_flag = True
        code, out, err = self.run_cli(world, "setup", "--wallet", "w-9")
        self.assertEqual(code, 2)
        self.assertIn("cannot yet file a card for a wallet other than the AI Wallet", err)
        self.assertEqual(len(world.filed), 1)
        self.assertTrue(all("--wallet" in argv for argv in world.filed))

    def test_reading_it_is_fine(self):
        world = World()
        code, out, err = self.run_cli(world, "orders", "--wallet", self.OTHER)
        self.assertNotIn("own duty", err)


class RfqTakerProtection(Harness):
    def test_a_quote_dearer_than_the_book_is_said_as_such_not_as_no_quote(self):
        quote = {"best_quote": {"status": "open", "direction": "sell", "quote_id": "q-1", "legs": [
            {"instrument_name": PUT, "price": "20", "amount": "0.10", "direction": "sell"}]}, "estimated_fee": "0.5"}
        world = World(quotes=[quote])
        # Derive's own answer, live 2026-12-07: code 11110 and the two costs, no "taker" in the text.
        world.d_private_execute_quote = lambda p: {"error": {"code": 11110, "message": "Taker protection",
                                                             "data": '{"orderbook_total_cost":"1.9",'
                                                                     '"quote_total_cost":"2.0"}'}}
        args = ["buy", "--instrument", PUT, "--size", "0.1", "--max-cost", "3", "--order", "rfq",
                "--idempotency-key", "k:rfq-tp"]
        self.run_cli(world, *args)
        world.sign()
        with mock.patch.object(derive, "RFQ_WINDOW_SEC", 0.3):
            code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 2, err)
        self.assertIn("a maker quoted $2.00 for the premium, but the order book charged $1.90", err)
        self.assertIn("the order book is the better price now", err)
        self.assertNotIn("no maker quoted", err)
        self.assertEqual(len(world.calls("private/cancel_batch_rfqs")), 1)


class Withdraw(Harness):
    def test_the_owner_signs_the_withdrawal_and_free_usdc_is_gathered_first(self):
        world = World(subs=[sub(7, 1, 10), sub(9, 3, 20)])
        args = ["withdraw", "--amount", "25", "--idempotency-key", "k:w"]
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "signature")
        login = world.card("sign-message")
        stamp = world.flag(login, "--message")
        self.assertRegex(stamp, r"^\d{13}$")
        action = world.card("sign-typed-data")
        typed = json.loads(world.flag(action, "--data"))
        self.assertEqual((typed["message"]["module"], typed["message"]["signer"], typed["message"]["subaccountId"]),
                         (derive.MODULES["withdrawal"], OWNER, "7"))
        self.assertEqual(typed["message"]["data"], derive.encode_withdrawal(USDC, "1", OWNER, "25", 6))
        reading = json.loads(world.flag(action, "--reading"))
        # The To row is the recipient the signed data pays, in full: the one row the owner must check.
        self.assertEqual(reading, {"Action": "Withdraw USDC to your wallet", "Amount": "$25.00 USDC", "To": OWNER,
                                   "Network": "Ethereum", "Fee": "Up to $1.00 (Derive)",
                                   "Gathers first": "$15.00 into subaccount 7"})
        self.assertTrue(all(len(k) <= 40 and 0 < len(v) <= 80 for k, v in reading.items()), reading)
        self.assertEqual(world.calls("private/withdraw"), [])
        world.sign(login)
        code, out, _ = self.run_cli(world, *args)
        self.assertEqual(out["waiting_for"], "signature")
        world.sign(action)
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        [transfer] = world.calls("private/transfer_spot")
        self.assertEqual((transfer["subaccount_id"], transfer["to_subaccount_id"], transfer["amount"]), (9, 7, "15.00"))
        [(_, body, headers)] = [h for h in world.http if h[0] == "private/withdraw"]
        self.assertEqual((body["subaccount_id"], body["amount_in_underlying"], body["max_fee_usd"], body["signer"],
                          body["recipient"]), (7, "25", "1", OWNER, OWNER))
        self.assertEqual(headers["X-deriveTimestamp".capitalize()], stamp)
        code, again, _ = self.run_cli(world, *args)
        self.assertTrue(again["already_done"])
        self.assertEqual(len(world.calls("private/withdraw")), 1)

    def test_no_withdrawal_is_sent_without_the_wallets_balance_before_it_and_the_same_key_tries_again(self):
        world = World(subs=[sub(7, 1, 30)])
        args = ["withdraw", "--all", "--idempotency-key", "k:all"]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))

        def down(*a, **k):
            raise venue.Unreadable("could not reach ethereum-rpc.publicnode.com")
        with mock.patch.object(derive.transit, "_chain", down):
            code, _, err = self.run_cli(world, *args)
        self.assertEqual(code, 1)
        self.assertIn("could not be read before the withdrawal", err)
        self.assertEqual(world.calls("private/withdraw"), [])
        self.assertEqual(derive.transit._read()["records"], {})
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/withdraw")), 1)
        [rec] = derive.transit._read()["records"][OWNER.lower()]
        self.assertIn("wallet", rec)

    def test_a_withdrawal_over_the_cover_only_warns(self):
        held = {"instrument_name": PUT, "amount": "-0.1", "average_price": "20"}
        world = MarginWorld(subs=[sub(7, 1, 310, positions=[held])])
        code, out, err = self.run_cli(world, "withdraw", "--amount", "25", "--idempotency-key", "k:w2")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["margin"]["usdc"], 285.0)
        self.assertIn("against $285.00 of USDC", out["margin"]["text"])

    def test_a_withdrawal_signed_by_another_wallet_is_refused(self):
        world = World(subs=[sub(7, 1, 10)])
        args = ["withdraw", "--amount", "5", "--idempotency-key", "k:w3"]
        self.run_cli(world, *args)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"), key=OTHER_KEY)
        code, _, err = self.run_cli(world, *args)
        self.assertEqual(code, 2)
        self.assertIn("not signed by your wallet", err)
        self.assertEqual(world.calls("private/withdraw"), [])


class CancelAndOrders(Harness):
    def test_cancel_waits_for_approval_then_cancels(self):
        world = World()
        args = ["cancel", "--order-id", "o-9", "--subaccount", "7", "--idempotency-key", "k:x"]
        code, out, _ = self.run_cli(world, *args)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertEqual(rows_of(world.card())["Action"], "Cancel resting order o-9")
        self.assertEqual(world.calls("private/cancel"), [])
        world.sign()
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(world.calls("private/cancel"), [{"subaccount_id": 7, "order_id": "o-9", "instrument_name": PUT}])

    def test_orders_lists_what_rests(self):
        order = {"order_id": "o-2", "instrument_name": PUT, "direction": "sell", "amount": "0.1", "filled_amount": "0",
                 "limit_price": "20", "order_status": "open"}
        world = World(subs=[sub(7, 1, 1000, orders=[order])])
        code, out, _ = self.run_cli(world, "orders")
        self.assertEqual(code, 0)
        self.assertEqual([o["order_id"] for o in out["orders"]], ["o-2"])
        self.assertEqual(out["reserved_usd"], 300.0)
        self.assertEqual(world.filed, [])


class TradingKey(Harness):
    def trade_key(self):
        pass

    def test_two_owner_cards_register_a_key_that_can_trade_and_move_but_never_withdraw(self):
        world = World()
        code, out, _ = self.run_cli(world, "login")
        self.assertEqual(out["waiting_for"], "signature")
        typed = json.loads(world.flag(world.card("sign-typed-data"), "--data"))
        data = typed["message"]["data"]
        words = [int(data[2 + 64 * i: 66 + 64 * i], 16) for i in range((len(data) - 2) // 64)]
        self.assertEqual(words[4:9], [4, 6, 10, 12, 13])
        self.assertEqual(words[-1], 0)
        self.assertTrue(set(words[5:9]).isdisjoint({0, 1, 11}))
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        code, out, err = self.run_cli(world, "login")
        self.assertEqual(code, 0, err)
        [body] = world.calls("private/set_session_key")
        self.assertEqual(body["protocol_scopes"], ["trade:orderbook:option", "trade:rfq:option",
                                                   "transfer:existing_subaccount", "transfer:new_subaccount"])
        self.assertEqual((body["offchain_scopes"], body["label"]), (["account_info"], "butler-derive-xyz"))
        held = self.vault.items[OWNER.lower()]
        self.assertNotIn("header", held)
        self.assertNotIn("key", held)
        self.assertEqual(held["address"], body["public_session_key"])
        self.assertEqual(list(self.vault.keys[OWNER.lower()]), [body["public_session_key"].lower()])
        self.assertNotIn("pending", held)
        secret = "%064x" % self.vault.keys[OWNER.lower()][body["public_session_key"].lower()]
        self.assertNotIn(secret, json.dumps(venue._SESSIONS))
        for name in os.listdir(self.tmp.name):
            with open(os.path.join(self.tmp.name, name)) as fh:
                self.assertNotIn(secret, fh.read(), name)

    def test_a_renewed_key_drops_the_old_one_from_the_vault(self):
        self.vault.put(OWNER, {"wallet": OWNER, "session_key": TRADE_SIGNER, "key": hex(TRADE_KEY),
                               "expiry_sec": int(venue.time.time()) + 86400})
        world = World()
        self.run_cli(world, "login")
        self.assertEqual(len(self.vault.keys[OWNER.lower()]), 2)
        world.sign(world.card("sign-message"))
        world.sign(world.card("sign-typed-data"))
        code, out, err = self.run_cli(world, "login")
        self.assertEqual(code, 0, err)
        [body] = world.calls("private/set_session_key")
        self.assertEqual(list(self.vault.keys[OWNER.lower()]), [body["public_session_key"].lower()])

    def test_a_signature_that_does_not_recover_to_the_key_is_never_sent(self):
        Harness.trade_key(self)
        self.vault.forge = OTHER_KEY
        world = World()
        code, out, err = self.run_cli(world, "orders")
        self.assertNotEqual(code, 0)
        self.assertIn("did not recover", err)
        self.assertEqual(world.http, [])

    def test_a_duty_s_hands_free_signatures_register_the_key_on_the_next_run(self):
        world = World()
        self.run_cli(world, "login")
        world.sign(world.card("sign-message"), auto=True)
        world.sign(world.card("sign-typed-data"), auto=True)
        code, out, err = self.run_cli(world, "login")
        self.assertEqual(code, 0, err)
        [body] = world.calls("private/set_session_key")
        self.assertEqual(self.vault.items[OWNER.lower()]["address"], body["public_session_key"])

    def key_card_rows(self, locale):
        world = World()
        world.locale = locale
        self.run_cli(world, "login")
        card = world.card("sign-typed-data")
        reading = json.loads(world.flag(card, "--reading"))
        # bevo-server takes at most 8 rows, labels of 40 characters and values of 80; over that it files nothing.
        self.assertLessEqual(len(reading), 8)
        self.assertTrue(all(len(k) <= 40 and 0 < len(v) <= 80 for k, v in reading.items()), reading)
        self.assertLessEqual(len(world.flag(card, "--purpose")), 140)
        return reading

    def test_the_key_card_reads_what_the_key_may_do(self):
        reading = self.key_card_rows("en")
        self.assertEqual(list(reading), ["Action", "Permitted", "Not permitted", "Key", "Valid until"])
        self.assertEqual(reading["Not permitted"], "Withdrawals, or sending funds out of your Derive account")
        self.assertRegex(reading["Valid until"], r"^\d{1,2} [A-Z][a-z]{2} \d{4} \(365 days\)$")

    def test_the_key_card_in_korean(self):
        reading = self.key_card_rows("ko-KR")
        self.assertEqual(list(reading), ["작업", "허용", "허용 안 됨", "키", "유효 기한"])
        self.assertRegex(reading["유효 기한"], r"^\d{4}년 \d{1,2}월 \d{1,2}일 \(365일\)$")

    def test_the_key_card_in_chinese(self):
        reading = self.key_card_rows("zh-CN")
        self.assertEqual(list(reading), ["操作", "允许", "不允许", "密钥", "有效期至"])
        self.assertRegex(reading["有效期至"], r"^\d{4}年\d{1,2}月\d{1,2}日（365天）$")

    def test_the_key_s_expiry_reads_as_a_date_and_its_days(self):
        expiry = 1804404567
        self.assertEqual(venue.valid_until(expiry, expiry - 90 * 86400), "7 Mar 2027 (90 days)")

    def test_a_card_the_server_never_filed_is_asked_anew_not_read_forever(self):
        world = World()
        self.run_cli(world, "login")
        refused = world.flag(world.card("sign-message"), "--idempotency-key")
        answer = world.run

        def run(argv, **kw):
            if list(argv[:3]) == ["bevo-read", "request", refused]:
                return subprocess.CompletedProcess(argv, 1, stdout="", stderr=json.dumps(
                    {"state": "not_found", "idempotencyKey": refused, "route": "execute"}))
            return answer(argv, **kw)

        world.run = run
        code, _, err = self.run_cli(world, "login")
        self.assertEqual(code, 2, err)
        self.assertIn("run it again to ask anew", err)
        self.assertNotIn("pending", self.vault.items[OWNER.lower()])
        self.assertEqual(self.vault.keys[OWNER.lower()], {})
        filed = len(world.filed)
        code, out, _ = self.run_cli(world, "login")
        self.assertEqual(out["waiting_for"], "signature")
        self.assertEqual(len(world.filed), filed + 2)

    def test_a_trade_without_the_key_asks_for_it_first(self):
        world = World()
        code, out, _ = self.run_cli(world, *OPEN)
        self.assertEqual(out["waiting_for"], "signature")
        self.assertFalse([a for a in world.filed if kind_of(a) == "approval"])


class MarginWorld(World):
    """Derive's margin engine, faked as the live one answers (headroom: collateral less requirement):
    `per` of initial margin per contract short, and `extra` more for each other position held."""

    def __init__(self, *a, per=200.0, extra=0.0, down=False, **k):
        super().__init__(*a, **k)
        self.per, self.extra, self.down = per, extra, down

    def d_public_get_margin(self, p):
        if self.down:
            return urllib.error.HTTPError("https://api.derive.xyz", 503, "down", {}, io.BytesIO(b""))
        held = float(p["simulated_collaterals"][0]["amount"])
        short = sum(abs(float(x["amount"])) for x in p.get("simulated_position_changes", []))
        need = self.per * short + self.extra * len(p["simulated_positions"])
        return {"post_initial_margin": str(held - need), "post_maintenance_margin": str(held - need * 0.7),
                "is_valid_trade": held >= need}


OPEN_PART = ["open", "--instrument", PUT, "--size", "0.1", "--min-premium", "1.2", "--max-collateral", "90",
             "--collateral-pct", "30", "--idempotency-key", "ot:derive:2:open"]


class PartCollateral(Harness):
    def test_chat_may_post_part_collateral_after_the_whole_account_warning(self):
        call = {"instrument_name": "ETH-20261225-3500-C", "amount": "1", "average_price": "5", "mark_price": "5"}
        world = MarginWorld(subs=[sub(7, 1, 1000, positions=[call])])
        code, out, err = self.run_cli(world, *OPEN_PART)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "approval")
        rows = rows_of(world.card())
        self.assertEqual(rows["Collateral"], "$90.00 USDC posted, 30% of $300.00; Derive may close it out")
        self.assertLessEqual(len(rows["Collateral"]), 80)
        self.assertIn("everything in your Derive PRIME account, not just the $90.00", out["disclosure"])
        self.assertIn("$1,000.00 there now", out["disclosure"])
        whole, alone = world.calls("public/get_margin")[-2:]
        self.assertEqual((alone["simulated_collaterals"][0]["amount"], alone["simulated_positions"]), ("90.000000", []))
        self.assertEqual(whole["simulated_collaterals"][0]["amount"], "1001.900000")
        self.assertEqual(whole["simulated_positions"], [{"instrument_name": "ETH-20261225-3500-C", "amount": "1.00000000"}])
        self.assertEqual(whole["simulated_position_changes"], [{"instrument_name": PUT, "amount": "-0.10000000"}])
        world.sign()
        code, out, err = self.run_cli(world, *OPEN_PART)
        self.assertEqual(code, 0, err)
        self.assertEqual((out["collateral"], out["collateral_pct"]), ("$90.00 USDC", 30))
        self.assertEqual(out["margin"]["warnings"], [])
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_the_share_is_bound_into_the_approval_and_capped_by_max_collateral(self):
        world = MarginWorld()
        code, _, err = self.run_cli(world, *[a if a != "90" else "89" for a in OPEN_PART])
        self.assertEqual(code, 2)
        self.assertIn("above the approved 89", err)
        args = types.SimpleNamespace(instrument=PUT, size=0.1, order="ioc", op="open", min_premium=1.2,
                                     max_collateral=90, min_price=None, collateral_pct=30.0)
        intent, _ = derive.trade_intent(args)
        self.assertEqual(intent["collateral_pct"], 30)
        full, _ = derive.trade_intent(types.SimpleNamespace(**{**vars(args), "collateral_pct": None}))
        self.assertNotIn("collateral_pct", full)
        self.assertEqual(derive.trade_intent(types.SimpleNamespace(**{**vars(args), "collateral_pct": 100.0}))[0], full)
        self.run_cli(world, *OPEN)
        code, _, err = self.run_cli(world, *OPEN[:-1], "ot:derive:1:open", "--collateral-pct", "30")
        self.assertEqual(code, 2)
        self.assertIn("used for another trade", err)

    def test_an_unread_or_thin_margin_only_warns_and_the_order_goes(self):
        world = MarginWorld(down=True)
        code, out, err = self.run_cli(world, *OPEN_PART)
        self.assertEqual(code, 0, err)
        self.assertTrue(out["margin"]["unknown"])
        self.assertIn("margin could not be read", out["margin"]["text"])
        self.assertIn("Derive decides", out["margin"]["text"])
        world = MarginWorld(per=700)
        code, out, err = self.run_cli(world, *OPEN_PART[:-1], "k:thin:open")
        self.assertEqual(code, 0, err)
        self.assertTrue(any("1.5x" in w for w in out["margin"]["warnings"]))
        call = {"instrument_name": "ETH-20261225-3500-C", "amount": "1", "average_price": "5", "mark_price": "5"}
        world = MarginWorld(subs=[sub(7, 1, 1000, positions=[call])], extra=990)
        code, out, err = self.run_cli(world, *OPEN_PART[:-1], "k:cushion:open")
        self.assertEqual(code, 0, err)
        self.assertIn("may reject the order", out["margin"]["text"])
        world.sign()
        code, out, err = self.run_cli(world, *OPEN_PART[:-1], "k:cushion:open")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/order")), 1)
        self.assertEqual(self.run_cli(MarginWorld(down=True), *OPEN)[0], 0)

    def test_run_two_carries_the_margin_again_and_sends_the_order(self):
        world = MarginWorld()
        self.run_cli(world, *OPEN_PART)
        world.sign()
        world.per = 700
        code, out, err = self.run_cli(world, *OPEN_PART)
        self.assertEqual(code, 0, err)
        self.assertTrue(any("1.5x" in w for w in out["margin"]["warnings"]))
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_resting_market_rfq_and_call_rules(self):
        world = MarginWorld()
        for order, extra in (("gtc", ["--min-price", "20"]), ("post-only", ["--min-price", "20"]), ("market", [])):
            argv = [a for a in OPEN_PART if a not in ("--min-premium", "1.2")] + ["--order", order] + extra
            code, _, err = self.run_cli(world, *argv)
            self.assertEqual(code, 2, order)
            self.assertIn("immediate order (ioc) or an RFQ", err)
        call = ["open", "--instrument", "ETH-20261225-3500-C", "--size", "0.1", "--min-premium", "1",
                "--max-collateral", "1", "--collateral-pct", "30", "--idempotency-key", "c:open"]
        code, _, err = self.run_cli(world, *call)
        self.assertEqual(code, 2)
        self.assertIn("part collateral is for a put", err)
        code, _, err = self.run_cli(world, *OPEN_PART[:-4], "--collateral-pct", "0", "--idempotency-key", "z:open")
        self.assertEqual(code, 2)
        self.assertEqual(world.filed, [])

    def test_the_staging_buy_back_of_a_put_at_40_percent_goes(self):
        world = MarginWorld(subs=[staging_sub()], per=150)
        code, out, err = self.run_cli(world, *BUY_BACK)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "approval")
        rows = rows_of(world.card())
        self.assertNotIn("Moves first", rows)
        self.assertNotIn("margin", out)
        world.sign()
        code, out, err = self.run_cli(world, *BUY_BACK)
        self.assertEqual(code, 0, err)
        [order] = world.calls("private/order")
        self.assertEqual((order["instrument_name"], order["direction"], order["reduce_only"]), (STAGING_PUT, "buy", True))
        self.assertEqual(world.calls("private/transfer_spot"), [])

    def test_a_buy_back_with_derive_s_margin_unread_still_goes(self):
        world = MarginWorld(subs=[staging_sub(headroom=None)], down=True)
        part = [a if a != "0.13" else "0.05" for a in BUY_BACK]
        code, out, err = self.run_cli(world, *part)
        self.assertEqual(code, 0, err)
        self.assertTrue(out["margin"]["unknown"])
        self.assertNotIn("Moves first", rows_of(world.card()))
        world.sign()
        code, out, err = self.run_cli(world, *part)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(world.calls("private/order")), 1)

    def test_a_second_put_at_19_percent_opens_where_derive_s_headroom_covers_it(self):
        world = MarginWorld(subs=[staging_sub()], per=60)
        args = ["open", "--instrument", "ETH-20261225-1150-P", "--size", "0.1", "--min-premium", "0.5",
                "--max-collateral", "22", "--collateral-pct", "19", "--idempotency-key", "k:second:open"]
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        rows = rows_of(world.card())
        self.assertEqual(rows["Collateral"], "$21.85 USDC posted, 19% of $115.00; Derive may close it out")
        self.assertNotIn("Moves first", rows)
        self.assertEqual(out["margin"]["warnings"], [])
        world.sign()
        code, out, err = self.run_cli(world, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual((out["collateral"], out["collateral_pct"]), ("$21.85 USDC", 19))
        self.assertEqual(world.calls("private/transfer_spot"), [])

    def test_free_under_full_cover_is_derive_s_headroom_when_read(self):
        view = derive.subaccount_view(staging_sub())
        self.assertEqual(view["free_usd"], 75.2)
        self.assertEqual(derive.subaccount_view(staging_sub(headroom=None))["free_usd"], -58.42)
        full = derive.subaccount_view(sub(7, 1, 1000, positions=[{"instrument_name": PUT, "amount": "-0.1"}]))
        self.assertEqual(full["free_usd"], 700)
        self.assertEqual(derive.subaccount_view({**sub(7, 1, 1000, positions=[{"instrument_name": PUT,
                                                                             "amount": "-0.1"}]),
                                                 "initial_margin": "950"})["free_usd"], 700)

    def test_where_derive_could_start_closing_puts(self):
        puts = [{"type": "P", "underlying": "ETH", "strike": 1200, "size": -0.13},
                {"type": "P", "underlying": "ETH", "strike": 1150, "size": -0.1}]
        self.assertAlmostEqual(derive.closing_price(puts, 23.0, "ETH"), 1078.26, places=2)
        self.assertIsNone(derive.closing_price(puts, 300.0, "ETH"))
        self.assertIsNone(derive.closing_price(puts, 23.0, "BTC"))


STAGING_PUT = "ETH-20261225-1200-P"
BUY_BACK = ["close", "--instrument", STAGING_PUT, "--size", "0.13", "--max-cost", "5", "--idempotency-key",
            "k:staging:close"]


def staging_sub(headroom="75.20"):
    """Duty 65537c5d's Derive account on staging: 97.58 USDC, one put 0.13 ETH $1,200 sold at 40%."""
    put = {"instrument_name": STAGING_PUT, "amount": "-0.13", "average_price": "14", "mark_price": "14"}
    out = sub(7, 1, "97.58", positions=[put])
    if headroom is not None:
        out["initial_margin"] = headroom
    return out


if __name__ == "__main__":
    unittest.main()


class OldAccountOwnerSigned(Harness):
    """An account opened before this skill, in its duty's teardown: the pinned vault makes no key, so the
    wallet logs in and signs each action itself, hands-free."""
    WALLET = fake_vault.address_of(OTHER_KEY)

    def setUp(self):
        super().setUp()
        for p in (mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": self.WALLET, "BEVO_SERVICE_ID": "duty-1"}),):
            p.start()
            self.addCleanup(p.stop)

    def world(self):
        world = World(subs=[sub(7, 1, 40)])
        world.auto_key = OTHER_KEY
        return world

    def test_no_key_is_made_and_the_wallet_signs_its_own_login(self):
        world = self.world()
        argv = ("cancel", "--order-id", "o-1", "--subaccount", "7", "--idempotency-key", "teardown:1:cancel:o-1",
                "--wallet", self.WALLET, "--auto-execute")
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual((code, out.get("cancelled")), (0, "o-1"), err)
        self.assertEqual({c for c, w in self.vault.calls if w == self.WALLET.lower()}, {"read"})
        [(_, _, headers)] = [h for h in world.http if h[0] == "private/cancel"]
        stamp = headers["X-derivetimestamp"]
        self.assertEqual(venue.recover_address(venue.eip191_digest(stamp), headers["X-derivesignature"]), self.WALLET)
        self.assertTrue(all("--auto-execute" in a for a in world.filed))

    def test_an_action_is_signed_by_the_wallet_as_its_own_signer(self):
        world = self.world()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(venue, "subprocess", fake), mock.patch.object(venue, "AUTO_EXECUTE", True):
            trader = derive.OwnerTrader(self.WALLET)
            signed = trader.sign_action(7, derive.MODULES["trade"], "0x", 300)
        typed = json.loads(world.filed[-1][world.filed[-1].index("--data") + 1])
        self.assertEqual((typed["message"]["signer"], typed["message"]["owner"], signed["signer"]),
                         (self.WALLET, self.WALLET, self.WALLET))
        self.assertEqual(venue.recover_address(venue.derive_action_digest(typed), signed["signature"]), self.WALLET)

    def test_a_key_still_valid_is_used_to_its_end_and_never_renewed(self):
        self.vault.put(self.WALLET, {"wallet": self.WALLET, "session_key": TRADE_SIGNER, "key": hex(TRADE_KEY),
                                     "expiry_sec": int(__import__("time").time()) + 10 * 86400})
        cred = venue.derive_session_key(self.WALLET)
        self.assertEqual(cred["session_key"], TRADE_SIGNER)
        self.assertNotIn("keygen", [c for c, _ in self.vault.calls])

    def test_with_no_key_it_is_the_wallet_itself(self):
        self.assertEqual(venue.derive_session_key(self.WALLET), {"wallet": self.WALLET, "owner_signed": True})

    def test_outside_its_duty_the_wallet_signs_nothing(self):
        world = self.world()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(venue, "subprocess", fake), self.assertRaises(venue.Refused):
            venue.owner_login(self.WALLET)
        self.assertEqual(world.filed, [])
