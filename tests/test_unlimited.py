"""Chế độ không giới hạn tầng: đi tới khi gặp sàn / hết đường, có chặn an toàn."""
from tracer.engine import GraphBuilder, Params
from tracer.labels import Label, LabelBook
from tracer.parser import Transfer

CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
SYS = "11111111111111111111111111111111"


def addr(i):
    return ("W%02d" % i) + "x" * 41


def T(src, dst, amt, sig):
    return Transfer(sig, "0", src, dst, amt, "SOL", 1700000000)


def chain_graph(n_hops):
    """CEX -> W(n) -> ... -> W1 -> W0 (dev). Nguồn vốn nằm sâu n tầng."""
    trs = [T(addr(i + 1), addr(i), 5, f"s{i}") for i in range(n_hops)]
    trs.append(T(CEX, addr(n_hops), 5, "scex"))
    return trs


def mk(trs, **kw):
    labels = LabelBook({CEX: Label("Binance 2", "cex", "Binance")}, {})
    seeds = {addr(0): {"label": "Dev", "depth": 0}}
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    g = GraphBuilder(Params(**kw), labels, seeds,
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                     accounts_fn=acc,
                     log=lambda *x: None)
    return g


def test_unlimited_reaches_cex_deep():
    g = mk(chain_graph(8), max_depth=0, direction="in")
    g.run()
    assert CEX in g.nodes and g.nodes[CEX].depth == 9
    assert g.nodes[CEX].stop_reason == "cex"
    st = g.depth_stats()
    assert st["max_depth_reached"] == 9 and st["stop_reasons"] == {"cex": 1}
    # các ví trung gian đã mở rộng tiếp -> không có lý do dừng
    assert all(g.nodes[addr(i)].stop_reason == "" for i in range(1, 9))


def test_limited_depth_marks_max_depth():
    g = mk(chain_graph(8), max_depth=3, direction="in")
    g.run()
    assert CEX not in g.nodes
    assert g.nodes[addr(3)].stop_reason == "max_depth"


def test_dead_end_marked_no_further():
    trs = [T(addr(1), addr(0), 5, "a"), T(addr(2), addr(1), 5, "b")]
    g = mk(trs, max_depth=0, direction="in")
    g.run()
    assert g.nodes[addr(2)].stop_reason == "no_further"


def test_node_cap_stops_expansion():
    g = mk(chain_graph(50), max_depth=0, direction="in", max_nodes=10)
    g.run()
    assert len(g.nodes) <= 10
    assert CEX not in g.nodes
    assert "node_cap" in g.depth_stats()["stop_reasons"]


def _hub_graph(rate):
    """hub có 50 đối tác; mật độ giao dịch = rate/ngày."""
    hub = addr(1)
    trs = [T(hub, addr(0), 5, "x")] + [T(addr(10 + i), hub, 1, f"h{i}") for i in range(50)]
    labels = LabelBook({CEX: Label("Binance 2", "cex", "Binance")}, {})
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    act = lambda a: {"capped": True, "tx_per_day": rate} if a == hub else {"tx_per_day": 1}
    g = GraphBuilder(Params(max_depth=0, direction="in", hub_counterparties=40, hub_tx_per_day=200,
                            distributor_links=10**6),
                     labels, {addr(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                     accounts_fn=acc, activity_fn=act, log=lambda *x: None)
    g.run()
    return g, hub


def test_hub_needs_both_conditions():
    g, hub = _hub_graph(5000)  # 50 đối tác VÀ 5000 tx/ngày -> hub
    assert g.nodes[hub].stop_reason == "hub" and "HUB" in g.nodes[hub].label
    assert addr(10) not in g.nodes, "không mở rộng từ hub"


def test_many_counterparties_but_slow_is_not_hub():
    g, hub = _hub_graph(10)  # nhiều đối tác nhưng ít giao dịch -> KHÔNG phải hub
    assert g.nodes[hub].stop_reason != "hub"
    assert addr(10) in g.nodes


def test_busy_but_few_counterparties_is_not_hub():
    trs = chain_graph(3)
    labels = LabelBook({CEX: Label("Binance 2", "cex", "Binance")}, {})
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}
    act = lambda a: {"capped": True, "tx_per_day": 5000} if a == addr(2) else {}
    g = GraphBuilder(Params(max_depth=0, direction="in"), labels, {addr(0): {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)],
                     accounts_fn=acc, activity_fn=act, log=lambda *x: None)
    g.run()
    assert g.nodes[addr(2)].stop_reason != "hub"
    assert CEX in g.nodes


def test_cycle_does_not_loop_forever():
    trs = [T(addr(1), addr(0), 5, "a"), T(addr(2), addr(1), 5, "b"), T(addr(0), addr(2), 5, "c"),
           T(addr(1), addr(2), 5, "d")]
    g = mk(trs, max_depth=0, direction="both")
    g.run()
    assert set(g.nodes) == {addr(0), addr(1), addr(2)}


def test_time_budget(monkeypatch):
    import tracer.engine as eng
    g = mk(chain_graph(20), max_depth=0, direction="in", time_budget=1)
    clock = iter([0, 0] + [10 ** 9] * 1000)
    g.deadline = 5
    monkeypatch.setattr(eng.time, "time", lambda: next(clock))
    g.run()
    assert "time_budget" in g.depth_stats()["stop_reasons"]
