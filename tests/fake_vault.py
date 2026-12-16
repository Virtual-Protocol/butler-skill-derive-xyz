"""An in-memory stand-in for Butler's vault as session.mjs answers it: one `session` object per
wallet, a patch where null removes a field, and the wallet's keys, which the vault makes and signs
with and never answers. Also the test-only signer the owner's wallet and the vault sign with."""
import hashlib
import hmac
import json
import os
import secrets
from unittest import mock

import rail

SESSION_FIELDS = {"address", "expirySec", "header", "pending"}
KEYS_MAX = 4
SIGNS_PER_MINUTE = 30
MESSAGE_MAX_BYTES = 1024
N = rail.N


def new_key():
    """A fresh private key for one test run, so no key is ever committed."""
    return secrets.randbelow(N - 1) + 1


def address_of(key):
    """The checksummed address of a private key (int)."""
    x, y = rail._mul(key)
    return rail.checksummed("0x" + rail.keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _nonce(key, digest):
    """RFC 6979 with HMAC-SHA256: the same k every signer uses for this key and hash."""
    x = key.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % N).to_bytes(32, "big")
    k, v = b"\x00" * 32, b"\x01" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        n = int.from_bytes(v, "big")
        if 1 <= n < N:
            return n
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_digest(key, digest):
    """ECDSA over a 32-byte digest by a private key (int): 0x + r, s, v (27/28), low-s."""
    k = _nonce(key, digest)
    rx, ry = rail._mul(k)
    r = rx % N
    s = pow(k, N - 2, N) * (int.from_bytes(digest, "big") + r * key) % N
    recid = (ry & 1) | (2 if rx >= N else 0)
    if s > N // 2:
        s, recid = N - s, recid ^ 1
    return "0x" + r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex() + "%02x" % (27 + recid)


def sign_message(key, text):
    """EIP-191 personal_sign of `text` by a private key (int)."""
    return sign_digest(key, rail.eip191_digest(text))


def typed_digest(typed):
    if typed.get("primaryType") == "Action":
        return rail.derive_action_digest(typed)
    if typed.get("primaryType") == rail.APPROVAL_TYPE:
        return rail.approval_digest(typed)
    return None


class FakeVault:
    def __init__(self):
        self.items = {}
        self.keys = {}
        self.calls = []
        self.signs = 0
        self.forge = None

    def __call__(self, cmd, wallet, send=None, address=None, form=None):
        self.calls.append((cmd, wallet.lower()))
        return rail.vault_reply(self.answer(cmd, wallet.lower(), send, address, form))

    def answer(self, cmd, wallet, send, address, form):
        session = self.items.setdefault(wallet, {})
        keys = self.keys.setdefault(wallet, {})
        if cmd == "read":
            held = bool(session or keys)
            return {"ok": True, "session": json.loads(json.dumps(session)), "state": "ok" if held else "not_found",
                    "keys": list(keys)}
        if cmd == "set":
            patch = json.loads(send)
            if not isinstance(patch, dict) or set(patch) - SESSION_FIELDS:
                return {"ok": False, "code": "bad_args", "error": "the session patch is an object of known fields"}
            if isinstance(patch.get("pending"), dict) and "key" in patch["pending"]:
                return {"ok": False, "code": "vault_forbidden", "error": "a value never carries a key"}
            for k, v in patch.items():
                if v is None:
                    session.pop(k, None)
                else:
                    session[k] = v
            return {"ok": True}
        if cmd == "keygen":
            if len(keys) >= KEYS_MAX:
                return {"ok": False, "code": "vault_full", "error": "this item holds as many keys as it may"}
            key = int.from_bytes(os.urandom(32), "big") % (N - 1) + 1
            made = address_of(key).lower()
            keys[made] = key
            return {"ok": True, "address": made}
        address = str(address or "").lower()
        if address not in keys:
            return {"ok": False, "code": "vault_not_found", "error": "no such key"}
        if cmd == "dropkey":
            del keys[address]
            return {"ok": True}
        if cmd == "sign":
            if self.signs >= SIGNS_PER_MINUTE:
                return {"ok": False, "code": "vault_rate_limited", "error": "this item signed too often"}
            if form == "typed":
                digest = typed_digest(json.loads(send))
            elif form == "message" and len(send.encode()) <= MESSAGE_MAX_BYTES:
                digest = rail.eip191_digest(send)
            else:
                digest = None
            if digest is None:
                return {"ok": False, "code": "vault_invalid", "error": "not something the vault signs"}
            self.signs += 1
            return {"ok": True, "signature": sign_digest(self.forge or keys[address], digest), "address": address}
        raise AssertionError(cmd)

    def put(self, wallet, cred):
        """Stores `cred` in load_cred's shape, its `key` lifted into the vault's keys as a legacy key is."""
        address = cred.get("session_key")
        if cred.get("key") and address:
            self.keys.setdefault(wallet.lower(), {})[address.lower()] = int(cred["key"], 16)
        self("set", wallet, json.dumps({"address": address, "expirySec": cred.get("expiry_sec"),
                                        "header": cred.get("header"), "pending": cred.get("pending")}))
        rail._SESSIONS.clear()


def install(case):
    """Patches rail onto a fresh FakeVault for one test, with no session cache carried over."""
    vault = FakeVault()
    rail._SESSIONS.clear()
    for patch in (mock.patch.object(rail, "_vault", vault), mock.patch.dict(rail._SESSIONS, clear=True)):
        patch.start()
        case.addCleanup(patch.stop)
    return vault
