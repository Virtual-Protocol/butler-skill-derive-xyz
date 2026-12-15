"""What every derive.py command shares: Butler's own commands, Derive's keyless reads, signing,
the trading key in Butler's vault, the owner's approval card and the run that finishes it.

Funding: work out Derive's own deposit address for the owner's account, then file one
`acp trade` that gathers their stablecoins from any chain and delivers USDC there, on
Ethereum. One approval card. It files only what cannot arrive short: Derive gives a deposit
that arrives under $10 to its security module, so the preview's guaranteed arrival (or its
estimate less the slippage) must clear it. A duty passes --plan and files the trade itself.

The trading key: a Derive session key the owner's wallet registers once (a login card and
the key's card), scoped to option orders, option RFQs and moving USDC between the owner's
own subaccounts. It cannot withdraw. It lives in Butler's vault as `derive.<wallet>`
(session.mjs), never in a file.

The approval card: each trade, cancel or withdrawal is typed data (`VenueAction`) the
owner's wallet signs on a card. It is signed by nothing on-chain; this skill checks the
signature recovers to the wallet over exactly the action it stored before acting.
"""

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import base64
import hashlib
import http.client
import io
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request

#: Derive's edge refuses a request with no User-Agent, and urllib's own.
USER_AGENT = "butler-derive-xyz/0.1"
DERIVE_DEPOSIT_URL = "https://api.derive.xyz/v3/public/register_deposit_address"
#: The standard manager: a first deposit creates the owner's PRIME subaccount under it.
DERIVE_PRIME_MANAGER_ID = 1
BASE, ETHEREUM = 8453, 1
MIN_DEPOSIT_USD = 11
#: Derive keeps a deposit that lands under this.
DERIVE_ARRIVAL_FLOOR_USD = 10
#: A USDC-to-USDC move: anything wider is a bad route, not slippage.
SLIPPAGE_PCT = 0.5
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
#: Set by --auto-execute: a duty's own wallet signs its cards hands-free.
AUTO_EXECUTE = False


class Unreadable(RuntimeError):
    """A read failed; nothing was filed."""


class NoCredential(Unreadable):
    """The trading key exists but no longer works (expired, or Derive refused it): a failed read."""
    error_code = "no_credential"


class Refused(RuntimeError):
    """This deposit cannot be filed as asked; nothing was filed."""


class MayHaveActed(RuntimeError):
    """It may have moved money: never run again under the same key; read before anything else."""

    def __init__(self, message, out=None):
        super().__init__(message)
        self.out = out


class VaultBusy(Refused):
    """Butler's vault signs no more for a moment: nothing was signed, so nothing was sent."""


class Unsigned(Refused):
    """The owner's card was rejected or expired unsigned: nothing was done, and nobody needs telling."""


_URLOPEN = urllib.request.urlopen
_IDLE = {}
_IDLE_LOCK = threading.Lock()
#: A connection idle longer than this is not reused for a request that is not a GET: the venue may have
#: dropped it, and a request that fails on a dropped connection is never sent twice.
REUSE_SEND_SEC = 5


class _Answer(io.BytesIO):
    def __init__(self, body, status, headers):
        super().__init__(body)
        self.status, self.headers = status, headers


def proxy_for(netloc):
    """(host, port, CONNECT headers) of the proxy HTTPS_PROXY or HTTP_PROXY names for `netloc`, else
    None. http.client reads neither."""
    env = os.environ.get
    url = env("HTTPS_PROXY") or env("https_proxy") or env("HTTP_PROXY") or env("http_proxy")
    if not url or urllib.request.proxy_bypass_environment(netloc):
        return None
    parts = urllib.parse.urlsplit(url if "://" in url else "http://" + url)
    headers = {}
    if parts.username:
        pair = "%s:%s" % (urllib.parse.unquote(parts.username), urllib.parse.unquote(parts.password or ""))
        headers["Proxy-Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    return parts.hostname, parts.port or 80, headers


def connection(netloc, proxy, timeout):
    context = ssl.create_default_context()
    if proxy is None:
        return http.client.HTTPSConnection(netloc, timeout=timeout, context=context)
    host, port, headers = proxy
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    conn.set_tunnel(netloc, headers=headers)
    return conn


def urlopen(req, timeout=20):
    """`urllib.request.urlopen` over kept-alive HTTPS connections: a venue's TLS handshake once a run,
    not once a call (about 0.45 s a call cold, half that warm)."""
    if urllib.request.urlopen is not _URLOPEN or not req.full_url.startswith("https://"):
        # A test's fake, or a plain-HTTP harness.
        return urllib.request.urlopen(req, timeout=timeout)
    parts = urllib.parse.urlsplit(req.full_url)
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    method = req.get_method()
    headers = dict(req.header_items())
    proxy = proxy_for(parts.netloc)
    pool = (parts.netloc, proxy and proxy[:2])
    for attempt in (0, 1):
        with _IDLE_LOCK:
            idle = _IDLE.setdefault(pool, [])
            conn, used = idle.pop() if idle else (None, 0)
        if conn is not None and method != "GET" and time.time() - used > REUSE_SEND_SEC:
            conn.close()
            conn = None
        reused = conn is not None
        if conn is None:
            conn = connection(parts.netloc, proxy, timeout)
        try:
            conn.timeout = timeout
            conn.request(method, path, body=req.data, headers=headers)
            answer = conn.getresponse()
            body = answer.read()
        except (http.client.HTTPException, OSError) as exc:
            conn.close()
            if reused and method == "GET":
                continue
            raise urllib.error.URLError(exc)
        if answer.will_close:
            conn.close()
        else:
            with _IDLE_LOCK:
                _IDLE[pool].append((conn, time.time()))
        if answer.status >= 400:
            raise urllib.error.HTTPError(req.full_url, answer.status, answer.reason, answer.headers, io.BytesIO(body))
        return _Answer(body, answer.status, answer.headers)


def run_json(argv, what):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run %s: %s" % (what, exc))
    if done.returncode != 0:
        raise Unreadable("%s failed: %s" % (what, (done.stderr or done.stdout).strip()[:300]))
    # `bevo-read request` prints a status line ("approval 7: approved and done") before its JSON.
    text = done.stdout
    start = text.find("{") if not text.lstrip().startswith("{") else 0
    try:
        return json.loads(text[start:] if start >= 0 else text)
    except ValueError:
        raise Unreadable("%s did not answer JSON" % what)


def http_json(url, body=None, headers=None, not_found=None, timeout=20):
    """One keyless call: GET, or POST `body` as JSON."""
    sent = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if body is not None:
        sent["Content-Type"] = "application/json"
    request = urllib.request.Request(url, headers=sent, data=None if body is None else json.dumps(body).encode())
    host = urllib.parse.urlsplit(url).netloc
    try:
        with urlopen(request, timeout=timeout) as response:
            text = response.read().decode()
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        exc.close()
        if exc.code == 404 and not_found is not None:
            return not_found
        raise Unreadable("%s answered HTTP %d: %s" % (host, exc.code, detail))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Unreadable("could not reach %s: %s" % (host, exc))


DEPOSIT_SETUP_LINE = ("Derive already holds an account for this wallet, and only the trading key can read which "
                      "of its accounts a deposit goes to. So two one-time cards come first: a Derive login and the "
                      "trading key, which can never withdraw. Once both are approved, the deposit card follows by "
                      "itself. Approve both within 15 minutes.")


def derive_prime(wallet, mode="file"):
    """(PRIME subaccount id or None when Derive has none yet, the key cards still waiting or None, the
    account view): deposits go to the original PRIME, one per wallet. Naming it reads the account,
    which takes the trading key: a deposit being filed sets the key up first, as a first trade does."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import account
    body = account.read_derive(wallet)
    if body.get("action") == "setup":
        if mode != "file":
            raise Refused("Derive holds an account for this wallet, and finding where a deposit goes reads it "
                          "with the trading key: run `setup` first, on the owner's yes; nothing was filed")
        cred = derive_session_key(wallet)
        if cred.get("waiting_for"):
            return None, {**cred, "card_line": DEPOSIT_SETUP_LINE}, None
        body = account.read_derive(wallet)
        if body.get("action") == "setup":
            raise Unreadable("the trading key is set up but Derive does not accept it yet; nothing was filed")
    return body["account"].get("subaccountId"), None, body["account"]


def venue_name():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "SKILL.md")
    with open(path, encoding="utf-8") as fh:
        head = fh.read().split("\n---", 1)[0]
    meta = re.search(r"^metadata:\s*(\{.*\})\s*$", head, re.M)
    return json.loads(meta.group(1))["butler"]["portfolio"]["name"]


def purpose_args():
    if os.environ.get("BUTLER_TRADE_PURPOSE") != "1":
        return []
    return ["--purpose", "deposit", "--venue", venue_name()]


def trade_argv(amount, chain_out, key, recipient=None):
    argv = ["acp", "trade", "--token-in", "usdc", "--chain-in", str(BASE), "--amount-in", amount,
            "--token-out", "usdc", "--chain-out", str(chain_out)]
    if recipient:
        # Only a trade to a venue's address is a deposit; a bridge to the wallet itself is a move.
        argv += ["--recipient", recipient] + purpose_args()
    return argv + ["--slippage", str(SLIPPAGE_PCT), "--idempotency-key", key]


def preview(argv):
    """The trade's dry run, and the least it lands: a route the bot would refuse is never filed."""
    body = run_json(argv[:-2] + ["--dry-run", "--json"], "acp trade --dry-run")
    summary = str(body.get("summary") or "")
    if "would fail" in summary.lower():
        raise Refused("the trade would fail, so nothing was filed: %s" % summary.strip()[:300])
    guaranteed = re.search(r"receive ~?\s*([\d,.]+)\s+USDC\s*\(min ([\d,.]+)", summary, re.I)
    if guaranteed:
        return summary, float(guaranteed.group(2).replace(",", ""))
    estimate = re.search(r"receive ~?\s*([\d,.]+)\s+USDC", summary, re.I)
    if estimate:
        return summary, float(estimate.group(1).replace(",", "")) * (1 - SLIPPAGE_PCT / 100)
    return summary, None


def file_trade(argv, amount, floor=None):
    """Check the route lands enough, then file it (unless a dry run). Whether the wallet covers it is
    the trade rail's answer: its dry run reads "would fail" with how much the wallet holds."""
    summary, lands = preview(argv)
    if floor is not None:
        if lands is None:
            raise Refused("the route gave no arrival to check against $%d, so nothing was filed: %s"
                          % (floor, summary.strip()[:200]))
        if lands < floor:
            need = amount + (floor - lands)
            raise Refused("this route lands as little as $%.2f, under $%d; deposit at least $%d"
                          % (lands, floor, int(need) + 1))
    return summary, lands


def derive_address(wallet, sub):
    """Derive's own deposit address for the PRIME subaccount, or the one a first deposit creates."""
    params = {"wallet": wallet, "subaccount_id": sub} if sub else {
        "wallet": wallet, "subaccount_id": 0, "manager_id": DERIVE_PRIME_MANAGER_ID}
    body = http_json(DERIVE_DEPOSIT_URL, params)
    if body.get("error"):
        error = body["error"]
        raise Unreadable("Derive gave no deposit address: %s" % (error.get("data") or error.get("message")))
    result = body.get("result") or {}
    address = str(result.get("deposit_address") or "")
    # Derive echoes what it registered: an answer for another wallet or subaccount is not this owner's.
    if (not ADDRESS.match(address) or str(result.get("wallet") or "").lower() != wallet.lower()
            or int(result.get("subaccount_id") or 0) != (sub or 0)):
        raise Unreadable("Derive's deposit address answer did not match this account")
    return address


def deposit_derive(amount, text, key, mode):
    wallet = wallet_of_owner()
    sub, waiting, account = derive_prime(wallet, mode)
    if waiting:
        return {"venue": "derive", "filed": False, "amount_usd": amount, **waiting}
    if sub is not None and (isinstance(sub, bool) or not isinstance(sub, int) or sub <= 0):
        raise Unreadable("Derive gave subaccount id %r" % (sub,))
    address = derive_address(wallet, sub)
    argv = trade_argv(text, ETHEREUM, key, address)
    summary, lands = file_trade(argv, amount, DERIVE_ARRIVAL_FLOOR_USD)
    out = {"venue": "derive", "amount_usd": amount, "deposit_address": address, "wallet": wallet,
           "subaccount_id": sub, "creates_account": sub is None, "lands_at_least_usd": round(lands, 2),
           "preview": summary,
           "card_line": "The card sends $%s of your stablecoins as USDC to %s: your Derive account's own "
                        "deposit address on Ethereum, which Derive gave for your wallet. Derive credits "
                        "what lands there a few minutes after the bridge." % (text, address)}
    out = finish(out, argv, mode)
    if out["filed"] or mode == "plan":
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import transit
        trade = out.get("trade") if isinstance(out.get("trade"), dict) else {}
        transit.note_deposit(wallet, send={"key": key, "usd": amount, "chainId": ETHEREUM, "address": address,
                                           **({"tradeId": str(trade["tradeId"])} if trade.get("tradeId") else {})})
        watch_balance(wallet, deposit=True, usdc=(account or {}).get("usdc"), deposit_key=key)
    return out


def finish(out, argv, mode):
    """`mode`: "file" files the trade, "dry" previews it, "plan" hands it to the caller to file."""
    out["filed"] = mode == "file"
    if mode == "file":
        try:
            out["trade"] = run_json(argv + ["--json"], "acp trade")
        except Unreadable:
            # A card filed for manual signing answers in plain text: the ledger says what was filed.
            key = argv[argv.index("--idempotency-key") + 1]
            read = read_request(key, "trade")
            if not read.get("approvalId"):
                raise
            out["trade"] = {"status": "pending_approval", "approvalId": read["approvalId"]}
    elif mode == "plan":
        flag = lambda name: argv[argv.index(name) + 1] if name in argv else None
        out["plan"] = {"amount_in": flag("--amount-in"), "chain_out": int(flag("--chain-out")),
                       "recipient": flag("--recipient"), "slippage": flag("--slippage")}
        if "--purpose" in argv:
            out["plan"]["purpose_args"] = ["--purpose", flag("--purpose"), "--venue", flag("--venue")]
    return out


def deposit(amount, key, mode="file"):
    if amount < MIN_DEPOSIT_USD:
        raise Refused("Derive's minimum deposit is $%d (Derive keeps a deposit that arrives under $10). Nothing was "
                      "filed: ask the owner whether to deposit $%d instead, and file it only on their yes" % (MIN_DEPOSIT_USD, MIN_DEPOSIT_USD))
    text = ("%.2f" % amount).rstrip("0").rstrip(".")
    if mode == "file" and own_duty_wallet():
        return duty_deposit(float(text), text, key)
    return deposit_derive(float(text), text, key, mode)


USDC_ETHEREUM = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
#: A USDC-to-USDC bridge lands at least this share of what it moved (its slippage is 0.5%).
BRIDGE_LANDS = 0.99
BRIDGE_WAIT_SEC = 2 * 3600


def own_duty_wallet():
    """Inside a duty's own run with its own wallet, signing hands-free: that wallet, else None."""
    if os.environ.get("BEVO_SERVICE_ID") and AUTO_EXECUTE and WALLET["override"]:
        return checksummed(WALLET["override"])
    return None


def transfer_data(to, units):
    return "0xa9059cbb" + _word(int(to, 16)).hex() + _word(units).hex()


def duty_deposit(amount, text, key):
    """A duty's own wallet onto Derive in two steps, each hands-free: a bridge of its USDC to itself on
    Ethereum, then, once that has landed, a send from it to Derive's deposit address. A bridge with a
    recipient would file a card for the owner, which a duty cannot wait on. Each run of the same key
    moves it one step on: {"stage": "bridging"} until the bridge lands, then "sent"; "waiting" (with its
    "approval_id") while either step is a card the owner has not signed."""
    wallet = own_duty_wallet()
    state = load_approval(key)
    if state and state["payload"].get("amount") != text:
        raise Refused("--idempotency-key %s was used for another deposit; use a new key" % key)
    raise_if_ended(state)
    if state and state["status"] == "done":
        return {**state["outcome"], "already_done": True}
    if state and state["status"] == "executing":
        raise MayHaveActed("the send of this deposit to Derive was filed once and its outcome was not recorded; "
                           "it is never sent twice. Read the Derive account and the wallet before anything else")
    if state is None:
        sub, _, account = derive_prime(wallet)
        if sub is not None and (isinstance(sub, bool) or not isinstance(sub, int) or sub <= 0):
            raise Unreadable("Derive gave subaccount id %r" % (sub,))
        address = derive_address(wallet, sub)
        usdc = wallet_usdc(wallet)
        if usdc is None:
            raise Unreadable("its wallet's balances could not be read")
        on_eth = usdc.get(ETHEREUM, 0.0)
        state = {"key": key, "status": "filed", "expires_sec": int(time.time()) + BRIDGE_WAIT_SEC,
                 "payload": {"amount": text, "wallet": wallet, "address": address, "subaccount_id": sub,
                             "usdc_before": (account or {}).get("usdc"), "eth_before": on_eth,
                             "eth_seen": on_eth, "eth_seen_at": int(time.time()),
                             "started": int(time.time()), "stage": "send"}}
        if on_eth + 1e-6 < amount:
            bridge = ("%.2f" % (math.ceil((amount - on_eth) * 100 - 1e-6) / 100)).rstrip("0").rstrip(".")
            argv = trade_argv(bridge, ETHEREUM, key + ":bridge")
            file_trade(argv, float(bridge))
            state["payload"].update(stage="bridge", bridge=bridge)
            # Kept before it is filed: a run killed in between finds the same bridge, never a second.
            save_approval(state)
            import transit
            transit.note_deposit(wallet)
            out = finish({}, argv, "file")
            return {"venue": "derive", "filed": True, "stage": "bridging", "amount_usd": amount,
                    "bridge_usd": float(bridge), "trade": out.get("trade"), "wallet": wallet,
                    "card_line": "Its USDC is on its way to its own wallet on Ethereum; it goes to Derive once there."}
        save_approval(state)
    p = state["payload"]
    if p["stage"] == "bridge":
        return follow_duty_bridge(state, key, amount)
    return send_duty_deposit(state, key)


def follow_duty_bridge(state, key, amount):
    """The bridge's next step. While it is an owner's card (a duty not filed to auto-execute) it answers
    "waiting": nothing has moved, and BRIDGE_WAIT_SEC counts from when the card is first seen signed."""
    p = state["payload"]
    try:
        read = read_request(key + ":bridge", "trade")
    except Unreadable:
        read = {}
    if read.get("state") in ("not_found", "failed", "refused") \
            or read.get("approvalStatus") in ("rejected", "expired", "failed", "superseded"):
        why = ("the move of its USDC to Ethereum was not done (%s); nothing was deposited"
               % (read.get("approvalFailureReason") or read.get("approvalStatus") or read.get("state")))
        end_approval(key, why)
        raise Refused(why)
    if read.get("approvalStatus") == "pending":
        if not p.get("bridge_card") or p.get("approval_id") != read.get("approvalId"):
            p.update(bridge_card=True, approval_id=read.get("approvalId"))
            save_approval(state)
        return bridge_waiting(p, amount)
    if p.get("bridge_card") and not p.get("signed") and read:
        p["signed"] = int(time.time())
        save_approval(state)
    usdc = wallet_usdc(p["wallet"])
    if usdc is None:
        raise Unreadable("its wallet's balances could not be read")
    on_eth = usdc.get(ETHEREUM, 0.0)
    if on_eth + 1e-6 < p["eth_before"] + float(p["bridge"]) * BRIDGE_LANDS:
        if p.get("bridge_card") and not p.get("signed"):
            # Its card was pending at the last read and the ledger is unread now: still a card.
            return bridge_waiting(p, amount)
        if time.time() - p.get("signed", p["started"]) > BRIDGE_WAIT_SEC:
            why = ("its USDC has not reached Ethereum after %d minutes; nothing was deposited, and what arrives "
                   "stays in its wallet" % (BRIDGE_WAIT_SEC // 60))
            end_approval(key, why)
            raise Refused(why)
        return {"venue": "derive", "filed": True, "stage": "bridging", "amount_usd": amount, "wallet": p["wallet"]}
    p.update(stage="send", sending="%.6f" % (math.floor(min(amount, on_eth) * 1e6 + 1e-6) / 1e6),
             eth_seen=on_eth, eth_seen_at=int(time.time()))
    save_approval(state)
    return send_duty_deposit(state, key)


def bridged_usd(key):
    """What a duty deposit under `key` bridged to Ethereum, once that bridge has landed; else 0. It left
    the wallet's other chains (the bridge's slippage inside it) whether or not the send to Derive followed."""
    p = (load_approval(key) or {}).get("payload") or {}
    if p.get("stage") != "send" or not p.get("bridge"):
        return 0.0
    return float(p["bridge"])


def bridge_waiting(p, amount):
    return {"venue": "derive", "filed": True, "stage": "waiting", "waiting_on": "bridge", "amount_usd": amount,
            "bridge_usd": float(p["bridge"]), "wallet": p["wallet"], "approval_id": p.get("approval_id"),
            "trade": {"status": "pending_approval", "approvalId": p.get("approval_id")},
            "card_line": "Its move of $%s of USDC to its own wallet on Ethereum waits on the owner's card; "
                         "nothing has moved yet, and it is never filed twice." % p["bridge"]}


def send_duty_deposit(state, key):
    p = state["payload"]
    sending = float(p.get("sending") or p["amount"])
    if sending < DERIVE_ARRIVAL_FLOOR_USD:
        why = ("only $%.2f reached Ethereum, under the $%d Derive keeps; nothing was sent, and it stays in its "
               "wallet" % (sending, DERIVE_ARRIVAL_FLOOR_USD))
        end_approval(key, why)
        raise Refused(why)
    out = {"venue": "derive", "filed": True, "stage": "sent", "amount_usd": round(sending, 2),
           "deposit_address": p["address"], "wallet": p["wallet"], "subaccount_id": p["subaccount_id"],
           "creates_account": p["subaccount_id"] is None,
           "card_line": "$%.2f of its USDC went from its own wallet on Ethereum to its Derive account's deposit "
                        "address %s; Derive credits it in a few minutes." % (sending, p["address"])}
    if p.get("send_card"):
        # The send became a card on an earlier run: its key's ledger says how it ended, and it is never
        # filed again.
        try:
            read = read_request(key + ":send", "execute")
        except Unreadable:
            read = {}
        if read.get("state") == "executed":
            return sent_duty_deposit(state, {**out, "send": read.get("response")})
        if read.get("state") in ("not_found", "failed", "refused") \
                or read.get("approvalStatus") in ("rejected", "expired", "failed", "superseded"):
            why = ("the send of its USDC to Derive was not done (%s); it stays in its wallet"
                   % (read.get("approvalFailureReason") or read.get("approvalStatus") or read.get("state")))
            end_approval(key, why)
            raise Refused(why)
        return send_waiting(out, sending, read.get("approvalId") or p.get("approval_id"))
    units = int(round(sending * 1e6))
    mark_approval(state, "executing")
    answer = file_signature(["bevo-wallet", "send-transaction", "--to", USDC_ETHEREUM,
                             "--data", transfer_data(p["address"], units), "--chain-id", str(ETHEREUM),
                             "--idempotency-key", key + ":send"], "bevo-wallet send-transaction")
    answer = answer or {}
    if answer.get("status") in ("manual_signing_required", "pending_approval") \
            or (answer.get("approvalId") is not None and not answer.get("transactionHash")):
        # A card (a duty not filed to auto-execute), not a send: nothing has moved, so it is not done.
        p.update(send_card=True, approval_id=answer.get("approvalId"))
        mark_approval(state, "filed")
        return send_waiting({**out, "send": answer}, sending, answer.get("approvalId"))
    return sent_duty_deposit(state, {**out, "send": answer})


def sent_duty_deposit(state, out):
    import transit
    p = state["payload"]
    # The last leg is a send from its own wallet on Ethereum, no `acp trade`: it is listed as on its way from
    # the send, against the wallet's USDC there read before it, until Derive lists the deposit itself.
    send = {"key": state["key"], "usd": out["amount_usd"], "chainId": ETHEREUM, "address": p["address"]}
    tx = (out.get("send") or {}).get("transactionHash")
    if isinstance(tx, str) and tx:
        send["txHash"] = tx
    if isinstance(p.get("eth_seen"), (int, float)) and isinstance(p.get("eth_seen_at"), int):
        send["wallet"] = {"balance": p["eth_seen"], "at": p["eth_seen_at"]}
    transit.note_deposit(out["wallet"], send=send)
    mark_approval(state, "done", outcome=out)
    watch_balance(out["wallet"], deposit=True, usdc=state["payload"].get("usdc_before"))
    return out


def send_waiting(out, sending, approval_id):
    return {**out, "stage": "waiting", "waiting_on": "send", "approval_id": approval_id,
            "card_line": "Its send of $%.2f to Derive waits on the owner's card; nothing has moved yet, and it "
                         "is never sent twice." % sending}


# --- the trading key, in Butler's vault ----------------------------------------------------

#: What this skill keeps on disk: approvals waiting for the owner and their locks. Never a key.
PLACED_FROM_CAP = 2000
DUTY_SESSION = re.compile(r"^agent:main:bevo:duty:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")


def placed_from():
    """Where this run was started from, read only from the environment: a duty's run is
    {"dutyId": uuid}, a chat's {"sessionKey": key}, anything else None."""
    duty = DUTY_SESSION.match(os.environ.get("BEVO_SESSION_ID") or "")
    if duty:
        return {"dutyId": duty.group(1).lower()}
    key = (os.environ.get("BEVO_TURN_SESSION_KEY") or "").strip()
    return {"sessionKey": key} if key and len(key) <= 200 else None


def _placed_dir():
    base = os.environ.get("BEVO_SKILL_DATA_DIR")
    return os.path.join(base, "derive-xyz", "placed-from") if base else None


def _placed_path(directory, wallet, instrument):
    name = hashlib.sha256(("%s|%s" % (str(wallet).lower(), instrument)).encode()).hexdigest()[:32]
    return os.path.join(directory, name + ".json")


def remember_placed_from(wallet, instrument, until):
    """Keep where an order for `instrument` came from, one file per wallet and instrument, until
    `until` (unix seconds). Expired files are pruned and at most PLACED_FROM_CAP are kept. Nothing
    happens without BEVO_SKILL_DATA_DIR or a known source; a failure to write never fails the trade."""
    directory, source = _placed_dir(), placed_from()
    if not directory or not source:
        return
    now = time.time()
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        path = _placed_path(directory, wallet, instrument)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w") as f:
            json.dump({"placedFrom": source, "at": now, "until": until}, f)
        os.replace(tmp, path)
        kept = []
        for entry in os.listdir(directory):
            if not entry.endswith(".json"):
                continue
            full = os.path.join(directory, entry)
            try:
                with open(full) as f:
                    row = json.load(f)
                if float(row["until"]) < now:
                    os.remove(full)
                else:
                    kept.append((float(row["at"]), full))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for _, full in sorted(kept)[:max(0, len(kept) - PLACED_FROM_CAP)]:
            os.remove(full)
    except OSError:
        return


def placed_from_of(wallet, instrument):
    directory = _placed_dir()
    if not directory:
        return None
    try:
        with open(_placed_path(directory, wallet, instrument)) as f:
            row = json.load(f)
        source = row["placedFrom"]
        if float(row["until"]) >= time.time() and isinstance(source, dict) and len(source) == 1:
            return source
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


STATE_DIR = os.environ.get("DERIVE_XYZ_HOME") or os.path.expanduser("~/.derive-xyz")
#: Where options-trading kept a key in a file before this skill: never read, only deleted.
LEGACY_CRED_DIR = os.path.expanduser("~/.options-trading")
SESSION_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session.mjs")
#: In a duty, the vault item is labelled as a duty wallet's.
IN_DUTY = False
VAULT_REFUSALS = {
    "signer_missing": "this Butler's vault cannot be reached (no BEVO_SIGNER); nothing was done",
    "signer_outdated": "this Butler's image cannot sign with a key kept in its vault; it must be redeployed. "
                       "Nothing was done",
    "vault_forbidden": "Butler's vault refused it here (a teardown reads only); nothing was done",
    "vault_full": "Butler's vault is full; nothing was done",
    "vault_rate_limited": "Butler's vault is signing too often right now; try again in a minute. Nothing was done",
}
DERIVE_API = "https://api.derive.xyz/v3"
#: Derive's action domain (the v2 Matching contract, on every network) and its key module.
DERIVE_MATCHING = "0xeB8d770ec18DB98Db922E9D83260A585b9F0DeAD"
DERIVE_SET_SESSION_KEY_MODULE = "0xe330CF64ff6EbF41699aad344Cb21d78db1D2bb6"
#: A year, renewed inside the last 30 days. Derive took a 10-year key (live, 2026-12-08), so a year is
#: our choice, not its cap: a key that can only trade, never withdraw, kept for a bounded time.
DERIVE_KEY_DAYS, RENEW_WITHIN_DAYS = 365, 30
#: A read refuses a key in its last hour: under a pinned vault, which cannot renew it, it is used until then.
PINNED_KEY_LEFT_SEC = 3600

_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
       0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
       0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
       0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M = (1 << 64) - 1


def _rol(v, n):
    return ((v << n) | (v >> (64 - n))) & _M if n else v


def _keccak_f(a):
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        a = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak256(data):
    rate = 136
    msg = bytearray(data) + b"\x01"
    msg += b"\x00" * ((-len(msg)) % rate)
    msg[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            x, y = i % 5, i // 5
            a[x][y] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _keccak_f(a)
    out = b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out


P = 2 ** 256 - 2 ** 32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % P == 0:
        return None
    if p == q:
        lam = 3 * p[0] * p[0] * pow(2 * p[1], P - 2, P) % P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], P - 2, P) % P
    x = (lam * lam - p[0] - q[0]) % P
    return x, (lam * (p[0] - x) - p[1]) % P


def _jdouble(p):
    x, y, z = p
    if not y:
        return (0, 0, 0)
    ysq = y * y % P
    s = 4 * x * ysq % P
    m = 3 * x * x % P
    nx = (m * m - 2 * s) % P
    return nx, (m * (s - nx) - 8 * ysq * ysq) % P, 2 * y * z % P


def _jadd(p, q):
    if not p[2]:
        return q
    if not q[2]:
        return p
    z1z1, z2z2 = p[2] * p[2] % P, q[2] * q[2] % P
    u1, u2 = p[0] * z2z2 % P, q[0] * z1z1 % P
    s1, s2 = p[1] * q[2] * z2z2 % P, q[1] * p[2] * z1z1 % P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 0, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    nx = (r * r - h3 - 2 * u1 * h2) % P
    return nx, (r * (u1 * h2 - nx) - s1 * h3) % P, h * p[2] * q[2] % P


def _mul(k, point=G):
    """k x point, in Jacobian coordinates (one inversion, not one per step); None at infinity."""
    out, add = (0, 0, 0), (point[0], point[1], 1)
    while k:
        if k & 1:
            out = _jadd(out, add)
        add = _jdouble(add)
        k >>= 1
    if not out[2]:
        return None
    zinv = pow(out[2], P - 2, P)
    return out[0] * zinv * zinv % P, out[1] * zinv * zinv * zinv % P


def checksummed(address):
    """EIP-55: a SIWE message names its address only so."""
    raw = address[2:].lower()
    digest = keccak256(raw.encode()).hex()
    return "0x" + "".join(c.upper() if c.isalpha() and int(digest[i], 16) >= 8 else c for i, c in enumerate(raw))


def eip191_digest(text):
    data = text.encode()
    return keccak256(b"\x19Ethereum Signed Message:\n" + str(len(data)).encode() + data)


def recover_address(digest, signature):
    """The checksummed address that made `signature` over `digest`, or None when it recovers nothing."""
    raw = str(signature or "")
    if not re.match(r"^0x[0-9a-fA-F]{130}$", raw):
        return None
    r, s, v = int(raw[2:66], 16), int(raw[66:130], 16), int(raw[130:], 16)
    v = v - 27 if v >= 27 else v
    if not (0 < r < N and 0 < s < N) or v not in (0, 1):
        return None
    y2 = (pow(r, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2:
        return None
    if y & 1 != v:
        y = P - y
    e = int.from_bytes(digest, "big") % N
    r_inv = pow(r, N - 2, N)
    point = _add(_mul(s * r_inv % N, (r, y)), _mul((-e * r_inv) % N))
    if point is None:
        return None
    x, y = point
    return checksummed("0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _word(value):
    return (value % (1 << 256)).to_bytes(32, "big")


DERIVE_ACTION_FIELDS = [("subaccountId", "uint256"), ("nonce", "uint256"), ("module", "address"),
                        ("data", "bytes"), ("expiry", "uint256"), ("owner", "address"), ("signer", "address")]


def derive_action(subaccount, nonce, module, data, expiry, owner, signer):
    """Derive's EIP-712 `Action`, as `acp wallet sign-typed-data` takes it (numbers as strings)."""
    return {
        "domain": {"name": "Matching", "version": "1.0", "chainId": 1, "verifyingContract": DERIVE_MATCHING},
        "types": {"Action": [{"name": n, "type": t} for n, t in DERIVE_ACTION_FIELDS]},
        "primaryType": "Action",
        "message": {"subaccountId": str(subaccount), "nonce": str(nonce), "module": checksummed(module),
                    "data": data, "expiry": str(expiry), "owner": checksummed(owner), "signer": checksummed(signer)},
    }


def derive_action_digest(typed):
    """The EIP-712 digest of a `derive_action`: domain "Matching" 1.0 on chain 1."""
    domain = typed["domain"]
    domain_type = keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
    separator = keccak256(domain_type + keccak256(domain["name"].encode()) + keccak256(domain["version"].encode())
                          + _word(int(domain["chainId"])) + _word(int(domain["verifyingContract"], 16)))
    action_type = keccak256(("Action(%s)" % ",".join("%s %s" % (t, n) for n, t in DERIVE_ACTION_FIELDS)).encode())
    m = typed["message"]
    struct = keccak256(action_type + _word(int(m["subaccountId"])) + _word(int(m["nonce"]))
                       + _word(int(m["module"], 16)) + keccak256(bytes.fromhex(m["data"][2:]))
                       + _word(int(m["expiry"])) + _word(int(m["owner"], 16)) + _word(int(m["signer"], 16)))
    return keccak256(b"\x19\x01" + separator + struct)


#: A Butler wallet other than the owner's main one (a duty's own), set by --wallet.
WALLET = {"override": None}
#: The Butler wallet id a chat named with --wallet for a free wallet: every card is then that wallet's.
FREE_WALLET = {"id": None}
FREE_WALLET_UNSUPPORTED = ("this Butler cannot yet file a card for a wallet other than the AI Wallet; nothing was "
                           "filed. Its money comes home when Butler is updated")


#: How long the owner's wallet, read once from `bevo-read me`, is reused: a stale one fails safe,
#: since every approval is checked against the wallet that signed it.
OWNER_TTL_SEC = 24 * 3600
#: The owner's app language is read again after this long: they switch it in the app, and the next
#: card is in the new one.
LOCALE_TTL_SEC = 60


def own_wallet_row(rows, service, label=""):
    """The duty's own EVM wallet among Butler's wallet rows: the one bound to it, or else the one
    labelled as its own when it was filed (`WALLET_LABEL`). One matcher for this skill and the duty
    programs it writes, so both always act as the same wallet. None when it has none."""
    def usable(row):
        return (isinstance(row, dict) and row.get("chainType") == "ethereum" and row.get("status") != "archived"
                and ADDRESS.match(str(row.get("address") or "")))
    rows = [r for r in rows or [] if usable(r)]
    bound = [r for r in rows if service and r.get("boundDutyId") == service]
    if bound:
        return bound[0]
    labelled = [r for r in rows if label and r.get("label") == label and not r.get("boundDutyId")]
    return labelled[0] if len(labelled) == 1 else None


def duty_label():
    """The wallet label a duty was filed with (its `WALLET_LABEL` setting), or ""."""
    try:
        params = json.loads(os.environ.get("PARAMS") or "{}")
    except ValueError:
        return ""
    return str(params.get("WALLET_LABEL") or "") if isinstance(params, dict) else ""


def duty_wallet():
    """In a duty's own run (`BEVO_SERVICE_ID` set), the EVM Butler wallet that is its own
    (`own_wallet_row`), so the duty's code never names a wallet; None outside a duty, or for a duty
    with no wallet of its own, which may only read. A wallet list that cannot be read stops the
    command rather than fall back to the main wallet, which would move the wrong money."""
    service = os.environ.get("BEVO_SERVICE_ID") or ""
    if not service:
        return None
    rows = run_json(["bevo-read", "get", "/wallets"], "bevo-read get /wallets").get("wallets")
    if not isinstance(rows, list):
        raise Unreadable("bevo-read get /wallets gave no wallet list")
    row = own_wallet_row(rows, service, duty_label())
    return checksummed(row["address"]) if row else None


def send_home(key):
    """A duty's own wallet's USDC back to the owner's main wallet: one `bevo-wallet withdraw` per chain
    holding $1 or more, read fresh first. No `--to` pays the owner's own wallet on that chain, and from
    the duty's own session that runs without a card. {"status": "sent" | "asked" | "failed", "usd",
    "empty"}: "asked" when the server filed a card instead; `empty` from a fresh read afterwards, so a
    send that errored but went through still counts."""
    wallet = WALLET["override"]
    if not wallet:
        raise Refused("home sends a duty's own wallet home; it runs only inside that duty")
    usdc = wallet_usdc(wallet)
    if usdc is None:
        raise Unreadable("its wallet's balances could not be read")
    total, asked, failed = 0.0, False, False
    for chain, held in sorted(usdc.items()):
        amount = int(held * 100) / 100
        if amount < 1:
            continue
        answer = wallet_cli(["withdraw", "--wallet", usdc_label(wallet), "--amount", "%.2f" % amount, "--token",
                             "usdc", "--chain-id", str(chain), "--idempotency-key", "%s:%s" % (key, chain)])
        if not (answer or {}).get("ok"):
            failed = True
            break
        total, asked = total + amount, asked or bool(answer.get("asked"))
    left = wallet_usdc(wallet)
    empty = left is not None and all(v < 1 for v in left.values())
    status = "failed" if failed else "asked" if asked else "sent"
    return {"venue": "derive", "status": status, "usd": round(total, 2), "empty": empty}


def wallet_cli(args, timeout=170):
    """A `bevo-wallet` command's JSON answer; None when it could not be read."""
    try:
        run = subprocess.run(["bevo-wallet", *args], capture_output=True, text=True, timeout=timeout,
                             check=False, env={**os.environ, "BUTLER_OUTPUT": "json"})
        answer = json.loads(run.stdout or "null")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return answer if isinstance(answer, dict) else None


def wallet_row(wallet):
    answer = wallet_cli(["list", "--fresh"], timeout=60)
    for row in (answer or {}).get("wallets") or []:
        if str(row.get("address") or "").lower() == wallet.lower() and row.get("status") != "archived":
            return row
    return None


def usdc_label(wallet):
    row = wallet_row(wallet) or {}
    return str(row.get("label") or wallet)


def wallet_usdc(wallet):
    """`wallet`'s USDC on each chain, {chain id: amount}, read fresh (a Derive withdrawal lands on
    Ethereum); None when unread."""
    row = wallet_row(wallet)
    if row is None or not isinstance(row.get("balances"), list):
        return None
    usdc = {}
    for b in row["balances"]:
        if str(b.get("symbol") or "").upper() != "USDC" or b.get("chainId") is None:
            continue
        if b.get("amount") is None:
            return None
        usdc[int(b["chainId"])] = usdc.get(int(b["chainId"]), 0.0) + float(b["amount"])
    return usdc


def wallet_of_owner():
    """The owner's own EVM wallet, the one Derive knows them by, or --wallet's."""
    if WALLET["override"]:
        return checksummed(WALLET["override"])
    path = os.path.join(STATE_DIR, "owner.json")
    try:
        with open(path) as fh:
            kept = json.load(fh)
        if time.time() - kept["at"] < OWNER_TTL_SEC and ADDRESS.match(kept["wallet"]):
            return checksummed(kept["wallet"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return checksummed(owner_profile()["wallet"])


def owner_profile(ttl=OWNER_TTL_SEC):
    """`bevo-read me`'s wallet and app language, kept a day (`ttl`): a stale wallet fails safe, since
    every approval is checked against the wallet that signed it. The language is read with a
    `LOCALE_TTL_SEC` ttl."""
    path = os.path.join(STATE_DIR, "owner.json")
    try:
        with open(path) as fh:
            kept = json.load(fh)
        if time.time() - kept["at"] < ttl and ADDRESS.match(kept["wallet"]) and "locale" in kept:
            return kept
    except (OSError, ValueError, KeyError, TypeError):
        pass
    body = run_json(["bevo-read", "me"], "bevo-read me")
    user = body.get("user") or {}
    wallet = str(user.get("agentWalletAddress") or "")
    if not ADDRESS.match(wallet):
        raise Unreadable("bevo-read me named no wallet")
    kept = {"wallet": wallet, "locale": user.get("locale"), "at": time.time()}
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(path, "w") as fh:
            json.dump(kept, fh)
    except OSError:
        pass
    return kept


_LANG = {}


def lang():
    """en, ko or zh: the owner's app language for the words on a card or a note; English when unknown.
    Read once a run: a failed read is English for the rest of it, not a read per word."""
    if STATE_DIR not in _LANG:
        try:
            code = str(owner_profile(LOCALE_TTL_SEC).get("locale") or "en").lower()
        except Exception:  # noqa: BLE001 - an unread language is English, never a lost card or note
            code = "en"
        _LANG[STATE_DIR] = code[:2] if code[:2] in WORDS else "en"
    return _LANG[STATE_DIR]


#: Every word the owner reads on a card or in a note, by app language. A card's field names stay
#: English (they are signed, and bevo-server takes ASCII names only); what they say is the owner's.
WORDS = {
    "en": {
        "put": "put", "call": "call",
        "act_open": "Sell {amount} {name} (opens a {kind})", "act_buy": "Buy {amount} {name}",
        "act_buyback": "Buy back {amount} {name} ({closes})", "act_sellback": "Sell back {amount} {name} ({closes})",
        "act_cancel": "Cancel resting order {id}",
        "closes_all": "closes it", "closes_part": "of {held} held",
        "order_rfq": "RFQ: the best maker quote inside the bound, all or nothing",
        "order_sell": "{kind} limit sell {amount} at {price} or more per contract{ro}",
        "order_buy": "{kind} limit buy {amount} at {price} or less per contract{ro}",
        "order_sell_ioc": "IOC limit sell {amount} at {price} or more each (bid now {book}){ro}",
        "order_buy_ioc": "IOC limit buy {amount} at {price} or less each (ask now {book}){ro}",
        "order_market_sell": "Market sell {amount} now at the bid ({book}), none under {price}{ro}",
        "order_market_buy": "Market buy {amount} now at the ask ({book}), none over {price}{ro}",
        "recv_market": "About {gross} at the bid now, less about {fee} in fees",
        "recv_market_min": "About {gross} at the bid, less about {fee} fees; at least {usd}",
        "pay_market": "About {gross} at the ask now, plus about {fee} fees; at most {usd}",
        "reduce_only": ", reduce-only",
        "recv_min": "At least {usd} after fees", "recv_price": "${price} per contract or more, before fees",
        "pay_max": "At most {usd}, fees included",
        "pay_price": "${price} per contract or less, before fees (up to {usd})",
        "coll_usdc": "{usd} USDC locked until it settles", "coll_asset": "{size} {asset} held until it settles",
        "coll_margin": "{usd} USDC posted, {pct}% of {full}; Derive may close it out",
        "part_risk": ("Part collateral: {usd} posted is {pct}% of the {full} this put could cost. If {asset} falls, "
                      "Derive may close it out at a loss, and the loss can take everything in your Derive {name} "
                      "account, not just the {usd}: the cover of its other puts and all its free USDC "
                      "({held} there now). Your choice; say it back before you approve."),
        "platform_fee": "{usd} (Virtuals)",
        "account_sub": "Derive subaccount {id} ({name})", "account_new": "A new Derive {name} subaccount",
        "account_id": "Derive subaccount {id}",
        "moves_first": "Up to {usd} USDC into it from your other Derive accounts",
        "cancel_order": "{side} {size} {instrument} at {price}, {filled} filled",
        "side_buy": "Buy", "side_sell": "Sell",
        "purpose_open": "Approve this Derive sale", "purpose_buy": "Approve this Derive buy",
        "purpose_close": "Approve closing this Derive option", "purpose_cancel": "Approve cancelling a Derive order",
        "purpose_login_withdraw": "Log in to Derive (no money moves)",
        "purpose_withdraw": "Withdraw {amount} USDC from Derive back to this wallet",
        "purpose_login_setup": "Log in to Derive (no money moves)",
        "purpose_key": "Authorize a Derive trading key (cannot withdraw)",
        "purpose_exit_action": "Close this wallet's Derive account out, as its duty ends",
        "wd_action": "Withdraw USDC to your wallet", "wd_amount": "{usd} USDC", "wd_network": "Ethereum",
        "wd_fee": "Up to $1.00 (Derive)", "wd_gather": "{usd} into subaccount {id}",
        "key_action": "Register a trading key",
        "key_permitted": "Option orders you approve; moving USDC between your own Derive subaccounts",
        "key_not_permitted": "Withdrawals, or sending funds out of your Derive account",
        "key_valid_until": "{day} {mon} {year} ({days} days)",
        "months": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec",
        "L:Venue": "Venue", "L:Order": "Order", "L:You receive": "You receive", "L:You pay": "You pay",
        "L:Collateral": "Collateral", "L:Platform fee": "Platform fee", "L:Account": "Account",
        "L:Moves first": "Moves first", "L:Amount": "Amount", "L:To": "To", "L:Network": "Network", "L:Fee": "Fee",
        "L:Gathers first": "Gathers first", "L:Action": "Action", "L:Permitted": "Permitted",
        "L:Not permitted": "Not permitted", "L:Key": "Key", "L:Valid until": "Valid until",
        "n_cancelled": "Done: your {name} order on Derive is cancelled.",
        "n_sold": "Done: Sold {size} {name} on Derive", "n_bought": "Done: Bought {size} {name} on Derive",
        "n_sold_back": "Done: Sold back {size} {name} on Derive",
        "n_bought_back": "Done: Bought back {size} {name} on Derive",
        "n_at": " at {price} each", "n_received": "; you received {usd} after fees",
        "n_cost": "; it cost {usd} with fees",
        "n_resting": "Placed on Derive: your order for {size} {name} is on the book at your price.",
        "n_rest_left": " The other {size} is on the book at your price.",
        "n_withdrawn": "Done: {usd} left Derive; it arrives in your wallet on Ethereum, usually in 5-10 minutes.",
        "n_deposit_filed": "The trading key is set up. Your {usd} deposit card to Derive is filed: approve it to send the money.",
        "n_done": "Done: what you approved on Derive went through.",
        "n_maybe": "Stop: what you approved on Derive may have gone through, but its outcome could not be "
                   "confirmed. Ask me to check before doing anything else.",
        "n_nothing": "Nothing was done: {why}",
        "n_unfinished": "I could not finish what you approved yet ({why}). Ask me and I will try again.",
    },
    "ko": {
        "put": "풋", "call": "콜",
        "act_open": "{name} {amount} 매도 ({kind} 신규)", "act_buy": "{name} {amount} 매수",
        "act_buyback": "{name} {amount} 되사기 ({closes})", "act_sellback": "{name} {amount} 되팔기 ({closes})",
        "act_cancel": "대기 주문 {id} 취소",
        "closes_all": "전량 청산", "closes_part": "보유 {held} 중",
        "order_rfq": "RFQ: 한도 안의 최우선 마켓메이커 호가, 전량 체결 아니면 미체결",
        "order_sell": "{kind} 지정가 매도 {amount}, 계약당 {price} 이상{ro}",
        "order_buy": "{kind} 지정가 매수 {amount}, 계약당 {price} 이하{ro}",
        "order_sell_ioc": "IOC 지정가 매도 {amount}, 개당 {price} 이상 (현재 매수호가 {book}){ro}",
        "order_buy_ioc": "IOC 지정가 매수 {amount}, 개당 {price} 이하 (현재 매도호가 {book}){ro}",
        "order_market_sell": "시장가 매도 {amount}, 현재 매수호가 {book}, 개당 최저 {price}{ro}",
        "order_market_buy": "시장가 매수 {amount}, 현재 매도호가 {book}, 개당 최고 {price}{ro}",
        "recv_market": "현재 매수호가로 약 {gross}, 수수료 약 {fee} 차감",
        "recv_market_min": "매수호가로 약 {gross}, 수수료 약 {fee} 차감; 최소 {usd}",
        "pay_market": "현재 매도호가로 약 {gross}, 수수료 약 {fee} 추가; 최대 {usd}",
        "reduce_only": ", 포지션 축소 전용",
        "recv_min": "수수료 후 최소 {usd}", "recv_price": "계약당 ${price} 이상, 수수료 전",
        "pay_max": "수수료 포함 최대 {usd}",
        "pay_price": "계약당 ${price} 이하, 수수료 전 (최대 {usd})",
        "coll_usdc": "{usd} USDC, 정산 시까지 묶임", "coll_asset": "{asset} {size}, 정산 시까지 보유",
        "coll_margin": "{usd} USDC 담보, {full}의 {pct}%; Derive가 강제 청산할 수 있음",
        "part_risk": ("부분 담보: {usd}는 이 풋이 최대로 잃을 수 있는 {full}의 {pct}%예요. {asset} 가격이 내려가면 "
                      "Derive가 손실을 확정하며 강제 청산할 수 있고, 손실은 {usd}에 그치지 않고 Derive {name} 계정 "
                      "전체에 미칠 수 있어요: 다른 풋의 담보와 모든 자유 USDC(현재 {held}). 선택은 본인이에요; "
                      "승인 전에 다시 확인해 주세요."),
        "platform_fee": "{usd} (Virtuals)",
        "account_sub": "Derive 하위 계정 {id} ({name})", "account_new": "새 Derive {name} 하위 계정",
        "account_id": "Derive 하위 계정 {id}",
        "moves_first": "다른 Derive 계정에서 최대 {usd} USDC 이동",
        "cancel_order": "{instrument} {size} {side}, 가격 {price}, 체결 {filled}",
        "side_buy": "매수", "side_sell": "매도",
        "purpose_open": "이 Derive 매도 승인", "purpose_buy": "이 Derive 매수 승인",
        "purpose_close": "이 Derive 옵션 청산 승인", "purpose_cancel": "Derive 주문 취소 승인",
        "purpose_login_withdraw": "Derive 로그인 (자금 이동 없음)",
        "purpose_withdraw": "Derive에서 이 지갑으로 {amount} USDC 출금",
        "purpose_login_setup": "Derive 로그인 (자금 이동 없음)",
        "purpose_key": "Derive 거래 키 승인 (출금 불가)",
        "purpose_exit_action": "듀티 종료에 따라 이 지갑의 Derive 계정 정리",
        "wd_action": "내 지갑으로 USDC 출금", "wd_amount": "{usd} USDC", "wd_network": "이더리움",
        "wd_fee": "최대 $1.00 (Derive)", "wd_gather": "하위 계정 {id}(으)로 {usd} 먼저 모음",
        "key_action": "거래 키 등록",
        "key_permitted": "내가 승인한 옵션 주문, 내 Derive 하위 계정 간 USDC 이동",
        "key_not_permitted": "출금 또는 Derive 계정 밖으로 송금",
        "key_valid_until": "{year}년 {month}월 {day}일 ({days}일)",
        "months": "1 2 3 4 5 6 7 8 9 10 11 12",
        "L:Venue": "거래소", "L:Order": "주문", "L:You receive": "받는 금액", "L:You pay": "내는 금액",
        "L:Collateral": "담보", "L:Platform fee": "플랫폼 수수료", "L:Account": "계정",
        "L:Moves first": "먼저 이동", "L:Amount": "금액", "L:To": "받는 곳", "L:Network": "네트워크", "L:Fee": "수수료",
        "L:Gathers first": "먼저 모음", "L:Action": "작업", "L:Permitted": "허용",
        "L:Not permitted": "허용 안 됨", "L:Key": "키", "L:Valid until": "유효 기한",
        "n_cancelled": "완료: Derive의 {name} 주문이 취소되었습니다.",
        "n_sold": "완료: Derive에서 {name} {size} 매도", "n_bought": "완료: Derive에서 {name} {size} 매수",
        "n_sold_back": "완료: Derive에서 {name} {size} 되팔기",
        "n_bought_back": "완료: Derive에서 {name} {size} 되사기",
        "n_at": ", 개당 {price}", "n_received": ", 수수료 후 {usd} 수령", "n_cost": ", 수수료 포함 {usd} 지출",
        "n_resting": "Derive에 주문: {name} {size} 주문이 지정한 가격으로 호가창에 있습니다.",
        "n_rest_left": " 나머지 {size}은(는) 지정한 가격으로 호가창에 있습니다.",
        "n_withdrawn": "완료: {usd}가 Derive에서 출금되었습니다. 보통 5~10분 후 이더리움의 지갑에 도착합니다.",
        "n_deposit_filed": "거래 키 설정이 끝났습니다. Derive로 보내는 {usd} 입금 카드가 올라왔습니다: 승인하면 송금됩니다.",
        "n_done": "완료: Derive에서 승인한 작업이 처리되었습니다.",
        "n_maybe": "중지: Derive에서 승인한 작업이 처리되었을 수 있지만 결과를 확인할 수 없습니다. "
                   "다른 작업 전에 확인을 요청해 주세요.",
        "n_nothing": "처리된 것이 없습니다: {why}",
        "n_unfinished": "승인한 작업을 아직 마치지 못했습니다 ({why}). 요청하시면 다시 시도하겠습니다.",
    },
    "zh": {
        "put": "看跌期权", "call": "看涨期权",
        "act_open": "卖出 {amount} {name}（开仓{kind}）", "act_buy": "买入 {amount} {name}",
        "act_buyback": "买回 {amount} {name}（{closes}）", "act_sellback": "卖回 {amount} {name}（{closes}）",
        "act_cancel": "取消挂单 {id}",
        "closes_all": "全部平仓", "closes_part": "持有 {held} 中的部分",
        "order_rfq": "RFQ：限额内最优做市商报价，全部成交或不成交",
        "order_sell": "{kind} 限价卖出 {amount}，每张不低于 {price}{ro}",
        "order_buy": "{kind} 限价买入 {amount}，每张不高于 {price}{ro}",
        "order_sell_ioc": "IOC 限价卖出 {amount}，每张不低于 {price}（当前买价 {book}）{ro}",
        "order_buy_ioc": "IOC 限价买入 {amount}，每张不高于 {price}（当前卖价 {book}）{ro}",
        "order_market_sell": "市价卖出 {amount}，当前买价 {book}，每张不低于 {price}{ro}",
        "order_market_buy": "市价买入 {amount}，当前卖价 {book}，每张不高于 {price}{ro}",
        "recv_market": "按当前买价约 {gross}，扣除约 {fee} 费用",
        "recv_market_min": "按买价约 {gross}，扣除约 {fee} 费用；至少 {usd}",
        "pay_market": "按当前卖价约 {gross}，另加约 {fee} 费用；最多 {usd}",
        "reduce_only": "，仅减仓",
        "recv_min": "扣费后至少 {usd}", "recv_price": "每张不低于 ${price}，未扣费",
        "pay_max": "含费最多 {usd}",
        "pay_price": "每张不高于 ${price}，未含费（最多 {usd}）",
        "coll_usdc": "{usd} USDC，锁定至结算", "coll_asset": "{size} {asset}，持有至结算",
        "coll_margin": "已存 {usd} USDC，为 {full} 的 {pct}%；Derive 可能强制平仓",
        "part_risk": ("部分抵押：{usd} 只是这张看跌期权最多可能亏损的 {full} 的 {pct}%。若 {asset} 下跌，"
                      "Derive 可能亏损平仓，亏损可以拿走你 Derive {name} 账户里的一切，而不只是 {usd}："
                      "其他看跌期权的抵押和全部可用 USDC（现有 {held}）。由你决定；批准前请先复述确认。"),
        "platform_fee": "{usd}（Virtuals）",
        "account_sub": "Derive 子账户 {id}（{name}）", "account_new": "新的 Derive {name} 子账户",
        "account_id": "Derive 子账户 {id}",
        "moves_first": "先从您的其他 Derive 账户转入最多 {usd} USDC",
        "cancel_order": "{side} {size} {instrument}，价格 {price}，已成交 {filled}",
        "side_buy": "买入", "side_sell": "卖出",
        "purpose_open": "批准此 Derive 卖出", "purpose_buy": "批准此 Derive 买入",
        "purpose_close": "批准平仓此 Derive 期权", "purpose_cancel": "批准取消 Derive 订单",
        "purpose_login_withdraw": "登录 Derive（不涉及资金）",
        "purpose_withdraw": "从 Derive 提现 {amount} USDC 回到此钱包",
        "purpose_login_setup": "登录 Derive（不涉及资金）",
        "purpose_key": "授权 Derive 交易密钥（无法提现）",
        "purpose_exit_action": "任务结束，清空此钱包的 Derive 账户",
        "wd_action": "提现 USDC 到您的钱包", "wd_amount": "{usd} USDC", "wd_network": "以太坊",
        "wd_fee": "最多 $1.00（Derive）", "wd_gather": "先将 {usd} 归集到子账户 {id}",
        "key_action": "注册交易密钥",
        "key_permitted": "您批准的期权订单；在您自己的 Derive 子账户间转移 USDC",
        "key_not_permitted": "提现，或把资金转出您的 Derive 账户",
        "key_valid_until": "{year}年{month}月{day}日（{days}天）",
        "months": "1 2 3 4 5 6 7 8 9 10 11 12",
        "L:Venue": "交易所", "L:Order": "订单", "L:You receive": "您收到", "L:You pay": "您支付",
        "L:Collateral": "抵押", "L:Platform fee": "平台费", "L:Account": "账户",
        "L:Moves first": "先转入", "L:Amount": "金额", "L:To": "到", "L:Network": "网络", "L:Fee": "费用",
        "L:Gathers first": "先归集", "L:Action": "操作", "L:Permitted": "允许",
        "L:Not permitted": "不允许", "L:Key": "密钥", "L:Valid until": "有效期至",
        "n_cancelled": "完成：您在 Derive 的 {name} 订单已取消。",
        "n_sold": "完成：在 Derive 卖出 {size} {name}", "n_bought": "完成：在 Derive 买入 {size} {name}",
        "n_sold_back": "完成：在 Derive 卖回 {size} {name}", "n_bought_back": "完成：在 Derive 买回 {size} {name}",
        "n_at": "，每张 {price}", "n_received": "；扣费后您收到 {usd}", "n_cost": "；含费共花费 {usd}",
        "n_resting": "已在 Derive 挂单：您的 {size} {name} 订单以您的价格挂在订单簿上。",
        "n_rest_left": " 其余 {size} 以您的价格挂在订单簿上。",
        "n_withdrawn": "完成：{usd} 已从 Derive 提出，通常 5-10 分钟后到达您在以太坊上的钱包。",
        "n_deposit_filed": "交易密钥已设置。您向 Derive 存入 {usd} 的卡片已提交：批准后即转账。",
        "n_done": "完成：您在 Derive 批准的操作已执行。",
        "n_maybe": "请停止：您在 Derive 批准的操作可能已执行，但无法确认结果。请先让我核实再做其他操作。",
        "n_nothing": "未执行任何操作：{why}",
        "n_unfinished": "我还没能完成您批准的操作（{why}）。告诉我，我会再试。",
    },
}


def say(key, **values):
    """One string in the owner's language (English when it lacks one), its blanks filled."""
    words = WORDS.get(lang()) or WORDS["en"]
    return (words.get(key) or WORDS["en"][key]).format(**values)


def label(name):
    """A card row's label as the owner reads it; the signed field name stays the English one."""
    return say("L:" + name) if ("L:" + name) in WORDS["en"] else name


def valid_until(expiry, now):
    """A key's expiry as the owner reads it: "8 Dec 2027 (365 days)", in UTC like the key itself."""
    at = time.gmtime(expiry)
    return say("key_valid_until", day=at.tm_mday, month=at.tm_mon, mon=say("months").split()[at.tm_mon - 1],
               year=at.tm_year, days=round((expiry - now) / 86400))


def parallel(*calls):
    """Each zero-argument call at once, in threads; their answers in order. The first to raise
    raises here, after all have finished."""
    import concurrent.futures
    if len(calls) < 2:
        return [c() for c in calls]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
        futures = [pool.submit(c) for c in calls]
    return [f.result() for f in futures]


def _vault(cmd, wallet, send=None, address=None, form=None):
    """One call to session.mjs, which asks Butler's vault to keep the trading key and sign with it;
    its JSON answer. The key never reaches this process: only its address and signatures do."""
    argv = ["node", SESSION_SCRIPT, cmd, "--owner", wallet.lower()]
    if address:
        argv += ["--address", address.lower()]
    if form:
        argv.append("--" + form)
    if IN_DUTY and cmd in ("set", "keygen"):
        argv.append("--duty")
    r, w = os.pipe()
    with os.fdopen(r) as answer:
        try:
            done = subprocess.run(argv + ["--fd", str(w)], input=send or "", capture_output=True, text=True,
                                  timeout=60, pass_fds=(w,))
        except FileNotFoundError:
            raise Refused("this Butler has no `node` command, so its vault cannot be reached; nothing was done")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unreadable("Butler's vault did not answer (%s); nothing was done" % exc)
        finally:
            os.close(w)
        text = answer.read()
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Unreadable("Butler's vault did not answer (%s); nothing was done"
                         % ((done.stderr or "").strip()[-200:] or "no reply"))
    return vault_reply(reply)


def vault_reply(reply):
    """session.mjs's answer, or Refused with what it said."""
    if not reply.get("ok"):
        code = str(reply.get("code") or "no answer")
        refused = VaultBusy if code == "vault_rate_limited" else Refused
        raise refused(VAULT_REFUSALS.get(code) or "Butler's vault could not be used (%s: %s); nothing was done"
                      % (code, reply.get("error")))
    return reply


def _signed(reply, digest, address):
    """The vault's signature, once it recovers to the key that was asked to sign."""
    signature = reply.get("signature")
    if recover_address(digest, signature) != checksummed(address):
        raise Unreadable("the trading key's signature did not recover to it; nothing was sent")
    return signature


def vault_keygen(wallet):
    """A new trading key, made inside Butler's vault: its checksummed address."""
    address = str(_vault("keygen", wallet).get("address") or "")
    if not re.match(r"^0x[0-9a-fA-F]{40}$", address):
        raise Unreadable("Butler's vault made no key; nothing was done")
    return checksummed(address)


def vault_sign_action(wallet, address, typed):
    """Derive's `Action` typed data, signed in the vault by the trading key at `address`."""
    reply = _vault("sign", wallet, json.dumps(typed), address=address, form="typed")
    return _signed(reply, derive_action_digest(typed), address)


def vault_sign_message(wallet, address, text):
    """EIP-191 of `text`, signed in the vault by the trading key at `address`."""
    return _signed(_vault("sign", wallet, text, address=address, form="message"), eip191_digest(text), address)


def vault_dropkey(wallet, address):
    _vault("dropkey", wallet, address=address)


_SESSIONS = {}


def load_cred(wallet):
    """The trading key for `wallet` as the vault holds it, in the shape the commands use:
    {wallet, session_key, expiry_sec, keys} once set up, else {keys} or {pending, keys}.
    `keys` are the addresses of every key the vault holds for the wallet. Read once a run."""
    key = wallet.lower()
    if key not in _SESSIONS:
        got = _vault("read", wallet)
        session = got.get("session") or {}
        keys = [str(k).lower() for k in got.get("keys") or []]
        if "header" in session and not pinned_to(wallet):
            _vault("set", wallet, json.dumps({"header": None}))
        cred = {"keys": keys}
        if session.get("pending"):
            cred["pending"] = session["pending"]
        address = str(session.get("address") or "")
        if address and address.lower() in keys:
            cred.update(wallet=checksummed(wallet), session_key=checksummed(address),
                        expiry_sec=int(session.get("expirySec") or 0))
        _SESSIONS[key] = cred
    return _SESSIONS[key]


def save_cred(wallet, cred):
    """Writes `cred` (load_cred's shape) over what the vault holds for `wallet`."""
    patch = {"address": cred.get("session_key"), "expirySec": cred.get("expiry_sec"), "header": None,
             "pending": cred.get("pending")}
    _vault("set", wallet, json.dumps(patch))
    _SESSIONS[wallet.lower()] = cred


def _drop_keys(wallet, keys, keep):
    """Removes from the vault every key of `wallet` but `keep`: an old one, or one a stopped setup left."""
    for address in keys:
        if address.lower() != str(keep or "").lower():
            try:
                vault_dropkey(wallet, address)
            except (Refused, Unreadable):
                pass


def read_request(key, route):
    """The ledger's answer for one idempotency key. `bevo-read request` exits non-zero for a key
    nothing was filed under, with `{"state": "not_found"}` as its answer: that is an answer (a card
    the server refused to file), not an unreadable ledger."""
    try:
        done = subprocess.run(["bevo-read", "request", key, "--route", route], capture_output=True, text=True,
                              timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run bevo-read request: %s" % exc)
    for text in (done.stdout or "", done.stderr or ""):
        start = text.find("{")
        try:
            body = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            continue
        if isinstance(body, dict) and (done.returncode == 0 or body.get("state") == "not_found"):
            return body
    raise Unreadable("bevo-read request failed: %s" % (done.stderr or done.stdout).strip()[:300])


def card_result(key):
    """("signed", outcome), ("waiting", None) or ("refused", why) for one sign card."""
    for attempt in range(16):
        read = read_request(key, "execute")
        outcome = read.get("approvalOutcome") or {}
        if outcome.get("signature"):
            return "signed", outcome
        response = read.get("response") or {}
        if read.get("state") == "executed" and response.get("signature"):
            return "signed", response
        status = read.get("approvalStatus")
        # Approved but not yet signed: the signature lands a moment after the tap.
        if status not in ("approved", "signing", "executing") or attempt == 15:
            break
        time.sleep(0.5)
    if read.get("state") == "not_found" or status in ("rejected", "failed", "expired"):
        return "refused", read.get("approvalFailureReason") or status or "not found"
    return "waiting", None


def file_signature(argv, what):
    """File one sign card (or sign hands-free in a duty); its JSON answer. On a free Butler wallet named
    from a chat (`FREE_WALLET`), the card is that wallet's."""
    named = ["--wallet", FREE_WALLET["id"]] if FREE_WALLET["id"] else []
    try:
        return run_json(argv + named + (["--auto-execute"] if AUTO_EXECUTE else []) + ["--json"], what)
    except Unreadable as exc:
        if named and "--wallet" in str(exc) and "unknown option" in str(exc):
            # Never filed again without it: that card would be the main wallet's.
            raise Refused(FREE_WALLET_UNSUPPORTED)
        raise


def pinned_to(wallet):
    """Whether this run's vault is pinned to `wallet`, as the Butler runs a venue command for a duty
    wallet: it signs with that wallet's keys but makes, saves and drops none."""
    pin = os.environ.get("BEVO_SIGNER_ADDRESS") or ""
    return bool(pin) and pin.lower() == str(wallet).lower()


def owner_signature(wallet, argv, digest, what):
    """`wallet`'s own signature, given at once because it is its duty's own exit (`AUTO_EXECUTE`). Refused
    when the server would file a card instead: nothing waits on a card here."""
    if not AUTO_EXECUTE:
        raise Refused("the wallet signs for itself only inside its own duty; nothing was sent")
    got = file_signature(argv, what)
    signature = got.get("signature") if got.get("status") == "signed" else None
    if not signature:
        raise Refused("the wallet did not sign by itself (%s); nothing was sent" % (got.get("status") or "no answer"))
    if recover_address(digest, signature) != checksummed(wallet):
        raise Unreadable("the wallet's signature did not recover to it; nothing was sent")
    return signature


def owner_login(wallet):
    """Derive's login headers signed by `wallet` itself (see `owner_signature`)."""
    stamp = str(int(time.time() * 1000))
    signature = owner_signature(wallet, ["acp", "wallet", "sign-message", "--message", stamp, "--purpose",
                                         say("purpose_login_withdraw"), "--idempotency-key",
                                         "drv:own:%s:%s:login" % (wallet[2:10].lower(), stamp)],
                                eip191_digest(stamp), "acp wallet sign-message")
    return derive_headers(checksummed(wallet), stamp, signature)


def owner_sign_action(wallet, typed):
    """A Derive `Action` signed by `wallet` itself as its own signer (see `owner_signature`)."""
    return owner_signature(wallet, ["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed), "--chain-id", "1",
                                    "--purpose", say("purpose_exit_action"), "--idempotency-key",
                                    "drv:own:%s:%s" % (wallet[2:10].lower(), typed["message"]["nonce"])],
                           derive_action_digest(typed), "bevo-wallet sign-typed-data")


def abi_session_key_data(address, expiry_sec, scopes=()):
    """SET_SESSION_KEY's data: (address key, uint256 expiry, uint256[] scopes, uint256[] subaccounts),
    subaccounts empty: on every subaccount. No scopes is a read-only key."""
    words = [int(address, 16), expiry_sec, 0x80, 0xA0 + 32 * len(scopes), len(scopes), *scopes, 0]
    return "0x" + "".join(w.to_bytes(32, "big").hex() for w in words)


def derive_headers(wallet, timestamp, signature):
    return {"X-DeriveWallet": wallet, "X-DeriveTimestamp": timestamp, "X-DeriveSignature": signature}


def login_headers(cred):
    stamp = str(int(time.time() * 1000))
    return derive_headers(cred["wallet"], stamp, vault_sign_message(cred["wallet"], cred["session_key"], stamp))


def derive_private(method, params, headers):
    body = http_json("%s/%s" % (DERIVE_API, method), params, headers)
    if body.get("error"):
        error = body["error"]
        raise Unreadable("Derive %s: %s" % (method, error.get("data") or error.get("message")))
    return body.get("result") or {}


def waiting(venue, keys, line):
    return {"venue": venue, "ready": False, "waiting_for": "signature", "sign_keys": keys, "card_line": line}


#: The trading key's scopes, as Derive's own `private/set_session_key_debug` encodes them: option
#: orders, option RFQs, and moving USDC between the owner's own subaccounts. Withdraw (1), admin (0)
#: and transfer:all (11) are never granted.
TRADE_SCOPES = [6, 10, 12, 13]
TRADE_PROTOCOL_SCOPES = ["trade:orderbook:option", "trade:rfq:option", "transfer:existing_subaccount",
                         "transfer:new_subaccount"]
SETUP_CARD_LINE = ("Two cards ask you, once, to let Butler trade options on your Derive account: a login with "
                   "your wallet, and a trading key that cannot withdraw or send money out of Derive. Each trade "
                   "still waits for your own approval. Approve both within 15 minutes.")


def derive_session_key(wallet, renew=True):
    """The trading key for `wallet`: ready, or the owner's two cards to approve.

    Setting it up: the owner's Derive login (their wallet's signature of a timestamp) and their
    SET_SESSION_KEY action for a new key with TRADE_SCOPES, on every subaccount. The key is made
    and kept in Butler's vault, which signs with it; this process sees only its address. Then the
    key signs one login to check it works. Nothing of that login is kept: each account read signs a
    fresh one in the vault."""
    cred = load_cred(wallet)
    now = time.time()
    if cred.get("session_key") and cred.get("expiry_sec", 0) - now > RENEW_WITHIN_DAYS * 86400:
        return cred
    if pinned_to(wallet):
        # A pinned vault makes no key: one still valid is used to its end, and with none (an account
        # opened before this skill) the wallet signs for itself.
        if cred.get("session_key") and cred.get("expiry_sec", 0) - now > PINNED_KEY_LEFT_SEC:
            return cred
        return {"wallet": checksummed(wallet), "owner_signed": True}
    if not renew:
        # Where the wallet may sign nothing (a copy that is copying): a key still valid is used to
        # the end, and one that has lapsed waits, with no card filed.
        if cred.get("session_key") and cred.get("expiry_sec", 0) > now:
            return cred
        return {"venue": "derive", "ready": False, "waiting_for": "signature", "sign_keys": [],
                "card_line": "The trading key has lapsed and cannot be renewed here; nothing was filed."}
    pending = cred.get("pending")
    if not pending:
        address = vault_keygen(wallet)
        expiry = int(now) + DERIVE_KEY_DAYS * 86400
        stamp = str(int(now * 1000))
        tag = "drv:key:%s:%s" % (wallet[2:10].lower(), stamp)
        typed = derive_action(0, int(now * 1000) * 1_000_000 + int.from_bytes(os.urandom(2), "big"),
                              DERIVE_SET_SESSION_KEY_MODULE, abi_session_key_data(address, expiry, TRADE_SCOPES),
                              int(now) + 3600, wallet, wallet)
        pending = {"address": address, "expiry": expiry, "stamp": stamp, "typed": typed, "tag": tag}
        # Kept before the cards are filed: a run killed in between finds the same key, not a new one.
        save_cred(wallet, {**cred, "pending": pending})
        file_signature(["acp", "wallet", "sign-message", "--message", stamp, "--purpose",
                        say("purpose_login_setup"), "--idempotency-key", tag + ":login"],
                       "acp wallet sign-message")
        file_signature(["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed), "--chain-id", "1",
                        "--purpose", say("purpose_key"),
                        "--reading", json.dumps({
                            label("Action"): say("key_action"), label("Permitted"): say("key_permitted"),
                            label("Not permitted"): say("key_not_permitted"), label("Key"): address,
                            label("Valid until"): valid_until(expiry, now)},
                            ensure_ascii=False),
                        "--idempotency-key", tag + ":key"], "bevo-wallet sign-typed-data")
    states = [card_result(pending["tag"] + suffix) for suffix in (":login", ":key")]
    if any(state == "refused" for state, _ in states):
        save_cred(wallet, {k: v for k, v in cred.items() if k != "pending"})
        _drop_keys(wallet, [pending["address"]], cred.get("session_key"))
        why = "; ".join(str(v) for state, v in states if state == "refused")
        raise Refused("the Derive key cards were not signed (%s); run it again to ask anew" % why)
    if any(state == "waiting" for state, _ in states):
        return waiting("derive", [pending["tag"] + ":login", pending["tag"] + ":key"], SETUP_CARD_LINE)
    login, action = states[0][1], states[1][1]
    message = pending["typed"]["message"]
    derive_private("private/set_session_key", {
        "wallet": wallet, "public_session_key": pending["address"], "expiry_sec": pending["expiry"],
        "protocol_scopes": TRADE_PROTOCOL_SCOPES, "offchain_scopes": ["account_info"], "label": "butler-derive-xyz",
        "module": DERIVE_SET_SESSION_KEY_MODULE, "nonce": message["nonce"], "signer": wallet,
        "signature": action["signature"], "signature_expiry_sec": int(message["expiry"])},
        derive_headers(wallet, pending["stamp"], login["signature"]))
    stamp = str(int(time.time() * 1000))
    derive_private("private/get_subaccounts", {"wallet": wallet},
                   derive_headers(wallet, stamp, vault_sign_message(wallet, pending["address"], stamp)))
    held = cred.get("keys") or []
    cred = {"wallet": wallet, "session_key": checksummed(pending["address"]), "expiry_sec": pending["expiry"],
            "keys": [pending["address"].lower()]}
    save_cred(wallet, cred)
    _drop_keys(wallet, held, pending["address"])
    return cred


# --- the owner's approval card: their signed yes to one action taken with the trading key --------
# Typed data no contract ever executes (bevo-server docs/butler-sign.md, "A skill's own off-chain
# action"): the card is titled "derive.xyz asks: {summary}" and shows every signed row.

APPROVAL_TYPE = "VenueAction"
APPROVAL_CHAIN = 8453
APPROVAL_DOMAIN = {"name": "derive.xyz", "version": "1", "chainId": APPROVAL_CHAIN}
#: 16 zero bytes, where no contract can be deployed, then this skill's own tag ("deri"): how
#: bevo-server tells a skill's own action from a contract's.
APPROVAL_ADDRESS = "0x" + "0" * 32 + "64657269"
APPROVAL_ROW = re.compile(r"^[A-Z][A-Za-z0-9 ()%.,'/-]{0,39}$")
#: The card holds at most 12 fields: the summary, these rows, and the three that bind it.
APPROVAL_ROWS = (2, 8)
APPROVAL_BINDING = (("key", "string"), ("detailsHash", "bytes32"), ("deadline", "uint64"))
#: The card is swept after 30 minutes; this leaves room for clock skew.
APPROVAL_TTL_SEC = 25 * 60


def _field_name(label):
    words = re.findall(r"[A-Za-z0-9]+", label)
    return words[0].lower() + "".join(w[:1].upper() + w[1:].lower() for w in words[1:])


def approval_fields(rows):
    """The typed data's fields for `rows` [(label, value)]: the first row, "Action", is the summary."""
    return [("summary", "string")] + [(_field_name(label), "string") for label, _ in rows[1:]] + list(APPROVAL_BINDING)


def approval_typed(rows, key, details_hash, deadline):
    """The card's typed data, refused unless bevo-server would file it."""
    if not APPROVAL_ROWS[0] <= len(rows) <= APPROVAL_ROWS[1] or rows[0][0] != "Action":
        raise Refused("an approval has %d to %d rows, Action first, not %d"
                      % (APPROVAL_ROWS[0], APPROVAL_ROWS[1], len(rows)))
    seen = set()
    for label, value in rows:
        value = str(value)
        if not APPROVAL_ROW.match(label) or not 0 < len(value) <= 80 or "\n" in value or "\r" in value:
            raise Refused("approval row %r is not one the card can show" % ("%s: %s" % (label, value))[:60])
        name = _field_name(label)
        if name in seen or name in ("summary", "key", "detailsHash", "deadline"):
            raise Refused("approval row %r appears twice" % label)
        seen.add(name)
    message = {"summary": str(rows[0][1])}
    message.update({_field_name(label): str(value) for label, value in rows[1:]})
    message.update(key=key, detailsHash=details_hash, deadline=str(deadline))
    return {"domain": {**APPROVAL_DOMAIN, "verifyingContract": APPROVAL_ADDRESS},
            "types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                       {"name": "chainId", "type": "uint256"},
                                       {"name": "verifyingContract", "type": "address"}],
                      APPROVAL_TYPE: [{"name": n, "type": t} for n, t in approval_fields(rows)]},
            "primaryType": APPROVAL_TYPE, "message": message}


def approval_digest(typed):
    """The EIP-712 digest the owner's wallet signs for `approval_typed`'s answer."""
    domain = typed["domain"]
    separator = keccak256(keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
                          + keccak256(domain["name"].encode()) + keccak256(domain["version"].encode())
                          + _word(int(domain["chainId"])) + _word(int(domain["verifyingContract"], 16)))
    fields = [(f["name"], f["type"]) for f in typed["types"][APPROVAL_TYPE]]
    kind = keccak256(("%s(%s)" % (APPROVAL_TYPE, ",".join("%s %s" % (t, n) for n, t in fields))).encode())
    words = []
    for name, kind_of in fields:
        value = typed["message"][name]
        if kind_of == "string":
            words.append(keccak256(str(value).encode()))
        elif kind_of == "bytes32":
            words.append(bytes.fromhex(value[2:]))
        else:
            words.append(_word(int(value)))
    return keccak256(b"\x19\x01" + separator + keccak256(kind + b"".join(words)))


def details_hash(rows, payload):
    """Binds the signature to the exact action stored beside it, not only to what the card shows."""
    return "0x" + keccak256(json.dumps({"rows": rows, "payload": payload}, sort_keys=True,
                                       separators=(",", ":")).encode()).hex()


def approval_path(key):
    return os.path.join(STATE_DIR, "approval-%s.json" % hashlib.sha256(key.encode()).hexdigest()[:32])


def load_approval(key):
    try:
        with open(approval_path(key)) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return None
    return state if state.get("key") == key else None


def save_approval(state):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    path = approval_path(state["key"])
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(state, fh)
    os.chmod(tmp, 0o600)
    # Whole or not at all: a run killed mid-write never leaves an approval that reads as none.
    os.replace(tmp, path)


def drop_approval(key):
    try:
        os.remove(approval_path(key))
    except OSError:
        pass


def request_approval(key, rows, payload, purpose, now=None):
    """File the owner's approval card for `rows`, keeping `payload`, the exact action it approves,
    beside it. The waiting answer."""
    now = time.time() if now is None else now
    expires = int(now) + APPROVAL_TTL_SEC
    rows = [[label, str(value)] for label, value in rows]
    typed = approval_typed(rows, key, details_hash(rows, payload), expires)
    card_key = "%s:approve:%s" % (key, os.urandom(4).hex())
    filed = file_signature(["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed),
                            "--chain-id", str(APPROVAL_CHAIN), "--purpose", purpose[:140],
                            "--reading", json.dumps({label(name): value for name, value in rows[1:]}, ensure_ascii=False),
                            "--idempotency-key", card_key], "bevo-wallet sign-typed-data")
    state = {"key": key, "card_key": card_key, "rows": rows, "typed": typed, "expires_sec": expires,
             "payload": payload, "status": "filed", "filed": filed if filed.get("status") == "signed" or filed.get("signature") else None}
    save_approval(state)
    return approval_waiting(state, filed.get("approvalId"))


def approval_waiting(state, approval_id=None):
    rows = ["%s: %s" % (label, value) for label, value in state["rows"]]
    return {"ready": False, "waiting_for": "approval", "sign_key": state["card_key"], "approval_id": approval_id,
            "approval": rows,
            "card_line": "An approval card shows exactly what I will do: %s. Approve it before %s and "
                         "run the same command again; nothing happens until then."
                         % (state["rows"][0][1], time.strftime("%H:%M UTC", time.gmtime(state["expires_sec"])))}


def verify_approval(state, wallet, outcome, now=None):
    """Refused unless `outcome` is `wallet`'s signature of exactly the typed data built, binding exactly
    the stored action, still in time."""
    now = time.time() if now is None else now
    typed = state["typed"]
    if typed["message"].get("detailsHash") != details_hash(state["rows"], state["payload"]):
        raise Refused("the stored action is not the one the card showed; nothing was done")
    signer = recover_address(approval_digest(typed), outcome.get("signature"))
    if signer is None or signer.lower() != wallet.lower():
        raise Refused("the approval was not signed by your wallet %s; nothing was done" % wallet)
    if now >= state["expires_sec"]:
        raise Refused("the approval expired at %s before it was used; nothing was done"
                      % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(state["expires_sec"])))


def approve(rows, key, wallet, payload=None, purpose="Approve this action", now=None):
    """The owner's yes to one action. ("waiting", answer) until the card is signed; then
    ("approved", state) with the stored payload, verified to be `wallet`'s signature of exactly
    this message and unexpired. A refused, expired or forged approval is dropped and refused,
    so the next run asks anew. ("done", state) once `consume_approval` spent it."""
    state = load_approval(key)
    if state is None:
        return "waiting", request_approval(key, rows, payload, purpose, now)
    raise_if_ended(state)
    if state["status"] in ("done", "executing"):
        return state["status"], state
    if state.get("filed"):
        result, value = "signed", state["filed"]
    else:
        result, value = card_result(state["card_key"])
    if result == "waiting":
        if (time.time() if now is None else now) >= state["expires_sec"]:
            why = "the approval card expired unsigned; nothing was done"
            end_approval(key, why, unsigned=True)
            raise Unsigned(why)
        return "waiting", approval_waiting(state)
    if result == "refused":
        why = "the approval card was not signed (%s); nothing was done" % value
        end_approval(key, why, unsigned=True)
        raise Unsigned(why)
    try:
        verify_approval(state, wallet, value, now)
    except Refused as exc:
        end_approval(key, exc)
        raise
    return "approved", state


ENDED_NOTE = ("this key already ended that way, and it is never filed again: a new attempt is a new quote, "
              "a new yes and a new key")


def end_approval(key, why, unsigned=False):
    """Keep how a key's approval ended (refused, unsigned, lapsed, not filled) instead of forgetting it,
    so running the same command again says so rather than filing a new card for the owner."""
    state = load_approval(key)
    if state is not None and state.get("status") != "done":
        mark_approval(state, "ended", why=str(why), unsigned=bool(unsigned))


def raise_if_ended(state):
    if state and state.get("status") == "ended":
        why = "%s (%s)" % (str(state.get("why") or "it ended").rstrip(". "), ENDED_NOTE)
        raise (Unsigned if state.get("unsigned") else Refused)(why)


def mark_approval(state, status, **extra):
    """Single use: "executing" before the action runs (never run twice), "done" with its outcome."""
    state.update(status=status, **extra)
    save_approval(state)
    return state


class key_lock:
    """One run at a time for one idempotency key, across processes: the background run that finishes an
    approved card and a run the owner asked for wait their turn, so the second reads the first's outcome."""

    def __init__(self, key):
        self.key, self.fh = key, None

    def __enter__(self):
        if self.key:
            import fcntl
            os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
            self.fh = open(approval_path(self.key)[:-5] + ".lock", "a")
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()


#: The background run's pace reading the card, (seconds since the card was filed, seconds between reads):
#: the status reads share 60 a minute with every other read Butler makes.
WATCH_PACE = ((90, 1.5), (600, 5), (None, 15))
WATCH_MAX_SEC = APPROVAL_TTL_SEC + 60
WATCH_ENV = "DERIVE_XYZ_WATCH"
#: Unreadable answers in a row before the background run gives up and says so.
WATCH_FAILS = 5


def _attempt(run, args, anomaly):
    """(exit code, JSON out, stderr line, whether the owner's card went unsigned)."""
    try:
        return 0, run(args), None, False
    except (anomaly, MayHaveActed) as exc:
        return 3, getattr(exc, "out", None), "anomaly: %s" % exc, False
    except (Refused, ValueError) as exc:
        return 2, None, "refused: %s" % exc, isinstance(exc, Unsigned)
    except Unreadable as exc:
        code = getattr(exc, "error_code", None)
        out = {**({"_error_code": code} if code else {}), **({"retry": True} if getattr(exc, "retry", False) else {})}
        return 1, out or None, "error: %s" % exc, False


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def watch(out, key):
    """Start (once) the background run that finishes `out`'s card the moment the owner signs it and tells
    them the outcome, so nothing waits for Butler's next turn. `out` unchanged when it cannot start."""
    if AUTO_EXECUTE or os.environ.get(WATCH_ENV) or not shutil.which("bevo-notify"):
        return out
    pid_path = approval_path(key)[:-5] + ".watch"
    try:
        with open(pid_path) as fh:
            pid = int(fh.read().strip())
        if _alive(pid):
            return {**out, "watch_pid": pid}
    except (OSError, ValueError):
        pass
    argv = [os.path.abspath(sys.argv[0]), *sys.argv[1:]]
    try:
        child = _spawn_watch(key, argv, {})
        _save_owed(key, argv)
    except (OSError, AttributeError, TypeError):
        return out
    line = re.sub(r",? *(and |then )?run the same command again(; nothing happens until then)?", "",
                  out.get("card_line") or "")
    if line:
        out = {**out, "card_line": line.rstrip(". ") + ". It goes through the moment you approve, and I will send "
                                                         "you the outcome."}
    return {**out, "watch_pid": child.pid}


#: What a background run needs from the chat it was started in, kept so a run restarted after the
#: Butler restarts still reports to that chat. Never a token: the restarting run has its own.
OWED_ENV = ("BEVO_SESSION_ID", "BEVO_TURN_SESSION_KEY")


def _spawn_watch(key, argv, env):
    base = approval_path(key)[:-5]
    log = open(base + ".log", "a")
    child = subprocess.Popen([sys.executable, *argv], env={**os.environ, **env, WATCH_ENV: "1"},
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             close_fds=True)
    with open(base + ".watch", "w") as fh:
        fh.write(str(child.pid))
    return child


def _save_owed(key, argv):
    """A background run still owed: kept until it ends, so `resume_watches` can restart it."""
    path = approval_path(key)[:-5] + ".owed"
    with open(path, "w") as fh:
        json.dump({"key": key, "argv": argv, "at": time.time(),
                   "env": {k: os.environ[k] for k in OWED_ENV if os.environ.get(k)}}, fh)
    os.chmod(path, 0o600)


def _drop_owed(key):
    try:
        os.remove(approval_path(key)[:-5] + ".owed")
    except OSError:
        pass


def resume_watches(now=time.time):
    """Restart each background run that died before it finished (the Butler was restarted or
    redeployed while a card waited), so an approved card is still carried out and reported. A run
    whose card lapsed answers so and ends; one that may have acted says so and never acts again."""
    if AUTO_EXECUTE or os.environ.get(WATCH_ENV) or not shutil.which("bevo-notify"):
        return []
    import fcntl
    import glob
    restarted = []
    for path in glob.glob(os.path.join(STATE_DIR, "approval-*.owed")):
        base = path[:-5]
        try:
            with open(path) as fh:
                owed = json.load(fh)
            if now() - float(owed["at"]) > WATCH_MAX_SEC + 600 or approval_path(owed["key"])[:-5] != base:
                os.remove(path)
                continue
            with open(base + ".lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue
                try:
                    with open(base + ".watch") as fh:
                        if _alive(int(fh.read().strip())):
                            continue
                except (OSError, ValueError):
                    pass
                _spawn_watch(owed["key"], owed["argv"], owed.get("env") or {})
                restarted.append(owed["key"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return restarted


def money_text(value):
    return "-$%.2f" % -value if value < 0 else "$%.2f" % value


def outcome_line(out):
    """One plain line for the owner, in their language: what the approved action did."""
    name, filled = out.get("instrument"), out.get("filled_size")
    if out.get("cancelled"):
        return say("n_cancelled", name=name or "")
    if out.get("op") in ("open", "buy", "close") and name:
        if filled:
            verb = {"open": "n_sold", "buy": "n_bought"}.get(out["op"]) or (
                "n_sold_back" if out.get("side") == "sell" else "n_bought_back")
            line = say(verb, size=filled, name=name)
            if out.get("avg_price"):
                line += say("n_at", price=money_text(out["avg_price"]))
            if out.get("net_usd") is not None:
                line += say("n_received", usd=money_text(out["net_usd"]))
            elif out.get("total_cost_usd") is not None:
                line += say("n_cost", usd=money_text(out["total_cost_usd"]))
            line += {"zh": "。"}.get(lang(), ".")
            if (out.get("resting") or {}).get("remaining_size"):
                line += say("n_rest_left", size=out["resting"]["remaining_size"])
            return line
        return say("n_resting", size=(out.get("resting") or {}).get("remaining_size") or "", name=name)
    if out.get("withdrawn_usdc"):
        return say("n_withdrawn", usd=money_text(float(out["withdrawn_usdc"])))
    if out.get("deposit_address") and out.get("filed"):
        return say("n_deposit_filed", usd=money_text(float(out["amount_usd"])))
    return say("n_done")


def notify(line):
    try:
        subprocess.run(["bevo-notify", line], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass


#: The hub installs the skill under its name: the folder above scripts/.
HUB_NAME = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "derive-xyz"
#: Commands whose approved run changes what the Derive account holds. The Butler refreshes the
#: Platforms row itself 8 s after a chat command or a duty's note that runs this skill; what it
#: cannot see is what happens after the command returned: a card's run once the owner approves it,
#: a deposit crediting, a resting order filling, an option settling. Only those are refreshed here.
BALANCE_OPS = ("open", "buy", "close", "cancel", "withdraw")


def _platforms_here():
    """Only a Butler has a Platforms tab: elsewhere (a developer's shell, the tests) nothing is kept."""
    return bool(shutil.which("bevo-platforms"))


#: Derive lists a fill's cash at once but its position seconds later (live 2026-12-07: a sync 4 s
#: after a fill showed the cash spent and no option), so a refresh after an action waits.
SETTLE_SEC = 15
MONEY_OPS = ("deposit", "withdraw")


def refresh_platforms(wallet, delay=0):
    """Re-read this venue for `wallet` into the owner's Platforms tab, in the background, `delay`
    seconds from now, instead of at the hourly sync. Best effort: an image without the narrowed
    sync, or a skill not installed from the hub or a link, refreshes nothing, and the hourly sync
    still covers it."""
    if not _platforms_here():
        return
    argv = ["bevo-platforms", "sync", "--venue", HUB_NAME, "--wallet", checksummed(wallet)]
    if delay:
        argv = [sys.executable, "-c", "import os, sys, time; time.sleep(float(sys.argv[1])); os.execvp(sys.argv[2], "
                "sys.argv[2:])", str(delay)] + argv
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def holdings_mark(account):
    """What a sync would show differently, from an account view: the USDC to the cent, each
    position's size and each resting order's fill. Mark prices are left out: they move every read."""
    if not isinstance(account, dict) or not account.get("exists"):
        return "none"
    subs = account.get("accounts") or [account]
    return json.dumps({
        "usdc": [round(float(a.get("usdc") or 0), 2) for a in sorted(subs, key=lambda a: a.get("subaccountId") or 0)],
        "positions": sorted("%s:%s" % (p.get("instrument"), p.get("size")) for p in account.get("positions") or []),
        "orders": sorted("%s:%s" % (o.get("orderId"), o.get("filledSize")) for o in account.get("openOrders") or []),
    }, sort_keys=True)


def note_expiries(wallet, account):
    """An account read: each held option's settlement is refreshed once, 30 minutes after its expiry,
    whoever opened it (the Butler sees no expiry)."""
    held = [p.get("expirySec") for p in (account or {}).get("positions") or [] if p.get("expirySec")]
    if held:
        watch_balance(wallet, expiries=held)


#: How long the balance watcher follows a deposit (the card may wait 25 minutes, then the bridge)
#: and, at most, a resting order (which can rest until its option expires).
DEPOSIT_WATCH_SEC = 2 * 3600
ORDER_WATCH_MAX_SEC = 3 * 86400
#: Derive settles an option to cash at its expiry: the row is refreshed once this long after it.
SETTLE_AFTER_SEC = 30 * 60
#: (seconds since the watcher started, seconds between reads): Derive's private reads share a rate
#: limit with the commands the owner runs.
BALANCE_PACE = ((600, 20), (3600, 60), (None, 300))
#: Unreadable reads in a row before the watcher stops; the hourly sync still covers it.
BALANCE_FAILS = 10


def _watch_path(wallet):
    return os.path.join(STATE_DIR, "balance-watch-%s.json" % wallet.lower())


def _read_watch(wallet):
    try:
        with open(_watch_path(wallet)) as fh:
            plan = json.load(fh)
        return plan if isinstance(plan, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_watch(wallet, plan):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (_watch_path(wallet), os.getpid())
    with open(tmp, "w") as fh:
        json.dump(plan, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _watch_path(wallet))


def watch_balance(wallet, deposit=False, order=None, until=None, usdc=None, deposit_key=None, expiries=()):
    """Follow a change Derive makes after the command has returned (a deposit crediting, a resting
    order filling) in one background run per wallet, which refreshes the row each time the holdings
    change. Best effort, like every refresh: it never fails the command."""
    if not _platforms_here():
        return
    try:
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            now = time.time()
            if deposit:
                plan["deposit_until"] = max(plan.get("deposit_until") or 0, now + DEPOSIT_WATCH_SEC)
                if usdc is not None and "deposit_from" not in plan:
                    plan["deposit_from"] = round(float(usdc), 2)
                if deposit_key:
                    plan["deposit_key"] = deposit_key
            if order:
                orders = dict(plan.get("orders") or {})
                orders[str(order)] = min(until or now + ORDER_WATCH_MAX_SEC, now + ORDER_WATCH_MAX_SEC)
                plan["orders"] = orders
            due = sorted({int(e) + SETTLE_AFTER_SEC for e in expiries if int(e) + SETTLE_AFTER_SEC > now}
                         | set(plan.get("at") or []))
            if due:
                plan["at"] = due
            if not (plan.get("deposit_until") or plan.get("orders") or plan.get("at")):
                return
            if plan.get("pid") and _alive(plan["pid"]):
                _write_watch(wallet, plan)
                return
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "derive.py")
            child = subprocess.Popen([sys.executable, script, "watch-balance", "--wallet", checksummed(wallet)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, close_fds=True)
            plan["pid"] = child.pid
            _write_watch(wallet, plan)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def _deposit_unsent(key):
    """Whether the deposit's card was turned down, lapsed or failed: nothing is on its way."""
    try:
        read = read_request(key, "trade")
    except Unreadable:
        return False
    return read.get("approvalStatus") in ("rejected", "expired", "failed") or read.get("state") in ("failed",)


def balance_watch_loop(wallet, read, now=time.time, sleep=time.sleep):
    """The background run `watch_balance` starts: read the account (`read()`, the account view) until
    nothing is left to follow, refreshing the row whenever the holdings change. A deposit is followed
    until the USDC rises; each resting order until it is no longer open."""
    started, fails, first_usdc, last = now(), 0, None, None
    while True:
        following = _read_watch(wallet)
        view = None
        if following.get("deposit_until") or following.get("orders"):
            try:
                view = read()
                fails = 0
            except Exception:  # noqa: BLE001 - one unreadable read is retried
                fails += 1
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            t = now()
            if view is not None:
                mark = holdings_mark(view)
                usdc = round(float(view.get("usdc") or 0), 2)
                changed = last is not None and mark != last
                last = mark
                first_usdc = usdc if first_usdc is None else first_usdc
                if plan.get("deposit_until") and usdc > plan.get("deposit_from", first_usdc):
                    # Credited, even before this run's first read: the read that sees it refreshes.
                    changed = True
                    for k in ("deposit_until", "deposit_from", "deposit_key"):
                        plan.pop(k, None)
                if changed:
                    refresh_platforms(wallet)
                open_ids = {str(o.get("orderId")) for o in view.get("openOrders") or []}
                plan["orders"] = {k: v for k, v in (plan.get("orders") or {}).items() if k in open_ids and v > t}
            if plan.get("deposit_until") and plan.get("deposit_key") and _deposit_unsent(plan["deposit_key"]):
                plan["deposit_until"] = 0
            if (plan.get("deposit_until") or 0) <= t:
                for k in ("deposit_until", "deposit_from", "deposit_key"):
                    plan.pop(k, None)
            if any(a <= t for a in plan.get("at") or []):
                plan["at"] = [a for a in plan["at"] if a > t]
                refresh_platforms(wallet)
            done = not plan.get("deposit_until") and not plan.get("orders") and not plan.get("at")
            if done or fails >= BALANCE_FAILS:
                try:
                    os.remove(_watch_path(wallet))
                except OSError:
                    pass
                return
            _write_watch(wallet, plan)
        age = now() - started
        pace = next(pace for until, pace in BALANCE_PACE if until is None or age < until)
        if not plan.get("deposit_until") and not plan.get("orders"):
            # Only settlements left: sleep to the next one, waking each minute to pick up a deposit
            # or an order a later command added (no read happens on those wakes).
            pace = max(1, min(60, min(plan["at"]) - now()))
        sleep(pace)


def _after(args, code, out):
    """The background run's approved action is final (or may have acted): refresh the row, which no
    chat command will. Never on a replay or while a card waits."""
    out = out or {}
    if getattr(args, "op", None) not in BALANCE_OPS or code not in (0, 3) or getattr(args, "dry_run", False):
        return
    if out.get("waiting_for") or out.get("already_done") or out.get("preview") or (code == 0 and not out):
        return
    try:
        refresh_platforms(wallet_of_owner(), 0 if args.op in MONEY_OPS else SETTLE_SEC)
    except (Refused, Unreadable, OSError, ValueError):
        pass


def await_card(run, args, anomaly, key):
    """The background run: the same command, again and again at `WATCH_PACE` while it waits on the owner,
    then once it has done (or refused) what they approved, a note saying so. An unsigned card ends quietly."""
    start, fails = time.time(), 0
    while True:
        with key_lock(key):
            code, out, why, unsigned = _attempt(run, args, anomaly)
        age = time.time() - start
        waiting = code == 0 and (out or {}).get("waiting_for")
        if (waiting or code == 1) and age < WATCH_MAX_SEC and fails < WATCH_FAILS:
            fails = fails + 1 if code == 1 else 0
            time.sleep(next(pace for until, pace in WATCH_PACE if until is None or age < until))
            continue
        break
    print(json.dumps({"code": code, "out": out, "why": why}))
    _drop_owed(key)
    _after(args, code, out)
    if waiting or unsigned or (out or {}).get("already_done"):
        return code
    if code == 0:
        notify(outcome_line(out))
    elif code == 3:
        notify(say("n_maybe"))
    elif code == 2:
        notify(say("n_nothing", why=why.split(": ", 1)[-1]))
    else:
        notify(say("n_unfinished", why=why.split(": ", 1)[-1]))
    return code


ERROR_CODES = {1: "unreadable", 2: "refused", 3: "may_have_acted"}


def envelope(code, out, why):
    """What stdout carries, in the shape a duty's `bevo.run` reads: `ok` on every answer, and a
    refusal as `{ok: false, error}` too, not only on stderr."""
    if code == 0:
        return {"ok": True, **(out or {})}
    reason = (why or "").split(": ", 1)[-1]
    out = dict(out or {})
    named = out.pop("_error_code", None)
    return {**out, "ok": False, "error": {"code": named or ERROR_CODES.get(code, "unexpected"), "message": reason}}


def serve(run, args, anomaly, one_line=False):
    """A command's main: JSON on stdout, the reason on stderr, and its exit code (0 done or waiting,
    1 a read failed, 2 refused, 3 may have acted). A card filed for the owner is finished by `watch`.
    `one_line`: the answer on a single line, for a caller that reads stdout's last line."""
    key = getattr(args, "idempotency_key", None)
    if key and os.environ.get(WATCH_ENV):
        return await_card(run, args, anomaly, key)
    with key_lock(key):
        code, out, why, _ = _attempt(run, args, anomaly)
    if code == 0 and key and out.get("waiting_for"):
        out = watch(out, key)
    print(json.dumps(envelope(code, out, why), indent=None if one_line else 2))
    if why:
        print(why, file=sys.stderr)
    if IN_DUTY or getattr(args, "op", None) in MONEY_OPS:
        _after(args, code, out)
    return code
