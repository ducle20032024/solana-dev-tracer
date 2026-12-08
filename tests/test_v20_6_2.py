"""v20.6.2: bản đồ không bao giờ co lại ở lượt ngắn / lượt 2 'thời gian dư' (ví dụ: bản đồ co lại còn ~1/3), công cụ khôi phục."""
import json
import subprocess
import sys
from pathlib import Path

from tracer.output import merge_prev_map

from test_v19 import A

ROOT = Path(__file__).resolve().parent.parent
S = "Fake" + "s" * 40


def _node(i, **k):
    return dict({"id": i, "label": "", "type": "wallet", "exchange": "", "depth": 1, "seeds": [S], "stop_reason": "",
                 "note": "", "role": "", "vol_in": 1.0, "vol_out": 0.0, "depth_by_seed": {S: 1}, "paths": [[S, i]]}, **k)


def _payload(nodes, edges=None, run_id=None):
    m = {"mode": "seed", "seed_info": {"address": S}}
    if run_id:
        m["run_id"] = run_id
    return {"meta": m, "seeds": [{"address": S, "label": "EXAMPLE_C"}], "nodes": nodes,
            "edges": edges if edges is not None else [{"id": f"e{k}", "from": S, "to": n["id"], "sol": 1.0, "sol_eq": 1.0,
                                                      "seeds": [S]} for k, n in enumerate(nodes) if n["id"] != S],
            "flags": {}, "shared": []}


def _seed():
    return _node(S, type="seed", depth=0, depth_by_seed={S: 0}, paths=[[S]])


def _example_c_v20_2():
    """Bản đồ EXAMPLE_C sau v20.2 (số liệu mẫu): 2000 ví, trong đó 1300 ví cũ đã 4 lần chạy không thấy lại."""
    nodes = [_seed()] + [_node(A(i, "o"), from_prev=True, prev_age=4) for i in range(1300)]
    nodes += [_node(A(i, "f")) for i in range(2000 - 1 - 1300)]
    return _payload(nodes, run_id="R0")


def _short_pass(n_fresh, run_id):
    return _payload([_seed()] + [_node(A(i, "f")) for i in range(n_fresh)])


def test_regression_map_shrink_short_second_pass_never_prunes():
    old = _example_c_v20_2()
    assert len(old["nodes"]) == 2000
    # lần chạy R1, lượt 1: chỉ dựng lại một phần nhỏ số ví, CHƯA quét hết hàng đợi -> không bỏ ví nào
    p1 = _short_pass(88, "R1")
    merge_prev_map(p1, json.loads(json.dumps(old)), max_age=5, run_id="R1", allow_expire=False)
    assert len(p1["nodes"]) == 2000 and p1["meta"]["prev_merge"]["expired"] == 0
    # lượt 2 'dùng thời gian dư ~1 phút' trong CÙNG lần chạy: v20.3–v20.6.1 tăng tuổi lần nữa -> bỏ phần lớn ví cũ (ví dụ: bản đồ co lại còn ~1/3)
    p2 = _short_pass(92, "R1")
    merge_prev_map(p2, json.loads(json.dumps(p1)), max_age=5, run_id="R1", allow_expire=True)
    assert len(p2["nodes"]) == 2000 and p2["meta"]["prev_merge"]["expired"] == 0
    olds = {A(i, "o") for i in range(1300)}
    ages = {n.get("prev_age") for n in p2["nodes"] if n["id"] in olds}
    assert ages == {5}  # tuổi đếm theo LẦN CHẠY: 4 -> 5 (v20.6.1: 6 -> bỏ)


def test_old_behaviour_reproduced_for_reference():
    """Hành vi cũ (tuổi tăng mỗi lần lưu, bỏ cả ở lượt ngắn) = gọi không có run_id / allow_expire: bỏ hết các ví cũ (ví dụ)."""
    old = _example_c_v20_2()
    p1 = _short_pass(88, None)
    merge_prev_map(p1, json.loads(json.dumps(old)), max_age=5)
    p2 = _short_pass(92, None)
    merge_prev_map(p2, json.loads(json.dumps(p1)), max_age=5)
    assert p2["meta"]["prev_merge"]["expired"] == 1300 and len(p2["nodes"]) == 2000 - 1300


def test_full_pass_of_new_run_still_expires_really_old_wallets():
    old = _payload([_seed(), _node(A(1, "x"), from_prev=True, prev_age=5), _node(A(2, "x"))], run_id="R0")
    new = _payload([_seed()])
    merge_prev_map(new, old, max_age=5, run_id="R1", allow_expire=True)
    ids = {n["id"] for n in new["nodes"]}
    assert A(1, "x") not in ids and A(2, "x") in ids and new["meta"]["prev_merge"]["expired"] == 1
    assert new["meta"]["run_id"] == "R1"


def test_union_even_when_new_map_is_bigger():
    # v20.2–v20.6.1: bản mới nhiều ví hơn -> ví chỉ có ở bản cũ mất lặng lẽ
    old = _payload([_seed(), _node(A(1, "x")), _node(A(2, "x"))], run_id="R0")
    new = _payload([_seed()] + [_node(A(i, "n")) for i in range(5)])
    k = merge_prev_map(new, old, max_age=5, run_id="R1", allow_expire=False)
    assert k == 2 and {A(1, "x"), A(2, "x")} <= {n["id"] for n in new["nodes"]}


def test_trace_only_expires_on_full_main_pass():
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert 'full_pass = pass_no == 1 and bool(st.get("complete", True)) and not st.get("resumed")' in src
    assert "run_id=RUN.get(\"run_id\"), allow_expire=full_pass" in src


def _write_map(folder, name, payload):
    d = folder / name
    d.mkdir(parents=True)
    (d / "data.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return d / "data.json"


def test_restore_maps_dry_run_then_apply(tmp_path):
    bak, cur = tmp_path / "bak", tmp_path / "cur"
    old = _example_c_v20_2()
    new_only = _node(A(9, "N"), vol_in=5.0)
    shrunk = _payload([_seed(), new_only] + [_node(A(i, "f"), note="mới") for i in range(10)], run_id="R1")
    _write_map(bak, "dev-token-example_c_Fake", old)
    cp = _write_map(cur, "dev-token-example_c_renamed", shrunk)  # ghép theo địa chỉ ví dev, không theo tên thư mục
    run = [sys.executable, str(ROOT / "tools" / "restore_maps.py"), "--backup", str(bak), "--current", str(cur)]
    out = subprocess.run(run, capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
    assert out.returncode == 0 and "+1989 ví khôi phục" in out.stdout and "chưa ghi" in out.stdout
    assert len(json.loads(cp.read_text(encoding="utf-8"))["nodes"]) == 12  # dry-run: không ghi
    out = subprocess.run(run + ["--apply"], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
    assert out.returncode == 0, out.stdout + out.stderr
    d = json.loads(cp.read_text(encoding="utf-8"))
    ids = {n["id"]: n for n in d["nodes"]}
    assert len(ids) == 2000 + 1  # hợp: 2000 ví cũ + 1 ví mới
    assert A(9, "N") in ids and ids[A(0, "f")]["note"] == "mới"  # ví mới giữ nguyên, ví chung giữ dữ liệu HIỆN TẠI
    assert ids[A(0, "o")]["from_prev"] and ids[A(0, "o")]["prev_age"] == 1 and ids[A(0, "o")]["restored"]
    assert d["meta"]["run_id"] == "R1"
    assert list(cp.parent.glob("data.json.truoc_khoi_phuc_*")) and list(cp.parent.glob("*_khoi_phuc.html"))
    out = subprocess.run(run + ["--apply"], capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
    assert "+0 ví khôi phục" in out.stdout  # chạy lại không đổi gì


def test_version_20_6_2():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 6)  # v20.7+: không kém hơn
