"""v20.6: cụm bot cũ không phát lại khi nhãn hết hạn (M-R1), pump_as_swap áp dụng lúc đọc (L-1), lọc trước lỗi nhiều
lượt -> cảnh báo + tải thẳng có trần (L-2), khoá bộ đếm 429 (L-3), tài liệu cờ đỏ kiêm bot (L-4)."""
import sqlite3
import threading
from pathlib import Path

from tracer import alerts as al
from tracer.fetcher import Fetcher, select_detail_sigs

from test_v19 import A
from test_v20_3 import Z, _split_checker
from test_v20_4 import _pe_rpc
from test_v20_5 import _FailRpc

ROOT = Path(__file__).resolve().parent.parent


def _mem():
    c = sqlite3.connect(":memory:")
    c.executescript(al.SCHEMA)
    return c


def _n_split(chk):
    return sum(1 for r in chk.new if r["signal"] == "split_then_buy")


def _again(conn, chk, days):
    c2 = al.AlertChecker(conn, None, al.alert_rules({}), chk.net, None, chk.seeds, log=lambda *x: None)
    c2.group_of = chk.group_of
    c2.now = chk.now + days * 86400
    c2.group_signals()
    return c2


# ------------------------------------------------------------------ M-R1
def test_mr1_probe_resurface_after_expiry():
    """Probe: v20.5 sau +20 ngày ra 12 dòng 'chia tiền rồi cùng mua' + 24 dòng MẠNH."""
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    assert bot in al.bot_wallets(conn) and _n_split(chk) == 0 and len(chk.info) == 1
    for days in (10, 20, 40):
        c2 = _again(conn, chk, days)
        assert _n_split(c2) == 0, days
        assert sum(1 for r in c2.new if r.get("strong")) == 0, days
    assert bot not in al.bot_wallets(conn, now=chk.now + 20 * 86400)  # nhãn vẫn hết hạn (M1')
    n_sum = conn.execute("SELECT COUNT(*) FROM bot_summarized WHERE key LIKE 'split_then_buy|%'").fetchone()[0]
    assert n_sum == 12


def test_mr1_old_cluster_outside_window_only_blocked_if_bot_related():
    # v20.6.1 (L-b): cửa sổ 14 ngày CHỈ áp cho cụm liên quan bot; cụm thật được phát hiện muộn vẫn cảnh báo
    conn = _mem()
    snd = A(5, "x")
    chk = _split_checker(conn, 1, snd)
    chk.now = chk.now + 20 * 86400
    chk.group_signals()
    assert _n_split(chk) == 1
    conn3 = _mem()  # ví gửi từng có nhãn bot (đã hết hạn, chưa có bản ghi bot_summarized – dữ liệu trước v20.6)
    chk3 = _split_checker(conn3, 1, snd)
    conn3.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (snd, "sender", snd, 9, chk3.now - 30 * 86400))
    chk3.now = chk3.now + 20 * 86400
    chk3.group_signals()
    assert _n_split(chk3) == 0
    conn2 = _mem()
    chk2 = _split_checker(conn2, 1, snd)  # cụm mới -> vẫn cảnh báo như trước
    chk2.group_signals()
    assert _n_split(chk2) == 1


def test_mr1_real_buyers_still_strong_after_bot_cluster():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    mint = "M000" + "m" * 40
    real = [A(i, "r") for i in range(3)]
    for i, w in enumerate(real):  # 3 ví mạng lưới THẬT mua sớm cùng token
        conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, mint, f"rs{i}", chk.now + 100, 1.0, 1))
    c2 = _again(conn, chk, 0)
    strong = [r for r in c2.new if r.get("strong") and r["signal"] == "early_buy"]
    assert len(strong) == 1 and strong[0]["note"].startswith("3 ví mạng lưới mua sớm")
    assert not any(w[:4] + "…" + w[-4:] in strong[0]["note"] for w in chk.net["splits"][0]["dsts"])


# ------------------------------------------------------------------ L-1
def test_l1_pump_flag_stored_raw_and_applied_at_read(tmp_path):
    from tracer.cache import Cache
    cache = Cache(tmp_path / "c.db")
    h = {"time": 1, "is_swap": False, "pump": True, "legs": [[Z, A(5, "b"), 2.0, "SOL"]]}
    cache.save_hints({"S1": h})
    got = cache.known_hints(["S1"])["S1"]
    assert got["pump"] is True and got["is_swap"] is False
    assert select_detail_sigs(Z, ["S1"], {"S1": got}, 0.5, keep_oldest=0, pump_as_swap=True)[0] == []
    assert select_detail_sigs(Z, ["S1"], {"S1": got}, 0.5, keep_oldest=0, pump_as_swap=False)[0] == ["S1"]
    cache.close()


def test_l1_old_cache_db_migrated(tmp_path):
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE sig_hints (sig TEXT PRIMARY KEY, block_time INTEGER, is_swap INTEGER, legs TEXT)")
    c.execute("INSERT INTO sig_hints VALUES ('S0', 1, 0, '[]')")
    c.commit()
    c.close()
    from tracer.cache import Cache
    cache = Cache(db)
    assert cache.known_hints(["S0"])["S0"] == {"time": 1, "is_swap": False, "legs": []}
    cache.close()


def test_l1_fetcher_saves_raw_hint_even_when_flag_on():
    from test_v20_5 import PUMP, _pe_item
    from test_v20_4 import _Resp
    r = _pe_rpc([_Resp(200, [_pe_item("S1", [{"programId": PUMP, "instructionName": "buy"}])])])
    f = object.__new__(Fetcher)
    f.rpc = r
    f.pump_as_swap = True
    got, _ = f._prefilter_chunk(["S1"], "parsed_events")
    assert got["S1"]["pump"] is True and got["S1"]["is_swap"] is False


# ------------------------------------------------------------------ L-2
def test_l2_persistent_prefilter_failure_warns_and_caps_direct(tmp_path):
    from tracer.cache import Cache
    cache = Cache(tmp_path / "c.db")
    cache.save_sigs(Z, [{"signature": f"g{i:04d}", "slot": i + 1} for i in range(300)])
    cache.set_sync(Z, "g0299", 300, "g0000", True)
    r = _FailRpc()
    for run in (1, 2):
        f = Fetcher(r, cache, seed_max_sigs=1000, seed_max_txs=3000, log=lambda *x: None)
        f.direct_max_txs = 50
        f._fetch_seed_txs(Z, 100)
        assert r.got == [] and not f.prefilter[Z].get("warn") and f.prefilter[Z]["defer_streak"] == run
    logs = []
    f = Fetcher(r, cache, seed_max_sigs=1000, seed_max_txs=3000, log=logs.append)
    f.direct_max_txs = 50
    f._fetch_seed_txs(Z, 100)
    st = f.prefilter[Z]
    assert st["defer_streak"] == 3 and "3 lượt liên tiếp" in st["warn"]
    assert r.got == [f"g{i:04d}" for i in range(250, 300)]  # 50 giao dịch MỚI NHẤT, có trần
    assert st["deferred"] == 250 and any("⚠" in x for x in logs)
    # lọc trước chạy lại bình thường -> xoá chuỗi
    r.parsed_events_transactions = lambda chunk: [{"signature": s, "parserStatus": "OK", "parsed": {}} for s in chunk]
    f = Fetcher(r, cache, seed_max_sigs=1000, seed_max_txs=3000, log=lambda *x: None)
    f._fetch_seed_txs(Z, 100)
    assert f._defer_streak(Z) == 0 and not f.prefilter[Z].get("warn")
    cache.close()


def test_l2_run_log_column_and_config():
    import json
    assert "canh_bao_loc_truoc" in al.RUN_LOG_COLS
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["map"]["prefilter_fail_runs"] == 3 and Fetcher.prefilter_fail_runs == 3
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert "prefilter_fail_runs" in src and "canh_bao_loc_truoc" in src


# ------------------------------------------------------------------ L-3
def test_l3_rejected_429_counter_thread_safe():
    r = _pe_rpc([])

    def work():
        for _ in range(2000):
            r._note_429()
    ts = [threading.Thread(target=work) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert r.rejected_429 == 16000
    src = (ROOT / "tracer" / "rpc.py").read_text(encoding="utf-8")
    assert "self.rejected_429 += 1" in src.split("def _note_429")[1].split("def ")[0]
    assert src.count("self.rejected_429 += 1") == 1


# ------------------------------------------------------------------ L-4
def test_version_20_6():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 6)  # v20.7+: không kém hơn
