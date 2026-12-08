"""Cờ theo luật: gắn, hạ cấp, bỏ; ghim tay thắng luật; ignore; watch.txt tự động."""

from tracer.engine import GraphBuilder, Params
from tracer.flags import (DEFAULT_RULES, apply_flags, global_rule_hits, load_manual, load_rules, load_watch,
                          resolve, seed_rule_hits, update_watch)
from tracer.labels import Label, LabelBook
from tracer.output import build_payload
from tracer.parser import Transfer

SYS = "11111111111111111111111111111111"
CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
NOW = 1_800_000_000
DAY = 86400


def addr(i):
    return ("F%03d" % i).replace("0", "z") + "x" * 40


def T(src, dst, amt, sig, t=NOW - 100 * DAY):
    return Transfer(sig, "0", src, dst, amt, "SOL", t)


def run(trs, seed=None, **kw):
    seed = seed or addr(0)
    labels = LabelBook({CEX: Label("Binance", "cex", "Binance")}, {})
    acc = lambda a: {x: {"exists": True, "owner": SYS, "executable": False} for x in a}
    g = GraphBuilder(Params(direction="both", **kw), labels, {seed: {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc,
                     log=lambda *x: None)
    g.run()
    return g


def hits_for(trs, times=None, rules=None, **kw):
    rules = rules or load_rules(None)
    g = run(trs, **kw)
    tf = lambda a: [t for t in trs if a in (t.src, t.dst)]
    return g, seed_rule_hits(g, addr(0), tf, lambda a: (times or {}).get(a, []), rules, now=NOW), rules


def rulemap(hits):
    return {(h["address"], h["rule"]): h["level"] for h in hits}


def test_red_rules():
    dev = addr(0)
    trs = [T(addr(1), dev, 1, "in")] + [T(dev, addr(2), 12, "big", NOW - 2 * DAY)]  # ra 12 > 5x vào 1; 12 SOL trong 7 ngày
    _, hits, _ = hits_for(trs, times={dev: [NOW - 100 * DAY, NOW - 2 * DAY]})
    m = rulemap(hits)
    assert m[(dev, "dev_out_gt_in")] == "red"
    assert m[(addr(2), "recent_big_from_dev")] == "red"
    assert m[(dev, "reactivated")] == "red"


def test_recent_big_respects_window_and_amount():
    dev = addr(0)
    trs = [T(addr(1), dev, 100, "in"), T(dev, addr(2), 12, "old", NOW - 30 * DAY), T(dev, addr(3), 5, "small", NOW - DAY)]
    _, hits, _ = hits_for(trs)
    rules = {h["rule"] for h in hits}
    assert "recent_big_from_dev" not in rules and "dev_out_gt_in" not in rules


def test_orange_and_yellow_rules():
    dev = addr(0)
    trs = [T(dev, addr(10 + i), 0.5, f"s{i}", NOW - 50 * DAY + i * 30) for i in range(5)]  # chia tiền
    trs += [T(addr(10), CEX, 1, "dep")]  # nạp sàn ở tầng 1
    trs += [T(addr(1), dev, 10, "in")]
    _, hits, _ = hits_for(trs)
    m = rulemap(hits)
    assert m[(dev, "split")] == "orange" and m[(addr(10), "cex_deposit")] == "orange"


def test_cex_deposit_hop_limit():
    rules = load_rules(None)
    rules["cex_deposit"]["max_hops"] = 0
    # ví 2 chỉ nạp 50% vào sàn -> không phải "NẠP SÀN (nghi)" -> vẫn là ví thường ở tầng 1
    trs = [T(addr(1), addr(0), 10, "in"), T(addr(0), addr(2), 2, "o"), T(addr(2), CEX, 1, "dep")]
    _, hits, _ = hits_for(trs, rules=rules)
    assert not [h for h in hits if h["rule"] == "cex_deposit"]


def test_global_rules_shared_and_not_scanned():
    rules = load_rules(None)
    res = [{"meta": {"seed_info": {"address": addr(0), "fully_scanned": False, "why_incomplete": "x"}},
            "nodes": [{"id": addr(0), "type": "seed"}, {"id": addr(5), "type": "wallet"}, {"id": CEX, "type": "cex"}]},
           {"meta": {"seed_info": {"address": addr(1), "fully_scanned": True}},
            "nodes": [{"id": addr(1), "type": "seed"}, {"id": addr(5), "type": "wallet"}, {"id": CEX, "type": "cex"}]}]
    m = rulemap(global_rule_hits(res, rules))
    assert m == {(addr(5), "shared"): "orange", (addr(0), "not_fully_scanned"): "yellow"}


def test_resolve_highest_wins_downgrade_and_remove():
    rules = load_rules(None)
    a = addr(7)
    h_red = {"address": a, "level": "red", "rule": "recent_big_from_dev", "reason": "r"}
    h_or = {"address": a, "level": "orange", "rule": "shared", "reason": "s"}
    f1 = resolve([h_red, h_or], {}, rules)
    assert f1[a]["level"] == "red" and f1[a]["source"] == "luật" and set(f1[a]["rules"]) == {"recent_big_from_dev", "shared"}
    f2 = resolve([h_or], {}, rules)          # luật đỏ không còn khớp -> hạ xuống cam
    assert f2[a]["level"] == "orange" and f2[a]["rules"] == ["shared"]
    assert a not in resolve([], {}, rules)   # không còn luật nào -> bỏ cờ


def test_manual_pin_beats_rule_and_ignore(tmp_path):
    rules = load_rules(None)
    p = tmp_path / "flags.csv"
    p.write_text("address,level,reason,date\n# ghi chú\n"
                 f"{addr(7)},yellow,tôi xem rồi,2026-10-10\n{addr(8)},ignore,,2026-10-10\n{addr(9)},red,ghim,2026-10-10\n",
                 encoding="utf-8")
    man = load_manual(p)
    hits = [{"address": addr(7), "level": "red", "rule": "reactivated", "reason": "r"},
            {"address": addr(8), "level": "red", "rule": "dev_out_gt_in", "reason": "r"}]
    f = resolve(hits, man, rules)
    assert f[addr(7)]["level"] == "yellow" and f[addr(7)]["source"] == "ghim tay"
    assert addr(8) not in f, "ignore tắt mọi cờ"
    assert f[addr(9)]["level"] == "red" and f[addr(9)]["source"] == "ghim tay"


def test_rules_file_overrides(tmp_path):
    p = tmp_path / "r.json"
    p.write_text('{"dev_out_gt_in": {"ratio": 50}, "hub": {"enabled": false}}', encoding="utf-8")
    r = load_rules(p)
    assert r["dev_out_gt_in"]["ratio"] == 50 and r["dev_out_gt_in"]["level"] == "red"
    assert r["hub"]["enabled"] is False and r["split"] == DEFAULT_RULES["split"]


def test_watch_auto_block_keeps_manual(tmp_path):
    w = tmp_path / "watch.txt"
    w.write_text(f"# ghi chú\n{addr(1)}  # ví tôi tự thêm\n", encoding="utf-8")
    flags = {addr(2): {"level": "red", "reason": "x"}, addr(3): {"level": "orange", "reason": "y"}}
    update_watch(w, flags)
    assert load_watch(w) == {addr(1), addr(2)}
    update_watch(w, {})  # hết cờ đỏ -> khối tự động rỗng, dòng tay giữ nguyên
    assert load_watch(w) == {addr(1)}
    assert "ví tôi tự thêm" in w.read_text(encoding="utf-8")


def test_apply_flags_restores_border():
    g = run([T(addr(1), addr(0), 3, "in")])
    p = build_payload(g, {}, [], {}, "seed", {})
    n = next(x for x in p["nodes"] if x["id"] == addr(1))
    orig = n["vis"]["color"]["border"]
    apply_flags(p, {addr(1): {"level": "red", "source": "luật", "rule_names": ["X"], "reason": "r", "date": "d"}})
    assert n["vis"]["color"]["border"] == "#ff2d2d" and "luật: X" in n["vis"]["title"]
    apply_flags(p, {})
    assert n["vis"]["color"]["border"] == orig and n["flag"] is None
