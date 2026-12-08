"""Tải dữ liệu từ RPC có ghi nhớ: chỉ lấy chữ ký/giao dịch mới so với lần trước."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from .cache import Cache
from .known import STABLE_MINTS, SYSTEM_PROGRAM, WSOL_MINT
from .parser import parse_transaction
from .rpc import RpcError, SolanaRpc, WorkerStopped
from .rpc import PREFETCH as _PF
from .rpc import stop_requested as _stop_req
from .splits import find_splits

SWAP_TYPES = {"SWAP", "BUY", "SELL", "CREATE_POOL", "ADD_LIQUIDITY", "WITHDRAW_LIQUIDITY"}
PREFILTER_NAME = {"parsed_events": "Helius Parsed Events, 10 credit / 100 chữ ký",
                  "enhanced": "Helius Enhanced, 100 credit / 100 chữ ký"}


def hint_from_enhanced(tx: dict) -> dict:
    """Rút gọn 1 giao dịch Helius Enhanced thành các 'chân' chuyển tiền [src, dst, amount, asset]."""
    legs = []
    for t in tx.get("nativeTransfers") or []:
        amt = (t.get("amount") or 0) / 1e9
        if amt > 0 and t.get("fromUserAccount") and t.get("toUserAccount"):
            legs.append([t["fromUserAccount"], t["toUserAccount"], round(amt, 9), "SOL"])
    for t in tx.get("tokenTransfers") or []:
        mint = t.get("mint")
        asset = "SOL" if mint == WSOL_MINT else STABLE_MINTS.get(mint)
        amt = float(t.get("tokenAmount") or 0)
        if asset and amt > 0 and t.get("fromUserAccount") and t.get("toUserAccount"):
            legs.append([t["fromUserAccount"], t["toUserAccount"], amt, asset])
    is_swap = (tx.get("type") or "").upper() in SWAP_TYPES or bool(tx.get("events", {}).get("swap"))
    if tx.get("transactionError"):  # v20.5 (L-d): giao dịch thất bại không chuyển tiền (chỉ mất phí) -> không cần tải
        return {"time": tx.get("timestamp"), "is_swap": False, "legs": [], "failed": True}
    return {"time": tx.get("timestamp"), "is_swap": is_swap, "legs": legs}


PARSED_SWAP_TYPES = {"swap", "buy", "sell", "create_pool", "add_liquidity", "remove_liquidity", "withdraw_liquidity"}
# v20.5 (M3'): Parsed Events chỉ có 6 loại summary; lệnh mua/bán pump.fun có thể không được gắn 'swap'. Nhận diện theo
# parsed.instructions[].programId (tài liệu parsed-response) + instructionName bắt đầu bằng buy/sell (KHÔNG tính create).
PUMP_PROGRAMS = {"6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "pump.fun",
                 "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "pump AMM"}


def _pump_trade(ps: dict) -> bool:
    for ins in ps.get("instructions") or []:
        if not isinstance(ins, dict) or ins.get("programId") not in PUMP_PROGRAMS:
            continue
        name = str(ins.get("instructionName") or "").lower()
        if name.startswith("buy") or name.startswith("sell"):
            return True
    return False


def hint_from_parsed(item: dict, pump_as_swap: bool = False) -> dict | None:
    """v20.4: 1 kết quả Helius Parsed Events ({signature, parserStatus, parsed}) -> 'chân' chuyển tiền như Enhanced.
    nativeTransfers giữ nguyên (lamports); tokenTransfers dùng rawTokenAmount / 10^decimals (thay tokenAmount).
    parserStatus khác OK (không tìm thấy / không giải mã được) -> None (không lưu gợi ý -> chữ ký đó sẽ được tải thẳng)."""
    if not isinstance(item, dict) or item.get("parserStatus") != "OK" or not isinstance(item.get("parsed"), dict):
        return None
    ps = item["parsed"]
    if str(ps.get("transactionStatus") or "").upper() == "ERROR" or ps.get("error"):
        # v20.5 (L-d): giao dịch thất bại -> không có chân chuyển tiền thật -> không tải chi tiết
        return {"time": ps.get("blockTime"), "is_swap": False, "legs": [], "failed": True}
    legs = []
    for t in ps.get("nativeTransfers") or []:
        amt = (t.get("amount") or 0) / 1e9
        if amt > 0 and t.get("fromUserAccount") and t.get("toUserAccount"):
            legs.append([t["fromUserAccount"], t["toUserAccount"], round(amt, 9), "SOL"])
    for t in ps.get("tokenTransfers") or []:
        mint = t.get("mint")
        asset = "SOL" if mint == WSOL_MINT else STABLE_MINTS.get(mint)
        try:
            amt = float(t.get("rawTokenAmount") or 0) / (10 ** int(t.get("decimals") or 0))
        except (TypeError, ValueError):
            amt = 0.0
        if asset and amt > 0 and t.get("fromUserAccount") and t.get("toUserAccount"):
            legs.append([t["fromUserAccount"], t["toUserAccount"], amt, asset])
    sm = ps.get("summary") or {}
    pdat = sm.get("parsedData") or {}
    is_swap = (str(sm.get("type") or "").lower() in PARSED_SWAP_TYPES
               or str(pdat.get("type") or "").lower() in PARSED_SWAP_TYPES)
    out = {"time": ps.get("blockTime"), "is_swap": is_swap, "legs": legs}
    if not is_swap and _pump_trade(ps):
        out["pump"] = True  # lệnh mua/bán pump.fun chưa được gắn 'swap' (đếm để đo; map.pump_as_swap=true -> coi là swap)
        if pump_as_swap:
            out["is_swap"] = True
    return out


def select_detail_sigs(address: str, sigs: list[str], hints: dict[str, dict], min_sol: float,
                       split_min_wallets: int = 5, split_window_s: int = 600, split_min_sol: float = 0.05,
                       sol_price: float = 150.0, keep_oldest: int = 10,
                       pump_as_swap: bool = False) -> tuple[list[str], dict]:
    """Chọn chữ ký cần tải chi tiết cho ví dev bận rộn.
    Giữ: (1) giao dịch có chân chuyển SOL/stable của ví >= min_sol (không phải swap);
         (2) giao dịch thuộc cụm CHIA TIỀN (>= N ví nhận trong X phút, mỗi lệnh >= split_min_sol);
         (3) vài giao dịch cũ nhất (thường là lúc được nạp vốn); (4) chữ ký chưa có gợi ý."""
    keep, no_hint = [], []
    out_events = []
    big = set()
    pump_n, pump_big = 0, 0
    for sig in sigs:
        h = hints.get(sig)
        if h is None:
            no_hint.append(sig)
            continue
        if h.get("pump"):
            pump_n += 1
            if pump_as_swap:  # v20.6 (L-1): áp dụng cấu hình lúc ĐỌC (cache giữ cờ thô) -> tắt cờ là hoàn lại ngay
                continue
        if h.get("is_swap"):
            continue
        mx = 0.0
        for src, dst, amt, asset in h.get("legs") or []:
            if address not in (src, dst) or src == dst:
                continue
            eq = amt if asset == "SOL" else amt / (sol_price or 1)
            mx = max(mx, eq)
            if src == address and asset == "SOL":
                out_events.append((h.get("time"), dst, eq, sig))
        if mx >= min_sol:
            big.add(sig)
            if h.get("pump"):
                pump_big += 1
    split_sigs = {s for c in find_splits(out_events, split_min_wallets, split_window_s, split_min_sol)
                  for s in c["sigs"]}
    oldest = set(sigs[:keep_oldest])
    nh = set(no_hint)  # v20.5 (L-g): dựng 1 lần (trước: set(no_hint) cho TỪNG chữ ký -> O(n²))
    keep = [s for s in sigs if s in big or s in split_sigs or s in oldest or s in nh]
    return keep, {"big": len(big), "split": len(split_sigs - big), "no_hint": len(no_hint),
                  "skipped": len(sigs) - len(keep), "pump": pump_n, "pump_big": pump_big}


class Fetcher:
    enhanced_break_even = 1.0  # v20.3: flag_rules.json -> map.enhanced_break_even (0 = luôn lọc trước như v20.2)

    def __init__(self, rpc: SolanaRpc, cache: Cache, max_sigs: int = 1000, max_txs: int = 150,
                 seed_multiplier: int = 3, resync_hours: float = 12.0, refresh: bool = False,
                 seed_max_sigs: int = 10000, seed_detail_min_sol: float = 0.5, seed_max_txs: int = 3000,
                 resync_hours_seed: float = 2.0, resync_hours_watch: float = 1.0, watch: set | None = None,
                 split_params: tuple = (5, 600, 0.05), sol_price: float = 150.0,
                 include_stables: bool = True, log=print):
        self.rpc = rpc
        self.cache = cache
        self.max_sigs = max_sigs
        self.max_txs = max_txs
        self.seed_multiplier = seed_multiplier
        # ví dev: quét chữ ký tới tận giao dịch ĐẦU TIÊN (để thấy ví nạp vốn ban đầu)
        self.seed_max_sigs = seed_max_sigs
        self.seed_detail_min_sol = seed_detail_min_sol
        self.seed_max_txs = seed_max_txs
        self.resync_hours = resync_hours
        self.resync_hours_seed = resync_hours_seed
        self.resync_hours_watch = resync_hours_watch
        self.watch = set(watch or ())
        self.split_params = split_params
        self.sol_price = sol_price
        self.prefilter: dict[str, dict] = {}  # thống kê lọc trước theo ví dev
        self.refresh = refresh
        self.include_stables = include_stables
        self.log = log
        self.done: set[str] = set()
        self.new_txs = 0
        self.new_sigs = 0
        self.errors: list[str] = []
        self.failed: set[str] = set()
        self.progress = 0

    # ------------------------------------------------------------------
    def ensure(self, address: str, is_seed: bool = False, prefer: str = "both") -> bool:
        """Đảm bảo cache có dữ liệu (mới) của địa chỉ. Mỗi địa chỉ chỉ xử lý 1 lần/lượt chạy.
        Trả về False nếu lỗi RPC."""
        if address in self.done:
            return address not in self.failed
        self.done.add(address)
        limit_sigs = self.seed_max_sigs if is_seed else self.max_sigs
        limit_txs = self.max_txs * (self.seed_multiplier if is_seed else 1)
        sync = self.cache.get_sync(address)
        hours = (self.resync_hours_watch if address in self.watch else
                 self.resync_hours_seed if is_seed else self.resync_hours)
        stale = (sync is None or self.refresh
                 or (time.time() - (sync.get("last_sync") or 0)) > hours * 3600
                 or (is_seed and not sync.get("reached_end")))  # ví dev: mỗi lần chạy liệt kê thêm phần cũ hơn
        try:
            if is_seed and self.refresh:
                self.cache.reset_seed_scan(address)
            if stale:
                self._sync_signatures(address, sync if not self.refresh else None, limit_sigs,
                                      deep_chunk=limit_sigs if is_seed else None)
            if is_seed:
                self._fetch_seed_txs(address, limit_txs)
            else:
                self._fetch_txs(address, limit_txs, prefer)
        except RpcError as e:
            msg = f"{address[:6]}…: {e}"
            self.errors.append(msg)
            self.failed.add(address)
            self.log(f"    [!] Lỗi RPC với {msg} (bỏ qua, lần sau chạy lại sẽ thử tiếp)")
            return False
        self.progress += 1
        if self.progress % 10 == 0:
            self.log(f"    … đã xử lý {self.progress} ví · {self.new_txs} giao dịch mới · {self.rpc.calls} request")
        return True

    def activity(self, address: str) -> dict:
        """Mật độ giao dịch (để nhận diện ví hub/dịch vụ)."""
        return self.cache.activity(address, self.max_sigs)

    def _sync_signatures(self, address: str, sync: dict | None, limit: int, deep_chunk: int | None = None) -> None:
        """deep_chunk (ví dev): mỗi lần chạy lấy thêm tối đa X chữ ký CŨ HƠN (quét dần), thay vì dừng ở tổng X.
        v20: phần gọi RPC tách riêng (_list_signatures) -> tải trước được ở luồng phụ; ghi bộ nhớ ở luồng chính."""
        pre = self._take_prefetch(address, sync, limit, deep_chunk)
        if pre is None:
            total0 = len(self.cache.address_sigs(address, ok_only=False))
            pre = self._list_signatures(address, sync, limit, deep_chunk, total0)
        self._save_listing(address, pre)

    def _save_listing(self, address: str, pre: dict) -> None:
        for page in pre["pages"]:
            self.cache.save_sigs(address, page)
        self.new_sigs += pre["got"]
        self.cache.set_sync(address, pre["newest_sig"], pre["newest_slot"], pre["oldest_sig"], pre["reached_end"])

    def _list_signatures(self, address: str, sync: dict | None, limit: int, deep_chunk: int | None, total0: int) -> dict:
        """CHỈ gọi RPC (không đọc/ghi bộ nhớ): các trang chữ ký mới hơn lần trước (+ phần cũ hơn nếu chưa tới đáy)."""
        newest_sig = sync["newest_sig"] if sync else None
        newest_slot = sync["newest_slot"] if sync else None
        oldest_sig = sync["oldest_sig"] if sync else None
        reached_end = bool(sync["reached_end"]) if sync else False
        got = 0
        pages: list[list[dict]] = []
        seen: set = set()

        def keep(page):
            pages.append(page)
            n_new = 0
            for p in page:
                if p.get("signature") not in seen:
                    seen.add(p.get("signature"))
                    n_new += 1
            return n_new
        if sync and newest_sig:
            # 1) chỉ lấy chữ ký MỚI hơn lần trước
            before = None
            first = True
            while got < limit:
                if _stop_req():  # v20.1: Ctrl+C / bước xong -> luồng tải trước dừng giữa các trang
                    raise WorkerStopped("dừng tải trước")
                page = self.rpc.get_signatures(address, before=before, until=newest_sig)
                if not page:
                    break
                keep(page)
                got += len(page)
                if first:
                    newest_sig, newest_slot = page[0]["signature"], page[0].get("slot")
                    first = False
                before = page[-1]["signature"]
                if len(page) < 1000:
                    break
            total = total0 + got
        else:
            before = None
            while got < limit:
                if _stop_req():  # v20.1: Ctrl+C / bước xong -> luồng tải trước dừng giữa các trang
                    raise WorkerStopped("dừng tải trước")
                page = self.rpc.get_signatures(address, before=before)
                if not page:
                    reached_end = True
                    break
                keep(page)
                if got == 0:
                    newest_sig, newest_slot = page[0]["signature"], page[0].get("slot")
                got += len(page)
                before = oldest_sig = page[-1]["signature"]
                if len(page) < 1000:
                    reached_end = True
                    break
            total = max(total0, got) if not sync else total0 + got
        # 2) nếu chưa tới đáy lịch sử và còn hạn mức -> lấy sâu thêm về quá khứ
        deep_got = 0
        while not reached_end and oldest_sig and (deep_got < deep_chunk if deep_chunk else total < limit):
            page = self.rpc.get_signatures(address, before=oldest_sig)
            if not page:
                reached_end = True
                break
            keep(page)
            total += len(page)
            got += len(page)
            deep_got += len(page)
            oldest_sig = page[-1]["signature"]
            if len(page) < 1000:
                reached_end = True
        return {"pages": pages, "got": got, "newest_sig": newest_sig, "newest_slot": newest_slot,
                "oldest_sig": oldest_sig, "reached_end": reached_end, "key": (bool(sync), limit, deep_chunk)}

    # -- v20: tải trước song song danh sách chữ ký của vài ví sắp mở rộng ---------------------------
    prefetch_n = 0
    _pre: dict | None = None
    _pre_ex = None

    def prefetch(self, addresses: list[str]) -> int:
        """Gửi trước (luồng phụ) việc liệt kê chữ ký của các ví sắp được mở rộng – mọi request vẫn qua bộ giới hạn
        tốc độ chung. Chỉ ví trung gian cần đồng bộ lại (ví dev & ví đã xử lý trong lượt bỏ qua). Trả về số ví đã gửi."""
        if not self.prefetch_n or self.refresh:
            return 0
        if self._pre is None:
            import threading
            from concurrent.futures import ThreadPoolExecutor
            self._pre = {}
            self._pre_stop = threading.Event()
            self._pre_ex = ThreadPoolExecutor(max_workers=max(1, int(self.prefetch_n)), thread_name_prefix="tai_truoc")
        from .rpc import run_with_stop
        sent = 0
        cap = 4 * self.prefetch_n
        for a in addresses:
            if a in self.done or a in self._pre:
                continue
            # v20.2: chỉ gửi khi còn luồng rảnh – không xếp hàng việc tải trước (dễ phí credit + tranh lượt với luồng chính)
            if sum(1 for _, f_ in self._pre.values() if not f_.done()) >= max(1, int(self.prefetch_n)):
                break
            if len(self._pre) >= cap:
                self._evict_prefetch(cap - 1)  # v20.1: đầy -> bỏ mục cũ nhất (LRU), không tắt hẳn tải trước
                if len(self._pre) >= cap:
                    continue
            sync = self.cache.get_sync(a)
            hours = self.resync_hours_watch if a in self.watch else self.resync_hours
            if sync is not None and (time.time() - (sync.get("last_sync") or 0)) <= hours * 3600:
                continue  # còn mới -> ensure() không gọi RPC liệt kê
            total0 = len(self.cache.address_sigs(a, ok_only=False)) if sync else 0
            self._pre[a] = (sync, self._pre_ex.submit(run_with_stop, self._pre_stop, self._list_signatures, a, sync,
                                                      self.max_sigs, None, total0))
            sent += 1
        self.prefetched = getattr(self, "prefetched", 0) + sent
        _PF["sent"] += sent
        return sent

    def _evict_prefetch(self, keep_n: int) -> int:
        """Bỏ các mục tải trước cũ nhất (dict giữ thứ tự thêm vào) cho tới khi còn keep_n mục."""
        n = 0
        for a in list(self._pre):
            if len(self._pre) <= max(0, keep_n):
                break
            f = self._pre[a][1]
            if f.done() or f.cancel():  # v20.2: không bỏ mục ĐANG tải (credit đã tiêu, kết quả sắp có)
                self._pre.pop(a)
                n += 1
        self.prefetch_dropped = getattr(self, "prefetch_dropped", 0) + n
        _PF["dropped"] += n
        return n

    def prune_prefetch(self, keep) -> int:
        """v20.1: bỏ ví đã tải trước nhưng KHÔNG còn trong hàng đợi (bị cắt tầng, hết giờ, ví dịch vụ, ví dev đã xong).
        Ví chưa bắt đầu tải thì huỷ luôn (không tốn credit). Trả về số mục đã bỏ."""
        if not self._pre:
            return 0
        keep = set(keep or ())
        gone = [a for a in self._pre if a not in keep]
        for a in gone:
            _, f = self._pre.pop(a)
            f.cancel()
        self.prefetch_dropped = getattr(self, "prefetch_dropped", 0) + len(gone)
        _PF["dropped"] += len(gone)
        return len(gone)

    def _take_prefetch(self, address: str, sync, limit, deep_chunk):
        if not self._pre or address not in self._pre:
            return None
        sync0, fut = self._pre.pop(address)
        same = (sync0 or {}).get("newest_sig") == (sync or {}).get("newest_sig") and limit == self.max_sigs and not deep_chunk
        try:
            res = fut.result()
        except KeyboardInterrupt:
            raise
        except Exception:  # noqa: BLE001 – lỗi ở luồng phụ -> tải lại bình thường ở luồng chính
            return None
        if not same:
            return None
        self.prefetch_used = getattr(self, "prefetch_used", 0) + 1
        _PF["used"] += 1
        return res

    def close_prefetch(self) -> None:
        ev = getattr(self, "_pre_stop", None)
        if ev is not None:
            ev.set()  # v20.1: luồng tải trước đang chạy dừng ở trang kế tiếp (không tiêu thêm credit)
        if self._pre_ex is not None:
            for _, f in (self._pre or {}).values():
                f.cancel()
            self._pre_ex.shutdown(wait=False, cancel_futures=True)
            self._pre_ex, self._pre = None, None

    def _fetch_seed_txs(self, address: str, fallback_limit: int) -> None:
        """Ví dev: lọc trước bằng gợi ý rẻ (Helius Enhanced) rồi chỉ tải chi tiết giao dịch đáng kể.

        Quét DẦN lịch sử qua nhiều lần chạy: mỗi lần xét các chữ ký MỚI + một khúc X chữ ký CŨ HƠN con trỏ
        (X = --seed-max-sigs-scan), rồi lưu con trỏ (slot/chữ ký cũ nhất đã xét) vào bộ nhớ.
        Khúc nào đã có sẵn gợi ý trong bộ nhớ (không tốn RPC) thì đi tiếp khúc sau ngay trong lần chạy này."""
        pairs = self.cache.address_sigs(address)  # (sig, slot) cũ -> mới
        sync = self.cache.get_sync(address) or {}
        sc = self.cache.get_seed_scan(address) or {}
        bs = max(1, self.rpc.cfg.batch_size)
        # v20.5 (L-f): lọc trước được nếu Parsed Events HOẶC Enhanced dùng được (trước: chỉ xét Enhanced)
        has_enh = (getattr(self.rpc, "enhanced_available", lambda: False)()
                   or (self.prefilter_api_cfg != "enhanced"
                       and getattr(self.rpc, "parsed_events_available", lambda: False)()))
        st_all = {"total": len(pairs), "big": 0, "split": 0, "no_hint": 0, "skipped": 0, "already": 0,
                  "fetched": 0, "hint_calls": 0, "chunks": 0, "pump": 0, "pump_big": 0, "deferred": 0}
        cursor = sc.get("cursor_slot")
        oldest = [s for s, _ in pairs[:10]]  # vài giao dịch cũ nhất (lúc được nạp vốn)
        n, w, m = self.split_params
        budget = self.seed_max_txs
        prev_idx = None  # khúc lần lặp trước bắt đầu ở đây (để không đếm trùng)
        idx = 0
        while True:
            if cursor is None:
                idx = max(0, len(pairs) - self.seed_max_sigs)
            else:
                below = sum(1 for _, sl in pairs if (sl or 0) < cursor)
                idx = max(0, below - self.seed_max_sigs)
            part = pairs[idx:] if prev_idx is None else pairs[idx:prev_idx]
            window = list(dict.fromkeys((oldest if prev_idx is None else []) + [s for s, _ in part]))
            prev_idx = idx
            known = self.cache.known_txs(window)
            todo = [s for s in window if s not in known]
            if todo and not has_enh:
                # không có Helius: không lọc trước được -> cách cũ (giao dịch cũ nhất + mới nhất)
                self.prefilter[address] = {"total": len(pairs), "mode": "không lọc trước (không có Helius)"}
                self._fetch_txs(address, fallback_limit, "both")
                return
            hints = self.cache.known_hints(todo)
            need = [s for s in todo if s not in hints]
            # v20.3: gợi ý Enhanced đã lưu theo chữ ký (cache.db -> sig_hints, không hết hạn) -> chỉ phần CHƯA có gợi ý tốn
            # credit. Hoà vốn tính trên đúng phần đó: tiết kiệm (getTransaction không phải tải) / chi phí Enhanced.
            direct = self._enhanced_not_worth(address, need, budget, st_all)
            spent = bool(need)  # v20.4 (L1): khúc này tốn credit (lọc trước HOẶC tải thẳng) -> dừng sau khúc này
            if direct:
                # tải thẳng (rẻ hơn lọc trước) – có luôn dữ liệu đầy đủ. v20.4 (L2): 1 luồng, đi qua bộ giới hạn tốc độ
                # chung (gói Free) để không dồn ~10 lần số request vào cùng lúc như lọc trước
                self._download(direct, workers=1)
                st_all["direct"] = st_all.get("direct", 0) + len(direct)
                st_all["fetched"] += len(direct)
                budget -= len(direct)
                ds = set(direct)
                todo = [s for s in todo if s not in ds]
                need = []
            ok = True
            from .rpc import prefilter_credit_total as _ect  # v20.8: PE + Enhanced (trước PE bị cộng vào enh)
            e0 = _ect()
            api = self._prefilter_api()
            if need:
                self.log(f"    lọc trước {len(need)} giao dịch của ví dev ({PREFILTER_NAME.get(api, api)})…")
            deferred: set = set()
            for i in range(0, len(need), 100):
                chunk = need[i:i + 100]
                got, api = self._prefilter_chunk(chunk, api)
                st_all["hint_calls"] += 1
                if got is None:
                    ok = False
                    # v20.5 (L-a): lỗi tạm (5xx/mạng hết lượt thử, kết quả hỏng) -> KHÔNG tải thẳng phần chưa lọc (tới
                    # ~seed_max_txs credit); hoãn tới lượt sau (con trỏ không tiến, chữ ký vẫn là 'mới')
                    deferred = {s for s in need[i:] if s not in hints}
                    break
                self.cache.save_hints(got)
                hints.update(got)
            if deferred:
                # v20.6 (L-2): đếm số LƯỢT liên tiếp bị hoãn (cache.db meta). Đủ prefilter_fail_runs lượt -> cảnh báo rõ trong
                # tóm tắt + run_log và tải thẳng CÓ TRẦN (≤ direct_max_txs, ≤ quỹ còn lại) phần mới nhất để ví dev vẫn tiến.
                streak = self._defer_streak(address) + (0 if st_all.get("defer_counted") else 1)
                if not st_all.get("defer_counted"):
                    self._set_defer_streak(address, streak)
                    st_all["defer_counted"] = True
                st_all["defer_streak"] = streak
                nrun = int(self.prefilter_fail_runs or 0)
                cap = max(0, min(int(self.direct_max_txs or 0), budget))
                fb: list = []
                if nrun and streak >= nrun and cap:
                    order = [s for s in todo if s in deferred]
                    fb = order[-cap:]  # mới nhất trước tiên
                    self._download(fb, workers=1)
                    st_all["direct"] = st_all.get("direct", 0) + len(fb)
                    st_all["fetched"] += len(fb)
                    budget -= len(fb)
                    deferred -= set(fb)
                    st_all["warn"] = (f"⚠ lọc trước lỗi {streak} lượt liên tiếp – đã tải thẳng {len(fb)} giao dịch mới nhất "
                                      f"(trần {cap}); còn hoãn {len(deferred)}. Kiểm tra Helius (Parsed Events/Enhanced).")
                elif nrun and streak >= nrun:
                    st_all["warn"] = f"⚠ lọc trước lỗi {streak} lượt liên tiếp – hết quỹ tải thẳng, hoãn {len(deferred)} chữ ký"
                st_all["deferred"] += len(deferred)
                done_fb = set(fb)
                todo = [s for s in todo if s not in deferred and s not in done_fb]
                self.log(f"    lọc trước lỗi tạm – hoãn {len(deferred)} chữ ký tới lượt sau (không tải thẳng)"
                         + (f" · lượt hoãn liên tiếp: {streak}" if streak > 1 else ""))
                if st_all.get("warn"):
                    self.log("    " + st_all["warn"])
            if need:
                st_all["prefilter_api"] = api
            st_all["enh_credit"] = st_all.get("enh_credit", 0.0) + (_ect() - e0)
            st_all["enh_sigs"] = st_all.get("enh_sigs", 0) + len(need)
            chosen, st = select_detail_sigs(address, todo, hints, self.seed_detail_min_sol, n, w, m, self.sol_price,
                                            pump_as_swap=bool(self.pump_as_swap))
            chosen = chosen[:budget]
            if need:
                st_all["enh_chosen"] = st_all.get("enh_chosen", 0) + len(set(chosen) & set(need))
            budget -= len(chosen)
            for k in ("big", "split", "no_hint", "skipped", "pump", "pump_big"):
                st_all[k] += st.get(k, 0)
            st_all["already"] += len(known)
            st_all["fetched"] += len(chosen)
            st_all["chunks"] += 1
            self._download(chosen)
            if not ok:
                break
            new_cursor = pairs[idx][1] if pairs else None
            at_start = idx == 0
            cursor = new_cursor
            self.cache.set_seed_scan(address, new_cursor, pairs[idx][0] if pairs else None,
                                     at_start and bool(sync.get("reached_end")),
                                     (sc.get("skipped_total") or 0) + st_all["skipped"],
                                     (sc.get("fetched_total") or 0) + st_all["fetched"])
            # khúc vừa rồi không tốn credit lọc trước / tải thẳng (đã có gợi ý) -> đi tiếp khúc cũ hơn ngay; ngược lại để
            # lần sau. v20.4 (L1): v20.3 đặt need=[] sau khi tải thẳng nên đi tiếp khúc cũ hơn ngay trong lượt (thêm tới
            # ~seed_max_txs credit / ví dev) – nay tải thẳng cũng tính là đã tốn credit -> dừng.
            if at_start or spent or budget <= 0:
                break
        if not st_all.get("defer_counted") and self._defer_streak(address):
            self._set_defer_streak(address, 0)  # v20.6 (L-2): lượt này lọc trước bình thường -> xoá chuỗi lỗi
        st_all.pop("defer_counted", None)
        scanned = sum(1 for _, sl in pairs if cursor is None or (sl or 0) >= cursor)
        st_all["scanned"] = scanned
        st_all["history_pct"] = round(100.0 * scanned / len(pairs), 1) if pairs else 100.0
        st_all["history_at_start"] = bool(idx == 0 and sync.get("reached_end"))
        st_all["rpc_saved"] = -(-st_all["skipped"] // bs)  # số lượt getTransaction không phải gọi
        st_all["batch_size"] = bs
        self.prefilter[address] = st_all
        from .rpc import credit_weight
        wtx = float(credit_weight("getTransaction") or 1)
        st_all["credit_saved"] = round(st_all.get("enh_sigs", 0) * wtx - st_all.get("enh_credit", 0.0)
                                       - st_all.get("enh_chosen", 0) * wtx, 1) if st_all.get("enh_sigs") else 0.0
        self.log(f"    ví dev: {len(pairs)} chữ ký · đã xét {scanned} ({st_all['history_pct']}%) · "
                 f"tải chi tiết {st_all['fetched']} (≥{self.seed_detail_min_sol} SOL: {st_all['big']}, "
                 f"chia tiền: {st_all['split']}) · bỏ qua {st_all['skipped']} · tiết kiệm ~{st_all['rpc_saved']} lượt RPC"
                 + (f" · {'Parsed Events' if st_all.get('prefilter_api') == 'parsed_events' else 'Enhanced'} "
                    f"{st_all['enh_sigs']} chữ ký mới ≈{st_all['enh_credit']:,.0f} credit" if st_all.get("enh_sigs") else
                    " · lọc trước 0 credit (mọi chữ ký đã có gợi ý trong bộ nhớ)" if has_enh else "")
                 + (f" · tải thẳng {st_all['direct']} giao dịch (rẻ hơn lọc trước)" if st_all.get("direct") else "")
                 + (f" · pump.fun chưa gắn swap: {st_all['pump']} ("
                    + ("bỏ qua theo map.pump_as_swap" if self.pump_as_swap else
                       f"tải chi tiết vì ≥{self.seed_detail_min_sol} SOL: {st_all['pump_big']}; map.pump_as_swap=true để bỏ qua")
                    + ")"
                    if st_all.get("pump") else (" · pump.fun chưa gắn swap: 0" if st_all.get("enh_sigs") else ""))  # v20.8
                 + (f" · hoãn {st_all['deferred']} chữ ký (lọc trước lỗi tạm)" if st_all.get("deferred") else ""))

    prefilter_api_cfg = "parsed_events"  # v20.4: map.prefilter_api: 'parsed_events' (mặc định) | 'enhanced'
    direct_max_txs = 500  # v20.4 (L2): tải thẳng tối đa N giao dịch / khúc (nhiều hơn -> lọc trước, ít request hơn)
    prefilter_fail_runs = 3  # v20.6 (L-2): map.prefilter_fail_runs – sau N lượt hoãn liên tiếp -> cảnh báo + tải thẳng có trần

    def _defer_streak(self, address: str) -> int:
        try:
            r = self.cache.conn.execute("SELECT v FROM meta WHERE k=?", (f"prefilter_defer|{address}",)).fetchone()
            return int(r[0]) if r and r[0] else 0
        except Exception:  # noqa: BLE001
            return 0

    def _set_defer_streak(self, address: str, n: int) -> None:
        try:
            with self.cache.lock:
                self.cache.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (f"prefilter_defer|{address}", str(int(n))))
                self.cache.conn.commit()
        except Exception:  # noqa: BLE001
            pass

    pump_as_swap = False  # v20.5 (M3'): map.pump_as_swap – coi lệnh mua/bán pump.fun (Parsed Events) là swap (bỏ qua)

    def _prefilter_api(self) -> str:
        rpc = getattr(self, "rpc", None)
        pe = getattr(rpc, "parsed_events_available", lambda: False)()
        if self.prefilter_api_cfg != "enhanced" and pe:
            return "parsed_events"
        if pe and not getattr(rpc, "enhanced_available", lambda: False)():
            return "parsed_events"  # v20.5 (L-f): chọn 'enhanced' nhưng Enhanced hỏng (vd. 403) -> vẫn dùng Parsed Events
        return "enhanced"

    def _prefilter_chunk(self, chunk: list[str], api: str) -> tuple[dict | None, str]:
        """Gợi ý cho ≤100 chữ ký: Parsed Events (10 credit) -> nếu không dùng được thì Enhanced cũ (100 credit)."""
        if api == "parsed_events":
            res = self.rpc.parsed_events_transactions(chunk)
            if res is not None:
                got = {}
                same_len, cset = len(res) == len(chunk), set(chunk)
                for k, it in enumerate(res):
                    if not isinstance(it, dict):
                        continue
                    # v20.5 (L-c): thiếu 'signature' -> ghép theo thứ tự (tài liệu: kết quả cùng thứ tự đầu vào)
                    sig = it.get("signature") or (chunk[k] if same_len else None)
                    if not sig or sig not in cset:
                        continue
                    h = hint_from_parsed(it)  # v20.6 (L-1): lưu gợi ý THÔ; pump_as_swap áp dụng trong select_detail_sigs
                    if h is not None:
                        got[sig] = h
                return got, api
            if getattr(self.rpc, "parsed_ok", True):
                return None, api  # lỗi tạm (mạng / 5xx hết lượt thử) -> dừng như Enhanced cũ
            api = "enhanced"  # Parsed Events không dùng được -> đường cũ
        res = self.rpc.enhanced_transactions(chunk)
        if res is None:
            return None, api
        return {tx.get("signature"): hint_from_enhanced(tx) for tx in res if tx.get("signature")}, api

    def _enhanced_not_worth(self, address: str, need: list[str], budget: int, st_all: dict) -> list[str]:
        """v20.3: hoà vốn của lọc trước CHỈ tính trên phần chưa có gợi ý (`need`).
        tiết kiệm = số giao dịch KHÔNG phải tải × credit getTransaction (ước tính tỉ lệ bỏ qua theo các lần trước của ví dev
        này, mặc định 90%); chi phí = số lần gọi Enhanced × credit Enhanced. tiết kiệm / chi phí < map.enhanced_break_even
        (mặc định 1.0) VÀ số chữ ký <= quỹ tải chi tiết còn lại -> tải thẳng (trả về danh sách); ngược lại trả [] (lọc trước).
        Vd. Gamma: 1 chữ ký mới -> Enhanced tốn 100 credit, tải thẳng 1 credit.
        v20.4: chi phí theo đường lọc trước thật sự dùng (Parsed Events 10 / Enhanced 100 credit mỗi lần); tải thẳng chỉ
        khi <= direct_max_txs giao dịch. Với Parsed Events: tải thẳng chỉ khi <= ~11 chữ ký mới (10 credit vs ~0.9/giao dịch)."""
        if not need:
            return []
        be = float(getattr(self, "enhanced_break_even", 1.0) or 0)
        if be <= 0:
            return []
        from .rpc import ENHANCED_CREDIT, credit_weight
        wtx = float(credit_weight("getTransaction") or 1)
        per_call = (getattr(getattr(self, "rpc", None), "prefilter_credit_per_call", None)
                    or (lambda api="": float(ENHANCED_CREDIT)))(self._prefilter_api())
        cost = -(-len(need) // 100) * float(per_call)
        sc = self.cache.get_seed_scan(address) or {}
        sk, fe = float(sc.get("skipped_total") or 0), float(sc.get("fetched_total") or 0)
        skip_rate = sk / (sk + fe) if (sk + fe) >= 200 else 0.9
        saved = len(need) * skip_rate * wtx
        ratio = saved / cost if cost else 99.0
        st_all["enh_ratio"] = round(ratio, 2)
        # v20.4 (L2): tải thẳng tốn ~10 lần số request (lô 10 giao dịch so với 100 chữ ký / lần lọc) -> chỉ tải thẳng
        # khi số giao dịch <= direct_max_txs (gói Free 10 req/s dễ dính 429)
        if ratio >= be or len(need) > max(0, budget) or len(need) > int(self.direct_max_txs or 0):
            return []
        return list(need)

    def _fetch_txs(self, address: str, limit: int, prefer: str = "both") -> None:
        sigs = [s for s, _ in self.cache.address_sigs(address)]
        if len(sigs) > limit and prefer == "old":
            # ví được tìm thấy khi truy ngược nguồn vốn -> giao dịch cũ nhất quan trọng nhất
            chosen = sigs[:limit]
        elif len(sigs) > limit:
            half = limit // 2
            # ưu tiên giao dịch CŨ NHẤT (thường là lúc được nạp vốn) + MỚI NHẤT
            chosen = list(dict.fromkeys(sigs[:half] + sigs[-(limit - half):]))
        else:
            chosen = sigs
        known = self.cache.known_txs(chosen)
        self._download([s for s in chosen if s not in known])

    def _download(self, missing: list[str], workers: int | None = None) -> None:
        if not missing:
            return
        bs = max(1, getattr(self.rpc, "tx_batch_size", lambda: self.rpc.cfg.batch_size)())
        chunks = [missing[i:i + bs] for i in range(0, len(missing), bs)]

        def work(chunk):
            return chunk, self.rpc.get_transactions(chunk)

        with ThreadPoolExecutor(max_workers=max(1, workers or self.rpc.cfg.workers)) as ex:
            for chunk, results in ex.map(work, chunks):
                for sig, tx in zip(chunk, results):
                    if tx is None:
                        continue  # lần sau thử lại
                    p = parse_transaction(tx, sig, include_stables=self.include_stables)
                    if p:
                        self.cache.save_tx(p)
                        self.new_txs += 1
                self.cache.commit()

    # ------------------------------------------------------------------
    def accounts(self, addresses: list[str]) -> dict[str, dict]:
        known = self.cache.get_accounts(addresses)
        missing = [a for a in addresses if a not in known]
        if missing:
            try:
                vals = self.rpc.get_accounts(missing)
            except RpcError as e:
                self.errors.append(f"getMultipleAccounts: {e}")
                return known
            rows = {}
            for a, v in zip(missing, vals):
                if v is None:
                    rows[a] = {"exists": False, "owner": None, "executable": False, "lamports": 0}
                else:
                    rows[a] = {"exists": True, "owner": v.get("owner"),
                               "executable": bool(v.get("executable")), "lamports": v.get("lamports")}
            self.cache.save_accounts(rows)
            known.update(rows)
        return known


def is_wallet_account(info: dict | None) -> bool:
    """Ví người dùng = tài khoản do System Program sở hữu (hoặc đã đóng/không tồn tại)."""
    if not info:
        return True
    if not info.get("exists"):
        return True
    return info.get("owner") == SYSTEM_PROGRAM and not info.get("executable")
