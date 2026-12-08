from tracer.cache import Cache
from tracer.config import RpcConfig
from tracer.fetcher import Fetcher
from tracer.parser import ParsedTx, Transfer
from helpers import A, B, SYS, make_tx, sys_transfer


class FakeRpc:
    """RPC giả: lịch sử chữ ký của A có thể 'mọc thêm' giữa hai lần chạy."""
    def __init__(self, history):
        self.history = history  # mới nhất trước
        self.cfg = RpcConfig(url="x", kind="public", rps=100, workers=1, batch_size=5)
        self.sig_calls = []
        self.tx_calls = []

    def get_signatures(self, address, before=None, until=None, limit=1000):
        self.sig_calls.append((before, until))
        h = self.history
        start = h.index(before) + 1 if before else 0
        end = h.index(until) if until else len(h)
        return [{"signature": s, "slot": 1000 - i, "blockTime": 1700000000 + (1000 - i), "err": None}
                for i, s in enumerate(h) if start <= i < end][:limit]

    def get_transactions(self, sigs):
        self.tx_calls.extend(sigs)
        return [make_tx(s, [sys_transfer(B, A, 10**9)], keys=[B, A, SYS]) for s in sigs]


def test_incremental_fetch_only_new(tmp_path):
    cache = Cache(tmp_path / "c.db")
    rpc = FakeRpc(["s3", "s2", "s1"])
    f = Fetcher(rpc, cache, max_sigs=100, max_txs=100, log=lambda *x: None)
    f.ensure(A, is_seed=True)
    assert sorted(rpc.tx_calls) == ["s1", "s2", "s3"]
    assert len(cache.transfers_for(A)) == 3

    # lần chạy sau: có thêm 2 giao dịch mới
    rpc.history = ["s5", "s4", "s3", "s2", "s1"]
    rpc.tx_calls.clear()
    f2 = Fetcher(rpc, cache, max_sigs=100, max_txs=100, resync_hours_seed=0, log=lambda *x: None)
    f2.ensure(A, is_seed=True)
    assert sorted(rpc.tx_calls) == ["s4", "s5"], "chỉ tải giao dịch mới"
    assert rpc.sig_calls[-1][1] == "s3" or ("s3" in [c[1] for c in rpc.sig_calls])
    assert cache.get_sync(A)["newest_sig"] == "s5"

    # không có gì mới -> không tải giao dịch nào
    rpc.tx_calls.clear()
    Fetcher(rpc, cache, max_sigs=100, max_txs=100, resync_hours_seed=0, log=lambda *x: None).ensure(A, is_seed=True)
    assert rpc.tx_calls == []
    cache.close()


def test_non_seed_not_resynced_within_window(tmp_path):
    cache = Cache(tmp_path / "c.db")
    rpc = FakeRpc(["s2", "s1"])
    Fetcher(rpc, cache, resync_hours=12, log=lambda *x: None).ensure(B)
    n = len(rpc.sig_calls)
    Fetcher(rpc, cache, resync_hours=12, log=lambda *x: None).ensure(B)
    assert len(rpc.sig_calls) == n, "ví trung gian vừa cập nhật thì không gọi lại RPC"
    Fetcher(rpc, cache, resync_hours=12, refresh=True, log=lambda *x: None).ensure(B)
    assert len(rpc.sig_calls) > n, "--refresh phải quét lại"
    cache.close()


def test_max_txs_prefers_oldest_and_newest(tmp_path):
    cache = Cache(tmp_path / "c.db")
    hist = [f"s{i}" for i in range(20, 0, -1)]  # s20 mới nhất ... s1 cũ nhất
    rpc = FakeRpc(hist)
    Fetcher(rpc, cache, max_sigs=100, max_txs=4, seed_multiplier=1, log=lambda *x: None).ensure(A)
    assert sorted(rpc.tx_calls) == sorted(["s1", "s2", "s19", "s20"])
    cache.close()


def test_swap_transfers_excluded_from_query(tmp_path):
    cache = Cache(tmp_path / "c.db")
    cache.save_tx(ParsedTx("x1", 1, 1, False, True, "pump.fun", [Transfer("x1", "0", A, B, 1.0, "SOL", 1)]))
    cache.save_tx(ParsedTx("x2", 1, 1, False, False, "", [Transfer("x2", "0", A, B, 2.0, "SOL", 1)]))
    cache.commit()
    assert [t.sig for t in cache.transfers_for(A)] == ["x2"]
    cache.close()


def test_prefer_old_for_funder_wallets(tmp_path):
    cache = Cache(tmp_path / "c.db")
    hist = [f"s{i}" for i in range(20, 0, -1)]
    rpc = FakeRpc(hist)
    Fetcher(rpc, cache, max_sigs=100, max_txs=3, log=lambda *x: None).ensure(B, prefer="old")
    assert sorted(rpc.tx_calls) == ["s1", "s2", "s3"]
    cache.close()


def test_activity_from_cache_marks_capped_dense_wallet(tmp_path):
    cache = Cache(tmp_path / "c.db")
    sigs = [{"signature": f"s{i}", "slot": i, "blockTime": 1700000000 + i, "err": None} for i in range(50)]
    cache.save_sigs(B, sigs)
    cache.set_sync(B, "s49", 49, "s0", reached_end=False)
    act = cache.activity(B, max_sigs=50)
    assert act["capped"] and act["tx_per_day"] > 1000
    cache.set_sync(B, "s49", 49, "s0", reached_end=True)
    assert not cache.activity(B, max_sigs=50)["capped"]
    cache.close()
