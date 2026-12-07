"""An in-memory stand-in for Butler's vault as session.mjs answers it: one `session` object per
wallet, a patch where null removes a field."""
import json
from unittest import mock

import rail


class FakeVault:
    def __init__(self):
        self.items = {}
        self.calls = []

    def __call__(self, cmd, wallet, send=None):
        self.calls.append((cmd, wallet.lower()))
        session = self.items.setdefault(wallet.lower(), {})
        if cmd == "read":
            return {"ok": True, "session": dict(session), "state": "ok" if session else "not_found"}
        if cmd == "set":
            for k, v in json.loads(send).items():
                if v is None:
                    session.pop(k, None)
                else:
                    session[k] = v
            return {"ok": True}
        raise AssertionError(cmd)

    def put(self, wallet, cred):
        """Stores `cred` in load_cred's shape, as save_cred would."""
        self("set", wallet, json.dumps({"key": cred.get("key"), "address": cred.get("session_key"),
                                        "expirySec": cred.get("expiry_sec"), "header": cred.get("header"),
                                        "pending": cred.get("pending")}))
        rail._SESSIONS.clear()


def install(case):
    """Patches rail onto a fresh FakeVault for one test, with no session cache carried over."""
    vault = FakeVault()
    rail._SESSIONS.clear()
    for patch in (mock.patch.object(rail, "_vault", vault), mock.patch.dict(rail._SESSIONS, clear=True)):
        patch.start()
        case.addCleanup(patch.stop)
    return vault
