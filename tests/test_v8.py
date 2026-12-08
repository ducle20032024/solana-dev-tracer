"""v8: sửa lỗi sau khi chạy thử v7."""
import json
import sqlite3
from pathlib import Path

from tracer.alerts import (DEFAULT_ALERTS, build_watch, creator_checker, is_launch,
                           reevaluate, sync_message, SCHEMA)
from tracer.engine import GraphBuilder, Params
from tracer.labels import Label, LabelBook
from tracer.parser import Transfer

ROOT = Path(__file__).resolve().parents[1]
SYS = "11111111111111111111111111111111"
NOW = 1791700000


def A(i):  # địa chỉ base58 hợp lệ (44 ký tự)
    s = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    out, n = "", i + 10 ** 6
    while n:
        n, r = divmod(n, 58)
        out = s[r] + out
    return (out * 44)[:44]


# =============================================================== 1. pool: chỉ migrate thật
def test_pumpfun_only_exact_migrate():
    assert is_launch("pump.fun", "migrate") and is_launch("pump.fun", "migratev2")
    for ix in ("migratebondingcurvecreator", "migratecreator", "migrated", "setparams"):
        assert not is_launch("pump.fun", ix), ix


# =============================================================== 2. nhánh nhỏ gần ví dev + không thay bản đồ lớn
def _graph(trs, **kw):
    labels = LabelBook({}, {})
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}  # noqa: E731
    g = GraphBuilder(Params(direction="out", **kw), labels, {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.run()
    return g


def T(s, d, amt, sig):
    return Transfer(sig, "0", s, d, amt, "SOL", NOW)


def test_near_hops_use_small_threshold_deeper_1_sol():
    trs = [T(A(0), A(1), 0.2, "a"), T(A(1), A(2), 0.3, "b"), T(A(2), A(3), 0.5, "c"), T(A(3), A(4), 0.5, "d")]
    g = _graph(trs, chain_ratio=0)  # v19: tắt thu chuỗi chuyển thẳng để thử riêng ngưỡng theo tầng
    assert g.nodes[A(1)].expanded and g.nodes[A(2)].expanded  # hop 1-2: ngưỡng 0.1
    assert g.nodes[A(3)].stop_reason == "small" and A(4) not in g.nodes  # hop 3: ngưỡng 1 SOL
    g2 = _graph(trs, child_min_sol_near=1.0)  # cấu hình được
    assert g2.nodes[A(1)].stop_reason == "small"
    g3 = _graph([T(A(0), A(1), 0.05, "a"), T(A(1), A(2), 5, "b")])
    assert A(2) not in g3.nodes  # < 0.1 vẫn cắt (lá nhỏ hoặc dưới min_sol)


# =============================================================== 3. dòng báo cáo
def test_sync_message_real_new_count_user2_case():
    msg = sync_message({"before": 620, "after": 623, "new": 330, "moved_info": 2}, 3)
    assert "620 dòng trước -> 623 dòng sau (+3)" in msg and "3 cảnh báo mới" in msg and "330" not in msg


# =============================================================== 4. danh sách theo dõi
def _net(nodes):
    return {"nodes": nodes, "splits": []}


def test_watch_includes_recent_alerts_flags_and_split_buyers(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    cex = A(9)
    rows = [("k1", NOW - 10 * 86400, json.dumps({"wallet": A(1), "signal": "split_then_buy", "buyers": [A(2), A(3), cex]})),
            ("k2", NOW - 40 * 86400, json.dumps({"wallet": A(4), "signal": "early_buy"}))]
    conn.executemany("INSERT INTO alerts VALUES (?,?,'r',?)", rows)
    conn.execute("INSERT INTO watch_flag_seen VALUES (?,?,?)", (A(5), "orange", NOW - 20 * 86400))
    conn.execute("INSERT INTO watch_flag_seen VALUES (?,?,?)", (A(6), "red", NOW - 31 * 86400))
    fc = tmp_path / "flags_current.csv"
    fc.write_text(f"address,level\n{A(7)},red\n{A(8)},yellow\n", encoding="utf-8")
    labels = LabelBook({cex: Label("Binance", "cex", "Binance")}, {})
    w = build_watch([A(0)], fc, tmp_path / "no.txt", {}, _net({cex: {"excluded": True}}), labels,
                    conn=conn, recent_days=30, now=NOW)
    assert {A(0), A(1), A(2), A(3), A(5), A(7)} <= set(w)
    assert A(4) not in w and A(6) not in w and A(8) not in w and cex not in w
    # cờ đỏ hiện tại được nhớ -> lần sau dù hết cờ vẫn theo dõi trong 30 ngày
    fc.write_text("address,level\n", encoding="utf-8")
    w2 = build_watch([A(0)], fc, tmp_path / "no.txt", {}, _net({}), labels, conn=conn, recent_days=30, now=NOW + 86400)
    assert A(7) in w2


def csv_to_rows_flags(p):
    import csv
    return [r for r in csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()) if r["level"] in ("red", "orange")]


# =============================================================== 6. mua sớm ngoài mạng lưới
def test_early_buy_unlinked_and_outside_creator_is_yellow():
    base = {"signal": "early_buy", "time": "2026-10-11 10:00:00", "ts": NOW, "strong": False, "note": "", "level": "red"}
    rows = [dict(base, sig="s1", wallet=A(1), mint="M1", origin=""),       # ngoài mạng lưới -> vàng
            dict(base, sig="s2", wallet=A(2), mint="M1", origin=""),       # ngoài -> vàng, không tạo MẠNH
            dict(base, sig="s3", wallet=A(3), mint="M2", origin="Dev X"),  # nối ví dev -> đỏ
            dict(base, sig="s4", wallet=A(4), mint="M3", origin=""),       # token do ví mạng lưới tạo -> đỏ
            dict(base, sig="s5", wallet=A(5), mint="M4", origin="")]       # creator_ok -> đỏ
    rows.append(dict(base, signal="token_create", sig="c3", wallet=A(9), mint="M3", origin="Dev X"))
    keep, _ = reevaluate(rows, DEFAULT_ALERTS, creator_ok=lambda m: True if m == "M4" else None)
    lv = {r["sig"]: (r["level"], r["strong"]) for r in keep if r["signal"] == "early_buy" and r.get("sig")}
    assert lv["s1"] == ("yellow", False) and lv["s2"] == ("yellow", False)
    assert lv["s3"][0] == "red" and lv["s4"][0] == "red" and lv["s5"][0] == "red"
    assert not any(r["signal"] == "early_buy" and not r.get("sig") and r["mint"] == "M1" for r in keep)
    off, _ = reevaluate(rows, dict(DEFAULT_ALERTS, early_buy_unlinked_level="red"))
    assert all(r["level"] == "red" for r in off if r["signal"] == "early_buy")


def test_creator_checker_uses_mint_info_and_network():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO mint_info VALUES ('M1', 1, ?, 1)", (A(1),))
    conn.execute("INSERT INTO mint_info VALUES ('M2', 1, ?, 1)", (A(2),))
    conn.execute("INSERT INTO mint_info VALUES ('M3', 1, '', 0)")
    ok = creator_checker(conn, _net({A(1): {}}), seeds=[A(0)])
    assert ok("M1") is True and ok("M2") is False and ok("M3") is None and ok("MX") is None


# =============================================================== 5. chia thời gian động
def test_time_budget_redistributed_to_unfinished_devs(tmp_path, monkeypatch):
    import trace as tr
    calls = []
    fast, slow = A(1), A(2)

    class FakeGB(GraphBuilder):
        def trace_seed(self, s, resume=None):
            calls.append((s, self.p.time_budget, bool(resume)))
            super().trace_seed(s, resume=None)
            if s == slow and not resume:
                self.seed_status[s].update(complete=False, limit="time_budget", queued=5,
                                           state={"queue": [[slow, 1]], "expanded": [], "complete": False})

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tr, "DATA_DIR", data)
    monkeypatch.setattr(tr, "GraphBuilder", FakeGB)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    wl = tmp_path / "dev.json"
    wl.write_text(json.dumps({fast: {"label": "Nhanh"}, slow: {"label": "Cham"}}), encoding="utf-8")
    rc = tr.main(["--offline", "--time-budget", "2", "--wallets", str(wl), "--out", str(tmp_path / "out"),
                  "--watch-list", str(tmp_path / "w.txt"), "--flags", str(tmp_path / "f.csv")])
    assert rc in (0, None)
    s_calls = [c for c in calls if c[0] == slow]
    f_call = [c for c in calls if c[0] == fast][0]
    assert len(s_calls) == 2 and s_calls[1][2], "ví còn dở được chạy tiếp (resume) bằng thời gian dư"
    assert abs(f_call[1] - 120) < 1  # quỹ 2 phút × 2 ví, chia đều lúc đầu
    assert s_calls[0][1] > 200 and s_calls[1][1] > 200, "ví chậm nhận thời gian ví nhanh không dùng"
    assert len([c for c in calls if c[0] == fast]) == 1
