"""Client JSON-RPC Solana chỉ-đọc: giới hạn tốc độ, retry/backoff khi 429/5xx.

Chỉ dùng các method đọc: getSignaturesForAddress, getTransaction, getMultipleAccounts.
Không có chức năng ký hay gửi giao dịch.
"""
from __future__ import annotations

import collections
import random
import threading
import time
from typing import Any

import requests

from .config import RpcConfig

READ_ONLY_METHODS = {
    "getSignaturesForAddress", "getTransaction", "getMultipleAccounts",
    "getAccountInfo", "getSlot", "getHealth",
    # quét holder token (v11) – đều chỉ đọc
    "getTokenSupply", "getTokenLargestAccounts", "getProgramAccounts", "getTokenAccounts", "getAsset", "getTokenAccountsByOwner",
}



_CUR = threading.local()  # v20: method đang gọi (để đếm thử lại theo method)
_ALL_RPC: list = []  # mọi client RPC trong lượt chạy -> đếm tổng request cho run_log


# v15: ước tính "credit" Helius (gói miễn phí tính theo credit, không theo số request): đa số 1, vài method nặng hơn
CREDIT_WEIGHT = {"getProgramAccounts": 10, "getTokenAccounts": 10, "getAsset": 10, "getTokenLargestAccounts": 1}
ENHANCED_CREDIT = 100
# v20.4: Helius Parsed Events (POST /v1/parsed-events/transactions, tối đa 100 chữ ký/lần) = 10 credit / request, mọi gói
# kể cả Free; là bản kế nhiệm của Enhanced Transactions (đang ở chế độ bảo trì). Nguồn: https://www.helius.dev/docs/billing/credits
PARSED_EVENTS_CREDIT = 10
PARSED_EVENTS_URL = "https://mainnet.helius-rpc.com/v1/parsed-events/transactions"
# v20.1: trọng số chỉnh được trong flag_rules.json -> credit_weights. Theo bảng credit Helius (đã kiểm tra 17/10/2026):
# getSignaturesForAddress / getTransaction = 1, Enhanced Transactions = 100, Parsed Events = 10 credit / request.
DEFAULT_CREDIT_WEIGHTS = {"default": 1, "getSignaturesForAddress": 1, "getTransaction": 1, **CREDIT_WEIGHT,
                          "enhanced": ENHANCED_CREDIT, "parsed_events": PARSED_EVENTS_CREDIT}
_CW = {"default": 1.0}
_CREDIT_HOOK = {"fn": None, "every": 0.0, "last": 0.0}
_HOOK_LOCK = threading.Lock()
_CREDIT_LOCK = threading.Lock()  # v20.1: cộng credit an toàn đa luồng


def set_credit_weights(cfg: dict | None) -> dict:
    """flag_rules.json -> credit_weights: {"default": 1, "getTransaction": 1, ..., "enhanced": 100}."""
    global ENHANCED_CREDIT, PARSED_EVENTS_CREDIT
    w = dict(DEFAULT_CREDIT_WEIGHTS)
    for k, v in (cfg or {}).items():
        if str(k).startswith("_"):
            continue
        try:
            w[k] = max(0.0, float(v))
        except (TypeError, ValueError):
            pass
    CREDIT_WEIGHT.clear()
    CREDIT_WEIGHT.update({k: float(v) for k, v in w.items() if k not in ("default", "enhanced", "parsed_events")})
    _CW["default"] = float(w.get("default", 1))
    ENHANCED_CREDIT = float(w.get("enhanced", 100))
    PARSED_EVENTS_CREDIT = float(w.get("parsed_events", 10))
    return w


def credit_weight(method: str) -> float:
    return CREDIT_WEIGHT.get(method, _CW["default"])


def set_credit_hook(fn, every: float = 300) -> None:
    """v20.1: gọi fn() mỗi khi credit ước tính tăng thêm `every` (ghi dồn quỹ credit ra file định kỳ). fn=None -> tắt."""
    _CREDIT_HOOK.update(fn=fn, every=float(every or 0), last=float(credit_total()))


def _maybe_hook() -> None:
    fn, every = _CREDIT_HOOK["fn"], _CREDIT_HOOK["every"]
    if fn is None or every <= 0 or credit_total() - _CREDIT_HOOK["last"] < every:
        return
    if not _HOOK_LOCK.acquire(blocking=False):
        return
    try:
        _CREDIT_HOOK["last"] = float(credit_total())
        fn()
    except Exception:  # noqa: BLE001 – ghi file quỹ lỗi không được làm hỏng lượt chạy
        pass
    finally:
        _HOOK_LOCK.release()


class WorkerStopped(Exception):
    """v20.1: luồng phụ (tải trước) được yêu cầu dừng (Ctrl+C / bước đã xong) – không gọi RPC nữa."""


def run_with_stop(ev, fn, *args, **kw):
    """Chạy fn ở luồng phụ, gắn cờ dừng `ev` (threading.Event) cho luồng: mọi request RPC kiểm tra cờ trước khi gửi."""
    _CUR.stop_ev = ev
    try:
        return fn(*args, **kw)
    finally:
        _CUR.stop_ev = None


def stop_requested() -> bool:
    ev = getattr(_CUR, "stop_ev", None)
    return bool(ev is not None and ev.is_set())


def credit_total() -> int:
    """Ước tính credit đã dùng của mọi client trong tiến trình (mỗi method x trọng số; enhanced = 100)."""
    return sum(getattr(r, "credits", 0) for r in _ALL_RPC)


def enhanced_credit_total() -> float:
    """v20.3: riêng phần credit của Helius Enhanced THẬT (100 credit/lần). v20.8: KHÔNG còn cộng Parsed Events
    (rpc.py v20.4-v20.7.1 cộng nhầm PE vào enh_credits -> run_log ghi 'Enhanced 1,630' dù không có lần gọi Enhanced nào)."""
    return sum(getattr(r, "enh_credits", 0) for r in _ALL_RPC)


def pe_credit_total() -> float:
    """v20.8: riêng phần credit Helius Parsed Events (10 credit / 100 chữ ký) – cột run_log credit_parsed_events."""
    return sum(getattr(r, "pe_credits", 0) for r in _ALL_RPC)


def prefilter_credit_total() -> float:
    """v20.8: credit lọc trước = Enhanced + Parsed Events (con số v20.4-v20.7.1 gọi nhầm là 'Enhanced')."""
    return enhanced_credit_total() + pe_credit_total()


# v20.8 (review 4/F7): HAI bộ giới hạn DÙNG CHUNG cả tiến trình (mọi SolanaRpc):
#  - RPC thường: theo URL (Helius/RPC riêng), trần rpc.max_rps (8) mục/s – tính TỪNG MỤC trong lô;
#  - nhóm "DAS & Enhanced" của Helius (Parsed Events + Enhanced): rpc.parsed_events_rps (1.5, trần cứng 2 = gói Free).
# Trước v20.8 mỗi client có bộ giới hạn riêng -> nhiều client trong cùng tiến trình có thể cộng dồn vượt trần.
_SHARED_LIMITERS: dict = {}
_SHARED_LOCK = threading.Lock()
PE_RPS_HARD_CAP = 2.0


def shared_limiter(url: str, rps: float) -> "RateLimiter":
    with _SHARED_LOCK:
        lim = _SHARED_LIMITERS.get(url)
        if lim is None:
            lim = _SHARED_LIMITERS[url] = RateLimiter(rps)
        return lim


def pe_rps() -> float:
    try:
        v = float(RPC_POLICY.get("parsed_events_rps") or 1.5)
    except (TypeError, ValueError):
        v = 1.5
    return max(0.1, min(PE_RPS_HARD_CAP, v))


def shared_pe_limiter() -> "RateLimiter":
    """Một bộ giới hạn cho CẢ tiến trình, dùng chung Parsed Events + Enhanced (cùng nhóm giới hạn Helius)."""
    return shared_limiter("__helius_das_enhanced__", pe_rps())


def reset_shared_limiters() -> None:
    with _SHARED_LOCK:
        _SHARED_LIMITERS.clear()


class RateMeter:
    """v20.9 (P1-4): ĐO tốc độ thật theo loại request: số HTTP request, thời gian từ request đầu tới cuối, TB cả phiên,
    đỉnh trong 1 giây và trong 10 giây, số 429. Đồng hồ thay được (test). Không ảnh hưởng bộ giới hạn – chỉ ghi nhận.
    v20.9.1 (P1-1): ghi thêm SỐ MỤC (items = cỡ lô JSON-RPC; lô getTransaction 5 = 5 mục – đúng như bộ giới hạn tính) và
    một mục gộp mọi method JSON-RPC (không gồm PE/Enhanced – giới hạn riêng) để kiểm trần chung ≤ max_rps."""

    ALL = "__rpc_all__"

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.d: dict = {}

    def reset(self) -> None:
        with self.lock:
            self.d.clear()

    def _add(self, key: str, t: float, status: int, items: int) -> None:
        m = self.d.get(key)
        if m is None:
            m = self.d[key] = {"n": 0, "n429": 0, "items": 0, "i0": items, "t0": t, "t1": t, "peak1": 0, "peak10": 0,
                               "ipeak1": 0, "ipeak10": 0.0, "_w1": collections.deque(), "_w10": collections.deque()}
        m["n"] += 1
        m["items"] += items
        m["t1"] = t
        if status == 429:
            m["n429"] += 1
        for k, win, pk, ipk in (("_w1", 1.0, "peak1", "ipeak1"), ("_w10", 10.0, "peak10", "ipeak10")):
            q = m[k]
            q.append((t, items))
            while q and q[0][0] <= t - win:
                q.popleft()
            if len(q) > m[pk]:
                m[pk] = len(q)
            tot = sum(x[1] for x in q)
            # 1s: tổng mục trong khung; 10s: mục từ sau mục đầu khung tới hết (như (n−1)/10 khi mỗi request = 1 mục)
            val = tot if win == 1.0 else tot - q[0][1]
            if val > m[ipk]:
                m[ipk] = val

    def record(self, method: str, status: int = 200, items: int = 1) -> None:
        t = self.clock()
        items = max(1, int(items or 1))
        with self.lock:
            self._add(method, t, status, items)
            if method not in PE_METHODS:
                self._add(self.ALL, t, status, items)

    @staticmethod
    def _st(m: dict) -> dict:
        span = max(0.0, m["t1"] - m["t0"])
        avg = ((m["n"] - 1) / span) if span > 0 and m["n"] > 1 else 0.0
        iavg = ((m["items"] - m["i0"]) / span) if span > 0 and m["n"] > 1 else 0.0
        return {"n": m["n"], "n429": m["n429"], "secs": span, "avg": avg, "peak1": m["peak1"],
                "peak10_rps": (m["peak10"] - 1) / 10.0 if m["peak10"] > 1 else 0.0,
                "items": m["items"], "items_avg": iavg, "items_peak1": m["ipeak1"],
                "items_peak10_rps": m["ipeak10"] / 10.0}

    def stats(self) -> dict:
        """{loại: {n, n429, secs, avg, peak1, peak10_rps, items, items_avg, items_peak1, items_peak10_rps}} – avg =
        (n−1)/(t_cuối − t_đầu) cả phiên. Không gồm mục gộp (xem total())."""
        with self.lock:
            return {k: self._st(m) for k, m in self.d.items() if k != self.ALL}

    def total(self) -> dict:
        """v20.9.1 (P1-1): mục gộp mọi method JSON-RPC ({} nếu chưa có request)."""
        with self.lock:
            m = self.d.get(self.ALL)
            return self._st(m) if m else {}


RATE = RateMeter()
PE_METHODS = ("parsed_events", "enhanced")  # chung nhóm giới hạn Helius DAS & Enhanced


def rate_stats() -> dict:
    return RATE.stats()


def rate_summary(stats: dict | None = None) -> str:
    """'PE 198 req · 2.2 phút · TB 1.45/s · đỉnh 1s 2 · đỉnh 10s 1.50/s · 429×4 | getTransaction …' (PE trước)."""
    st = RATE.stats() if stats is None else stats
    if not st:
        return ""
    order = sorted(st, key=lambda k: (k not in PE_METHODS, -st[k]["n"]))
    parts = []
    for k in order:
        x = st[k]
        nm = "PE" if k == "parsed_events" else ("Enhanced" if k == "enhanced" else k)
        it = x.get("items", x["n"])
        if it != x["n"]:  # v20.9.1 (P1-1): có lô -> thêm số mục
            parts.append(f"{nm} {x['n']} req ({it} mục) · {x['secs'] / 60:.1f} phút · TB cả phiên {x['avg']:.2f} req/s"
                         f" = {x.get('items_avg', 0):.2f} mục/s · đỉnh 1s {x['peak1']} req / {x.get('items_peak1', 0)} mục"
                         f" · đỉnh 10s {x['peak10_rps']:.2f} req/s = {x.get('items_peak10_rps', 0):.2f} mục/s"
                         f" · 429×{x['n429']}")
        else:
            parts.append(f"{nm} {x['n']} req · {x['secs'] / 60:.1f} phút · TB cả phiên {x['avg']:.2f}/s"
                         f" · đỉnh 1s {x['peak1']} · đỉnh 10s {x['peak10_rps']:.2f}/s · 429×{x['n429']}")
    return " | ".join(parts)


def pe_rate_line(stats: dict | None = None) -> str:
    """Dòng kiểm 'PE ≤ 1.5/s' bằng SỐ ĐO (gộp PE + Enhanced – chung giới hạn)."""
    st = RATE.stats() if stats is None else stats
    xs = [st[k] for k in PE_METHODS if k in st]
    if not xs:
        return ""
    n = sum(x["n"] for x in xs)
    n429 = sum(x["n429"] for x in xs)
    avg = max(x["avg"] for x in xs)
    p10 = max(x["peak10_rps"] for x in xs)
    p1 = max(x["peak1"] for x in xs)
    lim = pe_rps()
    ok = "≤" if p10 <= lim + 1e-6 else ">"
    return (f"Đo PE: {n} request · TB cả phiên {avg:.2f}/s · đỉnh 10s {p10:.2f}/s {ok} giới hạn {lim:g}/s · đỉnh 1s {p1}"
            f" · 429×{n429}")


def rpc_total_line(total: dict | None = None, limit: float | None = None) -> str:
    """v20.9.1 (P1-1): 'RPC gộp (mọi method, theo mục): 12,345 mục / 3,210 HTTP · TB cả phiên 2.10 mục/s · đỉnh 10s
    7.40 mục/s ≤ trần 8/s · 429×120 (3.7% số HTTP)' – cùng trần chung của bộ giới hạn JSON-RPC."""
    x = RATE.total() if total is None else total
    if not x:
        return ""
    lim = float(limit if limit is not None else (RPC_POLICY.get("max_rps") or 8.0))
    p10 = float(x.get("items_peak10_rps", 0))
    ok = "≤" if p10 <= lim + 1e-6 else ">"
    ratio = (x["n429"] / x["n"]) if x["n"] else 0.0
    return (f"RPC gộp (mọi method, theo mục): {x['items']:,} mục / {x['n']:,} HTTP · TB cả phiên "
            f"{x.get('items_avg', 0):.2f} mục/s · đỉnh 10s {p10:.2f} mục/s {ok} trần {lim:g}/s"
            f" · đỉnh 1s {x.get('items_peak1', 0)} mục · 429×{x['n429']} ({ratio:.1%} số HTTP)")


_METER = threading.local()


class credit_meter:
    """v20.3: đo credit dùng trong khối `with` của RIÊNG luồng hiện tại (luồng tải trước song song không lẫn vào).
    Lồng nhau được: mọi đồng hồ đang mở của luồng đều được cộng."""

    def __init__(self):
        self.credits = 0.0

    def __enter__(self):
        st = getattr(_METER, "stack", None)
        if st is None:
            st = _METER.stack = []
        st.append(self)
        return self

    def __exit__(self, *exc):
        st = getattr(_METER, "stack", None) or []
        if self in st:
            st.remove(self)
        return False


def _meter_add(n: float) -> None:
    for m in getattr(_METER, "stack", None) or ():
        m.credits += n


# v19.1b: chính sách RPC dự phòng (flag_rules.json -> rpc)
RPC_POLICY = {"retry_primary_min": 5.0, "max_backup_min": 10.0, "stop_when_no_credit": 1.0, "quota_waits": 2.0,
              # v20: tự giảm tốc khi Helius báo quá tải (HTTP 429) rồi tăng dần lại
              "adaptive_429": 1.0, "slowdown_factor": 0.75, "min_rps": 4.0, "ramp_up_after_s": 15.0, "ramp_up_step": 0.1,
              # v20.2: chỉ giảm tốc khi có >= slow_after_429s lần 429 trong slow_window_s giây (429 lẻ tẻ: bỏ qua);
              # tăng lại +ramp_up_step_rps req/s mỗi ramp_up_after_s giây không có 429
              # v20.7: gói Free – giảm tốc sau 3 lần 429 / 10 giây (trước 8: 429 rải rác không bao giờ kích hoạt)
              "slow_after_429s": 3.0, "slow_window_s": 10.0, "ramp_up_step_rps": 1.0,
              # v20: getTransaction gửi theo lô; bị 429 khi gửi lô -> hạ lô xuống tx_batch_min (0 = giữ nguyên)
              # v20.7: lô mặc định 5 (lô 10 x nhiều luồng tải thẳng = 1225 lần thử lại 429 ở lượt v20.3)
              "tx_batch_size": 5.0, "tx_batch_min": 5.0,
              # v20.1: trần tốc độ cứng cho Helius/RPC riêng (gói Free = 10 req/s); 0 = không giới hạn. v20.7: mặc định 8
              "max_rps": 8.0, "batch_restore_after_s": 120.0,
              # v20.7: cũng giảm tốc khi TỈ LỆ 429 kéo dài: > slow_429_ratio (10%) số request trong slow_ratio_window_s
              # (60 giây), cần ít nhất slow_ratio_min_reqs request; tối đa 1 lần / ramp_up_after_s giây. 0 = tắt
              "slow_429_ratio": 0.10, "slow_ratio_window_s": 60.0, "slow_ratio_min_reqs": 20.0,
              # v20.8: bộ giới hạn chung cho nhóm Parsed Events/Enhanced (Free: 2 req/s) – trần cứng 2.0
              "parsed_events_rps": 1.5,
              # v20.8: gửi lô vào CUỐI khung thời gian của lô (không dồn ngay đầu) -> đỡ 429 khi phát lô
              "batch_pace_end": 1.0}
STOP = {"reason": ""}  # v19.1c: "no_credit" | "backup" | v20 "credit_budget" – lý do dừng cả lượt / cả bước

# v20: quỹ credit cho lượt chạy / bước (ước tính). limit = 0 -> không giới hạn.
BUDGET = {"limit": 0.0, "base": 0.0, "label": "", "hard_margin": 0.05}


class RunStop(KeyboardInterrupt):
    """v19.1c: dừng có kiểm soát (như Ctrl+C): mọi chỗ đã xử lý Ctrl+C sẽ LƯU phần đã xong rồi dừng."""


class NoCreditStop(RunStop):
    pass


class BackupStop(RunStop):
    pass


class CreditBudgetStop(RunStop):
    """v20: đã dùng hết quỹ credit đặt cho lượt chạy / bước này (flag_rules.json -> budget)."""


def set_credit_budget(limit: float | None, label: str = "") -> None:
    """Đặt quỹ credit tính TỪ BÂY GIỜ (credit đã dùng trước đó trong tiến trình không tính). 0/None = tắt."""
    try:
        lim = float(limit or 0)
    except (TypeError, ValueError):
        lim = 0.0
    BUDGET.update(limit=max(0.0, lim), base=float(credit_total()), label=label or "")
    if STOP["reason"] == "credit_budget":
        STOP["reason"] = ""


def budget_used() -> float:
    return float(credit_total()) - float(BUDGET.get("base") or 0)


def budget_left() -> float | None:
    lim = BUDGET.get("limit") or 0
    return None if not lim else lim - budget_used()


def budget_reached() -> bool:
    """Mềm: đã dùng >= quỹ -> các bước dừng có kiểm soát (lưu kết quả) ở chỗ an toàn kế tiếp."""
    lim = BUDGET.get("limit") or 0
    if lim and budget_used() >= lim:
        if STOP["reason"] in ("", "credit_budget"):
            STOP["reason"] = "credit_budget"
        return True
    return STOP["reason"] == "credit_budget"


# v20.1: quỹ MỀM cho từng ví dev trong bước bản đồ (= quỹ bản đồ × phần chia của ví dev); hết -> sang ví dev kế tiếp
DEV_BUDGET = {"limit": 0.0, "base": 0.0, "label": ""}


def set_dev_budget(limit: float | None, label: str = "") -> None:
    try:
        lim = max(0.0, float(limit or 0))
    except (TypeError, ValueError):
        lim = 0.0
    DEV_BUDGET.update(limit=lim, base=float(credit_total()), label=label or "")


def dev_budget_used() -> float:
    return float(credit_total()) - float(DEV_BUDGET.get("base") or 0)


def dev_budget_reached() -> bool:
    lim = DEV_BUDGET.get("limit") or 0
    return bool(lim) and dev_budget_used() >= lim


def budget_text() -> str:
    lim = BUDGET.get("limit") or 0
    if not lim:
        return ""
    return f"quỹ credit {BUDGET.get('label') or 'lượt này'}: đã dùng ≈{budget_used():,.0f}/{lim:,.0f}"


def stop_reason_vi(reason: str | None = None) -> str:
    r = STOP["reason"] if reason is None else reason
    return {"no_credit": "HẾT CREDIT HELIUS", "backup": "dùng RPC công khai dự phòng quá lâu",
            "credit_budget": "hết quỹ credit đặt cho lượt này (flag_rules.json -> budget)"}.get(r, r or "")


NO_CREDIT_MSG = ("[!] HẾT CREDIT HELIUS: Helius trả 'max usage reached' – key đã dùng hết credit của gói. "
                 "Dừng cả lượt chạy ngay (không chuyển sang RPC công khai vì rất chậm). "
                 "Nạp/đổi key Helius trong file .env rồi chạy lại. Phần đã xong vẫn được lưu.")


def capped_rps(cfg) -> float:
    """v20.1: tốc độ thực dùng = min(cấu hình, rpc.max_rps) cho Helius/RPC riêng (RPC công khai giữ nguyên)."""
    r = float(getattr(cfg, "rps", 1) or 1)
    mx = float(RPC_POLICY.get("max_rps") or 0)
    if mx > 0 and getattr(cfg, "kind", "") != "public":
        r = min(r, mx)
    return r


def set_rpc_policy(cfg: dict | None) -> None:
    STOP["reason"] = ""
    reset_shared_limiters()  # v20.8: mỗi bước (tiến trình) bắt đầu với bộ giới hạn chung mới theo chính sách mới
    PREFETCH.update(sent=0, used=0, dropped=0)
    for k in RPC_POLICY:
        try:
            if cfg and cfg.get(k) is not None:
                RPC_POLICY[k] = float(cfg[k])
        except (TypeError, ValueError):
            pass


def _reason_vi(reason: str) -> str:
    r = (reason or "").lower()
    if "429" in r and is_no_credit(r):
        return "hết credit / hạn mức Helius (HTTP 429)"
    if "429" in r:
        return "Helius báo quá tải (HTTP 429)"
    if "401" in r or "403" in r or "invalid api key" in r or "unauthorized" in r:
        return "key Helius bị từ chối (HTTP 401/403)"
    return "lỗi kết nối Helius" + (f" ({reason[:60]})" if reason else "")


PREFETCH = {"sent": 0, "used": 0, "dropped": 0}  # v20.2: thống kê tải trước (ghi vào run_log để đo hiệu quả)


def rpc_summary() -> str:
    """'RPC: Helius' hoặc 'RPC: Helius -> dự phòng công khai 12.3 phút (lý do) · đổi 1 lần · thử lại Helius 3 lần ·
    thử lại request 926' – ghi vào run_log."""
    used, backup_s, reasons, sw, probes, back, retries = [], 0.0, [], 0, 0, 0, 0
    for r in _ALL_RPC:
        retries += getattr(r, "retries", 0)
        if not getattr(r, "chain", None):
            continue
        d = r.chain[0].display
        if d not in used:
            used.append(d)
        backup_s += r.backup_seconds()
        sw += getattr(r, "n_switches", 0)
        probes += getattr(r, "n_probes", 0)
        back += getattr(r, "n_back", 0)
        for x in getattr(r, "switch_reasons", []):
            if x not in reasons:
                reasons.append(x)
    s = "RPC: " + (", ".join(used) or "?")
    if sw:
        s += f" -> dự phòng công khai {backup_s / 60:.1f} phút ({'; '.join(reasons)[:120]}) · đổi {sw} lần"
        if probes:
            s += f" · thử lại Helius {probes} lần" + (f", quay lại được {back} lần" if back else "")
    if retries:
        s += f" · thử lại request {retries}"
    slow = sum(getattr(r, "n_slowdowns", 0) for r in _ALL_RPC)
    if slow:
        low = min((getattr(r, "min_rps_seen", 0) or 0) for r in _ALL_RPC if getattr(r, "n_slowdowns", 0))
        s += f" · tự giảm tốc {slow} lần (thấp nhất {low:g} req/s)"
    if PREFETCH["sent"]:
        s += f" · tải trước {PREFETCH['sent']} ví (dùng {PREFETCH['used']}, bỏ {PREFETCH['dropped']})"
    hits = sum(getattr(r, "cache_hits", 0) for r in _ALL_RPC)
    if hits:
        s += f" · dùng lại {hits} giao dịch đã tải (không tốn credit)"
    if STOP["reason"] == "credit_budget":
        s += " · DỪNG: hết quỹ credit lượt này"
    if STOP["reason"] == "no_credit":
        s += " · DỪNG: hết credit Helius (max usage reached)"
    elif STOP["reason"] == "backup":
        s += " · DỪNG: dùng RPC dự phòng quá lâu"
    return s


def backup_too_long() -> bool:
    """True khi phải dừng có kiểm soát: RPC dự phòng quá lâu / hết credit Helius / v20: hết quỹ credit."""
    if STOP["reason"] in ("backup", "no_credit", "credit_budget"):
        return True
    if budget_reached():
        return True
    return any(getattr(r, "backup_too_long", lambda: False)() for r in _ALL_RPC)


def stop_kind() -> str:
    """'credit_budget' / 'no_credit' / 'backup' / '' – dùng cho nhãn lý do dừng."""
    if STOP["reason"]:
        return STOP["reason"]
    if budget_reached():
        return "credit_budget"
    return "backup" if any(getattr(r, "backup_too_long", lambda: False)() for r in _ALL_RPC) else ""


def retry_summary() -> str:
    """v20: số lần thử lại theo mã HTTP và theo method/enhanced, vd. 'HTTP 429×80, HTTP 5xx×3, mạng×2 |
    getTransaction×70, getSignaturesForAddress×12, enhanced×4'. Ghi vào run_log (cột thu_lai_chi_tiet)."""
    codes: dict = {}
    meth: dict = {}
    for r in _ALL_RPC:
        for k, v in (getattr(r, "retry_by_code", None) or {}).items():
            codes[k] = codes.get(k, 0) + v
        for k, v in (getattr(r, "retry_by_method", None) or {}).items():
            meth[k] = meth.get(k, 0) + v
    if not codes and not meth:
        return ""
    a = ", ".join(f"{k}×{v}" for k, v in sorted(codes.items(), key=lambda kv: -kv[1]))
    b = ", ".join(f"{k}×{v}" for k, v in sorted(meth.items(), key=lambda kv: -kv[1]))
    return a + (" | " + b if b else "")


def request_totals() -> tuple[int, int]:
    """(tổng request, trong đó Helius enhanced) của mọi client trong tiến trình."""
    return sum(getattr(r, "calls", 0) for r in _ALL_RPC), sum(getattr(r, "enh_calls", 0) for r in _ALL_RPC)

class RpcError(Exception):
    pass


class QuotaError(RpcError):
    """Key hết hạn mức / bị từ chối -> nên chuyển sang RPC dự phòng."""


# v20.1: chỉ các câu Helius dùng khi HẾT HẠN MỨC / key sai – không bắt chữ chung chung "credits"/"upgrade"
NO_CREDIT_MARKERS = ("max usage", "out of credits", "insufficient credits", "credit limit reached",
                     "exceeded your credit")
QUOTA_MARKERS = NO_CREDIT_MARKERS + ("invalid api key", "unauthorized")


def is_quota_body(text: str) -> bool:
    t = (text or "").lower()
    return any(m in t for m in QUOTA_MARKERS)


def is_no_credit(text: str) -> bool:
    t = (text or "").lower()
    return any(m in t for m in NO_CREDIT_MARKERS)


def parse_retry_after(v, cap: float = 120.0) -> float | None:
    """v20.1: Retry-After dạng số giây HOẶC ngày giờ HTTP (RFC 7231)."""
    if v is None:
        return None
    v = str(v).strip()
    if not v:
        return None
    try:
        sec = float(v)
    except ValueError:
        try:
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(v)
            if dt is None:
                return None
            import datetime as _dt
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_dt.timezone.utc)
            sec = (dt - _dt.datetime.now(_dt.timezone.utc)).total_seconds()
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if sec != sec:  # NaN
        return None
    return max(0.0, min(cap, sec))


class RateLimiter:
    def __init__(self, rps: float):
        self.interval = 1.0 / max(rps, 0.1)
        self.base_interval = self.interval  # v20: tốc độ đặt ban đầu (tăng dần trở lại tới mức này)
        self.lock = threading.Lock()
        self.next_time = 0.0
        self.last_slow = 0.0
        self.last_429 = 0.0
        self.recent_429: list = []  # v20.2: thời điểm các lần 429 gần đây (đếm trong cửa sổ)

    @property
    def rps(self) -> float:
        return 1.0 / self.interval

    def slow_down(self, factor: float = 0.75, min_rps: float = 2.0, cooldown: float = 2.0) -> bool:
        """v20: bị 429 -> giảm tốc ~25% (không thấp hơn min_rps, hoặc tốc độ gốc nếu gốc đã thấp hơn).
        Nhiều luồng cùng gặp 429 trong `cooldown` giây chỉ tính 1 lần."""
        with self.lock:
            now = time.monotonic()
            self.last_429 = now
            if now - self.last_slow < cooldown:
                return False
            floor = min(max(min_rps, 0.1), 1.0 / self.base_interval)
            new_rps = max(floor, self.rps * max(0.05, min(factor, 1.0)))
            if new_rps >= self.rps - 1e-9:
                return False
            self.interval = 1.0 / new_rps
            self.last_slow = now
            return True

    def hit_429(self, n_needed: int = 8, window: float = 10.0, factor: float = 0.75, min_rps: float = 4.0) -> bool:
        """v20.2: ghi nhận 1 lần 429. Chỉ giảm tốc khi có >= n_needed lần trong `window` giây gần nhất (quá tải thật);
        429 lẻ tẻ (Helius vẫn trả vài lần dù chạy đúng tốc độ) không làm chậm cả lượt."""
        with self.lock:
            now = time.monotonic()
            self.last_429 = now
            self.recent_429 = [t for t in self.recent_429 if now - t <= window] + [now]
            burst = len(self.recent_429) >= max(1, int(n_needed))
            if burst:
                self.recent_429 = []
        return self.slow_down(factor, min_rps) if burst else False

    def halve(self) -> None:
        """v20.1: Helius báo hết hạn mức tạm thời -> giảm nửa tốc độ (không chậm hơn 1 req/s), ramp_up tăng lại sau."""
        with self.lock:
            self.interval = max(self.interval, min(1.0, self.interval * 2))
            now = time.monotonic()
            self.last_slow = self.last_429 = now

    def ramp_up(self, after_s: float = 30.0, step: float = 0.1, step_rps: float = 0.0) -> bool:
        """v20: không bị 429 trong `after_s` giây -> tăng lại ~10% (tối đa bằng tốc độ gốc).
        v20.2: step_rps > 0 -> tăng cộng thêm step_rps req/s mỗi lần (hồi nhanh: 4 -> 8 req/s trong ~1 phút)."""
        with self.lock:
            if self.interval <= self.base_interval + 1e-12:
                return False
            now = time.monotonic()
            if now - max(self.last_429, self.last_slow) < after_s:
                return False
            if step_rps and step_rps > 0:
                self.interval = max(self.base_interval, 1.0 / (self.rps + step_rps))
            else:
                self.interval = max(self.base_interval, self.interval / (1.0 + max(step, 0.01)))
            self.last_slow = now  # lần tăng kế tiếp cũng phải chờ after_s
            self.last_429 = now
            return True

    def wait(self, cost: int = 1, pace_end: bool = False) -> None:
        """Giữ chỗ `cost` mục. v20.8: pace_end=True (lô nhiều mục) -> gửi ở CUỐI khung của lô: lô 5 mục ở 8/s gửi sau
        0.5 s thay vì ngay lập tức, nên không có 2 lô liền nhau dồn 10 mục trong vài chục ms (nguyên nhân 429 dù TB < 10/s)."""
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next_time)
            self.next_time = t + self.interval * cost
            if pace_end and cost > 1:
                t = t + self.interval * (cost - 1)
        delay = t - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def penalize(self, seconds: float) -> None:
        with self.lock:
            self.next_time = max(self.next_time, time.monotonic() + seconds)


class SolanaRpc:
    def __init__(self, cfg: RpcConfig | list[RpcConfig], max_retries: int = 8, timeout: float = 45.0,
                 log=print):
        self.chain = list(cfg) if isinstance(cfg, list) else [cfg]
        self.cfg = self.chain[0]
        self.log = log
        self.switch_lock = threading.Lock()
        self._set_limiters()
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json",
                                     "User-Agent": "dev-tracer/1.0"})
        self.calls = 0
        self.enh_calls = 0
        self.enh_credits = 0.0  # v20.3 (v20.4: credit lọc trước = Enhanced + Parsed Events)
        self.pe_calls = 0  # v20.4: số lần gọi Parsed Events
        self.pe_credits = 0.0
        self.credits = 0
        _ALL_RPC.append(self)
        self.retries = 0
        self._batch_ok = self.cfg.batch_size > 1
        self._quota_waits = 0
        self.backup_since = None      # v19.1b: thời điểm bắt đầu dùng RPC dự phòng (monotonic)
        self.backup_total = 0.0
        self.n_switches = self.n_probes = self.n_back = 0
        self.switch_reasons: list[str] = []
        self._last_probe = 0.0
        self.retry_by_code: dict[str, int] = {}     # v20: thử lại theo mã HTTP ("HTTP 429", "HTTP 5xx", "mạng", "RPC 429"...)
        self.retry_by_method: dict[str, int] = {}   # v20: thử lại theo method (getTransaction, ..., enhanced)
        self.n_slowdowns = 0
        self.min_rps_seen = 0.0
        self._tx_batch = 0                          # v20: lô getTransaction hiện tại (0 = theo cấu hình)
        self.tx_store = None                        # v20: kho giao dịch đã tải dùng lại giữa các bước (tracer/runcache.py)
        self.cache_hits = 0
        self.stat_lock = threading.Lock()
        self._last_429 = 0.0
        self._batch_shrunk_at = 0.0

    def _add_credits(self, n: float) -> None:
        """v20.1: cộng credit có khoá (nhiều luồng tải trước chạy song song) + ghi dồn quỹ ra file định kỳ."""
        with _CREDIT_LOCK:
            self.credits += n
        _meter_add(n)
        _maybe_hook()

    def on_backup(self) -> bool:
        return self.cfg is not self.chain[0]

    def backup_seconds(self) -> float:
        return self.backup_total + ((time.monotonic() - self.backup_since) if self.backup_since else 0.0)

    def backup_too_long(self) -> bool:
        lim = RPC_POLICY.get("max_backup_min") or 0
        return bool(lim and self.backup_since and self.cfg.kind == "public"
                    and time.monotonic() - self.backup_since >= lim * 60)

    def _probe_primary(self) -> bool:
        """Thử lại RPC chính (Helius) bằng 1 request nhẹ (getSlot); được thì quay lại."""
        self._last_probe = time.monotonic()
        self.n_probes += 1
        p = self.chain[0]
        try:
            r = self.session.post(p.url, json={"jsonrpc": "2.0", "id": 1, "method": "getSlot"}, timeout=10)
            self.calls += 1
            self._add_credits(1)
            ok = r.status_code == 200 and "result" in (r.json() or {})
        except Exception:  # noqa: BLE001
            ok = False
        if ok:
            with self.switch_lock:
                if self.cfg is not p:
                    self.cfg = p
                    self._set_limiters()
                    self._batch_ok = self.cfg.batch_size > 1
                    if self.backup_since:
                        self.backup_total += time.monotonic() - self.backup_since
                    self.backup_since = None
                    self.n_back += 1
                    self.log(f"  [✓] {p.display} dùng được trở lại – quay lại RPC chính.")
        return ok

    def _maybe_probe(self) -> None:
        every = (RPC_POLICY.get("retry_primary_min") or 0) * 60
        if every and self.on_backup() and time.monotonic() - self._last_probe >= every:
            self._probe_primary()

    def _switch(self, reason: str, failed: RpcConfig) -> bool:
        """Chuyển sang RPC dự phòng kế tiếp. Trả về False nếu hết dự phòng."""
        with self.switch_lock:
            if self.cfg is not failed:  # luồng khác đã chuyển rồi
                return True
            i = self.chain.index(failed)
            if i + 1 >= len(self.chain):
                return False
            self.cfg = self.chain[i + 1]
            self._set_limiters()
            self._batch_ok = self.cfg.batch_size > 1
            self.n_switches += 1
            why = _reason_vi(reason)
            if why not in self.switch_reasons:
                self.switch_reasons.append(why)
            if self.backup_since is None:
                self.backup_since = time.monotonic()
            self._last_probe = time.monotonic()
            self.log(f"  [!] CẢNH BÁO: {failed.display} không dùng được – {why}. Chuyển sang {self.cfg.display}"
                     + (" (RPC công khai RẤT CHẬM, ~0,3 request/giây). " if self.cfg.kind == "public" else ". ")
                     + f"Sẽ thử lại RPC chính mỗi {RPC_POLICY['retry_primary_min']:g} phút; dùng dự phòng quá "
                     + f"{RPC_POLICY['max_backup_min']:g} phút thì dừng bước và lưu kết quả.")
            return True

    # -- tiện ích che key --------------------------------------------------
    def _set_limiters(self) -> None:
        urls = [self.cfg.url] + list(self.cfg.alt_urls)
        if getattr(self.cfg, "kind", "") == "public":
            self.limiters = {u: RateLimiter(capped_rps(self.cfg)) for u in urls}
        else:  # v20.8: Helius / RPC riêng -> bộ giới hạn CHUNG cả tiến trình theo URL
            self.limiters = {u: shared_limiter(u, capped_rps(self.cfg)) for u in urls}
        self.limiter = self.limiters[self.cfg.url]

    def _pick(self) -> tuple[str, "RateLimiter"]:
        """Chọn endpoint rảnh nhất (luân phiên giữa các endpoint công khai)."""
        u = min(self.limiters, key=lambda k: self.limiters[k].next_time)
        return u, self.limiters[u]

    def _safe(self, msg: str) -> str:
        msg = str(msg)
        for c in self.chain:
            msg = msg.replace(c.url, "<rpc>")
            for s in c.secrets:
                if s:
                    msg = msg.replace(s, "***")
        return msg

    def _note_retry(self, code: str, method: str) -> None:
        with self.stat_lock:
            self.retry_by_code[code] = self.retry_by_code.get(code, 0) + 1
            self.retry_by_method[method or "?"] = self.retry_by_method.get(method or "?", 0) + 1

    def _on_429(self, lim: "RateLimiter") -> None:
        """v20: Helius báo quá tải -> giảm tốc mọi endpoint của RPC đang dùng ~25% (tối thiểu min_rps)."""
        if not RPC_POLICY.get("adaptive_429"):
            return
        slowed = self._ratio_slow(True)
        for l_ in self.limiters.values():
            slowed = l_.hit_429(int(RPC_POLICY.get("slow_after_429s", 8) or 1), float(RPC_POLICY.get("slow_window_s", 10) or 10),
                                float(RPC_POLICY.get("slowdown_factor", 0.75) or 0.75),
                                float(RPC_POLICY.get("min_rps", 4) or 4)) or slowed
        if slowed:
            with self.stat_lock:
                self.n_slowdowns += 1
                r = min(l_.rps for l_ in self.limiters.values())
                self.min_rps_seen = r if not self.min_rps_seen else min(self.min_rps_seen, r)
            if self.n_slowdowns in (1, 5, 20) or self.n_slowdowns % 50 == 0:
                self.log(f"  [i] Helius báo quá tải (429) – tự giảm tốc còn ~{r:.1f} req/s, sẽ tăng dần lại khi ổn "
                         f"(lần giảm thứ {self.n_slowdowns})")

    def _ratio_slow(self, is_429: bool) -> bool:
        """v20.7: ghi kết quả request (429 hay không) trong cửa sổ trượt; tỉ lệ 429 > slow_429_ratio trong
        slow_ratio_window_s giây (đủ slow_ratio_min_reqs request) -> giảm tốc mọi endpoint (tối đa 1 lần / ramp_up_after_s)."""
        ratio = float(RPC_POLICY.get("slow_429_ratio", 0.1) or 0)
        if not ratio:
            return False
        win = float(RPC_POLICY.get("slow_ratio_window_s", 60) or 60)
        now = time.monotonic()
        with self.stat_lock:
            h = self.__dict__.setdefault("_res_hist", collections.deque())
            h.append((now, is_429))
            while h and now - h[0][0] > win:
                h.popleft()
            if not is_429:
                return False
            n = len(h)
            n429 = sum(1 for _, x in h if x)
            last = self.__dict__.get("_ratio_slow_at", -1e9)
            if (n < int(RPC_POLICY.get("slow_ratio_min_reqs", 20) or 1) or n429 / n <= ratio
                    or now - last < float(RPC_POLICY.get("ramp_up_after_s", 15) or 15)):
                return False
            self._ratio_slow_at = now
            self.n_ratio_slowdowns = getattr(self, "n_ratio_slowdowns", 0) + 1
        slowed = False
        for l_ in self.limiters.values():
            slowed = l_.slow_down(float(RPC_POLICY.get("slowdown_factor", 0.75) or 0.75),
                                  float(RPC_POLICY.get("min_rps", 4) or 4)) or slowed
        return slowed

    def _on_ok(self, lim: "RateLimiter") -> None:
        if RPC_POLICY.get("adaptive_429"):
            self._ratio_slow(False)
            for l_ in self.limiters.values():
                l_.ramp_up(float(RPC_POLICY.get("ramp_up_after_s", 15) or 15), float(RPC_POLICY.get("ramp_up_step", 0.1) or 0.1),
                           float(RPC_POLICY.get("ramp_up_step_rps", 1) or 0))

    def _budget_check(self, cost: int) -> None:
        """v20: quỹ credit. Mềm (budget_reached) -> các bước tự dừng ở chỗ an toàn; CỨNG (vượt quỹ + 5%) -> dừng ngay."""
        lim = BUDGET.get("limit") or 0
        if not lim:
            return
        used = budget_used()
        if used >= lim and STOP["reason"] in ("", "credit_budget"):
            STOP["reason"] = "credit_budget"
        if used + cost > lim * (1 + float(BUDGET.get("hard_margin") or 0)) + 20:
            STOP["reason"] = STOP["reason"] or "credit_budget"
            raise CreditBudgetStop("hết quỹ credit lượt này")

    def _post(self, payload: Any, cost: int = 1, method: str = "") -> Any:
        method = method or getattr(_CUR, "method", "") or ""
        while True:
            if stop_requested():  # v20.1: luồng phụ – Ctrl+C / bước đã xong -> không gửi thêm request
                raise WorkerStopped("luồng phụ đã được yêu cầu dừng")
            if STOP["reason"] == "no_credit":
                raise NoCreditStop("hết credit Helius")
            self._maybe_probe()
            if self.backup_too_long():  # v19.1c: kiểm tra TRƯỚC MỌI request -> dừng đúng giờ, kể cả giữa ví chậm / ví dev
                if STOP["reason"] != "backup":
                    STOP["reason"] = "backup"
                    self.log(f"  [!] Đã dùng RPC công khai dự phòng {self.backup_seconds() / 60:.1f} phút "
                             f"(> {RPC_POLICY['max_backup_min']:g}) – dừng bước, lưu phần đã xong.")
                raise BackupStop("dùng RPC dự phòng quá lâu")
            cfg = self.cfg
            try:
                return self._post_once(cfg, payload, cost, method)
            except QuotaError as e:
                low = str(e).lower()
                if (cfg is self.chain[0] and cfg.kind == "helius" and RPC_POLICY.get("stop_when_no_credit")
                        and is_no_credit(low)):
                    STOP["reason"] = "no_credit"
                    self.switch_reasons.append("hết credit / hạn mức Helius (HTTP 429)")
                    self.log("  " + NO_CREDIT_MSG)
                    raise NoCreditStop("hết credit Helius")
                if not self._switch(str(e), cfg):
                    raise

    def _post_once(self, cfg: RpcConfig, payload: Any, cost: int = 1, method: str = "") -> Any:
        last_err = ""
        if isinstance(payload, list) and cfg.batch_size <= 1:
            raise RpcError("batch không hỗ trợ")
        for attempt in range(self.max_retries + 1):
            if attempt and stop_requested():  # v20.1: không thử lại cho luồng phụ đã được yêu cầu dừng
                raise WorkerStopped("luồng phụ đã được yêu cầu dừng")
            if self.cfg is not cfg:  # đã chuyển RPC ở luồng khác
                raise QuotaError("đã chuyển RPC")
            url, lim = self._pick()
            self.limiter = lim
            lim.wait(cost, pace_end=bool(RPC_POLICY.get("batch_pace_end", 1)))
            try:
                r = self.session.post(url, json=payload, timeout=self.timeout)
                self.calls += 1
                RATE.record(method or "?", r.status_code,  # v20.9 (P1-4) · v20.9.1 (P1-1): theo mục
                            len(payload) if isinstance(payload, list) else 1)
            except requests.RequestException as e:  # lỗi mạng
                last_err = self._safe(type(e).__name__ + ": " + str(e))
                self._note_retry("mạng", method)
                self._backoff(attempt, None, lim)
                continue
            body = r.text[:300].lower() if r.status_code >= 400 else ""
            if (r.status_code == 429 and is_quota_body(body)
                    and self._quota_waits < int(RPC_POLICY.get("quota_waits", 2))):
                # Helius đôi khi trả "max usage reached" tạm thời (vượt hạn mức theo phút) -> chờ rồi thử lại
                with self.stat_lock:
                    self._quota_waits += 1
                for l_ in self.limiters.values():  # giảm tốc độ một nửa (tối thiểu 1 req/s) ...
                    l_.halve()  # v20.1: ... rồi tự tăng dần lại (ramp_up) khi ổn, KHÔNG giảm vĩnh viễn
                self.log(f"  [!] Helius báo hết hạn mức – chờ {10 * self._quota_waits}s rồi thử lại "
                         f"(lần {self._quota_waits}/{int(RPC_POLICY.get('quota_waits', 2))})")
                time.sleep(10 * self._quota_waits)
                continue
            if r.status_code in (401, 403) or (r.status_code == 429 and is_quota_body(body)):
                raise QuotaError(f"HTTP {r.status_code}: {self._safe(r.text[:80])}")
            if self._quota_waits:
                with self.stat_lock:
                    self._quota_waits = 0
            if r.status_code == 429 or r.status_code >= 500:
                last_err = f"HTTP {r.status_code}"
                self._note_retry("HTTP 429" if r.status_code == 429 else "HTTP 5xx", method)
                if r.status_code == 429:
                    self._on_429(lim)
                    self._last_429 = time.monotonic()
                    if isinstance(payload, list) and len(payload) > 1:
                        self._shrink_batch()
                wait = parse_retry_after(r.headers.get("Retry-After"))
                self._backoff(attempt, wait, lim)
                continue
            if r.status_code >= 400:
                raise RpcError(f"HTTP {r.status_code}: {self._safe(r.text[:200])}")
            try:
                data = r.json()
            except ValueError:
                last_err = "phản hồi không phải JSON"
                self._note_retry("không phải JSON", method)
                self._backoff(attempt, None, lim)
                continue
            # lỗi 429 dạng JSON-RPC (RPC công khai hay trả kiểu này)
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                code = data["error"].get("code")
                if code in (429, -32005, -32429) or "Too many" in str(data["error"].get("message")):
                    last_err = f"RPC {code} {data['error'].get('message')}"
                    self._note_retry(f"RPC {code}", method)
                    self._on_429(lim)
                    self._backoff(attempt, None, lim)
                    continue
            self._on_ok(lim)
            return data
        raise RpcError(f"Hết lượt thử lại: {last_err}")

    def _backoff(self, attempt: int, wait: float | None = None, lim: "RateLimiter | None" = None) -> None:
        """Lùi thời gian cho endpoint vừa lỗi; nếu còn endpoint khác rảnh thì không cần ngủ lâu."""
        self.retries += 1
        base = 3.0 if self.cfg.kind == "public" else 0.8
        delay = wait if wait else min(45.0, (2 ** attempt) * base) + random.uniform(0, 1.0)
        (lim or self.limiter).penalize(delay)
        if len(self.limiters) == 1:
            time.sleep(delay)

    def call(self, method: str, params: list | dict) -> Any:
        if method not in READ_ONLY_METHODS:
            raise RpcError(f"Method {method} bị chặn (công cụ chỉ đọc)")
        self._budget_check(credit_weight(method))
        self._add_credits(credit_weight(method))
        _CUR.method = method
        data = self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in data:
            msg = str(data["error"])
            if "maxSupportedTransactionVersion" in msg and "Invalid" in msg:
                self._last_err_version = True
            raise RpcError(f"{method}: {self._safe(msg)}")
        return data.get("result")

    def batch(self, method: str, params_list: list[list]) -> list:
        """Gửi nhiều request cùng method. Tự rơi về gọi lẻ nếu RPC không hỗ trợ batch."""
        if method not in READ_ONLY_METHODS:
            raise RpcError(f"Method {method} bị chặn (công cụ chỉ đọc)")
        if not params_list:
            return []
        if not self._batch_ok or len(params_list) == 1:
            return [self._call_or_none(method, p) for p in params_list]
        bs = self.tx_batch_size() if method == "getTransaction" else max(1, self.cfg.batch_size)
        if len(params_list) > bs:  # v20: lô nhỏ hơn (tự hạ khi bị 429) -> chia thành nhiều lô
            out_: list = []
            for i in range(0, len(params_list), bs):
                out_ += self.batch(method, params_list[i:i + bs])
            return out_
        payload = [{"jsonrpc": "2.0", "id": i, "method": method, "params": p}
                   for i, p in enumerate(params_list)]
        self._budget_check(credit_weight(method) * len(payload))
        self._add_credits(credit_weight(method) * len(payload))
        try:
            _CUR.method = method
            data = self._post(payload, cost=len(payload))
        except RpcError:
            self._batch_ok = False
            return [self._call_or_none(method, p) for p in params_list]
        if not isinstance(data, list):
            self._batch_ok = False
            return [self._call_or_none(method, p) for p in params_list]
        self._maybe_restore_batch()
        by_id = {d.get("id"): d for d in data if isinstance(d, dict)}
        out = []
        for i, p in enumerate(params_list):
            d = by_id.get(i)
            if d is None or "error" in d:
                out.append(self._call_or_none(method, p))
            else:
                out.append(d.get("result"))
        return out

    def _call_or_none(self, method: str, params: list) -> Any:
        try:
            return self.call(method, params)
        except RpcError:
            return None

    # -- method tiện dụng ---------------------------------------------------
    def get_signatures(self, address: str, before: str | None = None,
                       until: str | None = None, limit: int = 1000) -> list[dict]:
        opts: dict = {"limit": limit}
        if before:
            opts["before"] = before
        if until:
            opts["until"] = until
        return self.call("getSignaturesForAddress", [address, opts]) or []

    tx_version = 1  # Solana đã có giao dịch version 1; RPC cũ không nhận thì hạ về 0

    def tx_batch_size(self) -> int:
        """v20: số getTransaction mỗi lô = min(cấu hình RPC, rpc.tx_batch_size); bị 429 khi gửi lô -> hạ về tx_batch_min."""
        base = max(1, self.cfg.batch_size)
        try:
            want = int(RPC_POLICY.get("tx_batch_size") or base)
        except (TypeError, ValueError):
            want = base
        bs = max(1, min(base, want))
        if self._tx_batch:
            bs = min(bs, self._tx_batch)
        return bs

    def _maybe_restore_batch(self) -> None:
        """v20.1: lô đã bị hạ vì 429 -> sau batch_restore_after_s giây không có 429 thì trả lại cỡ lô cấu hình."""
        if not self._tx_batch:
            return
        after = float(RPC_POLICY.get("batch_restore_after_s", 120) or 0)
        if after <= 0 or time.monotonic() - max(self._last_429, self._batch_shrunk_at) < after:
            return
        with self.stat_lock:
            self._tx_batch = 0
        self.log(f"  [i] Helius ổn định lại – gửi lô getTransaction {self.tx_batch_size()} như cấu hình")

    def _shrink_batch(self) -> None:
        try:
            mn = int(RPC_POLICY.get("tx_batch_min") or 0)
        except (TypeError, ValueError):
            mn = 0
        if mn <= 0:
            return
        cur = self.tx_batch_size()
        if cur > mn:
            with self.stat_lock:
                self._tx_batch = mn
                self._batch_shrunk_at = time.monotonic()
            self.log(f"  [i] Helius báo quá tải khi gửi lô {cur} giao dịch – từ giờ gửi lô {mn} (đỡ phải thử lại cả lô lớn)")

    def get_transactions(self, sigs: list[str]) -> list[dict | None]:
        """v20: giao dịch đã tải trong lượt này / gần đây (kho dùng chung giữa bước 1/3/2) -> dùng lại, không gọi RPC."""
        store = self.tx_store
        have: dict = {}
        if store is not None and sigs:
            try:
                have = store.get_many(sigs)
            except Exception:  # noqa: BLE001 – kho lỗi thì cứ gọi RPC
                have = {}
        need = [s for s in sigs if s not in have]
        got = self._fetch_transactions(need) if need else []
        if have:
            with self.stat_lock:
                self.cache_hits += len(have)
        if store is not None and need:
            try:
                store.put_many([(s, tx) for s, tx in zip(need, got) if tx])
            except Exception:  # noqa: BLE001
                pass
        it = iter(got)
        return [have[s] if s in have else next(it, None) for s in sigs]

    def _fetch_transactions(self, sigs: list[str]) -> list[dict | None]:
        opts = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": self.tx_version,
                "commitment": "confirmed"}
        res = self.batch("getTransaction", [[s, opts] for s in sigs])
        if self.tx_version == 1 and sigs and all(r is None for r in res) and self._last_err_version:
            self.tx_version = 0
            return self._fetch_transactions(sigs)
        return res

    _last_err_version = False

    # -- Helius Enhanced Transactions (chỉ đọc) -------------------------------
    enhanced_ok = True
    _enh_limiter = None

    def enhanced_available(self) -> bool:
        return self.enhanced_ok and any(c.kind == "helius" for c in self.chain)

    def enhanced_transactions(self, sigs: list[str]) -> list[dict] | None:
        """POST api.helius.xyz/v0/transactions (tối đa 100 chữ ký). Trả None nếu không dùng được."""
        hel = next((c for c in self.chain if c.kind == "helius"), None)
        if not hel or not self.enhanced_ok or not sigs:
            return None
        if self._enh_limiter is None:
            self._enh_limiter = shared_pe_limiter()  # v20.8: chung cả tiến trình với Parsed Events
        url = "https://api.helius.xyz/v0/transactions?api-key=" + hel.secrets[0]
        last = ""
        for attempt in range(6):
            self._budget_check(ENHANCED_CREDIT)
            if stop_requested():
                raise WorkerStopped("luồng phụ đã được yêu cầu dừng")
            self._enh_limiter.wait()
            try:
                r = self.session.post(url, json={"transactions": sigs[:100]}, timeout=self.timeout)
                self.calls += 1
                self.enh_calls += 1
                RATE.record("enhanced", r.status_code)  # v20.9 (P1-4)
                if r.status_code != 429:  # v20.5 (L-b): 429 = bị từ chối (giới hạn tốc độ / hết quota), không tính credit
                    self.enh_credits += ENHANCED_CREDIT
                    self._add_credits(ENHANCED_CREDIT)
                else:
                    self._note_429()
            except requests.RequestException as e:
                last = self._safe(type(e).__name__)
                self.retries += 1
                self._note_retry("mạng", "enhanced")
                time.sleep(min(30, 2 ** attempt) + random.random())
                continue
            if r.status_code in (401, 403) or (r.status_code == 429 and is_quota_body(r.text[:300])):
                self.enhanced_ok = False
                self.log(f"  [!] Helius Enhanced API không dùng được (HTTP {r.status_code}) – bỏ lọc trước")
                return None
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                self.retries += 1
                self._note_retry("HTTP 429" if r.status_code == 429 else "HTTP 5xx", "enhanced")
                if r.status_code == 429 and RPC_POLICY.get("adaptive_429"):
                    self._enh_limiter.slow_down(float(RPC_POLICY.get("slowdown_factor", 0.75) or 0.75), 0.5)
                time.sleep(min(30, 2 ** attempt) + random.random())
                continue
            if r.status_code >= 400:
                last = f"HTTP {r.status_code}: {self._safe(r.text[:120])}"
                break
            try:
                data = r.json()
            except ValueError:
                last = "không phải JSON"
                continue
            if RPC_POLICY.get("adaptive_429"):  # v20.2: enhanced cũng tăng lại tốc độ sau khi bị giảm
                self._enh_limiter.ramp_up(float(RPC_POLICY.get("ramp_up_after_s", 15) or 15), 0.1)
            return data if isinstance(data, list) else None
        self.log(f"  [!] Helius Enhanced API lỗi ({last})")
        return None

    # -- v20.4: Helius Parsed Events (chỉ đọc; kế nhiệm Enhanced Transactions) -----------------
    parsed_ok = True
    _pe_limiter = None
    rejected_429 = 0  # v20.5: số lần Enhanced/Parsed Events trả 429 (không tính credit)

    def _note_429(self) -> None:
        """v20.6 (L-3): cộng bộ đếm 429 có khoá (nhiều luồng tải trước)."""
        with _CREDIT_LOCK:
            self.rejected_429 += 1

    def parsed_events_available(self) -> bool:
        return self.parsed_ok and any(c.kind == "helius" for c in self.chain)

    def prefilter_credit_per_call(self, api: str = "") -> float:
        """Credit 1 lần lọc trước (tối đa 100 chữ ký): Parsed Events 10, Enhanced 100 (credit_weights chỉnh được)."""
        if api == "enhanced" or not self.parsed_events_available():
            return float(ENHANCED_CREDIT)
        return float(PARSED_EVENTS_CREDIT)

    def parsed_events_transactions(self, sigs: list[str]) -> list[dict] | None:
        """POST mainnet.helius-rpc.com/v1/parsed-events/transactions (tối đa 100 chữ ký, 10 credit/lần).
        Trả về danh sách kết quả theo đúng thứ tự chữ ký ({signature, parserStatus, parsed|parserError}); None nếu không
        dùng được (khi đó parsed_ok = False nếu lỗi do quyền / endpoint -> lần sau đi đường Enhanced cũ)."""
        hel = next((c for c in self.chain if c.kind == "helius"), None)
        if not hel or not self.parsed_ok or not sigs:
            return None
        if self._pe_limiter is None:
            # v20.8 (F7): nhóm "DAS & Enhanced" Free = 2 req/s -> MỘT bộ giới hạn cho cả tiến trình (rpc.parsed_events_rps 1.5)
            self._pe_limiter = shared_pe_limiter()
        url = PARSED_EVENTS_URL + "?api-key=" + hel.secrets[0]
        body = {"transactions": list(sigs[:100]), "commitment": "confirmed"}
        last = ""
        for attempt in range(6):
            self._budget_check(PARSED_EVENTS_CREDIT)
            if stop_requested():
                raise WorkerStopped("luồng phụ đã được yêu cầu dừng")
            self._pe_limiter.wait()
            try:
                r = self.session.post(url, json=body, timeout=self.timeout)
                self.calls += 1
                self.pe_calls += 1
                RATE.record("parsed_events", r.status_code)  # v20.9 (P1-4)
                if r.status_code != 429:  # v20.5 (L-b): 429 = bị từ chối, không tính 10 credit ước tính
                    self.pe_credits += PARSED_EVENTS_CREDIT  # v20.8: KHÔNG cộng vào enh_credits nữa (nhãn sai)
                    self._add_credits(PARSED_EVENTS_CREDIT)
                else:
                    self._note_429()
            except requests.RequestException as e:
                last = self._safe(type(e).__name__)
                self.retries += 1
                self._note_retry("mạng", "parsed_events")
                time.sleep(min(30, 2 ** attempt) + random.random())
                continue
            if r.status_code in (400, 401, 403, 404, 405) or (r.status_code == 429 and is_quota_body(r.text[:300])):
                self.parsed_ok = False
                self.log(f"  [!] Helius Parsed Events không dùng được (HTTP {r.status_code}) – chuyển về lọc trước kiểu cũ")
                return None
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                self.retries += 1
                self._note_retry("HTTP 429" if r.status_code == 429 else "HTTP 5xx", "parsed_events")
                if r.status_code == 429 and RPC_POLICY.get("adaptive_429"):
                    self._pe_limiter.slow_down(float(RPC_POLICY.get("slowdown_factor", 0.75) or 0.75), 0.5)
                time.sleep(min(30, 2 ** attempt) + random.random())
                continue
            if r.status_code >= 400:
                last = f"HTTP {r.status_code}: {self._safe(r.text[:120])}"
                break
            try:
                data = r.json()
            except ValueError:
                last = "không phải JSON"
                continue
            if RPC_POLICY.get("adaptive_429"):
                self._pe_limiter.ramp_up(float(RPC_POLICY.get("ramp_up_after_s", 15) or 15), 0.1)
            return data if isinstance(data, list) else None
        self.log(f"  [!] Helius Parsed Events lỗi ({last})")
        return None

    def get_accounts(self, addresses: list[str]) -> list[dict | None]:
        out: list = []
        for i in range(0, len(addresses), 100):
            chunk = addresses[i:i + 100]
            res = self.call("getMultipleAccounts", [chunk, {
                "encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])
            out.extend((res or {}).get("value") or [None] * len(chunk))
        return out
