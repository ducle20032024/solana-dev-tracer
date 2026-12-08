"""v20.5: nhãn bot hết hạn thật (M1'), nhận diện pump.fun trong Parsed Events (M3'), L-a … L-g."""
import json
import sqlite3
import time
from pathlib import Path

from tracer import alerts as al
from tracer import rpc as rp
from tracer.fetcher import Fetcher, hint_from_enhanced, hint_from_parsed, select_detail_sigs

from test_v19 import A
from test_v20_3 import C, Z, _b58, _split_checker
from test_v20_4 import _pe_rpc, _Resp

ROOT = Path(__file__).resolve().parent.parent
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PAMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"


def _mem():
    c = sqlite3.connect(":memory:")
    c.executescript(al.SCHEMA)
    return c


def _ls(conn, a):
    r = conn.execute("SELECT last_seen FROM bot_wallets WHERE address=?", (a,)).fetchone()
    return r[0] if r else None


# ------------------------------------------------------------------ M1'
def test_m1p_probe_ttl_self_refresh():
    """Probe: 30 ngày sau, KHÔNG có lệnh mua mới -> nhãn phải hết hạn."""
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    ls1 = _ls(conn, bot)
    assert bot in al.bot_wallets(conn, now=chk.now)
    chk2 = al.AlertChecker(conn, None, al.alert_rules({}), chk.net, None, chk.seeds, log=lambda *x: None)
    chk2.group_of = chk.group_of
    chk2.now = chk.now + 30 * 86400
    chk2.group_signals()
    assert _ls(conn, bot) == ls1  # v20.4: last_seen bị làm mới = now -> không bao giờ hết hạn
    assert bot not in al.bot_wallets(conn, now=chk2.now)


def test_m1p_new_buys_refresh_last_seen():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    later = chk.now + 10 * 86400
    ws = chk.net["splits"][0]["dsts"]
    for k in range(12):  # lô lệnh mua MỚI 10 ngày sau
        m = f"N{k:03d}" + "n" * 40
        for i, w in enumerate(ws):
            conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, m, f"nsig{k}_{i}", later - 60 * k, 1.25, 1))
        conn.execute("INSERT INTO mint_info VALUES (?,?,?,?)", (m, later, A(77, "o"), 1))
    chk2 = al.AlertChecker(conn, None, al.alert_rules({}), chk.net, None, chk.seeds, log=lambda *x: None)
    chk2.group_of = chk.group_of
    chk2.now = later + 3600
    chk2.group_signals()
    assert _ls(conn, bot) == later  # = lệnh mua mới nhất, không phải 'bây giờ'
    assert bot in al.bot_wallets(conn, now=later + 13 * 86400)
    assert bot not in al.bot_wallets(conn, now=later + 15 * 86400)


def test_m1p_old_buys_outside_eval_window_not_counted():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.now = chk.now + 20 * 86400  # mọi lệnh mua đã cũ 20 ngày (> 14)
    chk.group_signals()
    assert bot not in al.bot_wallets(conn, now=chk.now)
    # split_bot_eval_days = 30 -> vẫn xét được
    conn2 = _mem()
    chk3 = _split_checker(conn2, 12, bot)
    chk3.ar = al.alert_rules({"alerts": {"split_bot_eval_days": 30, "split_bot_ttl_days": 30}})
    chk3.now = chk3.now + 20 * 86400
    chk3.group_signals()
    assert bot in al.bot_wallets(conn2, chk3.ar, now=chk3.now)


# ------------------------------------------------------------------ L-e
def _bot_db(bot):
    conn = _mem()
    conn.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (bot, "sender", bot, 9, time.time()))
    return conn


def test_le_bot_sender_only_if_in_map_and_keeps_reason(tmp_path, monkeypatch):
    bot, red = _b58(31), _b58(32)
    fc = tmp_path / "flags.csv"
    fc.write_text("address,level\n" + f"{red},red\n", encoding="utf-8")
    conn = _bot_db(bot)
    conn.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (red, "sender", red, 9, time.time()))
    w = al.build_watch([Z], fc, tmp_path / "watch.txt", {}, {"nodes": {}, "splits": []}, None, conn=conn)
    assert bot not in w  # không còn trong bản đồ -> không thêm (v20.4: luôn thêm)
    assert w[red] == "cờ red + " + al.BOT_WATCH_REASON  # v20.4: ghi đè 'cờ red'
    assert "Cờ đỏ" in al.watch_reason_vi(w[red]) and "Nghi bot" in al.watch_reason_vi(w[red])
    w2 = al.build_watch([Z], fc, tmp_path / "watch.txt", {}, {"nodes": {bot: {"seeds": [Z]}}, "splits": []}, None,
                        conn=conn)
    assert w2[bot] == al.BOT_WATCH_REASON
    # vẫn không vào nhóm ưu tiên khi lý do có nối thêm
    chk = al.AlertChecker(conn, None, al.alert_rules({}), {"nodes": {}, "splits": []}, None, {Z: {}}, log=lambda *x: None)
    monkeypatch.setattr(al, "priority_wallets", lambda c, d: {red})  # ví có cảnh báo gần đây
    chk._order(w)
    assert red not in chk.priority


# ------------------------------------------------------------------ M3' pump.fun
def _pe_item(sig, ins, summary=None, legs_sol=1.0, status="OK"):
    return {"signature": sig, "parserStatus": "OK",
            "parsed": {"blockTime": 100, "transactionStatus": status, "error": None, "summary": summary,
                       "nativeTransfers": [{"fromUserAccount": Z, "toUserAccount": A(5, "b"),
                                            "amount": int(legs_sol * 1e9)}],
                       "tokenTransfers": [], "instructions": ins}}


def test_m3p_pump_buy_detected_counted_and_flagged():
    buy = [{"programId": PUMP, "instructionName": "buy"}]
    h = hint_from_parsed(_pe_item("S1", buy))
    assert h["pump"] is True and h["is_swap"] is False  # mặc định chỉ đếm
    assert hint_from_parsed(_pe_item("S1", buy), pump_as_swap=True)["is_swap"] is True
    assert hint_from_parsed(_pe_item("S2", [{"programId": PAMM, "instructionName": "sell"}]), True)["is_swap"] is True
    # tạo token pump.fun KHÔNG phải mua/bán -> không gắn
    assert "pump" not in hint_from_parsed(_pe_item("S3", [{"programId": PUMP, "instructionName": "create"}]))
    # đã là swap theo summary -> không đếm thêm
    assert "pump" not in hint_from_parsed(_pe_item("S4", buy, summary={"type": "swap"}))
    hints = {"S1": hint_from_parsed(_pe_item("S1", buy)), "S5": hint_from_parsed(_pe_item("S5", buy, legs_sol=0.1))}
    keep, st = select_detail_sigs(Z, ["S1", "S5"], hints, 0.5, keep_oldest=0)
    assert st["pump"] == 2 and st["pump_big"] == 1 and keep == ["S1"]


def test_m3p_config_flag_wired():
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["map"]["pump_as_swap"] is False
    assert Fetcher.pump_as_swap is False
    assert "pump_as_swap" in (ROOT / "trace.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ L-a
class _FailRpc:
    """Parsed Events dùng được nhưng lỗi tạm (5xx hết lượt thử) -> trả None, parsed_ok vẫn True."""
    parsed_ok = True

    def __init__(self):
        self.got, self.pe = [], 0
        self.cfg = type("Cfg", (), {"batch_size": 10, "workers": 1})()

    def enhanced_available(self):
        return False

    def parsed_events_available(self):
        return True

    def prefilter_credit_per_call(self, api=""):
        return 10.0

    def parsed_events_transactions(self, chunk):
        self.pe += 1
        return None

    def tx_batch_size(self):
        return 10

    def get_transactions(self, chunk):
        self.got += list(chunk)
        return [None] * len(chunk)


def test_la_transient_prefilter_error_defers_instead_of_direct_download(tmp_path):
    from tracer.cache import Cache
    cache = Cache(tmp_path / "c.db")
    cache.save_sigs(Z, [{"signature": f"g{i:04d}", "slot": i + 1} for i in range(300)])
    cache.set_sync(Z, "g0299", 300, "g0000", True)
    r = _FailRpc()
    f = Fetcher(r, cache, seed_max_sigs=1000, seed_max_txs=3000, log=lambda *x: None)
    f._fetch_seed_txs(Z, 100)
    assert r.pe == 1 and r.got == []  # v20.4: 300 chữ ký 'no_hint' bị tải thẳng
    assert f.prefilter[Z]["deferred"] == 300
    assert not (cache.get_seed_scan(Z) or {}).get("cursor_slot")  # con trỏ không tiến -> lượt sau lọc lại
    cache.close()


# ------------------------------------------------------------------ L-b
def test_lb_429_not_counted_as_credit(monkeypatch):
    monkeypatch.setattr(rp.time, "sleep", lambda s: None)
    r = _pe_rpc([_Resp(429, {"error": "rate"})] * 5 + [_Resp(200, [])])
    r._note_retry = lambda *a, **k: None
    out = r.parsed_events_transactions(["S1"])
    assert out == [] and r.pe_calls == 6 and r.pe_credits == 10 and r.credits == 10  # v20.4: 60 credit
    assert r.rejected_429 == 5 and r.parsed_ok is True


# ------------------------------------------------------------------ L-c
def test_lc_missing_signature_matched_by_position():
    r = _pe_rpc([_Resp(200, [{"parserStatus": "OK", "parsed": {"nativeTransfers": [], "tokenTransfers": []}},
                             {"signature": "S2", "parserStatus": "OK", "parsed": {}}])])
    f = object.__new__(Fetcher)
    f.rpc = r
    got, api = f._prefilter_chunk(["S1", "S2"], "parsed_events")
    assert set(got) == {"S1", "S2"} and api == "parsed_events"
    # số kết quả khác số chữ ký -> không đoán vị trí
    r2 = _pe_rpc([_Resp(200, [{"parserStatus": "OK", "parsed": {}}])])
    f.rpc = r2
    assert f._prefilter_chunk(["S1", "S2"], "parsed_events")[0] == {}


# ------------------------------------------------------------------ L-d
def test_ld_failed_transactions_skipped():
    h = hint_from_parsed(_pe_item("S1", [], status="ERROR", legs_sol=5))
    assert h["failed"] and h["legs"] == [] and not h["is_swap"]
    he = hint_from_enhanced({"signature": "E", "timestamp": 1, "transactionError": {"x": 1},
                             "nativeTransfers": [{"fromUserAccount": Z, "toUserAccount": C, "amount": 5_000_000_000}]})
    assert he["failed"] and he["legs"] == []
    keep, st = select_detail_sigs(Z, ["S1", "E"], {"S1": h, "E": he}, 0.5, keep_oldest=0)
    assert keep == [] and st["skipped"] == 2


# ------------------------------------------------------------------ L-f
def test_lf_enhanced_403_does_not_disable_prefilter():
    class R:
        def enhanced_available(self):
            return False  # Enhanced từng bị 403

        def parsed_events_available(self):
            return True
    f = object.__new__(Fetcher)
    f.rpc = R()
    assert f._prefilter_api() == "parsed_events"
    f.prefilter_api_cfg = "enhanced"
    assert f._prefilter_api() == "parsed_events"  # Enhanced hỏng -> vẫn lọc bằng Parsed Events
    src = (ROOT / "tracer" / "fetcher.py").read_text(encoding="utf-8")
    assert "parsed_events_available" in src.split("def _fetch_seed_txs")[1].split("while True")[0]


# ------------------------------------------------------------------ L-g
def test_lg_select_detail_sigs_linear():
    sigs = [f"s{i}" for i in range(30000)]
    t0 = time.time()
    keep, st = select_detail_sigs(Z, sigs, {}, 0.5)
    assert len(keep) == 30000 and st["no_hint"] == 30000
    assert time.time() - t0 < 2.0  # v20.4: O(n²) -> nhiều giây


def test_version_20_5():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 5)
