
from tracer.engine import GraphBuilder, Params
from tracer.labels import Label, LabelBook
from tracer.parser import Transfer
from helpers import A, B, C, D, E, F

SEEDS = {A: {"label": "Dev A", "depth": 0}, D: {"label": "Dev D", "depth": 0}}
CEX = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
PDA = "FakeVfvtupKVRk33bpWp5NEZQmFxAfYJTBxkeEenLCtB"


def T(src, dst, amt, sig, asset="SOL"):
    return Transfer(sig, "0", src, dst, amt, asset, 1700000000)


# Đồ thị giả: CEX -> B -> A (dev);  B -> D (dev 2);  A -> C ;  CEX -> ... (không được mở rộng)
TRANSFERS = [
    T(CEX, B, 50, "s1"), T(B, A, 10, "s2"), T(B, D, 5, "s3"), T(A, C, 3, "s4"),
    T(CEX, E, 99, "s5"),            # E chỉ nối với CEX -> không được xuất hiện (CEX không mở rộng)
    T(A, F, 0.01, "s6"),            # dưới min_sol -> bỏ
    T(PDA, A, 7, "s7"),             # tài khoản program -> bỏ
]


def transfers_for(addr):
    return [t for t in TRANSFERS if addr in (t.src, t.dst)]


def accounts(addrs):
    return {a: ({"exists": True, "owner": "SomeProgram", "executable": False} if a == PDA
                else {"exists": True, "owner": "11111111111111111111111111111111", "executable": False})
            for a in addrs}


def build(**kw):
    labels = LabelBook({CEX: Label("Binance 2", "cex", "Binance", "test")}, {})
    ensured = []
    g = GraphBuilder(Params(**kw), labels, SEEDS, transfers_fn=transfers_for,
                     ensure_fn=lambda a, s, p='both': ensured.append(a), accounts_fn=accounts, log=lambda *x: None)
    g.run()
    return g, ensured


def test_cex_stop_rule_labels_and_does_not_expand():
    g, ensured = build(max_depth=4)
    assert g.nodes[CEX].type == "cex" and g.nodes[CEX].exchange == "Binance"
    assert (CEX, B) in g.edges
    assert CEX not in ensured, "không được tải dữ liệu / mở rộng từ ví sàn"
    assert E not in g.nodes, "ví chỉ nối với sàn không được xuất hiện"


def test_filters_dust_and_program_accounts():
    g, _ = build(max_depth=3)
    assert F not in g.nodes
    assert PDA not in g.nodes and PDA in g.skipped_non_wallet


def test_shared_funder_detected():
    g, _ = build(max_depth=3)
    assert B in g.shared_nodes()
    assert g.nodes[B].seeds == {A, D}
    assert tuple(sorted((A, D))) in g.seed_links()


def test_cex_hits_report_per_seed():
    g, _ = build(max_depth=3)
    hits = g.cex_hits()
    assert hits[A][0]["exchange"] == "Binance" and hits[A][0]["hop"] == 2
    assert hits[A][0]["path"] == [A, B, CEX]
    assert hits[A][0]["withdraw_sol"] == 50


def test_max_depth_limits_expansion():
    g, ensured = build(max_depth=1)
    assert B in g.nodes and CEX not in g.nodes
    assert ensured == [A, D]


def test_direction_out_only():
    g, _ = build(max_depth=3, direction="out")
    assert C in g.nodes and B not in g.nodes


def test_custom_label_overrides_and_ignore():
    labels = LabelBook({}, {B: Label("Ví OTC", "stop"), C: Label("bỏ", "ignore")})
    g = GraphBuilder(Params(max_depth=3), labels, SEEDS, transfers_fn=transfers_for,
                     accounts_fn=accounts, log=lambda *x: None)
    g.run()
    assert g.nodes[B].type == "stop" and CEX not in g.nodes  # dừng ở B
    assert C not in g.nodes


def test_volumes_and_payload(tmp_path):
    from tracer.output import build_payload, write_html, write_reports
    from tracer.config import ROOT
    g, _ = build(max_depth=3)
    v = g.volumes()
    assert v[B]["in"] == 50 and v[B]["out"] == 15
    payload = build_payload(g, {"max_depth": 3}, [])
    assert payload["meta"]["n_cex"] == 1
    html = tmp_path / "m.html"
    write_html(payload, html, ROOT / "tracer" / "template.html")
    text = html.read_text(encoding="utf-8")
    assert "vis-network" in text and "https://solscan.io/account/" in text and "gmgn.ai/sol/address" in text
    assert "__DATA__" not in text
    files = write_reports(payload, g, tmp_path)
    assert all(f.exists() for f in files)


def test_cli_max_depth_all_parses():
    import importlib.util
    from tracer.config import ROOT
    spec = importlib.util.spec_from_file_location("trace_cli", ROOT / "trace.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.parse_args([]).max_depth == "all"
    assert m.parse_args(["--max-depth", "5"]).max_depth == "5"
