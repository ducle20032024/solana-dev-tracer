"""v4: --resume, luật DỊCH VỤ (nghi) > 5.000 tx/ngày, ví chung/chia tiền loại trừ dịch vụ/sàn/hub, quét dần ví dev."""
import json
import time

from tracer.cache import Cache
from tracer.engine import GraphBuilder, Params
from tracer.flags import global_rule_hits, load_rules, seed_rule_hits
from tracer.labels import Label, LabelBook
from tracer.merge import merge
from tracer.parser import Transfer

SYS = "11111111111111111111111111111111"
CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"


def addr(i):
    return ("V%03d" % i).replace("0", "z") + "x" * 40


def T(src, dst, amt, sig, t=1700000000):
    return Transfer(sig, "0", src, dst, amt, "SOL", t)


def gb(trs, seed=None, labels=None, ensure=None, activity=None, **kw):
    labels = labels or LabelBook({CEX: Label("Binance", "cex", "Binance")}, {})
    acc = lambda a: {x: {"exists": True, "owner": SYS, "executable": False} for x in a}
    return GraphBuilder(Params(**kw), labels, {seed or addr(0): {"label": "Dev"}},
                        transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                        ensure_fn=ensure, accounts_fn=acc, activity_fn=activity, log=lambda *x: None)


# ---------------- --resume ----------------
CHAIN = [T(addr(i), addr(i + 1), 5, f"c{i}") for i in range(12)]


def test_resume_continues_saved_queue_without_rpc_on_done_wallets():
    calls1 = []

    def slow(a, s, p="both"):
        calls1.append(a)
        time.sleep(0.15)
    g1 = gb(CHAIN, ensure=slow, direction="out", time_budget=0.5)
    g1.trace_seed(addr(0))
    st = g1.seed_status[addr(0)]
    assert not st["complete"] and st["limit"] == "time_budget" and st["queued"] >= 1
    state = json.loads(json.dumps(st["state"]))  # lưu/nạp qua JSON như trong cache
    assert state["queue"] and state["expanded"][0] == addr(0)
    done = set(state["expanded"])

    calls2 = []
    g2 = gb(CHAIN, ensure=lambda a, s, p="both": calls2.append(a), direction="out", time_budget=0)
    g2.trace_seed(addr(0), resume=state)
    assert g2.seed_status[addr(0)]["complete"]
    assert addr(12) in g2.nodes, "đi tiếp tới cuối chuỗi"
    assert not (set(calls2) & (done - {addr(0)})), "ví đã mở rộng không gọi RPC lại"
    assert state["queue"][0][0] in calls2, "bắt đầu từ hàng đợi còn dở"
    assert g2.seed_status[addr(0)]["resumed"] == len(done) - 1


def test_resume_replay_not_counted_in_time_budget():
    state = {"expanded": [addr(i) for i in range(12)]}
    slow_trs = CHAIN

    def tf(a):
        time.sleep(0.03)  # dựng lại từ bộ nhớ hơi chậm
        return [t for t in slow_trs if a in (t.src, t.dst)]
    acc = lambda a: {x: {"exists": True, "owner": SYS, "executable": False} for x in a}
    g = GraphBuilder(Params(direction="out", time_budget=0.2), LabelBook({}, {}), {addr(0): {"label": "Dev"}},
                     transfers_fn=tf, accounts_fn=acc, log=lambda *x: None)
    g.trace_seed(addr(0), resume=state)
    assert g.seed_status[addr(0)]["complete"], "thời gian dựng lại không tính vào --time-budget"


def test_cache_bfs_state_roundtrip(tmp_path):
    c = Cache(tmp_path / "c.db")
    c.save_bfs_state(addr(0), {"expanded": [addr(0)], "queue": [[addr(1), 1, "out"]], "complete": False})
    s = c.get_bfs_state(addr(0))
    assert s["queue"] == [[addr(1), 1, "out"]] and not s["complete"]
    c.set_seed_scan(addr(0), 123, "sig", False, 5, 6)
    assert c.get_seed_scan(addr(0))["cursor_slot"] == 123
    c.close()


# ---------------- DỊCH VỤ (nghi) ----------------
def test_service_rule_over_5000_tx_per_day_stops_branch():
    svc, ok, child = addr(1), addr(2), addr(3)
    trs = [T(addr(0), svc, 5, "a"), T(svc, child, 5, "b"), T(addr(0), ok, 5, "c"), T(ok, addr(4), 5, "d")]
    rates = {svc: 6000, ok: 4999}
    g = gb(trs, activity=lambda a: {"tx_per_day": rates.get(a, 1)}, direction="out")
    g.run()
    n = g.nodes[svc]
    assert n.type == "stop" and n.stop_reason == "service_suspect" and n.label == "DỊCH VỤ (nghi)"
    assert child not in g.nodes, "dừng nhánh ở ví dịch vụ"
    assert g.nodes[ok].type == "wallet" and addr(4) in g.nodes, "≤ 5000 tx/ngày vẫn đi tiếp"


def test_service_threshold_configurable_and_disable():
    svc = addr(1)
    trs = [T(addr(0), svc, 5, "a"), T(svc, addr(3), 5, "b")]
    act = lambda a: {"tx_per_day": 3000 if a == svc else 1}
    g = gb(trs, activity=act, direction="out", service_tx_per_day=2000)
    g.run()
    assert g.nodes[svc].stop_reason == "service_suspect"
    g = gb(trs, activity=act, direction="out", service_tx_per_day=0)
    g.run()
    assert g.nodes[svc].type == "wallet" and addr(3) in g.nodes


def test_services_json_accepts_self_detected_note(tmp_path):
    (tmp_path / "labels").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "labels" / "services.json").write_text(json.dumps({"wallets": {
        addr(1): {"label": "DỊCH VỤ (nghi)", "note": "tự phát hiện, cần xác minh"},
        addr(2): {"label": "ghi chú khác", "note": "đoán thế"},
        addr(3): {"label": "không nguồn"}}}), encoding="utf-8")
    lb = LabelBook.load(tmp_path / "data")
    assert addr(1) in lb.services and addr(2) not in lb.services and addr(3) not in lb.services
    assert lb.is_stop(addr(1))


def test_real_services_json_has_detected_wallets():
    from tracer.config import DATA_DIR
    lb = LabelBook.load(DATA_DIR)
    for a in ("471pGmxjFGB65Q7nN28Kz8tKKwWUxSzTuDrvL3ZGUyig", "8HyT9CyPwSEHugCv87HTK4JXzf8J18JRXiHxcfXbRf3U"):
        assert a in lb.services and "cần xác minh" in lb.services[a].source


# ---------------- ví chung / chia tiền loại trừ dịch vụ, sàn, hub ----------------
def _res(seed, nodes, full=True):
    return {"meta": {"seed_info": {"address": seed, "fully_scanned": full, "label": seed[:4], "html": "x.html"}},
            "nodes": nodes, "_dir": seed[:4]}


def _n(a, t="wallet", sr="", seeds=()):
    return {"id": a, "type": t, "stop_reason": sr, "label": "", "exchange": "", "depth": 1, "vol_in": 1, "vol_out": 1,
            "depth_by_seed": {s: 1 for s in seeds}, "role_by_seed": {}}


def test_shared_rule_excludes_services_cex_hubs():
    s1, s2 = addr(100), addr(200)
    W, SVC, SUS, HUB = addr(1), addr(2), addr(3), addr(4)

    def nodes(s):
        return [_n(s, "seed"), _n(W, seeds=[s]), _n(SVC, "stop", "service", [s]), _n(SUS, "stop", "service_suspect", [s]),
                _n(HUB, "wallet", "hub", [s]), _n(CEX, "cex", "cex", [s])]
    res = [_res(s1, nodes(s1)), _res(s2, nodes(s2))]
    shared = {h["address"] for h in global_rule_hits(res, load_rules(None)) if h["rule"] == "shared"}
    assert shared == {W}
    m = merge(res, {})
    assert m["shared"] == [W], "vi_chung.csv / tong_hop chỉ có ví cá nhân"
    ids = {n["id"] for n in m["nodes"]}
    assert SVC not in ids and SUS not in ids and HUB not in ids


def test_hub_flagged_in_one_seed_but_wallet_in_other_still_excluded():
    s1, s2, H = addr(100), addr(200), addr(5)
    res = [_res(s1, [_n(s1, "seed"), _n(H, "wallet", "hub", [s1])]),
           _res(s2, [_n(s2, "seed"), _n(H, "wallet", "", [s2])])]
    assert not [h for h in global_rule_hits(res, load_rules(None)) if h["rule"] == "shared"]
    assert merge(res, {})["shared"] == []


def test_engine_shared_nodes_exclude_hub_and_service():
    s1, s2, X, H = addr(0), addr(50), addr(1), addr(2)
    trs = [T(s1, X, 5, "a"), T(s2, X, 5, "b"), T(s1, H, 5, "c"), T(s2, H, 5, "d")]
    labels = LabelBook({}, {}, {H: Label("Bot", "service", "bot", "src")})
    acc = lambda a: {x: {"exists": True, "owner": SYS, "executable": False} for x in a}
    g = GraphBuilder(Params(direction="out"), labels, {s1: {"label": "A"}, s2: {"label": "B"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.run()
    assert set(g.shared_nodes()) == {X}


def test_split_rule_excludes_service_and_hub_and_ignores_service_recipients():
    dev = addr(0)
    hub = addr(9)
    svcs = [addr(60 + i) for i in range(4)]
    # dev gửi cho 4 ví dịch vụ + 1 ví thường trong 2 phút -> không đủ 5 ví nhận hợp lệ
    trs = [T(dev, a, 1, f"s{i}", 1700000000 + i * 20) for i, a in enumerate(svcs)] + [T(dev, addr(70), 1, "w", 1700000100)]
    # hub (> 40 đối tác, > 200 tx/ngày) chia cho 45 ví -> hub không bị cờ chia tiền
    trs += [T(dev, hub, 50, "h")] + [T(hub, addr(400 + i), 1, f"h{i}", 1700000000 + i) for i in range(45)]
    labels = LabelBook({}, {}, {a: Label("Bot", "service", "bot", "src") for a in svcs})
    acc = lambda a: {x: {"exists": True, "owner": SYS, "executable": False} for x in a}
    g = GraphBuilder(Params(direction="out", top_n=50), labels, {dev: {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc,
                     activity_fn=lambda a: {"tx_per_day": 300 if a == hub else 1}, log=lambda *x: None)
    g.run()
    assert g.nodes[dev].splits == []
    assert g.nodes[hub].stop_reason == "hub" and g.nodes[hub].splits == []
    rules = load_rules(None)
    hits = seed_rule_hits(g, dev, lambda a: [t for t in trs if a in (t.src, t.dst)], None, rules, now=1700000200)
    assert not [h for h in hits if h["rule"] == "split"]
