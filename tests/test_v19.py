"""v19: giới hạn tầng cho mọi ví + thẻ chuỗi, cảnh báo ưu tiên/xoay vòng, lý do theo dõi, thứ tự mục 5,
top 100 cố định, dev tạo token hàng loạt, gộp cảnh báo theo token."""
import csv
import json
import sqlite3
import time
from pathlib import Path

import trace as tr
from tracer import alerts as al
from tracer import holders as ho
from tracer.engine import GraphBuilder, Params
from tracer.labels import LabelBook
from tracer.output import build_payload, find_chains, merge_prev_map
from tracer.parser import Transfer

SYS = "11111111111111111111111111111111"
NOW = 1760000000


def A(i, p="W"):
    return f"{p}{i:03d}" + "x" * 40


def T(src, dst, amt, sig, t=NOW):
    return Transfer(sig, "0", src, dst, amt, "SOL", t)


def G(trs, seed=None, resume=None, **kw):
    seed = seed or A(0)
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}  # noqa: E731
    kw.setdefault("direction", "out")
    g = GraphBuilder(Params(**kw), LabelBook({}, {}), {seed: {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.trace_seed(seed, resume=resume)
    return g


# ------------------------------------------------------------------ 1. chuỗi + giới hạn tầng
def test_long_passthrough_chain_followed_past_cap_and_collapsed():
    n = 53
    trs = [T(A(i), A(i + 1), 5.0 - i * 0.001, f"s{i}", NOW + i * 60) for i in range(n + 1)]
    # ví cuối A(54) chia ra 2 ví -> không phải chuyển thẳng, quét đầy đủ
    trs += [T(A(n + 1), A(900), 2.0, "e1"), T(A(n + 1), A(901), 2.0, "e2")]
    g = G(trs, max_queue_depth=12)
    assert A(n + 1) in g.nodes and g.nodes[A(n + 1)].expanded  # vượt 12 tầng nhờ chuỗi
    assert A(900) in g.nodes and A(901) in g.nodes
    pl = build_payload(g, {}, [])
    ch = pl["chains"]
    assert len(ch) == 1 and ch[0]["n"] >= 50 and ch[0]["label"].startswith("⛓ chuỗi")
    assert ch[0]["end"] == A(n + 1) and ch[0]["total"] > 4.9 and ch[0]["t0"] and ch[0]["t1"] > ch[0]["t0"]
    mem = set(ch[0]["members"])
    assert A(30) in mem and all(n_.get("chain") == ch[0]["id"] for n_ in pl["nodes"] if n_["id"] in mem)
    # ví trong chuỗi vẫn là node trong data.json -> ô tìm ví vẫn thấy
    assert A(30) in {n_["id"] for n_ in pl["nodes"]}


def test_mid_chain_leak_not_collapsed_and_fully_scanned():
    trs = [T(A(0), A(1), 5, "a"), T(A(1), A(2), 5, "b"), T(A(2), A(3), 3, "c"), T(A(2), A(77), 2, "leak"),
           T(A(3), A(4), 3, "d"), T(A(4), A(5), 3, "e")]
    g = G(trs)
    assert g.nodes[A(2)].passthru == ""  # chuyển 40% ra ngoài -> không thu gọn
    assert A(77) in g.nodes
    ids = {m for c in build_payload(g, {}, [])["chains"] for m in c["members"]}
    assert A(2) not in ids


def test_depth_cap_applies_to_replay_wallets():
    # nhánh rẽ (không phải chuỗi chuyển thẳng): mỗi ví chia 2 ví
    trs = []
    for i in range(20):
        trs += [T(A(i), A(i + 1), 3, f"s{i}"), T(A(i), A(500 + i), 2, f"x{i}")]
    resume = {"expanded": [A(i) for i in range(20)]}
    g = G(trs, resume=resume, max_queue_depth=5, chain_ratio=0)
    assert A(7) not in g.nodes and g.nodes[A(6)].stop_reason == "too_deep" and not g.nodes[A(6)].expanded


def test_depth_stats_match_map_and_zero_edges():
    trs = [T(A(0), A(1), 2, "a"), T(A(0), A(2), 3, "b"), Transfer("z", "0", A(1), A(2), 0.0005, "SOL", NOW)]
    g = G(trs, chain_ratio=0, dust=0.0001)
    pl = build_payload(g, {}, [])
    ds = pl["meta"]["depth_stats"]
    assert sum(ds["nodes_per_depth"].values()) == len(pl["nodes"])
    old = json.loads(json.dumps(pl))
    old["nodes"].append(dict(old["nodes"][-1], id=A(99), depth=4))
    new = build_payload(G([T(A(0), A(1), 2, "a")], chain_ratio=0), {}, [])
    merge_prev_map(new, old)
    assert sum(new["meta"]["depth_stats"]["nodes_per_depth"].values()) == len(new["nodes"])
    e0 = {"id": "e", "from": A(1), "to": A(2), "sol_eq": 0.0}
    assert find_chains([], [e0]) == []
    # cạnh 0 SOL vẽ nét đứt
    g2 = G([T(A(0), A(1), 2, "a")], chain_ratio=0)
    g2._set_edge(A(1), A(0), [Transfer("t", "0", A(1), A(0), 5, "USDC", NOW)], A(0))
    g2.edges[(A(1), A(0))].usd = 0
    p2 = build_payload(g2, {}, [])
    z = [e for e in p2["edges"] if e["sol_eq"] == 0][0]
    assert z["vis"]["dashes"] and z["vis"]["label"] == "0 SOL"


def test_rules_depth_defaults():
    from tracer.flags import load_rules
    r = load_rules(Path(__file__).resolve().parents[1] / "flag_rules.json")
    assert r["depth"]["max_hops"] == 12 and r["depth"]["chain_ratio"] == 0.9
    assert al.alert_rules(r)["alert_time_budget_min"] == 30
    a = tr.parse_args(["--alert-budget", "10"])
    assert a.alert_budget == 10 and a.max_queue_depth is None


# ------------------------------------------------------------------ 2. cảnh báo ưu tiên + xoay vòng
def _checker(conn, seeds=()):
    ar = al.alert_rules({})
    return al.AlertChecker(conn, None, ar, {"nodes": {}, "splits": []}, None, {s: {"label": "D"} for s in seeds}, log=lambda *x: None)


def test_priority_always_and_rotation_cycles(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    pri = A(1, "P")
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("k", time.time(), "r", json.dumps({"wallet": pri, "origin": "Dev"})))
    watch = {A(0): "ví dev", pri: "có cảnh báo ≤ 30 ngày", **{A(i, "R"): "watch.txt" for i in range(10)}}
    seen_all = set()
    for _ in range(6):
        chk = _checker(conn, [A(0)])
        done = []
        clock = {"t": 0}

        def fake(a, *x, **k):
            done.append(a)
            clock["t"] += 1
        chk.check_wallet = fake
        monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * 10)
        chk.run(watch, budget_s=35)  # ~3 ví mỗi lần
        assert done[0] == A(0) and pri in done  # luôn kiểm tra
        seen_all |= set(done)
        assert chk.coverage["rotation_total"] == 10 and chk.coverage["priority"] == 2
    assert {A(i, "R") for i in range(10)} <= seen_all  # sau vài lần: phủ hết


def test_drop_only_silent_snipers_and_unlinked(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    s_old, s_new, unl = "Sa" + "1" * 42, "Sb" + "2" * 42, "Uc" + "3" * 42
    for w in (s_old, s_new):
        conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", (f"{w}|early_buy|x", time.time(), "r",
                                                             json.dumps({"wallet": w, "note": "nghi bot bắn tỉa"})))
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (s_old, "x", int(time.time()) - 10 * 86400, 0))
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", (s_new, "x", int(time.time()) - 86400, 0))
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("u", time.time(), "r", json.dumps({"wallet": unl, "origin": ""})))
    net = {"nodes": {}, "splits": []}
    w = al.build_watch([A(0)], tmp_path / "no.csv", tmp_path / "w.txt", {}, net, None, conn=conn, watch_unlinked=False)
    assert s_old not in w and unl not in w and A(0) in w
    w2 = al.build_watch([A(0)], tmp_path / "no.csv", tmp_path / "w.txt", {}, net, None, conn=conn, watch_unlinked=True)
    assert unl in w2 and s_new in w2 and s_old not in w2  # chỉ bỏ ví bắn tỉa đã im >= 7 ngày


# ------------------------------------------------------------------ 3. lý do theo dõi
def test_watch_csv_reason(tmp_path):
    p = al.write_watch_csv(tmp_path / "watch_list.csv", {A(0): "ví dev", A(1): "cờ red"}, {A(0)})
    rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0]["ly_do_theo_doi"].startswith("Ví dev") and rows[0]["cach_kiem_tra"] == "mọi lần chạy"
    assert "đỏ" in rows[1]["ly_do_theo_doi"] and rows[1]["cach_kiem_tra"] == "xoay vòng"
    from tracer.flags import write_current
    q = write_current(tmp_path / "f.csv", {A(1): {"level": "red", "source": "luật", "rule_names": ["chia tiền"], "reason": "x", "date": "d"}})
    r = list(csv.DictReader(q.read_text(encoding="utf-8-sig").splitlines()))[0]
    assert "Cờ đỏ" in r["ly_do_theo_doi"]
    cov = al.write_coverage_log(tmp_path / "c.csv", {"priority": 2, "rotation_checked": 3, "rotation_total": 10})
    assert "xoay_vong_tong" in cov.read_text(encoding="utf-8-sig")


# ------------------------------------------------------------------ 4. mục 5: 1 -> 3 -> 2
def test_run_all_order(tmp_path):
    calls = []
    a = tr.parse_args(["--all", "--holders", A(5, "C"), "--out", str(tmp_path)])
    tr.run_all(a, runner=lambda c: calls.append(c) or 0)
    ch = [c[c.index("--menu-choice") + 1] for c in calls]
    assert ch == ["1", "3", "2"] and "--alerts" not in calls[0]


# ------------------------------------------------------------------ 5. top 100 cố định
def test_holder_top_series_uses_stored_values():
    conn = sqlite3.connect(":memory:")
    hs = [{"owner": A(i), "amount": 10.0, "rank": i} for i in range(3)]
    ho.save_snapshot(conn, "M", 100, 1000.0, 3, hs, top=(12.5, [A(0), A(1)]))
    hist = ho.load_history(conn, "M", 200)
    assert hist[0]["top_pct"] == 12.5 and hist[0]["top_owners"] == [A(0), A(1)]
    res = {"holders": [{"owner": A(9), "amount": 500.0}], "supply": 1000.0, "dev": {}, "clusters": [],
           "top": {"pct": 50.0, "owners": [A(9)]}}
    ho.compare_history(res, hist)
    assert res["top"]["series"] == [12.5, 50.0]  # KHÔNG tính lại bằng top hôm nay (sẽ ra 0)
    # bảng cũ (chưa có cột) vẫn đọc được
    c2 = sqlite3.connect(":memory:")
    c2.execute("CREATE TABLE holder_scan (mint TEXT, ts INTEGER, supply REAL, n_owners INTEGER, PRIMARY KEY (mint, ts))")
    c2.execute("INSERT INTO holder_scan VALUES ('M', 1, 100.0, 1)")
    assert ho.load_history(c2, "M", 5)[0]["top_pct"] is None


# ------------------------------------------------------------------ 6 + 7. hàng loạt + gộp theo token
def _row(t, sig, wallet, mint, sol="", dev="Dev X (AAAA…BBBB)", lvl="Đỏ"):
    return {"thoi_gian_utc7": t, "muc": lvl, "tin_hieu": sig, "vi": wallet, "token_mint": mint, "sol": sol, "vi_dev_goc": dev,
            "manh": "", "ghi_chu": "", "chu_ky": ""}


def test_serial_launchers_and_token_groups(tmp_path):
    rows = [_row(f"2026-10-12 0{i}:00:00", "Tạo token mới", A(1), A(i, "M")) for i in range(6)]
    rows += [_row("2026-10-12 10:00:00", "Tạo token mới", A(2), A(50, "M"), dev="Dev Y (CCCC…DDDD)")]
    s = al.serial_launchers(rows, 5, 24)
    assert len(s) == 1 and s[0]["dev"] == "Dev X" and s[0]["n_tokens"] == 6
    assert al.serial_launchers(rows, 6, 24) == []
    buys = [_row("2026-10-12 12:00:00", "Mua sớm (≤ 10 phút sau khi tạo token)", A(10 + i), A(99, "M"), "1.5") for i in range(7)]
    buys[-1]["thoi_gian_utc7"] = "2026-10-12 12:00:12"
    buys += [_row("2026-10-12 13:00:00", "Mua sớm (≤ 10 phút sau khi tạo token)", A(80), A(98, "M"), "2", dev="")]
    g = al.token_groups(buys)
    assert g[0]["co_dev"] == "có" and g[0]["so_vi"] == 7 and abs(g[0]["tong_sol_mua"] - 10.5) < 1e-9
    assert "Dev X cùng 7 ví mua token" in g[0]["tom_tat"] and "0,2 phút" in g[0]["tom_tat"] and "10,50 SOL" in g[0]["tom_tat"]
    assert g[-1]["co_dev"] == "không"
    p = tmp_path / "alerts.csv"
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, list(buys[0]))
        w.writeheader()
        w.writerows(rows + buys)
    out = al.write_token_summary(p)
    assert out.name == "alerts_theo_token.csv" and "tom_tat" in out.read_text(encoding="utf-8-sig")
    from tracer import hub
    idx = hub.write_index(tmp_path, now=time.mktime((2026, 10, 12, 20, 0, 0, 0, 0, -1)))
    ov = (tmp_path / "_hub" / "overview.js").read_text(encoding="utf-8")
    alj = (tmp_path / "_hub" / "alerts.js").read_text(encoding="utf-8")
    assert '"serial":[{' in ov and "Dev X" in ov and '"groups":[' in alj
    page = idx.read_text(encoding="utf-8")
    assert "Dev tạo token hàng loạt" in page and "Gộp theo token" in page and "ẩn cảnh báo không nối ví dev" in page


def test_template_has_chain_card():
    t = (Path(__file__).resolve().parents[1] / "tracer" / "template.html").read_text(encoding="utf-8")
    assert "showChain" in t and "CHAIN_OF" in t
