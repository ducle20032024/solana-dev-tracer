"""Ẩn/hiện ví dev trong bản đồ: ẩn ví dev thì ẩn cả cây truy vết của nó, ví chung vẫn hiện."""
from tracer.config import ROOT
from tracer.output import build_payload, visible_subgraph, write_html
from test_engine import A, B, C, CEX, D, build


def payload():
    g, _ = build(max_depth=3)
    return build_payload(g, {}, [])


def test_hide_seed_hides_its_descendants_but_keeps_shared():
    p = payload()
    vn, ve = visible_subgraph(p, {D})          # ẩn Dev A, chỉ hiện Dev D
    assert A not in vn and C not in vn          # C chỉ truy vết từ A -> ẩn
    assert B in vn and CEX in vn and D in vn    # B và CEX nối với cả D -> vẫn hiện
    edges = {(e["from"], e["to"]) for e in p["edges"] if e["id"] in ve}
    assert (A, C) not in edges and (B, A) not in edges
    assert (B, D) in edges and (CEX, B) in edges


def test_show_all_and_hide_all():
    p = payload()
    allv, alle = visible_subgraph(p, {A, D})
    assert len(allv) == len(p["nodes"]) and len(alle) == len(p["edges"])
    assert visible_subgraph(p, set()) == (set(), set())


def test_edge_seeds_are_subset_of_endpoint_seeds():
    """Bất biến cần cho bộ lọc: cạnh thuộc ví dev nào thì cả hai đầu cũng thuộc ví dev đó."""
    p = payload()
    seeds = {n["id"]: set(n["seeds"]) for n in p["nodes"]}
    for e in p["edges"]:
        assert set(e["seeds"]) <= seeds[e["from"]] and set(e["seeds"]) <= seeds[e["to"]]


def test_template_has_toggle_panel(tmp_path):
    html = tmp_path / "m.html"
    write_html(payload(), html, ROOT / "tracer" / "template.html")
    t = html.read_text(encoding="utf-8")
    assert "Hiện tất cả" not in t and "Ẩn tất cả" not in t  # không dùng nút hàng loạt làm điều khiển chính
    assert t.count('<input type="checkbox" ${hiddenSeeds.has(s.address)') == 1  # mỗi ví dev 1 checkbox
    for needle in ['id="seedPanel"', 'id="seedSearch"', "localStorage",
                   "devtracer_hidden_seeds_v1", "computeVisibility", 'id="seedFilter"']:
        assert needle in t, needle
