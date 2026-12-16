#!/usr/bin/env python3
"""Money that has left a Derive account but not yet reached the wallet on Ethereum.

    transit.py clear --address 0x... --id <record>

`derive.py withdraw` records a withdrawal before it sends it (`begin`) and removes the record only
when Derive answers that it refused. `in_transit(address, now)` says what is still on its way. A record
is over, surest proof first, when the `tx_hash` Derive's history gives for its operation is a successful
Ethereum transaction paying the wallet from Derive's payout address for the amount asked (less the fee
Derive may take); when such a transfer lands at or after the block the record was made in; or when
Derive's own withdrawal history shows its operation settled. A failed withdrawal, one not seen after an hour, or a
read that cannot tell is `unreadable`, never zero. A record proven over stays listed as delivered for 30
minutes, then is dropped. `clear` removes a record only with that proof. A deposit `derive.py deposit`
plans or files is noted with its key, amount and Derive's deposit address, and with the `acp trade` id once
known (`derive.py deposit-sent`), so a deposit Derive lists as pending is reported with that id.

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
DEPOSIT_RECENT_SEC = 2 * 3600
DEPOSIT_USDC = "0x57b03e14d409adc7fab6cfc44b5886cad2d5f02b"
DEPOSIT_DECIMALS = 6
DEPOSIT_WAITING = ("detected", "pending", "confirmed")
DEPOSIT_NEVER_ARRIVES = ("reverted",)
DEPOSIT_BRIDGE_LEG = ("bridging",)
DEPOSIT_UNDER_MINIMUM = ("below_min",)
DEPOSIT_APPLIED = ("applied", "applied_with_fallback")
ACTION_PAGE = 1000
ACTION_PAGES = 5
ACTION_MARGIN_MS = 10 * 60 * 1000
DELIVERED_KEEP_SEC = 1800
SEND_KEEP_SEC = 86400
SEND_EARLY_SEC = 120
SEND_SHARE = 0.9
#: How long a send of this wallet's own is listed before Derive shows it; Derive lists one within minutes.
OWN_SEND_LIST_SEC = 1800
UNDER_MINIMUM_TITLE = "Deposit under Derive's minimum, waiting for a later deposit to top it up"
FORFEITED_TITLE = "Deposit under Derive's minimum, kept by Derive's security module"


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
            "consumed": data.get("consumed") if isinstance(data.get("consumed"), dict) else {},
            "deposits": data.get("deposits") if isinstance(data.get("deposits"), dict) else {},
            "sends": data.get("sends") if isinstance(data.get("sends"), dict) else {},
            "depositTo": data.get("depositTo") if isinstance(data.get("depositTo"), dict) else {}}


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


def wallet_usdc(address, deadline, now=time.time):
    data = "0x70a08231" + address[2:].lower().rjust(64, "0")
    return int(_chain("eth_call", [{"to": USDC, "data": data}, "latest"], deadline, now), 16) / 1e6


def landing(address, deadline, now=time.time):
    try:
        return {"chainId": 1, "token": USDC, "balance": round(wallet_usdc(address, deadline, now), 6)}
    except (Failed, rail.Refused, rail.Unreadable, ValueError, TypeError):
        return None


def begin(wallet, amount_usd, max_fee_usd, now=time.time):
    try:
        block = _latest(now() + RECORD_BLOCK_SEC, now)
    except (Failed, rail.Unreadable, ValueError, TypeError):
        block = None
    read_at = int(now())
    try:
        balance = round(wallet_usdc(wallet, now() + RECORD_BLOCK_SEC, now), 6)
    except (Failed, rail.Refused, rail.Unreadable, ValueError, TypeError):
        balance = None
    if balance is None:
        # Without its baseline the landed money would count twice; the same key tries again.
        raise rail.Unreadable("the wallet's USDC on Ethereum could not be read before the withdrawal, so nothing "
                              "was withdrawn; run the same command again")
    rec = {"id": uuid.uuid4().hex, "amountUsd": float(amount_usd), "maxFeeUsd": float(max_fee_usd),
           "at": int(now()), "operationId": None, "block": block, "scanned": None}
    rec["wallet"] = {"balance": balance, "at": min(read_at, rec["at"])}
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
                    "tx": str(_first(row, ("tx_hash", "transaction_hash")) or "").lower(),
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
    confirmed, used, progress, error = {}, set(consumed), {}, None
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
                    confirmed[r["id"]] = {"block": t["block"], "tx": t["id"].split(":")[0]}
                    break
            for r in todo():
                if starts[r["id"]] <= hi:
                    progress[r["id"]] = hi
            lo = hi + 1
    except (Failed, rail.Refused, rail.Unreadable, KeyError, ValueError, TypeError) as exc:
        error = str(exc)
    return confirmed, used - set(consumed), progress, error


def _tx_proof(address, record, tx, used, deadline, now):
    if not tx.startswith("0x") or len(tx) != 66:
        return None
    try:
        receipt = _chain("eth_getTransactionReceipt", [tx], deadline, now)
    except (Failed, rail.Refused, rail.Unreadable):
        return None
    if not isinstance(receipt, dict) or receipt.get("status") != "0x1":
        return None
    pad = lambda a: "0x" + a[2:].lower().rjust(64, "0")
    payers = {pad(a) for a in PAYOUT_ADDRESSES}
    low = record["amountUsd"] - record["maxFeeUsd"] - FEE_SLACK
    for log in receipt.get("logs") or []:
        topics = [t.lower() for t in log.get("topics") or []]
        if str(log.get("address", "")).lower() != USDC.lower() or len(topics) < 3:
            continue
        if topics[0] != TRANSFER_TOPIC or topics[1] not in payers or topics[2] != pad(address):
            continue
        lid = "%s:%s" % (log.get("transactionHash") or tx, log.get("logIndex"))
        try:
            usd = int(log["data"], 16) / 1e6
        except (KeyError, TypeError, ValueError):
            continue
        if lid not in used and low <= usd <= record["amountUsd"] + 1e-6:
            return lid, _block_number(receipt)
    return None


def _block_number(receipt):
    try:
        return int(receipt["blockNumber"], 16)
    except (KeyError, TypeError, ValueError):
        return None


def _prove_by_tx(address, records, rows, used, deadline, now):
    txs = {row["op"]: row["tx"] for row in rows if row["op"] and row.get("tx")}
    confirmed, taken = {}, set()
    for r in sorted(records, key=lambda r: r["at"]):
        tx = txs.get(r.get("operationId") or "")
        if not tx or deadline - now() < 1:
            continue
        proof = _tx_proof(address, r, tx, used | taken, deadline, now)
        if proof:
            confirmed[r["id"]] = {"block": proof[1], "tx": tx}
            taken.add(proof[0])
    return confirmed, taken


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


def _apply(key, confirmed, used, progress, settled_ids, now, landed=None):
    def change(d):
        kept = []
        for r in d["records"].get(key, []):
            if landed is not None and r["id"] in landed and not r.get("deliveredAt"):
                r.update(landed[r["id"]])
            elif r["id"] in confirmed or r["id"] in settled_ids:
                continue
            if r.get("deliveredAt") and now() - r["deliveredAt"] >= DELIVERED_KEEP_SEC:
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


def _prune_sends(d, now):
    for w in list(d["sends"]):
        d["sends"][w] = [x for x in d["sends"][w] if isinstance(x, dict) and now() - (x.get("at") or 0) < SEND_KEEP_SEC]
        if not d["sends"][w]:
            del d["sends"][w]


def note_deposit(wallet, now=time.time, send=None):
    def change(d):
        d["deposits"] = {w: at for w, at in d["deposits"].items() if now() - at < DEPOSIT_RECENT_SEC}
        d["deposits"][wallet.lower()] = int(now())
        _prune_sends(d, now)
        if send:
            kept = [x for x in d["sends"].get(wallet.lower(), []) if x.get("key") != send.get("key")]
            d["sends"][wallet.lower()] = kept + [dict(send, at=int(now()))]
            if send.get("address") and send.get("chainId"):
                to = {"chainId": int(send["chainId"]), "address": send["address"]}
                d["depositTo"][wallet.lower()] = [x for x in d["depositTo"].get(wallet.lower(), []) if x != to] + [to]
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not note a deposit: %s\n" % exc)
        return False
    return True


def note_trade(wallet, key, trade_id, now=time.time):
    found = []

    def change(d):
        _prune_sends(d, now)
        for x in d["sends"].get(wallet.lower(), []):
            if x.get("key") == key:
                x["tradeId"] = str(trade_id)
                found.append(x)
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not note a deposit's trade: %s\n" % exc)
        return False
    return bool(found)


def deposit_to(address):
    return list((_read().get("depositTo") or {}).get(address.lower()) or [])


def _trade_ids(address, items):
    sends = sorted((x for x in (_read().get("sends") or {}).get(address.lower(), [])
                    if x.get("tradeId") and isinstance(x.get("usd"), (int, float))), key=lambda x: x["at"])
    used = set()
    for item in sorted(items, key=lambda i: i["at"]):
        for x in sends:
            if x["key"] in used or item["at"] < x["at"] - SEND_EARLY_SEC:
                continue
            if SEND_SHARE * x["usd"] <= item["amountUsd"] <= x["usd"] + 0.01:
                item["tradeId"] = x["tradeId"]
                used.add(x["key"])
                break


def _own_sends(address, rows, items, now):
    """A send from this wallet straight to Derive's deposit address (no `acp trade`, so no transfer record
    of the server's covers it), on its way from the send until Derive lists the deposit, for at most
    OWN_SEND_LIST_SEC. Derive's own row, pending or credited, then stands for it, and its item in `items`
    gets the send's wallet baseline."""
    listed = {str(r.get("tx_hash")).lower() for r in rows if r.get("tx_hash")}
    by_tx = {str(i["txHash"]).lower(): i for i in items if i.get("txHash")}
    out = []
    for x in (_read().get("sends") or {}).get(address.lower(), []):
        w, usd, at = x.get("wallet"), x.get("usd"), x.get("at")
        if not isinstance(w, dict) or not isinstance(usd, (int, float)) or not isinstance(at, (int, float)):
            continue
        tx = str(x.get("txHash") or "").lower()
        if tx and tx in by_tx:
            by_tx[tx]["wallet"] = {"balance": w.get("balance"), "at": w.get("at")}
        if now() - at > OWN_SEND_LIST_SEC:
            continue
        if tx:
            if tx in listed:
                continue
        elif any(SEND_SHARE * usd <= (_amount_usd(r) or 0) <= usd + 0.01
                 and int(r.get("timestamp") or 0) / 1000 >= at - SEND_EARLY_SEC for r in rows):
            continue
        item = {"kind": "deposit", "amountUsd": round(usd, 2), "at": int(at), "status": "sent",
                "wallet": {"balance": w.get("balance"), "at": w.get("at")}, "sendKey": x.get("key")}
        if x.get("txHash"):
            item["txHash"] = x["txHash"]
        out.append(item)
    return out


def deposit_recent(address, now=time.time):
    at = (_read().get("deposits") or {}).get(address.lower())
    return isinstance(at, (int, float)) and now() - at < DEPOSIT_RECENT_SEC


def _derive_public(method, params, deadline, now):
    left = deadline - now()
    if left < 1:
        raise Failed("no time left to read Derive")
    try:
        body = rail.http_json("%s/public/%s" % (rail.DERIVE_API, method), params, timeout=min(HTTP_SEC, left))
    except rail.Unreadable as exc:
        raise Failed(str(exc))
    if not isinstance(body, dict) or body.get("error") or not isinstance(body.get("result"), dict):
        raise Failed("Derive answered %s without a result" % method)
    return body["result"]


def _pending_deposits(address, deadline, now):
    rows = _derive_public("get_pending_deposits", {"wallet": address}, deadline, now).get("pending_deposits")
    if not isinstance(rows, list):
        raise Failed("Derive's pending deposits came without a list")
    return [r for r in rows if isinstance(r, dict)]


def _applied_actions(since_ms, deadline, now):
    statuses = {}
    for page in range(1, ACTION_PAGES + 1):
        got = _derive_public("get_onchain_action_history",
                             {"start_timestamp": int(since_ms), "page_size": ACTION_PAGE, "page": page}, deadline, now)
        actions = got.get("actions")
        if not isinstance(actions, list):
            raise Failed("Derive's action history came without a list")
        for a in actions:
            if isinstance(a, dict) and a.get("action_id") is not None:
                statuses[int(a["action_id"])] = {"status": str(a.get("status") or ""), "at": _ms(a.get("updated_at"))}
        pages = int((got.get("pagination") or {}).get("num_pages") or 0)
        if page >= pages:
            return statuses
    raise Failed("Derive's action history is too long to check")


def _ms(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n / 1000 if n > 1e11 else (n or None)


def _action(applied, row):
    got = applied.get(_action_id(row)) if _action_id(row) is not None else None
    return (got.get("status"), got.get("at")) if isinstance(got, dict) else (got, None)


def _amount_usd(row):
    if str(row.get("asset") or "").lower() != DEPOSIT_USDC:
        return None
    try:
        return int(row.get("amount") or 0) / 10 ** DEPOSIT_DECIMALS
    except (TypeError, ValueError):
        return None


def _action_id(row):
    value = row.get("action_id")
    return None if value is None else int(value)


def deposits_in_transit(address, now=time.time, deadline=None):
    deadline = deadline or now() + BUDGET_SEC
    out = {"usd": 0.0, "items": [], "unreadable": None, "held": []}
    try:
        rows = _pending_deposits(address, deadline, now)
        confirmed = [r for r in rows if r.get("status") == "confirmed" and not r.get("below_min_deposit")
                     and _action_id(r) is not None]
        applied = {}
        if confirmed:
            since = min(int(r.get("timestamp") or 0) for r in confirmed) - ACTION_MARGIN_MS
            applied = _applied_actions(max(since, 0), deadline, now)
    except (Failed, ValueError, TypeError) as exc:
        out["unreadable"] = "can't check Derive deposits (%s)" % exc
        return out
    under, forfeited = 0.0, 0.0
    for r in rows:
        status = r.get("status")
        usd = _amount_usd(r)
        if r.get("below_min_deposit"):
            forfeited += usd or 0.0
            continue
        if status in DEPOSIT_NEVER_ARRIVES or status in DEPOSIT_BRIDGE_LEG:
            continue
        if status in DEPOSIT_UNDER_MINIMUM:
            under += usd or 0.0
            continue
        if status not in DEPOSIT_WAITING:
            out["unreadable"] = out["unreadable"] or "a Derive deposit has a status this skill does not know (%s)" % status
            continue
        state, credited = _action(applied, r) if status == "confirmed" else (None, None)
        if state in DEPOSIT_APPLIED:
            if usd is not None and credited and now() - credited < DELIVERED_KEEP_SEC:
                seen = int(int(r.get("timestamp") or 0) / 1000)
                out["items"].append({"kind": "deposit", "amountUsd": round(usd, 2),
                                     "at": min(seen, int(credited)) if seen else int(credited), "status": status,
                                     "txHash": r.get("tx_hash"), "actionId": r.get("action_id"),
                                     "deliveredAt": int(credited)})
            continue
        if usd is None:
            out["unreadable"] = out["unreadable"] or "a Derive deposit of an asset this skill cannot price is on its way"
            continue
        out["usd"] += usd
        out["items"].append({"kind": "deposit", "amountUsd": round(usd, 2), "at": int(int(r.get("timestamp") or 0) / 1000),
                             "status": status, "txHash": r.get("tx_hash"), "actionId": r.get("action_id")})
    for item in _own_sends(address, rows, out["items"], now):
        out["usd"] += item["amountUsd"]
        out["items"].append(item)
    out["usd"] = round(out["usd"], 6)
    if out["items"]:
        _trade_ids(address, out["items"])
    if under >= 0.01:
        out["held"].append({"key": "deposit_below_minimum", "title": UNDER_MINIMUM_TITLE, "valueUsd": round(under, 2)})
    if forfeited >= 0.01:
        out["held"].append({"key": "deposit_forfeited", "title": FORFEITED_TITLE, "valueUsd": round(forfeited, 2)})
    return out


def in_transit(address, now=time.time, account=True, deadline=None):
    deadline = deadline or now() + BUDGET_SEC
    out = withdrawals_in_transit(address, now, account, deadline)
    if not (account or deposit_recent(address, now)):
        return out
    got = deposits_in_transit(address, now, deadline)
    out["usd"] += got["usd"]
    out["items"] += got["items"]
    out["unreadable"] = out["unreadable"] or got["unreadable"]
    if got["held"]:
        out["held"] = got["held"]
    if any(not i.get("deliveredAt") for i in got["items"]) and not account:
        note_deposit(address, now)
    return out


def _landed_at(proof, deadline, now):
    if proof.get("block") is not None and deadline - now() >= 1:
        try:
            return _block_time(proof["block"], now, deadline)
        except (Failed, rail.Refused, rail.Unreadable, KeyError, ValueError, TypeError):
            pass
    return int(now())


def _landed(at, tx):
    return {"deliveredAt": at, **({"txHash": tx} if tx else {})}


def _item(r, tx=None):
    item = {"amountUsd": r["amountUsd"], "at": r["at"], "operationId": r.get("operationId"), "id": r["id"]}
    if r.get("txHash") or tx:
        item["txHash"] = r.get("txHash") or tx
    if r.get("deliveredAt"):
        item["deliveredAt"] = r["deliveredAt"]
    if isinstance(r.get("wallet"), dict):
        item["wallet"] = dict(r["wallet"])
    return item


def note_baseline(address, rid, balance, at):
    def change(d):
        for r in d["records"].get(address.lower(), []):
            if r["id"] == rid and not isinstance(r.get("wallet"), dict) and int(at) <= r["at"]:
                r["wallet"] = {"balance": balance, "at": int(at)}
    try:
        _update(change)
    except OSError as exc:
        sys.stderr.write("transit: could not note a withdrawal's wallet balance: %s\n" % exc)
        return False
    return True


def withdrawals_in_transit(address, now=time.time, account=True, deadline=None):
    deadline = deadline or now() + BUDGET_SEC
    out = {"usd": 0.0, "items": [], "unreadable": None}
    key = address.lower()
    data = _read()
    every = list(data["records"].get(key) or [])
    delivered = [r for r in every if r.get("deliveredAt") and now() - r["deliveredAt"] < DELIVERED_KEEP_SEC]
    records = [r for r in every if not r.get("deliveredAt")]
    consumed = [c["id"] for c in data["consumed"].get(key, [])]

    def finish(landed=None):
        for r in sorted(delivered + [dict(r, **landed[r["id"]]) for r in records if r["id"] in (landed or {})],
                        key=lambda r: r["at"]):
            out["usd"] += r["amountUsd"]
            out["items"].append(_item(r))
        out["items"].sort(key=lambda i: i["at"])
        return out

    if not records:
        if len(delivered) < len(every):
            _apply(key, set(), set(), {}, set(), now, {})
        if not account:
            return finish()
        try:
            rows = _history(address)
        except (Failed, rail.Refused, rail.Unreadable) as exc:
            out["unreadable"] = "can't check Derive withdrawals (%s)" % exc
            return out
        known = {r.get("operationId") for r in delivered if r.get("operationId")}
        for row in rows:
            if row["status"] and row["status"] != "Settled" and not _is_error(row["status"]) \
                    and now() - row["at"] <= FALLBACK_SEC and row["op"] not in known:
                out["usd"] += row["amount"]
                item = {"amountUsd": row["amount"], "at": int(row["at"]), "operationId": row["op"] or None}
                if row.get("tx"):
                    item["txHash"] = row["tx"]
                out["items"].append(item)
        return finish()

    rows, history_why, by_tx, tx_used = None, None, {}, set()
    if len(records) > 1:
        try:
            rows = _history(address)
        except (Failed, rail.Refused, rail.Unreadable) as exc:
            history_why = str(exc)
        else:
            by_tx, tx_used = _prove_by_tx(address, records, rows, set(consumed), deadline, now)
    rest = [r for r in records if r["id"] not in by_tx]
    confirmed, used, progress, chain_why = _scan(address, rest, list(consumed) + list(tx_used), now, deadline) \
        if rest else ({}, set(), {}, None)
    confirmed.update(by_tx)
    used |= tx_used
    if (chain_why or len(confirmed) < len(records)) and rows is None and history_why is None:
        try:
            rows = _history(address)
        except (Failed, rail.Refused, rail.Unreadable) as exc:
            history_why = str(exc)
    if rows is not None:
        left = [r for r in records if r["id"] not in confirmed]
        more, more_used = _prove_by_tx(address, left, rows, set(consumed) | used, deadline, now)
        confirmed.update(more)
        used |= more_used
    history = {row["op"]: row["status"] for row in rows or [] if row["op"]}
    txs = {row["op"]: row["tx"] for row in rows or [] if row["op"] and row.get("tx")}
    landed = {rid: _landed(_landed_at(proof, deadline, now), proof.get("tx")) for rid, proof in confirmed.items()}
    if chain_why and history_why and len(confirmed) < len(records):
        out["unreadable"] = "Derive withdrawals are on their way and could not be checked (%s; %s)" % (chain_why, history_why)
        out["usd"] = sum(r["amountUsd"] for r in records)
        _apply(key, confirmed, used, progress, set(), now, landed)
        return out

    settled = {r["id"] for r in records if r["id"] not in confirmed and history.get(r.get("operationId") or "") == "Settled"}
    for rid in settled:
        rec = next(r for r in records if r["id"] == rid)
        landed[rid] = _landed(int(now()), txs.get(rec.get("operationId") or ""))
    for r in sorted(records, key=lambda r: r["at"]):
        if r["id"] in landed:
            continue
        status = history.get(r.get("operationId") or "", "")
        if _is_error(status):
            out["unreadable"] = out["unreadable"] or "Derive withdrawal of $%.2f failed (status %s); check Derive" % (
                r["amountUsd"], status)
        elif now() - r["at"] > GIVE_UP_SEC:
            out["unreadable"] = out["unreadable"] or "Derive withdrawal of $%.2f sent at %s UTC not seen on Ethereum after 1 h" % (
                r["amountUsd"], _clock(r["at"]))
        out["usd"] += r["amountUsd"]
        out["items"].append(_item(r, txs.get(r.get("operationId") or "")))
    _apply(key, confirmed, used, progress, settled, now, landed)
    return finish(landed)


def clear(address, rid, now=time.time):
    key = address.lower()
    rec = next((r for r in _read()["records"].get(key, []) if r["id"] == rid), None)
    if rec is None:
        return False, "no such record"
    deadline = now() + CLEAR_BUDGET_SEC
    full = dict(rec, scanned=None)
    consumed = [c["id"] for c in _read()["consumed"].get(key, [])]
    try:
        rows = _history(address)
    except (Failed, rail.Refused, rail.Unreadable) as exc:
        rows, history_why = None, str(exc)
    if rows is not None:
        by_tx, tx_used = _prove_by_tx(address, [full], rows, set(consumed), deadline, now)
        if by_tx:
            _apply(key, by_tx, tx_used, {}, set(), now)
            return True, "Derive's payout transaction is confirmed on Ethereum"
    confirmed, used, progress, error = _scan(address, [full], consumed, now, deadline)
    scan_why = error or "no matching transfer found"
    if confirmed:
        _apply(key, confirmed, used, {}, set(), now)
        return True, "its USDC landed on Ethereum"
    if rows is None:
        return False, "%s; and Derive's history could not be read (%s)" % (scan_why, history_why)
    status = next((row["status"] for row in rows if row["op"] == rec.get("operationId") and row["op"]), "")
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
