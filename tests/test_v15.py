"""v15: sửa 20 mục sau rà soát nội bộ – kiểm thử offline."""
import csv
import json
import sqlite3
from pathlib import Path

from tracer import alerts as A
from tracer import holders as H
from tracer import txutil as TU
from tracer.flags import (DEFAULT_RULES, HOLDER_BEGIN, load_watch, update_holder_watch, update_watch, watch_entries)
from tracer.labels import LabelBook

import test_v11 as T
from test_v14 import _bal, sample_router_buy_like

NOW, MINT = T.NOW, T.MINT


# ---------- 1 + 9: mua qua bot/router trong lựa chọn 2 (module chung txutil) ----------
def test_alerts_router_buy_65_shape():
    """#65 (mẫu): router ký + trả phí, token từ nhiều pool, WSOL pool tăng – trước v15 buys=[]."""
    t = sample_router_buy_like(T.C1, T.addr(91), (T.POOL, T.addr(90)))
    t["blockTime"] = NOW
    r = A.analyze_tx(t, T.C1)
    assert [m for m, _ in r["buys"]] == [MINT] and r["router_buys"] == [MINT]
    assert abs(dict(r["buys"])[MINT] - 35.07) < 0.01


def test_alerts_router_buy_19_shape_gas_relayer():
    """#19 (mẫu): Jupiter, ví KHÔNG trả phí (gas relayer ký trước), ví cùng ký; pool trả token, WSOL pool tăng 238."""
    w, relayer, pool = T.C2, T.addr(92), T.addr(93)
    t = {"blockTime": NOW,
         "meta": {"preBalances": [10 ** 9, 10 ** 9, 0], "postBalances": [10 ** 9 - 5000, 10 ** 9, 0],
                  "preTokenBalances": [_bal(MINT, pool, 10 ** 6), _bal(H.WSOL, pool, 500), _bal(H.WSOL, w, 238)],
                  "postTokenBalances": [_bal(MINT, pool, 535000), _bal(MINT, w, 465000), _bal(H.WSOL, pool, 738), _bal(H.WSOL, w, 0)],
                  "logMessages": ["Program JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4 invoke [1]"]},
         "transaction": {"message": {"accountKeys": [{"pubkey": relayer, "signer": True}, {"pubkey": w, "signer": True},
                                                     {"pubkey": pool, "signer": False}]}}}
    r = A.analyze_tx(t, w)
    assert MINT in dict(r["buys"]) and abs(dict(r["buys"])[MINT] - 238) < 1e-6
    # biến thể: SOL do relayer/router trả (ví không mất WSOL) -> vẫn là MUA qua router, SOL = WSOL pool nhận
    t3 = json.loads(json.dumps(t))
    t3["meta"]["preTokenBalances"] = [_bal(MINT, pool, 10 ** 6), _bal(H.WSOL, pool, 500)]
    t3["meta"]["postTokenBalances"] = [_bal(MINT, pool, 535000), _bal(MINT, w, 465000), _bal(H.WSOL, pool, 738)]
    r3 = A.analyze_tx(t3, w)
    assert r3.get("router_buys") == [MINT] and abs(dict(r3["buys"])[MINT] - 238) < 1e-6
    # ví nhận token từ ví thường (không có WSOL ngược chiều) -> KHÔNG phải mua
    t2 = json.loads(json.dumps(t))
    t2["meta"]["preTokenBalances"] = [_bal(MINT, pool, 10 ** 6)]
    t2["meta"]["postTokenBalances"] = [_bal(MINT, pool, 535000), _bal(MINT, w, 465000)]
    assert A.analyze_tx(t2, w)["buys"] == []


def test_safer_pool_rule_signer_and_price():
    w, other = T.C1, T.addr(94)
    t = {"meta": {"preBalances": [0, 0], "postBalances": [0, 0],
                  "preTokenBalances": [_bal(MINT, other, 100), _bal(H.WSOL, other, 0), _bal(H.WSOL, w, 1)],
                  "postTokenBalances": [_bal(MINT, other, 0), _bal(MINT, w, 100), _bal(H.WSOL, other, 1), _bal(H.WSOL, w, 0)]},
         "transaction": {"message": {"accountKeys": [{"pubkey": w, "signer": True}, {"pubkey": other, "signer": True}]}}}
    assert TU.router_trade(t, MINT, w)[0] == 0  # đối tác ký giao dịch = OTC giữa 2 người, không phải pool
    t["transaction"]["message"]["accountKeys"][1]["signer"] = False
    assert TU.router_trade(t, MINT, w)[0] > 0
    # giá lệch > 5 lần giá pool -> không coi là pool (1 SOL / 100 token = 10000 SOL / 1 triệu; pool 10)
    assert TU.router_trade(t, MINT, w, pool_price=10.0)[0] == 0


def test_shared_helpers_deduped():
    assert A._keys is TU.keys_with_signer and H.token_delta is TU.token_delta and H.WSOL == TU.WSOL


# ---------- 2 + 3: dịch vụ tự phát hiện dùng chung, 1 ngưỡng ----------
def test_labelbook_loads_detected_services(tmp_path):
    c = sqlite3.connect(tmp_path / "cache.db")
    c.executescript(H.SCHEMA)
    c.execute("INSERT INTO funder_kind VALUES (?,?,?,?)", (T.X, "service", "ví phát tiền hàng loạt", 1))
    c.execute("INSERT INTO funder_kind VALUES (?,?,?,?)", (T.U, "wallet", "", 1))
    c.commit(); c.close()
    lb = LabelBook.load(tmp_path)
    assert lb.get(T.X).type == "service" and lb.get(T.U) is None
    assert LabelBook.load(tmp_path / "khong_co")  # không có db -> không lỗi


def test_single_service_threshold():
    assert DEFAULT_RULES["services"]["min_tx_per_day"] == 2000
    ex = json.loads((T.ROOT / "flag_rules.example.json").read_text(encoding="utf-8")) if hasattr(T, "ROOT") else None
    import trace as tr
    assert tr.parse_args([]).service_tx_per_day is None
    rpc = T.FakeRpc()
    res = H.scan(rpc, MINT, T._net(), {T.DEV: {"label": "EXAMPLEC"}}, None, None, {"services": {"min_tx_per_day": 123}},
                 now=NOW, log=lambda *a: None)
    assert res["cfg"]["service_min_tx_per_day"] == 123
    assert ex is None or ex["services"]["min_tx_per_day"] == 2000


def test_example_rules_has_services():
    from pathlib import Path
    ex = json.loads((Path(__file__).resolve().parents[1] / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["services"]["min_tx_per_day"] == 2000 and "service_min_tx_per_day" not in ex["holders"]
    assert ex["holders"]["watch_days"] == 7 and ex["holders"]["keep_scans"] == 30


# ---------- 4: sqlite chờ khoá + WAL ----------
def test_open_db_wal(tmp_path):
    from tracer.db import open_db
    from tracer.cache import Cache
    c = open_db(tmp_path / "x.db")
    assert c.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000
    c.close()
    k = Cache(tmp_path / "c.db")
    assert k.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


# ---------- 7: Ctrl+C -> vẫn ghi kết quả, đánh dấu chưa đủ ----------
def test_ctrl_c_partial_outputs(tmp_path, monkeypatch):
    real = H.wallet_flow
    n = {"i": 0}

    def flaky(*a, **k):
        n["i"] += 1
        if n["i"] == 3:
            raise KeyboardInterrupt
        return real(*a, **k)
    monkeypatch.setattr(H, "wallet_flow", flaky)
    res = H.scan(T.FakeRpc(), MINT, T._net(), {T.DEV: {"label": "EXAMPLEC"}}, None, sqlite3.connect(":memory:"), {},
                 now=NOW, log=lambda *a: None)
    assert res["interrupted"] and res["flows_done"] == 2
    p = H.write_outputs(res, tmp_path)
    assert "CHƯA ĐỦ" in p["txt"].read_text(encoding="utf-8") and p["csv"].exists() and p["html"].exists()


def test_ctrl_c_during_funder_lookup(monkeypatch):
    def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(H, "first_funder", boom)
    res = H.scan(T.FakeRpc(), MINT, T._net(), {T.DEV: {"label": "EXAMPLEC"}}, None, None, {}, now=NOW, log=lambda *a: None)
    assert res["interrupted"] and res["flows_done"] == 0


# ---------- 6: khối watch.txt riêng cho quét holder, tự hết hạn ----------
def test_holder_watch_block_expiry_and_preserve(tmp_path):
    p = tmp_path / "watch.txt"
    p.write_text(f"# ví tay\n{T.U}  # tay\n", encoding="utf-8")
    update_watch(p, {T.HOP1: {"level": "red", "reason": "đỏ"}})
    update_holder_watch(p, {T.C1: "holder EXAMPLEC #3 Nhóm ví X đang gom"}, days=7, now=NOW)
    txt = p.read_text(encoding="utf-8")
    assert HOLDER_BEGIN in txt and T.U in txt and T.HOP1 in txt and "hết hạn" in txt
    assert {T.U, T.HOP1, T.C1} <= load_watch(p, now=NOW)
    later = NOW + 8 * 86400
    assert T.C1 not in load_watch(p, now=later) and T.U in load_watch(p, now=later)
    update_watch(p, {})  # lựa chọn 1/2 ghi lại khối cờ đỏ -> giữ khối holder
    assert T.C1 in watch_entries(p, NOW)
    update_holder_watch(p, {T.C2: "holder EXAMPLEC #4"}, days=7, now=later)  # dòng cũ hết hạn bị dọn
    e = watch_entries(p, later)
    assert T.C2 in e and T.C1 not in p.read_text(encoding="utf-8") and T.U in e


def test_watch_picks_from_scan():
    res, _ = T._scan()
    picks = H.watch_picks(res)
    assert T.NEW in picks and "nối ví dev" in picks[T.NEW] and T.POOL not in picks and T.HOP1 not in picks  # HOP1 đang xả
    fake = {"meta": {"symbol": "EXAMPLEC", "mint": MINT}, "clusters": [{"id": "Nhóm ví X", "summary": {"verdict": "gom"}}],
            "holders": [{"owner": T.C1, "rank": 3, "cluster": "Nhóm ví X"}, {"owner": T.C2, "rank": 4, "cosign_holders": ["#3"]},
                        {"owner": T.U, "rank": 5, "link": "hop", "strength": "yếu", "verdict": "gom"}]}
    p = H.watch_picks(fake)
    assert "đang gom" in p[T.C1] and "cùng ký" in p[T.C2] and T.U not in p


def test_build_watch_skips_expired(tmp_path):
    p = tmp_path / "watch.txt"
    p.write_text(f"{T.C1}  # holder X · hết hạn 2020-01-01\n{T.C2}  # tay\n", encoding="utf-8")
    w = A.build_watch([T.DEV], tmp_path / "none.csv", p, {}, {"nodes": {}, "splits": []}, None, now=NOW)
    assert T.C2 in w and T.C1 not in w


# ---------- 5: dùng lại ví cấp tiền đã biết trong cache bản đồ ----------
def test_first_funder_reuses_cached_transfers():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE transfers (sig TEXT, ix TEXT, src TEXT, dst TEXT, amount REAL, asset TEXT, block_time INTEGER)")
    c.executemany("INSERT INTO transfers VALUES (?,?,?,?,?,?,?)",
                  [("a", "0", T.addr(50), T.C1, 2.0, "SOL", 200), ("b", "0", T.addr(51), T.C1, 1.0, "SOL", 100),
                   ("c", "0", T.addr(52), T.C1, 9.0, "USDC", 50)])
    rpc = T.FakeRpc()
    f, ts = H.first_funder(rpc, T.C1, c, NOW)
    assert (f, ts) == (T.addr(51), 100) and rpc.calls == []


# ---------- 8: trạng thái run_log khi bỏ qua ----------
def test_run_log_skip_status(tmp_path, monkeypatch):
    import trace as tr
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    # v20.8.1 (L7): tự tạo dev_wallets.json (bản giải nén sạch chưa có file người dùng)
    wf = tmp_path / "dev_wallets.json"
    wf.write_text((Path(tr.__file__).resolve().parent / "dev_wallets.example.json").read_text(encoding="utf-8"),
                  encoding="utf-8")
    st = []
    for i, args in enumerate((["--holders", "abc"], ["--holders", MINT, "--offline"])):
        out = tmp_path / f"out{i}"
        assert tr.main(args + ["--menu-choice", "3", "--out", str(out), "--wallets", str(wf)]) == 2
        st += [r["trang_thai"] for r in csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines())]
    assert st == ["bỏ qua: CA không hợp lệ", "bỏ qua: cần RPC (offline)"]


# ---------- Windows ----------
def test_reserved_folder_names():
    assert H.safe_tag("CON", MINT) == f"CON_{MINT[:4]}" and H.safe_tag("com1", MINT).startswith("com1_")
    assert H.safe_tag("EXAMPLEC", MINT) == "EXAMPLEC" and H.safe_tag("🐱", MINT) == MINT[:4]


def test_safe_console_replaces_unencodable(monkeypatch):
    import io
    import sys
    import trace as tr
    raw = io.BytesIO()
    st = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", st)
    tr.safe_console()
    print("🟢 gom")
    sys.stdout.flush()
    assert "gom" in raw.getvalue().decode("utf-8", "replace")


def test_run_bat_quotes_ca_and_run_sh_loops():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    b = (root / "run.bat").read_bytes()
    assert b'--holders "%CA%"' in b and b"\r\n" in b
    s = (root / "run.sh").read_text(encoding="utf-8")
    assert "while true" in s and "0|q|Q) exit 0" in s and '"$ca"' in s


# ---------- dọn dẹp ----------
def test_holder_html_lib_copied_next_to_html(tmp_path):
    res, _ = T._scan()
    p = H.write_outputs(res, tmp_path)
    assert (p["dir"] / "vis-network.min.js").exists() and (tmp_path / "holders" / "vis-network.min.js").exists()
    html = p["html"].read_text(encoding="utf-8")
    assert '<script src="vis-network.min.js">' in html and "../vis-network.min.js" in html


def test_snapshots_trimmed():
    c = sqlite3.connect(":memory:")
    hs = [{"owner": T.C1, "amount": 1.0, "rank": 1}]
    for i in range(35):
        H.save_snapshot(c, MINT, 1000 + i, 1e6, 1, hs, keep=30)
    assert c.execute("SELECT COUNT(*) FROM holder_scan").fetchone()[0] == 30
    assert c.execute("SELECT MIN(ts) FROM holder_snap").fetchone()[0] == 1005


def test_credit_weights():
    from tracer import rpc as R
    assert R.CREDIT_WEIGHT["getProgramAccounts"] == 10 and R.ENHANCED_CREDIT == 100

    class Fake(R.SolanaRpc if hasattr(R, "SolanaRpc") else object):
        pass
    r = object.__new__(R.SolanaRpc)
    r.credits, r.calls, r.enh_calls = 0, 0, 0
    r._post = lambda payload, cost=1: {"result": []}
    before = R.credit_total()
    R._ALL_RPC.append(r)
    try:
        r.call("getProgramAccounts", [MINT])
        r.call("getAccountInfo", [MINT])
        assert R.credit_total() - before == 11
    finally:
        R._ALL_RPC.remove(r)


def test_unused_params_removed():
    import inspect
    assert "cap" not in inspect.signature(H.fetch_holders).parameters
    assert "cap" not in inspect.signature(H.group_by_owner).parameters
    assert "min_size" not in inspect.signature(H.funder_clusters).parameters


def test_run_clear_once():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "trace.py").read_text(encoding="utf-8")
    assert src.count("RUN.clear()") == 1
