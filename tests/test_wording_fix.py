"""Sửa câu chữ báo cáo holder (số lần quét, dồn ví, chi/thu 0.00 SOL, CÁCH ĐỌC). Chỉ dữ liệu giả (synthetic), không mạng."""
import pytest

from tracer import holders as H

OLD_READ = "chỉ nhận/chuyển"
NEW_READ = "dồn ví = nhận/chuyển token giữa các ví khi mua/bán ròng không đáng kể (không tính vào gom/xả)"


def _s(series):
    return {"n": 5, "pct": 5.0, "net_pct": 0.0, "xfer_pct": 0.0, "verdict": "đứng yên", "gom": 0, "xả": 0, "giữ": 5,
            "series": series, "series_gap_days": 0.0, "trend": ""}


def _flow(**kw):
    f = {"buy": 0.0, "sell": 0.0, "in": 0.0, "out": 0.0, "sol_spent": 0.0, "sol_recv": 0.0, "days": [0.0, 0.0, 0.0]}
    f.update(kw)
    return f


def _wallet(verdict, **flow):
    h = {"rank": 3, "pct": 1.5, "verdict": verdict, "flow": _flow(**flow)}
    return H.wallet_sentence(h, {"days": 3, "seed_labels": {}})


# ---- 1. số lần quét
def test_series_len_6_says_last_5_of_total():
    ser = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    txt = H.group_sentence("Top", _s(ser), 3)
    assert "5 lần gần nhất trong tổng 6 lần quét: " in txt
    assert "qua 6 lần quét" not in txt
    assert txt.count("→") == 4                      # đúng 5 giá trị
    assert " → ".join(H._fmt_pct(x) for x in ser[-5:]) in txt
    assert H._fmt_pct(1.0) + " →" not in txt        # giá trị cũ nhất không được in


def test_series_len_6_gap_note_right_after_count_phrase():
    s = _s([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    s["series_gap_days"] = 20.0
    txt = H.group_sentence("Top", s, 3, gap_note=True)
    assert "5 lần gần nhất trong tổng 6 lần quét (lần quét trước cách 20 ngày" in txt


@pytest.mark.parametrize("n", [2, 3, 5])
def test_series_len_2_to_5_keeps_old_phrase(n):
    ser = [float(i + 1) for i in range(n)]
    txt = H.group_sentence("Top", _s(ser), 3)
    assert f"qua {n} lần quét: " in txt and "gần nhất" not in txt
    assert txt.count("→") == n - 1


def test_series_len_1_no_history():
    assert "lần quét" not in H.group_sentence("Top", _s([1.0]), 3)


# ---- 2. dồn ví
def test_verdict_chuyen_di_with_sell():
    txt = _wallet("chuyển đi", sell=70000.0, out=500000.0)
    assert "mua/bán ròng không đáng kể, có CHUYỂN token sang ví khác (dồn ví)" in txt
    assert "không bán, chỉ" not in txt and "bán 70,000 token" in txt


def test_verdict_nhan_chuyen_with_buy():
    txt = _wallet("nhận chuyển", buy=40000.0, **{"in": 500000.0})
    assert "mua/bán ròng không đáng kể, có NHẬN CHUYỂN token từ ví khác (dồn ví)" in txt
    assert "không mua, chỉ" not in txt and "mua 40,000" in txt


# ---- 3. chi/thu SOL
def test_both_sides_format_to_zero_drops_clause():
    txt = _wallet("gom", buy=1000.0, sol_spent=0.004, sol_recv=0.001)
    assert "chi 0.00 SOL" not in txt and "thu 0.00 SOL" not in txt and "chi " not in txt
    assert "đã MUA thật" in txt and "mua 1,000" in txt


def test_one_side_visible_keeps_pair():
    txt = _wallet("gom", buy=1000.0, sol_spent=0.27, sol_recv=0.0)
    assert "chi 0.27 SOL / thu 0.00 SOL" in txt
    txt2 = _wallet("xả", sell=1000.0, sol_spent=0.001, sol_recv=1.5)
    assert "chi 0.00 SOL / thu 1.50 SOL" in txt2


def test_tiny_value_formatting_to_0_01_is_kept():
    assert f"{0.005:,.2f}" == "0.01"
    txt = _wallet("gom", buy=1000.0, sol_spent=0.005, sol_recv=0.0)
    assert "chi 0.01 SOL / thu 0.00 SOL" in txt


def test_exact_zero_both_still_no_clause():
    assert "chi " not in _wallet("gom", buy=1000.0)


# ---- 4. CÁCH ĐỌC
def test_cach_doc_new_fragment_and_old_removed():
    import test_v11 as T11             # báo cáo giả từ FakeRpc
    res, _ = T11._scan()
    txt = H.summary_text(res)
    assert "CÁCH ĐỌC:" in txt
    assert NEW_READ in txt
    assert OLD_READ not in txt and "(không mua/bán" not in txt
    assert "'Gom dần' = mua ròng ở ít nhất 2 ngày." in txt      # phần còn lại giữ nguyên
