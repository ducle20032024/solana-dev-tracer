"""v16: trang chủ output/index.html."""
import json
import re
from pathlib import Path

from tracer.hub import build_manifest, write_index

A1 = "FakemuCHZqGQQmPtD93QD4F4SCsZt3JmwQhYYFP3fWHg"
A2 = "FakeDqh1WTcg1qJxr48Fpa6eFHkKoyCco7BYgo8QXKPt"
MINT = "Fake8A8jYPedUazdQDeNJinLZXopy2ojV48XN5y5kFeX"


def _setup(tmp_path):
    out = tmp_path / "output"
    d = out / "dev-token-example-a_Fake"
    d.mkdir(parents=True)
    for n in ("20261010_1008.html", "20261012_0650.html", "bando.html"):
        (d / n).write_text("x", encoding="utf-8")
    (d / "data.json").write_text(json.dumps({"meta": {"seed_info": {"address": A1, "label": "Dev Token EXAMPLE_A", "n_wallets": 9}}}), encoding="utf-8")
    old = out / "dev-cu_Ab12"  # thư mục cũ không còn trong dev_wallets.json
    old.mkdir()
    (old / "20261001_0900.html").write_text("x", encoding="utf-8")
    h = out / "holders" / "EXAMPLEC"
    h.mkdir(parents=True)
    for ts in ("20261011_101010", "20261012_171320"):
        (h / f"{ts}.html").write_text("x", encoding="utf-8")
        (h / f"{ts}_tom_tat.txt").write_text(f"QUÉT HOLDER TOKEN EXAMPLEC {MINT}\n", encoding="utf-8")
    (h / "vis-network.min.js").write_text("", encoding="utf-8")
    (out / "screens").mkdir()
    (out / "tong_hop.html").write_text("x", encoding="utf-8")
    wl = tmp_path / "dev_wallets.json"
    wl.write_text(json.dumps({A1: {"label": "Dev Token EXAMPLE_A"}, A2: {"label": "Dev Token EXAMPLE_B"}}), encoding="utf-8")
    return out, wl


def test_manifest_devs_runs_tokens(tmp_path):
    out, wl = _setup(tmp_path)
    m = build_manifest(out, wl)
    by = {d["dir"]: d for d in m["devs"]}
    sw = by["dev-token-example-a_Fake"]
    assert [r["file"] for r in sw["runs"]] == ["20261012_0650.html", "20261010_1008.html"]  # mới nhất trước, bỏ file không có giờ
    assert sw["runs"][0]["when"] == "12/10/2026 06:50" and sw["address"] == A1
    assert by["dev-token-example-b_Fake"]["runs"] == [] and by["dev-token-example-b_Fake"]["in_list"]  # có trong danh sách, chưa chạy
    assert by["dev-cu_Ab12"]["runs"] and not by["dev-cu_Ab12"]["in_list"]  # thư mục cũ vẫn hiện
    assert "holders" not in by and "screens" not in by
    assert m["tong_hop"] == "tong_hop.html"
    t = m["tokens"][0]
    assert t["symbol"] == "EXAMPLEC" and t["mint"] == MINT and t["base"] == "holders/EXAMPLEC/"
    assert t["runs"][0]["file"] == "20261012_171320.html" and t["runs"][0]["when"] == "12/10/2026 17:13:20"


def test_paths_relative_url_safe_for_windows(tmp_path):
    out, wl = _setup(tmp_path)
    (out / "dev có dấu & cách_Zz99").mkdir()
    (out / "dev có dấu & cách_Zz99" / "20261012_0650.html").write_text("x", encoding="utf-8")
    m = build_manifest(out, wl)
    for d in m["devs"]:
        assert "\\" not in d["base"] and not d["base"].startswith(("/", "file:")) and ":" not in d["base"]
        assert " " not in d["base"] and "&" not in d["base"]
    p = write_index(out, wl)
    html = p.read_text(encoding="utf-8")
    assert str(tmp_path) not in html  # không có đường dẫn tuyệt đối
    data = json.loads(re.search(r"const M = (\{.*?\});\n", html, re.S).group(1))
    assert data["tokens"][0]["mint"] == MINT


def test_index_embeds_manifest_and_sections(tmp_path):
    out, wl = _setup(tmp_path)
    html = write_index(out, wl).read_text(encoding="utf-8")
    for s in ("Bản đồ ví từng dev", "Bản đồ tổng hợp", "Quét holder", "<iframe", "runsel", 'lang="vi"'):
        assert s in html
    assert "fetch(" not in html and "http" not in html.split("<script>")[0]  # chạy offline, không tải gì từ mạng
    assert "</script" not in html.split("const M = ")[1].split(";\n")[0]


def test_index_handles_empty_output(tmp_path):
    m = build_manifest(tmp_path / "khong_co", None)
    assert m["devs"] == [] and m["tokens"] == [] and m["tong_hop"] == ""
    assert write_index(tmp_path / "moi", None).exists()


def test_trace_index_flag_and_run_scripts(tmp_path, monkeypatch):
    import trace as tr
    out, wl = _setup(tmp_path)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    assert tr.main(["--index", "--out", str(out), "--wallets", str(wl)]) == 0
    assert (out / "index.html").exists() and not (out / "run_log.csv").exists()
    root = Path(__file__).resolve().parents[1]
    b = (root / "run.bat").read_bytes()
    assert b'if "%CHON%"=="4" goto home' in b and b"trace.py --index" in b and b'start "" "output\\index.html"' in b
    assert b"\r\n" in b and b"\n" not in b.replace(b"\r\n", b"")
    s = (root / "run.sh").read_text(encoding="utf-8")
    assert "4) .venv/bin/python trace.py --index" in s


def test_holder_scan_refreshes_index(tmp_path, monkeypatch):
    import test_v11 as T
    import trace as tr
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tr, "DATA_DIR", data)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    monkeypatch.setattr(tr, "SolanaRpc", lambda *a, **k: T.FakeRpc())
    monkeypatch.setattr(tr, "load_rpc_chain", lambda **k: [])
    wl = tmp_path / "dev.json"
    wl.write_text(json.dumps({T.DEV: {"label": "EXAMPLEC"}}), encoding="utf-8")
    out = tmp_path / "out"
    assert tr.main(["--holders", T.MINT, "--menu-choice", "3", "--wallets", str(wl), "--out", str(out),
                    "--watch-list", str(tmp_path / "w.txt")]) == 0
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "holders/EXAMPLEC/" in html
