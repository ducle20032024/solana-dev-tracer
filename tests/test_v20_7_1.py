"""v20.7.1: restore không làm bẩn ví hiện tại (B1); ví dev tạo token không bị gộp vào 🏭; data_pruned.json giữ cạnh;
restore đọc được bản đồ nhúng trong HTML cũ."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import trace as tr
from tracer import alerts as al
from tracer.output import merge_prev_map, write_html

from test_v19 import A
from test_v20_3 import Z, _split_checker
from test_v20_6_2 import S, _node, _payload, _seed
from test_v20_7 import _map, _old_map

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import restore_maps as rm  # noqa: E402


def test_b1_restore_never_fills_state_fields():
    cur = _map(S, [_node(A(1, "k"))], "2026-10-17 15:00")  # ví vừa thấy lại lượt này (không from_prev)
    bak = _map(S, [_node(A(1, "k"), from_prev=True, prev_age=4, restored=True, pruned_at="x", vis={"title": "t"},
                         base_vis={}, flag={"level": "orange"}, passthru="chain", hop_raw=3, alert_count=2,
                         alerts=["a"], alert_strong=True, extra="giữ")], "2026-10-10 10:00")
    rm.restore_one(cur, bak)
    n = next(x for x in cur["nodes"] if x["id"] == A(1, "k"))
    for k in ("from_prev", "prev_age", "restored", "pruned_at", "vis", "base_vis", "flag", "passthru", "hop_raw",
              "alert_count", "alerts", "alert_strong"):
        assert k not in n, k
    assert n["extra"] == "giữ"  # trường dữ liệu thường vẫn được điền


def test_factory_does_not_swallow_watched_dev_token_create():
    conn = sqlite3.connect(":memory:")
    conn.executescript(al.SCHEMA)
    chk = _split_checker(conn, 12, A(31, "K"), creator=Z)  # ví tạo token chính là ví dev đang theo dõi
    conn.execute("INSERT INTO alert_out VALUES (?,?,?,?,?)", ("f1", A(31, "K"), Z, 5.0, chk.now))  # FakeBot cấp tiền cho Z
    chk.new.append(chk._row("token_create", Z, chk.now, "sigc", "M000" + "m" * 40))
    chk.group_signals()
    tc = [r for r in chk.new if r["signal"] == "token_create"]
    assert tc and not any(r.get("factory") for r in tc)  # 'Tạo token mới' của ví dev để riêng
    assert not chk.factories  # v20.8 (B1'): ví tạo là ví dev -> bỏ hẳn dòng 🏭 (trước: vẫn in dòng, chỉ để riêng token_create)
    assert not any(r.get("factory") for r in chk.new)
    assert not chk.suggested_devs  # đã là ví dev -> không gợi ý


def test_pruned_file_keeps_edges_and_restores_connected(tmp_path):
    P, old = _old_map(n_old=2, age=5)
    p = _payload([_seed(), _node(P)], run_id="R1")
    pn, pe = [], []
    merge_prev_map(p, json.loads(json.dumps(old)), 5, run_id="R1", allow_expire=True, reexpanded={S, P},
                   pruned_out=pn, pruned_edges_out=pe)
    assert len(pn) == 2 and {(e["from"], e["to"]) for e in pe} == {(P, A(0, "x")), (P, A(1, "x"))}
    d = tmp_path / "dev-token-example_c_Fake"
    d.mkdir()
    (d / "data.json").write_text(json.dumps(p), encoding="utf-8")
    tr._save_pruned(d / "data_pruned.json", pn, pe)
    tr._save_pruned(d / "data_pruned.json", pn[:1], pe[:1])
    j = json.loads((d / "data_pruned.json").read_text(encoding="utf-8"))
    assert len(j["nodes"]) == 2 and len(j["edges"]) == 2
    src = rm.collect_sources([str(d / "data_pruned.json")])
    cur = json.loads((d / "data.json").read_text(encoding="utf-8"))
    rm.restore_one(cur, src[S][0][1])
    assert {A(0, "x"), A(1, "x")} <= {n["id"] for n in cur["nodes"]}
    assert {(P, A(0, "x")), (P, A(1, "x"))} <= {(e["from"], e["to"]) for e in cur["edges"]}


def test_restore_reads_map_embedded_in_old_html(tmp_path):
    out = tmp_path / "output" / "dev-token-example_c_Fake"
    out.mkdir(parents=True)
    (out / "data.json").write_text(json.dumps(_map(S, [_node(A(1, "k"))], "2026-10-17 15:00")), encoding="utf-8")
    old = _map(S, [_node(A(2, "o"), note="</script> trong ghi chú")], "2026-10-10 10:00")
    html = tmp_path / "old" / "20261010_1000.html"
    write_html(old, html, ROOT / "tracer" / "template.html")
    assert rm._load(html)["nodes"][-1]["note"] == "</script> trong ghi chú"
    base = [sys.executable, str(ROOT / "tools" / "restore_maps.py"), "--current", str(tmp_path / "output"),
            "--source", str(html)]
    r = subprocess.run(base + ["--apply"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    assert A(2, "o") in {n["id"] for n in json.loads((out / "data.json").read_text(encoding="utf-8"))["nodes"]}


def test_version_20_7_1():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 7, 1)
