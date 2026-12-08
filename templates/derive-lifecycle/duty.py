"""Watch every Derive option the owner holds, in every wallet, to its outcome.

One duty per owner, with nothing to set. It reads what the accounts hold, so it needs no
filing per trade: an option bought or sold from the chat, a resting order once it fills,
and a position a duty opened from a wallet of its own are all watched the same way. Two
moments matter and the owner should never have to ask about either:

    the day before   where the asset is, and which way the option is leaning
    settlement       what it paid or cost, or what they agreed to buy or sell

It only watches and reports: it runs no command that moves money, so it is filed as a duty
that moves no money and gets no pocket.

Where it looks, every run, with the derive-xyz skill's `derive.py account --full` (it never
files a card; an account Butler has no trading key for is unread, and changes nothing):

    the main wallet   its Derive account
    a Butler wallet   each Derive Platforms row (the skill's portfolio sync writes one per
                      wallet holding a Derive account) is one wallet's own account; it is
                      read with that wallet's address (`--wallet`, from `/wallets`)

What it remembers of a position is what the account said last: its size, and what it cost
or brought in (`costUsd`, fees included). A position gone before expiry on two reads in a
row was closed, and is dropped without a word: the close had its own notice. At expiry Derive
takes the position out of the account, so the outcome is told from what was last seen. An
account that cannot be read changes nothing.

Both prices are read straight from Derive with the skill's `derive.py`: the heads-up reads
Derive's own index for the option (`ticker`), the price it settles against, and the outcome
reads `settlement`. Derive settles in **cash**: an assigned put reduces USDC and hands over
no asset, and the duty says so.

A sold put filed as `derive-put-delivery` is that duty's to report: its name goes in EXCEPT,
and this duty leaves it alone.

Settings: HEADS_UP_HOURS, EXCEPT, DERIVE_SCRIPTS (optional).
"""

import bevo
import datetime
import json
import os
import re
import subprocess
import time

PARAMS = json.loads(os.environ.get("PARAMS", "{}"))


#: What this duty tells its owner, in each language it can speak, written and reviewed with the
#: skill. A value is never translated: the option's Derive name, prices, sizes and the owner's own
#: labels go in as they are.
WORDS = {
    "en": {
        "heads_up_bought_itm": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, so it is in the money: if it ends here it pays about ${pays} · It cost ${cost} · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: in the money, pays ~${pays}"
        },
        "heads_up_bought_otm": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, so it is out of the money: it pays nothing unless {asset} ends past ${strike} · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: out of the money"
        },
        "heads_up_put_above": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, above your ${strike}: if it ends there you keep the whole premium and your collateral is free again · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, above your strike"
        },
        "heads_up_put_under": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, under your ${strike}: if it ends there you pay the difference, about ${owe}, out of your collateral · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, under your strike"
        },
        "heads_up_call_under": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, under your ${strike}: if it ends there you keep the premium and your {asset} · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, under your strike"
        },
        "heads_up_call_above": {
            "text": "{wallet} · {option}: {asset} is at ${spot}, above your ${strike}: if it ends there your {asset} is sold at ${strike} · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, above your strike"
        },
        "settled_bought_paid": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, past your ${strike}: it paid ${paid} into your Derive account · Against the ${cost} it cost: {net}.",
            "push": "{option} settled: paid you ${paid} · {net} overall"
        },
        "settled_bought_worthless": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, short of your ${strike}: it expired worthless · You paid ${cost} for it.",
            "push": "{option} settled: expired worthless · {net} overall"
        },
        "settled_put_kept": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, above your ${strike}. Your ${collateral} of collateral is free cash in your Derive account again · You keep the ${cost} premium.",
            "push": "{option} settled: you kept the premium · ${cost}"
        },
        "settled_put_assigned": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the premium: {net} · Derive settles in cash, so you hold the loss in cash, not the {asset}; the rest of your collateral is free cash in your Derive account.",
            "push": "{option} settled: you pay ${owe} · {net} overall"
        },
        "settled_call_kept": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, under your ${strike}. You keep your {asset}; its collateral is free again in your Derive account · You keep the ${cost} premium.",
            "push": "{option} settled: you kept your {asset} and the premium"
        },
        "settled_call_sold": {
            "text": "{wallet} · {option}: {asset} settled at ${settled}, above your ${strike}. Your {size} {asset} was sold at ${strike}, giving up ${upside} of further upside · You keep the ${cost} premium.",
            "push": "{option} settled: your {asset} was sold at ${strike}"
        },
        "no_settlement": {
            "text": "{wallet} · {option}: it expired {hours} hours ago and Derive has not published a settlement price yet, so I will not guess. Nothing is lost and I am still watching.",
            "push": "{option}: no settlement price yet; still watching"
        }
    },
    "ko": {
        "heads_up_bought_itm": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 내가격이에요. 이대로 끝나면 약 ${pays}를 받아요 · 매수 비용 ${cost} · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: 내가격, 약 ${pays} 수령 예상"
        },
        "heads_up_bought_otm": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 외가격이에요. 만기 가격이 행사가 ${strike}를 지나야만 지급돼요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: 외가격"
        },
        "heads_up_put_above": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 프리미엄을 전부 갖고 담보도 다시 풀려요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 위"
        },
        "heads_up_put_under": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. 이대로 끝나면 차액 약 ${owe}를 담보에서 내게 돼요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 아래"
        },
        "heads_up_call_under": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. 이대로 끝나면 프리미엄과 보유한 {asset} 물량을 모두 그대로 가져가요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 아래"
        },
        "heads_up_call_above": {
            "text": "{wallet} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 보유한 {asset} 물량이 ${strike}에 팔려요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 위"
        },
        "settled_bought_paid": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}를 지났어요. Derive 계정으로 ${paid}가 지급됐어요 · 매수 비용 ${cost} 대비: {net}.",
            "push": "{option} 결제: ${paid} 지급 · 전체 {net}"
        },
        "settled_bought_worthless": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}에 못 미쳐 가치 없이 만기됐어요 · 매수 비용은 ${cost}였어요.",
            "push": "{option} 결제: 가치 없이 만기 · 전체 {net}"
        },
        "settled_put_kept": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 높아요. 담보 ${collateral}가 다시 Derive 계정의 자유 현금이 됐어요 · 프리미엄 ${cost}는 그대로 가져가요.",
            "push": "{option} 결제: 프리미엄 확보 · ${cost}"
        },
        "settled_put_assigned": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 반영 후: {net} · Derive는 현금으로 결제하므로 손실은 현금으로 남고 코인을 받지는 않아요. 나머지 담보는 Derive 계정의 자유 현금이에요.",
            "push": "{option} 결제: ${owe} 지불 · 전체 {net}"
        },
        "settled_call_kept": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. 보유한 {asset} 물량은 그대로이고 담보도 Derive 계정에서 다시 풀렸어요 · 프리미엄 ${cost}는 그대로 가져가요.",
            "push": "{option} 결제: 보유 {asset} 물량과 프리미엄 유지"
        },
        "settled_call_sold": {
            "text": "{wallet} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 높아요. {size} {asset} 물량이 ${strike}에 팔려 추가 상승분 ${upside}를 포기했어요 · 프리미엄 ${cost}는 그대로 가져가요.",
            "push": "{option} 결제: {asset} 물량이 ${strike}에 매도됨"
        },
        "no_settlement": {
            "text": "{wallet} · {option}: 만기 후 {hours}시간이 지났지만 Derive가 아직 결제가를 공개하지 않아 추측하지 않을게요. 잃은 것은 없고 계속 지켜보고 있어요.",
            "push": "{option}: 아직 결제가 없음, 계속 지켜보는 중"
        }
    },
    "zh": {
        "heads_up_bought_itm": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，处于价内：若在此结算，约可获得 ${pays} · 成本 ${cost} · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：价内，预计获得 ${pays}"
        },
        "heads_up_bought_otm": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，处于价外：除非结算价越过行权价 ${strike}，否则不会有任何支付 · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：价外"
        },
        "heads_up_put_above": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此结算，你保留全部权利金，抵押品也会释放 · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，高于行权价"
        },
        "heads_up_put_under": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}：若在此结算，你需从抵押品中支付差价，约 ${owe} · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，低于行权价"
        },
        "heads_up_call_under": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}：若在此结算，你保留权利金和你的 {asset} · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，低于行权价"
        },
        "heads_up_call_above": {
            "text": "{wallet} · {option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此结算，你的 {asset} 将以 ${strike} 卖出 · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，高于行权价"
        },
        "settled_bought_paid": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，越过你的行权价 ${strike}：已向你的 Derive 账户支付 ${paid} · 相对成本 ${cost}：{net}。",
            "push": "{option} 已结算：获付 ${paid} · 总计 {net}"
        },
        "settled_bought_worthless": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，未达你的行权价 ${strike}：已作废到期 · 你为其支付了 ${cost}。",
            "push": "{option} 已结算：作废到期 · 总计 {net}"
        },
        "settled_put_kept": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，高于你的行权价 ${strike}。你的 ${collateral} 抵押品已重新成为 Derive 账户中的可用现金 · 你保留 ${cost} 权利金。",
            "push": "{option} 已结算：保留权利金 · ${cost}"
        },
        "settled_put_assigned": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入权利金后：{net} · Derive 以现金结算，所以亏损以现金体现，而不是 {asset}；其余抵押品是你 Derive 账户中的可用现金。",
            "push": "{option} 已结算：你需支付 ${owe} · 总计 {net}"
        },
        "settled_call_kept": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你保留你的 {asset}，其抵押品已在 Derive 账户中释放 · 你保留 ${cost} 权利金。",
            "push": "{option} 已结算：保留你的 {asset} 和权利金"
        },
        "settled_call_sold": {
            "text": "{wallet} · {option}：{asset} 结算价 ${settled}，高于你的行权价 ${strike}。你的 {size} {asset} 以 ${strike} 卖出，放弃了 ${upside} 的进一步上涨 · 你保留 ${cost} 权利金。",
            "push": "{option} 已结算：你的 {asset} 以 ${strike} 卖出"
        },
        "no_settlement": {
            "text": "{wallet} · {option}：已到期 {hours} 小时，但 Derive 尚未公布结算价，所以我不会猜测。没有任何损失，我仍在关注。",
            "push": "{option}：尚无结算价，仍在关注"
        }
    }
}

SEPARATOR = " · "
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_language = None


def speaks():
    """The language this duty speaks for good: LANGUAGE as filed (the chat's), else the owner's
    app language, else English."""
    asked = str(PARAMS.get("LANGUAGE") or "").strip().lower()[:2]
    if asked in WORDS:
        return asked
    try:
        me = bevo.read("/me") or {}
        locale = str((me.get("user") or me).get("locale") or "").strip().lower()[:2]
    except Exception:  # noqa: BLE001 - not knowing the app's language is English, never a failed run
        locale = ""
    return locale if locale in WORDS else "en"


def shown(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return format(int(value), ",")
    return format(round(value, 2), ",")


def fill(template, values):
    """`{name}` filled from `values`. A " · " part naming a value that is unknown (None or "") is
    left out, not guessed: the way Butler fills a template."""
    parts = []
    for part in template.split(SEPARATOR):
        names = PLACEHOLDER.findall(part)
        if any(values.get(name) in (None, "") for name in names):
            continue
        text = PLACEHOLDER.sub(lambda m: shown(values[m.group(1)]), part).strip()
        if text:
            parts.append(text)
    return SEPARATOR.join(parts)


def worded(name, values):
    global _language
    if _language is None:
        _language = speaks()
    entry = WORDS[_language].get(name) or WORDS["en"][name]
    return fill(entry["text"], values), fill(entry.get("push") or "", values) or None


def tell(name, quiet=False, **values):
    """One note to the owner, in the duty's language, with the line its lock screen shows."""
    text, push = worded(name, values)
    return bevo.notify(text, quiet=quiet, push=push)


def tell_done(name, **values):
    """The note a finished duty ends with. Its push is Butler's own "done" line, in the duty's
    language, so these notes have none."""
    bevo.done(worded(name, values)[0])

HEADS_UP_SECONDS = float(PARAMS.get("HEADS_UP_HOURS") or 24) * 3600
EXCEPT = {str(name).strip().upper() for name in PARAMS.get("EXCEPT") or []}

#: The derive-xyz skill's scripts, given at filing: a duty's HOME is its run directory.
SKILL = str(PARAMS.get("DERIVE_SCRIPTS") or "")
DERIVE_HOST = "derive.xyz"
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")

#: Settlement is published shortly after expiry, not at the stroke of it. Below this the
#: duty waits quietly rather than reporting a missing price as a problem.
SETTLE_GRACE_SECONDS = 20 * 60
#: Past this with still no price, say so out loud, once.
SETTLE_ALARM_SECONDS = 6 * 3600
#: A position missing on this many reads in a row, before expiry, was closed.
GONE_READS = 2

NAME_FORMS = {
    "derive": (re.compile(r"^([A-Z0-9]+)-(\d{8})-([0-9_]+)-([PC])$"), "%Y%m%d"),
}


def say(text):
    """`bevo.log()` on one line: an echoed error must not forge a log line."""
    bevo.log(" ".join(str(text).split()))


class Unreadable(Exception):
    """A venue could not be read. Never the same as "no price yet"."""


def skill(command, *args):
    """One `derive.py` command: its JSON answer, or Unreadable. `account` answers JSON even
    when Derive could not be read, and says why."""
    try:
        run = subprocess.run(["python3", os.path.join(SKILL, "derive.py"), command, *args],
                             capture_output=True, text=True, timeout=150, check=False)
        answer = json.loads(run.stdout) if (run.stdout or "").strip() else None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise Unreadable(str(exc))
    if not isinstance(answer, dict) or (command != "account" and run.returncode != 0):
        raise Unreadable(" ".join((run.stderr or "no answer").split())[-300:])
    return answer


def fmt(number):
    return ("%.8f" % float(number)).rstrip("0").rstrip(".")


def money(number):
    """A dollar value for a note, with its cents: the note writes the "$"."""
    return format(round(float(number), 2), ",.2f")


def amount(number):
    """A price for a note, trimmed to what a person says: the note writes the "$"."""
    n = float(number)
    return format(round(n, 2 if n < 100 else 0), ",.2f" if n < 100 else ",.0f")


def signed(number):
    """A result with its sign, "+$1.77" or "-$10.73": no word to translate."""
    return ("+$" if number >= 0 else "-$") + money(abs(number))


def values_of(rec):
    """What every note about one option takes. The option by its Derive name, never a word: a note's
    words are translated into the owner's language, its values are not."""
    return {"wallet": rec["where"] or None, "option": rec["instrument"], "asset": rec["underlying"],
            "strike": amount(rec["strike"]), "cost": money(rec["usd"]) if rec["usd"] is not None else None}


def parse_name(venue, name):
    """(underlying, expiry, strike, kind) from the venue's own name, or None.

    Only a fallback: the account's row states each of them. The name gives the day at
    08:00 UTC, when every Derive option expires.
    """
    form = NAME_FORMS.get(venue)
    found = form[0].match(name) if form else None
    if not found:
        return None
    underlying, day, strike, kind = found.groups()
    try:
        # Pinned to UTC: read in a DST zone this is an hour out.
        moment = datetime.datetime.strptime(day.title() + " 08:00", form[1] + " %H:%M")
    except ValueError:
        return None
    expiry = int(moment.replace(tzinfo=datetime.timezone.utc).timestamp())
    return underlying, expiry, float(strike.replace("_", ".")), kind


def record(venue, wallet, where, row):
    """What is remembered of one position, or None for a row that is not an option held."""
    name = str(row.get("instrument") or "").strip().upper()
    try:
        size = float(row.get("size") or 0)
    except (TypeError, ValueError):
        return None
    if not name or not size:
        return None
    named = parse_name(venue, name) or (None, 0, 0.0, None)
    try:
        expiry = int(float(row.get("expirySec") or named[1]))
        strike = float(row.get("strike") or named[2])
    except (TypeError, ValueError):
        return None
    kind = str(row.get("type") or named[3] or "").upper()[:1]
    underlying = str(row.get("underlying") or named[0] or "").upper()
    if expiry <= 0 or strike <= 0 or kind not in ("P", "C") or not underlying:
        say("%s on %s: the account's row does not say what it is; not watched" % (name, venue))
        return None
    cost = row.get("costUsd")
    return {"venue": venue, "wallet": wallet, "where": where, "instrument": name, "size": size,
            "usd": abs(float(cost)) if cost not in (None, "") else None,
            "strike": strike, "kind": kind, "expiry": expiry, "underlying": underlying}


def key_of(rec):
    return "|".join((rec["wallet"] or "main", rec["venue"], rec["instrument"],
                     "bought" if rec["size"] > 0 else "sold"))


def host(url):
    text = str(url or "").lower().split("://")[-1].split("/")[0]
    return text[4:] if text.startswith("www.") else text


def account_of(body):
    """The account in one `account --full` answer, or None when it was not read."""
    account = body.get("account")
    return account if body.get("available") is not False and isinstance(account, dict) else None


def main_account():
    """(the main wallet's account or None when unread, the main wallet's address), or None when
    the read failed outright."""
    try:
        body = skill("account", "--full")
    except Unreadable as exc:
        say("could not read the Derive account: %s" % exc)
        return None
    if body.get("error"):
        say("could not read the Derive account: %s" % body["error"])
    return account_of(body), str(body.get("wallet") or "").lower()


def self_reporting_duties():
    """The ids of live duties whose own program reports on their options, or None when the duty
    list cannot be read."""
    try:
        duties = (bevo.read("/duties") or {}).get("duties") or []
    except bevo.BevoError as exc:
        say("could not read the duty list, so a put-income duty's wallet is reported here too: %s" % exc)
        return None
    ids = set()
    for duty in duties:
        if not isinstance(duty, dict) or duty.get("enabled") is False:
            continue
        try:
            params = json.loads((duty.get("env") or {}).get("PARAMS") or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(params, dict) and params.get("REPORTS_OWN_OPTIONS") is True and duty.get("id"):
            ids.add(duty["id"])
    return ids


def wallet_accounts(main_wallet):
    """[(walletId, label, account or None)] for every Butler wallet with a Derive account of its
    own, read by its address. A list that cannot be read is no wallets this run. A wallet bound
    to a live duty that reports its own options is left to that duty."""
    try:
        rows = [r for r in bevo.platform_balances() or []
                if isinstance(r, dict) and host(r.get("siteHost") or r.get("siteUrl")) == DERIVE_HOST
                and str(r.get("account") or "").lower() != main_wallet]
        if not rows:
            return []
        wallets = (bevo.read("/wallets") or {}).get("wallets") or []
    except bevo.BevoError as exc:
        say("could not list the Butler wallets' accounts: %s" % exc)
        return []
    by_address = {str(w.get("address") or "").lower(): w for w in wallets if isinstance(w, dict)}
    own = self_reporting_duties() if any(w.get("boundDutyId") for w in by_address.values()) else set()
    out, seen = [], set()
    for row in rows:
        address = str(row.get("account") or "").lower()
        wallet = by_address.get(address)
        if (not wallet or not wallet.get("walletId") or address == main_wallet or address in seen
                or not ADDRESS.match(address)):
            continue
        if own and wallet.get("boundDutyId") in own:
            continue
        seen.add(address)
        try:
            account = account_of(skill("account", "--full", "--wallet", str(wallet["address"])))
        except Unreadable as exc:
            say("could not read %s's Derive account: %s" % (wallet.get("label"), exc))
            account = None
        out.append((str(wallet["walletId"]), str(wallet.get("label") or ""), account))
    return out


def intrinsic(rec, at):
    worth = at - rec["strike"] if rec["kind"] == "C" else rec["strike"] - at
    return max(0.0, worth) * abs(rec["size"])


def heads_up(rec, now):
    """Once, the day before: where the asset is and which way this is leaning. True once sent."""
    try:
        body = skill("ticker", "--instrument", rec["instrument"])
        spot = float(body.get("index") or 0)
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read the price for %s's heads-up: %s" % (rec["instrument"], exc))
        return False
    if spot <= 0:
        say("no index for %s this run; its heads-up waits" % rec["instrument"])
        return False
    strike, call, hours = rec["strike"], rec["kind"] == "C", round(max(0, rec["expiry"] - now) / 3600.0)
    v = values_of(rec)
    if rec["size"] > 0:
        worth = intrinsic(rec, spot)
        if worth > 0:
            tell("heads_up_bought_itm", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                        spot=amount(spot), pays=money(worth), cost=v["cost"], hours=hours)
        else:
            tell("heads_up_bought_otm", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                        spot=amount(spot), strike=v["strike"], hours=hours)
    elif not call and spot >= strike:
        tell("heads_up_put_above", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                    spot=amount(spot), strike=v["strike"], hours=hours)
    elif not call:
        tell("heads_up_put_under", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                    spot=amount(spot), strike=v["strike"], owe=money(intrinsic(rec, spot)), hours=hours)
    elif spot <= strike:
        tell("heads_up_call_under", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                    spot=amount(spot), strike=v["strike"], hours=hours)
    else:
        tell("heads_up_call_above", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                    spot=amount(spot), strike=v["strike"], hours=hours)
    return True


def tell_outcome(rec, settled):
    """Tell the owner what a Derive option did at `settled`, as one of `notes`' outcomes."""
    size, call, cost, strike = abs(rec["size"]), rec["kind"] == "C", rec["usd"], rec["strike"]
    v = values_of(rec)
    at = amount(settled)
    if rec["size"] > 0:
        paid = intrinsic(rec, settled)
        if paid > 0:
            tell("settled_bought_paid", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                        settled=at, strike=v["strike"], paid=money(paid), cost=v["cost"],
                        net=signed(paid - cost) if cost is not None else None)
        else:
            tell("settled_bought_worthless", wallet=v["wallet"], option=v["option"], asset=v["asset"],
                        settled=at, strike=v["strike"], cost=v["cost"],
                        net=signed(-cost) if cost is not None else None)
    elif not call and settled >= strike:
        tell("settled_put_kept", wallet=v["wallet"], option=v["option"], asset=v["asset"], settled=at,
                    strike=v["strike"], collateral=money(strike * size), cost=v["cost"])
    elif not call:
        owed = (strike - settled) * size
        tell("settled_put_assigned", wallet=v["wallet"], option=v["option"], asset=v["asset"], settled=at,
                    strike=v["strike"], size=fmt(size), owe=money(owed),
                    net=signed(cost - owed) if cost is not None else None)
    elif settled <= strike:
        tell("settled_call_kept", wallet=v["wallet"], option=v["option"], asset=v["asset"], settled=at,
                    strike=v["strike"], cost=v["cost"])
    else:
        tell("settled_call_sold", wallet=v["wallet"], option=v["option"], asset=v["asset"], settled=at,
                    strike=v["strike"], size=fmt(size), upside=money((settled - strike) * size), cost=v["cost"])


def settle(rec, now):
    """Say what an expired option did. True once said; False while Derive has not."""
    try:
        settled = float(skill("settlement", "--underlying", rec["underlying"], "--expiry",
                              str(rec["expiry"])).get("price") or 0) or None
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read %s's settlement: %s" % (rec["instrument"], exc))
        settled = None
    if settled:
        tell_outcome(rec, settled)
        return True
    late = now - rec["expiry"]
    if late > SETTLE_ALARM_SECONDS and not rec.get("alarm"):
        rec["alarm"] = True
        tell("no_settlement", wallet=values_of(rec)["wallet"], option=rec["instrument"],
                    hours=round(late / 3600))
    return False


def fire():
    now = time.time()
    main = main_account()
    if main is None:
        bevo.status("unreadable")
        return
    account, main_wallet = main
    main_read = account is not None
    scopes = {("", "derive"): account}
    labels = {}
    for wallet, where, account in wallet_accounts(main_wallet):
        scopes[(wallet, "derive")] = account
        labels[wallet] = where

    held = dict(bevo.state.get("held") or {})
    here = set()
    for (wallet, venue), account in scopes.items():
        if account is None:
            continue
        for row in account.get("positions") or []:
            rec = record(venue, wallet, labels.get(wallet, ""), row) if isinstance(row, dict) else None
            if rec is None or rec["instrument"] in EXCEPT:
                continue
            key = key_of(rec)
            here.add(key)
            old = held.get(key) or {}
            if rec["usd"] is None:
                rec["usd"] = old.get("usd")
            held[key] = dict(rec, told=bool(old.get("told")), alarm=bool(old.get("alarm")), gone=0)

    waiting = 0
    for key in sorted(held):
        rec = held[key]
        left = rec["expiry"] - now
        if rec["instrument"] in EXCEPT:
            del held[key]
        elif left > 0:
            if key not in here and scopes.get((rec["wallet"], rec["venue"])) is not None:
                rec["gone"] = int(rec.get("gone") or 0) + 1
                if rec["gone"] >= GONE_READS:
                    say("%s is no longer held; it was closed before expiry" % rec["instrument"])
                    del held[key]
            elif left <= HEADS_UP_SECONDS and not rec.get("told"):
                rec["told"] = heads_up(rec, now)
        elif -left >= SETTLE_GRACE_SECONDS and settle(rec, now):
            del held[key]
        else:
            waiting += 1
    bevo.state["held"] = held

    open_ = [rec for rec in held.values() if rec["expiry"] > now]
    if waiting:
        bevo.status("settling", count=waiting)
    elif open_:
        first = datetime.datetime.fromtimestamp(min(r["expiry"] for r in open_), datetime.timezone.utc)
        bevo.status("watching", count=len(open_), when="%d %s" % (first.day, first.strftime("%b")))
    else:
        # Nothing known to be held and the main account unread (no trading key, Derive down): that is
        # not "no options held".
        bevo.status("none" if main_read else "unreadable")


for tick in bevo.ticks():
    try:
        fire()
    except Exception as exc:  # noqa: BLE001 - one bad run must not end the watch
        say("run skipped: %s" % exc)
