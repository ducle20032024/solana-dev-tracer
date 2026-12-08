"""v9: sửa lỗi sau khi chạy thử v8."""
import json
import sqlite3
import time
from pathlib import Path

from tracer.alerts import (DEFAULT_ALERTS, SCHEMA, AlertChecker, build_watch, known_snipers,
                           reevaluate)
from tracer.engine import GraphBuilder, Params
from tracer.labels import LabelBook
from tracer.parser import Transfer

ROOT = Path(__file__).resolve().parents[1]
SYS = "11111111111111111111111111111111"
EFCA = "FakeDowdqN9Fmapz236JoP2o67iHHtffdsVaqpKnWN4j"
NOW = 1791800000


def A(i):
    s = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    out, n = "", i + 10 ** 6
    while n:
        n, r = divmod(n, 58)
        out = s[r] + out
    return (out + "1" * 44)[:44]


def split_rows(rows):
    return [r for r in rows if r["signal"] == "split_then_buy"]


# =============================================================== 1. trùng chia-tiền-rồi-mua


def test_split_merge_by_overlapping_devs_different_sender():
    base = {"signal": "split_then_buy", "level": "red", "strong": True, "mint": "M", "ts": 1, "time": "2026-10-11 10:00:00",
            "solscan": "", "sol": 1.0}
    a = dict(base, sig="a", wallet=A(1), origin="Dev Token EXAMPLE_C (Fake…x5Pv)",
             note=f"2 ví nhận từ cụm chia tiền của ví dev cùng mua: {A(5)[:4]}…{A(5)[-4:]}, {A(6)[:4]}…{A(6)[-4:]}")
    b = dict(base, sig="b", wallet=A(2), ts=2, origin="Dev Token EXAMPLE_C (Fake…x5Pv) | Dev Token EXAMPLE_B (Fake…XKPt)",
             note=f"2 ví nhận từ cụm chia tiền của ví dev cùng mua: {A(6)[:4]}…{A(6)[-4:]}, {A(7)[:4]}…{A(7)[-4:]}")
    c = dict(base, sig="c", wallet=A(3), origin="Dev Token Gamma (Fake…Gam1)", note=a["note"])
    keep, _ = reevaluate([a, b, c], DEFAULT_ALERTS)
    sp = split_rows(keep)
    assert len(sp) == 2
    m = next(r for r in sp if "EXAMPLE_C" in r["origin"])
    assert m["note"].startswith("3 ví") and "EXAMPLE_B" in m["origin"] and m["sig"] == "b"


# =============================================================== 2. bỏ bot / ví ngoài mạng lưới khỏi nhóm mua


def test_split_recipient_early_buy_is_linked_red():
    w = A(9)
    rows = [{"signal": "split_then_buy", "sig": "s", "wallet": A(1), "mint": "M", "origin": "Dev X", "level": "red",
             "strong": True, "ts": 1, "time": "", "solscan": "", "sol": 1,
             "note": f"2 ví nhận từ cụm chia tiền của ví dev cùng mua: {w[:4]}…{w[-4:]}, {A(8)[:4]}…{A(8)[-4:]}"},
            {"signal": "early_buy", "sig": "e", "wallet": w, "mint": "Z", "origin": "", "level": "yellow", "strong": False,
             "ts": 1, "time": "", "solscan": "", "sol": 0.5, "note": "mua sau 1 phút · ví mua & người tạo token ngoài mạng lưới"}]
    keep, _ = reevaluate(rows, DEFAULT_ALERTS)
    e = next(r for r in keep if r["signal"] == "early_buy")
    assert e["level"] == "red" and "ngoài mạng lưới" not in e["note"]


# =============================================================== 3. tốc độ bước cảnh báo
def _conn_with_sniper(w):
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    row = {"wallet": w, "signal": "early_buy", "level": "yellow", "note": "x · nghi bot bắn tỉa (không nối ví dev)"}
    conn.execute("INSERT INTO alerts VALUES ('s|early_buy|M', ?, 'r', ?)", (NOW, json.dumps(row)))
    return conn


def test_watch_drops_known_snipers_but_keeps_pins(tmp_path):
    conn = _conn_with_sniper(EFCA)
    assert known_snipers(conn) == {EFCA}
    net = {"nodes": {}, "splits": [{"dsts": [EFCA, A(1)]}]}
    w = build_watch([], tmp_path / "x", tmp_path / "y", {}, net, LabelBook({}, {}), conn=conn, now=NOW)
    assert EFCA not in w and A(1) in w
    w2 = build_watch([], tmp_path / "x", tmp_path / "y", {EFCA: {"level": "red"}}, net, LabelBook({}, {}), conn=conn, now=NOW)
    assert EFCA in w2  # ghim tay -> vẫn theo dõi


class _SlowRpc:
    def __init__(self):
        self.calls = 0

    def signatures(self, *a, **k):
        self.calls += 1
        time.sleep(0.02)
        return []

    def __getattr__(self, name):
        def f(*a, **k):
            self.calls += 1
            time.sleep(0.02)
            return [] if name != "get_transaction" else None
        return f


def test_alert_step_time_cap_saves_cursor_and_continues():
    conn = sqlite3.connect(":memory:")
    seen = []

    class CK(AlertChecker):
        def check_wallet(self, a):
            seen.append(a)
            time.sleep(0.03)

    watch = {A(i): "x" for i in range(20)}
    dev = A(0)
    ck = CK(conn, None, dict(DEFAULT_ALERTS), {"nodes": {}, "splits": []}, LabelBook({}, {}), {dev: {"label": "D"}},
            log=lambda *x: None)
    ck.run(watch, budget_s=0.2)
    first = list(seen)
    assert ck.stopped_at and 3 <= len(first) < 20 and first[0] == dev
    seen.clear()
    ck2 = CK(conn, None, dict(DEFAULT_ALERTS), {"nodes": {}, "splits": []}, LabelBook({}, {}), {dev: {"label": "D"}},
             log=lambda *x: None)
    ck2.run(watch, budget_s=0)  # không giới hạn: đi tiếp từ chỗ dừng, ví dev luôn trước
    assert seen[0] == dev and seen[1] == ck.stopped_at
    assert set(first) | set(seen) == set(watch) and not ck2.stopped_at
    assert conn.execute("SELECT v FROM alert_meta WHERE k='next_wallet'").fetchone() is None


def test_known_sniper_skips_token_age_lookup(monkeypatch):
    import tracer.alerts as al
    conn = _conn_with_sniper(A(1))
    looked = []

    def run(sniper):
        looked.clear()
        ck = AlertChecker(conn, None, dict(DEFAULT_ALERTS), {"nodes": {}, "splits": []}, LabelBook({}, {}), {})
        ck.mint_created = lambda m, *a, **k: looked.append(m) or (None, False)
        ck.is_sniper = lambda a, t=None: sniper
        monkeypatch.setattr(al, "analyze_tx", lambda tx, a: {"time": NOW, "creates": [], "pools": [], "lp_info": [],
                                                              "buys": [("NEWMINT", 0.1), ("KNOWN", 0.1)], "out": []})
        ck.check_wallet(A(1), fetched=[("sig1", {"x": 1})])
        return ck
    conn.execute("INSERT OR REPLACE INTO mint_info VALUES ('KNOWN', ?, '', 1)", (NOW - 60,))
    ck = run(True)
    assert looked == ["KNOWN"] and ck.skipped_age == 1  # mint chưa biết: không tra (đỡ tới 10 trang chữ ký)
    assert conn.execute("SELECT COUNT(*) FROM alert_buys WHERE wallet=? AND mint='NEWMINT'", (A(1),)).fetchone()[0] == 1
    run(False)
    assert looked == ["NEWMINT", "KNOWN"]


def test_option1_total_budget_reserves_alert_time(tmp_path, monkeypatch):
    import trace as tr
    budgets = []

    class FakeGB(GraphBuilder):
        def trace_seed(self, s, resume=None):
            budgets.append(self.p.time_budget)
            super().trace_seed(s, resume=None)

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tr, "DATA_DIR", data)
    monkeypatch.setattr(tr, "GraphBuilder", FakeGB)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    wl = tmp_path / "dev.json"
    wl.write_text(json.dumps({A(1): {"label": "A"}, A(2): {"label": "B"}}), encoding="utf-8")
    tr.main(["--offline", "--total-budget", "60", "--alerts", "--wallets", str(wl), "--out", str(tmp_path / "out"),
             "--watch-list", str(tmp_path / "w.txt"), "--flags", str(tmp_path / "f.csv")])
    # v19: quỹ bản đồ = 60 − 30 (cảnh báo) − 3 = 27 phút, chia cho 2 ví dev
    assert abs(budgets[0] - 27 * 60 / 2) < 2


# =============================================================== 4. giới hạn tầng hàng đợi
def test_queue_depth_cap_marks_too_deep():
    chain = [Transfer(f"s{i}", "0", A(i), A(i + 1), 5.0, "SOL", NOW) for i in range(20)]
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}  # noqa: E731

    def g(**kw):
        kw.setdefault("chain_ratio", 0)  # v19: tắt thu chuỗi chuyển thẳng để thử riêng giới hạn tầng
        b = GraphBuilder(Params(direction="out", **kw), LabelBook({}, {}), {A(0): {"label": "D"}},
                         transfers_fn=lambda a: [t for t in chain if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
        b.run()
        return b
    b = g()
    assert b.nodes[A(13)].stop_reason == "too_deep" and A(14) not in b.nodes and b.nodes[A(12)].expanded
    from tracer.engine import STOP_REASONS
    assert "quá sâu" in STOP_REASONS["too_deep"]
    b2 = g(max_queue_depth=5)
    assert b2.nodes[A(6)].stop_reason == "too_deep"
    b3 = g(max_queue_depth=0)
    assert A(20) in b3.nodes


# =============================================================== 5. % lịch sử


# =============================================================== tuỳ chọn: ví chi trả
