"""Cảnh báo dev ra coin mới: từng tín hiệu, con trỏ không báo trùng, giao dịch mẫu tổng hợp (pump.fun create / migrate)."""
import json
import sqlite3
from pathlib import Path

from tracer.alerts import (PUMPFUN, AlertChecker, alert_rules, analyze_tx, append_csv, append_run_log, build_watch,
                           inject_alert_nodes, log_instructions, network_from_results, apply_alert_borders, CSV_COLS)
from tracer.flags import load_rules
from tracer.labels import Label, LabelBook

FIX = Path(__file__).parent / "fixtures"
WSOL = "So11111111111111111111111111111111111111112"
TOK = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
PSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
RAY4 = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
DLMM = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
NOW = 1_800_000_000


def A(i):
    return ("Q%03d" % i).replace("0", "z") + "x" * 40


MINT = A(900)
DEV = A(0)


def tx(wallet, logs, t=NOW, pre=10_000_000_000, post=10_000_000_000, tok_pre=(), tok_post=(), inner=(), outer=(), signer=True):
    return {"blockTime": t, "slot": 1, "meta": {"err": None, "logMessages": logs, "preBalances": [pre], "postBalances": [post],
            "preTokenBalances": list(tok_pre), "postTokenBalances": list(tok_post),
            "innerInstructions": [{"index": 0, "instructions": list(inner)}] if inner else []},
            "transaction": {"signatures": ["x"], "message": {"accountKeys": [{"pubkey": wallet, "signer": signer}],
                                                              "instructions": list(outer)}}}


def tb(owner, mint, amt, idx=0):
    return {"accountIndex": idx, "owner": owner, "mint": mint, "uiTokenAmount": {"uiAmountString": str(amt), "decimals": 6}}


def inv(pid, *names):
    return [f"Program {pid} invoke [1]"] + [f"Program log: Instruction: {n}" for n in names] + [f"Program {pid} success"]


def buy_tx(wallet, mint=MINT, t=NOW, sol=1.0):
    return tx(wallet, inv(PUMPFUN, "Buy"), t, pre=10_000_000_000, post=10_000_000_000 - int(sol * 1e9),
              tok_pre=[], tok_post=[tb(wallet, mint, 1000)])


def sys_out(src, dst, sol, t=NOW):
    ins = {"program": "system", "programId": "11111111111111111111111111111111",
           "parsed": {"type": "transfer", "info": {"source": src, "destination": dst, "lamports": int(sol * 1e9)}}}
    return tx(src, [], t, outer=[ins])


class FakeRpc:
    def __init__(self, sigs=None, txs=None, prev=None):
        self.sigs = sigs or {}   # addr -> [ {signature, blockTime} newest first ]
        self.txs = txs or {}
        self.prev = prev or {}   # addr -> có giao dịch trước không
        self.calls = 0

    def get_signatures(self, address, before=None, until=None, limit=1000):
        self.calls += 1
        if limit == 1 and before:
            return [{"signature": "old"}] if self.prev.get(address) else []
        lst = self.sigs.get(address, [])
        if until:
            out = []
            for s in lst:
                if s["signature"] == until:
                    break
                out.append(s)
            return out
        return lst[:limit]

    def get_transactions(self, sigs):
        self.calls += 1
        return [self.txs.get(s) for s in sigs]


def net(nodes=(), splits=()):
    return {"nodes": {a: {"seeds": [DEV], "path": [DEV, a], "type": "wallet", "stop_reason": "", "label": ""} for a in nodes},
            "splits": list(splits)}


def checker(n=None, rpc=None, rules=None, now=NOW):
    conn = sqlite3.connect(":memory:")
    return AlertChecker(conn, rpc or FakeRpc(), alert_rules(rules or load_rules(None)), n or net(),
                        LabelBook({}, {}), {DEV: {"label": "Dev X"}}, log=lambda *a: None, now=now)


# ---------------- phân tích giao dịch ----------------
def test_mint_create_initialize_mint_signed_by_wallet():
    ins = {"programId": TOK, "program": "spl-token", "parsed": {"type": "initializeMint2", "info": {"mint": MINT}}}
    r = analyze_tx(tx(DEV, inv(PUMPFUN, "Create"), inner=[ins]), DEV)
    assert r["creates"] == [MINT]
    assert analyze_tx(tx(DEV, inv(PUMPFUN, "Create"), inner=[ins], signer=False), DEV)["creates"] == [], "phải là ví ký"


def test_synthetic_pumpfun_create_fixture():
    t = json.loads((FIX / "synthetic_pumpfun_create.json").read_text(encoding="utf-8"))
    fp = t["transaction"]["message"]["accountKeys"][0]["pubkey"]
    assert any(p == PUMPFUN and n in ("create", "createv2") for p, n, _ in log_instructions(t["meta"]["logMessages"]))
    r = analyze_tx(t, fp)
    assert r["creates"] and r["creates"][0].endswith("pump") and not r["pools"]


def test_synthetic_pumpfun_migration_creates_pumpswap_pool():
    t = json.loads((FIX / "synthetic_pumpfun_migrate_pool.json").read_text(encoding="utf-8"))
    signer = next(k["pubkey"] for k in t["transaction"]["message"]["accountKeys"] if k["signer"])
    pools = analyze_tx(t, signer)["pools"]
    assert ("PumpSwap", "createpool") in [(d, n) for d, n, _ in pools]
    assert any(d == "pump.fun" and n.startswith("migrat") for d, n, _ in pools)
    assert analyze_tx(t, signer)["creates"] == []


def test_synthetic_sell_tx_is_not_create_pool_or_buy():
    t = json.loads((FIX / "synthetic_pumpfun_tx.json").read_text(encoding="utf-8"))
    t = t.get("result", t)
    w = t["transaction"]["message"]["accountKeys"][0]["pubkey"]
    r = analyze_tx(t, w)
    assert not r["creates"] and not r["pools"] and not r["buys"]


def test_pool_create_variants():
    assert analyze_tx(tx(DEV, [f"Program {RAY4} invoke [1]", "Program log: initialize2: InitializeInstruction2 {}",
                               f"Program {RAY4} success"]), DEV)["pools"][0][:2] == ("Raydium AMM v4", "initialize2")
    assert analyze_tx(tx(DEV, inv(DLMM, "InitializeLbPair")), DEV)["pools"][0][0] == "Meteora DLMM"
    r = analyze_tx(tx(DEV, inv(DLMM, "AddLiquidityByStrategy")), DEV)
    assert not r["pools"] and r["lp_info"], "v7: thêm thanh khoản DLMM = thông tin, không phải ra mắt pool"
    assert not analyze_tx(tx(DEV, inv(DLMM, "Swap")), DEV)["pools"], "swap không phải tạo pool"
    assert not analyze_tx(tx(DEV, inv(PUMPFUN, "Buy")), DEV)["pools"]


def test_buy_detected_only_with_dex_and_sol_spent():
    assert analyze_tx(buy_tx(A(1)), A(1))["buys"] == [(MINT, 1.0)]
    # nhận token miễn phí (không tiêu SOL) -> không phải mua
    t = tx(A(1), inv(PUMPFUN, "Buy"), tok_post=[tb(A(1), MINT, 5)])
    assert analyze_tx(t, A(1))["buys"] == []


# ---------------- tín hiệu ----------------
def test_signal_token_create_and_pool_red():
    ins = {"programId": TOK, "program": "spl-token", "parsed": {"type": "initializeMint", "info": {"mint": MINT}}}
    c = checker()
    c.check_wallet(DEV, [("s1", tx(DEV, inv(PUMPFUN, "Create"), inner=[ins])), ("s2", tx(DEV, inv(PSWAP, "CreatePool"),
                                                                                         tok_post=[tb(A(5), MINT, 1)]))])
    sig = {(r["signal"], r["level"]) for r in c.new}
    assert ("token_create", "red") in sig and ("pool_create", "red") in sig
    assert next(r for r in c.new if r["signal"] == "token_create")["mint"] == MINT


def test_signal_early_buy_and_strong_two_wallets():
    w1, w2 = A(1), A(2)
    # token tạo lúc NOW, ví mạng lưới mua sau 3 và 8 phút; 1 ví mua sau 30 phút (không sớm)
    rpc = FakeRpc(sigs={MINT: [{"signature": "m0", "blockTime": NOW}]})
    c = checker(net([w1, w2, A(3)]), rpc)
    c.check_wallet(w1, [("b1", buy_tx(w1, t=NOW + 180))])
    c.check_wallet(w2, [("b2", buy_tx(w2, t=NOW + 480))])
    c.check_wallet(A(3), [("b3", buy_tx(A(3), t=NOW + 1800))])
    c.group_signals()
    eb = [r for r in c.new if r["signal"] == "early_buy"]
    assert {r["wallet"] for r in eb} == {w1, w2}
    assert all(r["strong"] for r in eb), ">= 2 ví mạng lưới mua sớm cùng token = MẠNH"


def test_early_buy_single_wallet_not_strong_and_old_token_paging_stops():
    pages = [{"signature": f"p{i}", "blockTime": NOW - 5000 - i} for i in range(1000)]
    rpc = FakeRpc(sigs={MINT: pages})
    c = checker(net([A(1)]), rpc)
    c.check_wallet(A(1), [("b1", buy_tx(A(1), t=NOW))])
    c.group_signals()
    assert not [r for r in c.new if r["signal"] == "early_buy"], "token cũ -> không phải mua sớm"
    rpc2 = FakeRpc(sigs={MINT: [{"signature": "m", "blockTime": NOW - 60}]})
    c2 = checker(net([A(1)]), rpc2)
    c2.check_wallet(A(1), [("b1", buy_tx(A(1), t=NOW))])
    c2.group_signals()
    eb = [r for r in c2.new if r["signal"] == "early_buy"]
    assert len(eb) == 1 and not eb[0]["strong"]


def test_signal_new_wallet_funded_orange_and_added_to_map():
    fresh, old = A(50), A(51)
    rpc = FakeRpc(prev={old: True})
    c = checker(net([A(1)]), rpc)
    c.check_wallet(A(1), [("f1", sys_out(A(1), fresh, 2.5)), ("f2", sys_out(A(1), old, 3)), ("f3", sys_out(A(1), A(52), 0.5))])
    nw = [r for r in c.new if r["signal"] == "new_wallet"]
    assert len(nw) == 1 and nw[0]["wallet"] == fresh and nw[0]["level"] == "orange" and nw[0]["sol"] == 2.5
    assert nw[0]["path"].endswith(f"{A(1)} → {fresh}")
    rows = c.c.execute("SELECT address, seed, sender, sol, sig, time FROM alert_nodes").fetchall()
    assert rows == [(fresh, DEV, A(1), 2.5, "f1", NOW)]
    payload = {"meta": {"seed_info": {"address": DEV}}, "nodes": [
        {"id": DEV, "depth": 0, "paths": [[DEV]], "depth_by_seed": {DEV: 0}},
        {"id": A(1), "depth": 1, "paths": [[DEV, A(1)]], "depth_by_seed": {DEV: 1}}], "edges": []}
    assert inject_alert_nodes(payload, rows, {}) == 1 and inject_alert_nodes(payload, rows, {}) == 0
    n = payload["nodes"][-1]
    assert n["id"] == fresh and n["depth"] == 2 and payload["edges"][0]["from"] == A(1)


def test_signal_consolidation_three_wallets_in_60_min():
    dst = A(70)
    c = checker(net([A(1), A(2), A(3), A(4)]))
    c.check_wallet(A(1), [("c1", sys_out(A(1), dst, 1, NOW))])
    c.check_wallet(A(2), [("c2", sys_out(A(2), dst, 1, NOW + 1200))])
    c.group_signals()
    assert not [r for r in c.new if r["signal"] == "consolidation"], "mới 2 ví"
    c.check_wallet(A(3), [("c3", sys_out(A(3), dst, 1, NOW + 3000))])
    c.group_signals()
    co = [r for r in c.new if r["signal"] == "consolidation"]
    assert len(co) == 1 and co[0]["wallet"] == dst and co[0]["level"] == "orange"
    c.group_signals()
    assert len([r for r in c.new if r["signal"] == "consolidation"]) == 1, "không báo trùng"


def test_consolidation_outside_window_not_alerted():
    dst = A(71)
    c = checker(net([A(1), A(2), A(3)]))
    for i, w in enumerate([A(1), A(2), A(3)]):
        c.check_wallet(w, [(f"k{i}", sys_out(w, dst, 1, NOW + i * 2400))])
    c.group_signals()
    assert not [r for r in c.new if r["signal"] == "consolidation"]


def test_signal_split_then_buy_red_strong():
    r1, r2, r3 = A(11), A(12), A(13)
    splits = [{"id": "S:1", "sender": A(10), "dsts": [r1, r2, r3, A(14), A(15)], "seed": DEV}]
    rpc = FakeRpc(sigs={MINT: [{"signature": "m", "blockTime": NOW - 86400}]})
    c = checker(net([A(10), r1, r2, r3], splits), rpc)
    c.check_wallet(r1, [("x1", buy_tx(r1))])
    c.group_signals()
    assert not [r for r in c.new if r["signal"] == "split_then_buy"]
    c.check_wallet(r2, [("x2", buy_tx(r2, t=NOW + 50))])
    c.group_signals()
    sb = [r for r in c.new if r["signal"] == "split_then_buy"]
    assert len(sb) == 1 and sb[0]["level"] == "red" and sb[0]["strong"] and sb[0]["mint"] == MINT


def test_reactivated_alert_reuses_idle_days():
    rules = load_rules(None)
    rules["reactivated"]["idle_days"] = 30
    rpc = FakeRpc()
    c = checker(net([A(1)]), rpc, rules)
    c.check_wallet(A(1), [("r1", sys_out(A(1), A(2), 0.01, NOW))], prev_time=NOW - 31 * 86400)
    c.check_wallet(A(1), [("r2", sys_out(A(1), A(2), 0.01, NOW))], prev_time=NOW - 5 * 86400)
    assert [r["signal"] for r in c.new] == ["reactivated"]


# ---------------- con trỏ / không báo trùng ----------------
def test_cursor_only_new_txs_and_no_duplicate_alerts():
    ins = {"programId": TOK, "program": "spl-token", "parsed": {"type": "initializeMint", "info": {"mint": MINT}}}
    create = tx(DEV, inv(PUMPFUN, "Create"), t=NOW - 60, inner=[ins])
    rpc = FakeRpc(sigs={DEV: [{"signature": "s1", "blockTime": NOW - 60}]}, txs={"s1": create})
    conn = sqlite3.connect(":memory:")
    ar = alert_rules(load_rules(None))
    mk = lambda: AlertChecker(conn, rpc, ar, net(), LabelBook({}, {}), {DEV: {"label": "Dev"}}, log=lambda *a: None, now=NOW)
    c1 = mk()
    c1.run({DEV: "ví dev"})
    assert [r["signal"] for r in c1.new] == ["token_create"]
    calls = rpc.calls
    c2 = mk()
    c2.run({DEV: "ví dev"})
    assert c2.new == [] and c2.new_txs == 0, "không có giao dịch mới -> không tải, không báo lại"
    assert rpc.calls - calls == 1, "chỉ 1 lượt getSignatures(until=con trỏ)"
    # giao dịch mới xuất hiện -> chỉ tải giao dịch đó
    rpc.sigs[DEV] = [{"signature": "s2", "blockTime": NOW}] + rpc.sigs[DEV]
    rpc.txs["s2"] = tx(DEV, inv(PSWAP, "CreatePool"), t=NOW, tok_post=[tb(A(5), MINT, 1)])
    c3 = mk()
    c3.run({DEV: "ví dev"})
    assert [r["signal"] for r in c3.new] == ["pool_create"] and c3.new_txs == 1
    # bỏ con trỏ (giả lập chạy lại toàn bộ): giao dịch cũ không được báo lại nhờ khoá chữ ký + tín hiệu
    conn.execute("DELETE FROM alert_cursor")
    c4 = mk()
    c4.run({DEV: "ví dev"})
    assert c4.new == []


def test_first_check_only_lookback_window():
    rpc = FakeRpc(sigs={DEV: [{"signature": "n", "blockTime": NOW - 3600}, {"signature": "o", "blockTime": NOW - 5 * 86400}]},
                  txs={"n": sys_out(DEV, A(2), 0.01, NOW - 3600), "o": sys_out(DEV, A(2), 0.01, NOW - 5 * 86400)})
    c = checker(rpc=rpc)
    c.check_wallet(DEV)
    assert c.new_txs == 1, "lần đầu chỉ xét 24 giờ qua"


# ---------------- danh sách theo dõi ----------------
def test_build_watch_sources_and_exclusions(tmp_path):
    fc = tmp_path / "flags_current.csv"
    fc.write_text("address,label,level,source,rules,reason,date,solscan\n"
                  f"{A(1)},,red,luật,x,y,d,s\n{A(2)},,orange,luật,x,y,d,s\n{A(3)},,yellow,luật,x,y,d,s\n"
                  f"{A(4)},,red,luật,x,y,d,s\n", encoding="utf-8")
    wt = tmp_path / "watch.txt"
    wt.write_text(f"{A(5)}  # tay\n", encoding="utf-8")
    n = {"nodes": {A(4): {"seeds": [DEV], "excluded": True}}, "splits": [{"id": "s", "sender": A(1), "dsts": [A(8)]}]}
    lb = LabelBook({A(6): Label("Binance", "cex", "Binance")}, {})
    w = build_watch([DEV], fc, wt, {A(6): {"level": "red"}, A(7): {"level": "orange"}, A(2): {"level": "ignore"}}, n, lb)
    assert set(w) == {DEV, A(1), A(5), A(7), A(8)}, "loại vàng, hub/dịch vụ, ví sàn, ignore"


# ---------------- xuất CSV ----------------
def test_alerts_csv_append_and_run_log(tmp_path):
    p = tmp_path / "alerts.csv"
    row = {"time": "2026-10-10 20:00:00", "level": "red", "signal_name": "Tạo token mới", "wallet": DEV, "mint": MINT,
           "sol": "", "origin": "Dev X", "path": DEV, "solscan": "https://solscan.io/tx/s", "strong": True, "note": "", "sig": "s"}
    append_csv(p, [row])
    append_csv(p, [dict(row, strong=False, sig="t")])
    import csv
    rows = list(csv.reader(p.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0] == CSV_COLS and len(rows) == 3 and rows[1][1] == "Đỏ" and rows[1][9] == "mạnh" and rows[2][9] == ""
    rl = append_run_log(tmp_path / "run_log.csv", "2", 10, 1, 0, "x")
    append_run_log(rl, "1", 12, 0, 2, "y")
    r = list(csv.reader(rl.read_text(encoding="utf-8-sig").splitlines()))
    assert r[0][:5] == ["thoi_gian_utc7", "lua_chon", "so_vi", "so_canh_bao_moi", "so_loi"] and r[2][1:5] == ["1", "12", "0", "2"]


def test_alert_borders_and_network():
    res = [{"meta": {"seed_info": {"address": DEV}}, "nodes": [
        {"id": DEV, "type": "seed", "paths": [[DEV]]}, {"id": A(1), "type": "wallet", "paths": [[DEV, A(1)]],
         "splits": [{"start": 1, "dsts": [A(2), A(3)]}]}, {"id": A(9), "type": "wallet", "stop_reason": "hub"}]}]
    n = network_from_results(res)
    assert n["nodes"][A(9)]["excluded"] and n["splits"][0]["sender"] == A(1)
    p = {"nodes": [{"id": A(1), "vis": {"color": {"border": "#000"}, "borderWidth": 1, "title": "t"}}]}
    apply_alert_borders(p, [{"wallet": A(1), "signal_name": "Tạo token mới", "strong": False, "time": "x"}])
    assert p["nodes"][0]["vis"]["color"]["border"] == "#e64980" and "🔔" in p["nodes"][0]["vis"]["title"]
