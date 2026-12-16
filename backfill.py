"""
소각 지갑으로 BGSC를 보낸 적 있는 지갑을 과거 기록에서 모두 찾아 foundation.json에 저장.
공개 노드(publicnode)는 한 번에 1만 블록까지만 조회돼서 여러 번 나눠 돌림 (진행 위치를 저장해 이어서 실행).
"""
import json
import os
import time

import monitor as m

URL = "https://bsc-rpc.publicnode.com"
START_BLOCK = 41_000_000      # BGSC 출시(2024-08-23) 이전
STEP = 10_000                 # 노드 최대 조회 범위
MIN_TOKENS = 100_000
RUN_LIMIT = 150 * 60          # 한 번 실행 최대 시간(초)
OUT = os.path.join(m.HERE, "foundation.json")
PROG = os.path.join(m.HERE, "backfill_progress.json")


def pad(addr):
    return "0x" + "0" * 24 + addr[2:].lower()


def call(url, method, params):
    data = m._post(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["result"]


def main():
    prog = m._load_json(PROG) or {"next": START_BLOCK, "senders": {}, "done": False}
    if prog.get("done"):
        print("이미 완료됨")
        return
    burn = [pad(b) for b in m.BURN_WALLETS]
    latest = int(call(URL, "eth_blockNumber", []), 16)
    cur, senders = prog["next"], prog["senders"]
    t0, fails = time.time(), 0
    while cur <= latest and time.time() - t0 < RUN_LIMIT:
        end = min(cur + STEP - 1, latest)
        try:
            logs = call(URL, "eth_getLogs", [{
                "address": m.TOKEN, "fromBlock": hex(cur), "toBlock": hex(end),
                "topics": [m.TRANSFER_TOPIC, None, burn],
            }])
        except Exception as e:  # noqa: BLE001
            fails += 1
            print("오류", cur, e)
            time.sleep(30 if ("403" in str(e) or "429" in str(e)) else 3)
            continue
        for lg in logs:
            frm = "0x" + lg["topics"][1][-40:].lower()
            s = senders.setdefault(frm, [0, 0])
            s[0] += int(lg["data"], 16) / 10**m.DECIMALS
            s[1] += 1
        cur = end + 1
        time.sleep(0.3)

    prog["next"], prog["senders"] = cur, senders
    labels = m.load_labels()
    result = {a: {"total": round(v[0]), "count": v[1]}
              for a, v in sorted(senders.items(), key=lambda x: -x[1][0])
              if v[0] >= MIN_TOKENS and a not in labels}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    pct = (cur - START_BLOCK) / max(1, latest - START_BLOCK) * 100
    print(f"진행 {pct:.1f}% (블록 {cur:,}/{latest:,}), 오류 {fails}회, 찾은 지갑 {len(result)}곳")

    if cur > latest:
        prog["done"] = True
        total = sum(v["total"] for v in result.values())
        lines = [f"🔍 소각 지갑 과거 기록 조회 완료\n재단 관련 추정 지갑 {len(result)}곳 등록 (총 {total:,.0f} BGSC 보냄)\n"]
        for a, v in list(result.items())[:10]:
            lines.append(f'<a href="https://bscscan.com/address/{a}">{m.short(a)}</a> — {v["total"]:,.0f}개 ({v["count"]}회)')
        m.send("\n".join(lines))
    with open(PROG, "w", encoding="utf-8") as f:
        json.dump(prog, f)


if __name__ == "__main__":
    main()
