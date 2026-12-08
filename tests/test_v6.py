"""v6: cảnh báo hiện trên bong bóng (huy hiệu, MẠNH nhấp nháy, bảng bên), lựa chọn 2 vẽ lại bản đồ từ bộ nhớ."""
import json
import shutil
from pathlib import Path

import pytest

from tracer.alerts import STRONG_COLOR, apply_alert_borders
from tracer.finalize import finalize
from tracer.flags import load_rules
from tracer.output import COLORS, write_html

ROOT = Path(__file__).resolve().parents[1]
S, X, Y, C = "S" + "x" * 43, "X" + "x" * 43, "Y" + "x" * 43, "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
MINT = "M" + "x" * 39 + "pump"


def alert(w, strong=False, sig="sig1", sol=1.5, ts=1800000000):
    return {"time": "2026-10-10 21:00:00", "ts": ts, "level": "red", "signal": "early_buy",
            "signal_name": "Mua sớm (≤ 10 phút sau khi tạo token)", "wallet": w, "mint": MINT, "sol": sol,
            "origin": "Dev", "path": f"{S} → {w}", "sig": sig, "strong": strong, "note": "mua sau 1 phút",
            "solscan": f"https://solscan.io/tx/{sig}", "run_id": "r1"}


def payload(mode="seed"):
    def node(a, t, lab):
        return {"id": a, "label": lab, "type": t, "seeds": [S], "shared": False, "paths": [[S, a]], "splits": [],
                "stop_reason": "", "stop_text": "", "exchange": "", "depth": 1, "vol_in": 1, "vol_out": 1, "note": "",
                "depth_by_seed": {S: 1}, "role_by_seed": {}, "truncated": False, "source": "",
                "vis": {"id": a, "label": lab, "size": 20, "borderWidth": 1.5, "title": lab,
                        "color": {"background": "#4dabf7", "border": "#000"}}}
    info = {"address": S, "label": "Dev", "fully_scanned": True, "html": "20261010_2100.html", "dir": "dev_Sxxx"}
    return {"meta": {"mode": mode, "n_nodes": 4, "n_edges": 1, "n_cex": 1, "n_shared": 0, "generated": "x", "params": {},
                     "errors": [], "depth_stats": {"nodes_per_depth": {}, "max_depth_reached": 1, "stop_reasons": {}},
                     "stop_texts": {}, "level_names": {"red": "Đỏ", "orange": "Cam", "yellow": "Vàng"}, "seed_info": info},
            "colors": COLORS, "seeds": [{"address": S, "label": "Dev", "html": "x/y.html", "info": {}}],
            "nodes": [node(S, "seed", "Dev"), node(X, "wallet", "X…x"), node(Y, "wallet", "Y…y"), node(C, "cex", "Binance")],
            "edges": [{"id": "e0", "from": S, "to": X, "seeds": [S], "txs": [], "sol_eq": 1, "sol": 1, "usd": 0, "count": 1,
                       "first_time": None, "last_time": None, "vis": {"id": "e0", "from": S, "to": X}}],
            "cex_hits": {S: []}, "shared": [], "seed_links": [], "flags": {}, "rule_hits": []}


# ---------------- dữ liệu huy hiệu ----------------
def test_badge_count_and_idempotent():
    p = payload()
    al = [alert(X, sig="a"), alert(X, sig="b"), alert(Y, sig="c")]
    apply_alert_borders(p, al)
    apply_alert_borders(p, al)  # chạy lại nhiều lần không nhân đôi huy hiệu
    n = {x["id"]: x for x in p["nodes"]}
    assert n[X]["vis"]["label"] == "X…x 🔔2" and n[X]["alert_count"] == 2
    assert n[Y]["vis"]["label"] == "Y…y 🔔1"
    assert n[S]["vis"]["label"] == "Dev" and n[S]["alert_count"] == 0 and n[S]["alerts"] == []
    assert [a["sig"] for a in n[X]["alerts"]] == ["a", "b"]


def test_strong_pulse_flag_and_restore_when_expired():
    p = payload()
    apply_alert_borders(p, [alert(X, strong=True), alert(Y)])
    n = {x["id"]: x for x in p["nodes"]}
    assert n[X]["alert_strong"] and n[X]["vis"]["color"]["background"] == STRONG_COLOR
    assert not n[Y]["alert_strong"] and n[Y]["vis"]["color"]["background"] == "#4dabf7"
    apply_alert_borders(p, [])  # cảnh báo hết hạn -> về màu gốc, bỏ huy hiệu
    n = {x["id"]: x for x in p["nodes"]}
    assert n[X]["vis"]["color"]["background"] == "#4dabf7" and n[X]["vis"]["label"] == "X…x" and not n[X]["alert_strong"]


# ---------------- trình duyệt: bảng bên + nhấp nháy ----------------
def _browser():
    pw = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or "/usr/bin/google-chrome"
    if not Path(chrome).exists():
        pytest.skip("không có chrome")
    return pw, chrome


@pytest.mark.parametrize("mode", ["seed", "merge"])
def test_side_panel_alert_list_and_blink_toggle(tmp_path, mode):
    pw, chrome = _browser()
    p = payload(mode)
    apply_alert_borders(p, [alert(X, strong=True, sig="TXSIG"), alert(X, sig="TX2", sol=0.2)])
    p["alerts"] = [alert(X, strong=True, sig="TXSIG")]
    p["alerts_new_run"] = "r1"
    h = tmp_path / "m.html"
    write_html(p, h, ROOT / "tracer" / "template.html")
    with pw.sync_playwright() as w:
        b = w.chromium.launch(executable_path=chrome, args=["--no-sandbox", "--disable-gpu"])
        pg = b.new_page()
        pg.goto(h.as_uri())
        pg.wait_for_timeout(300)
        assert pg.evaluate("nodes.get(%r).label" % X).endswith("🔔2")
        st = pg.evaluate("blinkState()")
        assert st == {"on": True, "timer": True, "n": 1}
        sizes = set()
        for _ in range(4):
            sizes.add(round(pg.evaluate("nodes.get(%r).size" % X), 2))
            pg.wait_for_timeout(950)
        assert len(sizes) == 2, "kích thước đổi qua lại = nhấp nháy"
        pg.evaluate("showNode(%r)" % X)
        html = pg.inner_html("#alertList")
        assert "2 cảnh báo" in html and "MẠNH" in html and "UTC+7" in html
        assert f"https://solscan.io/token/{MINT}" in html and f"https://gmgn.ai/sol/token/{MINT}" in html
        assert "https://solscan.io/tx/TXSIG" in html and "1,5" in html
        pg.uncheck("#chkBlink")
        assert pg.evaluate("blinkState()")["timer"] is False
        assert pg.evaluate("localStorage.getItem('devtracer_blink_v1')") == "0"
        pg.reload()
        pg.wait_for_timeout(300)
        assert pg.evaluate("blinkState()") == {"on": False, "timer": False, "n": 1}, "nhớ lựa chọn"
        b.close()


# ---------------- lựa chọn 2: vẽ lại từ bộ nhớ ----------------
def test_option2_rerenders_latest_maps_in_place(tmp_path):
    out = tmp_path / "output"
    sd = out / "dev_Sxxx"
    sd.mkdir(parents=True)
    p = payload()
    (sd / "data.json").write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    (sd / "20261010_1000.html").write_text("cũ", encoding="utf-8")
    (sd / "20261010_2100.html").write_text("trước khi có cảnh báo", encoding="utf-8")
    finalize(out, ROOT / "tracer" / "template.html", load_rules(None), tmp_path / "flags.csv", tmp_path / "watch.txt",
             [alert(X, strong=True)], [], "r1")
    assert sorted(x.name for x in sd.glob("*.html")) == ["20261010_1000.html", "20261010_2100.html"], \
        "giữ lịch sử, không tạo/xoá file"
    assert (sd / "20261010_1000.html").read_text(encoding="utf-8") == "cũ"
    latest = (sd / "20261010_2100.html").read_text(encoding="utf-8")
    assert "🔔1" in latest and '"alert_strong": true' in latest
    tong = (out / "tong_hop.html").read_text(encoding="utf-8")
    assert "Mua sớm" in tong
    d = json.loads((sd / "data.json").read_text(encoding="utf-8"))
    assert next(n for n in d["nodes"] if n["id"] == X)["alert_count"] == 1
    assert len(d["nodes"]) == 4, "không mở rộng bản đồ"


def test_option2_cli_path_has_no_map_expansion():
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    i = src.index("if a.merge_only:")
    block = src[i:i + 400]
    assert "run_alerts()" in block and "do_finalize()" in block and "trace_seed" not in block
