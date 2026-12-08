"""v19.1c: hết credit Helius -> dừng cả lượt ~1 phút; giới hạn RPC dự phòng chính xác (cả giữa ví, cả ví dev);
quét holder không báo ok khi dừng; tóm tắt mục 5 hiện trạng thái dừng; câu độ phủ đúng lý do; nhãn 'sau ví dịch vụ'
khi nạp bản đồ cũ."""
import json
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import rpc as rp
from tracer.config import RpcConfig
from tracer.merge import load_seed_results, merge

from test_v19 import A, _checker
from test_v19_1b import Resp, _map


def _client(plan, monkeypatch, sleeps):
    hel = RpcConfig(url="https://mainnet.helius-rpc.com/?api-key=SECRET", kind="helius", rps=1000, workers=1, batch_size=1,
                    secrets=["SECRET"])
    pub = RpcConfig(url="https://api.mainnet-beta.solana.com", kind="public", rps=1000, workers=1, batch_size=1)
    logs = []
    r = rp.SolanaRpc([hel, pub], max_retries=8, log=logs.append)
    monkeypatch.setattr(r.session, "post", lambda url, json=None, timeout=None: plan(url))
    monkeypatch.setattr(rp.time, "sleep", lambda s: sleeps.append(s))
    return r, logs


# ------------------------------------------------------------------ 1. hết credit
def test_no_credit_stops_fast_with_clear_message(monkeypatch):
    sleeps = []
    r, logs = _client(lambda url: Resp(429, {"error": "max usage reached"}), monkeypatch, sleeps)
    with pytest.raises(rp.NoCreditStop):
        r.call("getAccountInfo", ["x"])
    assert sum(sleeps) <= 60 and not r.on_backup()  # ~30 giây, không sang RPC công khai
    assert rp.STOP["reason"] == "no_credit" and any("HẾT CREDIT HELIUS" in x for x in logs)
    assert "SECRET" not in " ".join(logs) and "hết credit" in rp.rpc_summary().lower()
    with pytest.raises(rp.NoCreditStop):  # mọi request sau cũng dừng ngay, không gọi mạng
        r.call("getAccountInfo", ["y"])
    assert isinstance(rp.NoCreditStop("x"), KeyboardInterrupt)  # -> đi đúng đường lưu kết quả như Ctrl+C


def test_main_returns_3_and_run_all_skips_rest(tmp_path):
    calls = []

    def runner(cmd):
        calls.append(cmd)
        return 3 if len(calls) == 1 else 0
    a = tr.parse_args(["--all", "--holders", A(5, "C"), "--out", str(tmp_path)])
    rc = tr.run_all(a, runner=runner)
    assert rc == 1 and len(calls) == 1
    import csv
    row = list(csv.DictReader((tmp_path / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert "HẾT CREDIT" in row["ghi_chu"] and "bỏ qua: hết credit Helius" in row["ghi_chu"]


# ------------------------------------------------------------------ 2. giới hạn dự phòng chính xác
def test_backup_limit_checked_before_every_request(monkeypatch):
    rp.set_rpc_policy({"retry_primary_min": 0, "max_backup_min": 1})
    monkeypatch.setitem(rp.RPC_POLICY, "stop_when_no_credit", 0)
    sleeps = []
    r, logs = _client(lambda url: Resp(429, {"error": "max usage reached"}) if "helius" in url else Resp(200, {"result": 1}),
                      monkeypatch, sleeps)
    r.call("getAccountInfo", ["x"])
    assert r.on_backup()
    r.backup_since -= 61
    with pytest.raises(rp.BackupStop):
        r.call("getAccountInfo", ["x"])
    assert rp.STOP["reason"] == "backup"


def test_dev_wallet_stopped_mid_wallet_on_backup(monkeypatch):
    """Ví dev chậm: dừng giữa ví khi quá giới hạn dự phòng (trước: ví dev được miễn -> 15,5 phút thay vì 10)."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    w = A(0)
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (w, "sig0000", 1, 0))

    class R:
        calls = 0
        sigs = [{"signature": f"sig{i:04d}", "blockTime": i} for i in range(200)][::-1]

        def get_signatures(self, a, before=None, until=None, limit=1000):
            return self.sigs[:-1]

        def get_transactions(self, sigs):
            R.calls += 1
            if R.calls == 3:
                rp.STOP["reason"] = "backup"
            if rp.STOP["reason"]:
                raise rp.BackupStop("x")
            return [{"slot": 1} for _ in sigs]  # v20: None = tải lỗi -> dùng giao dịch rỗng

        def backup_too_long(self):
            return bool(rp.STOP["reason"])
    chk = _checker(conn, [w])
    chk.rpc = R()
    chk.run({w: "ví dev", A(1, "R"): "x"}, budget_s=3600)
    assert R.calls == 3 and chk.rpc_stopped and chk.stop_kind == "backup"
    assert chk.checked_groups["rot"] == 0


# ------------------------------------------------------------------ 3. holder không báo ok
def test_holder_step_not_ok_when_rpc_stop(monkeypatch, tmp_path):
    import tracer.holders as ho

    def fake_scan(*a, **k):
        rp.STOP["reason"] = "backup"
        return {"holders": [], "clusters": [], "dev": {}, "meta": {"symbol": "X"}, "flows_done": 4, "flows_planned": 104, "cfg": {}}
    monkeypatch.setattr(ho, "scan", fake_scan)
    monkeypatch.setattr(ho, "write_outputs", lambda res, out: {"html": tmp_path / "x.html"})
    monkeypatch.setattr(ho, "console_summary", lambda res, paths: "")
    monkeypatch.setattr(tr, "SolanaRpc", lambda *a, **k: object())
    monkeypatch.setattr(tr, "load_rpc_chain", lambda **k: [])
    monkeypatch.setattr(tr, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tr, "refresh_index", lambda *a, **k: None)
    (tmp_path / "dev.json").write_text(json.dumps({A(0): {"label": "D"}}), encoding="utf-8")
    out = tmp_path / "out"
    rc = tr.main(["--holders", "FakeBo7kViNucnV5DBPebVHCWzL5Rnf8M2CJ8Bfvpump", "--menu-choice", "3", "--out", str(out),
                  "--wallets", str(tmp_path / "dev.json"), "--watch-list", str(tmp_path / "w.txt")])
    import csv
    row = list(csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert rc == 4 and row["trang_thai"].startswith("dừng sớm") and row["trang_thai"] != "ok"


# ------------------------------------------------------------------ 4. tóm tắt mục 5
def test_run_all_summary_shows_early_stop(tmp_path):
    a = tr.parse_args(["--all", "--out", str(tmp_path)])
    tr.run_all(a, runner=lambda c: 4 if "--alerts" in c else 0)
    import csv
    row = list(csv.DictReader((tmp_path / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert "2 · cảnh báo: dừng sớm: dùng RPC dự phòng quá lâu" in row["ghi_chu"] and row["trang_thai"] != "ok"
    assert tr._step_status(3).startswith("dừng: HẾT CREDIT")


# ------------------------------------------------------------------ 5. câu độ phủ
def test_coverage_line_rpc_reason():
    s = tr.coverage_line(4, 953, "ARKc", 949, False, 0, "backup")
    assert "dừng sớm vì dùng RPC dự phòng quá lâu" in s and "hết giờ" not in s
    s2 = tr.coverage_line(4, 953, "ARKc", 949, False, 0, "no_credit")
    assert "HẾT CREDIT HELIUS" in s2
    assert "hết giờ" in tr.coverage_line(4, 953, "ARKc", 949)


# ------------------------------------------------------------------ 6. nhãn 'sau ví dịch vụ' khi nạp bản đồ cũ
def _write_map(tmp_path):
    p = _map()
    p["meta"]["seed_info"].update(label="Dev", html="x.html")
    for n in p["nodes"]:
        n.update(label="", exchange="", vol_in=1, vol_out=1, depth=n.get("depth", 1), splits=[], paths=[])
    for i, e in enumerate(p["edges"]):
        e.update(id=f"e{i}", seeds=[A(0)], sol=1.0, sol_eq=1.0, usd=0, count=1)
    d = tmp_path / "dev-a"
    d.mkdir()
    (d / "data.json").write_text(json.dumps(p), encoding="utf-8")
    return p


def test_old_map_tagged_on_load_and_watch_trimmed(tmp_path):
    _write_map(tmp_path)
    res = load_seed_results(tmp_path, behind="hide")
    by = {n["id"]: n for n in res[0]["nodes"]}
    assert by[A(3)].get("behind_service") and res[0]["meta"]["n_behind_service"] == 2
    net = al.network_from_results(res)
    w = al.build_watch([A(0)], Path("/no.csv"), Path("/no.txt"), {A(3): {"level": "red"}, A(5): {"level": "red"}}, net, None)
    assert A(3) not in w and A(5) in w
    raw = json.loads((tmp_path / "dev-a" / "data.json").read_text(encoding="utf-8"))
    assert not any(n.get("behind_service") for n in raw["nodes"])  # không ghi đè data.json
    assert len(load_seed_results(tmp_path, behind="off")[0]["nodes"]) == 6


def test_merged_map_drops_behind_from_shared(tmp_path):
    """Ví chung giữa 2 dev nhưng ở CẢ HAI bản đồ đều chỉ nối qua ví dịch vụ -> không còn là 'ví chung'."""
    p = _write_map(tmp_path)
    s2 = A(0, "S")
    q = json.loads(json.dumps(p).replace(A(0), s2))
    q["meta"]["seed_info"]["label"] = "Dev2"
    d = tmp_path / "dev-b"
    d.mkdir()
    (d / "data.json").write_text(json.dumps(q), encoding="utf-8")
    m_off = merge(load_seed_results(tmp_path, behind="off"))
    m_on = merge(load_seed_results(tmp_path, behind="hide"))
    ids_off = {n["id"] for n in m_off["nodes"]}
    ids_on = {n["id"] for n in m_on["nodes"]}
    assert A(3) in ids_off and A(3) not in ids_on and A(5) in ids_on


