"""
한 번만 돌리는 과거 기록 조회:
소각 지갑으로 BGSC를 보낸 적 있는 지갑을 모두 찾아 foundation.json에 저장.
(monitor.py가 이 지갑들을 '재단 관련 추정'으로 표시)
"""
import json
import os
import time

import monitor as m

START_BLOCK = 41_000_000      # BGSC 출시(2024-08-23) 이전
MIN_TOKENS = 100_000          # 이보다 적게 보낸 지갑은 무시 (아무나 소량 보내는 경우 제외)
OUT = os.path.join(m.HERE, "foundation.json")


def pad(addr):
    return "0x" + "0" * 24 + addr[2:].lower()


def call(url, method, params):
    data = m._post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["result"]


def main():
    burn = list(m.BURN_WALLETS)
    labels = m.load_labels()
    rpcs = m.RPCS
    latest = int(m.rpc("eth_blockNumber", []), 16)
    senders = {}
    cur, chunk, i, fails = START_BLOCK, 100_000, 0, 0
    t0 = time.time()
    while cur <= latest:
        end = min(cur + chunk - 1, latest)
        url = rpcs[i % len(rpcs)]
        try:
            logs = call(url, "eth_getLogs", [{
                "address": m.TOKEN, "fromBlock": hex(cur), "toBlock": hex(end),
                "topics": [m.TRANSFER_TOPIC, None, [pad(b) for b in burn]],
            }])
        except Exception as e:  # noqa: BLE001
            fails += 1
            i += 1
            if fails % 5 == 0:
                chunk = max(1_000, chunk // 2)
            if fails > 1500:
                raise RuntimeError(f"조회 실패가 너무 많음: {e}")
            time.sleep(15 if "403" in str(e) or "429" in str(e) else 1)
            continue
        for lg in logs:
            frm = "0x" + lg["topics"][1][-40:].lower()
            amt = int(lg["data"], 16) / 10**m.DECIMALS
            s = senders.setdefault(frm, {"total": 0, "count": 0})
            s["total"] += amt
            s["count"] += 1
        cur = end + 1
        chunk = min(200_000, int(chunk * 1.2))
        time.sleep(0.6)
        if time.time() - t0 > 170 * 60:
            print("시간 초과 직전, 여기까지 저장")
            break

    result = {
        a: {"total": round(v["total"]), "count": v["count"]}
        for a, v in sorted(senders.items(), key=lambda x: -x[1]["total"])
        if v["total"] >= MIN_TOKENS and a not in labels and a not in (m.ZERO,)
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"완료: 블록 {START_BLOCK:,}~{cur - 1:,}, 보낸 지갑 {len(senders)}곳 중 {len(result)}곳 저장")

    total = sum(v["total"] for v in result.values())
    lines = [f"🔍 소각 지갑 과거 기록 조회 완료\n재단 관련 추정 지갑 {len(result)}곳 등록 (총 {total:,.0f} BGSC 보냄)\n"]
    for a, v in list(result.items())[:10]:
        lines.append(f'<a href="https://bscscan.com/address/{a}">{m.short(a)}</a> — {v["total"]:,.0f}개 ({v["count"]}회)')
    m.send("\n".join(lines))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        with open(os.path.join(m.HERE, "backfill_error.txt"), "w", encoding="utf-8") as f:
            f.write(str(e)[:2000])
        raise
