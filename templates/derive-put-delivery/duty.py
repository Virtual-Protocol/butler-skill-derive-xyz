"""Watch one sold Derive put to its outcome, and buy the asset if it is assigned.

A note is one cash-secured put the owner sold on Derive, fully collateralised. The
derive-xyz skill files this duty for it, and sets `REPORTS_POSITIONS` so the portfolio
sync sends no notice for it, only when the owner asked, before the open, to end up owning the asset.
Three moments matter and the owner should never have to ask about any of them:

    the day before   where the asset is, and which way the put is leaning
    settlement       what they kept, or what they agreed to buy
    after that       the asset itself, bought for them

Derive settles options in **cash**. An in-the-money put reduces USDC; it does not
hand over ETH. So "you now own 2.04 ETH" is only true once the spot buy here has
actually executed. Until then the duty says the owner is holding the loss in cash,
because that is what has happened.

Every read is the derive-xyz skill's `derive.py`, straight from Derive: the heads-up
reads Derive's own index for this option (`ticker`), the settlement comes from
`settlement`, and whether the put is still held from `account --full`. TOKEN_ID pins
the token the delivery buy trades, on its own chain.

Settings: INSTRUMENT, UNDERLYING, TOKEN_ID, STRIKE, SIZE, PREMIUM_USD, COLLATERAL_USD,
HEADS_UP_HOURS, DERIVE_SCRIPTS (optional).
"""

import bevo
import datetime
import json
import math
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
        "heads_up_above": {
            "text": "{duty} · {option}: {asset} is at ${spot}, above your ${strike}: if it ends there you keep the whole premium and your collateral is free again · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, above your strike"
        },
        "heads_up_under": {
            "text": "{duty} · {option}: {asset} is at ${spot}, under your ${strike}, so you may end up buying {asset} at ${strike}; if it settles there, I will buy the {asset} for you · It settles in about {hours} hours.",
            "push": "{option} settles in ~{hours} h: {asset} ${spot}, under your strike"
        },
        "settlement_unreadable": {
            "text": "{duty} · {option}: it has expired and I cannot read what it settled at, so I will not guess and I will buy nothing until I can. Your money is not at risk from this; it is my read that is broken. I will keep trying.",
            "push": "{option}: settlement unreadable; buying nothing until it is"
        },
        "no_settlement": {
            "text": "{duty} · {option}: it expired {hours} hours ago and Derive has not published a settlement price yet. Nothing is lost and I am still watching.",
            "push": "{option}: no settlement price yet; still watching"
        },
        "expired_above": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, above your ${strike}. You kept your ${collateral} and the ${premium} premium, so there was nothing to buy · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_bought": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · I have bought the {asset} for you, so you now own about {size} {asset} · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_waiting": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · Buying the {asset} is waiting on your approval; until it goes through you hold the loss in cash, not the {asset} · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_refused": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · I could not buy the {asset}, so you hold the loss in cash · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_unknown": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · I am not certain whether the {asset} purchase went through; check before buying again · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_twin": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · Another duty ({other}) is set to buy the {asset} for this same put, so I left it to that one and bought nothing, rather than buy it twice · The rest of your collateral is free cash in your Derive account."
        },
        "assigned_missing": {
            "text": "{duty} · {option}: {asset} settled at ${settled}, under your ${strike}. You agreed to buy {size} {asset} at ${strike}, which is ${owe} more than they are worth today · After the ${premium} premium: {net} · Your put was missing from your Derive account at my last check before expiry, so I did not buy the {asset}; check your positions · The rest of your collateral is free cash in your Derive account."
        },
        "closed_early": {
            "text": "{duty} · {option}: it was bought back before expiry, so there is nothing left to watch or buy."
        },
        "bad_settings": {
            "text": "{duty} · This duty does nothing until its settings are fixed: {problem}.",
            "push": "This duty's settings need fixing"
        }
    },
    "ko": {
        "heads_up_above": {
            "text": "{duty} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 프리미엄을 전부 갖고 담보도 다시 풀려요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 위"
        },
        "heads_up_under": {
            "text": "{duty} · {option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. {asset} 코인을 ${strike}에 사게 될 수 있고, 그 가격에 결제되면 제가 대신 {asset} 코인을 사 드릴게요 · 약 {hours}시간 뒤 결제돼요.",
            "push": "{option} 약 {hours}시간 뒤 결제: {asset} ${spot}, 행사가 아래"
        },
        "settlement_unreadable": {
            "text": "{duty} · {option}: 만기됐지만 결제가를 읽을 수 없어요. 추측하지 않고, 읽을 수 있을 때까지 아무것도 사지 않을게요. 이 문제로 자금이 위험해지지는 않아요. 제 조회가 실패한 것뿐이고 계속 다시 시도할게요.",
            "push": "{option}: 결제가 확인 불가, 확인될 때까지 매수 안 함"
        },
        "no_settlement": {
            "text": "{duty} · {option}: 만기 후 {hours}시간이 지났지만 Derive가 아직 결제가를 공개하지 않았어요. 잃은 것은 없고 계속 지켜보고 있어요.",
            "push": "{option}: 아직 결제가 없음, 계속 지켜보는 중"
        },
        "expired_above": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 높아요. 담보 ${collateral}와 프리미엄 ${premium}를 지켰고 살 것은 없었어요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_bought": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · 제가 대신 {asset} 코인을 샀고, 이제 약 {size} {asset}만큼 보유하고 있어요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_waiting": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · {asset} 코인 매수가 승인을 기다리고 있어요. 처리되기 전까지 손실은 코인이 아닌 현금으로 남아요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_refused": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · {asset} 코인을 사지 못해 손실은 현금으로 남아요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_unknown": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · {asset} 코인 매수가 처리됐는지 확실하지 않아요. 다시 사기 전에 확인해 주세요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_twin": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · 다른 임무({other})가 같은 풋에 대해 {asset} 코인을 사도록 되어 있어, 두 번 사지 않도록 그쪽에 맡기고 아무것도 사지 않았어요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "assigned_missing": {
            "text": "{duty} · {option}: {asset} 결제가 ${settled}, 행사가 ${strike}보다 낮아요. {size} {asset}만큼을 ${strike}에 사기로 했는데, 현재 가치보다 ${owe} 비싸요 · 프리미엄 ${premium} 반영 후: {net} · 만기 전 마지막 확인 때 Derive 계정에 이 풋이 없어서 {asset} 코인을 사지 않았어요. 포지션을 확인해 주세요 · 나머지 담보는 Derive 계정의 자유 현금이에요."
        },
        "closed_early": {
            "text": "{duty} · {option}: 만기 전에 되사들여서 더 지켜보거나 살 것이 없어요."
        },
        "bad_settings": {
            "text": "{duty} · 설정을 고치기 전까지 이 임무는 아무것도 하지 않아요: {problem}.",
            "push": "이 임무의 설정을 고쳐야 해요"
        }
    },
    "zh": {
        "heads_up_above": {
            "text": "{duty} · {option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此结算，你保留全部权利金，抵押品也会释放 · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，高于行权价"
        },
        "heads_up_under": {
            "text": "{duty} · {option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}，你可能需要以 ${strike} 买入 {asset}；若在此结算，我会替你买入 {asset} · 约 {hours} 小时后结算。",
            "push": "{option} 约 {hours} 小时后结算：{asset} ${spot}，低于行权价"
        },
        "settlement_unreadable": {
            "text": "{duty} · {option}：已到期，但我无法读取结算价，所以不会猜测，在能读取之前不会买入任何东西。你的资金不会因此受到风险，只是我的读取出错了。我会继续尝试。",
            "push": "{option}：无法读取结算价，读取前不买入"
        },
        "no_settlement": {
            "text": "{duty} · {option}：已到期 {hours} 小时，但 Derive 尚未公布结算价。没有任何损失，我仍在关注。",
            "push": "{option}：尚无结算价，仍在关注"
        },
        "expired_above": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，高于你的行权价 ${strike}。你保住了 ${collateral} 和 ${premium} 权利金，无需买入 · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_bought": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 我已替你买入 {asset}，你现在持有约 {size} {asset} · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_waiting": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 买入 {asset} 正在等待你的批准；完成之前，亏损以现金体现，而不是 {asset} · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_refused": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 我未能买入 {asset}，所以亏损以现金体现 · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_unknown": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 我不确定买入 {asset} 是否成功；再次买入前请先确认 · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_twin": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 另一个任务（{other}）已设定为同一份看跌期权买入 {asset}，为避免重复买入，我交由它处理，没有买入 · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "assigned_missing": {
            "text": "{duty} · {option}：{asset} 结算价 ${settled}，低于你的行权价 ${strike}。你同意以 ${strike} 买入 {size} {asset}，比其当前价值高出 ${owe} · 计入 ${premium} 权利金后：{net} · 到期前我最后一次检查时，你的 Derive 账户中没有这份看跌期权，所以我没有买入 {asset}；请检查你的持仓 · 其余抵押品是你 Derive 账户中的可用现金。"
        },
        "closed_early": {
            "text": "{duty} · {option}：已在到期前买回，无需再关注或买入。"
        },
        "bad_settings": {
            "text": "{duty} · 在修正设置之前，此任务不会执行任何操作：{problem}。",
            "push": "此任务的设置需要修正"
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

VENUE_NAME = "Derive"
#: The derive-xyz skill's scripts, given at filing: a duty's HOME is its run directory.
SKILL = str(PARAMS.get("DERIVE_SCRIPTS") or "")
INSTRUMENT = str(PARAMS.get("INSTRUMENT") or "").strip().upper()
UNDERLYING = str(PARAMS.get("UNDERLYING") or "").strip().upper()
TOKEN_ID = str(PARAMS.get("TOKEN_ID") or "").strip()
STRIKE = float(PARAMS.get("STRIKE") or 0)
SIZE = float(PARAMS.get("SIZE") or 0)
PREMIUM_USD = float(PARAMS.get("PREMIUM_USD") or 0)
COLLATERAL_USD = float(PARAMS.get("COLLATERAL_USD") or 0)
HEADS_UP_HOURS = float(PARAMS.get("HEADS_UP_HOURS") or 24)

#: The owner's own name for this duty: a value, so never translated, and left out when unset.
NAME = os.environ.get("BEVO_SERVICE_NAME") or None

#: Settlement is published shortly after expiry, not at the stroke of it. Below this the duty waits quietly rather than reporting a
#: missing price as a problem.
SETTLE_GRACE_SECONDS = 20 * 60

#: Past this with still no price, say so out loud: a settlement that never
#: lands is an incident, not a delay.
SETTLE_ALARM_SECONDS = 6 * 3600

PROBLEM = ""


def say(text):
    """`bevo.log()` on one line: an echoed error must not forge a log line."""
    bevo.log(" ".join(str(text).split()))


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


def answer_of(text):
    """The JSON `acp` printed, or None. None is NOT a refusal."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        start = text.find("{")
        if start < 0:
            return None
        try:
            value, _ = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def parse_instrument(name):
    """Pull expiry and option type back out of ETH-20261030-2450-P.

    The strike is parsed but never trusted over the STRIKE setting. The name
    gives the day at 08:00 UTC, when every Derive option expires.
    """
    m = re.match(r"^([A-Z0-9]+)-(\d{8})-([0-9_]+)-([PC])$", name)
    day_format = "%Y%m%d"
    if not m:
        return None
    _, day, _strike, kind = m.groups()
    try:
        # Pinned to UTC: read in a DST zone this is an hour out, enough to
        # call settlement before it has happened.
        moment = datetime.datetime.strptime(day.title() + " 08:00", day_format + " %H:%M")
        expiry = int(moment.replace(tzinfo=datetime.timezone.utc).timestamp())
    except ValueError:
        return None
    return {"expiry": expiry, "kind": kind}


def parse_pin(pin):
    """`native:<chainId>` or `<address>:<chainId>` → (token-out, chain id). None otherwise.

    A tokenized stock (`stock:<TICKER>:0`) is no option's underlying, so it is
    not accepted here.
    """
    m = re.match(r"^(native|0x[0-9a-fA-F]{40}):([0-9]+)$", pin)
    if not m:
        return None
    token, chain = m.groups()
    return ("eth" if token == "native" else token), int(chain)


DETAIL = parse_instrument(INSTRUMENT) if INSTRUMENT else None
PIN = parse_pin(TOKEN_ID) if TOKEN_ID else None

EXAMPLE = "ETH-20261030-2450-P"

if not DETAIL:
    PROBLEM = "INSTRUMENT %r is not a %s option name like %s" % (INSTRUMENT, VENUE_NAME, EXAMPLE)
elif DETAIL["kind"] != "P":
    PROBLEM = "%s is a call: only a sold put is assigned into buying the asset" % INSTRUMENT
elif not INSTRUMENT.startswith(UNDERLYING + "-"):
    PROBLEM = "%s is not an option on UNDERLYING %s" % (INSTRUMENT, UNDERLYING)
elif SIZE <= 0 or STRIKE <= 0:
    PROBLEM = "SIZE and STRIKE must both be above zero"
elif not PIN:
    PROBLEM = ("TOKEN_ID %r is not a pinned token like native:8453 or <address>:<chainId>"
               % TOKEN_ID)

EXPIRY = DETAIL["expiry"] if DETAIL else 0


class Unreadable(Exception):
    """Derive could not be read. Never the same as "no price yet"."""


def skill(command, *args):
    """One `derive.py` command: its JSON answer, or Unreadable."""
    try:
        run = subprocess.run(["python3", os.path.join(SKILL, "derive.py"), command, *args],
                             capture_output=True, text=True, timeout=150, check=False)
        answer = json.loads(run.stdout) if run.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise Unreadable(str(exc))
    if not isinstance(answer, dict):
        raise Unreadable(" ".join((run.stderr or "no answer").split())[-300:])
    return answer


def still_held():
    """Whether the account still holds this put sold. None when unreadable."""
    try:
        body = skill("account", "--full")
    except Unreadable as exc:
        say("could not read the account: %s" % exc)
        return None
    account = body.get("account")
    if body.get("available") is False or not isinstance(account, dict):
        return None
    for row in account.get("positions") or []:
        if row.get("instrument") == INSTRUMENT and float(row.get("size") or 0) < 0:
            return True
    return False


def closed_early():
    """"closed", "unsure" or "held", from this tick's account read.

    Two "not held" reads in a row, 15 minutes apart, before it counts: ending
    early on one empty read would cost an owner who still holds the put its
    heads-up, its outcome and its delivery. An unreadable account is held.
    """
    held = still_held()
    if held is False:
        misses = int(bevo.state.get("not_held_reads") or 0) + 1
        bevo.state["not_held_reads"] = misses
        return "closed" if misses >= 2 else "unsure"
    if held is True:
        bevo.state["not_held_reads"] = 0
    return "held"


def spot_now():
    """Derive's index for this option right now, or None for no price this run."""
    body = skill("ticker", "--instrument", INSTRUMENT)
    value = body.get("index")
    if value in (None, ""):
        return None
    spot = float(value)
    return spot if spot > 0 else None


def settlement_price():
    """The settlement Derive printed for this option. None means not published yet.

    Unreadable means Derive cannot answer at all, which settle() reports
    rather than guessing, and never buys on.
    """
    body = skill("settlement", "--underlying", UNDERLYING, "--expiry", str(EXPIRY))
    value = body.get("price")
    if value in (None, ""):
        return None
    settled = float(value)
    return settled if settled > 0 else None


def heads_up():
    """Once, the day before: where the asset is and which way this is leaning."""
    try:
        spot = spot_now()
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read the price for the heads-up: %s" % exc)
        return
    if spot is None:
        say("no index for %s this run; the heads-up waits for the next tick" % INSTRUMENT)
        return
    hours = round(max(0, (EXPIRY - time.time()) / 3600.0))
    if spot >= STRIKE:
        tell("heads_up_above", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, spot=amount(spot),
                    strike=amount(STRIKE), hours=hours)
    else:
        tell("heads_up_under", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, spot=amount(spot),
                    strike=amount(STRIKE), hours=hours)
    bevo.state["heads_up_sent"] = True


#: Duties that buy the asset when a sold put is assigned: options-trading's, and this one.
DELIVERY_RECIPES = ("options-put-delivery", "derive-put-delivery")


def other_delivery():
    """Another live duty that buys the asset for this same option, or None. An old
    options-trading duty and this one on one put would each buy it: the other one is left
    to do it. Raises Unreadable when the duty list cannot be read, so nothing is bought blind."""
    try:
        duties = (bevo.read("/duties") or {}).get("duties") or []
    except bevo.BevoError as exc:
        raise Unreadable("duty list: %s" % exc)
    for duty in duties:
        if not isinstance(duty, dict) or duty.get("id") == bevo.SERVICE_ID or duty.get("enabled") is False:
            continue
        env = duty.get("env") or {}
        if str(env.get("RECIPE") or "").split("@")[0] not in DELIVERY_RECIPES:
            continue
        try:
            params = json.loads(env.get("PARAMS") or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(params, dict) and str(params.get("INSTRUMENT") or "").strip().upper() == INSTRUMENT:
            return duty
    return None


def deliver(settled):
    """Buy the asset the owner has just agreed to buy. One key, never retried.

    It buys the pinned token (TOKEN_ID) on the pin's own chain, never a bare
    ticker. `acp trade` spends USDC, so SIZE of the asset is bought as SIZE x
    the settlement price in USDC, rounded up to the cent: roughly SIZE units,
    since the market has moved on since expiry.

    Returns "done", "pending", "refused" or "unknown". An unparseable answer
    is "unknown", never "refused": the request may have landed, and only
    `bevo.exec_status(key)` can say.
    """
    key = "note:%s:deliver" % bevo.SERVICE_ID
    token_out, chain = PIN
    spend = math.ceil(SIZE * settled * 100) / 100.0
    done = subprocess.run(
        ["acp", "trade", "--token-in", "usdc", "--chain-in", str(chain),
         "--amount-in", "%.2f" % spend, "--token-out", token_out,
         "--chain-out", str(chain), "--idempotency-key", key],
        capture_output=True, text=True, timeout=180, check=False,
    )
    answer = answer_of(done.stdout)
    if answer is None:
        state = (bevo.exec_status(key) or {}).get("state")
        say("delivery buy outcome UNKNOWN (exec_status: %s) - not retried" % state)
        return "unknown"
    if answer.get("executed"):
        return "done"
    if answer.get("asked") or answer.get("ok"):
        return "pending"
    if answer.get("unrecognized"):
        say("delivery buy: unrecognised answer %r - treated as unknown" % answer.get("status"))
        return "unknown"
    say("delivery buy refused: %s" % (answer.get("error") or answer.get("status")))
    return "refused"


def settle():
    """Read the settlement, say what happened, buy the asset if assigned, and finish."""
    late = time.time() - EXPIRY
    try:
        settled = settlement_price()
    except (Unreadable, TypeError, ValueError) as exc:
        say("could not read settlement: %s" % exc)
        if late > SETTLE_ALARM_SECONDS and not bevo.state.get("settle_alarm"):
            bevo.state["settle_alarm"] = True
            tell("settlement_unreadable", duty=NAME, option=INSTRUMENT)
        bevo.status("settling")
        bevo.fail("settlement unreadable: %s" % exc)
        return

    if settled is None:
        if late > SETTLE_ALARM_SECONDS and not bevo.state.get("settle_alarm"):
            bevo.state["settle_alarm"] = True
            tell("no_settlement", duty=NAME, option=INSTRUMENT, hours=round(late / 3600))
        else:
            say("settlement not published yet (%d min past expiry)" % round(late / 60))
        bevo.status("settling")
        return

    bevo.state["settled_price"] = settled
    at, strike, premium = amount(settled), amount(STRIKE), money(PREMIUM_USD) if PREMIUM_USD else None
    if settled >= STRIKE:
        bevo.status("done", price=settled)
        tell_done("expired_above", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  collateral=money(COLLATERAL_USD or (STRIKE * SIZE)), premium=premium)
        return

    shortfall = (STRIKE - settled) * SIZE
    size, owe = fmt(SIZE), money(shortfall)
    net = signed(PREMIUM_USD - shortfall) if PREMIUM_USD else None

    # The last account read before expiry did not find the put, so it may have
    # been bought back in the final minutes: a buy now could be for a note the
    # owner no longer has.
    other = None
    if int(bevo.state.get("not_held_reads") or 0) > 0:
        result = "missing"
    else:
        try:
            twin = other_delivery()
        except Unreadable as exc:
            say("could not read the duty list before buying: %s" % exc)
            bevo.status("settling")
            bevo.fail("duty list unreadable before delivery: %s" % exc)
            return
        result = "twin" if twin is not None else deliver(settled)
        if twin is not None:
            other = twin.get("name") or twin.get("id")

    bevo.status("done", price=settled)
    if result == "missing":
        tell_done("assigned_missing", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net)
    elif result == "twin":
        tell_done("assigned_twin", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net, other=other)
    elif result == "done":
        tell_done("assigned_bought", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net)
    elif result == "pending":
        tell_done("assigned_waiting", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net)
    elif result == "refused":
        tell_done("assigned_refused", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net)
    else:
        tell_done("assigned_unknown", duty=NAME, option=INSTRUMENT, asset=UNDERLYING, settled=at, strike=strike,
                  size=size, owe=owe, premium=premium, net=net)


def fire():
    left = EXPIRY - time.time()

    if left > 0:
        seen = closed_early()
        if seen == "closed":
            bevo.status("closed")
            tell_done("closed_early", duty=NAME, option=INSTRUMENT)
            return
        if seen == "unsure":
            say("%s is not in the account on this read; checking again next tick" % INSTRUMENT)
            bevo.status("unseen")
            return

        if left >= 2 * 86400:
            bevo.status("days", days=int(left // 86400))
        elif left >= 2 * 3600:
            bevo.status("hours", hours=int(left // 3600))
        else:
            bevo.status("soon")

    if left > HEADS_UP_HOURS * 3600:
        say("%s: %.1f days to expiry" % (INSTRUMENT, left / 86400.0))
        return

    if left > 0:
        if not bevo.state.get("heads_up_sent"):
            heads_up()
        else:
            say("%s: %.1f hours to expiry, heads-up already sent" % (INSTRUMENT, left / 3600.0))
        return

    if -left < SETTLE_GRACE_SECONDS:
        say("%s expired %d min ago; waiting for the settlement price" % (INSTRUMENT, round(-left / 60)))
        bevo.status("settling")
        return

    settle()


if PROBLEM:
    tell("bad_settings", duty=NAME, problem=PROBLEM)
    bevo.status("paused")

for tick in bevo.ticks():
    if PROBLEM:
        bevo.status("paused")
        bevo.fail("settings: %s" % PROBLEM)
        continue
    fire()
