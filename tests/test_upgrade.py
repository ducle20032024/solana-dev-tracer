"""Nâng cấp: chia tiền, lọc 0.5 SOL ví dev, ví chung (gộp), gợi ý cờ, giới hạn riêng từng ví dev."""
import json

from tracer.engine import GraphBuilder, Params
from tracer.fetcher import hint_from_enhanced, select_detail_sigs
from tracer.labels import Label, LabelBook
from tracer.merge import merge
from tracer.output import build_payload, seed_dir_name, slim_payload
from tracer.parser import Transfer
from tracer.splits import find_splits

SYS = "11111111111111111111111111111111"
CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"


def addr(i):
    return ("W%03d" % i).replace("0", "z") + "x" * 40


def T(src, dst, amt, sig, t=1700000000):
    return Transfer(sig, "0", src, dst, amt, "SOL", t)


def mk(trs, seeds=None, **kw):
    labels = LabelBook({CEX: Label("Binance", "cex", "Binance")}, {})
    seeds = seeds or {addr(0): {"label": "Dev", "depth": 0}}
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    return GraphBuilder(Params(**({"max_queue_depth": 0} | kw)), labels, seeds,
                        transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                        accounts_fn=acc, log=lambda *x: None)


# ---------------- chia tiền ----------------
def test_find_splits_window_and_min_sol():
    base = 1_700_000_000
    ev = [(base + i * 60, addr(10 + i), 0.06, f"s{i}") for i in range(5)]  # 5 ví trong 4 phút
    cl = find_splits(ev, 5, 600, 0.05)
    assert len(cl) == 1 and len(cl[0]["dsts"]) == 5 and abs(cl[0]["sol"] - 0.3) < 1e-9
    # trải ra 5 ví trong 40 phút -> không phải chia tiền
    assert find_splits([(base + i * 600, addr(10 + i), 1, f"s{i}") for i in range(5)], 5, 600, 0.05) == []
    # lệnh < 0.05 SOL không tính
    ev2 = ev[:4] + [(base + 200, addr(99), 0.01, "tiny")]
    assert find_splits(ev2, 5, 600, 0.05) == []
    # 4 ví thì chưa đủ
    assert find_splits(ev[:4], 5, 600, 0.05) == []


def test_split_follows_all_recipients_ignoring_top():
    base = 1_700_000_000
    dev = addr(0)
    trs = [T(dev, addr(10 + i), 0.08, f"s{i}", base + i * 30) for i in range(8)]  # 8 ví, mỗi ví 0.08 SOL
    trs += [T(addr(10), CEX, 1.0, "c", base + 999)]
    g = mk(trs, top_n=2, min_sol=0.1, direction="out")
    g.run()
    for i in range(8):
        assert addr(10 + i) in g.nodes, "cụm chia tiền phải theo tất cả ví nhận (bỏ qua --top / --min-sol)"
    assert g.nodes[dev].splits and g.nodes[dev].splits[0]["n"] == 8
    assert CEX in g.nodes
    p = build_payload(g, {}, [])
    n = next(x for x in p["nodes"] if x["id"] == dev)
    assert "CHIA TIỀN 8 ví" in n["vis"]["label"] and n["vis"]["color"]["border"] == "#ff922b"


def test_no_split_keeps_top_limit():
    dev = addr(0)
    trs = [T(dev, addr(10 + i), 1, f"s{i}", 1_700_000_000 + i * 3600) for i in range(8)]
    g = mk(trs, top_n=2, direction="out")
    g.run()
    assert len(g.nodes) == 3 and not g.nodes[dev].splits


# ---------------- lọc trước 0.5 SOL cho ví dev ----------------
def _hint(t, legs, swap=False):
    return {"time": t, "is_swap": swap, "legs": legs}


def test_seed_detail_filter_half_sol():
    dev = addr(0)
    base = 1_700_000_000
    sigs = [f"x{i}" for i in range(30)]
    hints = {}
    for i, s in enumerate(sigs):
        hints[s] = _hint(base + i * 3600, [[dev, addr(50), 0.2, "SOL"]])  # lệnh nhỏ -> bỏ
    hints["x20"] = _hint(base + 20 * 3600, [[addr(51), dev, 0.5, "SOL"]])  # đúng 0.5 -> giữ
    hints["x21"] = _hint(base + 21 * 3600, [[dev, addr(52), 3.0, "SOL"]], swap=True)  # swap -> bỏ
    hints["x22"] = _hint(base + 22 * 3600, [[dev, addr(53), 90.0, "USDC"]])  # 90 USDC = 0.6 SOL -> giữ
    hints["x23"] = _hint(base + 23 * 3600, [[addr(54), addr(55), 9.0, "SOL"]])  # không liên quan ví dev
    del hints["x24"]  # chưa có gợi ý -> vẫn tải (an toàn)
    chosen, st = select_detail_sigs(dev, sigs, hints, 0.5, keep_oldest=2)
    assert set(chosen) == {"x0", "x1", "x20", "x22", "x24"}
    assert st["big"] == 2 and st["no_hint"] == 1


def test_seed_filter_keeps_split_txs_down_to_005():
    dev = addr(0)
    base = 1_700_000_000
    sigs = [f"y{i}" for i in range(12)]
    hints = {s: _hint(base + 100000 + i * 5000, [[dev, addr(60), 0.2, "SOL"]]) for i, s in enumerate(sigs)}
    for i in range(5):  # cụm chia tiền: 5 ví, 0.06 SOL mỗi lệnh, trong 5 phút
        hints[sigs[5 + i]] = _hint(base + i * 60, [[dev, addr(70 + i), 0.06, "SOL"]])
    chosen, st = select_detail_sigs(dev, sigs, hints, 0.5, keep_oldest=0)
    assert set(chosen) == set(sigs[5:10]) and st["split"] == 5


def test_hint_from_enhanced():
    tx = {"signature": "S", "timestamp": 5, "type": "TRANSFER",
          "nativeTransfers": [{"fromUserAccount": "a", "toUserAccount": "b", "amount": 1_500_000_000}],
          "tokenTransfers": [{"fromUserAccount": "a", "toUserAccount": "c", "tokenAmount": 10,
                              "mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"},
                             {"fromUserAccount": "a", "toUserAccount": "c", "tokenAmount": 10, "mint": "junk"}]}
    h = hint_from_enhanced(tx)
    assert h["legs"] == [["a", "b", 1.5, "SOL"], ["a", "c", 10.0, "USDC"]] and not h["is_swap"]
    assert hint_from_enhanced({**tx, "type": "SWAP"})["is_swap"]


# ---------------- giới hạn riêng từng ví dev ----------------
def test_per_seed_cap_not_split_evenly():
    s1, s2 = addr(0), addr(500)
    trs = [T(addr(i + 1), addr(i), 5, f"a{i}") for i in range(30)]
    trs += [T(addr(501 + i), addr(500 + i), 5, f"b{i}") for i in range(30)]
    seeds = {s1: {"label": "A"}, s2: {"label": "B"}}
    g = mk(trs, seeds=seeds, direction="in", max_nodes=25)
    g.run()
    assert sum(1 for n in g.nodes.values() if s1 in n.seeds) == 25
    assert sum(1 for n in g.nodes.values() if s2 in n.seeds) == 25, "mỗi ví dev có đủ 25 ví riêng"
    st = g.seed_status[s1]
    assert not st["complete"] and st["limit"] == "node_cap" and st["queued"] >= 1


def test_seed_complete_status():
    g = mk([T(addr(1), addr(0), 5, "a")], direction="in")
    g.run()
    assert g.seed_status[addr(0)]["complete"] and g.seed_status[addr(0)]["queued"] == 0


def test_service_label_stops_branch(tmp_path):
    svc = addr(300)
    (tmp_path / "labels").mkdir()
    (tmp_path / "labels" / "services.json").write_text(json.dumps({"wallets": {
        svc: {"label": "Bot X", "kind": "bot", "source": "https://example"},
        addr(301): {"label": "không nguồn"}}}), encoding="utf-8")
    (tmp_path / "data").mkdir()
    lb = LabelBook.load(tmp_path / "data")
    assert svc in lb.services and addr(301) not in lb.services, "bắt buộc có nguồn"
    trs = [T(svc, addr(0), 5, "a"), T(addr(2), svc, 5, "b")]
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    g = GraphBuilder(Params(direction="in"), lb, {addr(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc,
                     log=lambda *x: None)
    g.run()
    assert g.nodes[svc].stop_reason == "service" and addr(2) not in g.nodes


# ---------------- ví chung (gộp nhiều file ví dev) ----------------
def _seed_result(seed, label, trs):
    g = mk(trs, seeds={seed: {"label": label}}, direction="both")
    g.run()
    p = slim_payload(build_payload(g, {}, [], {}, "seed", {"address": seed, "label": label, "html": "x.html"}))
    p["_dir"] = seed_dir_name(label, seed)
    return p


def test_merge_shared_wallets():
    A, B, X, Y = addr(0), addr(1), addr(2), addr(3)
    r1 = _seed_result(A, "Dev A", [T(X, A, 5, "1"), T(CEX, X, 5, "2")])          # X tầng 1, CEX tầng 2
    r2 = _seed_result(B, "Dev B", [T(Y, B, 3, "3"), T(X, Y, 3, "4"), T(CEX, X, 5, "2")])  # X tầng 2
    m = merge([r1, r2], {X: {"level": "red", "reason": "test", "date": "2026-10-10"}})
    ids = {n["id"] for n in m["nodes"]}
    assert X in m["shared"] and Y not in ids, "chỉ giữ ví dev + ví chung + ví sàn"
    assert {A, B, CEX, X} <= ids
    x = next(n for n in m["nodes"] if n["id"] == X)
    assert x["per_seed"][A]["depth"] == 1 and x["per_seed"][B]["depth"] == 2
    assert x["vis"]["color"]["border"] == "#ff2d2d", "cờ đỏ -> viền đỏ"
    assert [A, B] in m["seed_links"] or [B, A] in m["seed_links"]
    assert all(s["html"].endswith("/x.html") for s in m["seeds"])
    assert seed_dir_name("Dev Token EXAMPLE_B", "FakeDqh") == "dev-token-example-b_Fake"


