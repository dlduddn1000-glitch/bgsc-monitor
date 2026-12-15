"""
BGSC(BugsCoin) 대량 이동 감시 봇
- BNB 체인의 BGSC 토큰 전송(Transfer) 중 일정 수량 이상을 찾아 텔레그램으로 알림
- 거래소 입금/출금, 거래소 간 이동, 지갑 간 이동, 소각을 구분
- 외부 라이브러리 없이 파이썬 기본 기능만 사용 (GitHub Actions에서 무료 실행)
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# ───────── 설정 ─────────
TOKEN = "0xa4b68d48d7bc6f04420e8077e6f74bdef809dea3"   # BGSC 컨트랙트 (BNB 체인)
SYMBOL = "BGSC"
DECIMALS = 18
TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

MIN_AMOUNT = float(os.environ.get("MIN_AMOUNT", "1000000"))      # 알림 기준 수량 (기본 100만 개)
TG_TOKEN = os.environ.get("TG_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()
TEST_MODE = os.environ.get("TEST_MODE", "").lower() == "true"

# 무료 공개 RPC (앞에서부터 시도, 실패하면 다음 것으로)
DEFAULT_RPCS = [
    "https://bsc-rpc.publicnode.com",
    "https://bsc.drpc.org",
    "https://bsc.meowrpc.com",
    "https://1rpc.io/bnb",
    "https://bsc-dataseed.bnbchain.org",
]
RPCS = [u.strip() for u in os.environ.get("BSC_RPCS", "").split(",") if u.strip()] or DEFAULT_RPCS

CHUNK = 500              # 한 번에 조회할 블록 수
FIRST_RUN_BLOCKS = 1500  # 처음 실행할 때 거슬러 올라갈 블록 수 (약 10분 안팎)
MAX_BLOCKS = 40000       # 오래 멈췄다 재개할 때 한 번에 따라잡을 최대 블록 수
MAX_MESSAGES = 15        # 한 번 실행에 보낼 최대 개별 알림 수 (나머지는 요약)

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
LABEL_FILE = os.path.join(HERE, "exchanges.json")
KST = timezone(timedelta(hours=9))

ZERO = "0x0000000000000000000000000000000000000000"
DEAD = "0x000000000000000000000000000000000000dead"


# ───────── RPC ─────────
def _post(url, payload):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "bgsc-monitor/1.0"},
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)


def rpc(method, params):
    errors = []
    for url in RPCS:
        for attempt in range(2):
            try:
                data = _post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                if "error" in data:
                    raise RuntimeError(data["error"])
                return data["result"]
            except Exception as e:  # noqa: BLE001
                errors.append(f"{url}: {e}")
                time.sleep(1 + attempt)
    raise RuntimeError(f"{method} 실패\n" + "\n".join(errors[-5:]))


def get_logs(start, end):
    """start~end 블록의 BGSC 전송 기록. 범위가 너무 크다고 거절되면 반으로 나눠 다시 시도."""
    try:
        return rpc("eth_getLogs", [{
            "address": TOKEN,
            "fromBlock": hex(start),
            "toBlock": hex(end),
            "topics": [TRANSFER_TOPIC],
        }])
    except RuntimeError:
        if end - start < 20:
            raise
        mid = (start + end) // 2
        return get_logs(start, mid) + get_logs(mid + 1, end)


_block_time = {}
def block_time(num_hex):
    if num_hex not in _block_time:
        blk = rpc("eth_getBlockByNumber", [num_hex, False])
        _block_time[num_hex] = int(blk["timestamp"], 16)
    return _block_time[num_hex]


_is_contract = {}
def is_contract(addr):
    if addr not in _is_contract:
        try:
            code = rpc("eth_getCode", [addr, "latest"])
            _is_contract[addr] = code not in ("0x", "0x0", "")
        except RuntimeError:
            _is_contract[addr] = False
    return _is_contract[addr]


# ───────── 라벨 / 분류 ─────────
PENDING_WAIT = 8 * 60   # 지갑 간 이동은 이 시간(초) 동안 보류했다가, 거래소로 다시 넘어가면 '입금' 한 건으로 합침
MAX_DEPOSITS = 3000     # 기억해 둘 거래소 입금 주소 수


def load_labels():
    try:
        with open(LABEL_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    labels = {}
    for name, addrs in raw.items():
        if name.startswith("_"):
            continue
        for a in addrs:
            labels[a.lower()] = name
    return labels


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


_raw = _load_json(LABEL_FILE)
BURN_WALLETS = {a.lower(): n for a, n in _raw.get("_소각지갑", {}).items()}
WATCH = {a.lower(): n for a, n in _raw.get("_주요보유자", {}).items()}
WATCH.update(BURN_WALLETS)
# 소각 지갑에 BGSC를 보낸 적 있는 지갑 = 재단 관련 추정 (backfill.py가 과거 기록으로 만든 목록)
for a in _load_json(os.path.join(HERE, "foundation.json")):
    WATCH.setdefault(a.lower(), "재단 관련 추정(소각 지갑에 보낸 적 있음)")


def short(addr):
    return addr[:6] + "…" + addr[-4:]


def who(addr, labels, deposits):
    if addr == ZERO:
        return "발행 주소(0x0)"
    if addr == DEAD:
        return "소각 주소(dead)"
    if addr in labels:
        return f"🏦 {labels[addr]}"
    if addr in WATCH:
        return f"⭐ {WATCH[addr]}"
    if addr in deposits:
        return f"🏦 {deposits[addr]} 입금 주소"
    if is_contract(addr):
        return "📜 컨트랙트(DEX 풀·락업 등)"
    return "👛 개인 지갑"


def fmt_amount(x):
    return f"{x:,.0f}"


def process(events, labels, state, now):
    """이벤트를 분류해 보낼 알림 목록을 돌려줌. 입금 주소 학습·보류 처리 포함."""
    deposits = state.setdefault("deposits", {})
    pending = state.setdefault("pending", [])
    out = []

    def emit(ev, kind):
        if ev["from"] in WATCH and ev["to"] not in BURN_WALLETS:
            kind = "🚨 주요 보유자에서 나감\n" + kind
        elif ev["to"] in WATCH and ev["to"] not in BURN_WALLETS:
            kind = "⭐ 주요 보유자로 들어감\n" + kind
        ev["kind"] = kind
        ev["from_desc"] = who(ev["from"], labels, deposits)
        ev["to_desc"] = who(ev["to"], labels, deposits)
        out.append(ev)

    for ev in events:
        frm, to = ev["from"], ev["to"]
        fx = labels.get(frm) or deposits.get(frm)
        tx = labels.get(to) or deposits.get(to)

        if frm == ZERO:
            emit(ev, "🆕 신규 발행"); continue
        if to in (ZERO, DEAD):
            emit(ev, "🔥 소각"); continue
        if to in BURN_WALLETS:
            if frm not in labels and frm not in WATCH:
                WATCH[frm] = "재단 관련 추정(소각 지갑에 보낸 적 있음)"
                state.setdefault("foundation_new", []).append(frm)
            emit(ev, f"🔥 소각 지갑으로 입금 ({BURN_WALLETS[to]})"); continue

        # 이름 없는 주소 → 거래소 핫월렛 : 입금 주소에서 모으는 이동일 가능성이 큼
        if to in labels and frm not in labels:
            ex = labels[to]
            if deposits.get(frm) == ex:
                continue  # 이미 '입금'으로 알린 물량을 거래소가 모으는 것 → 알림 생략
            if not is_contract(frm):
                deposits[frm] = ex
                merged = [p for p in pending if p["to"] == frm]
                if merged:  # 보류 중이던 지갑 간 이동이 사실 거래소 입금이었음 → 한 건으로
                    for p in merged:
                        pending.remove(p)
                        emit(p, f"🔴 거래소 입금 ({ex}) — 매도 대기 가능성")
                    continue
            emit(ev, f"🔴 거래소 입금 ({ex}) — 매도 대기 가능성"); continue

        if fx and tx:
            if fx == tx:
                emit(ev, f"🔁 거래소 내부 이동 ({fx}, 콜드↔핫 등)")
            else:
                emit(ev, f"🔁 거래소 간 이동 ({fx} → {tx})")
            continue
        if tx:
            emit(ev, f"🔴 거래소 입금 ({tx}) — 매도 대기 가능성"); continue
        if fx:
            emit(ev, f"🟢 거래소 출금 ({fx}) — 개인 보관 가능성"); continue

        if frm in WATCH or to in WATCH:
            emit(ev, "↔️ 지갑 간 이동"); continue
        ev["seen"] = now
        pending.append(ev)  # 지갑 간 이동은 잠시 보류

    # 보류 시간이 지난 지갑 간 이동은 그대로 알림
    for p in list(pending):
        if now - p["seen"] >= PENDING_WAIT:
            pending.remove(p)
            emit(p, "↔️ 지갑 간 이동")

    while len(deposits) > MAX_DEPOSITS:
        deposits.pop(next(iter(deposits)))
    return out


# ───────── 텔레그램 ─────────
def send(text):
    if not TG_TOKEN:
        print("[텔레그램 설정 없음]\n" + text + "\n")
        return
    if not TG_CHAT_ID:
        raise RuntimeError("TG_CHAT_ID 미등록")
    data = urllib.parse.urlencode({
        "chat_id": TG_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, data=data, timeout=20) as r:
                if json.load(r).get("ok"):
                    print("텔레그램 전송 성공")
                    return
        except urllib.error.HTTPError as e:
            last = f"텔레그램 {e.code}: " + e.read().decode(errors="ignore")[:200]
            print(last)
            if attempt == 2:
                raise RuntimeError(last)
        except Exception as e:  # noqa: BLE001
            print("텔레그램 전송 오류:", e)
        time.sleep(2 + attempt * 2)
    raise RuntimeError("텔레그램 전송 실패 (토큰/채팅 ID 확인)")


def build_message(ev):
    t = datetime.fromtimestamp(ev["time"], KST).strftime("%m-%d %H:%M:%S")
    frm, to = ev["from"], ev["to"]
    link = lambda a: f'<a href="https://bscscan.com/address/{a}">{short(a)}</a>'  # noqa: E731
    return (
        f"🐛 <b>{SYMBOL} {fmt_amount(ev['amount'])}개 이동</b>\n"
        f"{ev['kind']}\n\n"
        f"보낸 곳: {ev['from_desc']} {link(frm)}\n"
        f"받는 곳: {ev['to_desc']} {link(to)}\n"
        f"시각: {t} (KST)\n"
        f'<a href="https://bscscan.com/tx/{ev["tx"]}">트랜잭션 보기</a>'
    )


# ───────── 상태 저장 ─────────
def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


# ───────── 메인 ─────────
def main():
    labels = load_labels()
    state = load_state()
    for a in state.get("foundation_new", []):
        WATCH.setdefault(a, "재단 관련 추정(소각 지갑에 보낸 적 있음)")
    latest = int(rpc("eth_blockNumber", []), 16)
    end = latest - 3  # 재정렬 대비 몇 블록 여유

    last = state.get("last_block")
    start = (last + 1) if last else end - FIRST_RUN_BLOCKS
    skipped = 0
    if end - start > MAX_BLOCKS:
        skipped = end - MAX_BLOCKS - start
        start = end - MAX_BLOCKS

    if TEST_MODE or (last is None and TG_TOKEN):
        send(f"✅ {SYMBOL} 감시 봇 연결 성공\n기준: {fmt_amount(MIN_AMOUNT)}개 이상\n현재 블록: {latest:,}")

    if not TG_TOKEN:
        print("TG_TOKEN 미등록: 상태 저장 안 함")
        return

    if start > end:
        print("새 블록 없음")
        return


    threshold = int(MIN_AMOUNT) * 10**DECIMALS
    events = []
    for s in range(start, end + 1, CHUNK):
        e = min(s + CHUNK - 1, end)
        for lg in get_logs(s, e):
            if lg.get("removed"):
                continue
            raw = int(lg["data"], 16) if lg["data"] not in ("0x", "") else 0
            if raw < threshold:
                continue
            events.append({
                "from": "0x" + lg["topics"][1][-40:].lower(),
                "to": "0x" + lg["topics"][2][-40:].lower(),
                "amount": raw / 10**DECIMALS,
                "tx": lg["transactionHash"],
                "block": lg["blockNumber"],
                "idx": int(lg.get("logIndex", "0x0"), 16),
            })

    print(f"블록 {start:,}~{end:,} 확인, 대량 이동 {len(events)}건")

    events.sort(key=lambda x: (int(x["block"], 16), x["idx"]))
    alerts = process(events, labels, state, int(time.time()))
    alerts.sort(key=lambda x: x["amount"], reverse=True)
    shown, rest = alerts[:MAX_MESSAGES], alerts[MAX_MESSAGES:]
    for ev in sorted(shown, key=lambda x: (int(x["block"], 16), x["idx"])):
        ev["time"] = block_time(ev["block"])
        send(build_message(ev))
    if rest:
        total = sum(x["amount"] for x in rest)
        send(f"…외 {len(rest)}건 더 있음 (합계 {fmt_amount(total)} {SYMBOL})")
    if skipped:
        send(f"⚠️ 봇이 한동안 멈춰 있어서 약 {skipped:,}개 블록은 건너뛰었어요.")

    state["last_block"] = end
    state["updated_kst"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
    save_state(state)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        msg = str(e).replace(TG_TOKEN, "***") if TG_TOKEN else str(e)
        print("오류:", msg)
        with open(os.path.join(HERE, "last_error.txt"), "w", encoding="utf-8") as f:
            f.write(datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S") + "\n" + msg + "\n"
                    + f"TG_TOKEN 길이={len(TG_TOKEN)}, TG_CHAT_ID 길이={len(TG_CHAT_ID)}\n")
        sys.exit(1)
