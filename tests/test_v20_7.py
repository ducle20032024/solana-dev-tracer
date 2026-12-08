"""v20.7: tuổi ví cũ 1 lần / lần chạy, chỉ khi ví nối với nó được mở rộng lại; không bỏ ví quan trọng; data_pruned.json;
trạng thái resume không co; máy tạo coin (FakeBot -> FakeCr); 429 theo tỉ lệ; mặc định gói Free; công cụ khôi phục."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import rpc as rp
from tracer.config import RpcConfig
from tracer.output import merge_prev_map

from test_v19 import A, G, T
from test_v20_3 import _split_checker
from test_v20_6_2 import S, _node, _payload, _seed

ROOT = Path(__file__).resolve().parent.parent


def _ages(p):
    return {n["id"]: n.get("prev_age") for n in p["nodes"]}


def _old_map(n_old=50, age=4, run_id="R0"):
    """Bản đồ cũ: ví dev S -> P (ví cha) -> X0..Xn (ví cũ tuổi `age`)."""
    P = A(1, "p")
    nodes = [_seed(), _node(P)] + [_node(A(i, "x"), from_prev=True, prev_age=age) for i in range(n_old)]
    edges = [{"id": "e0", "from": S, "to": P, "sol": 1.0, "sol_eq": 1.0, "seeds": [S]}]
    edges += [{"id": f"e{i + 1}", "from": P, "to": A(i, "x"), "sol": 1.0, "sol_eq": 1.0, "seeds": [S]} for i in range(n_old)]
    return P, _payload(nodes, edges, run_id=run_id)


def test_main_pass_plus_short_extra_pass_ages_once():
    P, old = _old_map(age=4)
    # lượt 1 (lượt chính) của lần chạy R1: P được mở rộng lại, không còn thấy X* -> tuổi 4 -> 5 (chưa quá 5, giữ)
    p1 = _payload([_seed(), _node(P)], run_id="R1")
    merge_prev_map(p1, json.loads(json.dumps(old)), 5, run_id="R1", allow_expire=True, age_run=True, reexpanded={S, P})
    assert {a for a, v in _ages(p1).items() if v} and all(v == 5 for a, v in _ages(p1).items() if a.startswith("X"))
    # lượt 2 'thời gian dư' ~1 phút (cùng R1, max_age=0, age_run=False): tuổi giữ 5, không bỏ ví nào
    p2 = _payload([_seed()], run_id="R1")
    pruned: list = []
    merge_prev_map(p2, json.loads(json.dumps(p1)), 0, run_id="R1", allow_expire=False, age_run=False,
                   reexpanded={S, P}, pruned_out=pruned)
    ag = _ages(p2)
    assert len(p2["nodes"]) == len(old["nodes"]) and not pruned
    assert all(ag[A(i, "x")] == 5 for i in range(50))  # +1 cho cả lần chạy, không phải +2
    # kể cả không có run_id (bản đồ cũ trước v20.6.2): age_run=False vẫn không tăng
    p3 = _payload([_seed()])
    merge_prev_map(p3, json.loads(json.dumps(p1)), 0, age_run=False)
    assert all(_ages(p3)[A(i, "x")] == 5 for i in range(50))


def test_age_only_when_linked_parent_reexpanded():
    P, old = _old_map(age=4)
    p = _payload([_seed()], run_id="R1")
    # P (ví cha của X*) KHÔNG được mở rộng lại lượt này (hết giờ trước khi tới) -> X* chưa có cơ hội 'thấy lại'
    merge_prev_map(p, json.loads(json.dumps(old)), 5, run_id="R1", allow_expire=True, reexpanded={S})
    assert all(_ages(p)[A(i, "x")] == 4 for i in range(50))
    # tuổi 5 + P không mở rộng lại -> KHÔNG bị bỏ (trước v20.7: 6 > 5 -> bỏ)
    P, old5 = _old_map(age=5)
    p = _payload([_seed()], run_id="R1")
    pruned: list = []
    merge_prev_map(p, json.loads(json.dumps(old5)), 5, run_id="R1", allow_expire=True, reexpanded={S}, pruned_out=pruned)
    assert len(p["nodes"]) == len(old5["nodes"]) and not pruned


def test_bigger_new_map_still_keeps_absent_old_wallets():
    P, old = _old_map(n_old=3, age=1)
    big = _payload([_seed(), _node(P)] + [_node(A(i, "n")) for i in range(100)], run_id="R1")
    k = merge_prev_map(big, json.loads(json.dumps(old)), 5, run_id="R1", reexpanded={S, P})
    assert k == 3 and {A(i, "x") for i in range(3)} <= {n["id"] for n in big["nodes"]}


def test_protected_wallets_never_pruned_and_pruned_saved(tmp_path):
    P, old = _old_map(n_old=6, age=5)
    xs = [A(i, "x") for i in range(6)]
    ix = {n["id"]: n for n in old["nodes"]}
    ix[xs[0]]["flag"] = {"level": "red"}
    old["flags"] = {xs[1]: {"level": "orange"}}
    ix[xs[2]]["splits"] = [{"n": 2, "dsts": [xs[3]]}]  # xs[2] gửi cụm chia tiền, xs[3] nhận
    ix[xs[4]]["alert_count"] = 1
    pruned: list = []
    p = _payload([_seed(), _node(P)], run_id="R1")
    merge_prev_map(p, json.loads(json.dumps(old)), 5, run_id="R1", allow_expire=True, reexpanded={S, P},
                   protect={xs[5]}, pruned_out=pruned)  # xs[5]: trong watch_list / alerts.csv
    assert set(xs) <= {n["id"] for n in p["nodes"]} and not pruned
    # ví không được bảo vệ -> bị bỏ nhưng GHI vào data_pruned.json
    P, old = _old_map(n_old=2, age=5)
    p = _payload([_seed(), _node(P)], run_id="R1")
    merge_prev_map(p, json.loads(json.dumps(old)), 5, run_id="R1", allow_expire=True, reexpanded={S, P}, pruned_out=pruned)
    assert len(pruned) == 2 and all(n["prev_age"] == 6 for n in pruned)
    f = tmp_path / "data_pruned.json"
    tr._save_pruned(f, pruned)
    tr._save_pruned(f, pruned[:1])  # hợp theo địa chỉ, không nhân đôi
    assert len(json.loads(f.read_text(encoding="utf-8"))["nodes"]) == 2


def test_prune_protect_reads_watch_alerts_flags(tmp_path):
    (tmp_path / "watch_list.csv").write_text("\ufeffvi,nhan\nW1,x\n", encoding="utf-8")
    (tmp_path / "alerts.csv").write_text("\ufeffthoi_gian_utc7,muc,tin_hieu,vi\nt,ĐỎ,s,W2\n", encoding="utf-8")
    (tmp_path / "flags_current.csv").write_text("\ufeffaddress,label,level\nW3,,red\nW4,,yellow\n", encoding="utf-8")
    assert tr._prune_protect(tmp_path) == {"W1", "W2", "W3"}


def test_resume_state_is_union_not_shrinking():
    trs = [T(A(0), A(1), 5, "a"), T(A(1), A(2), 3, "b")]
    stray = A(777)  # đã mở rộng ở lượt trước nhưng lượt này không được lấy ra lại (hết giờ / quá sâu)
    g = G(trs, resume={"expanded": [A(0), A(1), stray]}, chain_ratio=0)
    st = g.seed_status[A(0)]
    assert stray in st["state"]["expanded"] and stray not in st["expanded_this_pass"]
    assert set(st["expanded_this_pass"]) <= set(st["state"]["expanded"])


def test_coin_factory_collapsed_and_creator_suggested():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    snd = A(31, "K")  # Fake…Bot1
    creator = A(0, "w")  # FakeCr: ví nhận tiền của FakeBot, tạo mọi token
    chk = _split_checker(conn, 12, snd, creator=creator)
    chk.group_signals()
    # luật bot KHÔNG nới: 100% token do mạng lưới tạo -> không phải bot, vẫn là cảnh báo ĐỎ
    assert snd not in {a for (a,) in conn.execute("SELECT address FROM bot_wallets")}
    rows = [r for r in chk.new if r["signal"] == "split_then_buy"]
    assert len(rows) == 12 and all(r["level"] == "red" and r.get("factory") == snd for r in rows)
    assert len(chk.factories) == 1 and chk.factories[0]["creator"] == creator and chk.factories[0]["n_created"] == 12
    assert "máy tạo coin" in chk.factories[0]["note"]
    assert [x["address"] for x in chk.suggested_devs] == [creator]
    # cụm bình thường (token do ví ngoài tạo) không bị gắn máy tạo coin
    conn2 = sqlite3.connect(":memory:")
    conn2.executescript(al.SCHEMA)
    chk2 = _split_checker(conn2, 2, A(6, "y"))
    chk2.group_signals()
    assert not chk2.factories and not any(r.get("factory") for r in chk2.new)


def test_suggested_devs_written_not_added(tmp_path, capsys):
    wf = tmp_path / "dev_wallets.json"
    wf.write_text(json.dumps({S: "EXAMPLE_C"}), encoding="utf-8")
    aY = "FakeDnaHJY8tHvhsYBj7rq4KsF9ohBkv6AF1216fRWS4"
    tr._write_suggested_devs(tmp_path / "goi_y_vi_dev.csv", [{"address": aY, "sender": "FakeBot", "n_created": 37,
                                                              "reason": "ví tạo token của máy tạo coin"}], wf)
    assert aY in (tmp_path / "goi_y_vi_dev.csv").read_text(encoding="utf-8-sig")
    assert aY not in wf.read_text(encoding="utf-8") and "KHÔNG tự thêm" in capsys.readouterr().out


def test_free_plan_rpc_defaults():
    from tracer.flags import load_rules
    r = load_rules(None)["rpc"]
    assert (r["tx_batch_size"], r["slow_after_429s"], r["max_rps"]) == (5, 3, 8)
    assert (rp.RPC_POLICY["tx_batch_size"], rp.RPC_POLICY["slow_after_429s"], rp.RPC_POLICY["max_rps"]) == (5, 3, 8)
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))["rpc"]
    assert (ex["tx_batch_size"], ex["slow_after_429s"], ex["max_rps"], ex["slow_429_ratio"]) == (5, 3, 8, 0.1)


def _rpc():
    return rp.SolanaRpc(RpcConfig(url="http://x", kind="helius", rps=8, workers=1, batch_size=10), log=lambda *a: None)


def test_sustained_429_ratio_slows_down(monkeypatch):
    monkeypatch.setitem(rp.RPC_POLICY, "slow_after_429s", 1000)  # tắt kiểu 'dồn dập' -> chỉ đo theo tỉ lệ
    r = _rpc()
    lim = next(iter(r.limiters.values()))
    rps0 = min(l_.rps for l_ in r.limiters.values())
    for _ in range(40):
        r._on_ok(lim)
    for _ in range(3):  # 3/43 = 7% -> chưa giảm
        r._on_429(lim)
    assert min(l_.rps for l_ in r.limiters.values()) == pytest.approx(rps0)
    for _ in range(3):  # 6/46 = 13% > 10% -> giảm
        r._on_429(lim)
    assert min(l_.rps for l_ in r.limiters.values()) < rps0 and r.n_ratio_slowdowns == 1
    # tắt được
    monkeypatch.setitem(rp.RPC_POLICY, "slow_429_ratio", 0)
    rp.reset_shared_limiters()  # v20.8: bộ giới hạn dùng chung cả tiến trình -> client mới cần bộ mới để so sánh
    r2 = _rpc()
    for _ in range(10):
        r2._on_429(next(iter(r2.limiters.values())))
    assert min(l_.rps for l_ in r2.limiters.values()) == pytest.approx(rps0)


def _map(seed, nodes, gen):
    p = _payload([_node(seed, type="seed")] + nodes)
    p["meta"]["seed_info"] = {"address": seed}
    p["meta"]["generated"] = gen
    return p


def test_restore_explicit_sources_newest_wins_dry_run(tmp_path):
    cur = tmp_path / "output" / "dev-token-example_c_Fake"
    cur.mkdir(parents=True)
    keep = _node(A(1, "k"), note="hiện tại")
    (cur / "data.json").write_text(json.dumps(_map(S, [keep], "2026-10-17 15:00")), encoding="utf-8")
    s13 = tmp_path / "ur13" / "data.json"
    s14 = tmp_path / "ur14" / "data.json"
    s13.parent.mkdir()
    s14.parent.mkdir()
    s13.write_text(json.dumps(_map(S, [_node(A(1, "k"), note="cũ", extra="x"), _node(A(2, "o"), note="ur13")],
                                   "2026-10-10 10:00")), encoding="utf-8")
    s14.write_text(json.dumps(_map(S, [_node(A(2, "o"), note="ur14"), _node(A(3, "o"))], "2026-10-17 14:00")),
                   encoding="utf-8")
    base = [sys.executable, str(ROOT / "tools" / "restore_maps.py"), "--current", str(tmp_path / "output"),
            "--source", str(s13), "--source", str(s14)]
    before = (cur / "data.json").read_text(encoding="utf-8")
    out = subprocess.run(base + ["--dry-run"], capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0 and "+2 ví khôi phục" in out.stdout
    assert (cur / "data.json").read_text(encoding="utf-8") == before  # dry-run không ghi
    out = subprocess.run(base + ["--apply"], capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0
    ids = {n["id"]: n for n in json.loads((cur / "data.json").read_text(encoding="utf-8"))["nodes"]}
    assert ids[A(1, "k")]["note"] == "hiện tại" and ids[A(1, "k")]["extra"] == "x"  # hiện tại thắng, điền trường thiếu
    assert ids[A(2, "o")]["note"] == "ur14" and A(3, "o") in ids  # nguồn mới nhất thắng
    assert subprocess.run(base + ["--apply", "--dry-run"], capture_output=True, text=True,
                          encoding="utf-8").returncode == 2  # v20.9 (N5): Windows cp1252 -> lỗi _readerthread


def test_version_20_7():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 7)
