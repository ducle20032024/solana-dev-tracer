"""v20.8: chặn .env + nén an toàn; 🏭 không nuốt cảnh báo ví dev; đếm cảnh báo mới thật; nhãn Parsed Events; chuyển đổi
flag_rules (90 ngày, giữ mức đỏ, giữ prev_keep_runs 0); dọn HTML vào _archive; data_pruned luôn ghi; mở lại frontier
đóng băng; 2 bộ giới hạn dùng chung cả tiến trình; xoay vòng: ví không nối ≤ 20%, lùi lịch ví ngủ, trần 100 giao dịch;
gộp ví giống bot có nối dev trên màn hình; L-1 / L-2."""
import json
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import pytest

import trace as tr
from tracer import alerts as al
from tracer import flags as fl
from tracer import rpc as rp
from tracer import safety as sf
from tracer.config import RpcConfig

from test_v19 import A, G, T
from test_v20_3 import C, K, Z, _split_checker

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import restore_maps as rm  # noqa: E402

FAKE_KEY = "1234abcd-12ab-34cd-56ef-1234567890ab"  # chuỗi giả, KHÔNG phải key thật


# ------------------------------------------------------------------ 1. bảo mật
def _out_with_secrets(tmp_path):
    out = tmp_path / "output"
    (out / "dev-token-example_c_Fake").mkdir(parents=True)
    (out / "alerts.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (out / "run_log.csv").write_text("x\n", encoding="utf-8")
    (out / "dev-token-example_c_Fake" / "data.json").write_text('{"nodes": []}', encoding="utf-8")
    for n in ("20261017_1000.html", "20261017_1100.html"):
        (out / "dev-token-example_c_Fake" / n).write_text("<html>const DATA = {}</html>", encoding="utf-8")
    (out / ".env").write_text("HELIUS_API_KEY=" + FAKE_KEY, encoding="utf-8")
    (out / ".env.box").write_text("x", encoding="utf-8")
    (out / "data").mkdir()
    (out / "data" / "cache.db").write_bytes(b"SQLite")
    (out / "trace.py").write_text("print()", encoding="utf-8")
    (out / "leak.txt").write_text("url https://x/?api-key=" + FAKE_KEY, encoding="utf-8")
    (out / "tracer").mkdir()
    (out / "tracer" / "rpc.py").write_text("x", encoding="utf-8")
    return out


def test_pack_refuses_with_env_then_packs_allowlist_only(tmp_path):
    out = _out_with_secrets(tmp_path)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "run_1.log").write_text("ok\n", encoding="utf-8")
    (logs / "run_2.log").write_text("Helius ?api-key=" + FAKE_KEY + "\n", encoding="utf-8")
    msgs = []
    r = sf.pack_results(out, tmp_path / "kq.zip", logs, log=msgs.append)
    assert not r["ok"] and set(r["refused"]) == {".env", ".env.box"} and not (tmp_path / "kq.zip").exists()
    (out / ".env").unlink()
    (out / ".env.box").unlink()
    r = sf.pack_results(out, tmp_path / "kq.zip", logs, log=msgs.append)
    assert r["ok"]
    names = zipfile.ZipFile(tmp_path / "kq.zip").namelist()
    assert "MANIFEST.txt" in names and "output/alerts.csv" in names and "logs/run_1.log" in names
    assert "output/dev-token-example_c_Fake/data.json" in names
    assert "output/dev-token-example_c_Fake/20261017_1100.html" in names  # chỉ HTML mới nhất
    assert "output/dev-token-example_c_Fake/20261017_1000.html" not in names
    for bad in ("output/data/cache.db", "output/trace.py", "output/leak.txt", "logs/run_2.log", "output/tracer/rpc.py"):
        assert bad not in names, bad
    assert set(r["skipped_secret"]) == {"output/leak.txt", "logs/run_2.log"}
    blob = b"".join(zipfile.ZipFile(tmp_path / "kq.zip").read(n) for n in names)
    assert FAKE_KEY.encode() not in blob


def test_env_guard_warns_but_does_not_refuse(tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    (out / ".env").write_text("K=" + FAKE_KEY, encoding="utf-8")
    msgs = []
    assert sf.env_guard(out, log=msgs.append) == [".env"]
    w = (out / sf.WARN_FILE).read_text(encoding="utf-8")
    assert "CẢNH BÁO BẢO MẬT" in w and FAKE_KEY not in w and FAKE_KEY not in "".join(msgs)  # không bao giờ in key
    (out / ".env").unlink()
    assert sf.env_guard(out, log=msgs.append) == [] and not (out / sf.WARN_FILE).exists()


def test_final_sentence_points_to_pack_command():
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert "nén ĐÚNG thư mục này" not in src and "--pack-results" in src


# ------------------------------------------------------------------ 2. 🏭 máy tạo coin
def _mem():
    c = sqlite3.connect(":memory:")
    c.executescript(al.SCHEMA)
    return c


def test_b1_self_funded_dev_is_never_a_factory():
    conn = _mem()
    chk = _split_checker(conn, 12, Z, creator=Z)  # như ví dev EXAMPLE_C tự cấp tiền, tự tạo rất nhiều token
    chk.group_signals()
    assert not chk.factories and not chk.suggested_devs
    rows = [r for r in chk.new if r["signal"] == "split_then_buy"]
    assert rows and not any(r.get("factory") for r in chk.new)  # cảnh báo hiện lại, không bị giấu


def test_b1_creator_is_dev_of_another_group_not_collapsed():
    conn = _mem()
    snd = A(31, "K")
    chk = _split_checker(conn, 12, snd, seeds=(Z, C, K), creator=K)
    conn.execute("INSERT INTO alert_out VALUES (?,?,?,?,?)", ("f1", snd, K, 5.0, chk.now))
    chk.group_signals()
    assert not chk.factories and not any(r.get("factory") for r in chk.new)


def test_factory_self_funded_duplicate_merged_into_funder_line():
    conn = _mem()
    snd = A(31, "K")
    creator = A(0, "w")  # FakeCr: nhận tiền từ FakeBot, tạo token, và CŨNG tự chia tiền cho ví mua
    chk = _split_checker(conn, 12, snd, creator=creator)
    ws = [A(i, "w") for i in range(3)]
    chk.net["splits"].append({"seed": Z, "sender": creator, "dsts": ws})
    chk.group_signals()
    assert [(f["sender"], f["creator"]) for f in chk.factories] == [(snd, creator)]  # đúng 1 dòng
    tagged = [r for r in chk.new if r.get("factory")]
    assert tagged and all(r["factory"] == snd for r in tagged)


def test_factory_only_self_funded_kept_with_note():
    conn = _mem()
    creator = A(0, "w")
    chk = _split_checker(conn, 12, creator, creator=creator)
    chk.group_signals()
    assert len(chk.factories) == 1 and chk.factories[0]["self_funded"]
    assert "ví tự tạo token và cấp tiền cho ví mua" in chk.factories[0]["note"]


# ------------------------------------------------------------------ 3. đếm cảnh báo mới
def _row(w, sig, sig_type="early_buy", mint="M1", t=1760000000, note="", parts=None):
    r = {"time": "2026-10-17 10:00:00", "ts": t, "level": "red", "signal": sig_type, "signal_name": "Mua sớm", "wallet": w,
         "mint": mint, "sol": 1.0, "origin": "EXAMPLE_C", "path": "", "solscan": "", "strong": False, "note": note, "sig": sig}
    if parts:
        r["parts"] = parts
    return r


def test_alert_accounting_splits_new_merged_reseen(tmp_path):
    p = tmp_path / "alerts.csv"
    old = [_row("W1", "s1"), _row("W2", "s2", "token_create", "M2")]
    al.sync_csv(p, old)
    new = [_row("W1", "s1"),                       # phát lại (đã có)
           _row("W1", "s9", t=1760000030),        # giao dịch mới cùng ví+token -> gộp vào dòng cũ
           _row("W3", "s3", "token_create", "M3")]  # dòng MỚI thật
    res = al.sync_csv(p, new)
    assert res["added"] == 1 and res["re_seen"] == 1 and res["new_tx"] == 2 and res["merged_tx"] == 1
    assert res["after"] - res["before"] == 1
    msg = al.sync_message(res, len(new))
    assert "1 dòng MỚI thật" in msg and "1 gộp vào dòng có sẵn" in msg


def test_run_log_has_new_columns():
    for c in ("credit_parsed_events", "credit_enhanced", "phat_hien_trong_luot", "canh_bao_chi_tiet"):
        assert c in al.RUN_LOG_COLS


# ------------------------------------------------------------------ 5. nhãn Parsed Events
def test_parsed_events_not_counted_as_enhanced():
    class R:
        enh_credits, pe_credits = 0.0, 1630.0
    saved = list(rp._ALL_RPC)
    rp._ALL_RPC[:] = [R()]
    try:
        assert rp.enhanced_credit_total() == 0 and rp.pe_credit_total() == 1630 and rp.prefilter_credit_total() == 1630
    finally:
        rp._ALL_RPC[:] = saved
    assert tr.prefilter_credit_label(0, 1630) == "Parsed Events ≈1,630"
    _, enh, pe = tr.merge_dev_credit([{"enh": 0, "pe": 1630}], with_pe=True)
    assert (enh, pe) == (0, 1630)


# ------------------------------------------------------------------ 4. bộ giới hạn dùng chung
def test_shared_limiters_process_wide():
    rp.reset_shared_limiters()
    cfg = RpcConfig(url="https://mainnet.helius-rpc.com/?api-key=X", kind="helius", rps=8, workers=1, batch_size=5,
                    secrets=["X"])
    r1, r2 = rp.SolanaRpc(cfg, log=lambda *a: None), rp.SolanaRpc(cfg, log=lambda *a: None)
    assert r1.limiter is r2.limiter  # cùng URL -> cùng bộ giới hạn RPC
    assert rp.shared_pe_limiter() is rp.shared_pe_limiter()
    assert rp.shared_pe_limiter() is not r1.limiter
    assert rp.shared_pe_limiter().rps <= 2.0
    rp.RPC_POLICY["parsed_events_rps"] = 5  # cấu hình sai vẫn không vượt mức Free 2 req/s
    rp.reset_shared_limiters()
    assert rp.shared_pe_limiter().rps == 2.0
    pub = rp.SolanaRpc(RpcConfig(url="https://api.mainnet-beta.solana.com", kind="public", rps=2, workers=1, batch_size=1),
                       log=lambda *a: None)
    assert pub.limiter is not r1.limiter


def test_batch_paced_at_end_of_its_slot(monkeypatch):
    clock = [100.0]
    slept = []
    monkeypatch.setattr(rp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rp.time, "sleep", lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
    lim = rp.RateLimiter(8)
    lim.wait(5, pace_end=True)  # lô 5 mục ở 8/s -> gửi sau 0.5 s (cuối khung), không gửi ngay
    assert slept and slept[0] == pytest.approx(0.5)
    lim.wait(5, pace_end=True)  # lô sau cách lô trước đúng 5/8 s
    assert clock[0] == pytest.approx(100.0 + 0.5 + 0.625)


# ------------------------------------------------------------------ 6. chuyển đổi flag_rules
def _old_rules(tmp_path):
    p = tmp_path / "flag_rules.json"
    p.write_text(json.dumps({"reactivated": {"enabled": True, "level": "red", "idle_days": 30},
                             "map": {"prev_keep_runs": 0},
                             "alerts": {"levels": {"reactivated": "red", "early_buy": "red"}}}), encoding="utf-8")
    return p


def test_migration_sets_90_keeps_red_and_prev_keep_runs(tmp_path):
    p = _old_rules(tmp_path)
    msgs = []
    r = fl.migrate_rules_file(p, log=msgs.append, now="20261018_0800")
    assert r["changed"] and (tmp_path / "flag_rules.json.bak_v1_20261018_0800").exists()
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["_phien_ban"] == 2 and d["reactivated"]["idle_days"] == 90 and d["reactivated"]["level"] == "red"
    assert d["map"]["prev_keep_runs"] == 0  # giá trị người dùng giữ nguyên
    assert d["alerts"]["levels"]["reactivated"] == "red"  # KHÔNG âm thầm đổi sang cam
    # v20.8.1 (M1): KHÔNG chép mục/khoá mặc định vào file (mặc định vẫn áp khi đọc)
    assert "budget" not in d and "rpc" not in d and "html_keep" not in d["map"]
    assert "budget" in r["defaults"] and "rpc" in r["defaults"] and "map.html_keep" in r["defaults"]
    assert any("30 -> 90" in x for x in r["diff"])
    rules = fl.load_rules(p)
    assert rules["reactivated"]["idle_days"] == 90 and rules["alerts"]["levels"]["reactivated"] == "red"
    assert rules["map"]["prev_keep_runs"] == 0
    # chạy lần 2: không đổi gì
    before = p.read_text(encoding="utf-8")
    assert not fl.migrate_rules_file(p, log=msgs.append)["changed"] and p.read_text(encoding="utf-8") == before


def test_migration_missing_prev_keep_runs_becomes_zero(tmp_path):
    p = tmp_path / "flag_rules.json"
    p.write_text(json.dumps({"reactivated": {"idle_days": 30}}), encoding="utf-8")
    fl.migrate_rules_file(p, log=lambda *a: None)
    assert json.loads(p.read_text(encoding="utf-8"))["map"]["prev_keep_runs"] == 0


def test_stray_output_rules_warning(tmp_path):
    act = tmp_path / "flag_rules.json"
    act.write_text("{}", encoding="utf-8")
    out = tmp_path / "output"
    out.mkdir()
    assert fl.stray_rules_warning(out, act) == ""
    (out / "flag_rules.json").write_text("{}", encoding="utf-8")
    assert "ĐANG DÙNG" in fl.stray_rules_warning(out, act)


# ------------------------------------------------------------------ 7. HTML cũ -> _archive
def test_html_archive_keeps_3_plus_restore_and_restore_reads_archive(tmp_path):
    out = tmp_path / "output"
    d = out / "dev-token-example_c_Fake"
    d.mkdir(parents=True)
    seed = A(0)
    data = {"meta": {"seed_info": {"address": seed}, "generated": "2026-10-10"}, "nodes": [{"id": seed}, {"id": A(5)}],
            "edges": []}
    for i in range(8):
        (d / f"2026101{i}_1200.html").write_text("<script>const DATA = " + json.dumps(data) + ";</script>", encoding="utf-8")
    (d / "20261015_0000_khoi_phuc.html").write_text("x", encoding="utf-8")
    (d / "data.json").write_text(json.dumps(data), encoding="utf-8")
    (d / "data.json.truoc_khoi_phuc_20261015").write_text("{}", encoding="utf-8")
    st = sf.archive_old_html(out, keep=3, log=lambda *a: None)
    left = sorted(p.name for p in d.glob("*.html"))
    assert len(left) == 4 and "20261015_0000_khoi_phuc.html" in left and st["moved"] == 5
    assert len(list((out / "_archive" / d.name).glob("*.html"))) == 5
    assert (d / "data.json").exists() and (d / "data.json.truoc_khoi_phuc_20261015").exists()
    src = rm.collect_sources([str(out / "_archive")])
    assert seed in src and len(src[seed]) == 5


# ------------------------------------------------------------------ 8. data_pruned luôn ghi
def test_data_pruned_always_written(tmp_path):
    f = tmp_path / "data_pruned.json"
    tr._save_pruned(f, [], [], run_id="R9")
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["nodes"] == [] and d["run_id"] == "R9" and d["pruned_this_run"] == 0


# ------------------------------------------------------------------ 11. frontier đóng băng
def test_frozen_frontier_reopened_and_complete_false_logic(tmp_path):
    seed = A(0)
    f = tmp_path / "data.json"
    nodes = [{"id": seed, "type": "seed"}] + [
        {"id": A(i), "type": "wallet", "stop_reason": "time_budget", "vol_in": float(i), "depth_by_seed": {seed: 2},
         "from_prev": True} for i in range(1, 6)] + [
        {"id": A(50), "type": "wallet", "stop_reason": "node_cap", "vol_in": 0.5},
        {"id": A(60), "type": "cex", "stop_reason": "time_budget"},
        {"id": A(70), "type": "wallet", "stop_reason": "small"}]
    f.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    lst, left = tr.frozen_frontier(f, seed, {"expanded": [A(5)]}, cap=3)
    assert [x[0] for x in lst] == [A(4), A(3), A(2)] and left == 2  # A(5) đã trong trạng thái resume; cex/small bỏ
    assert tr.frozen_frontier(f, seed, None, cap=0) == ([], 0)


def test_engine_expands_reopened_frontier_and_clears_stop_reason():
    seed, P = A(0), A(1)
    trs = [T(seed, A(9), 5, "z"), T(P, A(2), 3, "a"), T(P, A(3), 2, "b")]  # P chỉ có trong bản đồ cũ (không nối lượt này)
    g = G(trs)
    assert P not in g.nodes
    from test_v19 import GraphBuilder, LabelBook, Params, SYS  # noqa: F401
    acc = lambda addrs: {a: {"exists": True, "owner": SYS, "executable": False} for a in addrs}  # noqa: E731
    g = GraphBuilder(Params(direction="out"), LabelBook({}, {}), {seed: {"label": "Dev"}},
                     transfers_fn=lambda a: [t for t in trs if a in (t.src, t.dst)], accounts_fn=acc, log=lambda *x: None)
    g.trace_seed(seed, reopen=[(P, 2, 5.0)])
    st = g.seed_status[seed]
    assert st["reopened"] == 1 and g.nodes[P].expanded and not g.nodes[P].stop_reason
    assert A(2) in g.nodes and A(3) in g.nodes and st["complete"]
    assert P in st["state"]["expanded"]


# ------------------------------------------------------------------ 4. xoay vòng
def _rot_checker(conn, net_nodes):
    chk = al.AlertChecker(conn, None, al.alert_rules({}), {"nodes": net_nodes, "splits": []}, None, {Z: {"label": "Z"}},
                          log=lambda *x: None)
    chk.now = int(time.time())
    return chk


def test_rotation_linked_first_unlinked_capped_share():
    conn = _mem()
    lk = [A(i, "L") for i in range(5)]
    ul = [A(i, "U") for i in range(5)]
    chk = _rot_checker(conn, {a: {"seeds": [Z]} for a in lk})
    watch = {Z: "ví dev", **{a: "x" for a in lk + ul}}
    order = chk._order(watch)
    assert order == [Z] + sorted(lk) + sorted(ul)
    assert chk.rot_list == sorted(lk) and chk.rotu_list == sorted(ul)
    done = []
    chk.check_wallet = lambda a, *x, **k: done.append(a)
    chk.run(watch, budget_s=0)
    assert done == [Z] + sorted(lk) + sorted(ul)
    c = chk.coverage
    assert c["rot_linked"] == 5 and c["rot_unlinked"] == 5 and c["rotation_checked"] == 10


def test_dormant_backoff_skips_then_returns_and_exempts():
    conn = _mem()
    chk = _rot_checker(conn, {})
    w, red = A(1, "D"), A(2, "R")
    watch = {Z: "ví dev", w: "nhận từ cụm chia tiền", red: "cờ red"}
    for _ in range(3):
        chk._order(watch)
        chk._note_backoff(w, 0)
        chk._note_backoff(red, 0)
    chk._order(watch)
    assert w in chk.skipped_dormant and w not in chk.rot_list and red in chk.rot_list  # cờ đỏ không bao giờ bị bỏ
    chk._order(watch)  # bỏ 1 lượt rồi quay lại
    assert w in chk.rot_list
    chk._note_backoff(w, 2)  # có giao dịch mới -> xoá lùi lịch
    assert conn.execute("SELECT COUNT(*) FROM alert_backoff WHERE address=?", (w,)).fetchone()[0] == 0


def test_low_tier_rotates_slowly_never_dropped():
    conn = _mem()
    far = [A(i, "F") for i in range(30)]
    chk = _rot_checker(conn, {a: {"seeds": [Z], "hop": 7} for a in far})
    watch = {Z: "ví dev", **{a: "nhận từ cụm chia tiền" for a in far}}
    seen = set()
    for _ in range(3):
        chk._order(watch)
        assert 0 < len(chk.rot_list) < len(far)
        seen |= set(chk.rot_list)
    assert seen == set(far)  # 3 lượt phủ hết, không ví nào bị bỏ hẳn


def test_rotation_tx_cap_cursor_continues_without_loss():
    conn = _mem()
    chk = _rot_checker(conn, {})
    w = A(1, "Q")
    chk.rot_set = {w}
    chk.ar["rotation_max_tx_per_wallet"] = 100
    sigs = [{"signature": f"s{i:03d}", "blockTime": 1000 + i} for i in range(250)]  # mới -> cũ khi đảo
    page = list(reversed(sigs))
    chk._new_sigs = lambda a, cur, is_seed: (page, 999)
    chk.rpc = type("R", (), {"get_transactions": lambda self, ss: [{"s": x} for x in ss]})()
    chk._over = lambda *a: False
    f = chk._fetch_wallet(w, None, False)
    assert len(f["fetched"]) == 100 and f["fetched"][0][0] == "s000" and f["fetched"][-1][0] == "s099"
    chk._apply_fetch(w, f)
    assert conn.execute("SELECT last_sig FROM alert_cursor WHERE address=?", (w,)).fetchone()[0] == "s099"
    f2 = chk._fetch_wallet(Z, None, True)  # ví dev: trần 300 như cũ
    assert len(f2["fetched"]) == 250


# ------------------------------------------------------------------ 9. màn hình
def test_botlike_linked_wallet_collapsed_to_one_red_line():
    now = 1760500000
    rows = [dict(_row("96kv" + "x" * 40, f"s{i}", mint=f"M{i % 15}", t=now - 100 - i), strong=True) for i in range(64)]
    rows.append(dict(_row("U" * 44, "u1", t=now - 50), origin=""))
    rows.append(_row("OLD" + "o" * 41, "o1", t=now - 80 * 3600))
    lines = al.alert_screen_lines(rows, now=now)
    bot = [ln for ln in lines if "giống bot, có nối dev" in ln]
    assert len(bot) == 1 and bot[0].startswith("  [ĐỎ · MẠNH · giống bot") and "64 lệnh mua sớm trên 15 token" in bot[0]
    assert any("(không nối ví dev)" in ln for ln in lines)
    i = next(k for k, ln in enumerate(lines) if "giao dịch cũ (>72h)" in ln)
    assert any("OLD" in ln for ln in lines[i:])


# ------------------------------------------------------------------ 12. L-1 / L-2
def test_l2_ever_bot_persists_after_label_expires():
    conn = _mem()
    conn.execute("INSERT INTO ever_bot VALUES (?,?,?)", ("B1", 1.0, 1.0))
    assert conn.execute("SELECT COUNT(*) FROM bot_wallets").fetchone()[0] == 0
    assert {a for (a,) in conn.execute("SELECT address FROM ever_bot")} == {"B1"}
    src = (ROOT / "tracer" / "alerts.py").read_text(encoding="utf-8")
    assert 'SELECT address FROM ever_bot' in src and 'g.setdefault("src", {})' in src


def test_version():
    from tracer import __version__
    assert tuple(int(x) for x in __version__.split(".")) >= (20, 8, 1)


# ------------------------------------------------------------------ v20.8.1
FIX = Path(__file__).resolve().parent / "fixtures" / "flag_rules_root_run15.json"


def _flat(d, pre=""):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flat(v, pre + k + "."))
        else:
            out[pre + k] = v
    return out


def test_m1_migration_on_real_run15_file_changes_only_idle_and_version(tmp_path):
    p = tmp_path / "flag_rules.json"
    p.write_bytes(FIX.read_bytes())
    before = _flat(json.loads(FIX.read_text(encoding="utf-8-sig")))
    r = fl.migrate_rules_file(p, log=lambda *a: None, now="T")
    after = _flat(json.loads(p.read_text(encoding="utf-8")))
    changed = {k for k in set(before) | set(after) if before.get(k, "<none>") != after.get(k, "<none>")}
    assert changed <= {"reactivated.idle_days", "_phien_ban", "reactivated.level_alone"}
    assert {"reactivated.idle_days", "_phien_ban"} <= changed
    assert after["reactivated.idle_days"] == 90 and after["_phien_ban"] == 2
    assert after["reactivated.level"] == before["reactivated.level"]
    assert after.get("alerts.levels.reactivated") == before.get("alerts.levels.reactivated")
    assert after["map.prev_keep_runs"] == 0
    d = json.loads(p.read_text(encoding="utf-8"))
    for sec in ("rpc", "budget", "credit_weights", "groups", "run_cache"):
        assert sec not in d, sec
    assert (tmp_path / "flag_rules.json.bak_v1_T").read_bytes() == FIX.read_bytes()
    txt = p.read_text(encoding="utf-8")
    assert not fl.migrate_rules_file(p, log=lambda *a: None)["changed"] and p.read_text(encoding="utf-8") == txt
    assert r["changed"] and r["defaults"]


def test_pytest_never_migrates_real_rules_file():
    import os
    assert os.environ.get("DEV_TRACER_NO_MIGRATE") == "1"


def test_l2_queue_cap_wallets_are_reopened(tmp_path):
    seed = A(0)
    f = tmp_path / "data.json"
    f.write_text(json.dumps({"nodes": [{"id": A(1), "type": "wallet", "stop_reason": "queue_cap", "vol_in": 1.0}]}),
                 encoding="utf-8")
    assert [x[0] for x in tr.frozen_frontier(f, seed, None)[0]] == [A(1)]
    src = (ROOT / "trace.py").read_text(encoding="utf-8")
    assert 'int(a.queue_cap) - len((resume or {}).get("queue") or [])' in src


def test_l4_big_file_scanned_in_chunks_and_honest_reasons(tmp_path):
    big = tmp_path / "data.json"
    with big.open("w", encoding="utf-8") as fh:
        fh.write('{"x": "' + "a" * 9_000_000 + '"}')
    assert sf.scan_reason(big) == ""  # 9 MB, không có key -> đưa vào (trước: >20 MB bị coi là 'giống key')
    assert sf.scan_reason(big, max_bytes=1000).startswith("quá lớn")
    edge = tmp_path / "edge.txt"
    edge.write_text("b" * (4_000_000 - 5) + "api-key=" + "Q" * 30, encoding="utf-8")  # key nằm vắt qua 2 khúc
    assert sf.scan_reason(edge) == "có chuỗi giống key"
    meta = tmp_path / "meta.csv"
    meta.write_text("uri,https://example.com/data/" + FAKE_KEY + "\n", encoding="utf-8")
    assert sf.scan_reason(meta) == ""  # URI metadata token chứa UUID không phải key
    env_like = tmp_path / "x.txt"
    env_like.write_text('"apiKey": "' + FAKE_KEY + '"', encoding="utf-8")
    assert sf.scan_reason(env_like) == "có chuỗi giống key"


def test_l5_db_in_output_warned(tmp_path):
    out = tmp_path / "output"
    (out / "data").mkdir(parents=True)
    (out / "data" / "cache.db").write_bytes(b"x")
    msgs = []
    sf.env_guard(out, log=msgs.append)
    assert any("*.db" in m and "data/cache.db" in m for m in msgs)


def test_l6_split_recipient_outside_map_counts_as_linked():
    conn = _mem()
    w = A(1, "S")
    chk = al.AlertChecker(conn, None, al.alert_rules({}), {"nodes": {}, "splits": [{"seed": Z, "sender": Z, "dsts": [w]}]},
                          None, {Z: {"label": "Z"}}, log=lambda *x: None)
    assert chk._linked(w) and not chk._linked(A(2, "S"))
