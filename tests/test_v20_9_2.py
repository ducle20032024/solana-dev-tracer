"""v20.9.2: kết luận quét holder nhất quán (xu hướng ngày không ngược dấu mua/bán ròng, cả vùng chết),
ghi chú tuổi lần quét trước (1 lần), bỏ cảnh báo ví cấp tiền cho 1 holder, danh sách 'không tính' không bị cắt âm thầm,
ví nằm nhiều nhóm dev."""
import sqlite3

from tracer import holders as H

import test_v11 as T

NOW = T.NOW
CFG = {"group_min_supply_pct": 0.05}


def _member(days_amt):
    """ví có flow theo ngày (đơn vị token); supply = 100_000 -> 1 token = 0,001% cung."""
    net = sum(days_amt)
    return {"owner": "o", "amount": 1000.0, "verdict": "", "flow": {"trade_net": net, "net": net, "days": days_amt}}


def test_reconcile_trend_rules():
    assert H.reconcile_trend("gom dần", -1) == "" and H.reconcile_trend("xả dần", 1) == ""
    assert H.reconcile_trend("gom dần", 1) == "gom dần" and H.reconcile_trend("xả dần", -1) == "xả dần"
    assert H.reconcile_trend("gom dần", 0) == "gom dần" and H.reconcile_trend("", -5) == ""


def test_group_trend_never_contradicts_net_verdict():
    supply = 100_000.0
    # 2 ngày mua nhỏ + 1 ngày bán lớn: ròng -70 = -0,07% cung (ngoài vùng chết) -> xả, không phải 'gom dần'
    s = H.group_summary([_member([20.0, 50.0, -140.0])], supply, CFG, 3)
    assert s["verdict"] == "nhóm đang xả" and s["trend"] == "" and H.group_emoji(s) == "🔴"
    sent = H.group_sentence("Nhóm A", s, 3)
    assert "đang gom dần" not in sent and "đang xả (bán ròng" in sent
    # ngược lại: ròng mua
    s2 = H.group_summary([_member([-20.0, -50.0, 140.0])], supply, CFG, 3)
    assert s2["verdict"] == "nhóm đang gom" and s2["trend"] == "" and H.group_emoji(s2) == "🟢"
    # nhất quán -> giữ xu hướng
    s3 = H.group_summary([_member([100.0, 150.0, 200.0])], supply, CFG, 3)
    assert s3["verdict"] == "nhóm đang gom" and s3["trend"] == "gom dần"
    assert "đang gom dần: 3/3" in H.group_sentence("Nhóm B", s3, 3)


def test_group_trend_dead_zone_contradiction():
    supply = 100_000.0
    # ròng -40 = -0,04% < ngưỡng 0,05% -> verdict 'đứng yên' (vùng chết) nhưng ròng vẫn là BÁN
    s = H.group_summary([_member([30.0, 30.0, -100.0])], supply, CFG, 3)
    assert s["verdict"] == "đứng yên" and s["net_pct"] < 0 and s["trend"] == "" and H.group_emoji(s) == "⚪"
    s2 = H.group_summary([_member([-30.0, -30.0, 100.0])], supply, CFG, 3)
    assert s2["verdict"] == "đứng yên" and s2["net_pct"] > 0 and s2["trend"] == "" and H.group_emoji(s2) == "⚪"


def _wallet_trend(days_amt):
    """chạy scan thật (FakeRpc): ví C1 có 3 giao dịch theo 3 ngày, ngày mới nhất cuối cùng (ngày 3 là lệnh BÁN: SOL tăng)."""
    rpc = T.FakeRpc()
    d = days_amt
    rpc.txs.update({"d1": T.tx(T.C1, 100, 100 + d[0], 3e9, 2e9), "d2": T.tx(T.C1, 100 + d[0], 100 + d[0] + d[1], 2e9, 1e9),
                    "d3": T.tx(T.C1, 100 + d[0] + d[1], 100 + sum(d), 1e9, 2e9)})
    rpc.sigs[T.ta(T.C1)] = [("d3", NOW - 3600), ("d2", NOW - 86400 - 3600), ("d1", NOW - 2 * 86400 - 3600)]
    res = H.scan(rpc, T.MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, sqlite3.connect(":memory:"), {}, now=NOW,
                 log=lambda *a: None)
    return {h["owner"]: h for h in res["holders"]}[T.C1]


def test_wallet_trend_not_opposite_to_net_even_in_dead_zone():
    h = _wallet_trend([0.03, 0.03, -0.07])   # ròng -0,01 token: dưới ngưỡng -> verdict 'giữ', nhưng ròng là BÁN
    assert h["verdict"] == "giữ" and h["flow"]["trade_net"] < 0 and h["trend"] == ""
    h2 = _wallet_trend([10.0, 15.0, -85.0])  # ròng bán lớn: xả, không 'gom dần'
    assert h2["verdict"] == "xả" and h2["trend"] == ""


def test_sentence_gap_note_only_when_asked_and_old():
    s = {"n": 5, "pct": 5.0, "net_pct": 0.0, "xfer_pct": 0.0, "verdict": "đứng yên", "gom": 0, "xả": 0, "giữ": 5,
         "series": [10.0, 10.0, 5.0], "series_gap_days": 20.0, "trend": ""}
    assert "lần quét trước cách 20 ngày" in H.group_sentence("Top", s, 3, gap_note=True)
    assert "cách" not in H.group_sentence("Top", s, 3)          # mặc định: không lặp ở mọi dòng
    s["series_gap_days"] = 1.0
    assert "cách" not in H.group_sentence("Top", s, 3, gap_note=True) and "qua 3 lần quét: " in H.group_sentence("Top", s, 3, gap_note=True)


def _res():
    rpc = T.FakeRpc()
    return H.scan(rpc, T.MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, sqlite3.connect(":memory:"), {}, now=NOW,
                  log=lambda *a: None)


def test_gap_note_printed_once_in_conclusions():
    res = _res()
    for g in list(res["dev"].values()) + [res["top"]]:
        g["series"], g["series_gap_days"] = [3.0, 3.0, 2.0], 20.0
    lines = H.conclusions(res)
    assert sum("lần quét trước cách" in l for l in lines) == 1


def test_single_holder_services_dropped_from_conclusions_and_collapsed_in_report():
    res = _res()
    res["services"] = {"A" * 44: {"note": "sàn X", "n": 1}, "B" * 44: {"note": "sàn Y", "n": 6},
                       "C" * 44: {"note": "dịch vụ Z", "n": 2}, "D" * 44: {"note": "bot W", "n": 1}}
    warn = [l for l in H.conclusions(res) if "cấp tiền cho" in l]
    assert len(warn) == 2 and "6 holder" in warn[0] and "2 holder" in warn[1]
    txt = H.summary_text(res)
    assert "cấp tiền cho 1 holder nhưng" not in txt and "cấp tiền cho 6 holder nhưng" in txt
    assert "+2 sàn/dịch vụ/bot khác chỉ cấp tiền cho 1 holder" in txt


def test_service_ties_ordered_by_address():
    res = _res()
    res["services"] = {"Z" * 44: {"note": "dịch vụ Z", "n": 2}, "A" * 44: {"note": "dịch vụ A", "n": 2}}
    warn = [l for l in H.conclusions(res) if "cấp tiền cho" in l]
    assert "dịch vụ A" in warn[0] and "dịch vụ Z" in warn[1]
    det = [l for l in H.summary_text(res).splitlines() if "cấp tiền cho 2 holder nhưng" in l]
    assert "dịch vụ A" in det[0] and "dịch vụ Z" in det[1]


def test_excluded_list_says_when_truncated():
    res = _res()
    for i in range(8):
        res["holders"].append({"owner": f"{i}" * 44, "rank": 100 + i, "pct": 0.1, "amount": 1.0, "exclude": "LP / pool"})
    exc = [h for h in res["holders"] if h.get("exclude")]
    txt = H.summary_text(res)
    assert f"{len(exc)} ví, giữ" in txt and f"… và {len(exc) - 6} ví khác" in txt


def test_shared_wallet_across_dev_groups_noted():
    res = _res()
    base = H.group_summary([_member([0.0, 0.0, 0.0])], 100_000.0, CFG, 3)
    res["dev"] = {}
    res["dev_weak"] = {"d1": dict(base, owners=["W1", "W2"]), "d2": dict(base, owners=["W1"])}
    txt = H.summary_text(res)
    assert "1 ví nằm trong nhiều nhóm dev cùng lúc" in txt
