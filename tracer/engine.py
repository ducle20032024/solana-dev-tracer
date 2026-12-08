"""Truy vết BFS nhiều tầng + quy tắc dừng ở ví sàn CEX, dựng đồ thị bong bóng."""
from __future__ import annotations

import heapq
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .fetcher import is_wallet_account
from .labels import LabelBook
from .parser import Transfer
from .splits import find_splits


# Lý do dừng của từng nhánh (lá)
STOP_REASONS = {
    "cex": "Ví sàn CEX (gắn nhãn, dừng)",
    "stop_label": "Nhãn riêng: dừng",
    "hub": "HUB – soi tay (quá nhiều đối tác VÀ giao dịch quá dày)",
    "service": "Dịch vụ đã biết (bot/bridge/airdrop) – dừng",
    "service_suspect": "DỊCH VỤ (nghi): giao dịch cực dày – dừng",
    "no_further": "Không còn giao dịch đủ điều kiện",
    "merged": "Chỉ nối vào ví đã có trong bản đồ",
    "max_depth": "Chạm giới hạn số tầng",
    "node_cap": "Chạm giới hạn tổng số ví (--max-nodes)",
    "time_budget": "Hết thời gian cho phép (--time-budget)",
    "rpc_error": "Lỗi tải dữ liệu (chạy lại để thử tiếp)",
    "cex_deposit": "NẠP SÀN (nghi): chuyển ≥ 90% tiền nhận vào 1 sàn trong 24h – coi như ví sàn, dừng",
    "too_deep": "Dừng: quá sâu (vượt --max-queue-depth tầng)",
    "small": "Nhánh nhỏ (dưới ngưỡng SOL) – không đi tiếp",
    "queue_cap": "Hàng đợi đầy (giữ các nhánh nhiều SOL nhất) – không đi tiếp",
}


@dataclass
class Params:
    max_depth: int = 0  # 0 = không giới hạn tầng (đi tới khi gặp sàn / hết đường)
    max_nodes: int = 1500  # giới hạn mềm: số ví tối đa cho MỖI ví dev
    time_budget: float = 0.0  # giây cho MỖI ví dev; 0 = không giới hạn
    hub_tx_per_day: float = 200.0  # hub = > X giao dịch/ngày VÀ > Y đối tác
    hub_counterparties: int = 40
    service_tx_per_day: float = 5000.0  # > X giao dịch/ngày -> "DỊCH VỤ (nghi)", dừng nhánh (0 = tắt)
    split_min_wallets: int = 5  # chia tiền: gửi cho >= N ví ...
    split_window_min: float = 10.0  # ... trong vòng X phút ...
    split_min_sol: float = 0.05  # ... mỗi lệnh >= Y SOL -> theo tất cả, bỏ qua --top
    direction: str = "both"  # in | out | both
    min_sol: float = 0.1
    top_n: int = 10
    dust: float = 0.001
    include_stables: bool = True
    sol_price: float = 150.0  # quy đổi USDC/USDT -> SOL để tính kích thước bong bóng
    max_sigs_per_edge: int = 8
    # hàng đợi ưu tiên (v7): ví nhiều SOL trước, rồi ví có cờ/cảnh báo, rồi tầng thấp
    max_queue_depth: int = 12  # không mở rộng ví sâu hơn N tầng (0 = không giới hạn); vẫn hiện như lá
    child_min_sol_near: float = 0.1  # hop 1..near_hops dùng ngưỡng nhỏ
    near_hops: int = 2
    child_min_sol: float = 1.0  # nhánh < X SOL: vẫn hiện (lá) nhưng không đi tiếp (trừ ví nhận từ cụm chia tiền)
    queue_cap: int = 1000  # tối đa X ví chờ / ví dev; thừa -> bỏ nhánh ít SOL nhất
    distributor_links: int = 40  # PHÂN PHỐI: >= X đối tác ...
    distributor_lopsided: float = 5.0  # ... và dòng tiền lệch (ra/vào hoặc vào/ra >= Y lần) ...
    distributor_children: int = 10  # ... chỉ đi tiếp X nhánh nhiều SOL nhất
    cex_deposit_ratio: float = 0.9  # NẠP SÀN (nghi): chuyển >= 90% tiền nhận vào 1 sàn đã biết ...
    cex_deposit_window_h: float = 24.0  # ... trong 24 giờ sau khi nhận
    cex_deposit_min_sol: float = 1.0
    # v19: chuỗi chuyển thẳng (ví nhận rồi chuyển gần hết sang ĐÚNG 1 ví kế) – bám tới cuối, không tính tầng
    chain_ratio: float = 0.9      # >= 90% tiền nhận đi thẳng sang 1 ví kế
    chain_min_sol: float = 0.1    # chuỗi nhỏ hơn X SOL không tính
    chain_min_len: int = 3        # >= N ví liên tiếp mới thu thành 1 thẻ chuỗi
    chain_max_len: int = 500      # an toàn: chuỗi dài hơn thì thôi bám
    chain_end_reset_hop: bool = True  # ví cuối chuỗi coi như tầng 1 tính từ ví dev
    behind_service: str = "hide"  # v19.1b: ví sau ví dịch vụ: hide | prune | off
    service_max_sol: float = 10000.0  # v19.1: ví có tổng SOL vào/ra >= X -> DỊCH VỤ (nghi), dừng nhánh (0 = tắt)


@dataclass
class Node:
    address: str
    label: str = ""
    type: str = "wallet"  # seed | cex | stop | wallet
    exchange: str = ""
    source: str = ""
    depth: int = 99
    seeds: set = field(default_factory=set)
    depth_by_seed: dict = field(default_factory=dict)
    parent_by_seed: dict = field(default_factory=dict)
    role_by_seed: dict = field(default_factory=dict)  # funder | recipient
    expanded: bool = False
    truncated: bool = False  # có thêm đối tác bị cắt bởi top_n
    stop_reason: str = ""  # rỗng = ví trung gian đã mở rộng tiếp
    has_children: bool = False
    note: str = ""
    splits: list = field(default_factory=list)  # cụm chia tiền: {n, sol, start, end, dsts}
    role: str = ""  # distributor | cex_deposit
    passthru: str = ""  # v19: ví chuyển thẳng -> địa chỉ ví kế (rỗng = không phải)


@dataclass
class Edge:
    src: str
    dst: str
    sol: float = 0.0
    usd: float = 0.0
    count: int = 0
    first_time: int | None = None
    last_time: int | None = None
    txs: list = field(default_factory=list)  # [(amount_sol_eq, asset, amount, sig, time)]
    seeds: set = field(default_factory=set)

    def sol_eq(self, sol_price: float) -> float:
        return self.sol + (self.usd / sol_price if sol_price else 0)


def resume_queue_items(resume: dict | None, seed: str = "") -> list[tuple[str, int, str, float]]:
    """v20.9.1 (B1): hàng đợi resume đã lưu -> [(ví, tầng, hướng, SOL)] theo thứ tự đã lưu, không trùng, bỏ ví đã mở rộng
    và ví dev. Đọc được dạng cũ: [ví, tầng, hướng, SOL] (v20.x) hoặc chỉ "ví"."""
    r = resume or {}
    exp = set(r.get("expanded") or ())
    out, seen = [], set()
    for q in r.get("queue") or ():
        if isinstance(q, str):
            q = [q]
        if not q or not isinstance(q, (list, tuple)) or not q[0]:
            continue
        cp = str(q[0])
        if cp in seen or cp in exp or cp == seed:
            continue
        seen.add(cp)
        try:
            dep = max(1, int(q[1])) if len(q) > 1 and q[1] is not None else 1
        except (TypeError, ValueError):
            dep = 1
        mode = q[2] if len(q) > 2 and q[2] in ("in", "out", "both") else ""
        try:
            sol = float(q[3]) if len(q) > 3 and q[3] is not None else 0.0
        except (TypeError, ValueError):
            sol = 0.0
        if sol == float("inf"):
            sol = 0.0
        out.append((cp, dep, mode, sol))
    return out


class GraphBuilder:
    def __init__(self, params: Params, labels: LabelBook, seeds: dict[str, dict],
                 transfers_fn: Callable[[str], list[Transfer]],
                 ensure_fn: Callable[[str, bool], None] | None = None,
                 accounts_fn: Callable[[list[str]], dict] | None = None,
                 activity_fn: Callable[[str], dict] | None = None,
                 log=print, accounts_cached_fn: Callable[[list[str]], dict] | None = None,
                 priority_fn: Callable[[str], bool] | None = None):
        self.p = params
        self.labels = labels
        self.seeds = seeds
        self.transfers_fn = transfers_fn
        self.ensure_fn = ensure_fn or (lambda a, s, p="both": None)
        self.accounts_fn = accounts_fn or (lambda addrs: {})
        self.activity_fn = activity_fn or (lambda a: {})
        # --resume: khi dựng lại ví đã mở rộng, chỉ đọc chủ tài khoản từ bộ nhớ (không gọi mạng)
        self.accounts_cached_fn = accounts_cached_fn
        self.priority_fn = priority_fn or (lambda a: False)  # ví có cờ / cảnh báo -> ưu tiên
        self.deadline = (time.time() + params.time_budget) if params.time_budget else None
        self.stop_fn = None  # v19.1b: hàm -> True thì dừng mở rộng (vd. dùng RPC dự phòng quá lâu)
        self.prefetch_fn = None  # v20: hàm(list ví) -> tải trước danh sách chữ ký ở luồng phụ
        self.prefetch_prune_fn = None  # v20.1: hàm(tập ví còn trong hàng đợi) -> bỏ mục tải trước không còn cần
        self.prefetch_k = 3
        self.log = log
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str], Edge] = {}
        self.skipped_non_wallet: dict[str, str] = {}
        self.seed_status: dict[str, dict] = {}

    # ------------------------------------------------------------------
    def _node(self, addr: str) -> Node:
        n = self.nodes.get(addr)
        if n is None:
            n = Node(address=addr)
            if addr in self.seeds:
                n.type, n.label, n.depth = "seed", self.seeds[addr]["label"], 0
            lb = self.labels.get(addr)
            if lb and n.type != "seed":
                if lb.type in ("cex", "stop", "service"):
                    n.type = "stop" if lb.type == "service" else lb.type
                    n.stop_reason = {"cex": "cex", "stop": "stop_label", "service": "service"}[lb.type]
                n.label, n.exchange, n.source = lb.label, (lb.exchange if lb.type == "cex" else ""), lb.source
            elif lb and lb.label and n.type == "seed":
                n.exchange = lb.exchange if lb.type == "cex" else ""
            self.nodes[addr] = n
        return n

    def _aggregate(self, addr: str):
        """Gộp transfer theo đối tác & chiều. Trả về {in|out: {cp: [Transfer]}}."""
        agg = {"in": defaultdict(list), "out": defaultdict(list)}
        for t in self.transfers_fn(addr):
            if t.asset != "SOL" and not self.p.include_stables:
                continue
            amt = self._sol_eq(t)
            if amt < self.p.dust:
                continue
            if t.src == addr and t.dst != addr:
                agg["out"][t.dst].append(t)
            elif t.dst == addr and t.src != addr:
                agg["in"][t.src].append(t)
        return agg

    def _sol_eq(self, t: Transfer) -> float:
        return t.amount if t.asset == "SOL" else t.amount / (self.p.sol_price or 1)

    def _set_edge(self, src: str, dst: str, transfers: list[Transfer], seed: str) -> Edge:
        e = self.edges.get((src, dst))
        if e is None:
            e = Edge(src, dst)
            uniq = {(t.sig, t.ix): t for t in transfers}.values()
            for t in uniq:
                if t.asset == "SOL":
                    e.sol += t.amount
                else:
                    e.usd += t.amount
                e.count += 1
                if t.block_time:
                    e.first_time = min(e.first_time or t.block_time, t.block_time)
                    e.last_time = max(e.last_time or t.block_time, t.block_time)
            by_sig: dict[str, list] = {}
            for t in uniq:
                cur = by_sig.setdefault(t.sig, [0.0, t.asset, 0.0, t.sig, t.block_time])
                cur[0] += self._sol_eq(t)
                cur[2] += t.amount
            e.txs = sorted((tuple(v) for v in by_sig.values()), key=lambda x: -x[0])[: self.p.max_sigs_per_edge]
            self.edges[(src, dst)] = e
        e.seeds.add(seed)
        return e

    # ------------------------------------------------------------------
    def _mark(self, n: Node, reason: str) -> None:
        """Ghi lý do dừng cho lá (không ghi đè nếu ví đã được mở rộng có nhánh con)."""
        if not n.has_children and n.type not in ("cex", "stop") and not n.stop_reason:
            n.stop_reason = reason

    def _is_hub(self, addr: str, n_counterparties: int) -> str:
        """Hub chỉ khi CẢ HAI điều kiện: > X đối tác VÀ > Y giao dịch/ngày."""
        if n_counterparties <= self.p.hub_counterparties:
            return ""
        act = self.activity_fn(addr) or {}
        rate = act.get("tx_per_day") or 0
        if rate > self.p.hub_tx_per_day:
            return f"{n_counterparties} đối tác · ~{rate:,.0f} giao dịch/ngày"
        return ""

    def _splits(self, addr: str, agg) -> list[dict]:
        # ví sàn / dịch vụ / nhãn dừng không tính là "ví nhận" của cụm chia tiền
        ev = [(t.block_time, cp, self._sol_eq(t), t.sig) for cp, ts in agg["out"].items()
              if not self.labels.is_ignored(cp) and not self._excluded(cp) for t in ts if t.asset == "SOL"]
        cl = find_splits(ev, self.p.split_min_wallets, int(self.p.split_window_min * 60), self.p.split_min_sol)
        for c in cl:
            c["n"] = len(c["dsts"])
        return cl

    def _excluded(self, addr: str) -> bool:
        """Ví sàn / dịch vụ (đã biết hoặc nghi) / hub: không tính vào luật ví chung & chia tiền."""
        n = self.nodes.get(addr)
        if n is not None and addr not in self.seeds and (n.type in ("cex", "stop") or n.stop_reason == "hub"):
            return True
        return self.labels.is_stop(addr)

    def _service_suspect(self, addr: str) -> str:
        if not self.p.service_tx_per_day:
            return ""
        rate = (self.activity_fn(addr) or {}).get("tx_per_day") or 0
        return f"~{rate:,.0f} giao dịch/ngày (> {self.p.service_tx_per_day:,.0f})" if rate > self.p.service_tx_per_day else ""

    def _cex_deposit(self, addr: str, agg) -> tuple[str, str, float] | None:
        """Ví chuyển >= 90% tổng tiền nhận vào MỘT ví sàn đã biết, trong 24h sau khi nhận -> (cex addr, tên sàn, SOL)."""
        recv = [(t.block_time or 0, self._sol_eq(t)) for ts in agg["in"].values() for t in ts]
        total = sum(v for _, v in recv)
        if total < self.p.cex_deposit_min_sol:
            return None
        win = self.p.cex_deposit_window_h * 3600
        times = sorted(t for t, _ in recv)
        best = None
        for cp, ts in agg["out"].items():
            lb = self.labels.get(cp)
            if not lb or lb.type != "cex":
                continue
            dep = 0.0
            for t in ts:
                bt = t.block_time or 0
                i = next((x for x in reversed(times) if x <= bt), None)  # lần nhận gần nhất trước lệnh nạp
                if i is not None and bt - i <= win:
                    dep += self._sol_eq(t)
            if dep >= self.p.cex_deposit_ratio * total and (best is None or dep > best[2]):
                best = (cp, lb.exchange or lb.label, dep)
        return best

    def _passthru(self, addr: str, agg) -> str:
        """v19: ví chuyển thẳng = gần như toàn bộ tiền nhận (>= chain_ratio) đi sang ĐÚNG 1 ví kế,
        và không chuyển thêm ra ngoài đáng kể. Trả về địa chỉ ví kế, rỗng nếu không phải."""
        if not self.p.chain_ratio or not agg["out"] or not agg["in"]:
            return ""
        vin = sum(self._sol_eq(t) for ts in agg["in"].values() for t in ts)
        outs = sorted(((sum(self._sol_eq(t) for t in ts), cp) for cp, ts in agg["out"].items()), reverse=True)
        vout = sum(v for v, _ in outs)
        top, cp = outs[0]
        if vin < self.p.chain_min_sol or top < self.p.chain_ratio * vin or top < self.p.chain_ratio * vout:
            return ""
        lb = self.labels.get(cp)
        if (lb and lb.type in ("cex", "stop", "service")) or cp in self.seeds or self.labels.is_ignored(cp):
            return ""
        return cp

    def _distributor(self, agg, n_links: int) -> str:
        if n_links < self.p.distributor_links:
            return ""
        vin = sum(self._sol_eq(t) for ts in agg["in"].values() for t in ts)
        vout = sum(self._sol_eq(t) for ts in agg["out"].values() for t in ts)
        nin, nout = len(agg["in"]), len(agg["out"])
        lop = self.p.distributor_lopsided
        if vout >= lop * max(vin, 1e-9) or vin >= lop * max(vout, 1e-9) or max(nin, nout) >= 0.8 * (nin + nout):
            return f"{n_links} đối tác · vào {vin:,.1f} / ra {vout:,.1f} SOL · {nin} nguồn / {nout} đích"
        return ""

    def trace_seed(self, seed: str, node_budget: int | None = None, resume: dict | None = None,
                   reopen: list | None = None) -> None:
        """resume = trạng thái đã lưu lần trước ({"expanded": [...]}): các ví đã mở rộng được dựng lại
        từ bộ nhớ (không gọi RPC, không tính vào --time-budget) rồi đi tiếp từ hàng đợi còn dở.
        v20.8 (F1): reopen = [(ví, tầng, SOL), …] – ví cũ / ví khôi phục còn dở (time_budget / node_cap) trong bản đồ đã
        lưu nhưng không nằm trong trạng thái resume -> đưa lại vào hàng đợi (sau các ví dựng lại, xếp theo SOL)."""
        root = self._node(seed)
        root.seeds.add(seed)
        root.depth_by_seed[seed] = 0
        replay = set((resume or {}).get("expanded") or ()) - {seed}
        seq = [0]

        def prio(cp, d, sol):  # nhỏ hơn = ra trước: dựng lại ví đã mở rộng -> nhiều SOL -> có cờ/cảnh báo -> tầng thấp
            seq[0] += 1
            return (0 if cp in replay else 1, -round(sol, 6), 0 if self.priority_fn(cp) else 1, d, seq[0])
        queue: list = [((-1,), seed, 0, self.p.direction, float("inf"))]
        visited = {seed}
        dropped: set[str] = set()
        members = {seed}  # ví thuộc bản đồ của ví dev này (giới hạn --max-nodes tính riêng từng ví dev)
        cap = node_budget or self.p.max_nodes
        deadline = (time.time() + self.p.time_budget) if self.p.time_budget else self.deadline
        unlimited = not self.p.max_depth or self.p.max_depth <= 0
        status = {"complete": True, "queued": 0, "limit": "", "max_depth_hit": 0}
        self.seed_status[seed] = status
        skipped: set[str] = set()
        expanded_order: list[str] = []
        status["resumed"] = len(replay)
        eff: dict[str, int] = {seed: 0}       # v19: tầng "tính giới hạn" (chuỗi chuyển thẳng không tốn tầng)
        chain_len: dict[str, int] = {}        # số ví chuyển thẳng liên tiếp ngay trước ví này
        # v20.9.1 (B1): NẠP LẠI hàng đợi resume đã lưu (trước đây chỉ dựng lại ví đã mở rộng -> ví chờ mà cha không
        # nằm trong "expanded" bị mất, còn frozen_frontier lại bỏ qua chúng vì "đang trong hàng đợi resume")
        n_requeue = 0
        rq_eff = (resume or {}).get("eff") or {}
        for cp, dep_, mode_, sol_ in resume_queue_items(resume, seed):
            if cp in visited or cp in self.seeds:
                continue
            nn = self._node(cp)
            if nn.type in ("cex", "stop"):
                continue
            visited.add(cp)
            members.add(cp)
            nn.seeds.add(seed)
            nn.depth_by_seed.setdefault(seed, dep_)
            nn.depth = min(nn.depth, dep_)
            try:
                eff[cp] = int(rq_eff.get(cp, dep_))
            except (TypeError, ValueError):
                eff[cp] = dep_
            heapq.heappush(queue, (prio(cp, dep_, sol_), cp, dep_, mode_ or self.p.direction, sol_))
            n_requeue += 1
        status["requeued"] = n_requeue
        n_reopen = 0
        for item in reopen or ():
            cp, dep_, sol_ = item[0], int(item[1] or 1), float(item[2] or 0)
            if cp == seed or cp in visited or cp in replay or cp in self.seeds:
                continue
            nn = self._node(cp)
            if nn.type in ("cex", "stop"):
                continue
            visited.add(cp)
            members.add(cp)
            nn.seeds.add(seed)
            nn.depth_by_seed.setdefault(seed, dep_)
            nn.depth = min(nn.depth, dep_)
            eff[cp] = dep_
            heapq.heappush(queue, (prio(cp, dep_, sol_), cp, dep_, self.p.direction, sol_))
            n_reopen += 1
        status["reopened"] = n_reopen
        if self.p.queue_cap and len(queue) > self.p.queue_cap:  # v20.9.1 (B1): trần hàng đợi áp cả cho phần nạp lại
            queue.sort()
            for it in queue[self.p.queue_cap:]:
                dropped.add(it[1])
                self._mark(self._node(it[1]), "queue_cap")
            queue = queue[: self.p.queue_cap]
            heapq.heapify(queue)
        while queue:
            _item = heapq.heappop(queue)
            _, addr, d, mode, in_sol = _item
            node = self._node(addr)
            is_replay = addr in replay
            t_node = time.time()
            if (self.p.max_queue_depth and addr != seed and eff.get(addr, d) > self.p.max_queue_depth
                    and not chain_len.get(addr)):
                self._mark(node, "too_deep")  # v19: áp cho MỌI ví, kể cả ví đã mở rộng lần trước
                continue
            if not unlimited and d >= self.p.max_depth:
                self._mark(node, "max_depth")
                status["max_depth_hit"] += 1
                continue
            if node.type in ("cex", "stop") and addr != seed:
                continue
            rpc_stop = (not is_replay and getattr(self, "stop_fn", None) is not None and self.stop_fn())
            if (deadline and not is_replay and time.time() > deadline) or rpc_stop:
                self._mark(node, "time_budget")
                for it in queue:
                    self._mark(self._node(it[1]), "time_budget")
                status.update(complete=False, limit=(rpc_stop if isinstance(rpc_stop, str) else "rpc_backup")
                              if rpc_stop else "time_budget")
                heapq.heappush(queue, _item)  # v20.9.1 (B1): giữ nguyên thứ tự ưu tiên (hàng đợi lưu lại đúng thứ tự)
                skipped.update(it[1] for it in queue)
                break
            if not is_replay and self.prefetch_fn is not None and queue:
                # v20: tải trước (song song, vẫn qua bộ giới hạn tốc độ chung) vài ví kế tiếp trong hàng đợi
                nxt = [it[1] for it in heapq.nsmallest(self.prefetch_k, queue)
                       if it[1] not in replay and it[1] not in self.seeds
                       and self._node(it[1]).type not in ("cex", "stop")]
                if self.prefetch_prune_fn is not None:
                    try:
                        # v20.3: GIỮ ví vừa lấy ra khỏi hàng đợi (sắp mở rộng ngay dưới đây). v20.2 bỏ nhầm đúng ví này
                        # trước khi dùng -> nhiều ví tải trước nhưng không dùng được
                        self.prefetch_prune_fn({it[1] for it in queue} | {addr})
                    except Exception:  # noqa: BLE001
                        pass
                if nxt:
                    try:
                        self.prefetch_fn(nxt)
                    except Exception:  # noqa: BLE001 – tải trước chỉ để nhanh hơn, lỗi thì bỏ qua
                        pass
            if not is_replay:
                ok = self.ensure_fn(addr, addr in self.seeds, "old" if mode == "in" else "both")
                for wait in ((2, 5, 15) if addr == seed else (2,)):
                    if ok is not False:
                        break
                    time.sleep(wait)  # lỗi RPC tạm thời (vd. Helius -32019): thử lại
                    ok = self.ensure_fn(addr, addr in self.seeds, "old" if mode == "in" else "both")
                if ok is False:
                    self._mark(node, "rpc_error")
                    if addr == seed:  # không tải được ví dev -> KHÔNG coi là quét xong, giữ bản đồ/hàng đợi cũ
                        status.update(complete=False, limit="rpc_error", seed_failed=True)
                        break
                    continue
            node.expanded = True
            expanded_order.append(addr)
            if addr not in self.seeds:
                why = self._service_suspect(addr)
                if why:
                    node.type, node.stop_reason, node.note = "stop", "service_suspect", why
                    node.label = node.label or "DỊCH VỤ (nghi)"
                    node.splits = []
                    if is_replay and deadline:
                        deadline += time.time() - t_node
                    continue
            agg = self._aggregate(addr)
            if addr not in self.seeds and self.p.service_max_sol:
                vin_ = sum(self._sol_eq(t) for ts in agg["in"].values() for t in ts)
                vout_ = sum(self._sol_eq(t) for ts in agg["out"].values() for t in ts)
                if max(vin_, vout_) >= self.p.service_max_sol:
                    node.type, node.stop_reason = "stop", "service_suspect"
                    node.note = f"khối lượng rất lớn: vào {vin_:,.0f} / ra {vout_:,.0f} SOL (>= {self.p.service_max_sol:,.0f}) – nghi sàn/dịch vụ"
                    node.label = node.label or "DỊCH VỤ (nghi)"
                    node.splits = []
                    if is_replay and deadline:
                        deadline += time.time() - t_node
                    continue
            if addr not in self.seeds:
                dep = self._cex_deposit(addr, agg)
                if dep:
                    cex, name, sol = dep
                    node.type, node.role, node.stop_reason = "cex", "cex_deposit", "cex_deposit"
                    node.exchange = name
                    node.label = node.label or f"NẠP SÀN {name} (nghi)"
                    node.note = f"chuyển {sol:,.2f} SOL vào {name} ({cex[:4]}…{cex[-4:]}) trong 24h sau khi nhận"
                    node.splits = []
                    self._set_edge(addr, cex, agg["out"][cex], seed)
                    cn = self._node(cex)
                    cn.seeds.add(seed)
                    cn.depth_by_seed.setdefault(seed, d + 1)
                    cn.parent_by_seed.setdefault(seed, addr)
                    cn.depth = min(cn.depth, d + 1)
                    members.add(cex)
                    node.has_children = True
                    if is_replay and deadline:
                        deadline += time.time() - t_node
                    continue
            dirs = ["in", "out"] if mode == "both" else [mode]
            plans = []
            n_qual = 0
            node.splits = self._splits(addr, agg)
            forced = {cp for c in node.splits for cp in c["dsts"]} if "out" in dirs else set()
            for direction in dirs:
                cps = agg[direction]
                ranked = sorted(cps.items(), key=lambda kv: -sum(self._sol_eq(t) for t in kv[1]))
                ranked = [(cp, ts) for cp, ts in ranked
                          if (sum(self._sol_eq(t) for t in ts) >= self.p.min_sol
                              or (direction == "out" and cp in forced))
                          and not self.labels.is_ignored(cp)]
                n_qual = max(n_qual, len(ranked))
                plans.append((direction, ranked))
            # ví trung gian hoạt động quá dày -> hub/dịch vụ chưa rõ: gắn nhãn, không đi tiếp
            if addr not in self.seeds:
                why = self._is_hub(addr, n_qual)
                if why:
                    node.stop_reason = "hub"
                    node.note = why
                    if not node.label:
                        node.label = "HUB – soi tay"
                    node.splits = []  # hub không tính luật chia tiền
                    if is_replay and deadline:
                        deadline += time.time() - t_node
                    continue
            dist_keep = None
            if addr not in self.seeds:
                why = self._distributor(agg, len(set(agg["in"]) | set(agg["out"])))
                if why:
                    node.role = "distributor"
                    node.note = node.note or why
                    node.label = node.label or "PHÂN PHỐI"
                    allc = sorted(((sum(self._sol_eq(t) for t in ts), cp) for dr, rk in plans for cp, ts in rk), reverse=True)
                    dist_keep = {cp for _, cp in allc[: self.p.distributor_children]}
                    forced = set()
                    node.truncated = node.truncated or len(allc) > len(dist_keep)
            pt = self._passthru(addr, agg) if (addr not in self.seeds and dist_keep is None and "out" in dirs) else ""
            if pt and chain_len.get(addr, 0) < self.p.chain_max_len:
                node.passthru = pt
                plans = [("out", [(pt, agg["out"][pt])])]  # chỉ đi đúng 1 đường -> rất ít tốn
                forced = {pt}
            else:
                pt = ""
                node.passthru = ""
            e_here = eff.get(addr, d)
            if pt:
                e_child, cl_child = e_here, chain_len.get(addr, 0) + 1
            elif chain_len.get(addr, 0) >= self.p.chain_min_len and self.p.chain_end_reset_hop:
                e_child, cl_child = 2, 0  # ví cuối chuỗi = tầng 1 -> con của nó = tầng 2
            else:
                e_child, cl_child = e_here + 1, 0
            added = 0
            capped_here = False
            for direction, ranked in plans:
                if dist_keep is not None:
                    ranked = [x for x in ranked if x[0] in dist_keep]
                # loại tài khoản không phải ví (PDA, pool, token account...) trừ ví đã có nhãn
                # cụm chia tiền: theo TẤT CẢ ví nhận, bỏ qua --top
                fset = forced if direction == "out" else set()
                window = [x for x in ranked if x[0] in fset] + [x for x in ranked if x[0] not in fset][: self.p.top_n * 3]
                need_check = [cp for cp, _ in window if not self.labels.get(cp) and cp not in self.seeds]
                acc_fn = self.accounts_cached_fn if (is_replay and self.accounts_cached_fn) else self.accounts_fn
                infos = acc_fn(need_check) if need_check else {}
                chosen = []
                for cp, ts in window:
                    if cp in need_check and not self._is_wallet(infos.get(cp)):
                        self.skipped_non_wallet[cp] = (infos.get(cp) or {}).get("owner") or "?"
                        continue
                    chosen.append((cp, ts))
                    if len([c for c, _ in chosen if c not in fset]) >= self.p.top_n and cp not in fset:
                        break
                chosen = [x for x in chosen if x[0] in fset] + \
                    [x for x in chosen if x[0] not in fset][: self.p.top_n]
                if len(ranked) > len(chosen):
                    node.truncated = True
                for cp, ts in chosen:
                    if cp not in members and len(members) >= cap:
                        node.truncated = True
                        node.note = node.note or "còn đối tác nhưng đã chạm --max-nodes"
                        status.update(complete=False, limit=status["limit"] or "node_cap")
                        skipped.add(cp)
                        capped_here = True
                        continue
                    members.add(cp)
                    src, dst = (cp, addr) if direction == "in" else (addr, cp)
                    self._set_edge(src, dst, ts, seed)
                    n = self._node(cp)
                    n.seeds.add(seed)
                    nd = d + 1
                    if seed not in n.depth_by_seed or nd < n.depth_by_seed[seed]:
                        n.depth_by_seed[seed] = 0 if cp == seed else nd
                        if cp != seed:
                            n.parent_by_seed[seed] = addr
                            n.role_by_seed[seed] = "funder" if direction == "in" else "recipient"
                    if n.type != "seed":
                        n.depth = min(n.depth, nd)
                    if n.type in ("cex", "stop"):
                        added += 1
                        continue  # QUY TẮC DỪNG: gặp ví sàn -> gắn nhãn, không đi tiếp
                    sol = sum(self._sol_eq(t) for t in ts)
                    if cp not in visited:
                        if sol < (self.p.child_min_sol_near if e_child <= self.p.near_hops else self.p.child_min_sol) and cp not in fset and cp not in replay:
                            added += 1
                            self._mark(n, "small")  # lá nhỏ: hiện nhưng không đi tiếp (có thể mở lại qua nhánh lớn)
                            continue
                        if self.p.max_queue_depth and e_child > self.p.max_queue_depth and not cl_child:
                            added += 1
                            self._mark(n, "too_deep")  # lá: hiện nhưng không đi tiếp
                            continue
                        visited.add(cp)
                        eff[cp] = e_child
                        if cl_child:
                            chain_len[cp] = cl_child
                        added += 1
                        if n.stop_reason in ("small", "too_deep"):
                            n.stop_reason = ""
                        heapq.heappush(queue, (prio(cp, nd, sol), cp, nd, direction, sol))
            if self.p.queue_cap and len(queue) > self.p.queue_cap:
                queue.sort()
                for it in queue[self.p.queue_cap:]:
                    dropped.add(it[1])
                    self._mark(self._node(it[1]), "queue_cap")
                queue = queue[: self.p.queue_cap]
                heapq.heapify(queue)
            if added:
                node.has_children = True
                if node.stop_reason in ("no_further", "merged", "node_cap", "max_depth", "time_budget", "rpc_error",
                                        "small", "queue_cap", "too_deep"):
                    node.stop_reason = ""
            elif capped_here:
                self._mark(node, "node_cap")
            elif n_qual == 0:
                self._mark(node, "no_further")
            else:
                self._mark(node, "merged")
            if is_replay and deadline:
                deadline += time.time() - t_node  # dựng lại từ bộ nhớ không tính vào thời gian cho phép

        status["queued"] = len(skipped)
        status["dropped"] = len(dropped)
        status["nodes"] = len(members)
        # trạng thái để --resume lần sau: ví đã mở rộng + hàng đợi còn dở
        if status.get("seed_failed"):
            status["state"] = None
            return
        # v20.7 (d): trạng thái resume = HỢP ví đã mở rộng lượt này + ví đã mở rộng trước đó (chưa được lấy ra lại do
        # hết giờ / quá sâu) -> không co lại qua các lượt (ví dụ: bản đồ co dần qua từng lượt)
        status["expanded_this_pass"] = list(expanded_order)
        _seen_exp = set(expanded_order)
        exp_all = list(expanded_order) + [a for a in ((resume or {}).get("expanded") or ()) if a not in _seen_exp]
        status["state"] = {"expanded": exp_all, "queue": [[it[1], it[2], it[3], it[4]] for it in sorted(queue)],
                           "visited": sorted(visited), "complete": status["complete"],
                           "eff": {it[1]: eff[it[1]] for it in queue if it[1] in eff and eff[it[1]] != it[2]},
                           "params": {"direction": self.p.direction, "max_depth": self.p.max_depth}}

    @staticmethod
    def _is_wallet(info):
        return is_wallet_account(info)

    def run(self, only: list[str] | None = None) -> None:
        targets = only or list(self.seeds)
        # mỗi ví dev có giới hạn riêng (--max-nodes, --time-budget), không chia đều
        for i, s in enumerate(targets, 1):
            self.log(f"[{i}/{len(targets)}] Truy vết {self.seeds.get(s, {}).get('label', s)} ({s})")
            before_n, before_e = len(self.nodes), len(self.edges)
            self.trace_seed(s)
            self.log(f"    -> +{len(self.nodes) - before_n} ví, +{len(self.edges) - before_e} cạnh")

    # ------------------------------------------------------------------
    def path(self, addr: str, seed: str) -> list[str]:
        out = [addr]
        seen = {addr}
        cur = addr
        while cur != seed:
            n = self.nodes.get(cur)
            if not n or seed not in n.parent_by_seed:
                break
            cur = n.parent_by_seed[seed]
            if cur in seen:
                break
            seen.add(cur)
            out.append(cur)
        return list(reversed(out))

    def volumes(self) -> dict[str, dict]:
        v = {a: {"in": 0.0, "out": 0.0} for a in self.nodes}
        for e in self.edges.values():
            amt = e.sol_eq(self.p.sol_price)
            if e.src in v:
                v[e.src]["out"] += amt
            if e.dst in v:
                v[e.dst]["in"] += amt
        return v

    def depth_stats(self) -> dict:
        per: dict[int, int] = defaultdict(int)
        for n in self.nodes.values():
            per[0 if n.type == "seed" else (n.depth if n.depth < 99 else -1)] += 1
        reasons: dict[str, int] = defaultdict(int)
        for n in self.nodes.values():
            if n.stop_reason:
                reasons[n.stop_reason] += 1
        return {"nodes_per_depth": dict(sorted(per.items())),
                "max_depth_reached": max(per) if per else 0,
                "stop_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1]))}

    def shared_nodes(self) -> list[str]:
        """Ví (không phải sàn) nối với >= 2 ví dev -> nghi cùng một chủ / ví cấp vốn chung."""
        return [a for a, n in self.nodes.items()
                if (n.type == "seed" or (n.type == "wallet" and n.stop_reason != "hub")) and len(n.seeds) >= 2]

    def seed_links(self) -> list[tuple[str, str]]:
        """Cặp ví dev được nối trực tiếp hoặc qua ví trung gian chung."""
        pairs = set()
        for a in self.shared_nodes():
            ss = sorted(self.nodes[a].seeds)
            for i in range(len(ss)):
                for j in range(i + 1, len(ss)):
                    pairs.add((ss[i], ss[j]))
        return sorted(pairs)

    def cex_hits(self, max_hops: int | None = None) -> dict[str, list[dict]]:
        """v20: báo ví sàn theo TỪNG CẠNH thật (tầng = tầng ví đối tác + 1, chiều đúng, mỗi khoản 1 lần).
        Ví 'NẠP SÀN (nghi)' (role cex_deposit) không phải ví sàn. Bản đồ lưu ra file dùng output.compute_cex_hits
        (tính lại sau khi gộp bản đồ cũ, bỏ ví sau ví dịch vụ)."""
        from .flags import is_real_cex_node as real
        hits: dict[str, list[dict]] = {s: [] for s in self.seeds}
        for e in self.edges.values():
            na, nb = self.nodes.get(e.src), self.nodes.get(e.dst)
            ca, cb = real(na), real(nb)
            if ca == cb:
                continue
            cex, cp, wd = (e.src, e.dst, True) if ca else (e.dst, e.src, False)
            cn, pn = self.nodes[cex], self.nodes.get(cp)
            sol = e.sol_eq(self.p.sol_price)
            for seed in e.seeds:
                d = pn.depth_by_seed.get(seed) if pn is not None else None
                if d is None:
                    continue
                hop = d + 1
                if max_hops and hop > max_hops:
                    continue
                via = pn.role == "cex_deposit"
                hits.setdefault(seed, []).append({
                    "exchange": cn.exchange or cn.label, "label": cn.label, "address": cex, "counterparty": cp,
                    "hop": hop, "withdraw_sol": round(sol, 4) if wd else 0.0, "deposit_sol": 0.0 if wd else round(sol, 4),
                    "kind": "rút từ sàn (nguồn vốn)" if wd else ("nạp vào sàn (qua ví NẠP SÀN nghi)" if via else "nạp vào sàn"),
                    "path": self.path(cp, seed) + [cex], "via_deposit_suspect": via})
        for s in hits:
            hits[s].sort(key=lambda h: (h["hop"] or 99, -(h["withdraw_sol"] + h["deposit_sol"])))
        return hits
