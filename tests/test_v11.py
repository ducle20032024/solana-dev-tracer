"""v11: quét holder token với RPC giả (không gọi mạng)."""
import base64
import csv
import json
import sqlite3


from tracer import holders as H
from tracer.labels import Label, LabelBook

NOW = 1791800000
MINT_B = bytes([99] * 32)


def addr(i):
    return H.b58encode(bytes([i + 1]) * 32)


MINT = H.b58encode(MINT_B)
DEV, HOP1, NEW, POOL, C1, C2, X, U, CEXW, POOLPROG = (addr(i) for i in range(1, 11))


def ta(o):
    return "TA" + o[2:]


def tx(owner, tok_pre, tok_post, sol_pre, sol_post, other=None, other_pre=0, other_post=0):
    keys = [owner] + ([other] if other else [])
    return {"meta": {"preBalances": [sol_pre] + ([other_pre] if other else []),
                     "postBalances": [sol_post] + ([other_post] if other else []),
                     "preTokenBalances": [{"mint": MINT, "owner": owner, "uiTokenAmount": {"uiAmountString": str(tok_pre)}}],
                     "postTokenBalances": [{"mint": MINT, "owner": owner, "uiTokenAmount": {"uiAmountString": str(tok_post)}}]},
            "transaction": {"message": {"accountKeys": [{"pubkey": k} for k in keys]}}}


def fund_tx(dst, src):
    return {"meta": {"preBalances": [0, 10 ** 10], "postBalances": [10 ** 9, 9 * 10 ** 9],
                     "preTokenBalances": [], "postTokenBalances": []},
            "transaction": {"message": {"accountKeys": [{"pubkey": dst}, {"pubkey": src}]}}}


class FakeRpc:
    def __init__(self, gpa_fail=False):
        self.gpa_fail = gpa_fail
        self.calls = []
        bal = {DEV: 100, HOP1: 200, NEW: 50, POOL: 300, C1: 40, C2: 30, U: 20, CEXW: 60}
        self.bal = bal
        self.txs = {
            "s_hop_sell": tx(HOP1, 250, 200, 10 ** 9, 2 * 10 ** 9),        # HOP1 xả 50, nhận 1 SOL
            "s_new_buy": tx(NEW, 30, 50, 2 * 10 ** 9, 10 ** 9),            # NEW gom 20
            "s_c1_buy": tx(C1, 0, 40, 3 * 10 ** 9, 10 ** 9),
            "s_c2_buy": tx(C2, 0, 30, 3 * 10 ** 9, 10 ** 9),
            "s_old": tx(U, 0, 20, 10 ** 9, 0),                              # ngoài cửa sổ
            "f_new": fund_tx(NEW, HOP1), "f_c1": fund_tx(C1, X), "f_c2": fund_tx(C2, X), "f_u": fund_tx(U, addr(40)),
        }
        self.sigs = {ta(HOP1): [("s_hop_sell", NOW - 3600)], ta(NEW): [("s_new_buy", NOW - 600)],
                     ta(C1): [("s_c1_buy", NOW - 500)], ta(C2): [("s_c2_buy", NOW - 400)], ta(U): [("s_old", NOW - 5 * 86400)],
                     NEW: [("x", NOW), ("f_new", NOW - 9e5)], C1: [("f_c1", NOW - 9e5)], C2: [("f_c2", NOW - 9e5)],
                     U: [("f_u", NOW - 9e5)]}

    def call(self, method, params):
        self.calls.append(method)
        if method == "getTokenSupply":
            return {"value": {"decimals": 6, "uiAmountString": "1000"}}
        if method == "getAccountInfo":
            return {"value": {"owner": H.TOKEN_PROGRAM}}
        if method == "getAsset":
            return {"content": {"metadata": {"symbol": "EXAMPLEC", "name": "EXAMPLEC"}}}
        if method == "getProgramAccounts":
            if self.gpa_fail:
                raise RuntimeError("too big")
            out = []
            for o, b in self.bal.items():
                raw = H_b58decode(o) + int(b * 10 ** 6).to_bytes(8, "little")
                out.append({"pubkey": ta(o), "account": {"data": [base64.b64encode(raw).decode(), "base64"]}})
            return out
        if method == "getTokenAccounts":
            items = [{"address": ta(o), "owner": o, "amount": b * 10 ** 6} for o, b in self.bal.items()]
            return {"token_accounts": items}
        if method == "getTokenLargestAccounts":
            return {"value": [{"address": ta(POOL), "uiAmount": 300}]}
        if method == "getMultipleAccounts":
            return {"value": [({"owner": POOLPROG} if a == POOL else {"owner": H.SYSTEM}) for a in params[0]]}
        raise AssertionError(method)

    def get_signatures(self, a, limit=1000, **k):
        return [{"signature": s, "blockTime": t, "err": None} for s, t in self.sigs.get(a, [])]

    def get_transactions(self, sigs):
        return [self.txs.get(s) for s in sigs]


def H_b58decode(s):
    n = 0
    for c in s:
        n = n * 58 + H.B58.index(c)
    b = n.to_bytes(32, "big")
    return b


def _net():
    return {"nodes": {HOP1: {"seeds": [DEV], "path": [DEV, HOP1], "type": "wallet"}}, "splits": []}


def _scan(**kw):
    labels = LabelBook({CEXW: Label("Binance 1", "cex", "Binance")}, {})
    conn = sqlite3.connect(":memory:")
    return H.scan(FakeRpc(**kw), MINT, _net(), {DEV: {"label": "EXAMPLEC"}}, labels, conn, {}, now=NOW, log=lambda *a: None), conn


def test_b58_roundtrip():
    assert H_b58decode(addr(3)) == bytes([4]) * 32 and len(MINT) >= 32


def test_scan_links_excludes_and_flows():
    res, conn = _scan()
    by = {h["owner"]: h for h in res["holders"]}
    assert by[POOL]["exclude"].startswith("LP") and by[CEXW]["exclude"].startswith("sàn CEX")
    assert by[DEV]["link"] == "dev" and by[HOP1]["link"] == "hop" and by[HOP1]["hop"] == 1
    assert by[NEW]["link"] == "funder" and by[NEW]["path"] == [DEV, HOP1, NEW] and by[NEW]["hop"] == 2
    assert by[HOP1]["verdict"] == "xả" and abs(by[HOP1]["flow"]["sell"] - 50) < 1e-9 and abs(by[HOP1]["flow"]["sol_recv"] - 1) < 1e-9
    assert by[NEW]["verdict"] == "gom" and by[U]["verdict"] == "giữ"  # giao dịch cũ ngoài cửa sổ 24h
    d = res["dev"][DEV]
    assert d["n"] == 3 and abs(d["pct"] - 35.0) < 1e-6 and abs(d["net_pct"] - (-3.0)) < 1e-6 and d["verdict"] == "nhóm đang xả"
    assert res["meta"]["symbol"] == "EXAMPLEC" and res["source"] == "getProgramAccounts"
    assert conn.execute("SELECT funder FROM holder_funder WHERE addr=?", (C1,)).fetchone()[0] == X


def test_any_token_funder_clusters_without_dev_maps():
    labels = LabelBook({}, {})
    res = H.scan(FakeRpc(), MINT, {"nodes": {}, "splits": []}, {}, labels, sqlite3.connect(":memory:"), {}, now=NOW,
                 log=lambda *a: None)
    assert not res["dev"]
    cl = {c["funder"]: c for c in res["clusters"]}
    assert X in cl and {h["owner"] for h in cl[X]["members"]} == {C1, C2} and cl[X]["summary"]["verdict"] == "nhóm đang gom"
    assert HOP1 not in cl  # NEW được HOP1 cấp tiền nhưng chỉ 1 ví -> không phải cụm
    txt = H.summary_text(res)
    assert "Không holder nào nối" in txt and "Nhóm ví" in txt and "KHÔNG phải lời khuyên" in txt


def test_fallback_to_das_when_gpa_fails():
    res, _ = _scan(gpa_fail=True)
    assert res["source"].startswith("Helius getTokenAccounts") and len(res["holders"]) == 8


def test_budget_respected(monkeypatch):
    t = iter(range(0, 10 ** 6, 400))
    monkeypatch.setattr(H.time, "time", lambda: next(t))
    res = H.scan(FakeRpc(), MINT, _net(), {DEV: {"label": "EXAMPLEC"}}, None, None, {"holders": {"budget_min": 10}}, now=NOW,
                 log=lambda *a: None)
    assert res["flows_done"] < res["flows_planned"]


def test_outputs_csv_txt_html(tmp_path):
    res, _ = _scan()
    p = H.write_outputs(res, tmp_path)
    assert p["dir"] == tmp_path / "holders" / "EXAMPLEC"
    rows = list(csv.DictReader(p["csv"].read_text(encoding="utf-8-sig").splitlines()))
    assert len(rows) == 8 and rows[0]["vi"] == POOL and rows[0]["loai_tru"]
    h = p["html"].read_text(encoding="utf-8")
    assert "gmgn.ai/sol/address/" in h and "solscan.io/account/" in h and "Dev EXAMPLEC" in h and "vis.Network" in h
    assert "nhóm đang xả" in p["txt"].read_text(encoding="utf-8").lower() or "NHÓM ĐANG XẢ" in p["txt"].read_text(encoding="utf-8")


def test_rpc_whitelist_has_holder_methods_and_blocks_writes():
    from tracer.rpc import READ_ONLY_METHODS
    assert {"getTokenSupply", "getTokenLargestAccounts", "getProgramAccounts", "getTokenAccounts"} <= READ_ONLY_METHODS
    assert "sendTransaction" not in READ_ONLY_METHODS


def test_trace_option3_writes_run_log(tmp_path, monkeypatch):
    import trace as tr
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(tr, "DATA_DIR", data)
    monkeypatch.setattr(tr, "ensure_user_files", lambda *a, **k: [])
    monkeypatch.setattr(tr, "SolanaRpc", lambda *a, **k: FakeRpc())
    monkeypatch.setattr(tr, "load_rpc_chain", lambda **k: [])
    wl = tmp_path / "dev.json"
    wl.write_text(json.dumps({DEV: {"label": "EXAMPLEC"}}), encoding="utf-8")
    out = tmp_path / "out"
    rc = tr.main(["--holders", MINT, "--hours", "24", "--menu-choice", "3", "--wallets", str(wl), "--out", str(out), "--watch-list", str(tmp_path / "watch.txt")])
    assert rc == 0 and list((out / "holders" / "EXAMPLEC").glob("*.html"))
    rows = list(csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))
    assert len(rows) == 1 and rows[0]["lua_chon"] == "3" and rows[0]["trang_thai"] == "ok" and "holder EXAMPLEC" in rows[0]["ghi_chu"]


def test_invalid_ca():
    import trace as tr
    assert tr.run_holders(type("A", (), {"holders": "abc", "offline": False})(), None, {}) == 2


def test_run_bat_has_option3():
    from pathlib import Path
    b = (Path(__file__).resolve().parents[1] / "run.bat").read_bytes()
    assert b"\r\n" in b and b'--holders "%CA%"' in b and b'"%CHON%"=="3"' in b
