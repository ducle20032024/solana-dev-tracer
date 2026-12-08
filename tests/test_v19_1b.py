"""v19.1b: xoay vòng tiến dần (cả ví ưu tiên), ví ưu tiên tối đa 40% thời gian, RPC dự phòng (cảnh báo / thử lại / dừng),
ví 'sau ví dịch vụ' (ẩn, không theo dõi, tuỳ chọn cắt)."""
import csv
import json
import sqlite3
import time
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import rpc as rp
from tracer.config import RpcConfig
from tracer.flags import load_rules
from tracer.output import mark_behind_service

from test_v19 import A, _checker


def _conn_with_priority(n_pri):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    pris = [A(i, "P") for i in range(n_pri)]
    for p_ in pris:
        conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", (p_, time.time(), "r", json.dumps({"wallet": p_, "origin": "Dev"})))
    return conn, pris


def _run(conn, watch, monkeypatch, budget=600, step=60, seeds=(A(0),)):
    chk = _checker(conn, list(seeds))
    clock = {"t": 0}
    done = []

    def fake(a, *x, **k):
        done.append(a)
        clock["t"] += 1
    chk.check_wallet = fake
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * step)
    chk.run(watch, budget_s=budget)
    return chk, done


# ------------------------------------------------------------------ 1. xoay vòng tiến dần
def test_priority_capped_at_40pct_and_rotation_gets_time(monkeypatch):
    conn, pris = _conn_with_priority(148)  # ví dụ: 148 ví ưu tiên
    rot = [A(i, "R") for i in range(796)]
    watch = {A(0): "ví dev", **{p: "có cảnh báo" for p in pris}, **{r: "cờ orange" for r in rot}}
    chk, done = _run(conn, watch, monkeypatch, budget=30 * 60, step=20)  # ~90 ví trong 30 phút
    assert done[0] == A(0)
    c = chk.coverage
    assert 0 < c["priority_checked"] < 148 and c["rotation_checked"] > 0  # trước: xoay vòng = 0
    # v20.3: thứ tự ví dev -> ví vừa cảnh báo -> xoay vòng; xoay vòng giữ tối đa ~30% thời gian (trước: ưu tiên chỉ 40%)
    assert c["priority_checked"] <= 0.7 * 90 + 2 and c["rotation_checked"] >= 0.3 * 90 - 3
    assert "chưa đủ" in al.coverage_text(c) and "kiểm tra đủ" not in al.coverage_text(c).split("·")[1]


def test_coverage_grows_across_runs_for_both_lists(monkeypatch):
    conn, pris = _conn_with_priority(30)
    rot = [A(i, "R") for i in range(60)]
    watch = {A(0): "ví dev", **{p: "x" for p in pris}, **{r: "y" for r in rot}}
    seen = set()
    for _ in range(12):  # v20.3: xoay vòng chỉ giữ ~30% thời gian khi danh sách ưu tiên chưa xong -> cần thêm vài lần
        chk, done = _run(conn, watch, monkeypatch, budget=20 * 60, step=60)  # ~20 ví / lần
        assert done[0] == A(0)
        seen |= set(done)
    assert set(pris) <= seen and set(rot) <= seen  # sau vài lần phủ hết cả 2 nhóm


def test_dev_wallet_checked_even_when_out_of_time(monkeypatch):
    conn, pris = _conn_with_priority(5)
    watch = {A(0): "ví dev", A(1): "ví dev", **{p: "x" for p in pris}}
    chk, done = _run(conn, watch, monkeypatch, budget=30, step=60, seeds=(A(0), A(1)))
    assert done[:2] == [A(0), A(1)] and len(done) == 2


def test_priority_share_configurable():
    # v20.3: thay priority_time_share (40%, tính cả thời gian ví dev) bằng phần giữ cho xoay vòng (tối đa ~30%)
    assert "priority_time_share" not in al.alert_rules({})
    assert al.alert_rules({})["rotation_time_share_max"] == 0.3
    assert al.alert_rules({"alerts": {"rotation_time_share_max": 0.2}})["rotation_time_share_max"] == 0.2


def test_coverage_text_full():
    t = al.coverage_text({"devs": 4, "priority_total": 10, "priority_checked": 10, "rotation_total": 5, "rotation_checked": 5})
    assert "(đủ)" in t and "phần còn lại" not in t


# ------------------------------------------------------------------ 2. RPC dự phòng
class Resp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body
        self.text = json.dumps(body)
        self.headers = {}

    def json(self):
        return self._b


def _rpc(monkeypatch, plan):
    hel = RpcConfig(url="https://mainnet.helius-rpc.com/?api-key=SECRET", kind="helius", rps=1000, workers=1, batch_size=1,
                    secrets=["SECRET"])
    pub = RpcConfig(url="https://api.mainnet-beta.solana.com", kind="public", rps=1000, workers=1, batch_size=1)
    logs = []
    r = rp.SolanaRpc([hel, pub], max_retries=8, log=logs.append)
    calls = []

    def post(url, json=None, timeout=None):
        calls.append(url)
        return plan(url, json)
    monkeypatch.setattr(r.session, "post", post)
    monkeypatch.setattr(rp.time, "sleep", lambda s: None)
    monkeypatch.setitem(rp.RPC_POLICY, "stop_when_no_credit", 0)  # v19.1c: kiểm tra nhánh chuyển dự phòng
    return r, logs, calls


def test_switch_warns_with_reason_and_never_leaks_key(monkeypatch):
    rp.set_rpc_policy({"retry_primary_min": 5, "max_backup_min": 10})

    def plan(url, body):
        if "helius" in url:
            return Resp(429, {"error": "max usage reached, upgrade"})
        return Resp(200, {"result": 1})
    r, logs, _ = _rpc(monkeypatch, plan)
    r.call("getAccountInfo", ["x"])
    assert r.on_backup() and r.n_switches == 1
    msg = " ".join(logs)
    assert "CẢNH BÁO" in msg and "hết credit" in msg and "SECRET" not in msg
    s = rp.rpc_summary()
    assert "dự phòng công khai" in s and "SECRET" not in s


def test_retry_primary_and_switch_back(monkeypatch):
    rp.set_rpc_policy({"retry_primary_min": 0.001, "max_backup_min": 10})
    state = {"down": True}

    def plan(url, body):
        if "helius" in url:
            return Resp(429, {"error": "max usage reached"}) if state["down"] else Resp(200, {"result": 7})
        return Resp(200, {"result": 1})
    r, logs, _ = _rpc(monkeypatch, plan)
    r.call("getAccountInfo", ["x"])
    assert r.on_backup()
    state["down"] = False
    r._last_probe = 0
    r.call("getAccountInfo", ["x"])
    assert not r.on_backup() and r.n_back == 1 and any("trở lại" in x for x in logs)
    assert r.backup_seconds() >= 0 and r.backup_since is None


def test_backup_too_long_stops_alert_step(monkeypatch):
    rp.set_rpc_policy({"retry_primary_min": 0, "max_backup_min": 1})

    def plan(url, body):
        return Resp(429, {"error": "max usage reached"}) if "helius" in url else Resp(200, {"result": 1})
    r, logs, _ = _rpc(monkeypatch, plan)
    r.call("getAccountInfo", ["x"])
    r.backup_since -= 120  # đã dùng dự phòng 2 phút > 1 phút
    assert r.backup_too_long()
    conn, pris = _conn_with_priority(0)
    watch = {A(0): "ví dev", **{A(i, "R"): "x" for i in range(10)}}
    chk = _checker(conn, [A(0)])
    chk.rpc = r
    done = []
    chk.check_wallet = lambda a, *x, **k: done.append(a)
    chk.run(watch, budget_s=3600)
    assert done == [] and chk.rpc_stopped  # v19.1c: dừng do RPC áp cả ví dev


def test_rpc_policy_defaults_and_run_log_summary(tmp_path):
    rules = load_rules(None)
    # v20 thêm khoá mới (tự giảm tốc khi 429, lô getTransaction) -> chỉ kiểm tra các khoá v19.1b giữ nguyên
    assert {k: rules["rpc"][k] for k in ("retry_primary_min", "max_backup_min", "stop_when_no_credit", "quota_waits")} == \
        {"retry_primary_min": 5, "max_backup_min": 10, "stop_when_no_credit": 1, "quota_waits": 2}
    p = tmp_path / "run_log.csv"
    al.append_run_log(p, "2", 1, 0, 0, "x", requests_n="10 · RPC: Helius -> dự phòng công khai 3.0 phút (x) · đổi 1 lần", run_id="r")
    row = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert "dự phòng công khai" in row["so_request"]


def test_engine_stop_fn_stops_expansion():
    from test_v19 import T
    from tracer.engine import GraphBuilder
    trs = [T(A(0), A(i), 5, f"s{i}") for i in range(1, 6)] + [T(A(1), A(50), 5, "x")]
    orig = GraphBuilder.trace_seed
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 1
    from tracer.engine import Params
    from tracer.labels import LabelBook
    acc = lambda addrs: {a: {"exists": True, "owner": "11111111111111111111111111111111", "executable": False} for a in addrs}  # noqa: E731
    g = GraphBuilder(Params(direction="out", max_queue_depth=12), LabelBook({}, {}), {A(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.stop_fn = stop
    g.trace_seed(A(0))
    assert g.seed_status[A(0)]["limit"] == "rpc_backup" and A(50) not in g.nodes
    assert orig is GraphBuilder.trace_seed


# ------------------------------------------------------------------ 3. ví sau ví dịch vụ
def _map():
    s = A(0)
    nodes = [{"id": s, "type": "seed", "depth": 0, "stop_reason": "", "seeds": [s], "note": ""},
             {"id": A(1), "type": "wallet", "depth": 1, "stop_reason": "", "seeds": [s], "note": ""},
             {"id": A(2), "type": "stop", "depth": 1, "stop_reason": "service_suspect", "seeds": [s], "note": ""},
             {"id": A(3), "type": "wallet", "depth": 2, "stop_reason": "", "seeds": [s], "note": ""},
             {"id": A(4), "type": "wallet", "depth": 3, "stop_reason": "", "seeds": [s], "note": ""},
             {"id": A(5), "type": "wallet", "depth": 2, "stop_reason": "", "seeds": [s], "note": ""}]
    edges = [{"from": s, "to": A(1)}, {"from": s, "to": A(2)}, {"from": A(2), "to": A(3)}, {"from": A(3), "to": A(4)},
             {"from": A(2), "to": A(5)}, {"from": A(1), "to": A(5)}]
    return {"meta": {"mode": "seed", "seed_info": {"address": s}}, "nodes": nodes, "edges": edges, "flags": {}, "shared": []}


def test_behind_service_marked_hidden_and_not_watched():
    p = _map()
    r = mark_behind_service(p, "hide")
    by = {n["id"]: n for n in p["nodes"]}
    assert r["behind"] == 2 and by[A(3)]["behind_service"] and by[A(4)]["behind_service"]
    assert not by[A(5)].get("behind_service")  # còn đường thẳng qua A(1)
    assert not by[A(2)].get("behind_service")  # chính ví dịch vụ vẫn hiện (là ví dịch vụ)
    net = al.network_from_results([p])
    w = al.build_watch([A(0)], Path("/no.csv"), Path("/no.txt"), {a: {"level": "red"} for a in (A(3), A(5))}, net, None)
    assert A(3) not in w and A(5) in w


def test_behind_service_prune_and_off():
    p = _map()
    assert mark_behind_service(p, "prune")["pruned"] == 2 and len(p["nodes"]) == 4
    q = _map()
    assert mark_behind_service(q, "off")["behind"] == 0 and not any(n.get("behind_service") for n in q["nodes"])


def test_behind_in_one_map_but_direct_in_another_still_watched():
    p = _map()
    mark_behind_service(p, "hide")
    s2 = A(9)
    q = {"meta": {"seed_info": {"address": s2}}, "nodes": [
        {"id": s2, "type": "seed", "stop_reason": "", "seeds": [s2]},
        {"id": A(3), "type": "wallet", "stop_reason": "", "seeds": [s2]}], "edges": [{"from": s2, "to": A(3)}]}
    net = al.network_from_results([p, q])
    assert net["nodes"][A(3)]["behind"] is False


def test_template_has_behind_toggle():
    t = (Path(tr.__file__).parent / "tracer" / "template.html").read_text(encoding="utf-8")
    assert 'id="chkBehind"' in t and "behind_service" in t and "showBehind = false" in t


@pytest.fixture(autouse=True)
def _reset_policy():
    yield
    rp.set_rpc_policy({"retry_primary_min": 5, "max_backup_min": 10})
