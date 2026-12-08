"""v5: run.bat (menu / truyền tham số), ô ẩn/hiện ví sàn, --resume qua giới hạn thời gian."""
import shutil
import time
from pathlib import Path

import pytest

from bat_sim import run_bat
from tracer.cache import Cache
from tracer.engine import GraphBuilder, Params
from tracer.labels import LabelBook
from tracer.parser import Transfer

ROOT = Path(__file__).resolve().parents[1]
BAT = (ROOT / "run.bat").read_bytes()
SYS = "11111111111111111111111111111111"


def addr(i):
    return ("R%03d" % i).replace("0", "z") + "x" * 40


# ---------------- run.bat ----------------
def test_run_bat_is_crlf_ascii_and_labels_exist():
    t = BAT.decode("ascii")
    assert "\r\n" in t and "\n" not in t.replace("\r\n", ""), "CRLF"
    import re
    labels = {ln[1:].strip().lower() for ln in t.split("\r\n") if ln.startswith(":")}
    for g in re.findall(r"goto (\S+)", t, re.I):
        assert g.lstrip(":").lower() in labels | {"eof"}, g
    assert t.count("(") == t.count(")"), "ngoặc cân bằng"


def test_run_bat_menu_option_1():
    out, cmds = run_bat(BAT.decode(), [], ["1"])
    assert any("1. Chay tat ca" in o for o in out) and any("2. Chi kiem tra canh bao" in o for o in out)
    assert cmds == [".venv\\Scripts\\python trace.py --resume --total-budget 75 --alerts --menu-choice 1 --open"]


def test_run_bat_menu_option_2_and_invalid_then_retry():
    out, cmds = run_bat(BAT.decode(), [], ["9", "2"])
    assert any("khong hop le" in o for o in out)
    assert cmds == [".venv\\Scripts\\python trace.py --merge-only --alerts --menu-choice 2 --open"]


def test_run_bat_menu_exit():
    out, cmds = run_bat(BAT.decode(), [], ["0"])
    assert cmds == []


def test_run_bat_args_skip_menu_passthrough():
    out, cmds = run_bat(BAT.decode(), ["--wallet", "ADDR"], [])
    assert cmds == [".venv\\Scripts\\python trace.py --resume --wallet ADDR --open"]
    assert not any("Chon 1" in o for o in out), "có tham số -> không hiện menu"


def test_trace_py_accepts_menu_flags():
    import trace as _t  # noqa
    import importlib.util
    spec = importlib.util.spec_from_file_location("tracecli", ROOT / "trace.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    a = m.parse_args(["--resume", "--alerts", "--menu-choice", "1", "--open"])
    assert a.resume and a.alerts and a.menu_choice == "1" and a.time_budget == 60
    a = m.parse_args(["--merge-only", "--alerts", "--menu-choice", "2"])
    assert a.merge_only and a.alerts


# ---------------- --resume qua giới hạn thời gian ----------------
CHAIN = [Transfer(f"c{i}", "0", addr(i), addr(i + 1), 5, "SOL", 1700000000) for i in range(20)]


def _gb(ensure, acc, acc_cached=None, budget=0.0):
    return GraphBuilder(Params(direction="out", time_budget=budget, max_queue_depth=0), LabelBook({}, {}), {addr(0): {"label": "Dev"}},
                        transfers_fn=lambda a: [t for t in CHAIN if a in (t.src, t.dst)], ensure_fn=ensure,
                        accounts_fn=acc, accounts_cached_fn=acc_cached, log=lambda *x: None)


def test_resume_timeout_then_continue_exactly_no_network_fresh_budget(tmp_path):
    cache = Cache(tmp_path / "c.db")
    net_calls = []
    store = {}

    def ensure_slow(a, s, p="both"):
        net_calls.append(("ensure", a))
        time.sleep(0.1)

    def acc_net(addrs):  # như Fetcher.accounts: đọc bộ nhớ trước, chỉ gọi mạng cho ví chưa có
        miss = tuple(x for x in addrs if x not in store)
        if miss:
            net_calls.append(("acc", miss))
        r = {x: {"exists": True, "owner": SYS, "executable": False} for x in addrs}
        store.update(r)
        return r
    acc_cached = lambda addrs: {x: store[x] for x in addrs if x in store}
    g1 = _gb(ensure_slow, acc_net, acc_cached, budget=0.45)
    g1.trace_seed(addr(0))
    st1 = g1.seed_status[addr(0)]
    assert st1["limit"] == "time_budget" and not st1["state"]["complete"]
    cache.save_bfs_state(addr(0), st1["state"])
    done1 = st1["state"]["expanded"]
    q1 = [x[0] for x in st1["state"]["queue"]]
    assert q1 and q1[0] not in done1

    # lần 2: cùng ngân sách nhỏ (0.45s) – dựng lại chậm (giả lập) nhưng không bị trừ vào ngân sách
    net_calls.clear()
    state = cache.get_bfs_state(addr(0))
    g2 = _gb(ensure_slow, acc_net, acc_cached, budget=0.45)
    t0 = time.time()  # noqa: F841
    g2.trace_seed(addr(0), resume=state)
    st2 = g2.seed_status[addr(0)]
    ensured = [a for k, a in net_calls if k == "ensure"]
    assert not (set(ensured) & (set(done1) - {addr(0)})), "không mở rộng lại ví đã xong"
    assert ensured[1] == q1[0], "đi tiếp đúng ví đầu hàng đợi (sau ví dev)"
    known_before = set(done1)
    assert not [x for k, x in net_calls if k == "acc" and set(x) <= known_before], "dựng lại không gọi mạng"
    assert len(st2["state"]["expanded"]) > len(done1), "có tiến triển"
    # lần 3, 4...: lặp tới khi hết hàng đợi
    for _ in range(10):
        if st2["state"]["complete"]:
            break
        cache.save_bfs_state(addr(0), st2["state"])
        g2 = _gb(ensure_slow, acc_net, acc_cached, budget=0.45)
        g2.trace_seed(addr(0), resume=cache.get_bfs_state(addr(0)))
        st2 = g2.seed_status[addr(0)]
    assert st2["complete"] and st2["state"]["complete"] and st2["queued"] == 0
    assert addr(20) in g2.nodes
    cache.clear_bfs_state(addr(0))
    assert cache.get_bfs_state(addr(0)) is None, "hết hàng đợi -> xoá trạng thái dở"
    cache.close()


def test_html_shows_fully_scanned_when_complete():
    t = (ROOT / "tracer" / "template.html").read_text(encoding="utf-8")
    assert "ĐÃ QUÉT HẾT" in t and "CHƯA QUÉT HẾT" in t


# ---------------- ô "Ví sàn (CEX)" ----------------
def _page_check(html_path):
    pw = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or "/usr/bin/google-chrome"
    if not Path(chrome).exists():
        pytest.skip("không có chrome")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox", "--disable-gpu"])
        pg = b.new_page()
        pg.goto(html_path.as_uri())
        pg.wait_for_timeout(500)
        cex = pg.evaluate("[...CEX_IDS]")
        vis = lambda: pg.evaluate("[...CEX_IDS].map(id => !nodes.get(id).hidden)")
        assert cex and all(vis())
        pg.uncheck("#chkCex")
        assert not any(vis())
        assert pg.evaluate("localStorage.getItem('devtracer_show_cex_v1')") == "0"
        non_cex_hidden = pg.evaluate("DATA.nodes.filter(n => n.type !== 'cex' && nodes.get(n.id).hidden).length")
        cex_edges_vis = pg.evaluate("DATA.edges.filter(e => (CEX_IDS.has(e.from)||CEX_IDS.has(e.to)) && !edges.get(e.id).hidden).length")
        pg.reload()
        pg.wait_for_timeout(500)
        assert not pg.is_checked("#chkCex") and not any(vis()), "nhớ lựa chọn khi mở lại"
        pg.check("#chkCex")
        assert all(vis())
        b.close()
    return non_cex_hidden, cex_edges_vis


def _payload(mode):
    from tracer.output import COLORS
    S, X, C = addr(0), addr(1), "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"
    def node(a, t):
        return {"id": a, "label": a[:4], "type": t, "seeds": [S], "shared": False, "paths": [[S]], "splits": [],
                "stop_reason": "", "exchange": "", "depth": 1, "vol_in": 1, "vol_out": 1, "note": "",
                "vis": {"id": a, "label": a[:4], "color": {"background": "#fff", "border": "#000"}}}
    edges = [{"id": "e0", "from": X, "to": C, "seeds": [S], "txs": [], "sol_eq": 1,
              "vis": {"id": "e0", "from": X, "to": C}},
             {"id": "e1", "from": S, "to": X, "seeds": [S], "txs": [], "sol_eq": 1, "vis": {"id": "e1", "from": S, "to": X}}]
    info = {"address": S, "label": "Dev", "fully_scanned": True} if mode == "seed" else {}
    return {"meta": {"mode": mode, "n_nodes": 3, "n_edges": 2, "n_cex": 1, "n_shared": 0, "generated": "x", "params": {},
                     "errors": [], "depth_stats": {"nodes_per_depth": {}, "max_depth_reached": 1, "stop_reasons": {}},
                     "stop_texts": {}, "level_names": {}, "seed_info": info},
            "colors": COLORS, "seeds": [{"address": S, "label": "Dev", "html": "x/y.html", "info": {}}],
            "nodes": [node(S, "seed"), node(X, "wallet"), node(C, "cex")], "edges": edges, "cex_hits": {S: []},
            "shared": [], "seed_links": [], "flags": {}, "alerts": [], "alerts_new_run": None}


@pytest.mark.parametrize("mode", ["seed", "merge"])
def test_cex_checkbox_toggles_cex_only(tmp_path, mode):
    from tracer.output import write_html
    h = tmp_path / f"{mode}.html"
    write_html(_payload(mode), h, ROOT / "tracer" / "template.html")
    non_cex_hidden, cex_edges_vis = _page_check(h)
    assert non_cex_hidden == 0 and cex_edges_vis == 0
