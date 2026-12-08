"""v19.1: giới hạn tầng luôn áp dụng (kể cả flag_rules.json cũ 'không giới hạn'), tính lại tầng ví gộp từ lần trước,
bước cảnh báo luôn ghi kết quả, giờ cảnh báo áp cả trong từng ví + giới hạn giao dịch/ví, ví dịch vụ theo khối lượng,
ẩn cảnh báo nhiễu nhỏ."""
import csv
import json
import sqlite3
import time
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import hub
from tracer.flags import load_rules
from tracer.output import build_payload, finalize_payload, hub_rows, mark_services, merge_prev_map

from test_v19 import A, G, T, NOW, _checker

# flag_rules.json kiểu file cũ của bạn: "không giới hạn" tầng ở nhiều dạng
OLD_RULES_VARIANTS = [{"max_hops": 0}, {"max_hops": None}, {"max_hops": "unlimited"}, {"max_hops": "không giới hạn"},
                      {"max_hops": -1}, {"max_hops": "all"}]


def _rules_file(tmp_path, depth: dict, extra: dict | None = None) -> Path:
    p = tmp_path / "flag_rules.json"
    d = {"split": {"min_wallets": 5}, "alerts": {"alert_time_budget_min": 30}, "depth": depth}
    d.update(extra or {})
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return p


# ------------------------------------------------------------------ 1. giới hạn tầng luôn áp dụng
@pytest.mark.parametrize("dep", OLD_RULES_VARIANTS)
def test_unlimited_in_old_rules_still_capped_at_12(tmp_path, dep):
    rules = load_rules(_rules_file(tmp_path, dep))
    v, note = tr.effective_max_hops(None, rules["depth"])
    assert v == 12 and "12" in note


def test_cli_unlimited_capped_and_explicit_override(tmp_path):
    rules = load_rules(_rules_file(tmp_path, {"max_hops": 0}))
    assert tr.effective_max_hops(0, rules["depth"])[0] == 12
    assert tr.effective_max_hops(8, rules["depth"]) == (8, "")
    rules2 = load_rules(_rules_file(tmp_path, {"max_hops": 0, "allow_unlimited": True}))
    assert tr.effective_max_hops(None, rules2["depth"])[0] == 0
    assert tr.effective_max_hops("abc", {})[0] == 12
    assert load_rules(None)["depth"]["allow_unlimited"] is False


def _old_map(n_deep=20):
    """Bản đồ kiểu v18 (không có 'passthru'): ví dev -> 1 nhánh rẽ nhiều ví mỗi tầng tới tầng n_deep."""
    seed = A(0)
    nodes = [{"id": seed, "type": "seed", "depth": 0, "stop_reason": "", "vol_in": 0, "vol_out": 0, "seeds": [seed]}]
    edges = []
    prev = seed
    for d in range(1, n_deep + 1):
        a, b = A(d), A(d, "B")
        for x in (a, b):
            nodes.append({"id": x, "type": "wallet", "depth": d + 3, "stop_reason": "", "vol_in": 1, "vol_out": 1,
                          "depth_by_seed": {seed: d + 3}, "from_prev": True, "seeds": [seed], "note": ""})
        edges += [{"from": prev, "to": a, "sol_eq": 1.0}, {"from": prev, "to": b, "sol_eq": 1.0}]
        prev = a
    return {"meta": {"mode": "seed", "seed_info": {"address": seed, "n_wallets": len(nodes)},
                     "depth_cfg": {"cap": 12, "ratio": 0.9, "min_sol": 0.1, "min_len": 3, "reset": True, "service_sol": 10000}},
            "nodes": nodes, "edges": edges, "seeds": [{"address": seed, "label": "Dev"}], "flags": {}, "shared": []}


def test_recap_prunes_merged_wallets_beyond_cap():
    p = _old_map(20)
    finalize_payload(p)
    ds = p["meta"]["depth_stats"]
    assert ds["max_depth_reached"] == 13  # 12 + 1 tầng lá "quá sâu"
    assert p["meta"]["recap"]["pruned"] > 0
    assert all(n["stop_reason"] == "too_deep" for n in p["nodes"] if n["depth"] == 13)
    assert p["meta"]["seed_info"]["n_wallets"] == len(p["nodes"]) == sum(ds["nodes_per_depth"].values())
    ids = {n["id"] for n in p["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids for e in p["edges"])


def test_merge_prev_recaps_and_infers_chain_cards():
    seed = A(0)
    # bản đồ cũ: chuỗi chuyển thẳng 30 ví (không có trường passthru) -> sâu 31 tầng
    old_nodes = [{"id": seed, "type": "seed", "depth": 0, "stop_reason": "", "vol_in": 0, "vol_out": 0}]
    old_edges = []
    for i in range(1, 32):
        old_nodes.append({"id": A(i), "type": "wallet", "depth": i, "stop_reason": "", "vol_in": 5, "vol_out": 5})
        old_edges.append({"from": A(i - 1), "to": A(i), "sol_eq": 5.0 - i * 0.001, "first_time": NOW + i, "last_time": NOW + i})
    old = {"meta": {"seed_info": {"address": seed}}, "nodes": old_nodes, "edges": old_edges}
    new = {"meta": {"mode": "seed", "seed_info": {"address": seed},
                    "depth_cfg": {"cap": 12, "ratio": 0.9, "min_sol": 0.1, "min_len": 3, "reset": True, "service_sol": 0}},
           "nodes": [old_nodes[0], dict(old_nodes[1])], "edges": [old_edges[0]], "seeds": [{"address": seed, "label": "D"}]}
    k = merge_prev_map(new, old)
    assert k == 30
    assert new["meta"]["n_chains"] >= 1 and new["chains"][0]["n"] >= 20
    assert new["meta"]["depth_stats"]["max_depth_reached"] <= 13  # chuỗi không tốn tầng


def test_engine_chain_still_followed_with_cap():
    n = 30
    trs = [T(A(i), A(i + 1), 5.0 - i * 0.001, f"s{i}", NOW + i * 60) for i in range(n + 1)]
    g = G(trs, max_queue_depth=12)
    pl = build_payload(g, {}, [])
    assert pl["meta"]["n_chains"] == 1 and pl["meta"]["depth_stats"]["max_depth_reached"] <= 13


# ------------------------------------------------------------------ 3. giờ cảnh báo trong từng ví + giới hạn giao dịch
class FakeRpc:
    def __init__(self, n):
        self.sigs = [{"signature": f"sig{i:04d}", "blockTime": NOW + i} for i in range(n)][::-1]  # mới -> cũ
        self.tx_calls = 0

    def get_signatures(self, a, before=None, until=None, limit=1000):
        out = self.sigs
        if until:
            out = out[:[s["signature"] for s in out].index(until)] if until in [s["signature"] for s in out] else out
        if before:
            i = [s["signature"] for s in out].index(before)
            out = out[i + 1:]
        return out[:limit]

    def get_transactions(self, sigs):
        self.tx_calls += 1
        # v20: None = tải lỗi (con trỏ không được dời qua) -> giả lập giao dịch rỗng đã tải được
        return [{"slot": 1, "blockTime": NOW} for _ in sigs]


def _cursor(conn, a):
    return conn.execute("SELECT last_sig FROM alert_cursor WHERE address=?", (a,)).fetchone()[0]


def test_tx_cap_per_wallet_resumes_next_run():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    w = A(3, "W")
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (w, "sig0000", NOW, 0))
    rpc = FakeRpc(801)
    chk = _checker(conn)
    chk.rpc = rpc
    chk.ar["max_tx_per_wallet_run"] = 300
    chk.check_wallet(w)
    assert _cursor(conn, w) == "sig0300" and chk.partial == 1  # cũ trước, 300 giao dịch
    chk.check_wallet(w)
    assert _cursor(conn, w) == "sig0600"
    chk.check_wallet(w)
    assert _cursor(conn, w) == "sig0800"


def test_budget_checked_inside_wallet(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    w = A(4, "W")
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (w, "sig0000", NOW, 0))
    rpc = FakeRpc(301)
    clock = {"t": 0.0}
    real_get = rpc.get_transactions

    def slow(sigs):
        clock["t"] += 60
        return real_get(sigs)
    rpc.get_transactions = slow
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"])
    chk = _checker(conn)
    chk.rpc = rpc
    chk.deadline = 1000 + 5 * 60  # còn 5 phút
    chk.check_wallet(w)
    assert rpc.tx_calls <= 6  # dừng giữa ví, không xử lý hết 30 lượt
    cur = _cursor(conn, w)
    assert cur != "sig0300" and cur > "sig0000"  # con trỏ ở giao dịch cuối đã xử lý -> lần sau đi tiếp


def test_priority_wallets_no_longer_exempt_from_budget(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    pris = [A(i, "P") for i in range(20)]
    for p_ in pris:
        conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", (p_, time.time(), "r", json.dumps({"wallet": p_, "origin": "Dev"})))
    watch = {A(0): "ví dev", **{p_: "có cảnh báo" for p_ in pris}}
    chk = _checker(conn, [A(0)])
    clock = {"t": 0}
    done = []

    def fake(a, *x, **k):
        done.append(a)
        clock["t"] += 1
    chk.check_wallet = fake
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * 60)
    chk.run(watch, budget_s=5 * 60)
    assert done[0] == A(0) and len(done) <= 7 and chk.stopped_at  # trước: kiểm tra cả 21 ví dù hết giờ


# ------------------------------------------------------------------ 2. luôn ghi kết quả bước cảnh báo
def test_coverage_log_one_row_per_run_and_status(tmp_path):
    p = tmp_path / "alert_coverage.csv"
    al.write_coverage_log(p, {"priority": 2, "checked": 5, "status": "đang chạy"}, "R1")
    al.write_coverage_log(p, {"priority": 2, "checked": 9, "status": "xong", "partial": 1}, "R1")
    al.write_coverage_log(p, {"priority": 3, "checked": 1}, "R2")
    rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))
    assert [r["ma_lan_chay"] for r in rows] == ["R1", "R2"] and rows[0]["vi_da_kiem_tra"] == "9" and rows[0]["trang_thai"] == "xong"


def test_locked_file_goes_to_moi(tmp_path, monkeypatch):
    p = tmp_path / "alerts_theo_token.csv"
    p.write_text("old", encoding="utf-8")
    real = Path.replace

    def locked(self, target):
        if Path(target) == p:
            raise PermissionError("locked")
        return real(self, target)
    monkeypatch.setattr(Path, "replace", locked)
    tmp = tmp_path / "x.tmp"
    tmp.write_text("new", encoding="utf-8")
    out = al.safe_replace(tmp, p)
    assert out.name == "alerts_theo_token_moi.csv" and out.read_text(encoding="utf-8") == "new"


def test_check_written_warns_on_stale_files(tmp_path):
    for f in tr.ALERT_FILES:
        (tmp_path / f).write_text("x", encoding="utf-8")
    assert tr.check_written(tmp_path, time.time() - 60) == []
    w = tr.check_written(tmp_path, time.time() + 600)
    assert len(w) == len(tr.ALERT_FILES) and "KHÔNG được cập nhật" in w[0]


def test_alert_step_saves_even_when_interrupted(tmp_path, monkeypatch):
    """Ctrl+C giữa bước cảnh báo -> vẫn có alerts.csv, alerts_theo_token.csv, alert_coverage.csv, watch_list.csv."""
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "dev.json").write_text(json.dumps({A(0): {"label": "Dev"}}), encoding="utf-8")
    import tracer.alerts as alm

    def boom(self, watch, budget_s=None):
        self.priority = set(watch)
        self.new.append({"time": "2026-10-16 09:00:00", "ts": NOW, "level": "red", "signal": "token_create",
                         "signal_name": "Tạo token mới", "wallet": A(0), "mint": "M" * 40 + "pump", "sol": "",
                         "origin": "Dev", "path": "", "sig": "s", "strong": False, "note": "", "solscan": ""})
        raise KeyboardInterrupt
    monkeypatch.setattr(alm.AlertChecker, "run", boom)
    monkeypatch.setattr(tr, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tr, "SolanaRpc", lambda *a, **k: type("R", (), {"calls": 0})())
    monkeypatch.setattr(tr, "load_rpc_chain", lambda **k: [])
    monkeypatch.setattr(tr, "refresh_index", lambda *a, **k: None)
    rc = tr.main(["--merge-only", "--alerts", "--menu-choice", "2", "--out", str(out), "--wallets", str(tmp_path / "dev.json"),
                  "--watch-list", str(tmp_path / "w.txt"), "--flags", str(tmp_path / "f.csv"),
                  "--flag-rules", str(_rules_file(tmp_path, {"max_hops": 0}))])
    assert rc == 130
    for f in ("alerts.csv", "alerts_theo_token.csv", "alert_coverage.csv", "watch_list.csv", "run_log.csv"):
        assert (out / f).exists(), f
    assert "Tạo token" in (out / "alerts.csv").read_text(encoding="utf-8-sig")
    rl = list(csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))
    assert "dừng" in rl[-1]["trang_thai"]
    cov = list(csv.DictReader((out / "alert_coverage.csv").read_text(encoding="utf-8-sig").splitlines()))
    assert cov[-1]["trang_thai"] == "bị dừng"


# ------------------------------------------------------------------ 4. ví dịch vụ theo khối lượng
def test_service_by_volume_marked_and_routed_to_hub_review():
    p = _old_map(3)
    big = p["nodes"][2]
    big["vol_out"] = 861782.99
    p["meta"]["depth_cfg"]["service_sol"] = 10000
    finalize_payload(p)
    n = next(x for x in p["nodes"] if x["id"] == big["id"])
    assert n["stop_reason"] == "service_suspect" and "DỊCH VỤ" in n["label"]
    rows = hub_rows(p)
    assert any(r["address"] == big["id"] and r["why"].startswith("DỊCH VỤ") for r in rows)
    net = al.network_from_results([p])
    assert net["nodes"][big["id"]].get("excluded")
    w = al.build_watch([A(0)], Path("/nonexistent.csv"), Path("/nonexistent.txt"), {big["id"]: {"level": "red"}}, net, None)
    assert big["id"] not in w and A(0) in w
    assert mark_services({"nodes": [{"id": A(0), "type": "seed", "vol_out": 1e9}]}, 10000) == 0  # ví dev không bị gắn


def test_engine_stops_at_huge_volume_wallet():
    trs = [T(A(0), A(1), 5, "a"), T(A(1), A(2), 20000, "b"), T(A(2), A(3), 20000, "c"), T(A(3), A(4), 5, "d")]
    g = G(trs, max_queue_depth=12, service_max_sol=10000, chain_ratio=0)
    assert g.nodes[A(1)].stop_reason == "service_suspect"
    assert A(3) not in g.nodes


def test_service_threshold_config():
    assert tr.service_max_sol({"services": {"max_sol_volume": 50000}}) == 50000
    assert tr.service_max_sol({}) == 10000
    assert load_rules(None)["services"]["max_sol_volume"] == 10000


# ------------------------------------------------------------------ 5. ẩn nhiễu nhỏ
def _alerts_csv(tmp_path):
    p = tmp_path / "alerts.csv"
    rows = [["2026-10-16 08:00:00", "Vàng", "Mua sớm (≤ 10 phút sau khi tạo token)", A(7), "D" * 40 + "pump", "0.0015", "", "", "", "", "", ""],
            ["2026-10-16 08:01:00", "Đỏ", "Mua sớm (≤ 10 phút sau khi tạo token)", A(8), "E" * 40 + "pump", "2.5", "Dev Token EXAMPLE_C (Fake…x5Pv)", "", "", "mạnh", "", ""],
            ["2026-10-16 08:02:00", "Vàng", "Mua sớm (≤ 10 phút sau khi tạo token)", A(9), "F" * 40 + "pump", "1.2", "", "", "", "", "", ""]]
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(al.CSV_COLS)
        w.writerows(rows)
    return p


def test_dust_hidden_in_token_summary(tmp_path):
    p = _alerts_csv(tmp_path)
    out = al.write_token_summary(p, dust=0.05)
    txt = out.read_text(encoding="utf-8-sig")
    assert "E" * 40 in txt and "F" * 40 in txt and "D" * 40 not in txt and "đã ẩn 1 token nhiễu nhỏ" in txt
    out2 = al.write_token_summary(p, dust=0.05, show_dust=True)
    assert "D" * 40 in out2.read_text(encoding="utf-8-sig")


def test_dust_marked_in_alerts_csv_and_hub(tmp_path):
    assert al.is_dust_row("Vàng", "", "0.0015") and not al.is_dust_row("Vàng", "Dev", "0.001")
    assert not al.is_dust_row("Đỏ", "", "0.001") and not al.is_dust_row("Vàng", "", "1.0")
    row = {"time": "2026-10-16 08:00:00", "ts": NOW, "level": "yellow", "signal": "early_buy", "signal_name": "Mua sớm", "wallet": A(7),
           "mint": "D" * 40 + "pump", "sol": 0.0015, "origin": "", "path": "", "sig": "", "strong": False, "note": "", "solscan": ""}
    p = tmp_path / "alerts.csv"
    al._write_rows(p, [row], 0.05)
    assert al.DUST_MARK in p.read_text(encoding="utf-8-sig")
    _alerts_csv(tmp_path)
    A_ = hub.build_alerts(tmp_path, now=time.mktime(time.strptime("2026-10-16 09:00:00", "%Y-%m-%d %H:%M:%S")))
    assert A_["n_dust"] == 1 and A_["cols"][-1] == "dust"
    assert sum(1 for g in A_["groups"] if g.get("nhieu_nho")) == 1


def test_hub_js_has_dust_toggle():
    src = Path(hub.__file__).read_text(encoding="utf-8")
    assert "fnodust" in src and "AF.nodust" in src and "nodust:true" in src


