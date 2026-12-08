"""v20: quỹ credit, tự giảm tốc khi 429 + log thử lại, chia thời gian theo mức hoạt động của dev, kho giao dịch dùng chung,
tải trước song song, hub_review gọn, giữ ví có cảnh báo đỏ sau ví dịch vụ, cột con trỏ mới, trang Hồ sơ dev & So sánh
nhiều đồng, menu 6. Dữ liệu: fixture tổng hợp (synthetic)."""
import csv
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import rpc as rp
from tracer.config import RpcConfig
from tracer.flags import load_rules

from bat_sim import run_bat
from test_v19 import A
from test_v19_1b import Resp, _map

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_C, EXAMPLE_B = "FakepaKRLzkJpGCt9JiBDJDYghRJRcta9Kz54gZ5x5Pv", "FakeDqh1WTcg1qJxr48Fpa6eFHkKoyCco7BYgo8QXKPt"


@pytest.fixture(autouse=True)
def _iso_rpc():
    saved = list(rp._ALL_RPC)
    rp._ALL_RPC.clear()
    yield
    rp._ALL_RPC.clear()
    rp._ALL_RPC.extend(saved)


def _client(monkeypatch, plan, rps=100, batch=10):
    hel = RpcConfig(url="https://mainnet.helius-rpc.com/?api-key=SECRET", kind="helius", rps=rps, workers=2, batch_size=batch,
                    secrets=["SECRET"])
    pub = RpcConfig(url="https://api.mainnet-beta.solana.com", kind="public", rps=rps, workers=1, batch_size=1)
    logs = []
    r = rp.SolanaRpc([hel, pub], max_retries=8, log=logs.append)
    monkeypatch.setattr(r.session, "post", lambda url, json=None, timeout=None: plan(url, json))
    monkeypatch.setattr(rp.time, "sleep", lambda s: None)
    return r, logs


# ------------------------------------------------------------------ cấu hình mặc định
def test_v20_default_config_keys():
    r = load_rules(None)
    assert {k: r["budget"][k] for k in ("run_total_credit", "map_credit")} == {"run_total_credit": 70000, "map_credit": 50000}  # v20.2
    assert r["map"]["priority_by_activity"] is True and r["map"]["activity_days"] == 3 and r["map"]["prefetch"] == 0  # v20.3: tắt mặc định
    assert r["run_cache"] == {"enabled": True, "keep_hours": 72, "ttl_hours": 12}
    assert r["rpc"]["adaptive_429"] and r["rpc"]["slowdown_factor"] == 0.75 and r["rpc"]["min_rps"] == 4  # v20.2
    assert r["rpc"]["tx_batch_size"] == 5 and r["rpc"]["tx_batch_min"] == 5  # v20.7: lô 5 (Free)
    assert r["services"]["hub_review_include_behind"] is False and r["services"]["hub_review_max_hop"] == 0
    ar = al.alert_rules(r)
    assert ar["keep_red_behind_service"] is True and ar["keep_red_behind_service_days"] == 3
    assert ar["credit_budget"] == 12000 and ar["parallel_wallets"] == 3
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["budget"]["run_total_credit"] == 70000 and ex["map"]["max_share"] == 0.6 and ex["holders"]["credit_budget"] == 3000
    assert load_rules(ROOT / "flag_rules.example.json")["run_cache"]["enabled"] is True


# ------------------------------------------------------------------ A. thử lại / 429
def test_429_slows_down_logs_retries_per_code_and_method(monkeypatch):
    n = {"k": 0}

    def plan(url, body):
        n["k"] += 1
        if n["k"] <= 3:
            return Resp(429, {"error": {"code": 429, "message": "Too many requests"}})
        if n["k"] == 4:
            return Resp(503, {"error": "busy"})
        return Resp(200, {"jsonrpc": "2.0", "id": 1, "result": 7})
    # cơ chế v20.2 (ngưỡng 8 lần / 10 giây); v20.7 hạ mặc định xuống 3 + thêm tỉ lệ – xem test_v20_7
    monkeypatch.setitem(rp.RPC_POLICY, "slow_after_429s", 8)
    monkeypatch.setitem(rp.RPC_POLICY, "slow_429_ratio", 0)
    r, logs = _client(monkeypatch, plan)
    assert r.call("getAccountInfo", ["x"]) == 7
    assert r.retry_by_code.get("HTTP 429") == 3 and r.retry_by_code.get("HTTP 5xx") == 1
    assert r.retry_by_method.get("getAccountInfo") == 4
    # v20.2: 3 lần 429 lẻ tẻ KHÔNG làm giảm tốc (chỉ giảm khi >= 8 lần trong 10 giây – xem test_v20_2)
    assert r.n_slowdowns == 0 and min(l_.rps for l_ in r.limiters.values()) == pytest.approx(rp.capped_rps(r.cfg))
    s = rp.retry_summary()
    assert "HTTP 429×3" in s and "getAccountInfo×4" in s and "SECRET" not in s + " ".join(logs)
    assert "tự giảm tốc" not in rp.rpc_summary()


def test_rate_limiter_floor_and_ramp_up():
    lim = rp.RateLimiter(10)
    assert lim.slow_down(0.75, 2, cooldown=0) and abs(lim.rps - 7.5) < 1e-6
    for _ in range(30):
        lim.slow_down(0.75, 2, cooldown=0)
    assert abs(lim.rps - 2) < 1e-6  # không thấp hơn min_rps
    lim.last_429 = lim.last_slow = time.monotonic() - 100
    assert lim.ramp_up(after_s=30, step=0.1) and abs(lim.rps - 2.2) < 1e-6
    for _ in range(100):
        lim.last_429 = lim.last_slow = time.monotonic() - 100
        lim.ramp_up(after_s=30, step=0.1)
    assert abs(lim.rps - 10) < 1e-6  # tăng lại tối đa bằng tốc độ gốc
    slow = rp.RateLimiter(1)
    assert not slow.slow_down(0.75, 2, cooldown=0)  # tốc độ gốc đã thấp hơn min_rps -> giữ nguyên


def test_tx_batch_size_policy_and_shrink(monkeypatch):
    r, logs = _client(monkeypatch, lambda u, b: Resp(200, {"result": None}), batch=10)
    assert r.tx_batch_size() == 5  # v20.7: mặc định Free = 5
    monkeypatch.setitem(rp.RPC_POLICY, "tx_batch_size", 10)
    assert r.tx_batch_size() == 10
    monkeypatch.setitem(rp.RPC_POLICY, "tx_batch_size", 5)
    assert r.tx_batch_size() == 5
    monkeypatch.setitem(rp.RPC_POLICY, "tx_batch_size", 10)
    monkeypatch.setitem(rp.RPC_POLICY, "tx_batch_min", 4)
    r._shrink_batch()
    assert r.tx_batch_size() == 4 and any("lô 4" in x for x in logs)


def test_429_on_batch_shrinks_batch(monkeypatch):
    n = {"k": 0}

    def plan(url, body):
        n["k"] += 1
        if isinstance(body, list) and n["k"] == 1:
            return Resp(429, {"error": "Too many requests"})
        if isinstance(body, list):
            return Resp(200, [{"jsonrpc": "2.0", "id": x["id"], "result": {"slot": 1}} for x in body])
        return Resp(200, {"result": None})
    r, _ = _client(monkeypatch, plan, batch=10)
    monkeypatch.setitem(rp.RPC_POLICY, "tx_batch_min", 5)
    res = r.get_transactions([f"s{i}" for i in range(10)])
    assert len(res) == 10 and r.tx_batch_size() == 5 and r.retry_by_code.get("HTTP 429") == 1


# ------------------------------------------------------------------ 1. quỹ credit
def test_credit_budget_soft_then_hard_stop(monkeypatch):
    r, _ = _client(monkeypatch, lambda u, b: Resp(200, {"result": 1}))
    rp.set_credit_budget(30, "thử")
    k = 0
    with pytest.raises(rp.CreditBudgetStop):
        for k in range(200):
            r.call("getAccountInfo", ["x"])
    assert 30 <= k <= 30 * 1.05 + 21
    assert rp.STOP["reason"] == "credit_budget" and rp.backup_too_long() and rp.stop_kind() == "credit_budget"
    assert "hết quỹ credit" in rp.stop_reason_vi() and "DỪNG: hết quỹ credit" in rp.rpc_summary()
    assert isinstance(rp.CreditBudgetStop("x"), KeyboardInterrupt)
    rp.set_credit_budget(0)
    assert rp.STOP["reason"] == "" and not rp.budget_reached()


def test_phase_budget_uses_min_of_phase_and_run_total(tmp_path, monkeypatch):
    tr.RUN.clear()
    tr.RUN["cr0"] = rp.credit_total()
    f = tmp_path / "run_budget.json"
    f.write_text(json.dumps({"limit": 1000, "used": 900}), encoding="utf-8")
    monkeypatch.setenv(tr.BUDGET_ENV, str(f))
    assert tr.set_phase_budget({}, 8000, "bước cảnh báo") == 100 and "cả lượt" in rp.BUDGET["label"]
    assert tr.set_phase_budget({}, 50, "quét holder") == 50 and rp.BUDGET["label"] == "quét holder"
    f.write_text(json.dumps({"limit": 1000, "used": 1000}), encoding="utf-8")
    tr.set_phase_budget({}, 8000, "bước cảnh báo")
    assert rp.STOP["reason"] == "credit_budget" and rp.backup_too_long()
    monkeypatch.delenv(tr.BUDGET_ENV)
    rp.STOP["reason"] = ""
    assert tr.set_phase_budget({"budget": {"run_total_credit": 0}}, 0, "bản đồ") == 0 and not rp.BUDGET["limit"]
    assert tr.STOP_RC["credit_budget"] == 5 and "quỹ credit" in tr.STOP_STATUS[5] and tr._step_status(5) == tr.STOP_STATUS[5]


def test_run_all_shares_budget_file_and_skips_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "DATA_DIR", tmp_path / "data")
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"budget": {"run_total_credit": 500}}), encoding="utf-8")
    seen = []

    def runner(cmd):
        f = Path(tr.os.environ[tr.BUDGET_ENV])
        d = json.loads(f.read_text(encoding="utf-8"))
        seen.append(d["limit"])
        d["used"] = 500  # bước bản đồ dùng hết quỹ
        f.write_text(json.dumps(d), encoding="utf-8")
        return 5
    a = tr.parse_args(["--all", "--holders", A(5, "C"), "--out", str(tmp_path / "out"), "--flag-rules", str(rules)])
    assert tr.run_all(a, runner=runner) == 1
    assert seen == [500] and tr.BUDGET_ENV not in tr.os.environ
    row = list(csv.DictReader((tmp_path / "out" / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert "bỏ qua: hết quỹ credit lượt chạy" in row["ghi_chu"] and "quỹ credit" in row["ghi_chu"]
    assert row["credit_uoc_tinh"] == "500" and "500/500" in row["quy_credit"]


def test_engine_stop_label_credit_budget():
    from test_v19 import NOW, T, G  # noqa: F401
    from tracer.engine import GraphBuilder, Params
    from tracer.labels import LabelBook
    trs = [T(A(0), A(i), 2.0, f"s{i}") for i in range(1, 5)]
    g = GraphBuilder(Params(direction="out"), LabelBook({}, {}), {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                     accounts_fn=lambda ad: {x: {"exists": True, "owner": "11111111111111111111111111111111", "executable": False} for x in ad},
                     log=lambda *x: None)
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return "credit_budget" if calls["n"] > 1 else False
    g.stop_fn = stop
    g.trace_seed(A(0))
    assert g.seed_status[A(0)]["limit"] == "credit_budget" and not g.seed_status[A(0)]["complete"]


# ------------------------------------------------------------------ 2. chia thời gian theo mức hoạt động


# ------------------------------------------------------------------ 3. kho giao dịch dùng chung
def test_tx_store_shared_between_clients(tmp_path, monkeypatch):
    from tracer.runcache import attach_store
    now = time.time()
    hits = {"n": 0}

    def plan(url, body):
        hits["n"] += 1
        items = body if isinstance(body, list) else [body]
        out = [{"jsonrpc": "2.0", "id": x["id"], "result": {"blockTime": int(now), "slot": 1, "sig": x["params"][0]}} for x in items]
        return Resp(200, out if isinstance(body, list) else out[0])
    r1, _ = _client(monkeypatch, plan)
    r2, _ = _client(monkeypatch, plan)
    db = tmp_path / "run_cache.db"
    assert attach_store(r1, {}, db) and attach_store(r2, {"run_cache": {"enabled": True}}, db)
    a = r1.get_transactions(["a", "b", "c"])
    n1 = hits["n"]
    b = r2.get_transactions(["a", "b", "c", "d"])
    assert [x["sig"] for x in b[:3]] == [x["sig"] for x in a] and b[3]["sig"] == "d"
    assert r2.cache_hits == 3 and hits["n"] == n1 + 1
    assert "dùng lại 3 giao dịch" in rp.rpc_summary()
    assert attach_store(r1, {"run_cache": {"enabled": False}}, db) is None


# ------------------------------------------------------------------ 4. song song
class _SigRpc:
    def __init__(self):
        self.threads, self.calls, self.lock = [], [], threading.Lock()
        self.cfg = RpcConfig(url="x", kind="custom", rps=100, workers=2, batch_size=10)

    def get_signatures(self, address, before=None, until=None, limit=1000, **k):
        with self.lock:
            self.threads.append(threading.current_thread().name)
            self.calls.append((address, before, until))
        return [] if before else [{"signature": f"{address[:6]}-{i}", "slot": 100 - i, "blockTime": 1000 - i, "err": None}
                                  for i in range(3)]

    def get_transactions(self, sigs):
        return [{"slot": 1, "blockTime": 999} for _ in sigs]


def test_fetcher_prefetch_lists_signatures_in_background(tmp_path):
    from tracer.cache import Cache
    from tracer.fetcher import Fetcher
    rpc = _SigRpc()
    cache = Cache(tmp_path / "c.db")
    f = Fetcher(rpc, cache, max_sigs=1000, log=lambda *x: None)
    f.prefetch_n = 2
    assert f.prefetch([A(1), A(2), A(3)]) == 3
    assert f.prefetch([A(1)]) == 0  # đã gửi -> không gửi lại
    for a in (A(1), A(2)):
        assert f.ensure(a)
        assert len(cache.address_sigs(a, ok_only=False)) == 3
    assert f.prefetch_used == 2 and sum(1 for c in rpc.calls if c[0] == A(1)) == 1  # không liệt kê lại lần 2
    assert any(t.startswith("tai_truoc") for t in rpc.threads)
    f.close_prefetch()
    cache.close()


def test_engine_calls_prefetch_with_next_queue_items():
    from test_v19 import T
    from tracer.engine import GraphBuilder, Params
    from tracer.labels import LabelBook
    trs = [T(A(0), A(i), 2.0 + i, f"s{i}") for i in range(1, 6)] + [T(A(1), A(9), 1.5, "z")]
    g = GraphBuilder(Params(direction="out"), LabelBook({}, {}), {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], ensure_fn=lambda *x: True,
                     accounts_fn=lambda ad: {x: {"exists": True, "owner": "11111111111111111111111111111111", "executable": False} for x in ad},
                     log=lambda *x: None)
    got = []
    g.prefetch_fn, g.prefetch_k = got.append, 2
    g.trace_seed(A(0))
    assert got and all(len(x) <= 2 and A(0) not in x for x in got)
    assert got[0] == [A(4), A(3)]  # đang mở rộng A(5) (nhiều SOL nhất) -> tải trước 2 ví kế tiếp theo thứ tự hàng đợi


def test_alert_checker_prefetches_in_parallel_threads_safely():
    conn = sqlite3.connect(":memory:")  # kết nối chỉ dùng ở luồng chính (luồng phụ dùng là lỗi)
    conn.executescript(al.SCHEMA)
    rpc = _SigRpc()
    ar = dict(al.alert_rules({}), parallel_wallets=3)
    watch = {A(i, "R"): "watch.txt" for i in range(8)}
    chk = al.AlertChecker(conn, rpc, ar, {"nodes": {}, "splits": []}, None, {}, log=lambda *x: None)
    chk.run(watch, budget_s=600)
    assert chk.parallel == 3 and chk.checked == 8 and not chk.errors, chk.errors
    assert any(t.startswith("canh_bao") for t in rpc.threads)
    assert len({c[0] for c in rpc.calls}) == 8


# ------------------------------------------------------------------ B. cột con trỏ mới


def test_log_extra_from_alert_state():
    tr.RUN.clear()
    tr.RUN["cr0"] = rp.credit_total()
    ex = tr._log_extra({"coverage": {"pri_cursor": "P", "rot_cursor": "Q", "rotation_from": 0, "rotation_total": 10}})
    assert ex["con_tro_uu_tien"] == "P" and ex["con_tro_xoay_vong"] == "Q" and ex["xoay_vong_tu_vi_tri"] == "1/10"
    assert set(ex) <= set(al.RUN_LOG_COLS)


# ------------------------------------------------------------------ C. hub_review gọn


# ------------------------------------------------------------------ D. giữ ví có cảnh báo đỏ sau ví dịch vụ
def test_keep_red_alert_wallet_behind_service(tmp_path):
    from tracer.output import mark_behind_service
    p = _map()
    mark_behind_service(p, "hide")
    net = al.network_from_results([p])
    assert net["nodes"][A(3)]["behind"]
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    now = time.time()
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("k1", now - 86400, "r", json.dumps({"wallet": A(3), "level": "red", "ts": now - 86400})))
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("k2", now - 5 * 86400, "r", json.dumps({"wallet": A(4), "level": "red", "ts": now - 5 * 86400})))
    wt = tmp_path / "watch.txt"
    wt.write_text(f"{A(3)}\n{A(4)}\n", encoding="utf-8")
    kw = dict(conn=conn, drop_snipers=False, now=now)
    w = al.build_watch([A(0)], tmp_path / "nofile.csv", wt, {}, net, None, **kw, keep_red_days=3)
    assert A(3) in w and "cảnh báo đỏ" in w[A(3)] and A(4) not in w  # A(4): cảnh báo đỏ đã 5 ngày
    assert "ĐỎ" in al.watch_reason_vi(w[A(3)])
    w0 = al.build_watch([A(0)], tmp_path / "nofile.csv", wt, {}, net, None, **kw, keep_red_days=0)
    assert A(3) not in w0  # tắt -> như v19.1c
    wt.write_text("", encoding="utf-8")  # không có trong watch.txt vẫn được giữ (ví của cảnh báo đỏ)
    assert A(3) in al.build_watch([A(0)], tmp_path / "nofile.csv", wt, {}, net, None, **kw, keep_red_days=3)


# ------------------------------------------------------------------ 5. Hồ sơ dev


# ------------------------------------------------------------------ 6. So sánh nhiều đồng


# ------------------------------------------------------------------ menu
def test_run_bat_menu6_and_run_sh():
    raw = (ROOT / "run.bat").read_bytes()
    raw.decode("ascii")
    assert b"\n" not in raw.replace(b"\r\n", b"")
    text = raw.decode("ascii")
    assert text.count("(") == text.count(")")
    out, cmds = run_bat(text, [], ["6", 'CA1, "CA2"', "0"])
    assert cmds == ['.venv\\Scripts\\python trace.py --compare "CA1, CA2" --open']
    assert any("6. Ho so dev" in o for o in out)
    _, cmds = run_bat(text, [], ["6", "", "0"])
    assert cmds == ['.venv\\Scripts\\python trace.py --compare "" --open']
    _, cmds = run_bat(text, [], ["1"])
    assert cmds == [".venv\\Scripts\\python trace.py --resume --total-budget 75 --alerts --menu-choice 1 --open"]
    sh = (ROOT / "run.sh").read_text(encoding="utf-8")
    assert '6) read -r -p' in sh and 'trace.py --compare "$cas"' in sh and "1 -> 3 (tung CA) -> 2" in sh


def test_no_key_material_in_new_files():
    for f in ("tracer/plan.py", "tracer/profile.py", "tracer/compare.py", "tracer/runcache.py", "flag_rules.example.json"):
        t = (ROOT / f).read_text(encoding="utf-8")
        assert "api-key=" not in t and "HELIUS_API_KEY" not in t


# ================================================================== sửa lỗi v19.1c
CEX_PATH = Path(__file__).resolve().parent / "fixtures" / "synthetic_cex_path.json"
B2 = "FakeCexHotWa11etEXAMPLEExchange2xxxxxxxxxxx"  # synthetic exchange hot wallet


def test_review_h1_cex_hits_per_edge_on_example_map():
    from tracer.output import cex_hit_text, compute_cex_hits
    d = json.loads(CEX_PATH.read_text(encoding="utf-8"))
    old = d["cex_hits_v19"][EXAMPLE_C][0]
    assert old["hop"] == 2 and old["deposit_sol"] > 3425.0  # synthetic fixture (amounts rounded to 0.1 SOL)
    hits = [h for h in compute_cex_hits(d, 5)[EXAMPLE_C] if h["address"] == B2]
    near = [h for h in hits if h["hop"] == 2]
    assert all(h["withdraw_sol"] and not h["deposit_sol"] for h in near)  # tầng 2 chỉ có RÚT
    assert {h["counterparty"]: h["withdraw_sol"] for h in near} == {"FakeqbjjyyBwwVr4xrJ4RqioLCcRkAM2UhFY2em2mE7R": 1.8, "Fake451JnxoVcJhNdDfNci7ahm9EH91wqNLiD6a1e8HH": 7.8}
    assert "rút 1.80 SOL → Fake…mE7R (tầng 2)" in [cex_hit_text(h) for h in near][1]
    assert sum(h["deposit_sol"] for h in hits) < 1370.0 and all(h["hop"] <= 5 for h in hits)
    # ví NẠP SÀN (nghi) không phải ví sàn: không thành 'hit' riêng, và lệnh nạp của nó (tầng 6) không đếm 2 lần
    assert not any(h["address"].startswith("FakeQtCEhX") for h in compute_cex_hits(d, 0)[EXAMPLE_C])
    dep_suspect = [h for h in compute_cex_hits(d, 0)[EXAMPLE_C] if h["counterparty"].startswith("FakeQtCEhX")]
    assert len(dep_suspect) == 1 and dep_suspect[0]["deposit_sol"] > 2740.0 and dep_suspect[0]["via_deposit_suspect"] and dep_suspect[0]["hop"] == 6
    # ví sau ví dịch vụ bị bỏ
    behind = {n["id"] for n in d["nodes"] if n.get("behind_service")}
    assert not any(h["counterparty"] in behind for h in compute_cex_hits(d, 0)[EXAMPLE_C])


def test_review_h1_engine_cex_hits_direction_and_suspect():
    from test_v19 import T
    from tracer.engine import GraphBuilder, Params
    from tracer.labels import Label, LabelBook
    C = "CEXx" + "c" * 40
    trs = [T(C, A(0), 10.0, "w1"), T(A(0), A(1), 3.0, "s1"), T(A(1), C, 2.0, "d1")]
    lb = LabelBook({C: Label("Binance 9", "cex", "Binance")}, {})
    g = GraphBuilder(Params(direction="both"), lb, {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], ensure_fn=lambda *x: True,
                     accounts_fn=lambda ad: {x: {"exists": True, "owner": "11111111111111111111111111111111", "executable": False} for x in ad},
                     log=lambda *x: None)
    g.trace_seed(A(0))
    hs = g.cex_hits()[A(0)]
    w = [h for h in hs if h["withdraw_sol"]]
    assert w and w[0]["hop"] == 1 and w[0]["counterparty"] == A(0) and w[0]["withdraw_sol"] == 10
    assert all(h["withdraw_sol"] * h["deposit_sol"] == 0 for h in hs)  # mỗi cạnh 1 chiều


def _cursor_case(txs_fn, n=20):
    from test_v19 import _checker
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    w = A(0)
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (w, "sig0000", 1, 0))

    class R:
        sigs = [{"signature": f"sig{i:04d}", "blockTime": 1000 + i} for i in range(1, n + 1)][::-1]

        def get_signatures(self, a, before=None, until=None, limit=1000):
            return self.sigs if before is None else []

        def get_transactions(self, sigs):
            return txs_fn(sigs)

        def backup_too_long(self):
            return False
    chk = _checker(conn, [w])
    chk.rpc = R()
    chk.check_wallet(w)
    return conn.execute("SELECT last_sig FROM alert_cursor WHERE address=?", (w,)).fetchone()[0], chk


def test_review_h3_failed_tx_loads_do_not_move_cursor():
    cur, chk = _cursor_case(lambda sigs: [None] * len(sigs))  # repro_cursor.py của review
    assert cur == "sig0000" and chk.partial == 1 and any("tải lỗi" in e for e in chk.errors)
    # 13 giao dịch đầu (cũ nhất) tải được, giao dịch 14 lỗi -> con trỏ dừng ở sig0013, lần sau tải lại từ sig0014
    cur, chk = _cursor_case(lambda sigs: [None if s >= "sig0014" else {"slot": 1, "blockTime": 1}
                                          for s in sigs])
    assert cur == "sig0013" and chk.new_txs == 13
    cur, _ = _cursor_case(lambda sigs: [{"slot": 1} for _ in sigs])
    assert cur == "sig0020"


def test_review_h2_merge_prev_ages_recomputes_and_logs_pct():
    from tracer.output import merge_prev_map
    S = A(0)
    C = "CEXx" + "c" * 40

    def node(i, **k):
        return dict({"id": i, "label": "", "type": "wallet", "exchange": "", "depth": 1, "seeds": [S], "stop_reason": "",
                     "note": "", "role": "", "vol_in": 999.0, "vol_out": 999.0, "depth_by_seed": {S: 1}, "paths": [[S, i]]}, **k)
    new = {"meta": {"mode": "seed", "seed_info": {"address": S}}, "seeds": [{"address": S, "label": "D"}],
           "nodes": [node(S, type="seed", depth=0, depth_by_seed={S: 0}, paths=[[S]])],
           "edges": [], "flags": {}, "shared": []}
    old = {"meta": {"seed_info": {"address": S}},
           "nodes": [node(S, type="seed", depth=0, depth_by_seed={S: 0}, paths=[[S]]), node(A(1)), node(A(2), from_prev=True, prev_age=5),
                     node(C, type="cex", exchange="Binance", label="Binance 9", depth=2, depth_by_seed={S: 2})],
           "edges": [{"id": "e1", "from": S, "to": A(1), "sol": 4.0, "sol_eq": 4.0, "seeds": [S]},
                     {"id": "e2", "from": C, "to": A(1), "sol": 3.0, "sol_eq": 3.0, "seeds": [S]},
                     {"id": "e3", "from": S, "to": A(2), "sol": 1.0, "sol_eq": 1.0, "seeds": [S]}]}
    k = merge_prev_map(new, json.loads(json.dumps(old)), max_age=5)
    ids = {n["id"]: n for n in new["nodes"]}
    assert k == 2 and A(2) not in ids and new["meta"]["prev_merge"]["expired"] == 1  # A(2): 6 lần không thấy lại -> bỏ
    assert ids[A(1)]["prev_age"] == 1 and ids[A(1)]["vol_in"] == 7.0 and ids[A(1)]["vol_out"] == 0.0  # tính lại từ cạnh
    assert new["meta"]["seed_info"]["prev_pct"] == round(100 * 2 / 3, 1)
    h = new["cex_hits"][S]
    assert len(h) == 1 and h[0]["hop"] == 2 and h[0]["withdraw_sol"] == 3.0 and h[0]["from_prev"]
    new2 = {**new, "nodes": [n for n in new["nodes"] if n["id"] == S], "edges": []}
    merge_prev_map(new2, json.loads(json.dumps(old)), max_age=0)
    assert A(2) in {n["id"] for n in new2["nodes"]}  # 0 = giữ mãi như v19
    assert load_rules(None)["map"]["prev_keep_runs"] == 5


class _FunderRpc:
    def __init__(self, n, sender):
        self.sigs = [{"signature": f"f{i:05d}", "blockTime": 10_000 + i, "slot": i} for i in range(n)][::-1]  # mới -> cũ
        self.sender, self.pages = sender, 0

    def get_signatures(self, a, before=None, until=None, limit=1000):
        self.pages += 1
        i = 0 if before is None else [s["signature"] for s in self.sigs].index(before) + 1
        return self.sigs[i:i + limit]

    def get_transactions(self, sigs):
        out = []
        for s in sigs:
            snd = self.sender if s == "f00000" else "LATE" + "x" * 40
            out.append({"slot": 1, "transaction": {"message": {"accountKeys": [{"pubkey": snd, "signer": True}, {"pubkey": A(1)}]}},
                        "meta": {"preBalances": [10 ** 10, 0], "postBalances": [10 ** 9, 9 * 10 ** 9 - 5000], "err": None}})
        return out


def test_review_h4_first_funder_true_oldest_and_uncertain_flag():
    from tracer import holders as H
    F = "FUND" + "f" * 40
    conn = sqlite3.connect(":memory:")
    r = _FunderRpc(2500, F)
    f, ts, sure = H.first_funder_ex(r, A(1), conn, max_pages=5)
    assert (f, ts, sure) == (F, 10_000, True) and r.pages == 3  # lật 3 trang tới giao dịch đầu tiên
    assert H.first_funder_ex(r, A(1), conn)[2] is True and r.pages == 3  # nhớ trong cache.db
    conn2 = sqlite3.connect(":memory:")
    f2, _, sure2 = H.first_funder_ex(_FunderRpc(2500, F), A(1), conn2, max_pages=1)
    assert f2 != F and sure2 is False  # dừng ở trang đầy -> 'chưa chắc'
    conn.execute("INSERT OR REPLACE INTO holder_funder VALUES (?,?,?,?)", (A(2), F, 1, int(time.time())))  # kết quả cũ v19 (mới tra)
    assert H.first_funder_ex(r, A(2), conn)[2] is False
    assert H.first_funder(r, A(1), conn) == (F, 10_000)
    assert "chưa chắc" in H.FUNDER_UNSURE and H.DEFAULT_HOLDERS["funder_max_pages"] == 5


def test_review_m6_atomic_writes(tmp_path, monkeypatch):
    from tracer import fileutil
    from tracer.flags import update_holder_watch
    p = tmp_path / "watch.txt"
    fileutil.atomic_write_text(p, "cu")
    real = fileutil.os.replace

    def boom(a, b):
        raise PermissionError("khoá")
    monkeypatch.setattr(fileutil.os, "replace", boom)
    monkeypatch.setattr(fileutil.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        fileutil.atomic_write_text(p, "moi")
    assert p.read_text(encoding="utf-8") == "cu" and not list(tmp_path.glob(".*.tmp"))  # file cũ còn nguyên
    monkeypatch.setattr(fileutil.os, "replace", real)
    update_holder_watch(p, {}, 7)  # watch.txt ghi qua atomic_write_text
    assert p.read_text(encoding="utf-8").startswith("cu") and not list(tmp_path.glob(".*.tmp"))
    assert (ROOT / "tracer" / "flags.py").read_text(encoding="utf-8").count("atomic_write_text(path,") == 2
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert '_atomic_write(sd / "data.json"' in src
    assert "atomic_write_text(out_dir / d[\"_dir\"] / \"data.json\"" in (ROOT / "tracer" / "finalize.py").read_text(encoding="utf-8")


def test_review_example_rules_in_sync_with_code():
    from tracer.flags import DEFAULT_RULES
    from tracer.holders import DEFAULT_HOLDERS
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["reactivated"]["idle_days"] == 90

    def missing(a, b, pre=""):
        out = []
        for k, v in a.items():
            if k.startswith("_"):
                continue
            if k not in b:
                out.append(pre + k)
            elif isinstance(v, dict) and isinstance(b[k], dict):
                out += missing(v, b[k], pre + k + ".")
        return out
    assert missing(DEFAULT_RULES, ex) == [] and missing(al.DEFAULT_ALERTS, ex["alerts"]) == []
    # holders.service_min_tx_per_day cố ý không có trong bản mẫu (dùng chung services.min_tx_per_day – xem test_v15)
    assert missing(DEFAULT_HOLDERS, ex["holders"]) == ["service_min_tx_per_day"]
