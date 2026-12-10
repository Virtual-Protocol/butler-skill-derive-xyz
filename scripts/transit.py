"""Money that has left a Derive account but not yet reached the wallet on Ethereum.

Every accepted withdrawal is recorded in `withdrawals.json` under the skill's state directory
(`record`, called by derive.py). `in_transit(address, now)` says what is still on its way: a record
is over when a USDC transfer from Derive's payout address lands in the wallet for the amount asked
(less the fee Derive may take), or when Derive's own withdrawal history shows its operation settled.
A failed withdrawal, one not seen after an hour, or a read that cannot tell is `unreadable`, never zero.
"""
import json
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402

LEDGER = "withdrawals.json"
USDC = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
PAYOUT_ADDRESSES = ("0x2e7df4faf35a1599979c7e764444e112d936ec42",)
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
BLOCK_SEC = 12
BLOCK_MARGIN = 50
MAX_BLOCKS = 5000
CHUNK_BLOCKS = 2000
GIVE_UP_SEC = 3600
FALLBACK_SEC = 86400
BUDGET_SEC = 20
FEE_SLACK = 0.01


class Failed(Exception):
    pass


def _path():
    return os.path.join(rail.STATE_DIR, LEDGER)


def _load():
    try:
        with open(_path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    os.makedirs(rail.STATE_DIR, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (_path(), os.getpid())
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _path())


def record(wallet, amount_usd, max_fee_usd, at, operation_id=None):
    try:
        data = _load()
        data.setdefault(wallet.lower(), []).append(
            {"amountUsd": float(amount_usd), "maxFeeUsd": float(max_fee_usd), "at": int(at), "operationId": operation_id})
        _save(data)
    except (OSError, ValueError, TypeError):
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


def _usd(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _history(address):
    import account
    import derive
    cred = account.derive_read_cred(address)
    if cred is account.NEEDS_SETUP:
        raise Failed("this butler has no trading key for the wallet")
    try:
        body = derive.rpc("private/get_withdrawal_history", {"wallet": address}, rail.login_headers(cred)) or {}
    except (rail.Refused, rail.Unreadable) as exc:
        raise Failed("Derive's withdrawal history could not be read: %s" % exc)
    rows = []
    for key in ("events", "withdrawals", "history", "result"):
        if isinstance(body.get(key), list):
            rows = body[key]
            break
    return [r for r in rows if isinstance(r, dict)]


def _status(row):
    return str(row.get("batch_status") or row.get("status") or "")


def _is_error(status):
    return status.lower().endswith("error")


def _op(row):
    return str(row.get("operation_id") or row.get("op_uuid") or "")


def _chain(method, params, deadline, now):
    import account
    last = None
    for url in account.ETHEREUM_RPCS:
        if now() >= deadline:
            break
        try:
            body = rail.http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        except rail.Unreadable as exc:
            last = exc
            continue
        if body.get("result") is not None:
            return body["result"]
        last = Failed((body.get("error") or {}).get("message") or "no result")
    raise Failed("could not read Ethereum: %s" % last)


def _transfers(address, since, now, deadline):
    latest = int(_chain("eth_blockNumber", [], deadline, now), 16)
    start = latest - min(MAX_BLOCKS, int((now() - since) / BLOCK_SEC) + BLOCK_MARGIN)
    pad = lambda a: "0x" + a[2:].lower().rjust(64, "0")
    out, lo = [], max(0, start)
    while lo <= latest:
        hi = min(latest, lo + CHUNK_BLOCKS - 1)
        logs = _chain("eth_getLogs", [{"fromBlock": hex(lo), "toBlock": hex(hi), "address": USDC,
                                       "topics": [TRANSFER_TOPIC, [pad(a) for a in PAYOUT_ADDRESSES], pad(address)]}],
                      deadline, now)
        for log in logs:
            out.append({"block": int(log["blockNumber"], 16), "usd": int(log["data"], 16) / 1e6,
                        "id": (log.get("transactionHash"), log.get("logIndex"))})
        lo = hi + 1
    return sorted(out, key=lambda t: t["block"])


def _block_time(number, now, deadline):
    block = _chain("eth_getBlockByNumber", [hex(number), False], deadline, now)
    return int(block["timestamp"], 16)


def _clock(at):
    return time.strftime("%H:%M", time.gmtime(at))


def in_transit(address, now=time.time):
    deadline = now() + BUDGET_SEC
    out = {"usd": 0.0, "items": [], "unreadable": None}
    key = address.lower()
    data = _load()
    records = list(data.get(key) or [])
    history, history_why = None, None
    try:
        history = _history(address)
    except (Failed, rail.Refused, rail.Unreadable) as exc:
        history_why = str(exc)

    if not records:
        for row in history or []:
            status = _status(row)
            at = _usd(row.get("timestamp"))
            at = at / 1000 if at > 1e11 else at
            if status and status != "Settled" and not _is_error(status) and now() - at <= FALLBACK_SEC:
                amount = _usd(row.get("amount"))
                out["usd"] += amount
                out["items"].append({"amountUsd": amount, "at": int(at), "operationId": _op(row) or None})
        return out

    left, chain_why = [], None
    try:
        oldest = min(r["at"] for r in records)
        transfers = _transfers(address, oldest, now, deadline)
    except (Failed, rail.Refused, rail.Unreadable, KeyError, ValueError, TypeError) as exc:
        transfers, chain_why = [], str(exc)
    if chain_why and history_why:
        out["unreadable"] = "Derive withdrawals are on their way and could not be checked (%s; %s)" % (
            chain_why, history_why)
        out["usd"] = sum(r["amountUsd"] for r in records)
        return out

    used, settled = set(), {_op(r): _status(r) for r in history or [] if _op(r)}
    for rec in sorted(records, key=lambda r: r["at"]):
        low = rec["amountUsd"] - rec["maxFeeUsd"] - FEE_SLACK
        status = settled.get(rec.get("operationId") or "")
        arrived = status == "Settled"
        if not arrived:
            for t in transfers:
                if t["id"] in used or not low <= t["usd"] <= rec["amountUsd"] + 1e-6:
                    continue
                try:
                    stamp = _block_time(t["block"], now, deadline)
                except (Failed, ValueError, KeyError, TypeError):
                    continue
                if stamp >= rec["at"]:
                    used.add(t["id"])
                    arrived = True
                    break
        if arrived:
            continue
        if status and _is_error(status):
            out["unreadable"] = "Derive withdrawal of $%.2f failed (status %s); check Derive" % (rec["amountUsd"], status)
        elif now() - rec["at"] > GIVE_UP_SEC and not out["unreadable"]:
            out["unreadable"] = "Derive withdrawal of $%.2f sent at %s UTC not seen on Ethereum after 1 h" % (
                rec["amountUsd"], _clock(rec["at"]))
        left.append(rec)
        out["usd"] += rec["amountUsd"]
        out["items"].append({"amountUsd": rec["amountUsd"], "at": rec["at"], "operationId": rec.get("operationId")})

    if len(left) != len(records):
        try:
            data[key] = left
            if not left:
                del data[key]
            _save(data)
        except OSError:
            pass
    return out
