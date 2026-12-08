"""v12: liên kết mạnh/vừa/yếu + đường đi riêng từng dev, ví cấp tiền là dịch vụ, WSOL, gom dần theo ngày,
phân trang chữ ký, ví dev ngoài top, lưu & so sánh các lần quét, ví mới tạo, HTML nhẹ + lời giải thích."""
import sqlite3

from tracer import holders as H
from tracer.alerts import network_from_results
from tracer.labels import LabelBook

import test_v11 as T

NOW = T.NOW
MINT = T.MINT


def _tx_wsol(owner, d_tok, d_wsol):
    t = T.tx(owner, 100, 100 + d_tok, 10 ** 9, 10 ** 9 - 5000)
    m = t["meta"]
    m["preTokenBalances"].append({"mint": H.WSOL, "owner": owner, "uiTokenAmount": {"uiAmountString": "5"}})
    m["postTokenBalances"].append({"mint": H.WSOL, "owner": owner, "uiTokenAmount": {"uiAmountString": str(5 + d_wsol)}})
    return t


def test_wsol_swap_counts_as_buy_and_sell():
    assert H.sol_delta(_tx_wsol(T.C1, 10, -2), T.C1) < -1.9
    rpc = T.FakeRpc()
    rpc.txs["w1"] = _tx_wsol(T.C1, 10, -2)
    rpc.txs["w2"] = _tx_wsol(T.C1, -4, 1)
    rpc.sigs[T.ta(T.C1)] = [("w2", NOW - 100), ("w1", NOW - 200)]
    f = H.wallet_flow(rpc, {"owner": T.C1, "token_accounts": [T.ta(T.C1)]}, MINT, NOW - 86400, now=NOW, days=1)
    assert f["buy"] == 10 and f["sell"] == 4 and f["in"] == 0 and abs(f["avg_entry"] - 2 / 10 * 1e6) < 1


def test_paging_until_window_covered_and_cap():
    calls = []

    class R(T.FakeRpc):
        def get_signatures(self, a, before=None, limit=1000, **k):
            calls.append(before)
            start = 0 if before is None else int(before[1:]) + 1
            return [{"signature": f"s{i}", "blockTime": NOW - i * 600, "err": None} for i in range(start, min(start + limit, 1000))]

        def get_transactions(self, sigs):
            return [None] * len(sigs)
    f = H.wallet_flow(R(), {"owner": T.C1, "token_accounts": ["TA"]}, MINT, NOW - 86400, max_sigs=300, now=NOW)
    assert len(calls) == 2 and not f["first_known"] and not f["partial"]  # 144 chữ ký / 24h -> 2 trang là đủ
    calls.clear()
    f = H.wallet_flow(R(), {"owner": T.C1, "token_accounts": ["TA"]}, MINT, NOW - 30 * 86400, max_sigs=300, now=NOW)
    assert len(calls) == 3 and f["partial"]


def test_day_buckets_and_gradual_trend():
    rpc = T.FakeRpc()
    rpc.txs.update({"d1": T.tx(T.C1, 0, 10, 3e9, 2e9), "d2": T.tx(T.C1, 10, 25, 2e9, 1e9), "d3": T.tx(T.C1, 25, 40, 1e9, 0)})
    rpc.sigs[T.ta(T.C1)] = [("d3", NOW - 3600), ("d2", NOW - 86400 - 3600), ("d1", NOW - 2 * 86400 - 3600)]
    f = H.wallet_flow(rpc, {"owner": T.C1, "token_accounts": [T.ta(T.C1)]}, MINT, NOW - 72 * 3600, now=NOW, days=3)
    assert f["days"] == [10, 15, 15] and H.day_trend(f["days"]) == "gom dần"
    assert f["first_known"] and f["first_ts"] == NOW - 2 * 86400 - 3600
    assert H.day_trend([-1, 0, -2]) == "xả dần" and H.day_trend([1, -1, 0]) == ""


def test_network_paths_by_seed_and_attribution():
    A, B, X1, X2, W = (T.addr(i) for i in (50, 51, 52, 53, 54))
    res = [{"meta": {"seed_info": {"address": A}}, "nodes": [{"id": W, "type": "wallet", "paths": [[A, X1, W]], "depth_by_seed": {A: 2}}]},
           {"meta": {"seed_info": {"address": B}}, "nodes": [{"id": W, "type": "wallet", "paths": [[A, X1, W], [B, X2, X1, W]],
                                                              "depth_by_seed": {B: 3}}]}]
    net = network_from_results(res)
    e = net["nodes"][W]
    assert e["paths_by_seed"] == {A: [A, X1, W], B: [B, X2, X1, W]}
    h = {"owner": W}
    H.link_to_maps([h], net, {A: {}, B: {}})
    by = {l["dev"]: l for l in h["links"]}
    assert by[B]["path"][0] == B and by[B]["hop"] == 3 and by[A]["hop"] == 2 and by[A]["strength"] == "mạnh"
    assert by[B]["strength"] == "vừa"


def test_strength_levels_and_weak_separated():
    assert [H.strength(x, H.DEFAULT_HOLDERS) for x in (0, 2, 3, 4, 5, 10)] == ["mạnh", "mạnh", "vừa", "vừa", "yếu", "yếu"]
    path = [T.DEV] + [T.addr(60 + i) for i in range(9)] + [T.HOP1]
    net = {"nodes": {T.HOP1: {"seeds": [T.DEV], "paths_by_seed": {T.DEV: path}}}, "splits": []}
    res = H.scan(T.FakeRpc(), MINT, net, {T.DEV: {"label": "EXAMPLE_C"}}, None, sqlite3.connect(":memory:"), {}, now=NOW, log=lambda *a: None)
    by = {h["owner"]: h for h in res["holders"]}
    assert by[T.HOP1]["strength"] == "yếu" and by[T.HOP1]["hop"] == 10
    assert T.HOP1 in res["dev_weak"][T.DEV]["owners"] and T.HOP1 not in res["dev"][T.DEV]["owners"]
    assert "YẾU" in H.summary_text(res)


class ServiceRpc(T.FakeRpc):
    def get_signatures(self, a, before=None, limit=1000, **k):
        if a == T.X:
            return [{"signature": f"x{i}", "blockTime": NOW - i // 5, "err": None} for i in range(1000)]
        return super().get_signatures(a, limit=limit)


def test_service_funder_not_a_cluster_and_warned():
    conn = sqlite3.connect(":memory:")
    res = H.scan(ServiceRpc(), MINT, {"nodes": {}, "splits": []}, {}, LabelBook({}, {}), conn, {}, now=NOW, log=lambda *a: None)
    assert T.X in res["services"] and not res["clusters"]
    assert "phát tiền hàng loạt" in res["services"][T.X]["note"]
    txt = H.summary_text(res)
    assert "KHÔNG coi là một nhóm" in txt
    assert conn.execute("SELECT kind FROM funder_kind WHERE addr=?", (T.X,)).fetchone()[0] == "service"


def test_dev_holding_outside_top_included():
    res = H.scan(T.FakeRpc(), MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, None, {"holders": {"max_holders": 2}},
                 now=NOW, log=lambda *a: None)
    by = {h["owner"]: h for h in res["holders"]}
    assert by[T.DEV].get("extra") and by[T.DEV]["link"] == "dev" and by[T.DEV]["rank"] > 2


def test_snapshots_compare_and_series():
    conn = sqlite3.connect(":memory:")
    rpc = T.FakeRpc()
    r1 = H.scan(rpc, MINT, {"nodes": {}, "splits": []}, {}, None, conn, {}, now=NOW - 86400, log=lambda *a: None)
    assert r1["new_since_last"] is None
    rpc.bal[T.C1] = 90
    rpc.bal[T.addr(77)] = 25
    r2 = H.scan(rpc, MINT, {"nodes": {}, "splits": []}, {}, None, conn, {}, now=NOW, log=lambda *a: None)
    by = {h["owner"]: h for h in r2["holders"]}
    assert by[T.C1]["chg_last"] == 50 and by[T.addr(77)].get("new_in_top") and r2["new_since_last"] == 1
    cl = r2["clusters"][0]["summary"]
    assert len(cl["series"]) == 2 and cl["series"][1] > cl["series"][0]
    assert "qua 2 lần quét" in H.summary_text(r2)


def test_fresh_wallets_counted():
    rpc = T.FakeRpc()
    rpc.sigs[T.C1] = [("f_c1", NOW - 3600)]
    res = H.scan(rpc, MINT, {"nodes": {}, "splits": []}, {}, None, None, {}, now=NOW, log=lambda *a: None)
    assert T.C1 in [h["owner"] for h in res["fresh_new"]] and "ví mới tạo" in H.summary_text(res)


def test_html_light_with_cards_charts_and_sentences(tmp_path):
    res, _ = T._scan()
    p = H.write_outputs(res, tmp_path)
    h = p["html"].read_text(encoding="utf-8")
    assert len(h) < 60000 and "vis-network.min.js" in h and (tmp_path / "holders" / "vis-network.min.js").exists()
    assert 'class="card' in h and "<svg" in h and "Chú thích" in h and "KẾT LUẬN" not in h
    assert "Ví hạng #" in h  # lời giải thích 1 câu khi bấm ví
    t = p["txt"].read_text(encoding="utf-8")
    assert t.index("KẾT LUẬN NHANH") < t.index("THEO VÍ DEV") and ("🟢" in t or "🔴" in t)
    import csv
    head = next(csv.reader(p["csv"].read_text(encoding="utf-8-sig").splitlines()))
    for c in ("do_manh", "mua_ban_ngay_1", "mua_ban_ngay_3", "chuyen_ngay_1", "nguoi_gui_lon_nhat", "gia_bat_thuong", "xu_huong", "nhan_lan_dau", "giai_thich", "thay_doi_tu_lan_truoc"):
        assert c in head
