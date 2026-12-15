#!/usr/bin/env python3
"""What one wallet holds in its Derive options account, as Butler's `portfolio/v1`. Read-only:
it never signs with the wallet and never writes the vault.

    portfolio.py [--walletid <id>] --address 0x...

Derive says keylessly whether a wallet has an account (`not_used` when it has none). It shows
the account itself only to a key the wallet registered, so the read goes under the trading key
derive.py keeps in the vault for that wallet; an account with no key there is `NO_CREDENTIAL`.

A done report also carries `notices`, the events the owner should hear of (an option settling
within a day, one that settled; each with `placedFrom` when the skill recorded where it was placed
from), and `awakeUntil`, seven hours past the latest expiry held.

With `BEVO_NOTICE_PREVIEW=1` in the environment (a staging chat sync only) the notices are a
preview: a heads-up for every unexpired option held, and every key prefixed `preview:`.
"""
import datetime
import json
import os
import re
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account  # noqa: E402
import derive  # noqa: E402
import market  # noqa: E402
import rail  # noqa: E402
import transit  # noqa: E402

LIMIT = 50
BOUND = 1e15
MAX_NOTICES = 10
HEADS_UP_SECONDS = 24 * 3600
SETTLED_SPAN_SECONDS = 72 * 3600
AWAKE_SLACK_SECONDS = 7 * 3600
RATE_BUDGET_SECONDS = 20
READ_BUDGET_SECONDS = 40
SEPARATOR = " · "
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
FIGURE = re.compile(r"[0-9$\u20ac\u00a3\u00a5%]")



WORDS = {
    "en": {
        "heads_up_bought_itm": "{option}: {asset} is at ${spot}, so it is in the money: if it ends here it pays about ${pays} · It cost ${cost} · It settles in {when_en}.",
        "heads_up_bought_otm": "{option}: {asset} is at ${spot}, so it is out of the money: it pays nothing unless {asset} ends past ${strike} · It settles in {when_en}.",
        "heads_up_put_above": "{option}: {asset} is at ${spot}, above your ${strike}: if it ends there you keep the whole premium and your collateral is free again · It settles in {when_en}.",
        "heads_up_put_under": "{option}: {asset} is at ${spot}, under your ${strike}: if it ends there you pay the difference, about ${owe}, out of your collateral · It settles in {when_en}.",
        "heads_up_call_under": "{option}: {asset} is at ${spot}, under your ${strike}: if it ends there you keep the premium and your {asset} · It settles in {when_en}.",
        "heads_up_call_above": "{option}: {asset} is at ${spot}, above your ${strike}: if it ends there your {asset} is sold at ${strike} · It settles in {when_en}.",
        "settled_bought_paid": "{option}: {asset} settled at ${settled}, past your ${strike}: it paid ${paid} into your Derive account · Against the ${cost} it cost: {net}.",
        "settled_bought_worthless": "{option}: {asset} settled at ${settled}, short of your ${strike}: it expired worthless · You paid ${cost} for it.",
        "settled_put_kept": "{option}: {asset} settled at ${settled}, above your ${strike}. Your ${collateral} of collateral is free cash in your Derive account again · You keep the ${cost} premium.",
        "settled_put_assigned": "{option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the premium: {net} · Derive settles in cash, so you hold the loss in cash, not the {asset}; the rest of your collateral is free cash in your Derive account.",
        "settled_call_kept": "{option}: {asset} settled at ${settled}, under your ${strike}. You keep your {asset}; its collateral is free again in your Derive account · You keep the ${cost} premium.",
        "settled_call_sold": "{option}: {asset} settled at ${settled}, above your ${strike}. Your {size} {asset} was sold at ${strike}, giving up ${upside} of further upside · You keep the ${cost} premium.",
    },
    "ko": {
        "heads_up_bought_itm": "{option}: {asset} 가격 ${spot}, 내가격이에요. 이대로 끝나면 약 ${pays}를 받아요 · 매수 비용 ${cost} · 약 {hours}시간 뒤 결제돼요.",
        "heads_up_bought_otm": "{option}: {asset} 가격 ${spot}, 외가격이에요. 만기 가격이 행사가 ${strike}를 지나야만 지급돼요 · 약 {hours}시간 뒤 결제돼요.",
        "heads_up_put_above": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 프리미엄을 전부 갖고 담보도 다시 풀려요 · 약 {hours}시간 뒤 결제돼요.",
        "heads_up_put_under": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. 이대로 끝나면 차액 약 ${owe}를 담보에서 내게 돼요 · 약 {hours}시간 뒤 결제돼요.",
        "heads_up_call_under": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. 이대로 끝나면 프리미엄과 보유한 {asset} 물량을 모두 그대로 가져가요 · 약 {hours}시간 뒤 결제돼요.",
        "heads_up_call_above": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 보유한 {asset} 물량이 ${strike}에 팔려요 · 약 {hours}시간 뒤 결제돼요.",
        "settled_bought_paid": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}를 지났어요. Derive 계정으로 ${paid}가 지급됐어요 · 매수 비용 ${cost} 대비: {net}.",
        "settled_bought_worthless": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}에 못 미쳐 가치 없이 만기됐어요 · 매수 비용은 ${cost}였어요.",
        "settled_put_kept": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 높아요. 담보 ${collateral}가 다시 Derive 계정의 자유 현금이 됐어요 · 프리미엄 ${cost}는 그대로 가져가요.",
        "settled_put_assigned": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 반영 후: {net} · Derive는 현금으로 결제하므로 손실은 현금으로 남고 코인을 받지는 않아요. 나머지 담보는 Derive 계정의 자유 현금이에요.",
        "settled_call_kept": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. 보유한 {asset} 물량은 그대로이고 담보도 Derive 계정에서 다시 풀렸어요 · 프리미엄 ${cost}는 그대로 가져가요.",
        "settled_call_sold": "{option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 높아요. {size} {asset} 물량이 ${strike}에 팔려 추가 상승분 ${upside}를 포기했어요 · 프리미엄 ${cost}는 그대로 가져가요.",
    },
    "zh": {
        "heads_up_bought_itm": "{option}：{asset} 现价 ${spot}，处于价内：若在此结算，约可获得 ${pays} · 成本 ${cost} · 约 {hours} 小时后结算。",
        "heads_up_bought_otm": "{option}：{asset} 现价 ${spot}，处于价外：除非结算价越过行权价 ${strike}，否则不会有任何支付 · 约 {hours} 小时后结算。",
        "heads_up_put_above": "{option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此结算，你保留全部权利金，抵押品也会释放 · 约 {hours} 小时后结算。",
        "heads_up_put_under": "{option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}：若在此结算，你需从抵押品中支付差价，约 ${owe} · 约 {hours} 小时后结算。",
        "heads_up_call_under": "{option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}：若在此结算，你保留权利金和你的 {asset} · 约 {hours} 小时后结算。",
        "heads_up_call_above": "{option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此结算，你的 {asset} 将以 ${strike} 卖出 · 约 {hours} 小时后结算。",
        "settled_bought_paid": "{option}：{asset} 结算价 ${settled}，越过你的行权价 ${strike}：已向你的 Derive 账户支付 ${paid} · 相对成本 ${cost}：{net}。",
        "settled_bought_worthless": "{option}：{asset} 结算价 ${settled}，未达你的行权价 ${strike}：已作废到期 · 你为其支付了 ${cost}。",
        "settled_put_kept": "{option}：{asset} 结算价 ${settled}，高于你的行权价 ${strike}。你的 ${collateral} 抵押品已重新成为 Derive 账户中的可用现金 · 你保留 ${cost} 权利金。",
        "settled_put_assigned": "{option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入权利金后：{net} · Derive 以现金结算，所以亏损以现金体现，而不是 {asset}；其余抵押品是你 Derive 账户中的可用现金。",
        "settled_call_kept": "{option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你保留你的 {asset}，其抵押品已在 Derive 账户中释放 · 你保留 ${cost} 权利金。",
        "settled_call_sold": "{option}：{asset} 结算价 ${settled}，高于你的行权价 ${strike}。你的 {size} {asset} 以 ${strike} 卖出，放弃了 ${upside} 的进一步上涨 · 你保留 ${cost} 权利金。",
    }
}


PUSH = {
    "expiring": {"en": "Your {asset} option on Derive settles within a day",
                 "ko": "Derive의 {asset} 옵션이 하루 안에 결제돼요",
                 "zh": "你在 Derive 的 {asset} 期权将在一天内结算"},
    "settled": {"en": "Your {asset} option on Derive has settled",
                "ko": "Derive의 {asset} 옵션이 결제됐어요",
                "zh": "你在 Derive 的 {asset} 期权已结算"},
    "unsettled": {"en": "Your {asset} option on Derive has no settlement price yet",
                  "ko": "Derive의 {asset} 옵션 결제가가 아직 없어요",
                  "zh": "你在 Derive 的 {asset} 期权尚无结算价"},
    "order_filled": {"en": "Your {asset} option order on Derive filled",
                     "ko": "Derive의 {asset} 옵션 주문이 체결됐어요",
                     "zh": "你在 Derive 的 {asset} 期权订单已成交"},
    "order_partial": {"en": "Your {asset} option order on Derive partly filled",
                      "ko": "Derive의 {asset} 옵션 주문이 일부 체결됐어요",
                      "zh": "你在 Derive 的 {asset} 期权订单部分成交"},
    "order_cancelled": {"en": "Your {asset} option order on Derive was cancelled",
                        "ko": "Derive의 {asset} 옵션 주문이 취소됐어요",
                        "zh": "你在 Derive 的 {asset} 期权订单已取消"},
    "order_expired": {"en": "Your {asset} option order on Derive expired",
                      "ko": "Derive의 {asset} 옵션 주문이 만료됐어요",
                      "zh": "你在 Derive 的 {asset} 期权订单已过期"},
}


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_only():
    """Nothing here may write: not even the key files options-trading left are deleted."""
    rail.LEGACY_CRED_DIR = os.path.join(os.sep, "nonexistent", "derive-xyz")
    rail.save_cred = lambda wallet, cred: (_ for _ in ()).throw(rail.Refused("this read writes nothing"))
    # The wallet's USDC on Ethereum is not held at Derive; the sync reads only the venue.
    account.ethereum_usdc = lambda wallet: {"usdc": None}


def _num(value, low=-BOUND):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= BOUND and n == n else None


def _iso(ms):
    try:
        secs = float(ms) / 1000
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _money(n):
    return "$" + account.usd2(n) if n is not None else None


def posted_of(sub):
    """What each sold put in a subaccount has posted, from Derive's own figures: where its USDC (less what
    resting orders hold back) is short of every put's strike x size, that USDC shared by strike x size;
    nothing where it covers them all or is unread."""
    puts = [p for p in sub.get("positions") or [] if p.get("type") == "P" and p["size"] < 0]
    full = sum(float(p["strike"]) * -p["size"] for p in puts)
    usdc = sub.get("usdc")
    if not puts or usdc is None:
        return {}
    cash = max(float(usdc) - float(sub.get("reservedForOrdersUsd") or 0), 0.0)
    if cash + 1e-6 >= full:
        return {}
    return {p["instrument"]: int(cash * float(p["strike"]) * -p["size"] / full * 100) / 100 for p in puts}


def _line(key, label, kind, value, show="card", unit=None):
    line = {"key": key, "label": label, "kind": kind, "value": value, "show": show}
    if unit:
        line["unit"] = unit
    return line


def _cents(value):
    return None if value is None else round(max(float(value), 0.0), 2)


def summary_of(view):
    usdc, worth = view.get("usdc"), view.get("worthUsd")
    initial, maintenance = view.get("initialMarginLeftUsd"), view.get("maintenanceMarginLeftUsd")
    need = None if worth is None or maintenance is None else worth - maintenance
    usage = None
    if need is not None and worth > 0:
        usage = round(min(max(need / worth * 100, 0.0), 100.0), 1)
    spend = None if usdc is None or need is None else max(float(usdc) - need, 0.0)
    return [_line("cash", "Cash", "usd", None if usdc is None else round(float(usdc), 2)),
            _line("maintenance_margin", "Maintenance margin", "usd", _cents(need)),
            _line("margin_used", "Margin used", "pct", usage),
            _line("available", "Available", "usd", _cents(spend))]


def _lines(p, sold):
    expires = _line("expires", "Expires", "time", datetime.datetime.fromtimestamp(
        p["expirySec"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    if sold:
        return [_line("buyback_now", "Buy back now", "usd", _cents(p["valueUsd"])),
                _line("premium_received", "Premium received", "usd", _cents(p["costUsd"])), expires]
    return [_line("paid", "Paid", "usd", _cents(p["costUsd"])), expires]


def _position(p, sub_id, posted=None):
    held = p["size"]
    units = abs(held)
    unit = str(p["underlying"])
    kind = "call" if p["type"] == "C" else "put"
    sold = held < 0
    per = lambda price: None if price is None else "%s/%s × %s" % (_money(price), unit, account.js_str(units))
    expiry = time.strftime("%d %b %Y %H:%M UTC", time.gmtime(p["expirySec"])).lstrip("0")
    details = [("Expires", expiry)]
    if sold:
        details.append(("Premium received", _with(_money(p["costUsd"]), per(p["entryPricePerUnitUsd"]))))
        details.append(("Buy back now", _with(_money(p["valueUsd"]), per(p["markPerUnitUsd"]))))
    else:
        details.append(("Paid", _with(_money(p["costUsd"]), per(p["entryPricePerUnitUsd"]))))
        details.append(("Worth now", _with(_money(p["valueUsd"]), per(p["markPerUnitUsd"]))))
    market = "%s %s %s" % (unit, account.dollars(p["strike"]), kind)
    return {"id": ("%s:%s" % (sub_id, p["instrument"]))[:120], "market": market[:120], "outcome": None,
            "side": "sold" if sold else "bought", "size": units, "unit": unit[:20],
            "entryPrice": None, "markPrice": None,
            "valueUsd": None if p["valueUsd"] is None else (p["valueUsd"] if held > 0 else -p["valueUsd"]),
            "pnlUsd": _num(p["pnlUsd"]), "lines": _lines(p, sold),
            "details": [{"label": k, "value": str(v)[:120]} for k, v in details if v not in (None, "")]}


def _with(total, each):
    if total is None:
        return None
    return total if each is None else "%s (%s)" % (total, each)


def _order(o):
    left = max(0.0, o["size"] - o["filledSize"])
    held, calls = account.resting_reserve([o], account.derive_parts)
    return {"id": str(o["orderId"])[:120], "market": str(o["instrument"])[:120], "outcome": None,
            "side": o["side"], "type": "limit", "price": _num(o["limitPricePerUnitUsd"], 0), "size": left,
            "unit": str((account.derive_parts(o["instrument"]) or {}).get("underlying") or "units")[:20],
            "filled": _num(o["filledSize"], 0), "reservedUsd": round(held, 2) if held > 0 and not calls else None,
            "placedAt": None}


def to_portfolio(wallet, view, as_of=None):
    """The account as `portfolio/v1`. `valueUsd` is Derive's own worth of every subaccount: its
    collateral plus its positions at mark, a sold option counted against it."""
    subs = view.get("accounts") or []
    positions = [_position(p, a["subaccountId"], posted_of(a).get(p["instrument"])) for a in subs
                 for p in a["positions"]]
    orders = [_order(o) for o in view.get("openOrders") or []]
    worth = view.get("worthUsd")
    if worth is None:
        worth = (view.get("usdc") or 0) + sum(p["valueUsd"] or 0 for p in positions)
    out = {"wallet": wallet, "asOf": as_of or _iso(time.time() * 1000), "currency": "USD",
           "valueUsd": max(round(float(worth), 2), 0.0), "availableUsd": None,
           "positions": positions[:LIMIT], "orders": orders[:LIMIT]}
    if view.get("exists", bool(subs)):
        out["summary"] = summary_of(view)
    return out


def shown(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return format(int(value), ",")
    return format(round(value, 2), ",")


def fill(template, values):
    parts = []
    for part in template.split(SEPARATOR):
        if any(values.get(name) in (None, "") for name in PLACEHOLDER.findall(part)):
            continue
        text = PLACEHOLDER.sub(lambda m: shown(values[m.group(1)]), part).strip()
        if text:
            parts.append(text)
    return SEPARATOR.join(parts)


def money(number):
    return format(round(float(number), 2), ",.2f")


def amount(number):
    n = float(number)
    return format(round(n, 2 if n < 100 else 0), ",.2f" if n < 100 else ",.0f")


def signed(number):
    return ("+$" if number >= 0 else "-$") + money(abs(number))


def fmt(number):
    return ("%.8f" % float(number)).rstrip("0").rstrip(".")


def intrinsic(rec, at):
    worth = at - rec["strike"] if rec["kind"] == "C" else rec["strike"] - at
    return max(0.0, worth) * abs(rec["size"])


def values_of(rec):
    return {"option": rec["instrument"], "asset": rec["underlying"], "strike": amount(rec["strike"]),
            "cost": money(rec["usd"]) if rec["usd"] is not None else None}


def record(instrument, size, cost):
    parts = account.derive_parts(instrument)
    if not parts or not size:
        return None
    return {"instrument": instrument, "size": size, "usd": None if cost is None else abs(cost),
            "strike": float(parts["strike"]), "kind": parts["type"], "expiry": parts["expirySec"],
            "underlying": parts["underlying"]}


def heads_up_of(rec, spot, now):
    strike, call = rec["strike"], rec["kind"] == "C"
    v = values_of(rec)
    left = max(0, rec["expiry"] - now) / 3600.0
    hours = max(1, round(left))
    v.update(spot=amount(spot), hours=hours,
             when_en="under an hour" if left < 1 else "about 1 hour" if hours == 1 else "about %d hours" % hours)
    if rec["size"] > 0:
        worth = intrinsic(rec, spot)
        if worth > 0:
            return "heads_up_bought_itm", {**v, "pays": money(worth)}
        return "heads_up_bought_otm", v
    if not call:
        if spot >= strike:
            return "heads_up_put_above", v
        return "heads_up_put_under", {**v, "owe": money(intrinsic(rec, spot))}
    return ("heads_up_call_under" if spot <= strike else "heads_up_call_above"), v


def outcome_of(rec, settled, pnl, cash=None):
    size, call, strike = abs(rec["size"]), rec["kind"] == "C", rec["strike"]
    owed = intrinsic(rec, settled)
    bought = rec["size"] > 0
    if pnl is not None:
        cost = owed - pnl if bought else pnl + owed
        rec = {**rec, "usd": max(cost, 0.0) if cost > -0.005 else None}
    v = values_of(rec)
    v.update(settled=amount(settled), net=signed(pnl) if pnl is not None else None)
    if bought:
        if owed > 0:
            return "settled_bought_paid", {**v, "paid": money(owed)}
        return "settled_bought_worthless", v
    if not call and settled >= strike:
        freed = strike * size if cash is None else min(strike * size, max(cash, 0.0))
        return "settled_put_kept", {**v, "collateral": money(freed)}
    if not call:
        return "settled_put_assigned", {**v, "size": fmt(size), "owe": money(owed)}
    if settled <= strike:
        return "settled_call_kept", v
    return "settled_call_sold", {**v, "size": fmt(size), "upside": money((settled - strike) * size)}


def notice(key, subject, kind, name, values, expires, placed=None):
    text = {lang: fill(WORDS[lang][name], values) for lang in WORDS}
    push = {lang: fill(line, values) for lang, line in PUSH[kind].items()}
    if not all(text.values()):
        return None
    if not all(push.values()) or any(FIGURE.search(line) for line in push.values()):
        push = None
    out = {"key": key[:80], "subject": subject[:120], "text": text, "push": push, "expiresAt": _iso(expires * 1000)}
    source = placed(subject) if placed else None
    if source:
        out["placedFrom"] = source
    return out


def held_of(view):
    held = []
    for a in view.get("accounts") or []:
        for p in a.get("positions") or []:
            rec = record(str(p.get("instrument") or ""), p.get("size"), p.get("costUsd"))
            if rec:
                held.append((a["subaccountId"], rec))
    return held


def cash_of(view, sub):
    """The USDC the subaccount holds now, or None when unread: a part-collateral put frees only that."""
    for a in view.get("accounts") or []:
        if a.get("subaccountId") == sub:
            return a.get("usdc")
    return None


def notices_of(view, settlements, spots, now, preview=False, placed=None):
    """(notices, awakeUntil) for what the account held and settled. `settlements` is None when
    Derive's history could not be read (only the settled notices are then dropped); `spots` maps an
    option to its underlying's index; `placed` maps an option to where it was placed from, or None.
    `preview` widens the heads-up to any unexpired option and prefixes every key with `preview:`."""
    out, held = {}, held_of(view)
    prefix = "preview:" if preview else ""
    ahead = None if preview else HEADS_UP_SECONDS
    for sub, rec in held:
        left = rec["expiry"] - now
        name = rec["instrument"]
        if 0 < left and (ahead is None or left <= ahead) and spots.get(name):
            kind, values = heads_up_of(rec, spots[name], now)
            n = notice("%sexpiring:%s:%s" % (prefix, sub, name), name, "expiring", kind, values, rec["expiry"], placed)
            if n:
                out[n["key"]] = n
    for row in settlements or []:
        rec = record(row["instrument"], row["size"], None)
        age = now - row["expirySec"]
        if not rec or not row.get("price") or not 0 <= age <= SETTLED_SPAN_SECONDS:
            continue
        kind, values = outcome_of(rec, row["price"], row.get("pnl"), cash_of(view, row["subaccountId"]))
        n = notice("%ssettled:%s:%s" % (prefix, row["subaccountId"], row["instrument"]), row["instrument"], "settled", kind,
                   values, row["expirySec"] + SETTLED_SPAN_SECONDS, placed)
        if n:
            out[n["key"]] = n
    notices = sorted(out.values(), key=lambda n: n["expiresAt"])[:MAX_NOTICES]
    latest = max((rec["expiry"] + AWAKE_SLACK_SECONDS for _, rec in held), default=None)
    return notices, None if latest is None else _iso(latest * 1000)


def venue_inputs(address, view, now, preview=False):
    spots = {}
    held = sorted((rec for _, rec in held_of(view)), key=lambda rec: rec["expiry"])
    if preview:
        reach = [rec for rec in held if rec["expiry"] > now][:MAX_NOTICES]
    else:
        reach = [rec for rec in held if 0 < rec["expiry"] - now <= HEADS_UP_SECONDS]
    for rec in reach:
        try:
            spots[rec["instrument"]] = float(market.ticker(rec["instrument"])["index"])
        except (rail.Unreadable, market.Unknown, KeyError, TypeError, ValueError):
            continue
    try:
        settlements = account.derive_settlements(address, now - SETTLED_SPAN_SECONDS)
    except (derive.DeriveError, rail.Unreadable, rail.Refused, OSError, KeyError, TypeError, ValueError):
        settlements = None
    return settlements, spots


def _login(address):
    try:
        cred = account.derive_read_cred(address)
        return None if cred is account.NEEDS_SETUP else rail.login_headers(cred)
    except (rail.Refused, rail.Unreadable):
        return None


def known_account(address):
    """True when this butler holds a trading key or a withdrawal record for the wallet: it has a Derive
    account whether or not Derive can be read now."""
    try:
        cred = rail.load_cred(address)
        if cred.get("session_key") or cred.get("keys") or cred.get("pending"):
            return True
        return bool(transit._read()["records"].get(address.lower())) or transit.deposit_recent(address)
    except Exception:  # noqa: BLE001 - the flag only ever adds a fact
        return False


def read(address):
    with derive.rate_budget(RATE_BUDGET_SECONDS):
        return _read(address)


def _without_account(address, started):
    """`not_used`, unless a withdrawal of this wallet is still on its way or a deposit was sent in the last
    two hours: then it is the close-out of an empty account, so that money keeps the wallet from being deleted."""
    if not transit._read()["records"].get(address.lower()) and not transit.deposit_recent(address):
        return {"ok": True, "status": "not_used"}
    import venue
    empty = {"exists": False, "accounts": [], "positions": [], "openOrders": []}
    out = {"ok": True, "status": "done", "data": to_portfolio(address, empty), "notices": [], "awakeUntil": None}
    try:
        out["closeOut"] = venue.close_out(address, empty, deadline=started + READ_BUDGET_SECONDS)
    except (rail.Unreadable, rail.Refused):
        pass
    return out


def _read(address):
    started = time.time()
    read_only()
    try:
        ids = account.derive_subaccount_ids(address, _login(address))
        if not ids:
            return _without_account(address, started)
        import venue
        moving = venue.moving_now(address, True, deadline=started + READ_BUDGET_SECONDS)
        body = account.read_derive(address, ids, universes=False)
        checked_at = time.time()
    except derive.DeriveError as exc:
        text = str(exc)
        if derive.throttled(exc):
            raise Failure("RATE_LIMITED", "Derive is rate limiting this butler; the next sync reads it again")
        if re.search(r"auth|signature|session key|unauthori", text, re.I):
            raise Failure("CREDENTIAL_INVALID", "Derive refused this butler's trading key for the wallet; "
                                                "`derive.py setup` registers a new one")
        raise Failure("VENUE_DOWN", text[:200])
    except rail.Refused as exc:
        raise Failure("NO_CREDENTIAL", str(exc)[:200])
    except rail.Unreadable as exc:
        raise Failure("VENUE_DOWN", str(exc)[:200])
    if body.get("action") == "setup":
        raise Failure("NO_CREDENTIAL", "Derive holds an account for this wallet, but this butler has no trading "
                                       "key for it; `derive.py setup` registers one")
    view = body.get("account") or {}
    if not view.get("exists"):
        return _without_account(address, started)
    now = time.time()
    preview = os.environ.get("BEVO_NOTICE_PREVIEW") == "1"
    settlements, spots = venue_inputs(address, view, now, preview)
    notices, awake = notices_of(view, settlements, spots, now, preview,
                                lambda subject: rail.placed_from_of(address, subject))
    out = {"ok": True, "status": "done", "data": to_portfolio(address, view), "notices": notices,
           "awakeUntil": awake, "checkedAt": venue._iso(checked_at)}
    try:
        out["closeOut"] = venue.close_out(address, view, deadline=started + READ_BUDGET_SECONDS, moving=moving)
    except (rail.Unreadable, rail.Refused):
        pass
    return out


def _args(argv):
    address, i = None, 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("UNEXPECTED", ("unknown argument %s" % arg)[:200])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("UNEXPECTED", "--address is the wallet's 0x address")
    return rail.checksummed(address)


def main(argv):
    address = None
    try:
        address = _args(argv)
        out = read(address)
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
        if address and known_account(address):
            out["knownAccount"] = True
    except Exception as e:  # noqa: BLE001 - the sync takes one envelope, whatever happened
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": ("%s: %s" % (type(e).__name__, e))[:200]}}
        if address and known_account(address):
            out["knownAccount"] = True
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
