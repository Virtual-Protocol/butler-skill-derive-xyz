#!/usr/bin/env python3
"""Money that has left a Derive account but not yet reached the wallet on Ethereum.

    transit.py clear --address 0x... --id <record>

`derive.py withdraw` records a withdrawal before it sends it (`begin`) and removes the record only
when Derive answers that it refused. `in_transit(address, now)` says what is still on its way: a record
is over when a USDC transfer from Derive's payout address lands in the wallet for the amount asked
(less the fee Derive may take), at or after the block the record was made in, or when Derive's own
withdrawal history shows its operation settled. A failed withdrawal, one not seen after an hour, or a
read that cannot tell is `unreadable`, never zero. `clear` removes a record only with that proof.

The ledger lives under $BEVO_SKILL_DATA_DIR/derive-xyz, which a chat command, a duty run and the
portfolio sync share whatever their HOME is; without that variable it is in the skill's state directory.
"""
import contextlib
import fcntl
import json
import os
import sys
import time
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402

LEDGER = "withdrawals.json"
USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
PAYOUT_ADDRESSES = ("0x2e7df4faf35a1599979c7e764444e112d936ec42",)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
BLOCK_SEC = 12
BLOCK_MARGIN = 50
REORG_BLOCKS = 30
CHUNK_BLOCKS = 2000
GIVE_UP_SEC = 3600
FALLBACK_SEC = 86400
KEEP_SEC = 7 * 86400
BUDGET_SEC = 20
CLEAR_BUDGET_SEC = 110
HTTP_SEC = 20
RECORD_BLOCK_SEC = 6
FEE_SLACK = 0.01


class Failed(Exception):
    pass


def _dir():
    base = os.environ.get("BEVO_SKILL_DATA_DIR")
    return os.path.join(base, "derive-xyz") if base else rail.STATE_DIR


def _path():
    return os.path.join(_dir(), LEDGER)


def _read():
    try:
        with open(_path()) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {"records": data.get("records") if isinstance(data.get("records"), dict) else {},
            "consumed": data.get("consumed") if isinstance(data.get("consumed"), dict) else {}}


def _write(data):
    tmp = "%s.%d.tmp" % (_path(), os.getpid())
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _path())


@contextlib.contextmanager
def _locked():
    os.makedirs(_dir(), mode=0o700, exist_ok=True)
    with open(_path() + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _update(change):
    with _locked():
        data = _read()
        change(data)
        _write(data)


def _chain(method, params, deadline, now):
    import account
    last = None
    for url in account.ETHEREUM_RPCS:
        left = deadline - now()
        if left < 1:
            break
        try:
            body = rail.http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                                  timeout=min(HTTP_SEC, left))
        except rail.Unreadable as exc:
            last = exc
            continue
        if body.get("result") is not None:
            return body["result"]
        last = Failed((body.get("error") or {}).get("message") or "no result")
    raise Failed("could not read Ethereum: %s" % last)


def _latest(deadline, now):
    return int(_chain("eth_blockNumber", [], deadline, now), 16)


def begin(wallet, amount_usd, max_fee_usd, now=time.time):
    try:
        block = _latest(now() + RECORD_BLOCK_SEC, now)
    except (Failed, rail.Unreadable, ValueError, TypeError):
        block = None
    rec = {"id": uuid.uuid4().hex, "amountUsd": float(amount_usd), "maxFeeUsd": float(max_fee_usd),
           "at": int(now()), "operationId": None, "block": block, "scanned": None}
    try:
        _update(lambda d: d["records"].setdefault(wallet.lower(), []).append(rec))
    except OSError as exc:
        raise rail.Refused("the withdrawal could not be recorded (%s); nothing was withdrawn" % exc)
    return rec["id"]


def attach(wallet, rid, operation_id):
    def change(d):
        for r in d["records"].get(wallet.lower(), []):
            if r["id"] == rid:
                r["operationId"] = operation_id
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not note the operation id of a withdrawal: %s\n" % exc)
        return False
    return True


def discard(wallet, rid):
    def change(d):
        kept = [r for r in d["records"].get(wallet.lower(), []) if r["id"] != rid]
        d["records"][wallet.lower()] = kept
        if not kept:
            del d["records"][wallet.lower()]
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not remove the record of a refused withdrawal: %s\n" % exc)
        return False
    return True


def operation_id_of(answer):
    found = []

    def walk(node, depth):
        if isinstance(node, dict) and depth < 3:
            for key in ("operation_id", "op_uuid"):
                if node.get(key):
                    found.append(str(node[key]))
            for value in node.values():
                walk(value, depth + 1)

    walk(answer, 0)
    return found[0] if found else None


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _first(row, names):
    for name in names:
        if row.get(name) not in (None, ""):
            return row[name]
    return None


def parse_history(body):
    rows = []
    if isinstance(body, list):
        rows = body
    elif isinstance(body, dict):
        for name in ("events", "withdrawals", "history", "result", "items"):
            if isinstance(body.get(name), list):
                rows = body[name]
                break
        else:
            rows = next((v for v in body.values() if isinstance(v, list)), [])
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        at = _number(_first(row, ("timestamp", "timestamp_ms", "created_at", "creation_timestamp", "tx_timestamp")))
        out.append({"op": str(_first(row, ("operation_id", "op_uuid", "id")) or ""),
                    "status": str(_first(row, ("batch_status", "status")) or ""),
                    "amount": _number(_first(row, ("amount", "amount_usd", "amount_in_underlying"))),
                    "at": at / 1000 if at > 1e11 else at})
    return out


def _history(address):
    import account
    import derive
    cred = account.derive_read_cred(address)
    if cred is account.NEEDS_SETUP:
        raise Failed("this butler has no trading key for the wallet")
    try:
        body = derive.rpc("private/get_withdrawal_history", {"wallet": address}, rail.login_headers(cred))
    except (rail.Refused, rail.Unreadable) as exc:
        raise Failed("Derive's withdrawal history could not be read: %s" % exc)
    return parse_history(body)


def _is_error(status):
    return status.lower().endswith("error")


def _transfer_log(log):
    return {"block": int(log["blockNumber"], 16), "usd": int(log["data"], 16) / 1e6,
            "id": "%s:%s" % (log.get("transactionHash"), log.get("logIndex"))}


def _scan(address, records, consumed, now, deadline):
    confirmed, used, progress, error = set(), set(consumed), {}, None
    try:
        latest = _latest(deadline, now)
        starts = {}
        for r in records:
            if r.get("scanned") is not None:
                starts[r["id"]] = max(r.get("block") or 0, r["scanned"] + 1 - REORG_BLOCKS)
            elif r.get("block") is not None:
                starts[r["id"]] = r["block"]
            else:
                starts[r["id"]] = max(0, latest - int((now() - r["at"]) / BLOCK_SEC) - BLOCK_MARGIN)
        pad = lambda a: "0x" + a[2:].lower().rjust(64, "0")
        todo = lambda: [r for r in records if r["id"] not in confirmed]
        lo = min(starts.values())
        while lo <= latest and todo() and deadline - now() >= 1:
            hi = min(latest, lo + CHUNK_BLOCKS - 1)
            logs = _chain("eth_getLogs", [{"fromBlock": hex(lo), "toBlock": hex(hi), "address": USDC,
                                           "topics": [TRANSFER_TOPIC, [pad(a) for a in PAYOUT_ADDRESSES], pad(address)]}],
                          deadline, now)
            transfers = sorted((_transfer_log(l) for l in logs), key=lambda t: t["block"])
            for r in sorted(todo(), key=lambda r: r["at"]):
                if starts[r["id"]] > hi:
                    continue
                low = r["amountUsd"] - r["maxFeeUsd"] - FEE_SLACK
                for t in transfers:
                    if t["id"] in used or t["block"] < starts[r["id"]] or not low <= t["usd"] <= r["amountUsd"] + 1e-6:
                        continue
                    if r.get("block") is None and _block_time(t["block"], now, deadline) < r["at"]:
                        continue
                    used.add(t["id"])
                    confirmed.add(r["id"])
                    break
            for r in todo():
                if starts[r["id"]] <= hi:
                    progress[r["id"]] = hi
            lo = hi + 1
    except (Failed, rail.Refused, rail.Unreadable, KeyError, ValueError, TypeError) as exc:
        error = str(exc)
    return confirmed, used - set(consumed), progress, error


def _block_time(number, now, deadline):
    block = _chain("eth_getBlockByNumber", [hex(number), False], deadline, now)
    return int(block["timestamp"], 16)


def _clock(at):
    return time.strftime("%H:%M", time.gmtime(at))


def _prune(data, now):
    for wallet in list(data["consumed"]):
        data["consumed"][wallet] = [c for c in data["consumed"][wallet] if now() - c["at"] < KEEP_SEC]
        if not data["consumed"][wallet]:
            del data["consumed"][wallet]


def _apply(key, confirmed, used, progress, settled_ids, now):
    def change(d):
        kept = []
        for r in d["records"].get(key, []):
            if r["id"] in confirmed or r["id"] in settled_ids:
                continue
            if r["id"] in progress:
                r["scanned"] = max(r.get("scanned") or 0, progress[r["id"]])
            kept.append(r)
        if kept:
            d["records"][key] = kept
        else:
            d["records"].pop(key, None)
        d["consumed"].setdefault(key, []).extend({"id": u, "at": int(now())} for u in used)
        _prune(d, now)
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not update the withdrawal ledger: %s\n" % exc)


def in_transit(address, now=time.time, account=True):
    deadline = now() + BUDGET_SEC
    out = {"usd": 0.0, "items": [], "unreadable": None}
    key = address.lower()
    data = _read()
    records = list(data["records"].get(key) or [])
    consumed = [c["id"] for c in data["consumed"].get(key, [])]

    if not records:
        if not account:
            return out
        try:
            rows = _history(address)
        except (Failed, rail.Refused, rail.Unreadable) as exc:
            out["unreadable"] = "can't check Derive withdrawals (%s)" % exc
            return out
        for row in rows:
            if row["status"] and row["status"] != "Settled" and not _is_error(row["status"]) \
                    and now() - row["at"] <= FALLBACK_SEC:
                out["usd"] += row["amount"]
                out["items"].append({"amountUsd": row["amount"], "at": int(row["at"]), "operationId": row["op"] or None})
        return out

    confirmed, used, progress, chain_why = _scan(address, records, consumed, now, deadline)
    history, history_why = {}, None
    if chain_why or len(confirmed) < len(records):
        try:
            history = {row["op"]: row["status"] for row in _history(address) if row["op"]}
        except (Failed, rail.Refused, rail.Unreadable) as exc:
            history_why = str(exc)
    if chain_why and history_why:
        out["unreadable"] = "Derive withdrawals are on their way and could not be checked (%s; %s)" % (chain_why, history_why)
        out["usd"] = sum(r["amountUsd"] for r in records)
        _apply(key, confirmed, used, progress, set(), now)
        return out

    settled = {r["id"] for r in records if r["id"] not in confirmed and history.get(r.get("operationId") or "") == "Settled"}
    for r in sorted(records, key=lambda r: r["at"]):
        if r["id"] in confirmed or r["id"] in settled:
            continue
        status = history.get(r.get("operationId") or "", "")
        if _is_error(status):
            out["unreadable"] = out["unreadable"] or "Derive withdrawal of $%.2f failed (status %s); check Derive" % (
                r["amountUsd"], status)
        elif now() - r["at"] > GIVE_UP_SEC:
            out["unreadable"] = out["unreadable"] or "Derive withdrawal of $%.2f sent at %s UTC not seen on Ethereum after 1 h" % (
                r["amountUsd"], _clock(r["at"]))
        out["usd"] += r["amountUsd"]
        out["items"].append({"amountUsd": r["amountUsd"], "at": r["at"], "operationId": r.get("operationId"), "id": r["id"]})
    _apply(key, confirmed, used, progress, settled, now)
    return out


def clear(address, rid, now=time.time):
    key = address.lower()
    rec = next((r for r in _read()["records"].get(key, []) if r["id"] == rid), None)
    if rec is None:
        return False, "no such record"
    deadline = now() + CLEAR_BUDGET_SEC
    full = dict(rec, scanned=None)
    consumed = [c["id"] for c in _read()["consumed"].get(key, [])]
    confirmed, used, progress, error = _scan(address, [full], consumed, now, deadline)
    scan_why = error or "no matching transfer found"
    if confirmed:
        _apply(key, confirmed, used, {}, set(), now)
        return True, "its USDC landed on Ethereum"
    try:
        status = next((row["status"] for row in _history(address) if row["op"] == rec.get("operationId") and row["op"]), "")
    except (Failed, rail.Refused, rail.Unreadable) as exc:
        return False, "%s; and Derive's history could not be read (%s)" % (scan_why, exc)
    if status == "Settled":
        _apply(key, set(), set(), {}, {rid}, now)
        return True, "Derive shows it settled"
    return False, "%s; Derive's history does not show it settled" % scan_why


def main(argv):
    if len(argv) != 5 or argv[0] != "clear" or argv[1] != "--address" or argv[3] != "--id":
        sys.stderr.write("usage: transit.py clear --address 0x... --id <record>\n")
        return 2
    done, why = clear(argv[2], argv[4])
    print(json.dumps({"cleared": done, "why": why}))
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
