"""각 공개 RPC가 긴 구간 조회를 허용하는지 점검 → rpc_check.txt"""
import time, monitor as m, backfill as b
latest = int(m.rpc("eth_blockNumber", []), 16)
burn = list(m.BURN_WALLETS)
out = []
for url in m.RPCS + ["https://bsc-mainnet.public.blastapi.io", "https://binance.llamarpc.com", "https://bsc.blockpi.network/v1/rpc/public", "https://rpc.ankr.com/bsc"]:
    for span in (5_000, 50_000, 200_000, 1_000_000):
        t = time.time()
        try:
            r = b.call(url, "eth_getLogs", [{"address": m.TOKEN, "fromBlock": hex(latest - span), "toBlock": hex(latest),
                                             "topics": [m.TRANSFER_TOPIC, None, [b.pad(x) for x in burn]]}])
            res = f"OK {len(r)}건"
        except Exception as e:
            res = "ERR " + str(e)[:120]
        out.append(f"{url} span={span:,} {time.time()-t:.1f}s {res}")
        time.sleep(1)
open("rpc_check.txt", "w").write("\n".join(out) + "\n")
print("\n".join(out))
