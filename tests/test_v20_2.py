"""v20.2: hồi quy tốc độ ở lượt chạy đầu tiên của v20 (gói Helius FREE): vài lần 429 lẻ tẻ kéo tốc độ xuống 2 req/s
và không hồi lại. Giờ: 429 lẻ tẻ không giảm tốc, chỉ giảm khi dồn dập; hồi +1 req/s mỗi 15 giây; sàn 4 req/s.
Quỹ credit mặc định đủ cho một lượt cỡ v19.1c. Mọi đọc/ghi file văn bản có encoding (Windows cp1252)."""
import ast
import json
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from tracer import rpc as rp
from tracer.config import RpcConfig

ROOT = Path(__file__).resolve().parents[1]
V20_POLICY = {"slow_after_429s": 1.0, "min_rps": 2.0, "ramp_up_after_s": 30.0, "ramp_up_step": 0.1, "ramp_up_step_rps": 0.0}


@pytest.fixture(autouse=True)
def _iso():
    saved = list(rp._ALL_RPC)
    pol = dict(rp.RPC_POLICY)
    rp._ALL_RPC.clear()
    yield
    rp._ALL_RPC.clear()
    rp._ALL_RPC.extend(saved)
    rp.RPC_POLICY.clear()
    rp.RPC_POLICY.update(pol)


def _run(monkeypatch, hits, minutes=24.7, backoff=True):
    """Đồng hồ ảo: 1 luồng gửi request liên tục qua bộ giới hạn tốc độ thật (8 req/s như gói FREE); `hits` = các thời
    điểm Helius trả 429. Trả về (request thành công / giây, client, [(t, rps)])."""
    clock = [0.0]
    monkeypatch.setattr(rp.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rp.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + max(0.0, s)))
    monkeypatch.setattr(rp.random, "uniform", lambda a, b: (a + b) / 2)
    rp.reset_shared_limiters()  # v20.8: bộ giới hạn dùng chung cả tiến trình -> mỗi mô phỏng là một tiến trình mới
    r = rp.SolanaRpc(RpcConfig(url="https://mainnet.helius-rpc.com/?api-key=X", kind="helius", rps=8, workers=1,
                               batch_size=1, secrets=["X"]), log=lambda *a: None)
    lim, dur, ok, trace_ = r.limiter, minutes * 60, 0, []
    hits = sorted(hits)
    while clock[0] < dur:
        lim.wait(1)
        clock[0] += 0.01  # thời gian xử lý
        if hits and clock[0] >= hits[0]:
            hits.pop(0)
            r._on_429(lim)
            if backoff:
                r._backoff(0, None, lim)
            continue
        r._on_ok(lim)
        ok += 1
        trace_.append((clock[0], lim.rps))
    return ok / dur, r, trace_


def _scattered(n=16, minutes=24.7):
    dur = minutes * 60
    return [dur * (i + 0.5) / n for i in range(n)]  # như log thật: 'HTTP 429×16' rải trong 24,7 phút


def test_scattered_429s_keep_throughput_near_v19_1c(monkeypatch):
    tput, r, _ = _run(monkeypatch, _scattered())
    assert tput >= 0.95 * 8  # ~v19.1c (8 req/s, không tự giảm tốc)
    assert r.n_slowdowns == 0 and min(l_.rps for l_ in r.limiters.values()) == pytest.approx(8)


def test_old_v20_policy_reproduces_regression(monkeypatch):
    rp.RPC_POLICY.update(V20_POLICY)
    tput, r, _ = _run(monkeypatch, _scattered())
    assert r.n_slowdowns >= 10 and tput < 0.85 * 8  # ví dụ log: giảm tốc nhiều lần, chậm cả lượt


def test_clustered_small_groups_no_longer_floor_the_rate(monkeypatch):
    hits = [c * 370 + 30 + 2.5 * k for c in range(4) for k in range(4)]  # 4 cụm × 4 lần (nhiều luồng cùng bị 429)
    rp.RPC_POLICY.update({"slow_after_429s": 8.0, "slow_429_ratio": 0})  # chính sách v20.2 (v20.7 hạ ngưỡng còn 3)
    new, rn, _ = _run(monkeypatch, hits, backoff=False)
    rp.RPC_POLICY.update(V20_POLICY)
    old, ro, _ = _run(monkeypatch, hits, backoff=False)
    assert rn.n_slowdowns == 0 and new >= 0.97 * 8
    assert ro.min_rps_seen <= 3.5 and old < new  # chính sách v20 cũ tụt sâu như log thật (thấp nhất ~2 req/s)


def test_burst_slows_then_recovers_fast(monkeypatch):
    hits = [150.0] + [60 + 0.1 * k for k in range(12)]  # 12 lần 429 trong ~1 giây = quá tải thật
    tput, r, tr_ = _run(monkeypatch, hits, minutes=5)
    assert r.n_slowdowns >= 1
    low = min(v for _, v in tr_)
    assert 4 - 1e-9 <= low < 8  # không dưới sàn 4 req/s
    after = [v for t, v in tr_ if t > 150 + 75]  # hồi +1 req/s mỗi 15 giây -> về 8 trong ~1 phút
    assert after and after[0] == pytest.approx(8)
    assert tput >= 0.85 * 8


def test_hit_429_window_and_ramp_step_rps():
    lim = rp.RateLimiter(8)
    for _ in range(7):
        assert not lim.hit_429(8, 10, 0.75, 4)
    assert lim.hit_429(8, 10, 0.75, 4) and lim.rps == pytest.approx(6)
    for _ in range(30):
        for _ in range(8):
            lim.last_slow = 0
            lim.hit_429(8, 10, 0.75, 4)
    assert lim.rps == pytest.approx(4)  # sàn
    lim.last_429 = lim.last_slow = -100
    assert lim.ramp_up(15, 0.1, 1.0) and lim.rps == pytest.approx(5)


def test_new_rpc_defaults():
    from tracer.flags import load_rules
    r = load_rules(None)["rpc"]
    assert (r["min_rps"], r["ramp_up_after_s"], r["slow_after_429s"], r["slow_window_s"], r["ramp_up_step_rps"]) == (4, 15, 3, 10, 1)  # v20.7: 3
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))["rpc"]
    assert ex["min_rps"] == 4 and ex["slow_after_429s"] == 3 and ex["ramp_up_step_rps"] == 1


def test_default_budgets_fit_a_v19_1c_sized_run():
    """Số minh hoạ cho một lượt cỡ v19.1c (không phải số liệu đo được): bản đồ ≈ 24.000 credit;
    cảnh báo ≈ 4.000; holder ≈ 300 / CA. Enhanced = 100 credit/lần theo bảng giá Helius (đã kiểm tra)."""
    from tracer import alerts as al
    from tracer.flags import load_rules
    from tracer.holders import DEFAULT_HOLDERS
    r = load_rules(None)
    assert r["credit_weights"]["enhanced"] == 100 and r["credit_weights"]["getTransaction"] == 1
    map_c, alert_c, holder_c = 24000, 4000, 300
    assert r["budget"]["map_credit"] >= 1.5 * map_c
    assert al.alert_rules(r)["credit_budget"] >= 1.5 * alert_c
    assert int(r["holders"].get("credit_budget", DEFAULT_HOLDERS.get("credit_budget", 3000)) or 3000) >= 3 * holder_c
    assert r["budget"]["run_total_credit"] >= 1.5 * (map_c + alert_c + 2 * holder_c)
    ex = json.loads((ROOT / "flag_rules.example.json").read_text(encoding="utf-8"))
    assert ex["budget"]["map_credit"] == 50000 and ex["alerts"]["credit_budget"] == 12000


def test_prefetch_only_uses_idle_threads_and_reports():
    from tracer.fetcher import Fetcher
    f = object.__new__(Fetcher)
    f.prefetch_n, f.refresh, f.done, f.watch = 2, False, set(), set()
    f.resync_hours = f.resync_hours_watch = 24
    f.max_sigs = 100

    class C:
        def get_sync(self, a):
            return None
    f.cache = C()
    f._pre = {}
    f._pre_stop = threading.Event()

    class Ex:
        def submit(self, *a, **k):
            return Future()  # chưa xong = đang tải
    f._pre_ex = Ex()
    rp.PREFETCH.update(sent=0, used=0, dropped=0)
    assert f.prefetch(["a", "b", "c", "d"]) == 2  # chỉ 2 luồng -> không xếp hàng thêm
    running = Future()
    running.set_running_or_notify_cancel()
    f._pre = {"x": (None, running), "y": (None, Future())}
    assert f._evict_prefetch(0) == 1 and list(f._pre) == ["x"]  # mục ĐANG tải không bị bỏ
    assert rp.PREFETCH == {"sent": 2, "used": 0, "dropped": 1}
    rp._ALL_RPC.append(rp.SolanaRpc(RpcConfig(url="https://h", kind="helius", rps=8, workers=1, batch_size=1),
                                    log=lambda *a: None))
    assert "tải trước 2 ví (dùng 0, bỏ 1)" in rp.rpc_summary()
    rp.set_rpc_policy({})
    assert rp.PREFETCH["sent"] == 0


def test_run_cache_no_fsync(tmp_path):
    from tracer.runcache import TxStore
    st = TxStore(tmp_path / "r.db")
    assert st.conn.execute("PRAGMA synchronous").fetchone()[0] == 0
    st.close()


def _missing_encoding(paths):
    bad = []
    for f in paths:
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(n, ast.Call):
                continue
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
            if name not in ("read_text", "write_text", "open") or "encoding" in {k.arg for k in n.keywords}:
                continue
            if isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") in ("webbrowser", "zipfile", "sqlite3"):
                continue
            modes = [a.value for a in n.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            modes += [getattr(k.value, "value", "") for k in n.keywords if k.arg == "mode"]
            if any("b" in str(m) for m in modes):
                continue
            bad.append(f"{f.name}:{n.lineno}")
    return bad


def test_all_text_io_has_explicit_encoding_windows_cp1252():
    files = sorted((ROOT / "tests").glob("*.py")) + sorted((ROOT / "tracer").glob("*.py")) + [ROOT / "trace.py"]
    files += sorted((ROOT / "tools").glob("*.py"))  # v20.6.2: công cụ khôi phục bản đồ
    assert _missing_encoding(files) == []
