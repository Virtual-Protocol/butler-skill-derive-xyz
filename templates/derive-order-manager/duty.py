"""Work one Derive options order for a better price than filling it at once.

Filling at once takes the book: a seller gets the bid, a buyer pays the ask. This
duty starts at Derive's own mark instead and gives ground toward the book slowly,
over WORK_MINUTES, never past WORST_PRICE (the fill-now price the owner agreed to).

It trades hands-free from the duty's own Butler wallet with the derive-xyz skill's
`derive.py`, which finds the wallet bound to this duty itself: each order's approval is a card
from that wallet, which signs it at once, so the owner approves once, the funding card, and no
card after that. Its trading key is set up the same way the first time its wallet has a
Derive account. Whatever lands in that wallet it deposits on Derive first with
`derive.py deposit`, run again under the same key until the skill has moved it there.

Every minute, the first of these that applies, and then the next while the minute lasts
(a cancel, the makers and a new resting order fit in one):

    a step is due     ask the makers (`--order rfq`) for the whole rest
    the book reaches  ask the makers to beat it, then take it (immediate-or-cancel)
    nothing rests     rest a post-only order at the target (not a close: Derive refuses
                      a resting reduce-only order)
    the target moved  cancel the resting order and place it again

Every choice between the three is made on what the owner nets after fees. A resting order
that fills pays Derive's maker fee, a share of the index and no base fee; an RFQ or the
book pays the taker fee, $0.50 an order and more (FEE_USD). On a small order that gap is
dollars a contract, so a maker's quote or the book is taken only when it beats resting at
the target by more than the fees it costs. A maker is taken at once when the quote saves
TAKE_SAVING of the gap, after fees, between taking the book and resting at the mark (half
of it by default), and never at a price worse than the book's: the makers do not see the
bound, so a looser one costs nothing, and a fill is at the maker's own price. A refusal names the best quote; the duty remembers it and asks again as soon as
the mark has moved enough for it to fit.

The target starts at the mark and moves toward the bid (selling) or the ask (buying)
on each STEP_MINUTES step, slowly at first and faster toward the deadline. A resting
order is pulled while Derive's prices are stale or the index moves fast against it,
when a resting order is most likely to be picked off. At the deadline it asks the
makers once more and tries the book once, both at WORST_PRICE, then finishes.

What filled is read from the account's position (`derive.py account`), never added up from
answers, so a part-fill, a resting fill and an answer that never came back all count the
same. Prices are Derive's own public ticker (`derive.py ticker`).

Only this duty, while it runs, can cancel an order resting from its wallet: the chat
cannot, and a paused duty cannot. So it never finishes with one resting, it cancels any
order in its account that is not the one it is working, and STOP ends an order early:
it cancels what rests and sends the receipt for what filled.

It finishes with the receipt. What it bought or sold stays in its wallet's account, where
the skill's portfolio sync tells the owner of its expiry with every other option.

Settings: INSTRUMENT, ACTION, SIZE, WORST_PRICE, FEE_USD, WORK_MINUTES, STEP_MINUTES,
TAKE_SAVING, SIZE_STEP, MIN_SIZE, TICK_SIZE, MAKER_FEE_RATE, FILL_NOW_PRICE, STOP, DERIVE_PY,
DERIVE_SCRIPTS.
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
        "started_sell": {
            "text": "{duty} · Working your order to sell {size} {option}, starting at Derive's mark and never under ${worst} each, until {until}.",
            "push": "Selling {size} {option}, never under ${worst}, until {until}"
        },
        "started_buy": {
            "text": "{duty} · Working your order to buy {size} {option}, starting at Derive's mark and never over ${worst} each, until {until}.",
            "push": "Buying {size} {option}, never over ${worst}, until {until}"
        },
        "progress": {
            "text": "{duty} · {option}: {done} of {size} filled so far.",
            "push": "{option}: {done} of {size} filled so far"
        },
        "unfunded": {
            "text": "{duty} · {option}: this order has not started. It needs ${need} free on Derive and its wallet is empty. Approve its funding card, or top it up.",
            "push": "{option} order not started: needs ${need} on Derive"
        },
        "nothing_filled": {
            "text": "{duty} · {option}: nothing filled, so nothing was traded · There is no {absent} position to close · No one would take the other side at ${unmatched} or better by the deadline · You stopped it at {stopped_at}."
        },
        "sold": {
            "text": "{duty} · Sold {done} of {size} {option} · Average {avg} each before fees · {better} each against filling at once at ${fill_now} · {net} in all, fees included · {maker} filled by a maker's quote · {rested} filled on its resting order · {book} filled from the book · No one would take the other side at ${unmatched} or better by the deadline · You stopped it at {stopped_at}."
        },
        "bought": {
            "text": "{duty} · Bought {done} of {size} {option} · Average {avg} each before fees · {better} each against filling at once at ${fill_now} · {net} in all, fees included · {maker} filled by a maker's quote · {rested} filled on its resting order · {book} filled from the book · No one would take the other side at ${unmatched} or better by the deadline · You stopped it at {stopped_at}."
        },
        "stopped_key": {
            "text": "{duty} · {option}: this order stopped. Its wallet could not set up Derive's trading key, and that will not change by itself · Derive said: {detail} · An order it placed on {resting} still rests on Derive, until the option expires or this duty runs again and cancels it."
        },
        "stopped_unsigned": {
            "text": "{duty} · {option}: this order stopped. Its own wallet's cards are not being signed hands-free, and that will not change by itself · An order it placed on {resting} still rests on Derive, until the option expires or this duty runs again and cancels it."
        },
        "stopped_no_wallet": {
            "text": "{duty} · {option}: this order stopped. It trades from a wallet of its own, and no EVM wallet is bound to it, so that will not change by itself · An order it placed on {resting} still rests on Derive, until the option expires or this duty runs again and cancels it."
        },
        "bad_settings": {
            "text": "{duty} · This duty does nothing until its settings are fixed: {problem}.",
            "push": "This duty's settings need fixing"
        }
    },
    "ko": {
        "started_sell": {
            "text": "{duty} · {option} {size}계약 매도 주문을 진행해요. Derive 기준가에서 시작하고 계약당 ${worst} 아래로는 팔지 않으며, {until}까지 진행해요.",
            "push": "{option} {size}계약 매도 중, 최저 ${worst}, {until}까지"
        },
        "started_buy": {
            "text": "{duty} · {option} {size}계약 매수 주문을 진행해요. Derive 기준가에서 시작하고 계약당 ${worst} 위로는 사지 않으며, {until}까지 진행해요.",
            "push": "{option} {size}계약 매수 중, 최고 ${worst}, {until}까지"
        },
        "progress": {
            "text": "{duty} · {option}: 지금까지 {size}계약 중 {done}계약 체결됐어요.",
            "push": "{option}: {size}계약 중 {done}계약 체결"
        },
        "unfunded": {
            "text": "{duty} · {option}: 이 주문은 아직 시작하지 않았어요. Derive에 ${need}의 여유 자금이 필요한데 지갑이 비어 있어요. 자금 지원 카드를 승인하거나 지갑을 충전해 주세요.",
            "push": "{option} 주문 대기: Derive에 ${need} 필요"
        },
        "nothing_filled": {
            "text": "{duty} · {option}: 체결된 것이 없어 거래되지 않았어요 · 청산할 {absent} 포지션이 없어요 · 마감까지 ${unmatched} 또는 더 좋은 가격에 응한 상대가 없었어요 · {stopped_at}에 직접 중지하셨어요."
        },
        "sold": {
            "text": "{duty} · {option} {size}계약 중 {done}계약 매도 · 수수료 전 계약당 평균 {avg} · 즉시 체결가 ${fill_now} 대비 계약당 {better} · 수수료 포함 총 {net} · 메이커 호가로 {maker}계약 체결 · 대기 주문으로 {rested}계약 체결 · 호가창에서 {book}계약 체결 · 마감까지 ${unmatched} 또는 더 좋은 가격에 응한 상대가 없었어요 · {stopped_at}에 직접 중지하셨어요."
        },
        "bought": {
            "text": "{duty} · {option} {size}계약 중 {done}계약 매수 · 수수료 전 계약당 평균 {avg} · 즉시 체결가 ${fill_now} 대비 계약당 {better} · 수수료 포함 총 {net} · 메이커 호가로 {maker}계약 체결 · 대기 주문으로 {rested}계약 체결 · 호가창에서 {book}계약 체결 · 마감까지 ${unmatched} 또는 더 좋은 가격에 응한 상대가 없었어요 · {stopped_at}에 직접 중지하셨어요."
        },
        "stopped_key": {
            "text": "{duty} · {option}: 이 주문이 중지됐어요. 지갑이 Derive 거래 키를 설정하지 못했고, 저절로 해결되지 않아요 · Derive 응답: {detail} · {resting}에 넣은 주문은 옵션이 만기되거나 이 임무가 다시 실행되어 취소할 때까지 Derive에 남아 있어요."
        },
        "stopped_unsigned": {
            "text": "{duty} · {option}: 이 주문이 중지됐어요. 이 임무 지갑의 카드가 자동으로 서명되지 않고 있으며, 저절로 해결되지 않아요 · {resting}에 넣은 주문은 옵션이 만기되거나 이 임무가 다시 실행되어 취소할 때까지 Derive에 남아 있어요."
        },
        "stopped_no_wallet": {
            "text": "{duty} · {option}: 이 주문이 중지됐어요. 자체 지갑으로 거래하는데 연결된 EVM 지갑이 없어 저절로 해결되지 않아요 · {resting}에 넣은 주문은 옵션이 만기되거나 이 임무가 다시 실행되어 취소할 때까지 Derive에 남아 있어요."
        },
        "bad_settings": {
            "text": "{duty} · 설정을 고치기 전까지 이 임무는 아무것도 하지 않아요: {problem}.",
            "push": "이 임무의 설정을 고쳐야 해요"
        }
    },
    "zh": {
        "started_sell": {
            "text": "{duty} · 正在执行你的卖单：卖出 {size} 张 {option}，从 Derive 标记价开始，每张不低于 ${worst}，直到 {until}。",
            "push": "卖出 {size} 张 {option}，不低于 ${worst}，至 {until}"
        },
        "started_buy": {
            "text": "{duty} · 正在执行你的买单：买入 {size} 张 {option}，从 Derive 标记价开始，每张不高于 ${worst}，直到 {until}。",
            "push": "买入 {size} 张 {option}，不高于 ${worst}，至 {until}"
        },
        "progress": {
            "text": "{duty} · {option}：目前已成交 {done}/{size} 张。",
            "push": "{option}：已成交 {done}/{size} 张"
        },
        "unfunded": {
            "text": "{duty} · {option}：此订单尚未开始。它需要 Derive 上有 ${need} 可用资金，但其钱包为空。请批准其注资卡，或为其充值。",
            "push": "{option} 订单未开始：Derive 上需要 ${need}"
        },
        "nothing_filled": {
            "text": "{duty} · {option}：没有成交，因此未进行任何交易 · 没有可平仓的 {absent} 仓位 · 截止前没有人愿意以 ${unmatched} 或更优的价格成交 · 你在 {stopped_at} 停止了它。"
        },
        "sold": {
            "text": "{duty} · 已卖出 {done}/{size} 张 {option} · 扣费前每张均价 {avg} · 相比立即成交价 ${fill_now} 每张 {better} · 含费用合计 {net} · 做市商报价成交 {maker} 张 · 挂单成交 {rested} 张 · 订单簿成交 {book} 张 · 截止前没有人愿意以 ${unmatched} 或更优的价格成交 · 你在 {stopped_at} 停止了它。"
        },
        "bought": {
            "text": "{duty} · 已买入 {done}/{size} 张 {option} · 扣费前每张均价 {avg} · 相比立即成交价 ${fill_now} 每张 {better} · 含费用合计 {net} · 做市商报价成交 {maker} 张 · 挂单成交 {rested} 张 · 订单簿成交 {book} 张 · 截止前没有人愿意以 ${unmatched} 或更优的价格成交 · 你在 {stopped_at} 停止了它。"
        },
        "stopped_key": {
            "text": "{duty} · {option}：此订单已停止。其钱包无法设置 Derive 交易密钥，这不会自行恢复 · Derive 返回：{detail} · 它在 {resting} 上的挂单仍留在 Derive，直到期权到期或此任务再次运行并将其取消。"
        },
        "stopped_unsigned": {
            "text": "{duty} · {option}：此订单已停止。其自有钱包的卡片未被自动签署，这不会自行恢复 · 它在 {resting} 上的挂单仍留在 Derive，直到期权到期或此任务再次运行并将其取消。"
        },
        "stopped_no_wallet": {
            "text": "{duty} · {option}：此订单已停止。它使用自有钱包交易，但没有绑定 EVM 钱包，这不会自行恢复 · 它在 {resting} 上的挂单仍留在 Derive，直到期权到期或此任务再次运行并将其取消。"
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
#: The owner's own name for this duty: a value, so never translated, and left out when unset.
NAME = os.environ.get("BEVO_SERVICE_NAME") or None

INSTRUMENT = str(PARAMS.get("INSTRUMENT") or "").strip().upper()
ACTION = str(PARAMS.get("ACTION") or "").strip().lower()
SIZE = float(PARAMS.get("SIZE") or 0)
WORST = float(PARAMS.get("WORST_PRICE") or 0)
FEE_USD = float(PARAMS.get("FEE_USD") or 0)
WORK_SECONDS = float(PARAMS.get("WORK_MINUTES") or 240) * 60
#: Eight steps by default, so one setting, WORK_MINUTES, makes an order quick or patient.
STEP_SECONDS = (float(PARAMS["STEP_MINUTES"]) * 60 if PARAMS.get("STEP_MINUTES")
                else min(max(WORK_SECONDS / 8, 60), 1800))
TAKE_SAVING = float(PARAMS["TAKE_SAVING"]) if PARAMS.get("TAKE_SAVING") is not None else 0.5
SIZE_STEP = float(PARAMS.get("SIZE_STEP") or 0.01)
MIN_SIZE = float(PARAMS.get("MIN_SIZE") or SIZE_STEP)
TICK = float(PARAMS.get("TICK_SIZE") or 0.1)
#: Derive's maker fee, a share of the index per contract (public/get_instrument
#: maker_fee_rate). Measured on its public fills (2026-11-23): a 0.1 ETH maker fill paid
#: about $0.017, and none paid the $0.50 base fee every taker pays.
MAKER_FEE_RATE = float(PARAMS["MAKER_FEE_RATE"]) if PARAMS.get("MAKER_FEE_RATE") is not None else 0.0001
FILL_NOW = float(PARAMS.get("FILL_NOW_PRICE") or WORST)
STOP = PARAMS.get("STOP") is True or str(PARAMS.get("STOP") or "").strip().lower() == "true"

#: Derive's base fee, charged once per order whatever its size; FEE_USD is the
#: fill-now quote's whole fee, so the rest of it scales with size.
BASE_FEE_USD = 0.5
STALE_SECONDS = 120
#: An index move this far against a resting order inside MOVE_WINDOW pulls it, and nothing
#: rests again for CALM_SECONDS. The window is short on purpose: re-pricing every minute
#: already follows a slow drift, and only a move faster than that picks a resting order off.
MOVE_PCT = 0.003
MOVE_WINDOW = 5 * 60
CALM_SECONDS = 15 * 60
#: A resting order moves only when its target does by more than this and more than 1.5
#: ticks: a mark flickering by one tick would otherwise cancel and re-place the same price.
REPRICE_PCT = 0.01
#: The order finishes this long before expiry, whatever WORK_MINUTES says.
EXPIRY_MARGIN = 3600
MAX_RFQS = 16
#: Between steps the makers are asked again no sooner than this, and a remembered quote
#: is believed no longer than QUOTE_TTL.
RFQ_GAP = 180
QUOTE_TTL = 1800
#: One run sends up to this many commands, and starts none after CHAIN_SECONDS: an RFQ
#: takes about 25 seconds, a cancel or a resting order a few.
MAX_CHAIN = 3
CHAIN_SECONDS = 40
#: Derive keeps a deposit that lands under $10; the extra dollar covers the bridge.
MIN_DEPOSIT_USD = 11
DEPOSIT_WAIT = 600
UNFUNDED_AFTER = 1800
#: The derive-xyz skill's derive.py, given at filing (a duty's HOME is its run directory): its
#: full path, which is how a published duty is known to trade through the skill, or the scripts
#: folder alone, as duties filed before DERIVE_PY have it.
DERIVE_PY = str(PARAMS.get("DERIVE_PY") or os.path.join(str(PARAMS.get("DERIVE_SCRIPTS") or ""), "derive.py"))
#: A command runs again at once while its card waits: its own wallet signs it hands-free, so
#: the run that trades follows the one that filed it within seconds.
RUNS = 4
#: A card from its own wallet still unsigned after this is not being signed hands-free, and
#: no later minute will change that.
SIGN_WAIT = 900
#: Its trading key's setup refused this many times running: it stops and says why.
MAX_LOGIN_REFUSALS = 3
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")

S = bevo.state
#: State and keys belong to one set of settings: new settings are a new order, and its
#: keys must not meet the approvals stored for the old one.
def fnv1a(text):
    h = 0x811C9DC5
    for byte in text.encode("utf-8"):
        h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF
    return "%08x" % h


# STOP ends the order it is set on, so it is no part of which order this is.
ORDER_TAG = fnv1a(json.dumps({k: v for k, v in PARAMS.items() if k != "STOP"}, sort_keys=True))
NAME_RE = re.compile(r"^([A-Z0-9]+)-(\d{8})-([0-9_]+)-([PC])$")
#: derive.py's refusal of an RFQ names the best quote, fees included, for the whole size.
QUOTE_RE = re.compile(r"best quote (?:costs|pays) \$([0-9][0-9,]*(?:\.[0-9]+)?)")


def say(text):
    """`bevo.log()` on one line: an echoed error must not forge a log line."""
    bevo.log(" ".join(str(text).split()))


def cents(value):
    """A dollar value for a note: the note writes the "$"."""
    return format(round(float(value), 2), ",.2f")


def signed(value):
    """A difference with its sign, "+$4.62" or "-$1.10": no word to translate."""
    return ("+$" if value >= 0 else "-$") + cents(abs(value))


def units(value):
    return ("%.8f" % float(value)).rstrip("0").rstrip(".")


def problem():
    """What is wrong with the settings, or ""."""
    if not NAME_RE.match(INSTRUMENT):
        return "INSTRUMENT must be a Derive option name such as ETH-20261128-3000-P"
    if ACTION not in ("open", "buy", "close"):
        return "ACTION must be open, buy or close"
    if SIZE <= 0 or WORST <= 0:
        return "SIZE and WORST_PRICE must be above 0"
    if FEE_USD < 0 or STEP_SECONDS < 60 or WORK_SECONDS < STEP_SECONDS:
        return "FEE_USD, STEP_MINUTES or WORK_MINUTES is out of range"
    if not 0 <= TAKE_SAVING <= 1:
        return "TAKE_SAVING must be between 0 and 1"
    if expiry() - EXPIRY_MARGIN <= time.time():
        return "%s expires within the hour" % INSTRUMENT
    return ""


def expiry():
    """Derive settles at 08:00 UTC on the day the name gives."""
    day = NAME_RE.match(INSTRUMENT).group(2)
    at = datetime.datetime.strptime(day + "08", "%Y%m%d%H").replace(tzinfo=datetime.timezone.utc)
    return at.timestamp()


def strike():
    return float(NAME_RE.match(INSTRUMENT).group(3).replace("_", "."))


def is_call():
    return NAME_RE.match(INSTRUMENT).group(4) == "C"


def side():
    """`sell` or `buy`. A close is the opposite of what the account held when it started."""
    if ACTION == "open":
        return "sell"
    if ACTION == "buy":
        return "buy"
    return "sell" if float(S.get("start_pos") or 0) > 0 else "buy"


def floor_to(value, step):
    return math.floor(value / step + 1e-9) * step


def fee(size):
    """What Derive and the Virtuals platform fee charge on one order of `size`, estimated
    from the fill-now quote."""
    return BASE_FEE_USD + max(FEE_USD - BASE_FEE_USD, 0.0) * size / SIZE


def skill(command, *args, timeout=170):
    """One `derive.py` command: (exit code, its JSON answer or {}, what it said on stderr).
    The code is None when it did not finish."""
    try:
        run = subprocess.run(["python3", DERIVE_PY, command, *args],
                             capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, {}, str(exc)
    try:
        answer = json.loads(run.stdout or "{}")
    except ValueError:
        answer = {}
    return run.returncode, answer if isinstance(answer, dict) else {}, " ".join((run.stderr or "").split())[-400:]


def derive(key, *argv):
    """One `derive.py` command from its own wallet, run again at once while its card is signed:
    run 1 files the approval (or the trading key's setup), run 2 trades. ("done", answer),
    ("refused", why): nothing was done, ("waiting", why): a card is still unsigned, ("unread",
    why): a read failed and nothing was done, or ("unknown", why): it may have traded."""
    why = ""
    for attempt in range(RUNS):
        if attempt:
            time.sleep(3)
        code, out, why = skill(*argv, *(["--idempotency-key", key] if key else []))
        if code == 0 and not out.get("waiting_for"):
            return "done", out
        if code == 2:
            return "refused", why
        if code == 1:
            return "unread", why
        if code != 0:
            return "unknown", why or "no answer came back"
        why = "its %s card is not signed yet" % out["waiting_for"]
    return "waiting", why


def own_wallet():
    """This duty's own EVM wallet, from Butler's wallet list: its address, "" when it has none,
    or None when the list cannot be read."""
    if S.get("wallet"):
        return S["wallet"]
    try:
        wallets = (bevo.read("/wallets") or {}).get("wallets") or []
    except bevo.BevoError as exc:
        say("could not list its wallets: %s" % exc)
        return None
    for wallet in wallets:
        address = str(wallet.get("address") or "")
        if (isinstance(wallet, dict) and wallet.get("boundDutyId") == bevo.SERVICE_ID
                and wallet.get("chainType") == "ethereum" and wallet.get("status") != "archived"
                and ADDRESS.match(address)):
            S["wallet"] = address
            return address
    return ""


def read_market():
    """{mark, bid, ask, index, fresh}, or None when it cannot be read."""
    code, body, why = skill("ticker", "--instrument", INSTRUMENT, timeout=60)
    try:
        mark, index = float(body["mark"]), float(body["index"])
    except (KeyError, TypeError, ValueError):
        say("could not read %s's prices: %s" % (INSTRUMENT, why or code))
        return None
    as_of = float(body.get("asOf") or 0) / 1000.0
    return {"mark": mark, "index": index,
            "bid": float(body["bid"]) if body.get("bid") else None,
            "ask": float(body["ask"]) if body.get("ask") else None,
            "fresh": time.time() - as_of <= STALE_SECONDS}


def read_account(again=True):
    """Its own wallet's Derive account, or None when it cannot be read. A wallet whose account
    exists needs its trading key to read it, set up here hands-free the first time."""
    code, body, why = skill("account", "--full", timeout=120)
    if body.get("action") == "setup" and again:
        fate, said = derive(None, "setup")
        if fate == "done":
            S.pop("login_refusals", None)
            return read_account(again=False)
        if fate == "refused":
            S["login_refusals"] = int(S.get("login_refusals") or 0) + 1
            if S["login_refusals"] >= MAX_LOGIN_REFUSALS:
                stop_fatal("key", said)
        say("setting up its Derive trading key: %s" % said)
        return None
    account = body.get("account")
    if not isinstance(account, dict):
        say("could not read the options account: %s" % (body.get("error") or why or code))
        return None
    return account


def held(account):
    return sum(float(row.get("size") or 0) for row in account.get("positions") or []
               if str(row.get("instrument") or "").upper() == INSTRUMENT)


def open_orders(account):
    """Every open order in the duty's account, or None when the read could not see orders."""
    if account.get("ordersUnread"):
        return None
    return [o for o in account.get("openOrders") or []
            if isinstance(o, dict) and o.get("status", "open") == "open"]


def filled(account):
    sign = 1 if side() == "buy" else -1
    moved = sign * (held(account) - float(S["start_pos"]))
    return min(moved, SIZE) if moved > 0 else 0.0


def need_usd():
    """The USDC the whole order needs free on Derive before it starts."""
    if ACTION == "open":
        return strike() * SIZE
    if ACTION == "buy":
        return WORST * SIZE + fee(SIZE)
    return 0.0


def target(market, now):
    """This step's price per contract: the mark, moved toward the book by the share of
    the time spent squared, and never past WORST_PRICE."""
    mark = market["mark"]
    total = max(1, math.ceil((S["deadline"] - S["started"]) / STEP_SECONDS))
    step = min(int((now - S["started"]) // STEP_SECONDS), total)
    share = (step / float(total)) ** 2
    if side() == "sell":
        book = market["bid"] if market["bid"] is not None else WORST
        price = mark - max(mark - book, 0.0) * share
        return max(price, WORST), step
    book = market["ask"] if market["ask"] is not None else WORST
    price = mark + max(book - mark, 0.0) * share
    return min(price, WORST), step


def book_price(market):
    return market["bid"] if side() == "sell" else market["ask"]


def fee_edge(market, size):
    """What taking costs over resting, per contract: the taker fee less the maker fee. 0 for
    a close, which cannot rest, so taking is all it has."""
    if ACTION == "close":
        return 0.0
    return max(fee(size) / size - MAKER_FEE_RATE * market["index"], 0.0)


def maker_price(market, price, size):
    """The worst price per contract a maker is taken at now, before fees: as good, after
    fees, as resting at the target, or saving TAKE_SAVING of the after-fee gap between
    taking the book and resting at the mark when that is easier to meet; never past
    WORST_PRICE, and never worse than the book, which can be had without asking."""
    book, mark, edge = book_price(market), market["mark"], fee_edge(market, size)
    if side() == "sell":
        line = price + edge
        if book is not None and mark + edge > book:
            line = min(line, book + TAKE_SAVING * (mark + edge - book))
        return max(line, WORST, book or 0.0)
    line = price - edge
    if book is not None and book > mark - edge:
        line = max(line, book - TAKE_SAVING * (book - mark + edge))
    return min(line, WORST, book if book is not None else WORST)


def learn_quote(said, fly):
    """Remember the best quote a refused RFQ named, per contract before fees, with the mark
    it was made at. A refusal that names none means no maker answered."""
    found = QUOTE_RE.search(said)
    size = float(fly.get("size") or 0)
    if not found or size <= 0 or not fly.get("mark"):
        S.pop("quote", None)
        return
    usd = float(found.group(1).replace(",", ""))
    each = (usd - fee(size)) / size if side() == "buy" else (usd + fee(size)) / size
    S["quote"] = {"price": each, "mark": fly["mark"], "at": time.time()}


def quote_fits(market, line, left, now):
    """True when the makers' last quote, moved by as much as the mark has since, is inside
    `line`: asking again should fill."""
    quote = S.get("quote")
    if not quote or now - float(quote["at"]) > QUOTE_TTL:
        return False
    guess = float(quote["price"]) + market["mark"] - float(quote["mark"])
    slack = 0.01 / left  # the refusal rounds the quote to the cent, for the whole size
    return guess <= line - slack if side() == "buy" else guess >= line + slack


def taker_argv(price, size):
    """The immediate-or-cancel command for `size` at `price` per contract, net of fees as
    the rail bounds it; None when the fees eat the whole premium."""
    gross, cost = price * size, fee(size)
    size_arg = ["--instrument", INSTRUMENT, "--size", units(size)]
    if side() == "sell":
        floor = math.ceil((gross - cost) * 100 - 1e-6) / 100.0
        if floor <= 0:
            return None
        if ACTION == "open":
            collateral = math.ceil(strike() * size * 100) / 100.0
            return ["open", *size_arg, "--min-premium", "%.2f" % floor, "--max-collateral", "%.2f" % collateral]
        return ["close", *size_arg, "--min-proceeds", "%.2f" % floor]
    ceiling = math.floor((gross + cost) * 100 + 1e-6) / 100.0
    return ["buy" if ACTION == "buy" else "close", *size_arg, "--max-cost", "%.2f" % ceiling]


def on_tick(price):
    """The price a resting order actually rests at: Derive's tick, rounded up for a sale and
    down for a buy, as the rail rounds it."""
    steps = price / TICK
    steps = math.ceil(steps - 1e-9) if side() == "sell" else math.floor(steps + 1e-9)
    return round(steps * TICK, 8)


def resting_argv(price, size):
    size_arg = ["--instrument", INSTRUMENT, "--size", units(size), "--order", "post-only"]
    if ACTION == "open":
        collateral = math.ceil(strike() * size * 100) / 100.0
        return ["open", *size_arg, "--max-collateral", "%.2f" % collateral, "--min-price", "%.4f" % price]
    return ["buy", *size_arg, "--max-price", "%.4f" % price]


def send(op, argv, price=None, size=None, mark=None):
    """Send one command under the next key and settle it in this run when it can."""
    key = bevo.key("om", bevo.SERVICE_ID, ORDER_TAG, int(S.get("n") or 0), op)
    S["fly"] = {"key": key, "op": op, "argv": argv, "price": price, "size": size, "mark": mark,
                "since": time.time()}
    settle()


def settle():
    """Run the command in flight to its end, under its own key: a rerun of one that already ran
    answers what it did, and one that may have traded is never sent again. True while it waits."""
    fly = S.get("fly")
    if not fly:
        return False
    fate, answer = derive(fly["key"], *fly["argv"])
    if fate in ("waiting", "unread"):
        if fate == "waiting" and time.time() - float(fly.get("since") or time.time()) > SIGN_WAIT:
            stop_fatal("unsigned")
        say("%s: %s; the same command goes again next run" % (fly["op"], answer))
        return True
    if fly["op"] == "rest" and fate == "done":
        report(answer)  # the part that filled at once, if any
        resting = answer.get("resting") if isinstance(answer.get("resting"), dict) else {}
        if resting.get("order_id"):
            S["rest_id"], S["rest_price"] = str(resting["order_id"]), fly["price"]
            S["last_rest_price"] = fly["price"]
    elif fly["op"] in ("rfq", "take") and fate == "done":
        report(answer)
        size = float(answer.get("filled_size") or 0)
        if answer.get("premium_usd") is not None and size:
            S["taken_usd"] = float(S.get("taken_usd") or 0) + float(answer["premium_usd"])
            S["taken_size"] = float(S.get("taken_size") or 0) + size
            S["fees_usd"] = float(S.get("fees_usd") or 0) + float(answer.get("fee_usd") or fee(size))
            if fly["op"] == "rfq":
                S["maker_size"] = float(S.get("maker_size") or 0) + size
        S.pop("quote", None)
    elif fly["op"] == "rfq" and fate == "refused":
        learn_quote(answer, fly)
    elif fly["op"] == "cancel" and (fate == "done" or (fate == "refused" and "nothing to cancel" in answer)):
        S.pop("rest_id", None)
        S.pop("rest_price", None)
    if fate == "unknown":
        say("%s: no clear answer came back for %s (%s); the account says what happened"
            % (fly["op"], fly["key"], answer))
    elif fate == "refused":
        say("%s: nothing traded (%s)" % (fly["op"], answer[:200] or "refused"))
    S["n"] = int(S.get("n") or 0) + 1
    S.pop("fly", None)
    return False


def stop_fatal(reason, detail=None):
    """Stop for good on something that will not change by itself: "key", "unsigned" or "no_wallet"."""
    say("stopped: %s%s" % (reason, " (%s)" % detail if detail else ""))
    resting = INSTRUMENT if S.get("rest_id") else None
    bevo.status("stopped")
    if reason == "key":
        tell_done("stopped_key", duty=NAME, option=INSTRUMENT, detail=detail, resting=resting)
    elif reason == "unsigned":
        tell_done("stopped_unsigned", duty=NAME, option=INSTRUMENT, resting=resting)
    else:
        tell_done("stopped_no_wallet", duty=NAME, option=INSTRUMENT, resting=resting)


def track_orders(account):
    """Line the state up with the orders the account shows. True when it cancelled a stray:
    the wallet is this duty's alone, so any order that is not the one it works is one an
    earlier order left behind, on this option or another."""
    orders = open_orders(account)
    if orders is None:
        return False
    ids = [str(o.get("orderId")) for o in orders]
    if S.get("rest_id") and S["rest_id"] not in ids:
        S.pop("rest_id", None)
        S.pop("rest_price", None)
    mine = [o for o in orders if str(o.get("instrument") or "").upper() == INSTRUMENT]
    if not S.get("rest_id") and mine and "started" in S and not STOP:
        S["rest_id"] = str(mine[0].get("orderId"))
        S["rest_price"] = float(mine[0].get("limitPricePerUnitUsd") or 0)
        S["last_rest_price"] = S["rest_price"]
    strays = [i for i in ids if STOP or i != S.get("rest_id")]
    if strays:
        send("cancel", ["cancel", "--order", strays[0]])
        return True
    return False


def cancel_resting():
    send("cancel", ["cancel", "--order", S["rest_id"]])


def calm(market, now):
    """False while the index has just moved fast against the order: it then rests nothing."""
    seen = [p for p in S.get("index") or [] if now - p[0] <= MOVE_WINDOW] + [[now, market["index"]]]
    S["index"] = seen
    against = 1 if is_call() == (side() == "sell") else -1
    ref = min(p[1] for p in seen) if against > 0 else max(p[1] for p in seen)
    if ref > 0 and against * (market["index"] - ref) / ref >= MOVE_PCT:
        S["calm_from"] = now + CALM_SECONDS
        S["index"] = [[now, market["index"]]]
        say("the index moved %.2f%% against the order; pausing" % (100 * abs(market["index"] - ref) / ref))
    return now >= float(S.get("calm_from") or 0)


def deposit(amount, key):
    """Its own wallet's USDC onto Derive by `derive.py deposit`, which works out PRIME's address
    (or the one whose first deposit opens it, never a second) and moves it there itself: first to
    its own wallet on Ethereum, then, run again under the same key once that has landed, on to
    Derive. "sent" once it is on its way to Derive, "bridging" while the first step lands,
    "unclear" when the run gave no clear answer (it may have filed: the same key goes again,
    never a new one), or "refused", said once, when nothing was filed."""
    code, found, why = skill("deposit", "--amount", ("%.2f" % amount).rstrip("0").rstrip("."),
                             "--idempotency-key", key)
    if code == 2:
        say("could not deposit on Derive: %s" % (why or found.get("card_line") or code))
        return "refused"
    if code != 0:
        say("its deposit's next step is unclear (%s); the same key goes again" % (why or code))
        return "unclear"
    return "bridging" if found.get("stage") in ("bridging", "waiting") else "sent"


READY = []  # this run has told the Butler it can trade


def ready():
    """Once a run, once it is working: a copy of it follows only a duty that said so. An older SDK
    has no `ready`, and then nothing is said."""
    if READY:
        return
    READY.append(True)
    tell = getattr(bevo, "ready", None)
    if tell:
        try:
            tell()
        except Exception as exc:  # noqa: BLE001 - never stops the duty
            say("ready not said: %s" % exc)


def report(answer):
    """A fill's `copy` report to the Butler: a doorbell that has it read the venue now (copy-watch),
    which is what copies of this duty follow, not this body. Skipped on an older SDK."""
    post = getattr(bevo, "copy_report", None)
    if post and isinstance(answer, dict) and isinstance(answer.get("copy"), dict):
        try:
            post(answer["copy"])
        except Exception as exc:  # noqa: BLE001 - never stops the duty
            say("copy report not sent: %s" % exc)


def set_up(account, now):
    """Its wallet's USDC onto Derive, then the start. True once it is working."""
    if "born" not in S:
        S["born"] = now
    free = float(account.get("freeForNewPutsUsd") or 0) if account.get("exists") else 0.0
    if free + 0.01 >= need_usd():
        start(account, now)
        return True
    pending = S.get("deposit_pending")
    if pending:
        stage = deposit(pending["amount"], pending["key"])
        if stage in ("sent", "refused"):
            S.pop("deposit_pending", None)
            S["deposit_at"] = now
        if stage != "refused":
            bevo.status("moving", amount=pending["amount"])
            return False
    if now - float(S.get("deposit_at") or 0) >= DEPOSIT_WAIT:
        try:
            cash = bevo.balance().cash_usd
        except bevo.BevoError:
            cash = None
        amount = math.floor(cash * 100) / 100 if cash is not None else 0
        n = int(S.get("deposits") or 0)
        key = bevo.key("om", bevo.SERVICE_ID, ORDER_TAG, "deposit", n)
        stage = deposit(amount, key) if amount >= MIN_DEPOSIT_USD else None
        if stage and stage != "refused":
            S["deposits"], S["deposit_at"] = n + 1, now
            if stage != "sent":
                S["deposit_pending"] = {"key": key, "amount": amount}
            bevo.status("moving", amount=amount)
            return False
        if amount >= MIN_DEPOSIT_USD:
            S["deposit_at"] = now  # tried: the next try is DEPOSIT_WAIT on
    if not S.get("deposits") and now - S["born"] >= UNFUNDED_AFTER and not S.get("unfunded_told"):
        S["unfunded_told"] = True
        tell("unfunded", duty=NAME, option=INSTRUMENT, need=cents(need_usd()))
    bevo.status("setting_up", free=round(free, 2), need=round(need_usd(), 2))
    return False


def start(account, now):
    S["started"] = now
    S["deadline"] = min(now + WORK_SECONDS, expiry() - EXPIRY_MARGIN)
    S["start_pos"] = held(account)
    S["told_filled"] = 0.0
    if ACTION == "close" and not S["start_pos"]:
        finish(account, absent=INSTRUMENT)
    until = datetime.datetime.fromtimestamp(S["deadline"], datetime.timezone.utc).strftime("%H:%M UTC")
    if side() == "sell":
        tell("started_sell", duty=NAME, option=INSTRUMENT, size=units(SIZE), worst=cents(WORST), until=until)
    else:
        tell("started_buy", duty=NAME, option=INSTRUMENT, size=units(SIZE), worst=cents(WORST), until=until)


def remaining(account):
    return floor_to(SIZE - filled(account), SIZE_STEP)


def report_fill(account):
    done = filled(account)
    if done > float(S.get("told_filled") or 0) + 1e-9 and done < SIZE - 1e-9:
        S["told_filled"] = done
        tell("progress", quiet=True, duty=NAME, option=INSTRUMENT, done=units(done), size=units(SIZE))


def price_fills(account):
    """Price what filled. A maker's quote or the book reports its own gross; whatever else
    the position shows filled on a resting order, at that order's own limit. Derive's
    entry price is no use here: it has the fee in it."""
    if "start_pos" not in S:
        return
    known = float(S.get("taken_size") or 0) + float(S.get("rested_size") or 0)
    extra = filled(account) - known
    if extra > 1e-9 and S.get("last_rest_price"):
        S["rested_usd"] = float(S.get("rested_usd") or 0) + extra * float(S["last_rest_price"])
        S["rested_size"] = float(S.get("rested_size") or 0) + extra
        S["fees_usd"] = float(S.get("fees_usd") or 0) + extra * MAKER_FEE_RATE * float(S.get("index_now") or 0)


def average(done):
    """The average price per contract before fees, or None when a fill cannot be priced."""
    size = float(S.get("taken_size") or 0) + float(S.get("rested_size") or 0)
    if done <= 0 or abs(size - done) > 1e-6:
        return None
    return (float(S.get("taken_usd") or 0) + float(S.get("rested_usd") or 0)) / size


def finish(account, absent=None, unmatched=None, stopped_at=None):
    """The receipt. Why it ended early, if it did: `absent` names the option it had nothing of
    to close, `unmatched` the worst price nobody met by the deadline, `stopped_at` when the
    owner stopped it."""
    price_fills(account)
    done = filled(account) if "start_pos" in S else 0.0
    bevo.status("done", filled=units(done), size=units(SIZE))
    if done <= 0:
        tell_done("nothing_filled", duty=NAME, option=INSTRUMENT, absent=absent, unmatched=unmatched,
                  stopped_at=stopped_at)
    avg = better = net = fill_now = None
    price = average(done)
    if price:
        # The rail reports a fill's gross to the cent, which on a small order is not exact.
        rough = float(S.get("taken_size") or 0) > 0 and 0.005 / done >= 0.01
        avg = ("~$" if rough else "$") + cents(price)
        if FILL_NOW:
            each = (price - FILL_NOW) if side() == "sell" else (FILL_NOW - price)
            # Filling at once is one taker order for all of it; count the fees each way.
            better, fill_now = signed(each), cents(FILL_NOW)
            net = signed(each * done + fee(done) - float(S.get("fees_usd") or 0))
    maker, rested = float(S.get("maker_size") or 0), float(S.get("rested_size") or 0)
    book = float(S.get("taken_size") or 0) - maker
    maker, rested, book = (units(n) if n > 1e-9 else None for n in (maker, rested, book))
    if side() == "sell":
        tell_done("sold", duty=NAME, option=INSTRUMENT, done=units(done), size=units(SIZE), avg=avg, better=better,
                  fill_now=fill_now, net=net, maker=maker, rested=rested, book=book, unmatched=unmatched,
                  stopped_at=stopped_at)
    tell_done("bought", duty=NAME, option=INSTRUMENT, done=units(done), size=units(SIZE), avg=avg, better=better,
              fill_now=fill_now, net=net, maker=maker, rested=rested, book=book, unmatched=unmatched,
              stopped_at=stopped_at)


def sweep(account, market):
    """At the deadline: pull what rests, ask the makers at WORST_PRICE, try the book, finish."""
    left = remaining(account)
    if S.get("rest_id"):
        cancel_resting()
        return
    if left < MIN_SIZE:
        finish(account)
    stage = int(S.get("sweep") or 0)
    S["sweep"] = stage + 1
    bevo.status("sweeping", filled=units(filled(account)), size=units(SIZE))
    # Nothing rests now, so a maker has only to beat the book; the book is taken right after.
    book = book_price(market)
    if stage == 0 and book is not None:
        price = max(WORST, book) if side() == "sell" else min(WORST, book)
    else:
        price = WORST
    argv = taker_argv(price, left)
    if stage >= 2 or not argv:
        finish(account, unmatched=cents(WORST))
    send("rfq" if stage == 0 else "take", argv + (["--order", "rfq"] if stage == 0 else []), price, left,
         market["mark"])


def work(account, market, now):
    price_fills(account)
    left = remaining(account)
    if left < MIN_SIZE:
        if S.get("rest_id"):
            cancel_resting()  # what is left of it is under the venue's minimum
            return
        finish(account)
    report_fill(account)
    if now >= S["deadline"]:
        sweep(account, market)
        return
    resting = bool(S.get("rest_id"))
    if not market["fresh"]:
        if resting:
            cancel_resting()
        bevo.status("paused", filled=units(filled(account)), size=units(SIZE))
        return
    # A fast move only stops resting: a maker's quote and the book are priced at this moment.
    still = calm(market, now)
    if not still and resting:
        cancel_resting()
        bevo.status("paused", filled=units(filled(account)), size=units(SIZE))
        return
    price, step = target(market, now)
    if still:
        bevo.status("working", filled=units(filled(account)), size=units(SIZE), price=round(price, 2))
    else:
        bevo.status("paused", filled=units(filled(account)), size=units(SIZE))
    book = book_price(market)
    edge = fee_edge(market, left)
    # The book is taken only when it nets more than resting at the target would.
    crosses = book is not None and (book >= price + edge if side() == "sell" else book <= price - edge)
    line = maker_price(market, price, left)
    due = step > int(S.get("rfq_step", -1))
    again = now - float(S.get("rfq_at") or 0) >= RFQ_GAP and (crosses or quote_fits(market, line, left, now))
    if (due or again) and int(S.get("rfqs") or 0) < MAX_RFQS:
        if resting:
            cancel_resting()
            return
        S["rfq_step"], S["rfqs"], S["rfq_at"] = step, int(S.get("rfqs") or 0) + 1, now
        argv = taker_argv(line, left) if line > 0 else None
        if argv:
            send("rfq", argv + ["--order", "rfq"], line, left, market["mark"])
        return
    if crosses:
        if resting:
            cancel_resting()
            return
        argv = taker_argv(price, left)
        if argv:
            send("take", argv, price, left)
        return
    if ACTION == "close" or not still:
        return
    rest_at = on_tick(price)
    # A book inside the target, but not by enough to take: rest one tick off it instead,
    # where a post-only order is allowed.
    if book is not None and side() == "sell" and rest_at <= book:
        rest_at = round(book + TICK, 8)
    elif book is not None and side() == "buy" and rest_at >= book:
        rest_at = round(book - TICK, 8)
    if rest_at <= 0:
        return
    if not resting:
        send("rest", resting_argv(rest_at, left), rest_at, left)
    elif abs(float(S.get("rest_price") or 0) - rest_at) > max(REPRICE_PCT * price, 1.5 * TICK):
        cancel_resting()


def run():
    """One minute: act, and act again on what that changed while there is time."""
    began = time.monotonic()
    for _ in range(MAX_CHAIN):
        n = int(S.get("n") or 0)
        act()
        if S.get("fly") or int(S.get("n") or 0) == n or time.monotonic() - began > CHAIN_SECONDS:
            return


def act():
    wallet = own_wallet()
    if wallet == "":
        stop_fatal("no_wallet")
    if not wallet:
        bevo.status("unreadable")
        return
    if S.get("fly") and settle():
        bevo.status("busy")
        return
    account = read_account()
    if account is None:
        bevo.status("unreadable")
        return
    now = time.time()
    # Before anything else: an order nobody is working cannot be left on the book.
    if track_orders(account):
        return
    if STOP:
        if open_orders(account) is None:
            bevo.status("unreadable")
            return
        finish(account, stopped_at=datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%H:%M UTC"))
    if "started" not in S and not set_up(account, now):
        return
    ready()
    market = read_market()
    if market is None:
        if S.get("rest_id") and now - float(S.get("market_at") or now) > STALE_SECONDS:
            cancel_resting()
        bevo.status("unreadable")
        return
    S["market_at"] = now
    S["index_now"] = market["index"]
    work(account, market, now)


if S.get("order") != ORDER_TAG:
    for name in list(S):
        S.pop(name)
    S["order"] = ORDER_TAG

PROBLEM = problem()
if PROBLEM and "started" not in S:
    tell("bad_settings", duty=NAME, problem=PROBLEM)
    bevo.status("paused_settings")

for tick in bevo.ticks():
    if PROBLEM and "started" not in S:
        bevo.status("paused_settings")
        bevo.fail("settings: %s" % PROBLEM)
        continue
    try:
        run()
    except Exception as exc:
        say("run skipped: %s" % exc)
