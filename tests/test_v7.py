"""v7: dữ liệu mẫu (đã ẩn danh) làm mốc hồi quy + test đơn vị cho từng thay đổi."""
import json
import sqlite3
import time
from pathlib import Path

import pytest

from tracer.alerts import (DEFAULT_ALERTS, AlertChecker, alert_rules, analyze_tx, csv_to_rows,
                           is_launch, sync_csv)
from tracer.engine import GraphBuilder, Params
from tracer.flags import _hit, global_rule_hits, load_rules, resolve
from tracer.labels import Label, LabelBook
from tracer.parser import Transfer
from tests.test_alerts import (DEV, MINT, PUMPFUN, TOK, A, FakeRpc, buy_tx, inv, net, tx)

ROOT = Path(__file__).resolve().parents[1]
CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
SYS = "11111111111111111111111111111111"
CLMM = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"
CPMM = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
PSWAP = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
DAMM2 = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG"
DLMM = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
NOW = 1_800_000_000


def W(i):
    return ("W%03d" % i) + "x" * 40


def T(src, dst, amt, sig, t=1700000000):
    return Transfer(sig, "0", src, dst, amt, "SOL", t)


# =============================================================== 1. gói cập nhật an toàn, run_log, dọn trùng
def test_ensure_user_files_never_overwrites(tmp_path):
    import trace as tr
    (tmp_path / "data").mkdir()
    for rel in tr.USER_FILES:
        p = tmp_path / rel
        p.with_name(p.stem + ".example" + p.suffix).write_text("MẪU", encoding="utf-8")
    (tmp_path / "flags.csv").write_text("CỦA TÔI", encoding="utf-8")
    made = tr.ensure_user_files(tmp_path)
    assert "flags.csv" not in made and (tmp_path / "flags.csv").read_text(encoding="utf-8") == "CỦA TÔI"
    assert set(made) == set(tr.USER_FILES) - {"flags.csv"}
    assert (tmp_path / "watch.txt").read_text(encoding="utf-8") == "MẪU"
    assert tr.ensure_user_files(tmp_path) == []


def test_every_user_file_has_example_in_repo():
    import trace as tr
    for rel in tr.USER_FILES:
        p = ROOT / rel
        assert p.with_name(p.stem + ".example" + p.suffix).exists(), rel


# =============================================================== 2. bot bắn tỉa


AR_V7 = dict(DEFAULT_ALERTS, early_buy_unlinked_level="red")  # tắt lọc v8 để kiểm riêng luật bắn tỉa


def _early_setup(wallet_in_net: bool, n_tokens=5):
    mints = [A(700 + i) for i in range(n_tokens)]
    w = A(5)
    sigs = [{"signature": f"b{i}", "blockTime": NOW - 3600 + i * 60} for i in reversed(range(n_tokens))]
    txs = {f"b{i}": buy_tx(w, mints[i], NOW - 3600 + i * 60) for i in range(n_tokens)}
    rpc = FakeRpc(sigs={w: sigs} | {m: [{"signature": "c", "blockTime": NOW - 3600 + i * 60 - 30}] for i, m in enumerate(mints)},
                  txs=txs)
    conn = sqlite3.connect(":memory:")
    ck = AlertChecker(conn, rpc, dict(alert_rules(load_rules(None)), early_buy_unlinked_level="red"), net([w] if wallet_in_net else []), LabelBook({}, {}),
                      {DEV: {"label": "Dev"}}, log=lambda *a: None, now=NOW)
    ck.check_wallet(w, fetched=[(s["signature"], txs[s["signature"]]) for s in reversed(sigs)])
    ck.group_signals()
    return ck, w


def test_sniper_unlinked_wallet_5_tokens_yellow_never_strong():
    ck, w = _early_setup(False)
    rows = [json.loads(r[0]) for r in ck.c.execute("SELECT row FROM alerts WHERE key LIKE '%|early_buy|%'")]
    assert len(rows) == 5 and all(r["level"] == "yellow" and not r["strong"] for r in rows), "đánh giá lại cả 4 dòng trước"


def test_linked_wallet_5_tokens_stays_red():
    ck, w = _early_setup(True)
    rows = [json.loads(r[0]) for r in ck.c.execute("SELECT row FROM alerts WHERE key LIKE '%|early_buy|%'")]
    assert len(rows) == 5 and all(r["level"] == "red" for r in rows)


def test_unlinked_wallet_4_tokens_not_sniper():
    ck, w = _early_setup(False, 4)
    rows = [json.loads(r[0]) for r in ck.c.execute("SELECT row FROM alerts WHERE key LIKE '%|early_buy|%'")]
    assert all(r["level"] == "red" for r in rows)


# =============================================================== 3. chỉ ra mắt thật
@pytest.mark.parametrize("pid,ix,launch", [
    (CPMM, "Initialize", True), (PSWAP, "CreatePool", True), (DAMM2, "InitializePool", True),
    (DLMM, "InitializeLbPair", True), (DLMM, "InitializeCustomizablePermissionlessLbPair", True),
    (PUMPFUN, "MigrateBondingCurveCreator", False), (PUMPFUN, "Migrate", True), (PUMPFUN, "MigrateV2", True),
    (CLMM, "OpenPositionWithToken22Nft", False), (CLMM, "IncreaseLiquidityV2", False),
    (DLMM, "AddLiquidityByStrategy2", False), (CPMM, "Deposit", False), (CLMM, "CreatePool", False),
])
def test_launch_vs_lp_info(pid, ix, launch):
    r = analyze_tx(tx(DEV, inv(pid, ix)), DEV)
    assert bool(r["pools"]) == launch and bool(r["lp_info"]) == (not launch)


def test_ray_v4_initialize2_is_launch():
    r = analyze_tx(tx(DEV, ["Program 675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8 invoke [1]",
                            "Program log: initialize2: InitializeInstruction2 {}",
                            "Program 675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8 success"]), DEV)
    assert r["pools"][0][:2] == ("Raydium AMM v4", "initialize2")


def test_nft_mint_decimals0_not_token_and_clmm_open_position_info_only():
    nft = {"programId": TOK, "program": "spl-token", "parsed": {"type": "initializeMint2", "info": {"mint": MINT, "decimals": 0}}}
    r = analyze_tx(tx(DEV, inv(CLMM, "OpenPositionWithToken22Nft"), inner=[nft]), DEV)
    assert r["creates"] == [] and r["pools"] == [] and r["lp_info"]
    real = {"programId": TOK, "program": "spl-token", "parsed": {"type": "initializeMint2", "info": {"mint": MINT, "decimals": 6}}}
    assert analyze_tx(tx(DEV, [], inner=[real]), DEV)["creates"] == [MINT]
    assert analyze_tx(tx(DEV, [], inner=[nft]), DEV)["creates"] == []


def test_synthetic_migration_fixture_one_pool_alert():
    t = json.loads((ROOT / "tests/fixtures/synthetic_pumpfun_migrate_pool.json").read_text(encoding="utf-8"))
    signer = next(k["pubkey"] for k in t["transaction"]["message"]["accountKeys"] if k.get("signer"))
    r = analyze_tx(t, signer)
    assert r["pools"] and all(is_launch(d, i) for d, i, _ in r["pools"])


# =============================================================== 4. hoạt động lại


def test_reactivated_alone_orange_with_red_rule_red():
    r = load_rules(None)
    a, b, c = W(1), W(2), W(3)
    hits = [_hit(a, r, "reactivated", "x"), _hit(b, r, "reactivated", "x"), _hit(b, r, "recent_big_from_dev", "y"),
            _hit(c, r, "reactivated", "x"), _hit(c, r, "shared", "z")]
    f = resolve(hits, {}, r)
    assert f[a]["level"] == "orange" and f[b]["level"] == "red" and f[c]["level"] == "orange"


def test_old_rules_file_migrates_30_to_90(tmp_path):
    p = tmp_path / "flag_rules.json"
    p.write_text(json.dumps({"reactivated": {"enabled": True, "level": "red", "idle_days": 30}}), encoding="utf-8")
    assert load_rules(p)["reactivated"]["idle_days"] == 90
    p.write_text(json.dumps({"_phien_ban": 2, "reactivated": {"idle_days": 30}}), encoding="utf-8")
    assert load_rules(p)["reactivated"]["idle_days"] == 30, "người dùng chủ động giữ 30"
    p.write_text(json.dumps({"reactivated": {"idle_days": 45}}), encoding="utf-8")
    assert load_rules(p)["reactivated"]["idle_days"] == 45, "số tự sửa được giữ nguyên"


# =============================================================== 5. chia tiền rồi cùng mua


def test_split_then_buy_one_per_token_per_dev_updated_in_place():
    w1, w2, w3, w4 = A(11), A(12), A(13), A(14)
    n = net([w1, w2, w3, w4], splits=[{"id": "s1", "sender": DEV, "dsts": [w1, w2], "seed": DEV},
                                      {"id": "s2", "sender": A(20), "dsts": [w3, w4], "seed": DEV}])
    conn = sqlite3.connect(":memory:")
    ck = AlertChecker(conn, FakeRpc(), alert_rules(load_rules(None)), n, LabelBook({}, {}), {DEV: {"label": "Dev"}},
                      log=lambda *a: None, now=NOW)
    for w in (w1, w2, w3):
        conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, MINT, "s" + w[:4], NOW, 1.0, 1))
    ck.group_signals()
    rows = [r for r in ck.new if r["signal"] == "split_then_buy"]
    assert len(rows) == 1 and rows[0]["buyers"] == sorted([w1, w2, w3]), "2 cụm của cùng ví dev -> 1 dòng"
    ck2 = AlertChecker(conn, FakeRpc(), ck.ar, n, LabelBook({}, {}), {DEV: {"label": "Dev"}}, log=lambda *a: None, now=NOW + 60)
    conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w4, MINT, "s4", NOW + 30, 1.0, 1))
    ck2.group_signals()
    assert not [r for r in ck2.new if r["signal"] == "split_then_buy"] and ck2.updated == 1, "cập nhật tại chỗ"
    stored = [json.loads(r[0]) for r in conn.execute("SELECT row FROM alerts WHERE key LIKE 'split_then_buy|%'")]
    assert len(stored) == 1 and len(stored[0]["buyers"]) == 4


def test_csv_split_rows_merged_not_duplicated(tmp_path):
    p = tmp_path / "alerts.csv"
    base = {"time": "2026-10-11 11:00:00", "level": "red", "signal": "split_then_buy",
            "signal_name": "Chia tiền rồi cùng mua 1 token", "wallet": DEV, "mint": MINT, "sol": 2.0, "origin": "Dev",
            "path": DEV, "sig": "a", "strong": True, "solscan": "", "buyers": [A(1), A(2)], "note": "2 ví ... cùng mua: x"}
    sync_csv(p, [base], DEFAULT_ALERTS)
    sync_csv(p, [dict(base, sig="b", buyers=[A(1), A(2), A(3)], time="2026-10-11 12:00:00")], DEFAULT_ALERTS)
    rows = csv_to_rows(p)
    assert len(rows) == 1 and rows[0]["note"].startswith("3 ví") and rows[0]["sig"] == "b"


# =============================================================== 6. nạp sàn (nghi), PHÂN PHỐI, ví chung yếu
def _graph(trs, seeds=None, **kw):
    labels = LabelBook({CEX: Label("Binance 2", "cex", "Binance")}, {})
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    g = GraphBuilder(Params(**kw), labels, seeds or {W(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.run()
    return g


def test_cex_deposit_wallet_detected_and_stops():
    d = W(5)
    trs = [T(W(0), d, 100, "a", 1000), T(W(9), d, 20, "b", 2000), T(d, CEX, 115, "c", 2000 + 3600 * 5),
           T(W(7), W(9), 50, "z")]
    g = _graph(trs)
    n = g.nodes[d]
    assert n.type == "cex" and n.role == "cex_deposit" and n.label == "NẠP SÀN Binance (nghi)"
    assert W(9) not in g.nodes, "không đi tiếp qua ví nạp sàn"


def test_cex_deposit_needs_90pct_and_24h():
    d = W(5)
    g = _graph([T(W(0), d, 100, "a", 1000), T(d, CEX, 80, "c", 2000)])
    assert g.nodes[d].type == "wallet", "80% < 90%"
    g = _graph([T(W(0), d, 100, "a", 1000), T(d, CEX, 100, "c", 1000 + 3600 * 30)])
    assert g.nodes[d].type == "wallet", "quá 24h"


def test_distributor_labeled_and_children_capped():
    dist = W(1)
    trs = [T(W(0), dist, 100, "f")] + [T(dist, W(100 + i), 1 + i, f"o{i}") for i in range(50)]
    g = _graph(trs, direction="out")
    n = g.nodes[dist]
    assert n.role == "distributor" and n.label == "PHÂN PHỐI"
    kids = [e.dst for e in g.edges.values() if e.src == dist]
    assert len(kids) == 10 and W(149) in kids and W(100) not in kids, "giữ 10 nhánh nhiều SOL nhất"


def test_shared_weak_links_ignored():
    s1, s2, x, hub = W(0), W(1), W(50), W(60)

    def res(seed, depth, path, deg_hub):
        edges = [{"from": hub, "to": W(200 + i)} for i in range(deg_hub)]
        return {"meta": {"seed_info": {"address": seed}},
                "nodes": [{"id": seed, "type": "seed", "depth": 0, "depth_by_seed": {seed: 0}, "paths": []},
                          {"id": hub, "type": "wallet", "depth": 3, "depth_by_seed": {seed: 3}, "paths": []},
                          {"id": x, "type": "wallet", "depth": depth, "depth_by_seed": {seed: depth}, "paths": [path]}],
                "edges": edges}
    rules = load_rules(None)
    weak = [res(s1, 6, [s1, hub, x], 15), res(s2, 7, [s2, hub, x], 15)]
    assert not [h for h in global_rule_hits(weak, rules) if h["rule"] == "shared" and h["address"] == x]
    one_solid = [res(s1, 2, [s1, hub, x], 15), res(s2, 7, [s2, hub, x], 15)]
    assert [h for h in global_rule_hits(one_solid, rules) if h["rule"] == "shared" and h["address"] == x]
    rules["shared"]["ignore_weak"] = False
    assert [h for h in global_rule_hits(weak, rules) if h["rule"] == "shared" and h["address"] == x]


# =============================================================== 7. hàng đợi ưu tiên
def test_priority_queue_order_by_sol_then_flag_then_depth():
    order = []
    trs = [T(W(0), W(1), 2, "a"), T(W(0), W(2), 50, "b"), T(W(0), W(3), 5, "c"), T(W(0), W(4), 5, "d")]
    labels = LabelBook({}, {})
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    g = GraphBuilder(Params(direction="out"), labels, {W(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc,
                     ensure_fn=lambda a, s, p="both": order.append(a), log=lambda *x: None, priority_fn={W(4)}.__contains__)
    g.trace_seed(W(0))
    assert order == [W(0), W(2), W(4), W(3), W(1)]


def test_small_children_shown_but_not_expanded():
    trs = [T(W(0), W(1), 0.5, "a"), T(W(1), W(2), 0.5, "b"), T(W(0), W(3), 3, "c")]
    g = _graph(trs, direction="out", child_min_sol_near=1.0)
    assert g.nodes[W(1)].stop_reason == "small" and W(2) not in g.nodes and g.nodes[W(3)].expanded


def test_split_recipients_followed_even_if_small():
    trs = [T(W(0), W(10 + i), 0.2, f"s{i}", 1700000000 + i) for i in range(6)] + [T(W(10), W(30), 0.5, "z")]
    g = _graph(trs, direction="out")
    assert g.nodes[W(10)].expanded


def test_queue_cap_drops_lowest_sol_and_finishes():
    trs = [T(W(0), W(100 + i), 1 + i, f"o{i}") for i in range(30)]
    g = _graph(trs, direction="out", queue_cap=5, top_n=30, distributor_links=10**6)
    st = g.seed_status[W(0)]
    assert st["dropped"] == 25 and st["complete"]
    assert g.nodes[W(129)].expanded and g.nodes[W(100)].stop_reason == "queue_cap"


def test_resume_keeps_priority_queue(tmp_path):
    from tracer.cache import Cache
    trs = [T(W(0), W(1 + i), 10 - i, f"a{i}") for i in range(5)] + [T(W(1 + i), W(20 + i), 3, f"b{i}") for i in range(5)]
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    calls = []

    def ens(a, s, p="both"):
        calls.append(a)
        time.sleep(0.05)

    def gb(budget):
        return GraphBuilder(Params(direction="out", time_budget=budget), LabelBook({}, {}), {W(0): {"label": "Dev"}},
                            transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc,
                            accounts_cached_fn=acc, ensure_fn=ens, log=lambda *x: None)
    full = gb(0)
    full.trace_seed(W(0))
    ref = list(calls)
    calls.clear()
    c = Cache(tmp_path / "c.db")
    g = gb(0.18)
    g.trace_seed(W(0))
    st = g.seed_status[W(0)]
    assert not st["complete"]
    c.save_bfs_state(W(0), st["state"])
    first = list(calls)
    assert st["state"]["queue"][0][3] >= st["state"]["queue"][-1][3], "hàng đợi lưu theo thứ tự ưu tiên (SOL)"
    calls.clear()
    for _ in range(20):
        g = gb(0.18)
        g.trace_seed(W(0), resume=c.get_bfs_state(W(0)))
        st = g.seed_status[W(0)]
        if st["complete"]:
            break
        c.save_bfs_state(W(0), st["state"])
    assert first + [x for x in calls if x != W(0)] == ref, "nối tiếp đúng thứ tự như chạy một mạch"
    c.close()


def test_seed_rpc_error_retries_then_keeps_old_state(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    calls = []
    trs = [T(W(0), W(1), 5, "a")]

    def ens(a, s, p="both"):
        calls.append(a)
        return False if a == W(0) and len(calls) <= 2 else None
    g = GraphBuilder(Params(direction="out"), LabelBook({}, {}), {W(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                     accounts_fn=lambda xs: {x: {"exists": True, "owner": SYS, "executable": False} for x in xs},
                     ensure_fn=ens, log=lambda *x: None)
    g.trace_seed(W(0))
    assert g.nodes[W(1)].expanded, "lỗi tạm thời ở ví dev -> thử lại rồi chạy tiếp"
    g2 = GraphBuilder(Params(direction="out"), LabelBook({}, {}), {W(0): {"label": "Dev"}},
                      transfers_fn=lambda a: [], ensure_fn=lambda a, s, p="both": False, log=lambda *x: None)
    g2.trace_seed(W(0))
    st = g2.seed_status[W(0)]
    assert st["seed_failed"] and st["state"] is None and not st["complete"], "không ghi đè bản đồ / hàng đợi cũ"


def test_shared_links_deeper_than_count_max_hop_not_counted():
    s1, s2, x = W(0), W(1), W(50)

    def res(seed, depth):
        return {"meta": {"seed_info": {"address": seed}}, "edges": [],
                "nodes": [{"id": seed, "type": "seed", "depth": 0, "depth_by_seed": {seed: 0}, "paths": []},
                          {"id": x, "type": "wallet", "depth": depth, "depth_by_seed": {seed: depth}, "paths": [[seed, x]]}]}
    rules = load_rules(None)
    assert not [h for h in global_rule_hits([res(s1, 3), res(s2, 13)], rules) if h["rule"] == "shared"]
    assert [h for h in global_rule_hits([res(s1, 3), res(s2, 9)], rules) if h["rule"] == "shared"]


def test_old_saved_hits_without_level_alone_use_current_rule():
    r = load_rules(None)
    a = W(1)
    old = [{"address": a, "level": "red", "rule": "reactivated", "reason": "x"},
           {"address": a, "level": "orange", "rule": "shared", "reason": "y"}]
    assert resolve(old, {}, r)[a]["level"] == "orange"
