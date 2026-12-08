"""v20.3: thứ tự bước cảnh báo, nhóm ví dev (EXAMPLE_B/EXAMPLE_C), bỏ trùng cảnh báo, bot bắn tỉa Fake…Bot1, tải trước, hoà vốn
Enhanced, credit theo ví dev, log UTF-8, giữ máy thức."""
import csv
import io
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import keepawake as ka
from tracer import logtee
from tracer import rpc as rp
from tracer.flags import global_rule_hits, load_rules
from tracer.groups import dev_groups, group_label, groups_text
from tracer.plan import dev_activity, group_time_plan, plan_text

from test_v19 import A, _checker

ROOT = Path(__file__).resolve().parent.parent
Z, C, K = A(0, "Z"), A(0, "C"), A(0, "K")


# ------------------------------------------------------------------ 5. thứ tự ưu tiên bước cảnh báo
def _run(conn, watch, monkeypatch, budget, step, seeds, pri):
    chk = _checker(conn, list(seeds))
    clock = {"t": 0}
    done = []

    def fake(a, *x, **k):
        done.append(a)
        clock["t"] += 1
    chk.check_wallet = fake  # thuộc tính của đối tượng -> chạy tuần tự (không song song)
    monkeypatch.setattr(al, "priority_wallets", lambda *x, **k: set(pri))
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * step)
    chk.run(watch, budget_s=budget)
    return chk, done


def test_order_dev_then_recent_then_rotation(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    devs = [A(i, "D") for i in range(5)]
    pri = [A(i, "P") for i in range(10)]
    rot = [A(i, "R") for i in range(50)]
    watch = {**{d: "ví dev" for d in devs}, **{p: "có cảnh báo" for p in pri}, **{r: "cờ orange" for r in rot}}
    # 100 bước thời gian: 5 ví dev + 10 ví ưu tiên XONG trước rồi mới tới xoay vòng
    chk, done = _run(conn, watch, monkeypatch, budget=100 * 10, step=10, seeds=devs, pri=pri)
    assert set(done[:5]) == set(devs)
    assert set(done[5:15]) == set(pri)
    assert all(a in rot for a in done[15:]) and len(done) > 15
    assert chk.coverage["priority_checked"] >= 10


def test_dev_time_does_not_eat_priority_share(monkeypatch):
    """v20.4 (M2): ví dev chiếm 80% thời gian. v20.3 tính hạn ưu tiên = đầu bước + 70% -> ví ưu tiên 0, xoay vòng vẫn chạy.
    Nay hạn ưu tiên = t_dev_end + (hạn - t_dev_end) × 0.7 -> 20 bước còn lại: ưu tiên ~14, xoay vòng ~6."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    devs = [A(i, "D") for i in range(80)]
    pri = [A(i, "P") for i in range(200)]
    rot = [A(i, "R") for i in range(200)]
    watch = {**{d: "ví dev" for d in devs}, **{p: "x" for p in pri}, **{r: "y" for r in rot}}
    chk, done = _run(conn, watch, monkeypatch, budget=100 * 10, step=10, seeds=devs, pri=pri)
    n_dev = sum(1 for a in done if a in devs)
    n_pri = sum(1 for a in done if a in pri)
    n_rot = sum(1 for a in done if a in rot)
    assert n_dev == 80
    assert 13 <= n_pri <= 15, n_pri  # v20.3: 0
    assert 5 <= n_rot <= 7, n_rot
    assert n_pri > n_rot
    first_rot = next(i for i, a in enumerate(done) if a in rot)
    assert all(a not in pri for a in done[first_rot:])
    assert chk.pri_deadline == pytest.approx(chk.t_dev_end + (chk.deadline - chk.t_dev_end) * 0.7)


def test_rotation_share_zero_means_priority_first(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    pri = [A(i, "P") for i in range(200)]
    watch = {Z: "ví dev", **{p: "x" for p in pri}, **{A(i, "R"): "y" for i in range(10)}}
    chk = _checker(conn, [Z])
    chk.ar["rotation_time_share_max"] = 0.0
    clock = {"t": 0}
    done = []

    def fake(a, *x, **k):
        done.append(a)
        clock["t"] += 1
    chk.check_wallet = fake
    monkeypatch.setattr(al, "priority_wallets", lambda *x, **k: set(pri))
    monkeypatch.setattr(al.time, "time", lambda: 1000 + clock["t"] * 10)
    chk.run(watch, budget_s=500)
    assert all(not a.startswith("R") for a in done)


def test_old_priority_time_share_removed():
    assert "priority_time_share" not in al.DEFAULT_ALERTS and al.DEFAULT_ALERTS["rotation_time_share_max"] == 0.3
    assert "1 - rot_share" in Path(al.__file__).read_text(encoding="utf-8").replace("(1-rot_share)", "1 - rot_share") \
        or "(1 - rot_share)" in Path(al.__file__).read_text(encoding="utf-8")


# ------------------------------------------------------------------ 2. nhóm ví dev (EXAMPLE_B + EXAMPLE_C)
def _res(seed, wallets, edges=(), paths=None, extra_nodes=()):
    nodes = [{"id": seed, "type": "seed", "paths": [[seed]]}]
    nodes += [{"id": w, "type": "wallet", "paths": [[seed, w]]} for w in wallets]
    nodes += list(extra_nodes)
    for n in nodes:
        if paths and n["id"] in paths:
            n["paths"] = paths[n["id"]]
    return {"meta": {"seed_info": {"address": seed, "fully_scanned": True}}, "nodes": nodes,
            "edges": [{"from": a, "to": b} for a, b in edges]}


def _example_b_c(shared=6, own=4, link=True):
    sh = [A(i, "S") for i in range(shared)]
    z = _res(Z, sh + [A(i, "z") for i in range(own)], edges=[(C, Z)] if link else [],
             extra_nodes=[{"id": C, "type": "wallet", "paths": [[Z, C]]}] if link else [])
    c = _res(C, sh + [A(i, "c") for i in range(own)], edges=[(C, Z)] if link else [])
    return [z, c]


def test_dev_groups_link_and_overlap():
    g = dev_groups(_example_b_c(), None, [Z, C])
    assert g["of"] == {Z: Z, C: Z} and g["members"] == {Z: [Z, C]}
    ln = g["links"][0]
    assert ln["hop"] == 1 and ln["shared"] == 6 and ln["grouped"]
    assert "chung 6 ví" in groups_text(g, {Z: {"label": "EXAMPLE_B"}, C: {"label": "EXAMPLE_C"}})
    assert group_label(g, Z, {Z: {"label": "EXAMPLE_B"}, C: {"label": "EXAMPLE_C"}}) == "EXAMPLE_B + EXAMPLE_C"


def test_dev_groups_need_both_link_and_overlap():
    # chung nhiều ví nhưng KHÔNG nối nhau (ví dụ: ~40%) -> không gộp
    g = dev_groups(_example_b_c(link=False), None, [Z, C])
    assert g["of"] == {Z: Z, C: C}
    # nối trực tiếp nhưng chung ít (≤ 30%) -> không gộp
    g = dev_groups(_example_b_c(shared=2, own=8), None, [Z, C])
    assert g["of"][C] == C
    # tắt
    assert dev_groups(_example_b_c(), {"enabled": False}, [Z, C])["of"][C] == C
    # mã nhóm theo thứ tự dev_wallets.json
    assert dev_groups(_example_b_c(), None, [C, Z])["of"] == {Z: C, C: C}


def test_shared_rule_counts_groups():
    r = load_rules(None)
    res = _example_b_c()
    sh = [h for h in global_rule_hits(res, r) if h["rule"] == "shared"]
    assert sh == []  # EXAMPLE_B + EXAMPLE_C là 1 nhóm -> ví chung của 2 ví này KHÔNG còn cờ cam
    r2 = json.loads(json.dumps(r))
    r2["shared"]["count_groups"] = False
    assert len([h for h in global_rule_hits(res, r2) if h["rule"] == "shared"]) >= 6
    # ví dev thứ 3 không cùng nhóm vẫn tính
    res.append(_res(K, [A(0, "S")]))
    hs = [h for h in global_rule_hits(res, r) if h["rule"] == "shared"]
    assert {h["address"] for h in hs} == {A(0, "S")} and "(2 nhóm)" in hs[0]["reason"]


def _alerts_csv(p, rows):
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["thoi_gian_utc7", "vi_dev_goc"])
        w.writeheader()
        w.writerows(rows)


def test_activity_counted_once_per_group(tmp_path):
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    p = tmp_path / "alerts.csv"
    _alerts_csv(p, [{"thoi_gian_utc7": now, "vi_dev_goc": "Dev Token EXAMPLE_C | Dev Token EXAMPLE_B"}] * 5
                + [{"thoi_gian_utc7": now, "vi_dev_goc": "Dev Token EXAMPLE_B"}] * 2)
    seeds = {Z: {"label": "Dev Token EXAMPLE_B"}, C: {"label": "Dev Token EXAMPLE_C"}, K: {"label": "Gamma"}}
    g = {"of": {Z: Z, C: Z, K: K}, "members": {Z: [Z, C], K: [K]}}
    assert dev_activity(p, seeds) == {Z: 7, C: 5, K: 0}  # trước: 12 cảnh báo cho cả mạng lưới
    assert dev_activity(p, seeds, groups=g) == {Z: 7, K: 0}


def test_group_time_plan_and_text():
    g = {"of": {Z: Z, C: Z, K: K}, "members": {Z: [Z, C], K: [K]}}
    plan = group_time_plan([Z, C, K], {Z: 50, K: 0}, {}, {"min_share": 0.1, "max_share": 0.6}, g)
    assert abs(sum(plan.values()) - 1) < 1e-6
    assert abs(plan[Z] + plan[C] - 0.6) < 1e-6 and abs(plan[Z] - plan[C]) < 1e-6  # nhóm tối đa 60%, chia đều
    t = plan_text(plan, {Z: {"label": "EXAMPLE_B"}, C: {"label": "EXAMPLE_C"}, K: {"label": "Gamma"}}, {Z: 50, K: 0}, {}, 3600, groups=g)
    assert "Nhóm EXAMPLE_B + EXAMPLE_C 60%" in t and "đếm 1 lần cho cả nhóm" in t
    # EXAMPLE_C đã xong: phần nhỏ cập nhật, EXAMPLE_B nhận phần còn lại của nhóm
    p2 = group_time_plan([Z, C, K], {Z: 50, K: 0}, {C: True}, {"min_share": 0.1, "max_share": 0.6}, g)
    assert p2[C] < p2[Z] and abs(sum(p2.values()) - 1) < 1e-6


def test_alert_menu5_text_not_zero_minutes():
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert "cảnh báo chạy ở bước riêng sau" in src


# ------------------------------------------------------------------ 3. bỏ trùng cảnh báo + 3b bot bắn tỉa
def test_dedup_alerts_key_and_merge():
    r1 = {"sig": "s1", "wallet": "w", "signal": "split_then_buy", "mint": "m", "buyers": ["a"], "origin": "EXAMPLE_B"}
    r2 = {"sig": "s1", "wallet": "w", "signal": "split_then_buy", "mint": "m", "buyers": ["b"], "strong": True,
          "origin": "EXAMPLE_B | EXAMPLE_C"}
    r3 = {"sig": "s1", "wallet": "w", "signal": "early_buy", "mint": "m"}
    out = al.dedup_alerts([r1, r2, r3, {"sig": "", "signal": "x"}, {"sig": "", "signal": "x"}])
    assert len(out) == 4 and out[0]["buyers"] == ["a", "b"] and out[0]["strong"] and out[0]["origin"] == "EXAMPLE_B | EXAMPLE_C"


OUT = A(77, "o")  # người tạo token NGOÀI mạng lưới


def _split_checker(conn, n_mints, sender, seeds=(Z, C), group=True, creator=OUT, early=1, sols=None):
    ws = [A(i, "w") for i in range(3)]
    net = {"nodes": {w: {"seeds": [Z, C]} for w in ws},
           "splits": [{"seed": Z, "sender": sender, "dsts": ws}, {"seed": C, "sender": sender, "dsts": ws}]}
    chk = al.AlertChecker(conn, None, al.alert_rules({}), net, None, {s: {"label": s[:4]} for s in seeds},
                          log=lambda *x: None)
    now = int(time.time())
    chk.now = now
    if group:
        chk.group_of = {Z: Z, C: Z}
    for k in range(n_mints):
        m = f"M{k:03d}" + "m" * 40
        for i, w in enumerate(ws):
            sol = (sols[k % len(sols)] if sols else 1.25)
            conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, m, f"sig{k}_{i}", now - 60 * k, sol, early))
        if creator:
            conn.execute("INSERT INTO mint_info VALUES (?,?,?,?)", (m, now, creator, 1))
    return chk


def test_split_then_buy_once_per_group():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    snd = A(5, "x")
    chk = _split_checker(conn, 1, snd)
    chk.group_signals()
    rows = [r for r in chk.new if r["signal"] == "split_then_buy"]
    assert len(rows) == 1  # v20.2: 2 dòng y hệt (1 theo EXAMPLE_B, 1 theo EXAMPLE_C)
    keys = [k for (k,) in conn.execute("SELECT key FROM alerts") if k.startswith("split_then_buy")]
    assert keys == [f"split_then_buy|{min(Z, C)}|M000" + "m" * 40]  # v20.4: ví dev nhỏ nhất a→z của nhóm
    # không có nhóm -> 2 khoá như trước
    conn2 = sqlite3.connect(":memory:")
    conn2.executescript(al.SCHEMA)
    chk2 = _split_checker(conn2, 1, snd, group=False)
    chk2.group_signals()
    assert conn2.execute("SELECT COUNT(*) FROM alerts WHERE key LIKE 'split_then_buy|%'").fetchone()[0] == 2


def test_split_bot_downgraded_to_info_summary():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    bot = A(31, "K")  # như Fake…Bot1
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    assert [r for r in chk.new if r["signal"] == "split_then_buy"] == []
    assert len(chk.bot_summary) == 1 and chk.bot_summary[0]["n_alerts"] == 12
    assert "nghi bot bắn tỉa" in chk.bot_summary[0]["note"] and "1.25" in chk.bot_summary[0]["note"]
    assert sum(1 for r in chk.info if r["signal"] == "split_then_buy") == 1  # 1 dòng / lượt
    bw = al.bot_wallets(conn)
    assert bw[bot] == "sender" and all(bw[A(i, "w")] == "buyer" for i in range(3))


def test_split_not_bot_when_network_created_or_seed():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    chk = _split_checker(conn, 12, A(31, "K"), creator=Z)  # token do ví dev tạo -> tín hiệu thật
    chk.group_signals()
    assert len([r for r in chk.new if r["signal"] == "split_then_buy"]) == 12 and al.bot_wallets(conn) == {}
    conn2 = sqlite3.connect(":memory:")
    conn2.executescript(al.SCHEMA)
    chk2 = _split_checker(conn2, 12, Z)  # ví dev không bao giờ bị coi là bot
    chk2.group_signals()
    assert al.bot_wallets(conn2) == {}


def _b58(n: int) -> str:
    alpha = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    x, out = int.from_bytes(bytes([n + 1]) * 32, "big"), ""
    while x:
        x, r = divmod(x, 58)
        out = alpha[r] + out
    return out


def test_bot_wallets_excluded_from_watch_list(tmp_path):
    from tracer.labels import is_valid_address
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    bot, other = _b58(31), _b58(1)
    assert is_valid_address(bot) and is_valid_address(other)
    conn.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (bot, "sender", bot, 12, time.time()))
    fc = tmp_path / "flags_current.csv"
    fc.write_text(f"address,level\n{bot},orange\n{other},orange\n", encoding="utf-8")
    buyer = _b58(40)
    conn.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (buyer, "buyer", bot, 0, time.time()))
    w = al.build_watch([Z], fc, tmp_path / "watch.txt", {}, {"nodes": {}, "splits": []}, None, conn=conn)
    # v20.4: ví gửi bot KHÔNG bị bỏ hẳn: vẫn xoay vòng (không còn lý do 'cờ cam'); ví mua của cụm bot tạm bỏ
    assert w[bot] == al.BOT_WATCH_REASON and w[other] == "cờ orange" and Z in w and buyer not in w
    w_drop = al.build_watch([Z], fc, tmp_path / "watch.txt", {}, {"nodes": {}, "splits": []}, None, conn=conn,
                            bot_ar=dict(al.DEFAULT_ALERTS, split_bot_watch="drop"))
    assert bot not in w_drop
    # nhãn hết hạn (14 ngày) -> trở lại bình thường
    conn.execute("UPDATE bot_wallets SET last_seen=?", (time.time() - 15 * 86400,))
    w_exp = al.build_watch([Z], fc, tmp_path / "watch.txt", {}, {"nodes": {}, "splits": []}, None, conn=conn)
    assert w_exp[bot] == "cờ orange"
    conn.execute("UPDATE bot_wallets SET last_seen=?", (time.time(),))
    # ghim tay vẫn giữ
    w2 = al.build_watch([Z], fc, tmp_path / "watch.txt", {bot: {"level": "red"}}, {"nodes": {}, "splits": []}, None, conn=conn)
    assert bot in w2


def test_reevaluate_moves_bot_split_rows_to_info():
    bot = A(31, "K")
    rows = [{"sig": "s1", "signal": "split_then_buy", "wallet": bot, "mint": "m1", "level": "red", "time": "2026-10-16 10:00:00",
             "buyers": [A(1), A(2)], "strong": True},
            {"sig": "s2", "signal": "split_then_buy", "wallet": A(9), "mint": "m2", "level": "red", "time": "2026-10-16 10:00:00",
             "buyers": [A(3), A(4)], "strong": True}]
    out, info = al.reevaluate(rows, al.alert_rules({}), bots={bot: "sender"})
    assert [r["wallet"] for r in out if r["signal"] == "split_then_buy"] == [A(9)]
    assert any(r["wallet"] == bot for r in info)


def test_finalize_demotes_bot_orange_to_yellow(tmp_path):
    from test_v6 import X, payload
    from tracer.finalize import finalize
    out = tmp_path / "output"
    sd = out / "dev_Sxxx"
    sd.mkdir(parents=True)
    p = payload()
    p["rule_hits"] = [{"address": X, "level": "orange", "rule": "split", "reason": "chia 8.40 SOL cho 6 ví"}]
    (sd / "data.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    args = (out, ROOT / "tracer" / "template.html", load_rules(None), tmp_path / "flags.csv", tmp_path / "watch.txt", [], [], "r1")
    r0 = finalize(*args)
    assert r0["flags"][X]["level"] == "orange" and r0["n_bot_demoted"] == 0
    r1 = finalize(*args, bots={X: "sender"})
    assert r1["flags"][X]["level"] == "yellow" and "nghi bot bắn tỉa" in r1["flags"][X]["reason"] and r1["n_bot_demoted"] == 1
    assert "bots=bots_" in (ROOT / "trace.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 4. tải trước
def test_prefetch_off_by_default():
    assert load_rules(None)["map"]["prefetch"] == 0
    from tracer import plan
    assert plan.DEFAULTS.get("prefetch", 0) == 0
    assert 'mcfg.get("prefetch", 0)' in (ROOT / "trace.py").read_text(encoding="utf-8")


def test_prefetch_prune_keeps_wallet_being_expanded():
    from test_v19 import T
    from test_v20_1 import _graph
    trs = [T(A(0), A(i), 5.0 + i, f"s{i}") for i in range(1, 6)] + [T(A(2), A(9), 3.0, "x")]
    g = _graph(trs)
    ev = []
    g.prefetch_fn, g.prefetch_k = (lambda xs: ev.append(("pre", list(xs)))), 3
    g.prefetch_prune_fn = lambda keep: ev.append(("prune", set(keep)))
    ens = g.ensure_fn
    g.ensure_fn = lambda a, *x: (ev.append(("ensure", a)), ens(a, *x))[1]
    g.trace_seed(A(0))
    checked = 0
    for i, (k, v) in enumerate(ev):
        if k == "ensure":
            prunes = [x for x in ev[:i] if x[0] == "prune"]
            if prunes and ev[i - 1][0] in ("prune", "pre"):
                assert v in prunes[-1][1]  # v20.2: ví sắp mở rộng bị bỏ khỏi bộ tải trước -> dùng 0 / 117
                checked += 1
    assert checked >= 3


# ------------------------------------------------------------------ 1. hoà vốn Enhanced (chỉ phần chưa có gợi ý)
class _Cache:
    def __init__(self, sc=None):
        self.sc = sc

    def get_seed_scan(self, a):
        return self.sc


def _fetcher(sc=None, be=1.0):
    from tracer.fetcher import Fetcher
    f = object.__new__(Fetcher)
    f.cache = _Cache(sc)
    f.enhanced_break_even = be
    return f


def test_enhanced_break_even_small_need_goes_direct():
    st = {}
    f = _fetcher()
    assert f._enhanced_not_worth(K, ["s1"], 3000, st) == ["s1"]  # Gamma: 1 chữ ký: Enhanced 100 credit vs 1
    assert st["enh_ratio"] < 0.1
    need = [f"s{i}" for i in range(2872)]  # EXAMPLE_C: tỉ lệ ~0.9-0.97 < 1.0 -> tải thẳng (đủ quỹ)…
    f2 = _fetcher()
    f2.direct_max_txs = 5000
    assert len(f2._enhanced_not_worth(C, need, 3000, {})) == 2872
    # …v20.4 (L2): nhưng mặc định chỉ tải thẳng <= 500 giao dịch / khúc (tải thẳng tốn ~10 lần số request)
    assert _fetcher()._enhanced_not_worth(C, need, 3000, {}) == []


def test_enhanced_break_even_large_need_keeps_enhanced():
    need = [f"s{i}" for i in range(10260)]  # EXAMPLE_B: vượt quỹ tải chi tiết -> vẫn lọc trước
    assert _fetcher()._enhanced_not_worth(Z, need, 3000, {}) == []
    # tỉ lệ bỏ qua thật cao + ngưỡng thấp -> Enhanced đáng
    f = _fetcher({"skipped_total": 9900, "fetched_total": 100}, be=0.9)
    assert f._enhanced_not_worth(Z, [f"s{i}" for i in range(500)], 3000, {}) == []
    assert _fetcher(be=0)._enhanced_not_worth(K, ["s1"], 3000, {}) == []  # 0 = tắt so sánh
    assert _fetcher()._enhanced_not_worth(K, [], 3000, {}) == []


def test_enhanced_hints_cached_by_signature():
    src = (ROOT / "tracer" / "fetcher.py").read_text(encoding="utf-8")
    assert "known_hints" in src and "save_hints" in src and "_enhanced_not_worth" in src
    assert load_rules(None)["map"]["enhanced_break_even"] == 1.0


# ------------------------------------------------------------------ 6. credit theo ví dev
def test_credit_meter_is_per_thread():
    with rp.credit_meter() as m:
        rp._meter_add(5)
        t = threading.Thread(target=lambda: rp._meter_add(100))
        t.start()
        t.join()
        with rp.credit_meter() as inner:
            rp._meter_add(2)
    assert m.credits == 7 and inner.credits == 2
    rp._meter_add(1)  # ngoài mọi đồng hồ: không lỗi
    assert m.credits == 7


def test_dev_credit_text_and_run_log_columns():
    t = tr.dev_credit_text({"EXAMPLE_B + EXAMPLE_C": {"map": 12345, "enh": 10300, "alerts": 800}, "Gamma": {"map": 50, "enh": 0, "alerts": 0}})
    # v20.8: nhãn đúng 'lọc trước' (Parsed Events + Enhanced), trước ghi nhầm 'Enhanced'
    assert t.startswith("EXAMPLE_B + EXAMPLE_C: bản đồ 12,345 (lọc trước 10,300) · cảnh báo 800") and "Gamma: bản đồ 50" in t
    assert "credit_enhanced" in al.RUN_LOG_COLS and "credit_theo_dev" in al.RUN_LOG_COLS
    dc, enh, pe = tr.merge_dev_credit([{"enh": 100, "dev_credit": {"Z": {"map": 10, "enh": 5}}},
                                       {"enh": 0, "dev_credit": {"Z": {"alerts": 3}, "K": {"map": 1}}}], with_pe=True)
    # v20.8: bước cũ (không có khoá 'pe') đã cộng Parsed Events vào 'enh' -> tính là Parsed Events, Enhanced thật = 0
    assert dc["Z"] == {"map": 10, "enh": 5, "alerts": 3} and dc["K"]["map"] == 1 and enh == 0 and pe == 100


def test_add_dev_credit_split_by_group():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    chk = al.AlertChecker(conn, None, al.alert_rules({}), {"nodes": {A(1): {"seeds": [Z, C]}, A(2): {"seeds": [Z, K]}},
                                                           "splits": []}, None, {Z: {}, C: {}, K: {}}, log=lambda *x: None)
    chk.group_of = {Z: Z, C: Z, K: K}
    chk._add_dev_credit(A(1), 10)  # EXAMPLE_B + EXAMPLE_C cùng nhóm -> cả 10 cho nhóm
    chk._add_dev_credit(A(2), 10)  # 2 nhóm -> chia đôi
    chk._add_dev_credit(A(7), 4)
    assert chk.credit_by_dev == {Z: 15, K: 5, "(không nối ví dev)": 4}


# ------------------------------------------------------------------ 7. log UTF-8, lưu ý 1 lần
def test_logtee_writes_utf8_and_redacts(tmp_path, monkeypatch):
    key = "abcdef12-3456-7890-abcd-ef1234567890"
    monkeypatch.setenv("HELIUS_API_KEY_TEST", key)
    monkeypatch.delenv(logtee.LOG_ENV, raising=False)
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    p = tmp_path / "logs" / "run.log"
    assert logtee.install(p, header="dev-tracer v20.3") is not None
    try:
        assert os.environ[logtee.LOG_ENV] == str(p)
        print(f"cảnh báo ✓ https://mainnet.helius-rpc.com/?api-key={key} {key}")
    finally:
        logtee.uninstall()
    assert logtee.LOG_ENV not in os.environ
    txt = p.read_text(encoding="utf-8")
    assert "cảnh báo ✓" in txt and key not in txt and "dev-tracer v20.3" in txt
    assert key not in buf.getvalue() and "cảnh báo ✓" in buf.getvalue()


def test_prune_logs(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    for i in range(35):
        f = d / f"run_{i:03d}.log"
        f.write_text("x", encoding="utf-8")
        os.utime(f, (1000 + i, 1000 + i))
    assert logtee.prune_logs(d, 30) == 5 and len(list(d.glob("run_*.log"))) == 30


def test_log_target(monkeypatch, tmp_path):
    monkeypatch.delenv(logtee.LOG_ENV, raising=False)
    monkeypatch.setenv("DEV_TRACER_NO_AUTO_LOG", "1")
    assert tr._log_target(["--all"]) is None
    assert tr._log_target(["--log-file", "x.log"]) == Path("x.log")
    assert tr._log_target(["--all", "--no-log-file", "--log-file", "x.log"]) is None
    monkeypatch.delenv("DEV_TRACER_NO_AUTO_LOG")
    monkeypatch.setattr(tr, "ROOT", tmp_path)
    t = tr._log_target(["--menu-choice", "2"])
    assert t.parent == tmp_path / "logs" and t.name.startswith("run_")
    assert tr._log_target(["--wallet", "x"]) is None
    monkeypatch.setenv(logtee.LOG_ENV, str(tmp_path / "parent.log"))
    assert tr._log_target(["--menu-choice", "2"]) == tmp_path / "parent.log"  # bước con ghi chung log lựa chọn 5


def test_notices_printed_once(monkeypatch, capsys):
    from tracer import flags
    monkeypatch.setattr(flags, "NOTICES", ["flag_rules.json cũ", "flag_rules.json cũ"])
    monkeypatch.delenv(tr.NOTICE_ENV, raising=False)
    tr._print_notices()
    assert capsys.readouterr().out.count("Lưu ý: flag_rules.json cũ") == 1
    monkeypatch.setenv(tr.NOTICE_ENV, "1")
    tr._print_notices()
    assert capsys.readouterr().out == ""


def test_bat_files_force_utf8():
    rb = (ROOT / "run.bat").read_text(encoding="utf-8")
    assert "set PYTHONIOENCODING=utf-8" in rb and "set PYTHONUTF8=1" in rb
    rt = (ROOT / "run_task.bat").read_text(encoding="utf-8")
    assert "--log-file" in rt and "Tee-Object" not in rt.replace("Khong can Tee-Object", "") and "PYTHONIOENCODING=utf-8" in rt


def test_html_marks_old_wallets():
    from tracer.output import merge_prev_map
    src = (ROOT / "tracer" / "template.html").read_text(encoding="utf-8")
    assert "VÍ CŨ" in src and "chưa quét lại lượt này" in src
    assert "VÍ CŨ" in Path(merge_prev_map.__code__.co_filename).read_text(encoding="utf-8")


def test_version():
    import tracer
    assert tracer.__version__ >= "20.3"


# ------------------------------------------------------------------ giữ máy thức
class _Api:
    def __init__(self):
        self.calls = []

    def __call__(self, flags):
        self.calls.append(flags)
        return 1


@pytest.fixture(autouse=True)
def _reset_ka():
    ka._STATE.update(active=False, depth=0)
    yield
    ka._STATE.update(active=False, depth=0)


def test_keep_awake_flags_and_release():
    api = _Api()
    with ka.keep_awake(api=api):
        assert api.calls == [0x80000001]
    assert api.calls == [0x80000001, 0x80000000]
    assert ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED == 0x80000001


def test_keep_awake_released_on_error_and_ctrl_c():
    for exc in (RuntimeError, KeyboardInterrupt):
        api = _Api()
        with pytest.raises(exc):
            with ka.keep_awake(api=api):
                raise exc()
        assert api.calls == [0x80000001, 0x80000000]


def test_keep_awake_nested_releases_once():
    api = _Api()
    with ka.keep_awake(api=api):
        with ka.keep_awake(api=api):
            pass
        assert api.calls == [0x80000001]
    assert api.calls == [0x80000001, 0x80000000]


def test_keep_awake_noop_on_linux(monkeypatch):
    monkeypatch.setattr(ka.sys, "platform", "linux")
    assert ka._api() is None
    with ka.keep_awake() as k:
        assert k.on is False
    assert ka._STATE == {"active": False, "depth": 0}


def test_main_wraps_keep_awake(monkeypatch):
    seen = []

    class _KA:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            seen.append("on")

        def __exit__(self, *e):
            seen.append("off")
            return False
    monkeypatch.setattr(ka, "keep_awake", _KA)
    monkeypatch.setattr(tr, "_main_logged", lambda argv=None: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        tr.main(["--menu-choice", "2"])
    assert seen == ["on", "off"]
    seen.clear()
    monkeypatch.setattr(tr, "_main_logged", lambda argv=None: 0)
    assert tr.main(["--no-keep-awake"]) == 0 and seen == []
