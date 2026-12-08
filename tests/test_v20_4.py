"""v20.4: hạn ưu tiên tính sau ví dev (M2), luật bot bắn tỉa chặt hơn + hết hạn (M1), Helius Parsed Events (M3),
L1–L8."""
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from tracer import alerts as al
from tracer import rpc as rp
from tracer.fetcher import Fetcher, hint_from_parsed

from test_v19 import A, _checker
from test_v20_3 import C, K, Z, _b58, _res, _run, _split_checker

ROOT = Path(__file__).resolve().parent.parent
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def _mem():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    return conn


# ------------------------------------------------------------------ M2
def test_m2_priority_deadline_measured_after_dev_wallets(monkeypatch):
    # ví dev chiếm 50% thời gian: phần còn lại 50 bước -> ưu tiên 35, xoay vòng 15 (v20.3: ưu tiên 20, xoay vòng 30)
    devs = [A(i, "D") for i in range(50)]
    pri = [A(i, "P") for i in range(300)]
    rot = [A(i, "R") for i in range(300)]
    watch = {**{d: "ví dev" for d in devs}, **{p: "x" for p in pri}, **{r: "y" for r in rot}}
    chk, done = _run(_mem(), watch, monkeypatch, budget=100 * 10, step=10, seeds=devs, pri=pri)
    assert sum(a in pri for a in done) in (34, 35, 36)
    assert sum(a in rot for a in done) in (14, 15, 16)


def test_m2_no_priority_wallets_rotation_uses_all_time(monkeypatch):
    rot = [A(i, "R") for i in range(300)]
    watch = {Z: "ví dev", **{r: "y" for r in rot}}
    chk, done = _run(_mem(), watch, monkeypatch, budget=100 * 10, step=10, seeds=[Z], pri=[])
    assert sum(a in rot for a in done) >= 98


def test_m2_rotation_cursor_position_reported(monkeypatch, tmp_path):
    conn = _mem()
    rot = [A(i, "R") for i in range(100)]
    watch = {Z: "ví dev", **{r: "y" for r in rot}}
    chk, done = _run(conn, watch, monkeypatch, budget=30 * 10, step=10, seeds=[Z], pri=[])
    c = chk.coverage
    cur = c["rot_cursor"]
    assert cur and c["rot_cursor_pos"] == sorted(rot).index(cur) + 1
    assert f"từ vị trí {c['rot_cursor_pos']}/100" in al.coverage_text(c)
    p = tmp_path / "alert_coverage.csv"
    al.write_coverage_log(p, dict(c, checked=len(done)), "r1")
    txt = p.read_text(encoding="utf-8-sig")
    assert "xoay_vong_dung_o_vi_tri" in txt.splitlines()[0] and f"{c['rot_cursor_pos']}/100" in txt
    # lượt sau bắt đầu đúng từ ví ở con trỏ (con trỏ lưu theo ĐỊA CHỈ)
    chk2, done2 = _run(conn, watch, monkeypatch, budget=5 * 10, step=10, seeds=[Z], pri=[])
    assert done2[1] == cur


# ------------------------------------------------------------------ L6: Ctrl+C giữa 2 ví
def test_l6_ctrl_c_between_wallets_saves_cursor(monkeypatch):
    conn = _mem()
    rot = [A(i, "R") for i in range(20)]
    watch = {Z: "ví dev", **{r: "y" for r in rot}}
    chk = _checker(conn, [Z])
    done = []
    chk.check_wallet = lambda a, *x, **k: done.append(a)
    n = {"i": 0}

    def stop():
        n["i"] += 1
        if n["i"] == 8:  # rơi NGOÀI check(): giữa 2 ví xoay vòng
            raise KeyboardInterrupt()
        return False
    chk.rpc_stop = stop
    chk.run(watch, budget_s=0)
    nxt = conn.execute("SELECT v FROM alert_meta WHERE k='next_wallet'").fetchone()
    assert chk.interrupted and nxt and nxt[0] == sorted(rot)[len(done) - 1]  # ví chưa kiểm tra đầu tiên
    assert nxt[0] not in done


# ------------------------------------------------------------------ L7: tải trước không dùng tới
def test_l7_unused_prefetch_credit_attributed(monkeypatch):
    conn = _mem()
    rot = [A(i, "R") for i in range(10)]
    watch = {Z: "ví dev", **{r: "y" for r in rot}}
    chk = al.AlertChecker(conn, object(), al.alert_rules({"alerts": {"parallel_wallets": 3}}),
                          {"nodes": {r: {"seeds": [Z]} for r in rot}, "splits": []}, None, {Z: {}}, log=lambda *x: None)
    chk.group_of = {Z: Z}
    clock = {"t": 0}
    used = []

    def cw(self, a, prefetched=None):
        used.append(a)
        time.sleep(0.03)  # cho luồng phụ kịp chạy các mục tải trước (mục chưa bắt đầu thì bị huỷ, không tốn credit)
        clock["t"] += 1
    monkeypatch.setattr(al.AlertChecker, "check_wallet", cw)
    monkeypatch.setattr(al.AlertChecker, "rpc_stop", lambda self: False)
    chk.fetch_wallet = lambda a, cur, is_seed: {"credit": 5.0}
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * 10)
    chk.run(watch, budget_s=45)  # ví dev + ~3 ví xoay vòng; ví kế tiếp đã tải trước nhưng không dùng tới
    assert chk.parallel == 3
    assert chk.prefetch_unused_credit >= 5
    assert chk.credit_by_dev[Z] == pytest.approx(5.0 * len(used) + chk.prefetch_unused_credit)


# ------------------------------------------------------------------ M1: luật bot bắn tỉa
def test_m1_bot_requires_early_buys():
    conn = _mem()
    chk = _split_checker(conn, 12, A(31, "K"), early=0)
    chk.group_signals()
    assert al.bot_wallets(conn) == {} and chk.bot_rejected[A(31, "K")] == "ít mua sớm"


def test_m1_bot_requires_repeated_same_sol():
    conn = _mem()
    chk = _split_checker(conn, 12, A(31, "K"), sols=[0.1 * i + 0.37 for i in range(1, 13)])
    chk.group_signals()
    assert al.bot_wallets(conn) == {} and chk.bot_rejected[A(31, "K")] == "không lặp cùng số SOL"


def test_m1_unknown_creator_tokens_not_counted():
    conn = _mem()
    chk = _split_checker(conn, 12, A(31, "K"), creator=None)  # chưa rõ người tạo -> không tính
    chk.group_signals()
    assert al.bot_wallets(conn) == {} and chk.bot_rejected[A(31, "K")] == "ít token"


def test_m1_exempt_wallets_never_bot():
    conn = _mem()
    chk = _split_checker(conn, 12, A(31, "K"))
    chk.bot_exempt = {A(31, "K")}  # ghim tay trong flags.csv / watch.txt / split_bot_exempt (vd. ví đầu nậu CTO)
    chk.group_signals()
    assert al.bot_wallets(conn) == {}
    conn2 = _mem()
    chk2 = _split_checker(conn2, 12, A(31, "K"))
    chk2.ar["split_bot_exempt"] = [A(31, "K")]
    chk2.group_signals()
    assert al.bot_wallets(conn2) == {}


def test_m1_bot_label_expires_and_is_reevaluated():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    assert al.bot_wallets(conn)[bot] == "sender"
    # hết hạn sau 14 ngày
    assert al.bot_wallets(conn, now=time.time() + 15 * 86400) == {}
    assert bot in al.bot_wallets(conn, dict(al.DEFAULT_ALERTS, split_bot_ttl_days=0), now=time.time() + 400 * 86400)
    # lượt sau: ví nhận không còn mua sớm -> xét lại -> xoá nhãn (cả ví mua gắn theo)
    conn.execute("UPDATE alert_buys SET early=0")
    chk2 = al.AlertChecker(conn, None, al.alert_rules({}), chk.net, None, chk.seeds, log=lambda *x: None)
    chk2.group_of, chk2.now = chk.group_of, chk.now
    chk2.group_signals()
    assert al.bot_wallets(conn) == {}


def test_m1_bot_sender_never_priority():
    conn = _mem()
    bot = _b58(31)
    chk = _checker(conn, [Z])
    chk_watch = {Z: "ví dev", bot: al.BOT_WATCH_REASON}
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("k", time.time(), "r", json.dumps({"wallet": bot, "origin": "D"})))
    chk._order(chk_watch)
    assert bot not in chk.priority and bot in chk.rot_list


# ------------------------------------------------------------------ M3: Helius Parsed Events
PARSED_OK = {"signature": "S1", "parserStatus": "OK", "parsed": {
    "blockTime": 1784487060, "nativeTransfers": [{"fromUserAccount": "A", "toUserAccount": "B", "amount": 2_500_000_000}],
    "tokenTransfers": [{"fromUserAccount": "A", "toUserAccount": "C", "rawTokenAmount": 1_500_000, "decimals": 6, "mint": USDC},
                       {"fromUserAccount": "A", "toUserAccount": "D", "rawTokenAmount": 1_000_000_000, "decimals": 9, "mint": WSOL},
                       {"fromUserAccount": "A", "toUserAccount": "E", "rawTokenAmount": 5, "decimals": 0, "mint": "pumpX"}],
    "summary": {"type": "transfer"}}}


def test_m3_hint_from_parsed_maps_fields():
    h = hint_from_parsed(PARSED_OK)
    assert h["time"] == 1784487060 and h["is_swap"] is False
    assert ["A", "B", 2.5, "SOL"] in h["legs"] and ["A", "C", 1.5, "USDC"] in h["legs"] and ["A", "D", 1.0, "SOL"] in h["legs"]
    assert len(h["legs"]) == 3  # token không phải SOL/stable bỏ qua (như Enhanced)
    sw = json.loads(json.dumps(PARSED_OK))
    sw["parsed"]["summary"] = {"type": "swap", "parsedData": {"type": "swap"}}
    assert hint_from_parsed(sw)["is_swap"] is True
    assert hint_from_parsed({"signature": "S2", "parserStatus": "ERROR", "parserError": {"code": "transaction_not_found"}}) is None


class _Resp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body
        self.text = json.dumps(body)

    def json(self):
        return self._b


class _Sess:
    def __init__(self, resps):
        self.resps, self.posts = list(resps), []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        return self.resps.pop(0)


def _pe_rpc(resps):
    r = object.__new__(rp.SolanaRpc)
    hel = type("H", (), {"kind": "helius", "secrets": ["KEYXYZ"]})()
    r.chain, r.cfg = [hel], hel
    r.session, r.timeout, r.log = _Sess(resps), 5, (lambda *x: None)
    r.credits = r.calls = r.enh_calls = r.pe_calls = r.retries = 0
    r.enh_credits = r.pe_credits = 0.0
    r.stat_lock = threading.Lock()
    r.retry_by_code, r.retry_by_method = {}, {}
    r._pe_limiter = rp.RateLimiter(1000)
    r.parsed_ok = True
    return r


def test_m3_parsed_events_request_and_credit():
    r = _pe_rpc([_Resp(200, [PARSED_OK])])
    out = r.parsed_events_transactions(["S1"] + [f"x{i}" for i in range(150)])
    url, body = r.session.posts[0]
    assert url.startswith("https://mainnet.helius-rpc.com/v1/parsed-events/transactions?api-key=")
    assert len(body["transactions"]) == 100 and body["commitment"] == "confirmed" and set(body) == {"transactions", "commitment"}
    assert out == [PARSED_OK] and r.pe_calls == 1 and r.pe_credits == 10 and r.enh_credits == 0 and r.credits == 10  # v20.8: PE không còn tính là Enhanced
    assert r.prefilter_credit_per_call() == 10 and r.prefilter_credit_per_call("enhanced") == 100


def test_m3_parsed_events_unavailable_disables_and_falls_back():
    r = _pe_rpc([_Resp(404, {"error": "not found"})])
    assert r.parsed_events_transactions(["S1"]) is None and r.parsed_ok is False
    assert r.prefilter_credit_per_call() == 100  # break-even quay về giá Enhanced
    f = object.__new__(Fetcher)
    f.rpc = r
    r.enhanced_transactions = lambda chunk: [{"signature": "S1", "nativeTransfers": [], "tokenTransfers": [], "type": "TRANSFER"}]
    r.parsed_ok = True
    r.session = _Sess([_Resp(403, {})])
    got, api = f._prefilter_chunk(["S1"], f._prefilter_api())
    assert api == "enhanced" and "S1" in got


def test_m3_parsed_error_items_get_no_hint():
    r = _pe_rpc([_Resp(200, [PARSED_OK, {"signature": "S2", "parserStatus": "ERROR"}])])
    f = object.__new__(Fetcher)
    f.rpc = r
    got, api = f._prefilter_chunk(["S1", "S2"], "parsed_events")
    assert api == "parsed_events" and set(got) == {"S1"}  # S2 không có gợi ý -> sẽ được tải thẳng


def test_m3_break_even_with_parsed_events_cost():
    r = _pe_rpc([])
    f = object.__new__(Fetcher)
    f.rpc, f.cache = r, type("Cc", (), {"get_seed_scan": lambda self, a: None})()
    f.enhanced_break_even = 1.0
    assert f._enhanced_not_worth(K, ["s1"], 3000, {}) == ["s1"]  # 1 chữ ký: 10 credit vs 0.9 -> tải thẳng
    assert f._enhanced_not_worth(C, [f"s{i}" for i in range(2872)], 3000, {}) == []  # EXAMPLE_C: 290 vs ~2585 -> lọc trước
    st = {}
    assert f._enhanced_not_worth(Z, [f"s{i}" for i in range(10260)], 3000, st) == [] and st["enh_ratio"] > 8
    f.prefilter_api_cfg = "enhanced"
    assert f._prefilter_api() == "enhanced"


def test_m3_config_defaults():
    from tracer.flags import load_rules
    m = load_rules(None)["map"]
    assert m["prefilter_api"] == "parsed_events" and m["direct_max_txs"] == 500
    assert rp.DEFAULT_CREDIT_WEIGHTS["parsed_events"] == 10 and rp.DEFAULT_CREDIT_WEIGHTS["enhanced"] == 100
    w = rp.set_credit_weights({"parsed_events": 12})  # noqa: F841
    try:
        assert rp.PARSED_EVENTS_CREDIT == 12
    finally:
        rp.set_credit_weights(None)
    assert rp.PARSED_EVENTS_CREDIT == 10


# ------------------------------------------------------------------ L1 + L2: tải thẳng
class _DirRpc:
    def __init__(self):
        self.got = []
        self.cfg = type("Cfg", (), {"batch_size": 10, "workers": 4})()
        self.enh_calls = 0
        self.threads = set()

    def enhanced_available(self):
        return True

    def tx_batch_size(self):
        return 10

    def get_transactions(self, chunk):
        self.got += list(chunk)
        self.threads.add(threading.current_thread().name)
        return [None] * len(chunk)

    def enhanced_transactions(self, chunk):
        self.enh_calls += 1
        return []


def test_l1_direct_download_stops_after_one_chunk(tmp_path):
    from tracer.cache import Cache
    cache = Cache(tmp_path / "c.db")
    addr = Z
    cache.save_sigs(addr, [{"signature": f"g{i:03d}", "slot": i + 1} for i in range(30)])
    cache.set_sync(addr, "g029", 30, "g000", True)
    r = _DirRpc()
    f = Fetcher(r, cache, seed_max_sigs=10, seed_max_txs=3000, log=lambda *x: None)
    f._fetch_seed_txs(addr, 100)
    # khúc đầu = 10 cũ nhất + 10 mới nhất = 20 chữ ký tải thẳng; v20.3 đi tiếp khúc giữa ngay trong lượt (30)
    assert len(r.got) == 20 and f.prefilter[addr]["direct"] == 20 and r.enh_calls == 0
    assert len(r.threads) == 1  # L2: tải thẳng 1 luồng (qua bộ giới hạn tốc độ chung)
    known = set(r.got)  # (giao dịch đã tải coi như đã lưu)
    cache.known_txs = lambda sigs: {s_ for s_ in sigs if s_ in known}
    f2 = Fetcher(r, cache, seed_max_sigs=10, seed_max_txs=3000, log=lambda *x: None)
    f2._fetch_seed_txs(addr, 100)
    assert sorted(r.got[20:]) == [f"g{i:03d}" for i in range(10, 20)]  # lượt sau mới tới khúc cũ hơn
    cache.close()


# ------------------------------------------------------------------ L3: nhóm bắc cầu
def _chain3():
    sh = [A(i, "S") for i in range(6)]
    X = A(0, "X")
    a = _res(Z, sh + [A(i, "z") for i in range(4)], edges=[(Z, C)], extra_nodes=[{"id": C, "type": "wallet", "paths": [[Z, C]]}])
    b = _res(C, sh + [A(i, "c") for i in range(4)], edges=[(Z, C), (C, X)], extra_nodes=[{"id": X, "type": "wallet", "paths": [[C, X]]}])
    c = _res(X, [A(i, "c") for i in range(4)] + [A(i, "x") for i in range(3)], edges=[(C, X)])
    return [a, b, c], X


def test_l3_transitive_grouping_documented_and_optional():
    from tracer.groups import dev_groups, groups_text
    res, X = _chain3()
    g = dev_groups(res, None, [Z, C, X])
    assert g["of"] == {Z: Z, C: Z, X: Z}  # mặc định bắc cầu
    br = g["bridged"]
    assert len(br) == 1 and {br[0]["a"], br[0]["b"]} == {Z, X} and br[0]["via"] == [C]
    assert "bắc cầu qua EXAMPLE_C" in groups_text(g, {Z: {"label": "EXAMPLE_B"}, C: {"label": "EXAMPLE_C"}, X: {"label": "Xx"}})
    g2 = dev_groups(res, {"require_all_pairs": True}, [Z, C, X])
    assert len(set(g2["of"].values())) == 2 and g2["bridged"] == []


# ------------------------------------------------------------------ L4 + L5
def test_l4_split_key_independent_of_wallet_order():
    keys = []
    for order in ((Z, C), (C, Z)):
        conn = _mem()
        chk = _split_checker(conn, 1, A(5, "x"))
        chk.group_of = {s: order[0] for s in (Z, C)}  # mã nhóm đổi theo thứ tự dev_wallets.json
        chk.group_signals()
        keys.append([k for (k,) in conn.execute("SELECT key FROM alerts WHERE key LIKE 'split_then_buy|%'")])
    assert keys[0] == keys[1] and len(keys[0]) == 1


def test_l4_reuses_old_member_key_after_grouping():
    conn = _mem()
    old_key = f"split_then_buy|{Z}|M000" + "m" * 40  # khoá cũ theo 1 ví dev (trước khi gộp nhóm)
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", (old_key, time.time(), "r0", json.dumps({"buyers": []})))
    chk = _split_checker(conn, 1, A(5, "x"))
    chk.group_signals()
    keys = [k for (k,) in conn.execute("SELECT key FROM alerts WHERE key LIKE 'split_then_buy|%'")]
    assert keys == [old_key]  # không tạo khoá mới -> không báo lại lần nữa
    assert [r for r in chk.new if r["signal"] == "split_then_buy"] == []


def test_l5_dedup_keeps_both_groups():
    r1 = {"sig": "s", "wallet": "w", "signal": "split_then_buy", "mint": "m", "group": Z, "note": "n"}
    r2 = {"sig": "s", "wallet": "w", "signal": "split_then_buy", "mint": "m", "group": K, "note": "n"}
    out = al.dedup_alerts([r1, r2])
    assert len(out) == 1 and out[0]["groups"] == sorted([Z, K]) and "nhóm ví dev" in out[0]["note"]


# ------------------------------------------------------------------ L8 + version
def test_l8_credit_weights_comment_current():
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    cw = ex["credit_weights"]
    assert cw["parsed_events"] == 10 and cw["enhanced"] == 100 and cw["getTransaction"] == 1
    assert "Parsed Events = 10" in cw["_ghi_chu"] and "= 10 credit:" not in cw["_ghi_chu"]
    assert "helius.dev/docs/billing/credits" in cw["_ghi_chu"]


def test_version_20_4():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 4)
