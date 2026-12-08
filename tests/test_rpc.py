import pytest

from tracer.config import RpcConfig
from tracer.rpc import RpcError, SolanaRpc


class Resp:
    def __init__(self, status, body, text=None):
        self.status_code, self._b = status, body
        self.text = text if text is not None else str(body)
        self.headers = {}

    def json(self):
        return self._b


def mk(seq, chain=None):
    chain = chain or [RpcConfig(url="https://primary/?api-key=SECRETKEY123", kind="helius", rps=1000,
                                workers=1, batch_size=1, secrets=["SECRETKEY123"]),
                      RpcConfig(url="https://public", kind="public", rps=1000, workers=1, batch_size=1)]
    rpc = SolanaRpc(chain, max_retries=3, log=lambda *x: None)
    calls = []

    def post(url, json=None, timeout=None):
        calls.append(url)
        return seq.pop(0)
    rpc.session.post = post
    rpc._backoff = lambda *a, **k: None
    return rpc, calls


def test_retries_on_429_then_succeeds():
    rpc, calls = mk([Resp(429, {}), Resp(200, {"jsonrpc": "2.0", "error": {"code": 429, "message": "Too many"}}),
                     Resp(200, {"jsonrpc": "2.0", "result": 5})])
    assert rpc.call("getSlot", []) == 5
    assert len(calls) == 3


def test_quota_exhausted_switches_to_fallback_and_hides_key(monkeypatch):
    import tracer.rpc as R
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    monkeypatch.setitem(R.RPC_POLICY, "quota_waits", 3)
    monkeypatch.setitem(R.RPC_POLICY, "stop_when_no_credit", 0)  # v19.1c: mặc định dừng; test này kiểm tra nhánh chuyển dự phòng
    rpc, calls = mk([Resp(429, {}, text="max usage reached")] * 4 + [Resp(200, {"jsonrpc": "2.0", "result": 7})])
    assert rpc.call("getSlot", []) == 7
    assert calls[-1] == "https://public"
    assert "SECRETKEY123" not in rpc._safe("error at https://primary/?api-key=SECRETKEY123")


def test_write_methods_blocked():
    rpc, _ = mk([])
    with pytest.raises(RpcError):
        rpc.call("sendTransaction", ["abc"])


def test_transient_max_usage_waits_and_stays_on_primary(monkeypatch):
    import tracer.rpc as R
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    rpc, calls = mk([Resp(429, {}, text="max usage reached"), Resp(200, {"jsonrpc": "2.0", "result": 7})])
    assert rpc.call("getSlot", []) == 7
    assert calls[-1] != "https://public", "hạn mức tạm thời -> chờ rồi thử lại Helius, không bỏ hẳn"
