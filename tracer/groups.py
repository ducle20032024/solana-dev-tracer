"""v20.3: gộp các ví dev thành NHÓM khi bản đồ của chúng thực chất là một mạng lưới.

Hai ví dev A, B cùng nhóm khi CẢ HAI điều kiện đúng:
  1. nối nhau trong <= max_link_hops bước (A có trong bản đồ B, hoặc ngược lại, cách <= N bước / có lệnh chuyển thẳng);
  2. dùng chung > min_shared_frac số ví (tính trên bản đồ NHỎ hơn; chỉ ví thường – bỏ ví sàn / dịch vụ / hub / ví dev).

Dùng cho: đếm cảnh báo 1 lần / nhóm (chia thời gian bản đồ), khoá cảnh báo 'chia tiền rồi cùng mua' 1 lần / nhóm,
luật 'ví chung' đếm số NHÓM (không đếm 2 ví dev cùng nhóm là 2), credit theo nhóm trong run_log.
Không gọi RPC – chỉ đọc data.json đã có.

v20.4 (L3) – nhóm BẮC CẦU: A–B và B–C đủ điều kiện thì A, B, C cùng 1 nhóm dù A–C không nối (B là ví trung gian của cùng
một người vận hành). Đây là lựa chọn có chủ ý (mặc định). Cặp chỉ nối qua bắc cầu được ghi rõ trong log
('A + C: bắc cầu qua B'). Muốn chặt hơn: groups.require_all_pairs = true -> chỉ gộp khi MỌI cặp trong nhóm đều đủ điều kiện."""
from __future__ import annotations

DEFAULTS = {"enabled": True, "max_link_hops": 1, "min_shared_frac": 0.3, "require_all_pairs": False}
_EXCL_STOP = ("hub", "service", "service_suspect")


def _cfg(cfg: dict | None) -> dict:
    c = dict(DEFAULTS)
    for k, v in (cfg or {}).items():
        if not str(k).startswith("_"):
            c[k] = v
    return c


def _wallet_ids(d: dict, seeds: set) -> set:
    return {n["id"] for n in d.get("nodes") or []
            if n.get("type") == "wallet" and n.get("stop_reason") not in _EXCL_STOP and n["id"] not in seeds}


def _hop(d: dict, a: str, b: str) -> int | None:
    """Số bước từ ví dev a tới ví dev b trong bản đồ của a (None = không thấy)."""
    best = None
    for n in d.get("nodes") or []:
        if n["id"] != b:
            continue
        for p in n.get("paths") or []:
            if p and p[0] == a and p[-1] == b:
                h = len(p) - 1
                best = h if best is None else min(best, h)
    for e in d.get("edges") or []:
        if {e.get("from"), e.get("to")} == {a, b}:
            best = 1 if best is None else min(best, 1)
    return best


def dev_groups(results: list[dict], cfg: dict | None = None, order: list[str] | None = None) -> dict:
    """{'of': {ví dev: mã nhóm}, 'members': {mã nhóm: [ví dev]}, 'links': [...]}. Mã nhóm = ví dev đứng đầu trong
    dev_wallets.json (`order`) – ổn định giữa các lần chạy (khoá cảnh báo cũ vẫn khớp)."""
    c = _cfg(cfg)
    by = {}
    for d in results or []:
        s = ((d.get("meta") or {}).get("seed_info") or {}).get("address")
        if s:
            by[s] = d
    seeds = list(by)
    rank = {s: i for i, s in enumerate(order or [])}
    seeds.sort(key=lambda s: (rank.get(s, 10 ** 6), s))
    parent = {s: s for s in seeds}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    links = []
    if c.get("enabled", True) and len(seeds) > 1:
        sset = set(seeds)
        ids = {s: _wallet_ids(by[s], sset) for s in seeds}
        mh = int(c.get("max_link_hops", 1) or 0)
        mf = float(c.get("min_shared_frac", 0.3) or 0)
        for i, a in enumerate(seeds):
            for b in seeds[i + 1:]:
                hs = [h for h in (_hop(by[a], a, b), _hop(by[b], b, a)) if h is not None]
                hop = min(hs) if hs else None
                inter = len(ids[a] & ids[b])
                frac = inter / max(1, min(len(ids[a]), len(ids[b])))
                ok = hop is not None and hop <= mh and frac > mf
                links.append({"a": a, "b": b, "hop": hop, "shared": inter, "frac": round(frac, 3), "grouped": ok})
        okp = {frozenset((x["a"], x["b"])) for x in links if x["grouped"]}
        allp = bool(c.get("require_all_pairs", False))
        for x in links:
            if x["grouped"]:
                a, b = x["a"], x["b"]
                ra, rb = find(a), find(b)
                if ra != rb and allp:
                    ca = [s for s in seeds if find(s) == ra]
                    cb = [s for s in seeds if find(s) == rb]
                    if not all(frozenset((u, v)) in okp for u in ca for v in cb):
                        x["grouped"] = False
                        x["skipped"] = "require_all_pairs"
                        continue
                if ra != rb:  # gốc = ví đứng trước trong dev_wallets.json
                    if (rank.get(ra, 10 ** 6), ra) <= (rank.get(rb, 10 ** 6), rb):
                        parent[rb] = ra
                    else:
                        parent[ra] = rb
    of = {s: find(s) for s in seeds}
    members: dict[str, list] = {}
    for s in seeds:
        members.setdefault(of[s], []).append(s)
    okp = {frozenset((x["a"], x["b"])) for x in links if x["grouped"]}
    bridged = []
    for gid, ms in members.items():
        for i, u in enumerate(ms):
            for v in ms[i + 1:]:
                if frozenset((u, v)) not in okp:
                    via = [w for w in ms if w not in (u, v) and frozenset((u, w)) in okp and frozenset((w, v)) in okp]
                    bridged.append({"a": u, "b": v, "via": via, "group": gid})
    return {"of": of, "members": members, "links": links, "bridged": bridged}


def group_of(groups: dict | None, s: str) -> str:
    return ((groups or {}).get("of") or {}).get(s, s)


def group_label(groups: dict | None, gid: str, seeds: dict | None = None) -> str:
    ms = ((groups or {}).get("members") or {}).get(gid) or [gid]
    return " + ".join(((seeds or {}).get(s) or {}).get("label") or f"{s[:4]}…{s[-4:]}" for s in ms)


def groups_text(groups: dict | None, seeds: dict | None = None) -> str:
    """'Dev Token EXAMPLE_C + Dev Token EXAMPLE_B (nối 1 bước, chung nhiều ví, vd. ~50%)' cho các nhóm >= 2 ví dev."""
    out = []
    for gid, ms in ((groups or {}).get("members") or {}).items():
        if len(ms) < 2:
            continue
        ls = [x for x in (groups or {}).get("links") or [] if x["grouped"] and x["a"] in ms and x["b"] in ms]
        det = ", ".join(f"nối {x['hop']} bước, chung {x['shared']} ví = {x['frac'] * 100:.0f}%" for x in ls)
        lab = lambda a: ((seeds or {}).get(a) or {}).get("label") or f"{a[:4]}…{a[-4:]}"  # noqa: E731
        br = [x for x in (groups or {}).get("bridged") or [] if x["group"] == gid]
        if br:  # v20.4 (L3): ghi rõ cặp chỉ cùng nhóm nhờ bắc cầu
            det += ("; " if det else "") + "; ".join(
                f"{lab(x['a'])} + {lab(x['b'])}: bắc cầu qua " + (", ".join(lab(v) for v in x["via"]) or "nhiều bước")
                for x in br)
        out.append(group_label(groups, gid, seeds) + (f" ({det})" if det else ""))
    return "; ".join(out)


def load_groups(out_dir, rules: dict | None, order: list[str] | None = None) -> dict:
    """Đọc data.json đã lưu (lần chạy trước) -> nhóm. Lỗi -> mỗi ví dev một nhóm."""
    try:
        from .merge import load_seed_results
        return dev_groups(load_seed_results(out_dir), (rules or {}).get("groups"), order)
    except Exception:  # noqa: BLE001
        return {"of": {}, "members": {}, "links": []}
