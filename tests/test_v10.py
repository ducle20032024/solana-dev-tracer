"""v10: run_log luôn chốt dòng (finally), cột mới, gộp lệnh mua cùng ví+token, độ phủ, dừng/tiếp bước cảnh báo."""
import csv
import json
import sqlite3
from pathlib import Path

import pytest

from tracer.alerts import (DEFAULT_ALERTS, RUN_LOG_COLS, AlertChecker, _aggregate_buys, append_run_log)
from tracer.labels import LabelBook

ROOT = Path(__file__).resolve().parents[1]
W4 = "4EWmyN"


def A(i):
    s = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    out, n = "", i + 10 ** 6
    while n:
        n, r = divmod(n, 58)
        out = s[r] + out
    return (out + "1" * 44)[:44]


def rl(p):
    rows = list(csv.reader(p.read_text(encoding="utf-8-sig").splitlines()))
    return rows[0], [dict(zip(rows[0], r)) for r in rows[1:]]


# ------------------------------------------------------------------ run_log
def test_run_log_old_header_migrated_and_new_columns(tmp_path):
    p = tmp_path / "run_log.csv"
    p.write_text("\ufeffthoi_gian_utc7,lua_chon,so_vi,so_canh_bao_moi,so_loi,ghi_chu\r\n2026-10-01 10:00:00,1,5,0,0,cũ\r\n",
                 encoding="utf-8")
    append_run_log(p, "1", 10, 2, 0, "x", status="ok", checked="40/50", stopped_at="cảnh báo: ví ABC",
                   requests_n="123 (enhanced 7)", run_id="R1")
    head, rows = rl(p)
    assert head == RUN_LOG_COLS and len(rows) == 2
    assert rows[0]["ghi_chu"] == "cũ" and rows[0]["trang_thai"] == ""
    assert rows[1]["vi_da_kiem_tra"] == "40/50" and rows[1]["so_request"] == "123 (enhanced 7)"
    assert rows[1]["dung_tai"] == "cảnh báo: ví ABC"


def test_run_log_upserts_by_run_id(tmp_path):
    p = tmp_path / "run_log.csv"
    append_run_log(p, "1", 0, 0, 0, "đang", status="đang chạy", run_id="R1")
    append_run_log(p, "1", 0, 0, 0, "khác", status="ok", run_id="R2")
    append_run_log(p, "1", 5, 1, 0, "xong", status="ok", run_id="R1")
    _, rows = rl(p)
    assert [r["ma_lan_chay"] for r in rows] == ["R1", "R2"] and rows[0]["trang_thai"] == "ok" and rows[0]["so_vi"] == "5"


def test_request_totals_counts_all_clients():
    import tracer.rpc as R
    n0, e0 = R.request_totals()
    c = object.__new__(R.SolanaRpc) if True else None
    if c is None:
        pytest.skip("không có lớp RPC")
    c.calls, c.enh_calls = 7, 2
    R._ALL_RPC.append(c)
    try:
        n, e = R.request_totals()
        assert n - n0 >= 7 and e - e0 >= 2
    finally:
        R._ALL_RPC.remove(c)


def _setup(tmp_path, monkeypatch):
    import trace as tr
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tr, "DATA_DIR", data)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    wl = tmp_path / "dev.json"
    wl.write_text(json.dumps({A(1): {"label": "A"}}), encoding="utf-8")
    args = ["--offline", "--menu-choice", "1", "--alerts", "--wallets", str(wl), "--out", str(tmp_path / "out"),
            "--watch-list", str(tmp_path / "w.txt"), "--flags", str(tmp_path / "f.csv")]
    return tr, args, tmp_path / "out" / "run_log.csv"


def test_finally_row_on_ctrl_c(tmp_path, monkeypatch):
    tr, args, p = _setup(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(tr, "load_rules", boom)
    assert tr.main(args) == 130
    _, rows = rl(p)
    assert len(rows) == 1 and rows[0]["trang_thai"].startswith("bị dừng") and rows[0]["ma_lan_chay"]


def test_finally_row_on_error(tmp_path, monkeypatch):
    tr, args, p = _setup(tmp_path, monkeypatch)

    def boom(*a, **k):
        raise ValueError("hỏng")
    monkeypatch.setattr(tr, "load_rules", boom)
    with pytest.raises(ValueError):
        tr.main(args)
    _, rows = rl(p)
    assert len(rows) == 1 and rows[0]["trang_thai"] == "lỗi: ValueError" and "hỏng" in rows[0]["ghi_chu"]


def test_ok_run_writes_single_final_row_with_coverage(tmp_path, monkeypatch, capsys):
    tr, args, p = _setup(tmp_path, monkeypatch)
    assert tr.main(args) in (0, None)
    _, rows = rl(p)
    assert len(rows) == 1 and rows[0]["trang_thai"] == "ok"
    assert rows[0]["vi_da_kiem_tra"].count("/") == 1 and rows[0]["so_request"] != ""
    assert "Độ phủ cảnh báo" in capsys.readouterr().out


def test_coverage_line():
    import trace as tr
    s = tr.coverage_line(40, 50, "ABC", 10, False, 3)
    assert "40/50" in s and "80%" in s and "ABC" in s and "còn 10" in s and "3 token" in s
    assert "đủ hết" in tr.coverage_line(5, 5)


# ------------------------------------------------------------------ dừng/tiếp bước cảnh báo
def test_alert_ctrl_c_saves_position_and_resumes():
    conn = sqlite3.connect(":memory:")
    seen = []

    class CK(AlertChecker):
        stop_at = 5

        def check_wallet(self, a):
            if len(seen) == self.stop_at:
                self.stop_at = -1
                raise KeyboardInterrupt
            seen.append(a)

    watch = {A(i): "x" for i in range(12)}
    ck = CK(conn, None, dict(DEFAULT_ALERTS), {"nodes": {}, "splits": []}, LabelBook({}, {}), {}, log=lambda *x: None)
    ck.run(watch)
    assert ck.interrupted and ck.stopped_at and ck.remaining == 12 - 5
    first = list(seen)
    seen.clear()
    ck2 = CK(conn, None, dict(DEFAULT_ALERTS), {"nodes": {}, "splits": []}, LabelBook({}, {}), {}, log=lambda *x: None)
    ck2.stop_at = -1
    ck2.run(watch)
    assert seen[0] == ck.stopped_at and set(first) | set(seen) == set(watch) and not ck2.interrupted


# ------------------------------------------------------------------ gộp lệnh mua (dữ liệu mẫu)


def test_unlinked_collapse_60s_window():
    def row(sig, ts, sol):
        return {"signal": "early_buy", "wallet": A(9), "mint": "M", "sig": sig, "ts": ts, "sol": sol, "origin": "",
                "level": "yellow", "strong": False, "note": "mua sau 1 phút", "time": ""}
    rs = _aggregate_buys([row("a", 1000, 0.1), row("b", 1030, 0.2), row("c", 1200, 0.3)], DEFAULT_ALERTS)
    assert len(rs) == 2 and rs[0]["sol"] == 0.3 and rs[0]["note"].startswith("2 lệnh mua trong 30 giây")
    linked = [dict(r, origin="dev") for r in (row("a", 1000, 0.1), row("b", 1030, 0.2), row("c", 1200, 0.3))]
    rs = _aggregate_buys(linked, DEFAULT_ALERTS)
    assert len(rs) == 1 and abs(rs[0]["sol"] - 0.6) < 1e-9 and rs[0]["note"].startswith("3 lệnh mua · tổng")
