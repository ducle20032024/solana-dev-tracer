"""v17: trang chủ – tổng quan, bảng cảnh báo, so sánh 2 lần chạy, tìm ví, 'xem thêm'."""
import csv
import json
import re

from tracer import hub as HB

A1 = "FakemuCHZqGQQmPtD93QD4F4SCsZt3JmwQhYYFP3fWHg"
W1 = "FakeUkHtJcMt9wtFunMSsyAC5ZveZxQQaF2oz8DUXjh9"
W2 = "Fakej3gSM4Qibf5SJu3W8N8mvfN9qjPjU4LMVapircG7"
W3 = "FakeKEdRZSUHrDA6HvWenovPw9hutQgSQortysVnRTrt"
MINT = "Fake8A8jYPedUazdQDeNJinLZXopy2ojV48XN5y5kFeX"
NOW = HB._ts("2026-10-13 08:00:00")


def _payload(nodes):
    return {"meta": {"seed_info": {"address": A1, "label": "Dev Token EXAMPLE_A", "n_wallets": len(nodes)}},
            "nodes": [{"id": i, "label": l, "depth": d, "type": "wallet", "flag": ({"level": f, "reason": "r"} if f else None),
                       "paths": [[A1, i]]} for i, l, d, f in nodes]}


def _w(p, rows, cols):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _setup(tmp_path, n_runs=3):
    out = tmp_path / "output"
    d = out / "dev-token-example-a_Fake"
    d.mkdir(parents=True)
    snaps = [[(A1, "Dev", 0, "red"), (W1, "", 1, "")], [(A1, "Dev", 0, "red"), (W1, "", 1, "orange"), (W2, "Binance", 2, "")]]
    for k in range(n_runs):
        pl = _payload(snaps[min(k, 1)])
        (d / f"2026101{k}_0900.html").write_text("<script>const DATA = " + json.dumps(pl) + ";\nconst X = 1;</script>", encoding="utf-8")
    (d / "data.json").write_text(json.dumps(_payload(snaps[1])), encoding="utf-8")
    h = out / "holders" / "EXAMPLEC"
    hc = ["hang", "vi", "nhan", "pct_tong_cung", "loai_tru", "trang_thai", "lien_ket"]
    _w(h / "20261011_101010.csv", [{"hang": 1, "vi": W1, "pct_tong_cung": 10, "trang_thai": "giữ"},
                                   {"hang": 2, "vi": W2, "pct_tong_cung": 5, "trang_thai": "gom"},
                                   {"hang": 3, "vi": "Pool1111111111111111111111111111111", "pct_tong_cung": 30, "loai_tru": "pool"}], hc)
    _w(h / "20261012_171320.csv", [{"hang": 1, "vi": W1, "pct_tong_cung": 12, "trang_thai": "gom"},
                                   {"hang": 2, "vi": W3, "pct_tong_cung": 4, "trang_thai": "gom", "lien_ket": "nối ví dev"}], hc)
    for ts, held, v in (("20261011_101010", "15,00", "NHÓM ĐANG XẢ"), ("20261012_171320", "16,00", "NHÓM ĐANG GOM · GOM DẦN")):
        (h / f"{ts}.html").write_text("x", encoding="utf-8")
        (h / f"{ts}_tom_tat.txt").write_text(f"QUÉT HOLDER TOKEN EXAMPLEC {MINT}\n\nTOP 7 HOLDER: 7 ví · giữ {held}% cung · MUA/BÁN ròng +1,00% cung (x) -> {v}\n",
                                             encoding="utf-8")
    rc = ["thoi_gian_utc7", "lua_chon", "so_canh_bao_moi", "thoi_luong_phut", "ghi_chu", "trang_thai", "so_request"]
    _w(out / "run_log.csv", [{"thoi_gian_utc7": "2026-10-12 06:00:00", "lua_chon": "1", "trang_thai": "ok", "thoi_luong_phut": "50"},
                             {"thoi_gian_utc7": "2026-10-12 07:00:00", "lua_chon": "1", "trang_thai": "bị dừng (Ctrl+C)",
                              "thoi_luong_phut": "3.5", "so_request": "120 (enhanced 1) · ≈330 credit"},
                             {"thoi_gian_utc7": "2026-10-12 08:00:00", "lua_chon": "2", "trang_thai": "lỗi: ValueError", "so_request": "40"},
                             {"thoi_gian_utc7": "2026-10-12 09:00:00", "lua_chon": "3", "trang_thai": "bỏ qua: CA không hợp lệ"}], rc)
    ac = ["thoi_gian_utc7", "muc", "tin_hieu", "vi", "token_mint", "sol", "vi_dev_goc", "duong_di", "solscan", "manh", "ghi_chu", "chu_ky"]
    _w(out / "alerts.csv", [{"thoi_gian_utc7": "2026-10-13 07:00:00", "muc": "Đỏ", "tin_hieu": "Tạo token mới", "vi": W1, "token_mint": MINT,
                             "vi_dev_goc": "Dev Token EXAMPLE_A (Fake…fWHg)", "manh": "có", "chu_ky": "sig1"},
                            {"thoi_gian_utc7": "2026-10-12 20:00:00", "muc": "Cam", "tin_hieu": "Ví mới nhận ≥ 1 SOL", "vi": W2, "sol": "2.5",
                             "vi_dev_goc": "Dev Token EXAMPLE_A (Fake…fWHg)"},
                            {"thoi_gian_utc7": "2026-10-01 07:00:00", "muc": "Vàng", "tin_hieu": "cũ", "vi": W2, "vi_dev_goc": "Dev X"},
                            {"thoi_gian_utc7": "2026-08-01 07:00:00", "muc": "Vàng", "tin_hieu": "rất cũ", "vi": W2}], ac)
    (out / "tong_hop.html").write_text("x", encoding="utf-8")
    wl = tmp_path / "dev_wallets.json"
    wl.write_text(json.dumps({A1: {"label": "Dev Token EXAMPLE_A"}}), encoding="utf-8")
    return out, wl


# ---------- 1. tổng quan
def test_overview_runs_alerts_tokens(tmp_path):
    out, wl = _setup(tmp_path)
    o = HB.build_overview(out, HB.build_manifest(out, wl), NOW)
    r = {x["opt"]: x for x in o["runs"]}
    assert r["1"]["status"] == "dừng" and r["1"]["dur"] == 3.5 and r["1"]["credits"] == 330  # lần MỚI NHẤT của lựa chọn 1
    assert r["2"]["status"] == "lỗi" and r["2"]["credits"] == 40 and r["3"]["status"] == "bỏ qua"
    a = o["alerts24"]
    assert a["n"] == 2 and a["by_level"] == {"Đỏ": 1, "Cam": 1} and a["by_dev"]["Dev Token EXAMPLE_A"] == {"Đỏ": 1, "Cam": 1}
    t = o["tokens"][0]
    assert t["kind"] == "gom" and t["held"] == 16.0 and t["prev_held"] == 15.0 and "XẢ" in t["prev_verdict"] and t["n_scans"] == 2


def test_overview_empty_output(tmp_path):
    o = HB.build_overview(tmp_path, {"tokens": [], "devs": []}, NOW)
    assert all(x["none"] for x in o["runs"]) and o["alerts24"]["n"] == 0 and o["tokens"] == []


# ---------- 2. cảnh báo
def test_alerts_window_cap_sorted(tmp_path, monkeypatch):
    out, _ = _setup(tmp_path)
    A = HB.build_alerts(out, NOW)
    assert [r[2] for r in A["rows"]] == ["Tạo token mới", "Ví mới nhận ≥ 1 SOL", "cũ"]  # bỏ dòng > 30 ngày, mới nhất trước
    assert A["rows"][0][6] == "Dev Token EXAMPLE_A" and A["rows"][0][7] == 1 and A["rows"][1][5] == 2.5 and A["all"] == 4
    monkeypatch.setattr(HB, "ALERT_MAX", 1)
    A = HB.build_alerts(out, NOW)
    assert len(A["rows"]) == 1 and A["capped"] and A["total"] == 3


# ---------- 3. so sánh
def test_diff_dev_and_tok_units():
    a = {W1: [1, "", "", "wallet"], W2: [2, "", "x", "wallet"]}
    b = {W1: [1, "orange", "", "wallet"], W3: [1, "red", "", "wallet"]}
    d = HB.diff_dev(a, b)
    assert d["new"]["rows"][0][0] == W3 and d["gone"]["rows"][0][0] == W2 and d["flags"]["rows"] == [[W1, "", "", "orange"]]
    ta = {W1: [1, 10.0, "giữ", "", 0], W2: [2, 5.0, "gom", "", 0], "P": [3, 30.0, "", "", 1]}
    tb = {W1: [1, 12.0, "gom", "", 0], W3: [2, 4.0, "gom", "", 0]}
    t = HB.diff_tok(ta, tb)
    assert t["up"]["rows"][0][0] == W1 and t["up"]["rows"][0][6] == 2.0 and t["out"]["rows"][0][0] == W2 and t["new"]["rows"][0][0] == W3
    assert t["verdict"]["rows"] == [[W1, "", 1, "giữ", "gom"]] and t["held_a"] == 15.0  # pool không tính


def test_diff_cap(monkeypatch):
    monkeypatch.setattr(HB, "DIFF_CAP", 5)
    d = HB.diff_dev({}, {f"w{i}": [1, "", "", "wallet"] for i in range(20)})
    assert d["new"]["n"] == 20 and len(d["new"]["rows"]) == 5


def test_pairs_scheme_12_runs():
    ps = HB._pairs([{}] * 12)
    assert (0, 9) in ps and (0, 10) not in ps and (10, 11) in ps and len(ps) == 45 + 2


def test_build_diffs_files_and_snapshot_cache(tmp_path, monkeypatch):
    out, wl = _setup(tmp_path)
    m = HB.build_manifest(out, wl)
    files = HB.build_diffs(out, m)
    assert files == {"dev0": "diff_dev0.js", "tok0": "diff_tok0.js"}
    idx = (out / "_hub" / "diff_dev0.js").read_text(encoding="utf-8")
    assert '"20261011_0900_20261012_0900"' in idx
    pair = (out / "_hub" / "diff" / "dev0" / "20261010_0900_20261011_0900.js").read_text(encoding="utf-8")
    assert pair.startswith("window.HUB=window.HUB||{};HUB.d_dev0_20261010_0900_20261011_0900=") and W2 in pair
    tok = (out / "_hub" / "diff" / "tok0" / "20261011_101010_20261012_171320.js").read_text(encoding="utf-8")
    assert W3 in tok
    calls = []
    monkeypatch.setattr(HB, "_payload_from_html", lambda p: calls.append(p) or None)
    HB.build_diffs(out, m)  # ảnh chụp đã nhớ -> không đọc lại HTML
    assert calls == []


# ---------- 4. tìm ví
def test_search_shards_windows_safe(tmp_path):
    out, wl = _setup(tmp_path)
    s = HB.build_search(out, HB.build_manifest(out, wl))
    assert HB.shard_of("a" + W2[1:]) == "61" and HB.shard_of("A" + W3[1:]) == "41"  # 'a' và 'A' khác file dù Windows không phân biệt hoa thường
    assert HB.shard_of(W2) == HB.shard_of(W3) == "46"  # địa chỉ mẫu đều bắt đầu bằng "Fake"
    names = [p.name.lower() for p in (out / "_hub" / "search").glob("*.js")]
    assert len(names) == len(set(names)) and set(s["shards"]) >= {"46"}
    txt = (out / "_hub" / "search" / "s_46.js").read_text(encoding="utf-8")
    data = json.loads(txt.split("=", 2)[2].rstrip(";\n"))
    x = data[W1]
    assert x["m"][0][0] == 0 and x["m"][0][1] == 1 and x["m"][0][4] == "orange" and x["a"][0][1] == "Đỏ" and x["h"][0][:3] == [0, 1, 12.0]
    (out / "_hub" / "search" / "s_7a.js").write_text("old", encoding="utf-8")
    HB.build_search(out, HB.build_manifest(out, wl))
    assert not (out / "_hub" / "search" / "s_7a.js").exists()  # mảnh cũ không còn ví -> xoá


# ---------- trang
def test_index_loads_split_js_and_sections(tmp_path):
    out, wl = _setup(tmp_path)
    html = HB.write_index(out, wl, NOW).read_text(encoding="utf-8")
    for s in ("Tổng quan", "Cảnh báo", "So sánh 2 lần chạy", "Dán địa chỉ ví", "xem thêm", "'_hub/'+src", "go('s0')"):
        assert s in html
    assert "fetch(" not in html and str(tmp_path) not in html
    m = json.loads(re.search(r"const M = (\{.*?\});\n", html, re.S).group(1))
    assert m["hub"]["hist"] == 10 and m["hub"]["errors"] == {} and m["hub"]["diffs"]["dev0"] == "diff_dev0.js"
    for f in ("overview.js", "alerts.js"):
        assert (out / "_hub" / f).read_text(encoding="utf-8").startswith("window.HUB=window.HUB||{};HUB.")
    assert "</script" not in (out / "_hub" / "alerts.js").read_text(encoding="utf-8").lower()
    assert all(d["dir"] != "_hub" for d in m["devs"])


def test_index_part_failure_does_not_break_page(tmp_path, monkeypatch):
    out, wl = _setup(tmp_path)
    monkeypatch.setattr(HB, "build_search", lambda *a: 1 / 0)
    html = HB.write_index(out, wl, NOW).read_text(encoding="utf-8")
    m = json.loads(re.search(r"const M = (\{.*?\});\n", html, re.S).group(1))
    assert "search" in m["hub"]["errors"] and m["hub"]["diffs"]


def test_option3_index_built_after_run_log(tmp_path, monkeypatch):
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
    ov = json.loads((out / "_hub" / "overview.js").read_text(encoding="utf-8").split("HUB.overview=", 1)[1].rstrip(";\n"))
    r3 = next(r for r in ov["runs"] if r["opt"] == "3")
    assert r3["status"] == "ok" and not r3.get("none")  # đã thấy dòng run_log đã chốt (không còn 'đang chạy')
    assert ov["tokens"] and ov["tokens"][0]["symbol"] == "EXAMPLEC"
