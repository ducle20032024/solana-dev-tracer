"""v13: SOL chi đúng (đối chiếu giao dịch mẫu), kiểm tra giá với pool, tách MUA/BÁN thật khỏi dồn ví (nhận/chuyển),
tóm tắt gọn (<0,01%), cột CSV nhất quán."""
import csv
import sqlite3

from tracer import holders as H

import test_v11 as T

NOW, MINT = T.NOW, T.MINT
OWN = T.C1


def sample_native_sol_buy_like():
    """Dạng giao dịch mẫu: ví ký, chi 180 SOL native, nhận 347.873 token; WSOL chỉ đổi ở các pool."""
    keys = [OWN, T.addr(80), T.addr(81), T.addr(82)]
    return {"meta": {"preBalances": [300 * 10 ** 9, 1, 1, 1], "postBalances": [120 * 10 ** 9 - 11494, 127_850_000_001, 44_020_000_001, 1],
                     "preTokenBalances": [{"mint": MINT, "owner": OWN, "uiTokenAmount": {"uiAmountString": "3400277.381615"}},
                                          {"mint": H.WSOL, "owner": T.addr(80), "uiTokenAmount": {"uiAmountString": "12493.79"}}],
                     "postTokenBalances": [{"mint": MINT, "owner": OWN, "uiTokenAmount": {"uiAmountString": "3748150.31212"}},
                                           {"mint": H.WSOL, "owner": T.addr(80), "uiTokenAmount": {"uiAmountString": "12621.64"}}]},
            "transaction": {"message": {"accountKeys": [{"pubkey": k} for k in keys]}}}


def _flow(txs, pool=0.0):
    rpc = T.FakeRpc()
    rpc.sigs[T.ta(OWN)] = []
    for i, t in enumerate(txs):
        rpc.txs[f"t{i}"] = t
        rpc.sigs[T.ta(OWN)].append((f"t{i}", NOW - 100 - i))
    return H.wallet_flow(rpc, {"owner": OWN, "token_accounts": [T.ta(OWN)]}, MINT, NOW - 86400, now=NOW, days=1, pool_price=pool)


def test_sample_native_sol_buy_sol_is_correct_not_inflated():
    f = _flow([sample_native_sol_buy_like()], pool=520.0)
    assert abs(f["sol_spent"] - 180.0) < 0.001 and abs(f["buy"] - 347872.93) < 0.01
    assert 500 < f["avg_entry"] < 530 and f["odd_price"] == 0  # khớp giá pool ~520 SOL / 1 triệu token


def test_wrap_and_close_wsol_not_double_counted():
    t = T.tx(OWN, 0, 1000, 5 * 10 ** 9, 3 * 10 ** 9)  # native -2 SOL; tài khoản WSOL tạm mở rồi đóng trong cùng giao dịch
    f = _flow([t])
    assert abs(f["sol_spent"] - 2.0) < 1e-9
    t2 = T.tx(OWN, 0, 1000, 5 * 10 ** 9, 5 * 10 ** 9 - 5000)  # trả bằng WSOL có sẵn: native chỉ mất phí
    t2["meta"]["preTokenBalances"].append({"mint": H.WSOL, "owner": OWN, "uiTokenAmount": {"uiAmountString": "3"}})
    t2["meta"]["postTokenBalances"].append({"mint": H.WSOL, "owner": OWN, "uiTokenAmount": {"uiAmountString": "1"}})
    assert abs(_flow([t2])["sol_spent"] - 2.000005) < 1e-6


def test_price_sanity_flags_odd_trades():
    f = _flow([sample_native_sol_buy_like()], pool=5.0)  # giá lệch > 5 lần
    assert f["odd_price"] == 1 and f["sol_spent"] == 0 and abs(f["sol_unclear"] - 180) < 0.001 and f["avg_entry"] == 0
    assert f["buy"] > 0  # vẫn là lệnh mua


def test_pool_price_from_lp_wsol():
    class R(T.FakeRpc):
        def call(self, m, p):
            if m == "getTokenAccountsByOwner":
                return {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": 12500.0}}}}}}]}
            return super().call(m, p)
    px, pool = H.pool_price(R(), [{"owner": "P", "amount": 24_000_000.0, "exclude": "LP / pool"}])
    assert pool == "P" and abs(px - 520.83) < 0.01


def _xfer_tx(src, dst, amt):
    return {"meta": {"preBalances": [10 ** 9, 10 ** 9], "postBalances": [10 ** 9 - 5000, 10 ** 9],
                     "preTokenBalances": [{"mint": MINT, "owner": src, "uiTokenAmount": {"uiAmountString": str(amt)}},
                                          {"mint": MINT, "owner": dst, "uiTokenAmount": {"uiAmountString": "0"}}],
                     "postTokenBalances": [{"mint": MINT, "owner": src, "uiTokenAmount": {"uiAmountString": "0"}},
                                           {"mint": MINT, "owner": dst, "uiTokenAmount": {"uiAmountString": str(amt)}}]},
            "transaction": {"message": {"accountKeys": [{"pubkey": src}, {"pubkey": dst}]}}}


def test_transfers_are_not_buys_and_sender_shown():
    rpc = T.FakeRpc()
    rpc.txs["xin"] = _xfer_tx(T.HOP1, T.C1, 40)  # HOP1 (trong bản đồ dev) chuyển 40 token cho C1
    rpc.sigs[T.ta(T.C1)] = [("xin", NOW - 100)]
    rpc.sigs[T.ta(T.C2)] = []
    res = H.scan(rpc, MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, sqlite3.connect(":memory:"), {}, now=NOW, log=lambda *a: None)
    by = {h["owner"]: h for h in res["holders"]}
    c1 = by[T.C1]
    assert c1["verdict"] == "nhận chuyển" and c1["flow"]["trade_net"] == 0 and c1["flow"]["xfer_net"] == 40
    assert c1["top_sender"]["owner"] == T.HOP1 and c1["top_sender"]["tag"] == "trong bản đồ ví dev"
    cl = res["clusters"][0]["summary"]
    assert cl["net"] == 0 and cl["verdict"] == "đứng yên" and cl["xfer"] == 40 and cl["nhận chuyển"] == 1
    txt = H.summary_text(res)
    assert "[NHẬN CHUYỂN]" in txt and "DỒN VÍ" in txt and "nhận nhiều nhất từ" in txt


def test_pct_format_and_compact_tiny_groups():
    assert H._fmt_pct(0) == "0%" and H._fmt_pct(0.004) == "<0,01%" and H._fmt_pct(0.004, True) == "+<0,01%"
    assert H._fmt_pct(2.5) == "2,50%" and H._fmt_pct(-0.3, True) == "-0,30%"
    tiny = {"n": 10, "pct": 0.002, "net_pct": 0.0, "xfer_pct": 0.0, "verdict": "đứng yên", "gom": 0, "xả": 0, "giữ": 10}
    assert H.tiny(tiny) and "không nắm token đáng kể" in H._g(tiny, 3)
    assert "không nắm token đáng kể" in H.group_sentence("Nhóm ví của EXAMPLE_B", tiny, 3, "liên kết mạnh/vừa")


def test_summary_hides_tiny_hop_lines():
    rpc = T.FakeRpc()
    rpc.bal[T.HOP1] = 0.001
    rpc.bal[T.DEV] = 0.001
    del rpc.bal[T.NEW]
    rpc.sigs[T.ta(T.HOP1)] = []
    res = H.scan(rpc, MINT, T._net(), {T.DEV: {"label": "EXAMPLE_B"}}, None, None, {}, now=NOW, log=lambda *a: None)
    txt = H.summary_text(res)
    assert "Nhóm ví dev EXAMPLE_B" in txt and "không nắm token đáng kể" in txt and "cách 1 bước" not in txt
    assert "0.000%" not in txt


def test_csv_day_columns_consistent_no_none(tmp_path):
    res, _ = T._scan()
    p = H.write_outputs(res, tmp_path)
    rows = list(csv.reader(p["csv"].read_text(encoding="utf-8-sig").splitlines()))
    head = rows[0]
    assert all(len(r) == len(head) for r in rows)
    days = [c for c in head if "ngay_" in c]
    assert days == ["mua_ban_ngay_1", "mua_ban_ngay_2", "mua_ban_ngay_3", "chuyen_ngay_1", "chuyen_ngay_2", "chuyen_ngay_3"]
    assert not any(v in ("None", "nan") for r in rows for v in r)
    d = dict(zip(head, rows[[r[1] for r in rows].index(T.HOP1)]))
    assert d["mua_ban_ngay_3"] != "" and float(d["mua_ban_rong"]) == -50
