"""v20.9: P0 nén an toàn (.env.example mẫu, bản sao lạc, run.bat --pack-results, báo nhầm key README);
P1 N1 hoạt động lại ở lần kiểm tra đầu, N2 dòng tóm tắt MẠNH, N3 chia thời gian theo frontier mở lại, đo tốc độ PE/RPC;
P2 công cụ phát lại PE (chỉ đọc); P3 🏭 trên dòng bot, T1, T2, N5."""
import hashlib
import json
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import rpc as rp
from tracer import safety as sf
from tracer.output import merge_prev_map

from test_v19 import A
from test_v20_3 import Z

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import replay_pe as rpe  # noqa: E402

FAKE_UUID = "1234abcd-12ab-34cd-56ef-1234567890ab"  # chuỗi giả, KHÔNG phải key thật
TEMPLATE = (ROOT / ".env.example").read_text(encoding="utf-8")


def _out(tmp_path):
    out = tmp_path / "output"
    (out / "dev-token-example_c_Fake").mkdir(parents=True)
    (out / "alerts.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (out / "dev-token-example_c_Fake" / "data.json").write_text('{"nodes": []}', encoding="utf-8")
    (out / "dev-token-example_c_Fake" / "20261018_0829.html").write_text("<html>", encoding="utf-8")
    return out


def _names(z):
    return zipfile.ZipFile(z).namelist()


# ------------------------------------------------------------------ P0-1 .env.example
def test_p0_template_env_example_packs_ok_and_is_excluded(tmp_path):
    out = _out(tmp_path)
    (out / ".env.example").write_text(TEMPLATE, encoding="utf-8")
    msgs = []
    r = sf.pack_results(out, tmp_path / "kq.zip", log=msgs.append)
    assert r["ok"] and r["skipped_template"] == [".env.example"]
    names = _names(tmp_path / "kq.zip")
    assert not any(".env" in n for n in names) and "output/alerts.csv" in names
    man = zipfile.ZipFile(tmp_path / "kq.zip").read("MANIFEST.txt").decode("utf-8")
    assert "output/.env.example  – bỏ (mẫu .env)" in man
    g = []
    assert sf.env_guard(out, log=g.append) == [] and any("mẫu, không có key – nên xoá" in m for m in g)
    assert not any("[!!!]" in m for m in g) and not (out / sf.WARN_FILE).exists()


def test_p0_real_env_in_output_refused(tmp_path):
    out = _out(tmp_path)
    (out / ".env").write_text("HELIUS_API_KEY=" + FAKE_UUID, encoding="utf-8")
    msgs = []
    r = sf.pack_results(out, tmp_path / "kq.zip", log=msgs.append)
    assert not r["ok"] and r["refused"] == [".env"] and not (tmp_path / "kq.zip").exists()
    assert FAKE_UUID not in "".join(msgs)  # không bao giờ in nội dung
    for n in (".env.box", "prod.env", "dev-tracer-with-key.txt"):
        o2 = _out(tmp_path / n.replace(".", "_"))
        (o2 / n).write_text("x", encoding="utf-8")
        assert not sf.pack_results(o2, tmp_path / "z.zip", log=lambda *x: None)["ok"], n


def test_p0_env_example_with_key_like_string_refused(tmp_path):
    out = _out(tmp_path)
    (out / ".env.example").write_text("HELIUS_API_KEY=" + FAKE_UUID + "\n", encoding="utf-8")
    msgs = []
    r = sf.pack_results(out, tmp_path / "kq.zip", log=msgs.append)
    assert not r["ok"] and r["refused"] == [".env.example"] and FAKE_UUID not in "".join(msgs)
    g = []
    assert sf.env_guard(out, log=g.append) == [".env.example"] and any("[!!!]" in m for m in g)


def test_p0_env_inside_stray_copy_output_output_refused(tmp_path):
    out = _out(tmp_path)
    (out / "output").mkdir()
    (out / "output" / ".env").write_text("K=x", encoding="utf-8")
    r = sf.pack_results(out, tmp_path / "kq.zip", log=lambda *x: None)
    assert not r["ok"] and r["refused"] == ["output/.env"]


# ------------------------------------------------------------------ P0-2 bản sao lạc
def _stray(out):
    for f in ("trace.py", "run.bat", "run_task.bat", "run_v20_3_task.bat", "run.sh", "requirements.txt", "README.md",
              "AUDIT_v14.md", "CHANGELOG_v20_8.md", "dev_wallets.example.json", "flags.example.csv", "watch.example.txt"):
        (out / f).write_text("x\n", encoding="utf-8")
    for d in ("tracer", "tools", "tests", "data", ".venv", "output", "vendor"):
        (out / d).mkdir(exist_ok=True)
        (out / d / "x.txt").write_text("x", encoding="utf-8")
        (out / d / "y.csv").write_text("a\n", encoding="utf-8")
    (out / "data" / "cache.db").write_bytes(b"SQLite")


def test_p0_stray_project_copy_excluded_and_listed(tmp_path):
    out = _out(tmp_path)
    _stray(out)
    (out / "watch.txt").write_text("W\n", encoding="utf-8")
    r = sf.pack_results(out, tmp_path / "kq.zip", log=lambda *x: None)
    assert r["ok"]
    names = _names(tmp_path / "kq.zip")
    for bad in ("output/requirements.txt", "output/README.md", "output/AUDIT_v14.md", "output/CHANGELOG_v20_8.md",
                "output/flags.example.csv", "output/watch.example.txt", "output/data/y.csv", "output/tools/x.txt",
                "output/tests/y.csv", "output/output/y.csv", "output/data/cache.db"):
        assert bad not in names, bad
    assert "output/watch.txt" in names and "output/alerts.csv" in names  # kết quả thật vẫn đi
    g = []
    sf.env_guard(out, log=g.append)
    msg = next(m for m in g if "bản sao dự án lạc" in m)
    assert "requirements.txt" in msg and "tracer (thư mục)" in msg and "KHÔNG đụng dev-tracer\\data\\" in msg
    assert (out / "trace.py").exists() and (out / "tracer").is_dir()  # không tự xoá


# ------------------------------------------------------------------ P0-3 run.bat --pack-results
def test_p0_run_bat_pack_results_branch_static_and_sim():
    raw = (ROOT / "run.bat").read_bytes()
    txt = raw.decode("utf-8")
    assert b"\r\n" in raw and txt.count("\r\n") == txt.count("\n")  # CRLF
    i_pack = txt.index('if /i "%~1"=="--pack-results" goto pack')
    assert i_pack < txt.index('if "%~1"=="" goto menu') < txt.index("trace.py --resume %* --open")
    sec = txt[txt.index("\r\n:pack\r\n"):]
    assert ".venv\\Scripts\\python trace.py %*" in sec and "exit /b %errorlevel%" in sec
    assert not any(ln.strip().lower() == "pause" for ln in sec.split("\r\n")) and "--resume" not in sec and "--open" not in sec
    assert "pause\r\ngoto :eof\r\n\r\n:pack" in txt  # :end không rơi xuống :pack
    from bat_sim import run_bat
    out, cmds = run_bat(txt, ["--pack-results"], [])
    assert cmds == [".venv\\Scripts\\python trace.py --pack-results"] and "Press any key to continue . . ." not in out
    out, cmds = run_bat(txt, ["--wallet", "X"], [])
    assert cmds == [".venv\\Scripts\\python trace.py --resume --wallet X --open"]


# ------------------------------------------------------------------ P0-4 báo nhầm key
def test_p0_readme_placeholder_not_flagged_but_real_key_is(tmp_path):
    rd = tmp_path / "README.md"
    rd.write_text((ROOT / "docs" / "HUONG_DAN_CHI_TIET.md").read_text(encoding="utf-8"), encoding="utf-8")
    assert sf.scan_reason(rd) == ""
    for ph in ("HELIUS_API_KEY=key_cua_ban", "HELIUS_API_KEY=", "HELIUS_KEY=<key>", "api-key=YOUR_KEY", "api_key=xxxxxxxx",
               "HELIUS_API_KEY=your_helius_key", "HELIUS_API_KEY=********"):
        f = tmp_path / "p.txt"
        f.write_text(ph + "\n", encoding="utf-8")
        assert sf.scan_reason(f) == "", ph
    for real in ("HELIUS_API_KEY=" + FAKE_UUID, "https://x/?api-key=" + FAKE_UUID, "api-key=Qw3rTy7uIoP9aSdF",
                 '"apiKey": "' + FAKE_UUID + '"'):
        f = tmp_path / "r.txt"
        f.write_text(real + "\n", encoding="utf-8")
        assert sf.scan_reason(f) == "có chuỗi giống key", real


# ------------------------------------------------------------------ P1 N1 hoạt động lại
def _mem():
    c = sqlite3.connect(":memory:")
    c.executescript(al.SCHEMA)
    return c


class _Rpc:
    def __init__(self, page):
        self.page = page

    def get_signatures(self, a, limit=None, before=None, until=None):
        if until:  # đường con trỏ: chữ ký mới hơn con trỏ
            out = []
            for p in self.page:
                if p["signature"] == until:
                    break
                out.append(p)
            return out
        return list(self.page)[: limit or 1000]

    def get_transactions(self, sigs):
        bt = {p["signature"]: p["blockTime"] for p in self.page}
        return [{"blockTime": bt[s], "meta": {"err": None}, "transaction": {"message": {"accountKeys": []}}} for s in sigs]


def _checker(conn, page, now):
    chk = al.AlertChecker(conn, _Rpc(page), al.alert_rules({"reactivated": {"idle_days": 90},
                                                            "alerts": {"levels": {"reactivated": "red"}}}),
                          {"nodes": {}, "splits": []}, None, {Z: {"label": "Z"}}, log=lambda *x: None)
    chk.now = now
    chk._over = lambda *a: False
    return chk


def _react(chk):
    return [r for r in chk.new if r["signal"] == "reactivated"]


NOW = 1_760_800_000
D = 86400


def _page(times):
    return [{"signature": f"s{i}", "blockTime": t} for i, t in enumerate(sorted(times, reverse=True))]


def test_n1a_first_check_old_gap_red():
    conn = _mem()
    chk = _checker(conn, _page([NOW - 3600, NOW - 200 * D]), NOW)  # trong cửa sổ 24h, trước đó im 200 ngày
    chk.check_wallet("W1")
    r = _react(chk)
    assert len(r) == 1 and r[0]["level"] == "red" and r[0]["sig"] == "s0" and "im 200 ngày" in r[0]["note"]


def test_n1b_reactivated_3_days_ago_outside_24h_window():
    conn = _mem()
    chk = _checker(conn, _page([NOW - 1 * D - 3600, NOW - 2 * D, NOW - 3 * D, NOW - 300 * D]), NOW)
    chk.check_wallet("W1")
    r = _react(chk)
    assert len(r) == 1 and r[0]["sig"] == "s2" and "lần kiểm tra đầu" in r[0]["note"]
    assert chk.react_first == 1


def test_n1c_gap_30_days_not_reactivated():
    conn = _mem()
    chk = _checker(conn, _page([NOW - 3600, NOW - 31 * D]), NOW)
    chk.check_wallet("W1")
    assert _react(chk) == []


def test_n1_gap_older_than_lookback_not_emitted():
    conn = _mem()
    chk = _checker(conn, _page([NOW - 10 * D, NOW - 200 * D]), NOW)  # hoạt động lại 10 ngày trước (> 7)
    chk.check_wallet("W1")
    assert _react(chk) == []


def test_n1d_rerun_no_duplicate():
    conn = _mem()
    page = _page([NOW - 3600, NOW - 200 * D])
    chk = _checker(conn, page, NOW)
    chk.check_wallet("W1")
    assert len(_react(chk)) == 1
    chk2 = _checker(conn, page, NOW + 600)  # có con trỏ -> không phát lại
    chk2.check_wallet("W1")
    assert _react(chk2) == []
    conn.execute("DELETE FROM alert_cursor")  # mất con trỏ: khoá cảnh báo trùng -> vẫn không phát lại
    chk3 = _checker(conn, page, NOW + 1200)
    chk3.check_wallet("W1")
    assert _react(chk3) == []


def test_n1e_cursor_path_unchanged():
    conn = _mem()
    page = _page([NOW - 3600, NOW - 200 * D])
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", ("W1", "s1", NOW - 200 * D, NOW - 100 * D))
    chk = _checker(conn, page, NOW)
    r_ = chk._new_sigs("W1", chk._cursor("W1"), False)
    assert len(r_) == 2 and r_[1] == NOW - 200 * D  # đường con trỏ: (trang, giờ con trỏ) như cũ
    chk.check_wallet("W1")
    r = _react(chk)
    assert len(r) == 1 and r[0]["sig"] == "s0" and "lần kiểm tra đầu" not in r[0]["note"]


def test_n1f_single_signature_page_no_alert():
    conn = _mem()
    chk = _checker(conn, _page([NOW - 3600]), NOW)
    chk.check_wallet("W1")
    assert _react(chk) == []


def test_n1_no_extra_requests_and_default_not_in_rules_file():
    calls = []

    class R(_Rpc):
        def get_signatures(self, *a, **k):
            calls.append(1)
            return super().get_signatures(*a, **k)
    conn = _mem()
    chk = _checker(conn, [], NOW)
    chk.rpc = R(_page([NOW - 2 * D, NOW - 300 * D]))
    chk.check_wallet("W1")
    assert len(calls) == 1 and len(_react(chk)) == 1
    assert al.alert_rules({})["reactivated_lookback_days"] == 7
    assert "reactivated_lookback_days" not in json.dumps(al.DEFAULT_ALERTS)  # mặc định trong mã, không ghi file luật
    from tracer import flags as fl
    assert "reactivated_lookback_days" not in json.dumps(fl.DEFAULT_RULES) and fl.RULES_VERSION == 2


def test_n1_report_read_only(tmp_path):
    conn = _mem()
    fc = tmp_path / "flags_current.csv"
    d = lambda t: time.strftime("%d/%m/%Y", time.localtime(t))  # noqa: E731
    now = time.time()
    rows = ["address,label,level,source,rules,reason",
            f"W1,,orange,map,Hoạt động lại sau > 90 ngày im,Hoạt động lại {d(now - 2 * D)} sau 200 ngày im",
            f"W2,,orange,map,Hoạt động lại sau > 90 ngày im,Hoạt động lại {d(now - 3 * D)} sau 120 ngày im",
            f"W3,,orange,map,Hoạt động lại sau > 90 ngày im,Hoạt động lại {d(now - 1 * D)} sau 99 ngày im",
            f"W4,,orange,map,Hoạt động lại sau > 90 ngày im,Hoạt động lại {d(now - 40 * D)} sau 99 ngày im",
            f"W5,,orange,map,Hoạt động lại sau > 90 ngày im,Hoạt động lại {d(now - 2 * D)} sau 99 ngày im"]
    fc.write_text("\n".join(rows) + "\n", encoding="utf-8")
    conn.execute("INSERT INTO alerts VALUES (?,?,?,?)", ("sx|reactivated|W1", now, "r", "{}"))
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", ("W2", "s", int(now - D), now))  # con trỏ sau ngày HĐL
    conn.execute("INSERT INTO alert_cursor VALUES (?,?,?,?)", ("W3", "s", int(now - 300 * D), now))
    before = conn.total_changes
    rep = al.reactivation_report(fc, conn, 7, now)
    assert conn.total_changes == before  # chỉ đọc
    assert (rep["flagged"], rep["alerted"], rep["missing"]) == (4, 1, 3)
    assert (rep["cursor_after"], rep["cursor_before"], rep["no_cursor"]) == (1, 1, 1)
    line = al.reactivation_report_line(rep, 7)
    assert "4 ví có cờ trong 7 ngày qua · 1 đã có cảnh báo · 3 chưa" in line
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert "reactivation_report(out_dir / \"flags_current.csv\"" in src


# ------------------------------------------------------------------ P1 N2 dòng tóm tắt MẠNH
def test_n2_summary_uses_earliest_buy_own_name_counted_separately(tmp_path):
    conn = _mem()
    w1, w2 = A(1, "N"), A(2, "N")
    chk = al.AlertChecker(conn, None, al.alert_rules({}), {"nodes": {w1: {"seeds": [Z]}, w2: {"seeds": [Z]}},
                                                           "splits": []}, None, {Z: {"label": "Z"}}, log=lambda *x: None)
    chk.now = NOW
    conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w1, "MINT1", "b1", NOW - 5000, 1.0, 1))
    conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w2, "MINT1", "b2", NOW - 4000, 1.0, 1))
    chk.group_signals()
    s = [r for r in chk.new if al.is_summary_row(r)]
    assert len(s) == 1 and s[0]["ts"] == NOW - 5000 and s[0]["signal_name"] == "2 ví mạng lưới cùng mua sớm 1 token"
    assert s[0]["strong"] and s[0]["sig"] == "" and "2 ví mạng lưới mua sớm" in s[0]["note"]
    p = tmp_path / "alerts.csv"
    tx = [dict(_r(w1, "b1", NOW - 5000)), dict(_r(w2, "b2", NOW - 4000))]
    res = al.sync_csv(p, tx + s)
    assert res["added"] == 2 and res["strong_up"] == 1 and res["new_tx"] == 2
    back = al.csv_to_rows(p)
    sb = [r for r in back if al.is_summary_row(r)]
    assert len(sb) == 1 and sb[0]["signal"] == "early_buy" and sb[0]["time"].endswith(
        time.strftime("%H:%M:%S", time.gmtime(NOW - 5000 + 7 * 3600)))
    msg = al.sync_message(res, 3)
    assert "2 dòng MỚI thật" in msg and "1 dòng nâng MẠNH" in msg
    res2 = al.sync_csv(p, [])  # chạy lại: tóm tắt cũ không tính mới
    assert res2["added"] == 0 and res2["strong_up"] == 0


def _r(w, sig, t, mint="MINT1"):
    return {"time": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t + 7 * 3600)), "ts": t, "level": "red",
            "signal": "early_buy", "signal_name": "Mua sớm (≤ 10 phút sau khi tạo token)", "wallet": w, "mint": mint,
            "sol": 1.0, "origin": "Z", "path": "", "solscan": "", "strong": True, "note": "", "sig": sig}


def test_n2_old_summary_retimed_only_when_lookup_found(tmp_path):
    conn = _mem()
    p = tmp_path / "alerts.csv"
    run_t = NOW
    old1 = dict(_r(A(1, "N"), "", run_t, "MA"), note="2 ví mạng lưới mua sớm: …")
    old2 = dict(_r(A(1, "N"), "", run_t, "MB"), note="2 ví mạng lưới mua sớm: …")
    txs = [_r(A(i, "N"), f"t{m}{i}", NOW - 8000, m) for m in ("MA", "MB") for i in (1, 2)]
    al.sync_csv(p, txs + [old1, old2])
    n0 = len(al.csv_to_rows(p))
    conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", ("X", "MA", "b", NOW - 9000, 1.0, 1))
    res = al.sync_csv(p, [], conn=conn)
    rows = {r["mint"]: r for r in al.csv_to_rows(p) if al.is_summary_row(r)}
    assert len(al.csv_to_rows(p)) == n0 == 6 and len(rows) == 2 and res["retimed_summary"] == 1  # không xoá dòng cũ
    assert abs(rows["MA"]["ts"] - (NOW - 9000)) < 2 and abs(rows["MB"]["ts"] - run_t) < 2  # MB không tra được -> giữ
    assert res["added"] == 0


def test_n2_botlike_span_from_signed_rows_only_and_p3_factory_tag():
    now = NOW
    w = "FakeBot" + "k" * 40
    rows = [dict(_r(w, f"s{i}", now - 7200 - i * 60, mint=f"M{i}")) for i in range(12)]
    rows.append(dict(_r(w, "", now, "M0"), note="2 ví mạng lưới mua sớm", signal_name="2 ví mạng lưới cùng mua sớm 1 token"))
    lines = al.alert_screen_lines(rows, now=now, factories={w})
    bot = [ln for ln in lines if "giống bot" in ln]
    assert len(bot) == 1 and "12 lệnh mua sớm" in bot[0]
    end = time.strftime("%d/%m %H:%M", time.gmtime(now - 7200 + 7 * 3600))
    assert f"-> {end})" in bot[0]  # không lấy giờ chạy của dòng tóm tắt
    assert "(cũng là máy tạo coin 🏭 ở trên)" in bot[0]
    one = al.alert_screen_lines([dict(_r("Q" * 44, "s", now - 10))], now=now, factories={"Q" * 44})
    assert "(cũng là máy tạo coin 🏭 ở trên)" in one[0]
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert 'factories={f_.get("sender") for f_ in' in src


# ------------------------------------------------------------------ P1 N3 chia thời gian
def test_n3_complete_seed_with_frozen_frontier_not_done(tmp_path, monkeypatch):
    seed = A(0, "C")
    seeds = {seed: {"label": "Dev Token EXAMPLE_C"}, Z: {"label": "Z"}}
    sd = tmp_path / tr.seed_dir_name("Dev Token EXAMPLE_C", seed)
    sd.mkdir(parents=True)
    nodes = [{"id": seed, "type": "seed"}] + [{"id": A(i, "f"), "type": "wallet", "stop_reason": "time_budget"}
                                               for i in range(807)]
    (sd / "data.json").write_text(json.dumps({"nodes": nodes, "meta": {"seed_info": {"complete": True, "queued": 0}}}),
                                  encoding="utf-8")

    class Cache:
        def get_bfs_state(self, s):
            return None
    seen = {}

    def fake_plan(targets, act, done, mcfg, grp):
        seen.update(done)
        return {s: 1.0 / len(targets) for s in targets}
    monkeypatch.setattr("tracer.plan.group_time_plan", fake_plan)
    monkeypatch.setitem(tr.RUN, "groups", {"of": {}, "groups": []})
    tr.RUN.pop("plan_reopen", None)
    tr._dev_plan([seed, Z], seeds, Cache(), tmp_path, {}, 600, reopen_on=True)
    assert seen[seed] is False and tr.RUN["plan_reopen"][seed] == 807
    seen.clear()
    tr._dev_plan([seed, Z], seeds, Cache(), tmp_path, {}, 600, reopen_on=False)
    assert seen[seed] is True  # không --resume -> như cũ
    assert tr.frozen_count(sd / "data.json", seed) == 807


# ------------------------------------------------------------------ P1-4 đo tốc độ
def test_rate_meter_fake_clock_avg_peak_429():
    t = [0.0]
    m = rp.RateMeter(clock=lambda: t[0])
    for i in range(31):  # 31 request đều 1/1.5 s -> TB 1.5/s
        t[0] = i / 1.5
        m.record("parsed_events", 429 if i in (3, 7) else 200)
    for i in range(5):  # dồn 5 request trong 0.2 s
        t[0] = 100 + i * 0.05
        m.record("getTransaction")
    st = m.stats()
    pe = st["parsed_events"]
    assert pe["n"] == 31 and abs(pe["avg"] - 1.5) < 1e-6 and pe["n429"] == 2 and pe["peak1"] == 2
    assert abs(pe["peak10_rps"] - 1.5) < 1e-6
    assert st["getTransaction"]["peak1"] == 5
    s = rp.rate_summary(st)
    assert s.startswith("PE 31 req") and "TB cả phiên 1.50/s" in s and "429×2" in s and "getTransaction 5 req" in s
    line = rp.pe_rate_line(st)
    assert "TB cả phiên 1.50/s" in line and "≤ giới hạn 1.5/s" in line and "429×2" in line


def test_rate_meter_wired_into_requests_and_run_log():
    src = (ROOT / "tracer" / "rpc.py").read_text(encoding="utf-8")
    assert src.count("RATE.record(") == 3  # JSON-RPC, Parsed Events, Enhanced
    assert "toc_do_do" in al.RUN_LOG_COLS and "pe_do" in al.RUN_LOG_COLS
    assert '"toc_do_do": _rate_txt(), "pe_do": _pe_txt()' in (ROOT / "trace.py").read_text(encoding="utf-8")
    assert rp.pe_rps() <= 1.5 and rp.PE_RPS_HARD_CAP == 2.0  # không nâng trần


# ------------------------------------------------------------------ P2 phát lại PE
def _cache_db(path):
    c = sqlite3.connect(path)
    c.executescript(al.SCHEMA)
    rows = [("tc1|token_create|MNEW", {"ts": 100, "signal": "token_create"}),
            ("eb1|early_buy|MB", {"ts": 200, "signal": "early_buy"}),
            ("nw1|new_wallet|", {"ts": 300, "signal": "new_wallet"}),
            ("strong|early_buy|MB", {"ts": 1, "signal": "early_buy"})]
    for k, r in rows:
        c.execute("INSERT INTO alerts VALUES (?,?,?,?)", (k, 1.0, "r", json.dumps(r)))
    c.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", ("WB", "MB", "eb1", 200, 1.0, 1))
    c.execute("INSERT INTO alert_out VALUES (?,?,?,?,?)", ("nw1", "S", "D", 2.0, 300))
    for i in range(250):
        c.execute("INSERT INTO alert_out VALUES (?,?,?,?,?)", (f"x{i}", "S", f"D{i}", 0.5, 400 + i))
    c.commit()
    c.close()


class _PeRpc:
    def __init__(self):
        self.calls = []
        self._pe_limiter = None

    def parsed_events_transactions(self, sigs):
        self._pe_limiter.wait()
        self.calls.append((time.monotonic(), list(sigs)))
        out = []
        for s in sigs:
            ps = {"blockTime": None, "nativeTransfers": [], "tokenTransfers": [], "instructions": [], "summary": {}}
            if s == "tc1":
                ps.update(blockTime=100, summary={"type": "CREATE", "parsedData": {"mint": "MNEW"}})
            elif s == "eb1":
                ps.update(blockTime=200, nativeTransfers=[{"fromUserAccount": "WB", "toUserAccount": "P", "amount": 10 ** 9}],
                          tokenTransfers=[{"mint": "MB", "fromUserAccount": "P", "toUserAccount": "WB"}])
            elif s == "nw1":
                ps.update(blockTime=300, nativeTransfers=[{"fromUserAccount": "S", "toUserAccount": "D", "amount": 2 * 10 ** 9}])
            else:  # x*: PE thiếu chân SOL -> khác biệt
                ps.update(blockTime=400 + int(s[1:]))
            out.append({"signature": s, "parserStatus": "OK", "parsed": ps})
        return out


def test_p2_replay_read_only_rate_and_credit_cap(tmp_path):
    db = tmp_path / "cache.db"
    _cache_db(db)
    h0 = hashlib.sha256(db.read_bytes()).hexdigest()
    alerts_csv = tmp_path / "alerts.csv"
    alerts_csv.write_text("x\n", encoding="utf-8")
    conn = rpe.open_ro(db)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO alert_meta VALUES ('a','b')")  # chế độ chỉ đọc thật
    rpc = _PeRpc()
    r = rpe.replay(conn, rpc, n=300, credit_cap=20, log=lambda *x: None, rps=5.0)  # rps > 1.5 bị kẹp
    assert r["calls"] == 2 and r["credits"] == 20 and "trần credit" in r["stopped"]  # 253 chữ ký, trần 2 lần gọi
    assert all(len(c[1]) <= 100 for c in rpc.calls)
    assert rpc._pe_limiter.rps <= 1.5 + 1e-9
    if len(rpc.calls) > 1:
        assert rpc.calls[1][0] - rpc.calls[0][0] >= 1 / 1.5 - 0.02
    sm = r["summary"]
    assert sm["token_create"] == {"n": 1, "ok": 1, "pct": 100.0} and sm["early_buy"]["pct"] == 100.0
    assert sm["new_wallet"]["ok"] == 1 and sm["split"]["ok"] == 0  # x*: PE thiếu chân SOL
    ok, why = rpe.gate(sm)
    assert not ok and "split" in why
    conn.close()
    out = rpe.write_csv(tmp_path / "pe_replay.csv", r["rows"])
    assert "PE thiếu chân SOL" in out.read_text(encoding="utf-8-sig")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == h0 and alerts_csv.read_text(encoding="utf-8") == "x\n"


def test_p2_dry_run_no_network(tmp_path, capsys):
    db = tmp_path / "cache.db"
    _cache_db(db)
    assert rpe.main(["--db", str(db), "--dry-run", "--n", "50"]) == 0
    o = capsys.readouterr().out
    assert "50 chữ ký · 1 lần gọi PE ≈10 credit" in o


def test_p2_pe_for_alerts_still_off():
    src = (ROOT / "tracer" / "alerts.py").read_text(encoding="utf-8")
    assert "parsed_events_transactions" not in src


# ------------------------------------------------------------------ P3 T1 / T2 / N5
def test_t1_pre_run_checks_respects_no_migrate(tmp_path, monkeypatch):
    calls = []
    import tracer.flags as fl
    monkeypatch.setattr(fl, "migrate_rules_file", lambda p: calls.append(p))
    monkeypatch.delenv(tr.NOTICE_ENV, raising=False)
    a = type("A", (), {"flag_rules": str(tmp_path / "flag_rules.json")})()
    (tmp_path / "out").mkdir()
    monkeypatch.setenv("DEV_TRACER_NO_MIGRATE", "1")
    tr._pre_run_checks(a, tmp_path / "out")
    assert calls == []
    monkeypatch.delenv("DEV_TRACER_NO_MIGRATE")
    tr._pre_run_checks(a, tmp_path / "out")
    assert calls == [Path(a.flag_rules)]
    monkeypatch.setenv("DEV_TRACER_NO_MIGRATE", "1")  # trả lại như conftest


def test_t2_dangling_edges_dropped_after_merge():
    seed = A(0, "S")
    meta = {"seed_info": {"address": seed}}
    payload = {"meta": json.loads(json.dumps(meta)), "nodes": [{"id": seed, "type": "seed", "depth": 0}, {"id": A(1), "depth": 1}],
               "edges": [{"from": seed, "to": A(1)}, {"from": A(1), "to": A(9)}]}  # A(9) không có trên bản đồ
    old = {"meta": meta, "nodes": [{"id": seed, "type": "seed", "depth": 0}, {"id": A(2), "depth": 1}],
           "edges": [{"from": seed, "to": A(2)}, {"from": A(2), "to": A(8)}]}
    merge_prev_map(payload, old, 0)
    ids = {n["id"] for n in payload["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids for e in payload["edges"])
    assert payload["meta"]["dangling_edges_dropped"] == 1 and len(payload["edges"]) == 2


def test_n5_subprocess_utf8_in_test_v20_7():
    src = (ROOT / "tests" / "test_v20_7.py").read_text(encoding="utf-8")
    import re
    for m in re.finditer(r"subprocess\.run\((.*?)\)(?:\.returncode)?", src, re.S):
        if "text=True" in m.group(1):
            assert 'encoding="utf-8"' in m.group(1), m.group(0)[:80]


def test_version_20_9():
    import tracer
    assert tracer.__version__.startswith("20.9")
