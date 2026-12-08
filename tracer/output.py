"""Xuất bản đồ bong bóng HTML (tự chứa, chạy offline) và báo cáo CSV/JSON."""
from __future__ import annotations

import csv
import json
import math
import shutil
from datetime import datetime
from pathlib import Path

from .config import VENDOR_DIR
from .fileutil import atomic_write_text
from .engine import STOP_REASONS, GraphBuilder
from .flags import LEVEL_COLORS, LEVELS

COLORS = {
    "seed": "#ff4d6d", "cex": "#f5b700", "stop": "#b07cff",
    "d1": "#4dabf7", "d2": "#38d9a9", "d3": "#9775fa", "d4": "#868e96",
    "shared": "#ffffff", "hub": "#495057", "split": "#ff922b",
    "flag_red": LEVEL_COLORS["red"], "flag_orange": LEVEL_COLORS["orange"], "flag_yellow": LEVEL_COLORS["yellow"],
}


def _color_for(node) -> str:
    if node.type in ("seed", "cex", "stop"):
        return COLORS[node.type]
    return COLORS.get(f"d{min(max(node.depth, 1), 4)}", COLORS["d4"])


def _short(a: str) -> str:
    return a[:4] + "…" + a[-4:]


def slugify(text: str) -> str:
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-") or "dev"


def seed_dir_name(label: str, address: str) -> str:
    return f"{slugify(label)}_{address[:4]}"


def build_payload(g: GraphBuilder, params: dict, errors: list[str], flags: dict | None = None,
                  mode: str = "seed", seed_info: dict | None = None) -> dict:
    flags = flags or {}
    vols = g.volumes()
    shared = set(g.shared_nodes())
    max_vol = max([v["in"] + v["out"] for v in vols.values()] + [1.0])
    nodes = []
    for addr, n in g.nodes.items():
        vol = vols[addr]["in"] + vols[addr]["out"]
        size = 10 + 55 * math.sqrt(vol / max_vol)
        if n.type == "seed":
            size = max(size, 26)
        if n.type == "cex":
            size = max(size, 22)
        is_shared = addr in shared
        if n.type == "cex":
            label = f"🏦 {n.exchange or n.label}"
        elif n.stop_reason == "hub":
            label = f"⛔ HUB – soi tay {_short(addr)}"
        elif n.label:
            label = n.label
        else:
            label = _short(addr)
        if is_shared:
            label = "★ " + label
        sp = [{"n": c["n"], "sol": c["sol"], "start": c["start"], "end": c["end"], "dsts": c["dsts"]}
              for c in (n.splits or [])]
        if sp:
            label = f"✂ CHIA TIỀN {sum(c['n'] for c in sp)} ví · {sum(c['sol'] for c in sp):,.2f} SOL\n" + label
        fl = flags.get(addr)
        color = COLORS["hub"] if n.stop_reason == "hub" else _color_for(n)
        border, bw, dashes = "#0e1117", 1.5, False
        if fl:
            border, bw = LEVEL_COLORS[fl["level"]], 6
        elif sp:
            border, bw, dashes = COLORS["split"], 5, [6, 4]
        elif is_shared:
            border, bw = COLORS["shared"], 4
        title = f"{label}\n{addr}\nVào {vols[addr]['in']:.3f} SOL · Ra {vols[addr]['out']:.3f} SOL"
        if fl:
            title += f"\n🚩 Cờ {LEVELS[fl['level']]}: {fl['reason']} ({fl['date']})"
        nodes.append({
            "id": addr, "label": n.label, "type": n.type, "exchange": n.exchange,
            "source": n.source, "depth": 0 if n.type == "seed" else n.depth,
            "seeds": sorted(n.seeds), "shared": is_shared, "truncated": n.truncated,
            "stop_reason": n.stop_reason, "stop_text": STOP_REASONS.get(n.stop_reason, ""), "note": n.note,
            "role": getattr(n, "role", ""),
            "vol_in": round(vols[addr]["in"], 6), "vol_out": round(vols[addr]["out"], 6),
            "paths": [g.path(addr, s) for s in sorted(n.seeds) if s != addr][:4],
            "passthru": getattr(n, "passthru", ""),
            "depth_by_seed": dict(n.depth_by_seed), "role_by_seed": dict(n.role_by_seed), "splits": sp, "flag": fl,
            "vis": {
                "id": addr, "label": label, "size": round(size, 1),
                "borderWidth": bw, "shapeProperties": {"borderDashes": dashes},
                "color": {"background": color, "border": border,
                          "highlight": {"background": color, "border": "#ffffff"},
                          "hover": {"background": color, "border": "#ffffff"}},
                "title": title,
                "font": {"size": 15 if n.type in ("seed", "cex") else 12},
            },
        })
    max_e = max([e.sol_eq(g.p.sol_price) for e in g.edges.values()] + [1.0])
    edges = []
    for i, ((src, dst), e) in enumerate(g.edges.items()):
        amt = e.sol_eq(g.p.sol_price)
        lbl = f"{amt:,.2f} SOL" if amt >= 0.01 else f"{amt:.4f} SOL"
        to_cex = g.nodes[dst].type == "cex" or g.nodes[src].type == "cex"
        zero = amt < 1e-9  # v19: cạnh 0 SOL (chỉ token / giao dịch không có SOL) vẽ khác
        if zero:
            lbl = "0 SOL"
        edges.append({
            "id": f"e{i}", "from": src, "to": dst, "sol": round(e.sol, 6), "usd": round(e.usd, 2),
            "sol_eq": round(amt, 6), "count": e.count, "first_time": e.first_time,
            "last_time": e.last_time, "seeds": sorted(e.seeds),
            "txs": [{"sig": t[3], "asset": t[1], "amount": round(t[2], 6), "time": t[4]} for t in e.txs],
            "vis": {"id": f"e{i}", "from": src, "to": dst, "label": lbl,
                    "width": round(1 + 6 * math.sqrt(amt / max_e), 2),
                    "color": {"color": "#555555" if zero else ("#8a6d00" if to_cex else "#3d4a5c")},
                    "dashes": [2, 6] if zero else False,
                    "title": (f"0 SOL – chỉ có giao dịch token, không có SOL · {e.count} lệnh" if zero
                              else f"{lbl} · {e.count} lệnh chuyển")},
        })
    seeds = [{"address": a, "label": g.seeds[a]["label"]} for a in g.seeds if a in g.nodes]
    payload = {
        "meta": {
            "mode": mode, "seed_info": seed_info or {}, "level_names": LEVELS,
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "n_nodes": len(nodes), "n_edges": len(edges),
            "n_cex": sum(1 for n in g.nodes.values() if n.type == "cex"),
            "n_shared": len([a for a in shared if g.nodes[a].type != "seed"]),
            "params": params, "errors": errors[:50], "depth_stats": g.depth_stats(),
            "stop_texts": STOP_REASONS,
        },
        "colors": COLORS, "seeds": seeds, "nodes": nodes, "edges": edges,
        "cex_hits": g.cex_hits(), "shared": sorted(shared, key=lambda a: -len(g.nodes[a].seeds)),
        "seed_links": g.seed_links(),
        "flags": {a: f for a, f in flags.items() if a in g.nodes},
        "chains": [],
    }
    payload["meta"]["depth_cfg"] = {"cap": int(getattr(g.p, "max_queue_depth", 12) or 0),
                                    "ratio": float(getattr(g.p, "chain_ratio", 0.9) or 0),
                                    "min_sol": float(getattr(g.p, "chain_min_sol", 0.1) or 0),
                                    "min_len": int(getattr(g.p, "chain_min_len", 3) or 3),
                                    "reset": bool(getattr(g.p, "chain_end_reset_hop", True)),
                                    "service_sol": float(getattr(g.p, "service_max_sol", 10000) or 0),
                                    "behind": getattr(g.p, "behind_service", "hide") or "hide"}
    finalize_payload(payload, g.p.chain_min_len)
    return payload


def find_chains(nodes: list[dict], edges: list[dict], min_len: int = 3) -> list[dict]:
    """v19: gom các ví chuyển thẳng liên tiếp (node['passthru'] = ví kế) thành thẻ chuỗi."""
    by = {n["id"]: n for n in nodes}
    nxt = {n["id"]: n.get("passthru") for n in nodes if n.get("passthru") and n["id"] in by}
    targets = {v for v in nxt.values()}
    emap = {(e["from"], e["to"]): e for e in edges}
    out = []
    for start in [a for a in nxt if a not in targets]:
        mem, cur, seen = [], start, set()
        while cur in nxt and cur not in seen:
            seen.add(cur)
            mem.append(cur)
            cur = nxt[cur]
        if len(mem) < min_len:
            continue
        end = cur if cur in by else ""
        feeders = [e["from"] for e in edges if e["to"] == start and e["from"] not in seen]
        hops, t0, t1 = [], None, None
        for a, b in zip(mem, mem[1:] + [end]):
            e = emap.get((a, b))
            hops.append(round(e["sol_eq"], 4) if e else None)
            for t in ((e or {}).get("first_time"), (e or {}).get("last_time")):
                if t:
                    t0, t1 = min(t0 or t, t), max(t1 or t, t)
        cid = "chain:" + start
        out.append({"id": cid, "n": len(mem), "start": start, "feeder": feeders[0] if feeders else "", "end": end,
                    "members": mem, "sol_hops": hops, "total": round(next((h for h in hops if h), 0) or 0, 4),
                    "t0": t0, "t1": t1, "label": f"⛓ chuỗi {len(mem)} tầng"})
    return out


def payload_depth_stats(payload: dict) -> dict:
    """v19: số ví theo tầng tính trên ĐÚNG các ví có trong bản đồ (khớp số ví hiển thị)."""
    from collections import Counter
    per = Counter(0 if n.get("type") == "seed" else (n.get("depth") if (n.get("depth") or 0) < 99 else -1)
                  for n in payload.get("nodes") or [])
    reasons = Counter(n.get("stop_reason") for n in payload.get("nodes") or [] if n.get("stop_reason"))
    ds = {"nodes_per_depth": dict(sorted(per.items())),
          "max_depth_reached": max([k for k in per if k >= 0] or [0]),
          "stop_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1]))}
    if -1 in per:
        ds["nodes_per_depth"] = {("?" if k == -1 else k): v for k, v in ds["nodes_per_depth"].items()}
    return ds


def _edge_sol(e: dict) -> float:
    try:
        return float(e.get("sol_eq") or e.get("sol") or 0)
    except (TypeError, ValueError):
        return 0.0


def infer_passthru(payload: dict, ratio: float = 0.9, min_sol: float = 0.1) -> int:
    """v19.1: ví từ bản đồ cũ (trước v19) chưa có trường 'passthru' -> suy ra từ cạnh: >= ratio tiền nhận
    đi sang ĐÚNG 1 ví kế và không chuyển thêm ra ngoài đáng kể. Trả về số ví được đánh dấu."""
    if not ratio:
        return 0
    nodes = payload.get("nodes") or []
    by = {n["id"]: n for n in nodes}
    vin: dict = {}
    outs: dict = {}
    for e in payload.get("edges") or []:
        v = _edge_sol(e)
        vin[e["to"]] = vin.get(e["to"], 0.0) + v
        outs.setdefault(e["from"], []).append((v, e["to"]))
    k = 0
    for n in nodes:
        if "passthru" in n or n.get("type") in ("seed", "cex", "stop"):
            continue
        o = sorted(outs.get(n["id"]) or [], reverse=True)
        i = vin.get(n["id"], 0.0)
        n["passthru"] = ""
        if not o or i < min_sol:
            continue
        top, cp = o[0]
        tot = sum(v for v, _ in o)
        nx = by.get(cp) or {}
        if top >= ratio * i and top >= ratio * tot and nx.get("type") not in ("seed", "cex", "stop"):
            n["passthru"] = cp
            k += 1
    return k


LEAF_STOPS = ("cex_deposit", "hub", "service", "service_suspect")
TERMINAL_STOPS = ("cex", "cex_deposit", "small", "hub", "service", "service_suspect", "no_further", "rpc_error")


def recap_depth(payload: dict, cap: int, min_len: int = 3, reset: bool = True) -> dict:
    """v19.1: tính LẠI tầng của mọi ví trong bản đồ (cả ví gộp từ lần trước) theo đường ngắn nhất từ ví dev,
    chuỗi chuyển thẳng không tốn tầng; ví cuối chuỗi (>= min_len) = tầng 1. Ví sâu hơn cap+1 hoặc không còn
    đường tới ví dev -> bỏ khỏi bản đồ; ví ở đúng tầng cap+1 -> lá 'quá sâu'."""
    import heapq
    nodes = payload.get("nodes") or []
    if not cap or cap <= 0 or not nodes:
        return {"pruned": 0, "too_deep": 0}
    by = {n["id"]: n for n in nodes}
    seeds = [n["id"] for n in nodes if n.get("type") == "seed"]
    if not seeds:
        return {"pruned": 0, "too_deep": 0}
    pt = {n["id"]: n.get("passthru") for n in nodes if n.get("passthru")}
    adj: dict = {}
    for e in payload.get("edges") or []:
        a, b = e["from"], e["to"]
        if a in by and b in by:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
    dist = {s: 0 for s in seeds}
    run = {s: 0 for s in seeds}
    hq = [(0, s) for s in seeds]
    while hq:
        d, u = heapq.heappop(hq)
        if d > dist.get(u, 1 << 30):
            continue
        if d > cap and u not in seeds:
            continue  # ví quá sâu là lá: không đi tiếp qua nó
        if u not in seeds and by[u].get("type") == "cex":
            continue  # ví sàn: lá (ví dịch vụ gắn cờ sau không cắt nhánh cũ – chỉ không đi tiếp từ lần quét sau)
        for v in adj.get(u, ()):
            if pt.get(u) == v:
                nd, nr = d, run[u] + 1
            elif reset and run.get(u, 0) >= min_len:
                nd, nr = 2, 0
            else:
                nd, nr = d + 1, 0
            if v in by and by[v].get("type") == "seed":
                continue
            if nd < dist.get(v, 1 << 30):
                dist[v], run[v] = nd, nr
                heapq.heappush(hq, (nd, v))
    keep, too_deep = [], 0
    for n in nodes:
        if n.get("type") == "seed":
            keep.append(n)
            continue
        d = dist.get(n["id"])
        if d is None or d > cap + 1:
            continue
        if n.get("depth") is not None and n.get("depth") != d:
            n["hop_raw"] = n.get("depth")
        n["depth"] = d
        if isinstance(n.get("depth_by_seed"), dict) and len(seeds) == 1:
            n["depth_by_seed"] = {seeds[0]: d}
        if d == cap + 1 and n.get("stop_reason") not in TERMINAL_STOPS:
            n["stop_reason"] = "too_deep"
            n["stop_text"] = "Quá sâu (> %d tầng) – hiện như lá, không đi tiếp" % cap
            too_deep += 1
        keep.append(n)
    ids = {n["id"] for n in keep}
    pruned = len(nodes) - len(keep)
    payload["nodes"] = keep
    payload["edges"] = [e for e in payload.get("edges") or [] if e["from"] in ids and e["to"] in ids]
    if isinstance(payload.get("flags"), dict):
        payload["flags"] = {a: f for a, f in payload["flags"].items() if a in ids}
    if isinstance(payload.get("shared"), list):
        payload["shared"] = [a for a in payload["shared"] if a in ids]
    return {"pruned": pruned, "too_deep": too_deep}


def mark_services(payload: dict, max_sol: float) -> int:
    """v19.1: ví (không phải ví dev) có tổng SOL vào hoặc ra >= max_sol -> 'DỊCH VỤ (nghi)' (sàn / bot / router)."""
    if not max_sol or max_sol <= 0:
        return 0
    k = 0
    for n in payload.get("nodes") or []:
        if n.get("type") in ("seed", "cex"):
            continue
        try:
            vi, vo = float(n.get("vol_in") or 0), float(n.get("vol_out") or 0)
        except (TypeError, ValueError):
            continue
        if max(vi, vo) >= max_sol and n.get("stop_reason") != "service_suspect":
            n["stop_reason"] = "service_suspect"
            n["note"] = (f"khối lượng rất lớn: vào {vi:,.0f} / ra {vo:,.0f} SOL (>= {max_sol:,.0f}) – nghi sàn/dịch vụ"
                         + (" · " + n["note"] if n.get("note") else ""))
            n["label"] = n.get("label") or "DỊCH VỤ (nghi)"
            n["splits"] = []
            k += 1
    return k


SERVICE_STOPS = ("hub", "service", "service_suspect", "cex_deposit")
BEHIND_NOTE = "sau ví dịch vụ – chỉ nối tới ví dev qua sàn/dịch vụ/hub (liên kết yếu)"


def mark_behind_service(payload: dict, mode: str = "hide") -> dict:
    """v19.1b: ví chỉ tới được ví dev QUA ví dịch vụ / sàn / hub -> 'sau ví dịch vụ'. mode: hide (đánh dấu, ẩn
    mặc định trên bản đồ, không theo dõi cảnh báo) | prune (bỏ khỏi bản đồ) | off."""
    from collections import deque
    nodes = payload.get("nodes") or []
    for n in nodes:
        n.pop("behind_service", None)
        if (n.get("note") or "").startswith(BEHIND_NOTE):  # v20: bỏ ghi chú cũ (tính lại mỗi lần, không lặp chữ)
            n["note"] = n["note"][len(BEHIND_NOTE):].lstrip(" ·")
    if mode not in ("hide", "prune") or not nodes:
        return {"behind": 0, "pruned": 0}
    by = {n["id"]: n for n in nodes}
    blocker = {a for a, n in by.items() if n.get("type") != "seed"
               and (n.get("type") == "cex" or n.get("stop_reason") in SERVICE_STOPS)}
    adj: dict = {}
    for e in payload.get("edges") or []:
        if e["from"] in by and e["to"] in by:
            adj.setdefault(e["from"], set()).add(e["to"])
            adj.setdefault(e["to"], set()).add(e["from"])
    seeds = [a for a, n in by.items() if n.get("type") == "seed"]
    ok = set(seeds)
    dq = deque(seeds)
    while dq:
        u = dq.popleft()
        if u in blocker:
            continue  # tới được ví dịch vụ, nhưng không đi tiếp qua nó
        for v in adj.get(u, ()):
            if v not in ok:
                ok.add(v)
                dq.append(v)
    behind = [a for a in by if a not in ok]
    if mode == "prune":
        keep = set(ok)
        payload["nodes"] = [n for n in nodes if n["id"] in keep]
        payload["edges"] = [e for e in payload.get("edges") or [] if e["from"] in keep and e["to"] in keep]
        if isinstance(payload.get("flags"), dict):
            payload["flags"] = {a: f for a, f in payload["flags"].items() if a in keep}
        if isinstance(payload.get("shared"), list):
            payload["shared"] = [a for a in payload["shared"] if a in keep]
        return {"behind": len(behind), "pruned": len(behind)}
    for a in behind:
        by[a]["behind_service"] = True
        by[a]["note"] = (BEHIND_NOTE + (" · " + by[a]["note"] if by[a].get("note") else ""))[:400]
    return {"behind": len(behind), "pruned": 0}


def finalize_payload(payload: dict, min_len: int | None = None) -> None:
    """Tính lại thẻ chuỗi + thống kê tầng (gọi lại sau khi gộp bản đồ cũ).
    v19.1: suy chuỗi cho ví cũ, tính lại + cắt tầng theo giới hạn, gắn cờ dịch vụ theo khối lượng."""
    m0 = payload.setdefault("meta", {})
    cfg = m0.get("depth_cfg") or {}
    # v20.1: độ dài chuỗi tối thiểu lấy theo lần dựng bản đồ (depth.chain_min_len) – lúc gộp bản đồ cũ cũng vậy
    min_len = int(min_len or m0.get("chain_min_len") or 3)
    m0["chain_min_len"] = min_len
    recompute_volumes(payload, keep_max=True)  # v20.1: tính lại TRƯỚC khi gắn cờ dịch vụ theo khối lượng (ví cũ đã gộp)
    if m0.get("mode", "seed") == "seed" and cfg:
        min_len = int(cfg.get("min_len", min_len) or min_len)
        infer_passthru(payload, float(cfg.get("ratio", 0.9) or 0), float(cfg.get("min_sol", 0.1) or 0))
        mark_services(payload, float(cfg.get("service_sol", 0) or 0))
        rc = recap_depth(payload, int(cfg.get("cap", 0) or 0), min_len, bool(cfg.get("reset", True)))
        rc.update({k + "_service": v for k, v in mark_behind_service(payload, cfg.get("behind", "hide")).items()})
        m0["recap"] = rc
        m0["n_behind_service"] = rc.get("behind_service", 0)
        m0["n_nodes"] = len(payload["nodes"])
        m0["n_edges"] = len(payload["edges"])
        if isinstance(m0.get("seed_info"), dict):
            m0["seed_info"]["n_wallets"] = len(payload["nodes"])
    ch = find_chains(payload.get("nodes") or [], payload.get("edges") or [], min_len)
    payload["chains"] = ch
    where = {a: c for c in ch for a in c["members"]}
    for n in payload.get("nodes") or []:
        c = where.get(n["id"])
        if c:
            n["chain"] = c["id"]
            n["chain_label"] = c["label"]
        else:
            n.pop("chain", None)
    m = payload.setdefault("meta", {})
    m["depth_stats"] = payload_depth_stats(payload)
    m["n_chains"] = len(ch)
    recompute_volumes(payload)
    own = (m.get("seed_info") or {}).get("address") if m.get("mode", "seed") == "seed" else None
    if own:  # v20: tầng theo ví dev của bản đồ này = tầng đã tính lại (tránh 'tầng 8' cho ví đang ở tầng 5)
        for n in payload.get("nodes") or []:
            if isinstance(n.get("depth"), int) and n["depth"] < 99 and isinstance(n.get("depth_by_seed"), dict) \
                    and own in n["depth_by_seed"]:
                n["depth_by_seed"][own] = n["depth"]
    payload["cex_hits"] = compute_cex_hits(payload, m.get("cex_max_hops", CEX_MAX_HOPS))
    m["n_cex"] = sum(1 for n in payload.get("nodes") or [] if is_real_cex(n))


CEX_MAX_HOPS = 5  # v20: chỉ báo cạnh ví sàn trong ≤ N tầng (flag_rules.json -> cex_deposit.max_hops)


def is_real_cex(n) -> bool:
    """Ví sàn THẬT (nhãn sàn). Ví 'NẠP SÀN (nghi)' (ví thường chuyển gần hết tiền vào sàn) không phải ví sàn.
    v20.1: dùng chung với luật cex_deposit (flags.is_real_cex_node)."""
    from .flags import is_real_cex_node
    return is_real_cex_node(n)


def recompute_volumes(payload: dict, keep_max: bool = False) -> None:
    """v20: khối lượng vào/ra của ví = tổng các cạnh trên bản đồ (tính lại sau khi gộp ví cũ).
    keep_max: giữ số lớn hơn giữa số đã lưu và tổng cạnh (dùng trước khi gắn cờ dịch vụ – không làm mất khối lượng đã thấy)."""
    vin: dict = {}
    vout: dict = {}
    for e in payload.get("edges") or []:
        v = float(e.get("sol_eq") or 0)
        vout[e["from"]] = vout.get(e["from"], 0.0) + v
        vin[e["to"]] = vin.get(e["to"], 0.0) + v
    for n in payload.get("nodes") or []:
        vi, vo = vin.get(n["id"], 0.0), vout.get(n["id"], 0.0)
        if keep_max:
            try:
                vi, vo = max(vi, float(n.get("vol_in") or 0)), max(vo, float(n.get("vol_out") or 0))
            except (TypeError, ValueError):
                pass
        n["vol_in"] = round(vi, 6)
        n["vol_out"] = round(vo, 6)


def _seed_path(n: dict, seed: str) -> list:
    for p in n.get("paths") or []:
        if p and p[0] == seed:
            return list(p)
    return []


def compute_cex_hits(payload: dict, max_hops: int | None = CEX_MAX_HOPS) -> dict[str, list[dict]]:
    """v20: báo ví sàn THEO TỪNG CẠNH thật nối ví sàn với 1 ví trong bản đồ của ví dev:
    tầng = tầng của ví đối tác + 1, chiều đúng (sàn -> ví = rút; ví -> sàn = nạp), mỗi khoản chỉ đếm 1 lần.
    Bỏ ví sau ví dịch vụ, cạnh sàn<->sàn và cạnh sâu hơn max_hops tầng. Ví 'NẠP SÀN (nghi)' không phải ví sàn:
    lệnh nạp của nó vào sàn được báo là 'nạp vào sàn (qua ví NẠP SÀN nghi)'."""
    nodes = {n["id"]: n for n in payload.get("nodes") or []}
    seeds = [s["address"] if isinstance(s, dict) else s for s in payload.get("seeds") or []]
    si = (payload.get("meta") or {}).get("seed_info") or {}
    if not seeds and si.get("address"):
        seeds = [si["address"]]
    hits: dict[str, list[dict]] = {s: [] for s in seeds}
    own = si.get("address") if (payload.get("meta") or {}).get("mode", "seed") == "seed" else None
    for e in payload.get("edges") or []:
        a, b = e.get("from"), e.get("to")
        na, nb = nodes.get(a) or {}, nodes.get(b) or {}
        ca, cb = is_real_cex(na), is_real_cex(nb)
        if ca == cb:  # không dính ví sàn, hoặc sàn <-> sàn (luồng nội bộ)
            continue
        cex, cp, wd = (a, b, True) if ca else (b, a, False)
        cn, pn = nodes[cex], nodes.get(cp) or {}
        if pn.get("behind_service"):
            continue
        sol = float(e.get("sol_eq") or 0)
        for s in (e.get("seeds") or seeds):
            if s not in hits:
                continue
            d = pn.get("depth") if (s == own and isinstance(pn.get("depth"), int)) else \
                (pn.get("depth_by_seed") or {}).get(s, pn.get("depth"))  # bản đồ của chính ví dev: tầng đã tính lại
            if d is None or (isinstance(d, (int, float)) and d >= 99):
                continue
            hop = int(d) + 1
            if max_hops and hop > int(max_hops):
                continue
            via = pn.get("role") == "cex_deposit" or pn.get("stop_reason") == "cex_deposit"
            # v20.1: đối tác là ví DỊCH VỤ/hub (nghi) -> vẫn ghi nhưng đánh dấu (liên kết yếu, không phải ví của dev)
            via_svc = pn.get("stop_reason") in ("hub", "service", "service_suspect")
            path = _seed_path(pn, s)
            hits[s].append({
                "exchange": cn.get("exchange") or cn.get("label") or "", "label": cn.get("label") or "", "address": cex,
                "counterparty": cp, "hop": hop, "withdraw_sol": round(sol, 4) if wd else 0.0,
                "deposit_sol": 0.0 if wd else round(sol, 4),
                "kind": "rút từ sàn (nguồn vốn)" if wd else ("nạp vào sàn (qua ví NẠP SÀN nghi)" if via else "nạp vào sàn"),
                "path": (path + [cex]) if path else [], "time": e.get("last_time") or e.get("first_time"),
                "from_prev": bool(e.get("from_prev") or pn.get("from_prev")), "via_deposit_suspect": via,
                "via_service": via_svc})
    for s in hits:  # ví dịch vụ xếp sau cùng tầng
        hits[s].sort(key=lambda h: (h["hop"], bool(h.get("via_service")), -(h["withdraw_sol"] + h["deposit_sol"])))
    return hits


def cex_hit_text(h: dict) -> str:
    """'Binance 2: rút 1,29 SOL → Fake… (tầng 2)'."""
    sol = h["withdraw_sol"] + h["deposit_sol"]
    cp = h.get("counterparty") or ""
    cps = f"{cp[:4]}…{cp[-4:]}" if len(cp) > 12 else cp
    act = (f"rút {sol:,.2f} SOL → {cps}" if h["withdraw_sol"] else f"nạp {sol:,.2f} SOL ← {cps}") if cp else f"{h['kind']} {sol:,.2f} SOL"
    return (f"{h.get('label') or h['exchange']}: {act} (tầng {h['hop']})" + (" · qua ví NẠP SÀN nghi" if h.get("via_deposit_suspect") else "")
            + (" · qua ví DỊCH VỤ nghi (liên kết yếu)" if h.get("via_service") else "")
            + (" · từ bản đồ cũ" if h.get("from_prev") else ""))


def write_html(payload: dict, out_path: Path, template: Path) -> None:
    vis_js = (VENDOR_DIR / "vis-network.min.js").read_text(encoding="utf-8")
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = template.read_text(encoding="utf-8")
    html = html.replace("__VIS_JS__", vis_js.replace("</script", "<\\/script"), 1)
    html = html.replace("__DATA__", data, 1)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_path, html)  # v20.1: ghi an toàn


def slim_payload(payload: dict) -> dict:
    slim = dict(payload)
    slim["nodes"] = [{k: v for k, v in n.items() if k != "vis"} for n in payload["nodes"]]
    slim["edges"] = [{k: v for k, v in e.items() if k != "vis"} for e in payload["edges"]]
    return slim


HUB_COLS = ["address", "dev_wallet", "depth", "why", "vol_in_sol", "vol_out_sol", "solscan", "gmgn", "so_ban_do"]


def clean_hub_rows(rows: list[dict], include_behind: bool = False, max_hop: int = 0) -> tuple[list[dict], dict]:
    """v20: hub_review.csv gọn để soi tay: (1) mặc định BỎ ví nằm sau ví dịch vụ (liên kết yếu, chủ yếu là nhiễu),
    (2) gộp trùng theo địa chỉ – các ví dev ghép vào 1 ô, tầng = tầng nhỏ nhất, (3) xếp tầng thấp (gần dev) trước.
    Trả về (dòng, thống kê)."""
    st = {"in": len(rows), "behind": 0, "dupes": 0}
    by: dict[str, dict] = {}
    for r in rows:
        if r.get("behind") and not include_behind:
            st["behind"] += 1
            continue
        a = r["address"]
        x = by.get(a)
        if x is None:
            by[a] = x = dict(r, _devs=[], _why=[], _n=0)
        else:
            st["dupes"] += 1
        x["_n"] += 1
        for d in str(r.get("dev") or "").split(" | "):
            d = d.strip()
            if d and d not in x["_devs"]:
                x["_devs"].append(d)
        w = str(r.get("why") or "").strip()
        if w and w not in x["_why"]:
            x["_why"].append(w)
        try:
            dep = int(r.get("depth"))
            x["depth"] = dep if not isinstance(x.get("depth"), int) or x.get("_dset") is None else min(x["depth"], dep)
            x["_dset"] = True
        except (TypeError, ValueError):
            pass
        for k in ("vol_in", "vol_out"):
            try:
                x[k] = max(float(x.get(k) or 0), float(r.get(k) or 0))
            except (TypeError, ValueError):
                pass
    out = []
    for x in by.values():
        x["dev"] = " | ".join(x["_devs"])
        x["why"] = " · ".join(x["_why"])[:500]
        x["n_maps"] = x["_n"]
        if not x.get("_dset"):
            x["depth"] = ""
        for k in ("_devs", "_why", "_n", "_dset"):
            x.pop(k, None)
        out.append(x)

    def key(x):
        d = x.get("depth")
        return (0 if isinstance(d, int) else 1, d if isinstance(d, int) else 0,
                -max(float(x.get("vol_in") or 0), float(x.get("vol_out") or 0)), x["address"])
    out.sort(key=key)
    if max_hop:  # tuỳ chọn: chỉ giữ ví trong N tầng đầu (0 = giữ hết)
        st["too_deep"] = sum(1 for x in out if isinstance(x.get("depth"), int) and x["depth"] > max_hop)
        out = [x for x in out if not (isinstance(x.get("depth"), int) and x["depth"] > max_hop)]
    st["out"] = len(out)
    return out, st


def write_hub_review(path: Path, rows: list[dict], include_behind: bool = False, clean: bool = True,
                     max_hop: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if clean:
        rows, _ = clean_hub_rows(rows, include_behind, max_hop)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HUB_COLS)
        for r in rows:
            w.writerow([r["address"], r["dev"], r["depth"], r["why"], r["vol_in"], r["vol_out"],
                        f"https://solscan.io/account/{r['address']}", f"https://gmgn.ai/sol/address/{r['address']}",
                        r.get("n_maps", 1)])
    from .alerts import safe_replace  # file đang mở trong Excel -> ghi sang hub_review_moi.csv
    return safe_replace(tmp, path)


def hub_rows(payload: dict) -> list[dict]:
    lab = {s["address"]: s["label"] for s in payload["seeds"]}
    return [{"address": n["id"], "dev": " | ".join(lab.get(s, s) for s in n["seeds"]), "depth": n["depth"],
             "why": ("DỊCH VỤ (nghi) · " if n.get("stop_reason") == "service_suspect" else "") + (n.get("note") or ""), "vol_in": n["vol_in"], "vol_out": n["vol_out"],
             "behind": bool(n.get("behind_service"))}
            for n in payload["nodes"] if n.get("stop_reason") in ("hub", "service_suspect")]


def write_reports(payload: dict, g: GraphBuilder, out_dir: Path, prefix: str = "report") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    # JSON đầy đủ (bỏ phần cấu hình hiển thị vis)
    slim = dict(payload)
    slim["nodes"] = [{k: v for k, v in n.items() if k != "vis"} for n in payload["nodes"]]
    slim["edges"] = [{k: v for k, v in e.items() if k != "vis"} for e in payload["edges"]]
    p = out_dir / f"{prefix}.json"
    atomic_write_text(p, json.dumps(slim, ensure_ascii=False, indent=1))  # v20.1
    files.append(p)

    seed_label = {s["address"]: s["label"] for s in payload["seeds"]}
    p = out_dir / f"{prefix}_nodes.csv"
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["address", "label", "type", "exchange", "depth", "vol_in_sol", "vol_out_sol",
                    "shared", "stop_reason", "note", "dev_wallets", "solscan", "gmgn"])
        for n in payload["nodes"]:
            w.writerow([n["id"], n["label"], n["type"], n["exchange"], n["depth"], n["vol_in"], n["vol_out"],
                        "YES" if n["shared"] else "", n["stop_text"], n["note"],
                        " | ".join(seed_label.get(s, s) for s in n["seeds"]),
                        f"https://solscan.io/account/{n['id']}", f"https://gmgn.ai/sol/address/{n['id']}"])
    files.append(p)

    p = out_dir / f"{prefix}_edges.csv"
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["from", "from_label", "to", "to_label", "sol", "usd_stable", "count",
                    "first_time_utc7", "last_time_utc7", "top_tx_solscan"])
        def ts(t):
            return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else ""
        lab = {n["id"]: n.get("label", "") for n in payload["nodes"]}
        for e in payload["edges"]:
            w.writerow([e["from"], lab.get(e["from"], ""), e["to"], lab.get(e["to"], ""), e["sol"], e["usd"],
                        e["count"], ts(e["first_time"]), ts(e["last_time"]),
                        f"https://solscan.io/tx/{e['txs'][0]['sig']}" if e["txs"] else ""])
    files.append(p)

    p = out_dir / f"{prefix}_summary.csv"
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["dev_wallet", "label", "nodes_reached", "cex_hits", "shared_with_other_devs"])
        for s in payload["seeds"]:
            a = s["address"]
            hits = payload["cex_hits"].get(a, [])
            hit_txt = " | ".join(cex_hit_text(h) for h in hits)
            others = sorted({seed_label.get(y, y) for x, y in payload["seed_links"] if x == a}
                            | {seed_label.get(x, x) for x, y in payload["seed_links"] if y == a})
            reached = sum(1 for n in payload["nodes"] if a in n["seeds"])
            w.writerow([a, s["label"], reached, hit_txt, " | ".join(others)])
    files.append(p)
    return files


def timestamped_copy(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    hist = path.parent / "history"
    hist.mkdir(exist_ok=True)
    dst = hist / f"{path.stem}_{stamp}{path.suffix}"
    shutil.copyfile(path, dst)
    return dst


def visible_subgraph(payload: dict, visible_seeds: set[str]) -> tuple[set[str], set[str]]:
    """Bản Python của logic ẩn/hiện ví dev trong bubblemap.html (dùng cho test).
    Ví hiện nếu ít nhất 1 ví dev đang hiện truy vết tới nó; cạnh hiện nếu thuộc ví dev đang hiện
    và cả hai đầu đều đang hiện."""
    vn = {n["id"] for n in payload["nodes"] if any(s in visible_seeds for s in n["seeds"])}
    ve = {e["id"] for e in payload["edges"]
          if any(s in visible_seeds for s in e["seeds"]) and e["from"] in vn and e["to"] in vn}
    return vn, ve


def _protected_ids(old: dict, protect=None) -> set:
    """v20.7 (e): ví KHÔNG BAO GIỜ bị bỏ khỏi bản đồ: ví dev, ví sàn/dừng, cờ đỏ/cam, ví gửi/nhận cụm chia tiền, ví có
    cảnh báo, + `protect` (watch_list, ví có cảnh báo trong alerts.csv … do trace.py truyền vào)."""
    out = set(protect or ())
    flags = old.get("flags") if isinstance(old.get("flags"), dict) else {}
    for a, f in flags.items():
        if isinstance(f, dict) and f.get("level") in ("red", "orange"):
            out.add(a)
    for n in old.get("nodes") or []:
        f = n.get("flag") if isinstance(n.get("flag"), dict) else {}
        if (n.get("type") in ("seed", "cex", "stop", "service") or n.get("exchange") or f.get("level") in ("red", "orange")
                or n.get("alert_count") or n.get("alerts") or n.get("alert_node")):
            out.add(n["id"])
        for c in n.get("splits") or []:
            if isinstance(c, dict):
                out.add(n["id"])
                out.update(c.get("dsts") or [])
    return out


def merge_prev_map(payload: dict, old: dict | None, max_age: int = 0, run_id: str | None = None,
                   allow_expire: bool = True, age_run: bool = True, reexpanded=None, protect=None,
                   pruned_out: list | None = None, pruned_edges_out: list | None = None) -> int:
    """Không để bản đồ nhỏ hơn thay bản đồ lớn hơn đã lưu: nếu bản cũ có nhiều ví hơn,
    gộp các ví/cạnh cũ còn thiếu vào bản mới (đánh dấu from_prev). Trả về số ví được gộp.
    v20: mỗi ví cũ có 'tuổi' (prev_age = số lần chạy liên tiếp KHÔNG thấy lại); quá max_age lần thì bỏ (0 = giữ mãi).
    Sau khi gộp: tính lại khối lượng vào/ra, tầng, ví sàn (cex_hits) trên bản đồ đã gộp.
    v20.6.2 (lỗi co bản đồ, ví dụ giảm ~65%): (1) LUÔN gộp (hợp theo địa chỉ) – trước chỉ gộp khi bản cũ nhiều ví hơn, nếu
    không thì ví cũ bị mất lặng lẽ; (2) tuổi đếm theo LẦN CHẠY (run_id), không theo mỗi lần lưu: lượt 2 'dùng thời gian
    dư' trong cùng lần chạy không tăng tuổi; (3) chỉ bỏ ví cũ khi allow_expire (lượt chính, quét hết hàng đợi) – lượt
    ngắn / dở dang chỉ đánh dấu ví cũ, không bao giờ bỏ.
    v20.7: (a) age_run=False (lượt 2+ trong cùng lần chạy) -> không tăng tuổi, không bỏ; (b) reexpanded = tập ví ĐÃ mở
    rộng thật lượt này: chỉ tăng tuổi ví X khi một ví nối với X trong bản đồ cũ đã được mở rộng lại mà không còn thấy X
    (None = như cũ, mọi ví vắng mặt đều tăng tuổi); (e) ví được bảo vệ (_protected_ids) không bao giờ bị bỏ;
    (f) ví bị bỏ được đưa vào pruned_out (trace.py ghi ra data_pruned.json) thay vì mất hẳn."""
    if not old:
        return 0
    if (old.get("meta", {}).get("seed_info", {}).get("address")
            != payload.get("meta", {}).get("seed_info", {}).get("address")):
        return 0
    have = {n["id"] for n in payload["nodes"]}
    added = expired = 0
    if run_id:
        payload.setdefault("meta", {})["run_id"] = run_id
    same_run = bool(run_id) and (old.get("meta") or {}).get("run_id") == run_id
    nb: dict = {}
    if reexpanded is not None:
        for e in old.get("edges") or []:
            nb.setdefault(e.get("to"), set()).add(e.get("from"))
            nb.setdefault(e.get("from"), set()).add(e.get("to"))
        reexpanded = set(reexpanded)
    prot = _protected_ids(old, protect)
    for n in old["nodes"]:
        if n["id"] not in have:
            age0 = int(n.get("prev_age") or (1 if n.get("from_prev") else 0))
            bump = age_run and not (same_run and n.get("from_prev"))
            if bump and reexpanded is not None and not (nb.get(n["id"], set()) & reexpanded):
                bump = False  # ví nối với nó chưa được mở rộng lại -> chưa có cơ hội 'thấy lại' -> giữ tuổi
            age = age0 + 1 if bump else max(age0, 1)
            if (allow_expire and age_run and not same_run and max_age and age > max_age and n.get("type") != "seed"
                    and n["id"] not in prot):
                expired += 1
                if pruned_out is not None:
                    pruned_out.append(dict(n, prev_age=age, pruned_at=(payload.get("meta") or {}).get("generated", "")))
                continue
            n = dict(n, from_prev=True, prev_age=age)
            if n.get("vis"):
                t_ = n["vis"].get("title") or ""
                if "VÍ CŨ" not in t_:  # v20.3: ghi rõ ví cũ, CHƯA quét lại lượt này (và vẽ mờ hơn)
                    t_ = (t_.replace("\n(từ bản đồ lần trước)", "")
                          + "\n🕘 VÍ CŨ – giữ lại từ bản đồ lần trước, CHƯA quét lại lượt này"
                          + (f" ({age} lần chạy không thấy lại)" if age > 1 else ""))
                n["vis"] = dict(n["vis"], title=t_, opacity=0.5)
            payload["nodes"].append(n)
            have.add(n["id"])
            added += 1
    if pruned_edges_out is not None and pruned_out:  # v20.7.1: giữ cả CẠNH của ví bị bỏ (khôi phục có nối)
        pids = {n_["id"] for n_ in pruned_out}
        pruned_edges_out.extend(dict(e) for e in old.get("edges") or [] if e.get("from") in pids or e.get("to") in pids)
    pairs = {(e["from"], e["to"]) for e in payload["edges"]}
    k = 0
    for e in old.get("edges") or []:
        if (e["from"], e["to"]) in pairs or e["from"] not in have or e["to"] not in have:
            continue
        k += 1
        eid = f"p{k}"
        e = dict(e, id=eid, from_prev=True)
        if e.get("vis"):
            e["vis"] = dict(e["vis"], id=eid)
        payload["edges"].append(e)
        pairs.add((e["from"], e["to"]))
    # v20.9 (T2): bỏ cạnh trỏ tới ví KHÔNG có trên bản đồ sau khi gộp (vd. ví bị bỏ do prev_keep_runs) – đếm vào meta
    dangling = [e for e in payload["edges"] if e.get("from") not in have or e.get("to") not in have]
    if dangling:
        dids = {id(e) for e in dangling}
        payload["edges"] = [e for e in payload["edges"] if id(e) not in dids]
    m = payload.setdefault("meta", {})
    m["dangling_edges_dropped"] = len(dangling)
    m["n_nodes"] = len(payload["nodes"])
    m["n_edges"] = len(payload["edges"])
    si = m.get("seed_info")
    if isinstance(si, dict):
        si["n_wallets"] = len(payload["nodes"])
        si["merged_prev"] = added
        si["prev_expired"] = expired
        si["prev_pct"] = round(100.0 * added / max(1, len(payload["nodes"])), 1)
    m["prev_merge"] = {"added": added, "expired": expired, "max_age": max_age,
                       "pct": round(100.0 * added / max(1, len(payload["nodes"])), 1)}
    # v20.1: cờ luật của ví cũ còn giữ lại trên bản đồ (luật tính trên đồ thị lượt này không thấy các ví đó);
    # ví cũ đã hết hạn thì cờ của nó cũng bỏ
    prev_ids = {n["id"] for n in payload["nodes"] if n.get("from_prev")}
    if prev_ids and isinstance(old.get("rule_hits"), list):
        rh = payload.setdefault("rule_hits", [])
        seen = {(h.get("address"), h.get("rule")) for h in rh if isinstance(h, dict)}
        for h in old["rule_hits"]:
            if isinstance(h, dict) and h.get("address") in prev_ids and (h.get("address"), h.get("rule")) not in seen:
                rh.append(dict(h, from_prev=True))
                seen.add((h.get("address"), h.get("rule")))
    finalize_payload(payload)
    return added
