"""v14: token đi thẳng từ/tới pool (ví không trả SOL – bot/router trả) = MUA/BÁN, SOL ước tính theo giá pool; sửa 'nguồn {}'."""
import sqlite3

from tracer import holders as H

import test_v11 as T
from test_v13 import _xfer_tx

NOW, MINT = T.NOW, T.MINT


def test_router_buy_and_sell_via_pool():
    rpc = T.FakeRpc()
    rpc.txs["rb"] = _xfer_tx(T.POOL, T.C1, 40)     # pool -> C1, C1 không trả SOL
    rpc.txs["rs"] = _xfer_tx(T.C2, T.POOL, 30)     # C2 -> pool
    rpc.sigs[T.ta(T.C1)] = [("rb", NOW - 100)]
    rpc.sigs[T.ta(T.C2)] = [("rs", NOW - 100)]
    f = H.wallet_flow(rpc, {"owner": T.C1, "token_accounts": [T.ta(T.C1)]}, MINT, NOW - 86400, now=NOW, days=1,
                      pool_price=500.0, pools=frozenset({T.POOL}))
    assert f["buy"] == 40 and f["router_buy"] == 40 and f["in"] == 0 and abs(f["sol_est_spent"] - 0.02) < 1e-9
    assert f["trade_net"] == 40 and f["sol_spent"] == 0
    g = H.wallet_flow(rpc, {"owner": T.C2, "token_accounts": [T.ta(T.C2)]}, MINT, NOW - 86400, now=NOW, days=1,
                      pool_price=500.0, pools=frozenset({T.POOL}))
    assert g["sell"] == 30 and g["router_sell"] == 30 and g["out"] == 0


def test_scan_uses_excluded_lp_as_pool_and_verdict_mua():
    rpc = T.FakeRpc()
    rpc.txs["rb"] = _xfer_tx(T.POOL, T.C1, 40)
    rpc.sigs[T.ta(T.C1)] = [("rb", NOW - 100)]
    res = H.scan(rpc, MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, sqlite3.connect(":memory:"), {}, now=NOW, log=lambda *a: None)
    c1 = next(h for h in res["holders"] if h["owner"] == T.C1)
    assert c1["verdict"] == "gom" and c1["flow"]["n_router"] == 1
    assert "qua bot/router" in H.wallet_sentence(c1, res)


def test_transfer_from_normal_wallet_still_transfer():
    rpc = T.FakeRpc()
    rpc.txs["x"] = _xfer_tx(T.U, T.C1, 40)
    rpc.sigs[T.ta(T.C1)] = [("x", NOW - 100)]
    f = H.wallet_flow(rpc, {"owner": T.C1, "token_accounts": [T.ta(T.C1)]}, MINT, NOW - 86400, now=NOW, days=1,
                      pool_price=500.0, pools=frozenset({T.POOL}))
    assert f["in"] == 40 and f["buy"] == 0


def test_summary_source_name_not_dict():
    res, _ = T._scan()
    txt = H.summary_text(res)
    assert "nguồn getProgramAccounts" in txt and "nguồn {" not in txt


def _bal(mint, owner, amt):
    return {"mint": mint, "owner": owner, "uiTokenAmount": {"uiAmountString": str(amt)}}


def sample_router_buy_like(owner, router, pools):
    """Dạng giao dịch mẫu #65: router ký + trả phí, token từ nhiều pool (1 pool ngoài danh sách),
    WSOL của các pool tăng (SOL do router trả), SOL của ví không đổi."""
    p1, p2 = pools
    pre = [_bal(MINT, owner, 0), _bal(MINT, p1, 1000), _bal(MINT, p2, 1000), _bal(H.WSOL, p1, 100), _bal(H.WSOL, p2, 100)]
    post = [_bal(MINT, owner, 84.8), _bal(MINT, p1, 959.4), _bal(MINT, p2, 955.8), _bal(H.WSOL, p1, 119.98), _bal(H.WSOL, p2, 115.09)]
    return {"meta": {"preBalances": [10 ** 9, 10 ** 9], "postBalances": [10 ** 9 - 9000, 10 ** 9], "preTokenBalances": pre,
                     "postTokenBalances": post},
            "transaction": {"message": {"accountKeys": [{"pubkey": router, "signer": True}, {"pubkey": owner, "signer": True}]}}}


def test_real_router_buy_multi_pool_sol_from_pool_wsol():
    rpc = T.FakeRpc()
    unknown_pool = T.addr(90)
    rpc.txs["r"] = sample_router_buy_like(T.C1, T.addr(91), (T.POOL, unknown_pool))
    rpc.sigs[T.ta(T.C1)] = [("r", NOW - 100)]
    f = H.wallet_flow(rpc, {"owner": T.C1, "token_accounts": [T.ta(T.C1)]}, MINT, NOW - 86400, now=NOW, days=1,
                      pool_price=0.0, pools=frozenset({T.POOL}))
    assert abs(f["router_buy"] - 84.8) < 1e-6 and abs(f["sol_est_spent"] - 35.07) < 0.01  # = WSOL hai pool nhận


def test_cosigner_holder_flagged():
    rpc = T.FakeRpc()
    t = _xfer_tx(T.C1, T.HOP1, 10)
    t["transaction"]["message"]["accountKeys"] = [{"pubkey": T.C1, "signer": True}, {"pubkey": T.HOP1, "signer": True}]
    rpc.txs["c"] = t
    rpc.sigs[T.ta(T.C1)] = [("c", NOW - 100)]
    res = H.scan(rpc, MINT, T._net(), {T.DEV: {"label": "EXAMPLE_C"}}, None, None, {}, now=NOW, log=lambda *a: None)
    c1 = next(h for h in res["holders"] if h["owner"] == T.C1)
    assert c1["cosign_holders"] and T.HOP1[:4] in c1["cosign_holders"][0] and "cùng ký" in H.wallet_sentence(c1, res)
