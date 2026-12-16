"""최근 24시간 BGSC 100만 개 이상 이동 목록을 report.txt로 저장 (점검용, 알림 안 보냄)"""
import os, time
import monitor as m

latest = int(m.rpc("eth_blockNumber", []), 16)
now_ts = m.block_time(hex(latest))
old_ts = m.block_time(hex(latest - 100_000))
per_block = (now_ts - old_ts) / 100_000
span = int(24 * 3600 / per_block)
start = latest - span
threshold = int(m.MIN_AMOUNT) * 10**m.DECIMALS
labels = m.load_labels()
rows = []
for s in range(start, latest + 1, 1000):
    e = min(s + 999, latest)
    for lg in m.get_logs(s, e):
        raw = int(lg["data"], 16) if lg["data"] not in ("0x", "") else 0
        if raw >= threshold:
            rows.append((int(lg["blockNumber"], 16), "0x" + lg["topics"][1][-40:].lower(),
                         "0x" + lg["topics"][2][-40:].lower(), raw / 10**m.DECIMALS, lg["transactionHash"]))
    time.sleep(0.2)
lines = [f"블록 {start:,}~{latest:,} (블록당 {per_block:.2f}초, 약 24시간), 100만 개 이상 이동 {len(rows)}건", ""]
for b, f, t, a, tx in rows:
    ts = now_ts - (latest - b) * per_block
    when = m.datetime.fromtimestamp(ts, m.KST).strftime("%m-%d %H:%M")
    lines.append(f"{when}  {a:>15,.0f}  {m.who(f, labels, {})} {m.short(f)} -> {m.who(t, labels, {})} {m.short(t)}  {tx}")
open(os.path.join(m.HERE, "report.txt"), "w", encoding="utf-8").write("\n".join(lines) + "\n")
print("\n".join(lines))
