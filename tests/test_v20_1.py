"""v20.1: sửa theo rà soát nội bộ – M1..M6, C3, L1..L7, SyntaxWarning, trần tốc độ gói Helius FREE, trọng số credit."""
import json
import os
import sqlite3
import threading
import time
import warnings
from concurrent.futures import Future
from pathlib import Path

import pytest

import trace as tr
from tracer import rpc as rp
from tracer.config import RpcConfig

from test_v19 import A, T

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _iso():
    saved = list(rp._ALL_RPC)
    rp._ALL_RPC.clear()
    saved_run = dict(tr.RUN)
    tr.RUN.clear()
    yield
    rp._ALL_RPC.clear()
    rp._ALL_RPC.extend(saved)
    tr.RUN.clear()
    tr.RUN.update(saved_run)
    rp.STOP["reason"] = ""


def _fake_rpc():
    r = object.__new__(rp.SolanaRpc)
    r.credits, r.calls, r.enh_calls = 0, 0, 0
    rp._ALL_RPC.append(r)
    return r


def _graph(trs, cex=None):
    from tracer.engine import GraphBuilder, Params
    from tracer.labels import Label, LabelBook
    lb = LabelBook({c: Label(f"Binance {i}", "cex", "Binance") for i, c in enumerate(cex or [])}, {})
    g = GraphBuilder(Params(direction="both"), lb, {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], ensure_fn=lambda *x: True,
                     accounts_fn=lambda ad: {x: {"exists": True, "owner": "11111111111111111111111111111111",
                                                 "executable": False} for x in ad},
                     log=lambda *x: None)
    return g


# ---------- M1: luật cex_deposit chỉ tính ví sàn THẬT ----------
def test_m1_cex_deposit_rule_uses_real_cex_both_ends():
    from tracer.flags import is_real_cex_node, load_rules, seed_rule_hits
    from tracer.output import is_real_cex
    C = "CEXx" + "c" * 40
    trs = [T(A(0), A(1), 5.0, "s1"), T(A(1), C, 4.0, "d1")]
    g = _graph(trs, [C])
    g.trace_seed(A(0))
    n1 = g.nodes[A(1)]
    n1.type, n1.role, n1.stop_reason = "cex", "cex_deposit", "cex_deposit"  # A(1) = ví NẠP SÀN (nghi)
    rules = load_rules(None)
    hits = [h for h in seed_rule_hits(g, A(0), lambda a: [], {}, rules) if h["rule"] == "cex_deposit"]
    srcs = {h["address"] for h in hits}
    assert A(0) not in srcs  # chuyển vào ví nạp-nghi KHÔNG còn bị coi là 'nạp vào sàn'
    assert A(1) in srcs  # ví nạp-nghi -> sàn thật: cạnh nạp thật, giờ được ghi nhận
    assert not is_real_cex_node(n1) and is_real_cex_node(g.nodes[C])
    assert is_real_cex({"type": "cex"}) and not is_real_cex({"type": "cex", "role": "cex_deposit"})


# ---------- M2: quỹ credit mềm cho từng ví dev ----------
def test_m2_per_dev_credit_cap_proportional_and_carry_over():
    r = _fake_rpc()
    rp.set_credit_budget(1000, "bản đồ")
    s1, s2, s3 = A(1), A(2), A(3)
    cap = tr._dev_credit_cap({}, [s1, s2, s3], {s1: 0.5, s2: 0.3, s3: 0.2}, s1)
    assert cap == pytest.approx(500) and rp.DEV_BUDGET["limit"] == pytest.approx(500)
    r.credits = 200  # ví 1 chỉ dùng 200 -> phần dư chuyển cho ví sau
    assert not rp.dev_budget_reached()
    cap2 = tr._dev_credit_cap({}, [s2, s3], {s1: 0.5, s2: 0.3, s3: 0.2}, s2)
    assert cap2 == pytest.approx(800 * 0.3 / 0.5)
    r.credits += 480
    assert rp.dev_budget_reached()
    assert tr._dev_credit_cap({}, [s3], {}, s3) == 0 and rp.DEV_BUDGET["limit"] == 0  # ví cuối dùng hết phần còn lại
    assert tr._dev_credit_cap({"budget": {"per_dev_credit": False}}, [s1, s2], {}, s1) == 0
    rp.set_credit_budget(0)
    assert tr._dev_credit_cap({}, [s1, s2], {}, s1) == 0  # không đặt quỹ -> không chia


def test_m2_engine_stops_with_dev_credit_label_and_pass2_accepts_it():
    trs = [T(A(0), A(1), 5.0, "s1"), T(A(1), A(2), 4.0, "s2"), T(A(2), A(3), 3.0, "s3")]
    g = _graph(trs)
    calls = []
    g.stop_fn = lambda: (calls.append(1) and False) or ("dev_credit" if len(calls) > 1 else False)
    g.trace_seed(A(0))
    st = g.seed_status[A(0)]
    assert st["limit"] == "dev_credit" and not st["complete"]
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert '"dev_credit": "hết phần credit của ví dev này' in src and '("dev_credit",) if more_credit' in src


# ---------- M5: ghi dồn quỹ định kỳ + trọng số credit chỉnh được ----------
def test_m5_periodic_budget_sync_no_double_count(tmp_path, monkeypatch):
    f = tmp_path / "run_budget_x.json"
    f.write_text(json.dumps({"limit": 1000, "used": 100}), encoding="utf-8")
    monkeypatch.setenv(tr.BUDGET_ENV, str(f))
    r = _fake_rpc()
    tr.RUN["cr0"] = rp.credit_total()
    tr._install_budget_sync({"budget": {"sync_every_credit": 50}})
    r._add_credits(30)
    assert json.loads(f.read_text(encoding="utf-8"))["used"] == 100  # chưa đủ 50
    r._add_credits(30)
    assert json.loads(f.read_text(encoding="utf-8"))["used"] == 160  # đủ 50 -> ghi dồn (bị kill lúc này vẫn còn số)
    assert tr.total_left({}) == pytest.approx(840)  # không trừ 2 lần
    r._add_credits(10)
    assert tr.total_left({}) == pytest.approx(830)
    tr._add_used_to_file()  # lần cuối: chỉ cộng phần chưa ghi
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["used"] == 170 and d["steps"][-1]["credit"] == 70
    assert not list(tmp_path.glob(".*.tmp"))


def test_m5_credit_weights_configurable():
    from tracer.flags import load_rules
    cw = load_rules(None)["credit_weights"]
    assert cw["getTransaction"] == 1 and cw["getSignaturesForAddress"] == 1 and cw["default"] == 1
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["credit_weights"]["getTransaction"] == 1 and "bảng điều khiển" in ex["credit_weights"]["_ghi_chu"].lower()
    rp.set_credit_weights({"getTransaction": 10, "getSignaturesForAddress": 10, "enhanced": 120, "_ghi_chu": "x"})
    assert rp.credit_weight("getTransaction") == 10 and rp.credit_weight("getSlot") == 1 and rp.ENHANCED_CREDIT == 120
    r = _fake_rpc()
    r._post = lambda payload, cost=1, method="": {"result": []}
    r.call("getTransaction", ["x"])
    r.call("getAccountInfo", ["x"])
    assert r.credits == 11
    rp.set_credit_weights({})
    assert rp.credit_weight("getTransaction") == 1 and rp.credit_weight("getProgramAccounts") == 10
    assert "credit_weights" in (ROOT / "docs" / "HUONG_DAN_CHI_TIET.md").read_text(encoding="utf-8")


# ---------- M3: dọn ví đã tải trước không còn trong hàng đợi ----------
def _fut():
    return Future()


def test_m3_prefetch_prune_and_lru():
    from tracer.fetcher import Fetcher
    f = object.__new__(Fetcher)
    f._pre = {a: (None, _fut()) for a in ("a", "b", "c")}
    futs = {a: v[1] for a, v in f._pre.items()}
    assert f.prune_prefetch({"b"}) == 2 and list(f._pre) == ["b"]
    assert futs["a"].cancelled() and futs["c"].cancelled() and not futs["b"].cancelled()
    f._pre.update({x: (None, _fut()) for x in ("d", "e")})
    assert f._evict_prefetch(2) == 1 and list(f._pre) == ["d", "e"]  # bỏ mục CŨ nhất
    assert f.prefetch_dropped == 3
    assert f.prune_prefetch(()) == 2 and f._pre == {}


def test_m3_engine_calls_prune_with_queue():
    trs = [T(A(0), A(i), 5.0 + i, f"s{i}") for i in range(1, 5)] + [T(A(1), A(9), 3.0, "x")]
    g = _graph(trs)
    pre, pruned = [], []
    g.prefetch_fn, g.prefetch_k = pre.append, 2
    g.prefetch_prune_fn = pruned.append
    g.trace_seed(A(0))
    assert pruned and all(isinstance(x, set) for x in pruned)
    assert "prefetch_prune_fn = fetcher.prune_prefetch" in (ROOT / "trace.py").read_text(encoding="utf-8")


# ---------- M4: luồng phụ dừng khi Ctrl+C ----------
def test_m4_worker_stop_event_blocks_rpc_and_pages():
    from tracer.fetcher import Fetcher
    ev = threading.Event()
    ev.set()
    r = _fake_rpc()
    with pytest.raises(rp.WorkerStopped):
        rp.run_with_stop(ev, r._post, {"jsonrpc": "2.0"})
    assert not rp.stop_requested()  # luồng chính không bị ảnh hưởng

    class R:
        n = 0

        def get_signatures(self, a, before=None, until=None, limit=1000):
            R.n += 1
            ev2.set()  # Ctrl+C trong lúc đang tải trang 1
            return [{"signature": f"s{R.n}{i}", "slot": i} for i in range(1000)]
    ev2 = threading.Event()
    f = object.__new__(Fetcher)
    f.rpc = R()
    with pytest.raises(rp.WorkerStopped):
        rp.run_with_stop(ev2, f._list_signatures, A(1), None, 5000, None, 0)
    assert R.n == 1  # không tải trang 2


def test_m4_alerts_over_and_fetcher_close_set_event():
    from tracer import alerts as al
    c = object.__new__(al.AlertChecker)
    c.rpc_stop = lambda: False
    c.deadline = None
    ev = threading.Event()
    assert rp.run_with_stop(ev, c._over, False) is False
    ev.set()
    assert rp.run_with_stop(ev, c._over, False) is True
    src = (ROOT / "tracer" / "alerts.py").read_text(encoding="utf-8")
    assert "ex.submit(run_with_stop, stop_ev, self.fetch_wallet" in src and src.count("stop_ev.set()") >= 2
    from tracer.fetcher import Fetcher
    f = object.__new__(Fetcher)
    f.prefetch_n, f.refresh, f.done, f.watch = 1, False, set(), set()
    f.resync_hours = f.resync_hours_watch = 24
    f.max_sigs = 100
    f._pre = None

    class C:
        def get_sync(self, a):
            return None
    f.cache = C()
    gate = threading.Event()
    f._list_signatures = lambda *a: gate.wait(2)
    assert f.prefetch([A(1)]) == 1
    ev_ = f._pre_stop
    f.close_prefetch()
    gate.set()
    assert ev_.is_set()


# ---------- M6: file quỹ riêng cho mỗi lượt chạy ----------
def test_m6_budget_file_per_run(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    old = tmp_path / "data" / "run_budget_20200101_000000_1.json"
    old.write_text("{}", encoding="utf-8")
    os.utime(old, (time.time() - 3 * 86400,) * 2)
    p = tr._new_budget_file()
    assert p.name.startswith("run_budget_") and str(os.getpid()) in p.name and not old.exists()
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert 'DATA_DIR / "run_budget.json"' not in src
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"budget": {"run_total_credit": 500}}), encoding="utf-8")
    seen = []

    def runner(cmd):
        seen.append(tr.os.environ[tr.BUDGET_ENV])
        return 0
    a = tr.parse_args(["--all", "--out", str(tmp_path / "out"), "--flag-rules", str(rules)])
    tr.run_all(a, runner=runner)
    assert seen and all(Path(x).name.startswith("run_budget_2") for x in seen)
    assert not Path(seen[0]).exists()  # dọn file của chính lượt này


# ---------- C3: hạn mức – từ khoá hẹp, không giảm tốc vĩnh viễn, ghi an toàn ----------
def test_c3_quota_markers_narrow():
    assert rp.is_quota_body('{"error":{"code":-32429,"message":"max usage reached"}}')
    assert rp.is_no_credit("Max usage reached") and rp.is_quota_body("invalid api key")
    assert not rp.is_quota_body("rate limited: too many requests, upgrade for higher limits")
    assert not rp.is_quota_body("credits remaining 10")
    assert rp._reason_vi("HTTP 429: upgrade your plan") == "Helius báo quá tải (HTTP 429)"


def test_c3_quota_wait_slowdown_ramps_back():
    lim = rp.RateLimiter(8)
    lim.halve()
    assert lim.rps == pytest.approx(4) and lim.base_interval == pytest.approx(1 / 8)
    lim.last_slow = lim.last_429 = time.monotonic() - 100
    for _ in range(20):
        lim.last_slow = lim.last_429 = time.monotonic() - 100
        lim.ramp_up(30, 0.1)
    assert lim.rps == pytest.approx(8)  # quay lại tốc độ gốc
    src = (ROOT / "tracer" / "rpc.py").read_text(encoding="utf-8")
    assert "l_.base_interval = max(l_.base_interval" not in src


def test_c3_atomic_writes_html_hub_holders():
    for f, needle in (("output.py", "atomic_write_text(out_path, html)"), ("hub.py", "atomic_write_text(p, PAGE.replace"),
                      ("hub.py", "atomic_write_text(path, f\"window.HUB"), ("holders.py", "atomic_write_text(p_txt"),
                      ("holders.py", "atomic_write_text(p_html")):
        assert needle in (ROOT / "tracer" / f).read_text(encoding="utf-8"), (f, needle)


def test_rps_hard_cap_free_plan(monkeypatch):
    from tracer import config as cf
    monkeypatch.setenv("HELIUS_API_KEY", "k" * 36)
    monkeypatch.setenv("RPC_RPS", "40")
    monkeypatch.delenv("RPC_URL", raising=False)
    ch = cf.load_rpc_chain()
    assert ch[0].rps == 10 and ch[-1].kind == "public" and ch[-1].rps == pytest.approx(0.3)
    monkeypatch.delenv("RPC_RPS")
    assert cf.load_rpc_chain()[0].rps == 8 and cf.load_rpc_config().rps == 8
    assert cf.load_rpc_chain(rps=50)[0].rps == 10
    assert rp.capped_rps(RpcConfig(url="x", kind="helius", rps=30, workers=1, batch_size=1)) == 8  # v20.7: trần 8
    rp.RPC_POLICY["max_rps"] = 6.0
    try:
        assert rp.capped_rps(RpcConfig(url="x", kind="helius", rps=8, workers=1, batch_size=1)) == 6
    finally:
        rp.RPC_POLICY["max_rps"] = 8.0
    from tracer.flags import load_rules
    assert load_rules(None)["rpc"]["max_rps"] == 8


# ---------- L1: chia thời gian ----------
def test_l1_time_plan_many_done_and_exact_match(tmp_path):
    from tracer.plan import dev_activity, time_plan
    done = {A(i): True for i in range(10)}
    plan = time_plan([A(i) for i in range(11)], {}, done, {"min_share": 0.1})
    assert plan[A(10)] >= 0.5 and sum(plan.values()) == pytest.approx(1.0)
    p = tmp_path / "alerts.csv"
    p.write_text("thoi_gian_utc7,vi_dev_goc\n2026-10-17 10:00:00,Dev Token EXAMPLE_C (Fake…x5Pv)\n"
                 "2026-10-17 10:00:00,Dev Token EXAMPLE_C (Fake…x5Pv) | Dev Token EXAMPLE_B (Fake…XKPt)\n", encoding="utf-8")
    seeds = {"FakepaKRLzkJpGCt9JiBDJDYghRJRcta9Kz54gZ5x5Pv": {"label": "Dev Token EXAMPLE_C"},
             "FakeDqh1WTcg1qJxr48Fpa6eFHkKoyCco7BYgo8QXKPt": {"label": "Dev Token EXAMPLE_B"},
             "FakeqSAXmVWJuCMC5wQr3JwV6HFL9nWtAZodEVBEW9Rz": {"label": "Dev Token Cat"}}  # nhãn ngắn là chuỗi con của 'EXAMPLE_C'
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 10, 17, 12, tzinfo=timezone(timedelta(hours=7))).timestamp()
    act = dev_activity(p, seeds, 3, now)
    assert act["FakepaKRLzkJpGCt9JiBDJDYghRJRcta9Kz54gZ5x5Pv"] == 2 and act["FakeDqh1WTcg1qJxr48Fpa6eFHkKoyCco7BYgo8QXKPt"] == 1
    assert act["FakeqSAXmVWJuCMC5wQr3JwV6HFL9nWtAZodEVBEW9Rz"] == 0


# ---------- L2: đếm credit an toàn đa luồng ----------
def test_l2_credit_counting_thread_safe():
    r = _fake_rpc()

    def work():
        for _ in range(2000):
            r._add_credits(1)
    ts = [threading.Thread(target=work) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert r.credits == 16000


# ---------- L3: Retry-After dạng ngày giờ + trả lại cỡ lô ----------
def test_l3_retry_after_http_date_and_batch_restore():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    assert rp.parse_retry_after("3") == 3 and rp.parse_retry_after("1.5") == 1.5 and rp.parse_retry_after(None) is None
    d = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=20), usegmt=True)
    assert 15 <= rp.parse_retry_after(d) <= 20
    assert rp.parse_retry_after("garbage") is None and rp.parse_retry_after("9999") == 120
    r = rp.SolanaRpc(RpcConfig(url="http://x", kind="helius", rps=8, workers=1, batch_size=10), log=lambda *a: None)
    old_bs = rp.RPC_POLICY["tx_batch_size"]
    rp.RPC_POLICY["tx_batch_size"] = 10.0  # v20.7: mặc định 5; kiểm tra cơ chế hạ/trả lô với lô 10
    try:
        r._shrink_batch()
        assert r.tx_batch_size() == 5
        r._maybe_restore_batch()
        assert r.tx_batch_size() == 5  # vừa bị 429 -> chưa trả
        r._batch_shrunk_at = r._last_429 = time.monotonic() - 1000
        r._maybe_restore_batch()
        assert r.tx_batch_size() == 10
    finally:
        rp.RPC_POLICY["tx_batch_size"] = old_bs


# ---------- L4: đối tác là ví dịch vụ được ghi chú ----------
def test_l4_cex_hit_via_service_annotated():
    from tracer.output import cex_hit_text, compute_cex_hits
    C, S = "CEXx" + "c" * 40, A(0)
    pl = {"meta": {"mode": "seed", "seed_info": {"address": S}},
          "seeds": [{"address": S, "label": "Dev"}],
          "nodes": [{"id": S, "type": "seed", "depth": 0, "depth_by_seed": {S: 0}},
                    {"id": A(1), "type": "wallet", "depth": 1, "depth_by_seed": {S: 1}, "stop_reason": "service_suspect"},
                    {"id": A(2), "type": "wallet", "depth": 1, "depth_by_seed": {S: 1}},
                    {"id": C, "type": "cex", "label": "Binance 2", "exchange": "Binance"}],
          "edges": [{"from": C, "to": A(1), "sol_eq": 819.9, "seeds": [S]}, {"from": C, "to": A(2), "sol_eq": 1.29, "seeds": [S]}]}
    hs = compute_cex_hits(pl, 5)[S]
    assert [h["counterparty"] for h in hs] == [A(2), A(1)]  # ví dịch vụ xếp sau
    assert hs[1]["via_service"] and not hs[0]["via_service"]
    assert "qua ví DỊCH VỤ nghi" in cex_hit_text(hs[1]) and "DỊCH VỤ" not in cex_hit_text(hs[0])
    assert "x.via_service" in (ROOT / "tracer" / "template.html").read_text(encoding="utf-8")


# ---------- L5: finalize – khối lượng trước cờ dịch vụ, min_len, cờ luật ví cũ ----------
def test_l5_finalize_order_minlen_and_prev_rule_hits():
    from tracer.output import finalize_payload, merge_prev_map
    S = A(0)

    def node(i, **k):
        return dict({"id": A(i), "type": "wallet", "depth": 1, "depth_by_seed": {S: 1}, "label": "", "note": "",
                     "stop_reason": "", "paths": [[S, A(i)]], "seeds": [S], "vol_in": 0, "vol_out": 0}, **k)
    new = {"meta": {"mode": "seed", "seed_info": {"address": S}, "chain_min_len": 4,
                    "depth_cfg": {"cap": 12, "ratio": 0, "min_sol": 0.1, "service_sol": 10000, "behind": "keep"}},
           "seeds": [{"address": S, "label": "Dev"}],
           "nodes": [dict(node(0), type="seed", depth=0)],
           "edges": [], "rule_hits": []}
    old = {"meta": {"seed_info": {"address": S}},
           "nodes": [dict(node(0), type="seed", depth=0), node(1), node(2)],
           "edges": [{"from": S, "to": A(1), "sol_eq": 20000.0, "seeds": [S]}, {"from": A(1), "to": A(2), "sol_eq": 1, "seeds": [S]}],
           "rule_hits": [{"address": A(1), "rule": "split", "level": "orange", "reason": "x"},
                         {"address": A(7), "rule": "split", "level": "orange", "reason": "ví đã bỏ"}]}
    assert merge_prev_map(new, old, 5) == 2
    n1 = next(n for n in new["nodes"] if n["id"] == A(1))
    assert n1["stop_reason"] == "service_suspect"  # khối lượng gộp từ cạnh cũ (20000 SOL) -> gắn cờ dịch vụ
    assert [h["address"] for h in new["rule_hits"]] == [A(1)] and new["rule_hits"][0]["from_prev"]
    assert new["meta"]["chain_min_len"] == 4
    p = {"meta": {}, "nodes": [], "edges": []}
    finalize_payload(p)
    assert p["meta"]["chain_min_len"] == 3


# ---------- L6: ví cấp tiền 'chưa chắc' ----------
def test_l6_unsure_funder_recheck_cluster_and_cache_sure():
    from tracer import holders as H
    from test_v20 import _FunderRpc
    F = "FUND" + "f" * 40
    conn = sqlite3.connect(":memory:")
    H.first_funder_ex(_FunderRpc(2500, F), A(1), conn, max_pages=1)  # 'chưa chắc'
    r = _FunderRpc(2500, F)
    assert H.first_funder_ex(r, A(1), conn, recheck_days=7)[2] is False and r.pages == 0  # còn mới -> dùng cache
    conn.execute("UPDATE holder_funder SET checked=? WHERE addr=?", (int(time.time()) - 8 * 86400, A(1)))
    assert H.first_funder_ex(r, A(1), conn, max_pages=5, recheck_days=7) == (F, 10_000, True) and r.pages == 3
    hs = [{"owner": A(i), "funder": F, "amount": 1, "funder_uncertain": i < 3} for i in range(4)]
    assert H.funder_clusters([dict(h) for h in hs]) == []  # chỉ 1 holder chắc chắn -> không thành cụm
    assert len(H.funder_clusters([dict(h) for h in hs], include_unsure=True)) == 1
    assert H.DEFAULT_HOLDERS["funder_recheck_days"] == 7 and H.DEFAULT_HOLDERS["cluster_unsure_funder"] is False
    # cache bản đồ: reached_end nhưng CHƯA tải giao dịch cũ nhất -> chưa chắc
    c2 = sqlite3.connect(":memory:")
    from tracer.cache import SCHEMA as CS
    c2.executescript(CS)
    c2.execute("INSERT INTO transfers (sig, src, dst, asset, amount, block_time) VALUES ('t5', ?, ?, 'SOL', 1.0, 500)", (F, A(2)))
    c2.execute("INSERT INTO addr_sync (address, reached_end) VALUES (?, 1)", (A(2),))
    c2.execute("INSERT INTO addr_sigs (address, sig, slot, err) VALUES (?, 't0', 1, 0)", (A(2),))
    assert H.first_funder_ex(None, A(2), c2) == (F, 500, False)
    c2.execute("DELETE FROM holder_funder")
    c2.execute("INSERT INTO txs (sig) VALUES ('t0')")
    assert H.first_funder_ex(None, A(2), c2) == (F, 500, True)


# ---------- L7 + SyntaxWarning ----------
def test_l7_atomic_tmp_unique_and_crlf_option(tmp_path, monkeypatch):
    from tracer import fileutil
    names = []
    real_open = open

    def spy(p, *a, **k):
        names.append((Path(p).name, k.get("newline")))
        return real_open(p, *a, **k)
    monkeypatch.setattr("builtins.open", spy)
    fileutil.atomic_write_text(tmp_path / "w.txt", "a\nb")
    fileutil.atomic_write_text(tmp_path / "w.txt", "a\nb", newline=None)
    monkeypatch.setattr("builtins.open", real_open)
    assert names[0][0] != names[1][0] and str(threading.get_ident()) in names[0][0]
    assert names[0][1] == "" and names[1][1] is None  # watch.txt: xuống dòng theo hệ điều hành (CRLF trên Windows)
    assert (ROOT / "tracer" / "flags.py").read_text(encoding="utf-8").count("newline=None)  # v20") == 2


def test_no_syntax_warning_holders():
    src = (ROOT / "tracer" / "holders.py").read_text(encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        compile(src, "holders.py", "exec")


def test_readme_notes_v20_1():
    t = (ROOT / "docs" / "HUONG_DAN_CHI_TIET.md").read_text(encoding="utf-8")
    assert "v20.1" in t and "run_cache.db" in t and "72" in t and "10 req/s" in t
