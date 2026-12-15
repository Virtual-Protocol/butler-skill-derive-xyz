"""The read-only Derive key the copy verifier holds: `derive.py copy-grant` makes it and `copy-watch`
logs in with it. The one place this skill touches a private key, because the verifier has no Butler
vault to make or sign with one. The key is registered with no trading scope: it reads, and can neither
trade nor move money. Every function refuses outside the verifier (BEVO_VERIFY=1), so no other command
can sign with a key it was handed; those sign in the vault (rail.vault_sign_*).
"""
import hashlib
import hmac
import os

import rail


def _verifier_only():
    if os.environ.get("BEVO_VERIFY") != "1":
        raise rail.Refused("a key outside Butler's vault is used only in the verifier (BEVO_VERIFY=1); "
                           "nothing was signed")


def new_key():
    _verifier_only()
    return int.from_bytes(os.urandom(32), "big") % (rail.N - 1) + 1


def address_of(key):
    """The checksummed address of a private key (int)."""
    _verifier_only()
    x, y = rail._mul(key)
    return rail.checksummed("0x" + rail.keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _nonce(key, digest):
    """RFC 6979 with HMAC-SHA256: the same k every signer uses for this key and hash."""
    x = key.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % rail.N).to_bytes(32, "big")
    k, v = b"\x00" * 32, b"\x01" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        n = int.from_bytes(v, "big")
        if 1 <= n < rail.N:
            return n
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_login(key, stamp):
    """EIP-191 of a login's millisecond stamp, and of nothing else: 0x + r, s, v (27/28), low-s."""
    _verifier_only()
    if not (isinstance(stamp, str) and stamp.isdigit()):
        raise rail.Refused("the read-only key signs only a login's time; nothing was signed")
    digest = rail.eip191_digest(stamp)
    k = _nonce(key, digest)
    rx, ry = rail._mul(k)
    r = rx % rail.N
    s = pow(k, rail.N - 2, rail.N) * (int.from_bytes(digest, "big") + r * key) % rail.N
    recid = (ry & 1) | (2 if rx >= rail.N else 0)
    if s > rail.N // 2:
        s, recid = rail.N - s, recid ^ 1
    return "0x" + r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex() + "%02x" % (27 + recid)
