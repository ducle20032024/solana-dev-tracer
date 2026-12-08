"""Gộp kết quả từng ví dev (output/<ví>/data.json) -> output/tong_hop.html + vi_chung.csv + hub_review.csv.

Bản tổng hợp chỉ giữ: ví dev, ví chung (xuất hiện trong bản đồ của >= 2 ví dev) và ví sàn CEX.
"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime
from pathlib import Path

from .flags import LEVEL_COLORS, LEVELS
from .output import COLORS, _short, hub_rows, write_hub_review, write_html


def _behind_mode() -> str:
    try:
        from .config import ROOT
        from .flags import load_rules
        return str((load_rules(ROOT / "flag_rules.json").get("services") or {}).get("behind_service", "hide") or "hide").lower()
    except Exception:  # noqa: BLE001
        return "hide"


def load_seed_results(out_dir: Path, behind: str | None = None) -> list[dict]:
    """v19.1c: gắn nhãn 'sau ví dịch vụ' ngay khi nạp (cả bản đồ cũ chưa quét lại) -> watch list & bản đồ tổng hợp
    cũng được lọc. Không ghi lại data.json."""
    from .output import mark_behind_service
    mode = behind or _behind_mode()
    res = []
    for p in sorted(out_dir.glob("*/data.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        info = d.get("meta", {}).get("seed_info") or {}
        if not info.get("address"):
            continue
        d["_dir"] = p.parent.name
        if mode in ("hide", "prune"):
            try:
                r = mark_behind_service(d, mode)
                d.setdefault("meta", {})["n_behind_service"] = r.get("behind", 0)
            except Exception:  # noqa: BLE001
                pass
        res.append(d)
    return res


def merge(results: list[dict], flags: dict | None = None, shared_rule: dict | None = None) -> dict:
    flags = flags or {}
    seeds = []
    nodes: dict[str, dict] = {}
    cex_hits = {}
    for d in results:
        info = d["meta"]["seed_info"]
        s = info["address"]
        seeds.append({"address": s, "label": info.get("label") or _short(s),
                      "html": f"{d['_dir']}/{info.get('html', '')}", "info": info})
        try:  # v20: tính lại theo từng cạnh (bản đồ v19 lưu số cũ sai: cộng mọi cạnh, sai chiều)
            from .output import CEX_MAX_HOPS, compute_cex_hits
            cex_hits[s] = compute_cex_hits(d, (d.get("meta") or {}).get("cex_max_hops", CEX_MAX_HOPS)).get(s, [])
        except Exception:  # noqa: BLE001
            cex_hits[s] = (d.get("cex_hits") or {}).get(s, [])
        for n in d["nodes"]:
            a = n["id"]
            m = nodes.setdefault(a, {"id": a, "label": n["label"], "type": n["type"], "exchange": n["exchange"],
                                     "per_seed": {}, "stop_reason": n.get("stop_reason", ""),
                                     "note": n.get("note", ""), "source": n.get("source", "")})
            m["behind_all"] = m.get("behind_all", True) and bool(n.get("behind_service"))
            if n["type"] == "seed":
                m["type"] = "seed"
            elif n["type"] in ("cex", "stop") or n.get("stop_reason") in ("hub", "service", "service_suspect"):
                m["excluded"] = True  # ví sàn / dịch vụ / hub: không tính là ví chung
            if not m["label"] and n["label"]:
                m["label"] = n["label"]
            m["per_seed"][s] = {"depth": (n.get("depth_by_seed") or {}).get(s, n["depth"]),
                                "role": (n.get("role_by_seed") or {}).get(s, ""),
                                "sol": round(n["vol_in"] + n["vol_out"], 4),
                                "vol_in": n["vol_in"], "vol_out": n["vol_out"]}
    seed_ids = {x["address"] for x in seeds}
    for a in seed_ids:  # ví dev luôn có mặt (kể cả khi ví khác chưa chạm tới)
        if a in nodes:
            nodes[a]["type"] = "seed"
            nodes[a]["label"] = next(x["label"] for x in seeds if x["address"] == a)
    shared = [a for a, m in nodes.items()
              if m["type"] == "seed" or (m["type"] == "wallet" and not m.get("excluded"))]
    shared = [a for a in shared if len(nodes[a]["per_seed"]) >= 2]
    # v19.1c: ví chỉ nối tới MỌI ví dev qua ví dịch vụ -> liên kết yếu, không tính là ví chung
    shared = [a for a in shared if nodes[a]["type"] == "seed" or not nodes[a].get("behind_all")]
    from .flags import DEFAULT_RULES, _weak_links
    sh = dict(DEFAULT_RULES["shared"], **(shared_rule or {}))
    if sh.get("ignore_weak", True):  # mọi ví dev chỉ chạm tới ở tầng sâu qua ví trung chuyển -> không phải ví chung
        weak = _weak_links(results, sh)
        from .flags import effective_seeds
        shared = [a for a in shared if nodes[a]["type"] == "seed"
                  or len(effective_seeds(set(nodes[a]["per_seed"]), weak.get(a, set()))) >= sh.get("min_devs", 2)]
    keep = {a for a, m in nodes.items() if m["type"] in ("seed", "cex") or a in shared}
    keep &= set(nodes)
    max_vol = max([sum(v["sol"] for v in nodes[a]["per_seed"].values()) for a in keep] + [1.0])
    out_nodes, out_edges = [], []
    for a in keep:
        m = nodes[a]
        vol = sum(v["sol"] for v in m["per_seed"].values())
        is_shared = a in shared
        if m["type"] == "cex":
            label, color = f"🏦 {m['exchange'] or m['label']}", COLORS["cex"]
        elif m["type"] == "seed":
            label, color = m["label"], COLORS["seed"]
        else:
            label, color = m["label"] or _short(a), COLORS["d2"]
        if is_shared:
            label = "★ " + label
        fl = flags.get(a)
        border, bw = ("#0e1117", 1.5)
        if fl:
            border, bw = LEVEL_COLORS[fl["level"]], 6
        elif is_shared:
            border, bw = COLORS["shared"], 4
        seeds_of = sorted(s for s in m["per_seed"] if s in seed_ids)
        title = f"{label}\n{a}\n" + "\n".join(
            f"{next(x['label'] for x in seeds if x['address'] == s)}: tầng {m['per_seed'][s]['depth']} · "
            f"{m['per_seed'][s]['sol']:,.2f} SOL" for s in seeds_of)
        if fl:
            src = "ghim tay" if fl.get("source") == "ghim tay" else "luật: " + ", ".join(fl.get("rule_names", []))
            title += f"\n🚩 Cờ {LEVELS[fl['level']]} ({src}): {fl['reason']}"
        size = 12 + 50 * math.sqrt(vol / max_vol)
        if m["type"] == "seed":
            size = max(size, 28)
        out_nodes.append({
            "id": a, "label": m["label"], "type": m["type"], "exchange": m["exchange"], "source": m["source"],
            "depth": 0 if m["type"] == "seed" else min(v["depth"] for v in m["per_seed"].values()),
            "seeds": seeds_of, "shared": is_shared, "truncated": False, "stop_reason": m["stop_reason"],
            "stop_text": "", "note": m["note"], "vol_in": round(sum(v["vol_in"] for v in m["per_seed"].values()), 4),
            "vol_out": round(sum(v["vol_out"] for v in m["per_seed"].values()), 4), "paths": [],
            "per_seed": m["per_seed"], "flag": fl, "splits": [],
            "behind_service": bool(m.get("behind_all")) and m["type"] != "seed",
            "vis": {"id": a, "label": label, "size": round(size, 1), "borderWidth": bw,
                    "color": {"background": color, "border": border,
                              "highlight": {"background": color, "border": "#ffffff"},
                              "hover": {"background": color, "border": "#ffffff"}},
                    "title": title, "font": {"size": 15 if m["type"] in ("seed", "cex") else 12}},
        })
        # cạnh tóm tắt: ví dev <-> ví này (tầng, SOL trong bản đồ của ví dev đó)
        for s in seeds_of:
            if s == a:
                continue
            ps = m["per_seed"][s]
            src, dst = (a, s) if ps["role"] == "funder" else (s, a)
            i = len(out_edges)
            lbl = f"tầng {ps['depth']} · {ps['sol']:,.2f} SOL"
            out_edges.append({
                "id": f"m{i}", "from": src, "to": dst, "sol": ps["sol"], "usd": 0, "sol_eq": ps["sol"], "count": 0,
                "first_time": None, "last_time": None, "seeds": [s], "txs": [], "summary": True,
                "vis": {"id": f"m{i}", "from": src, "to": dst, "label": lbl, "dashes": ps["depth"] > 1,
                        "width": 1.5 + 4 * math.sqrt(ps["sol"] / max_vol),
                        "color": {"color": "#8a6d00" if m["type"] == "cex" else "#3d4a5c"},
                        "title": f"{lbl} (đường đi chi tiết: mở file của ví dev)"},
            })
    shared_sorted = sorted(shared, key=lambda a: (-len(nodes[a]["per_seed"]), a))
    pairs = sorted({tuple(sorted((x, y))) for a in shared for x in nodes[a]["per_seed"]
                    for y in nodes[a]["per_seed"] if x < y and x in seed_ids and y in seed_ids})
    return {
        "meta": {"mode": "merge", "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
                 "n_nodes": len(out_nodes), "n_edges": len(out_edges),
                 "n_cex": sum(1 for n in out_nodes if n["type"] == "cex"),
                 "n_shared": len([a for a in shared if nodes[a]["type"] != "seed"]),
                 "params": {}, "errors": [], "depth_stats": {"nodes_per_depth": {}, "max_depth_reached": 0,
                                                             "stop_reasons": {}},
                 "stop_texts": {}, "level_names": LEVELS, "seed_info": {}},
        "colors": COLORS, "seeds": seeds, "nodes": out_nodes, "edges": out_edges, "cex_hits": cex_hits,
        "shared": shared_sorted, "seed_links": [list(p) for p in pairs],
        "flags": {a: f for a, f in flags.items() if a in keep},
        "_all": nodes,
    }


def write_merge(out_dir: Path, template: Path, flags: dict | None = None, alerts: list | None = None,
                shared_rule: dict | None = None,
                new_run: str | None = None, hub_include_behind: bool = False,
                hub_max_hop: int = 0) -> dict:
    results = load_seed_results(out_dir)
    m = merge(results, flags, shared_rule)
    allnodes = m.pop("_all")
    if alerts is not None:
        from .alerts import apply_alert_borders
        apply_alert_borders(m, alerts)
        m["alerts"] = alerts
        m["alerts_new_run"] = new_run
    html = out_dir / "tong_hop.html"
    write_html(m, html, template)
    lab = {s["address"]: s["label"] for s in m["seeds"]}
    csvp = out_dir / "vi_chung.csv"
    with csvp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["address", "label", "type", "so_vi_dev", "vi_dev", "tang_theo_vi_dev", "sol_theo_vi_dev",
                    "co", "nguon_co", "ly_do_co", "solscan"])
        for a in m["shared"]:
            n = allnodes[a]
            ps = {s: v for s, v in n["per_seed"].items() if s in lab}
            fl = (flags or {}).get(a) or {}
            w.writerow([a, n["label"], n["type"], len(ps), " | ".join(lab[s] for s in ps),
                        " | ".join(f"{lab[s]}: {v['depth']}" for s, v in ps.items()),
                        " | ".join(f"{lab[s]}: {v['sol']}" for s, v in ps.items()),
                        fl.get("level", ""), fl.get("source", ""), fl.get("reason", ""), f"https://solscan.io/account/{a}"])
    hubs = []
    for d in results:
        hubs += hub_rows(d)
    hubs += payout_candidates(alerts or [], allnodes, lab)
    hubp = write_hub_review(out_dir / "hub_review.csv", hubs, include_behind=hub_include_behind,
                            max_hop=hub_max_hop)
    return {"html": html, "csv": csvp, "hub_csv": hubp, "n_seeds": len(m["seeds"]),
            "n_shared": m["meta"]["n_shared"], "shared": m["shared"]}


def payout_candidates(alerts: list, allnodes: dict | None = None, lab: dict | None = None, min_wallets: int = 10) -> list[dict]:
    """Ví cấp tiền cho >= N 'ví mới' (cảnh báo new_wallet) -> nghi ví chi trả / dịch vụ: ĐƯA VÀO hub_review để soi tay,
    KHÔNG tự gắn nhãn."""
    per: dict[str, dict] = {}
    for r in alerts:
        if r.get("signal") != "new_wallet":
            continue
        p = [x.strip() for x in (r.get("path") or "").split("→") if x.strip()]
        if len(p) < 2:
            continue
        d = per.setdefault(p[-2], {"ws": set(), "sol": 0.0, "origin": r.get("origin") or ""})
        if r["wallet"] not in d["ws"]:
            d["ws"].add(r["wallet"])
            d["sol"] += float(r.get("sol") or 0)
    out = []
    for a, d in sorted(per.items(), key=lambda kv: -len(kv[1]["ws"])):
        if len(d["ws"]) < min_wallets:
            continue
        n = (allnodes or {}).get(a) or {}
        out.append({"address": a, "dev": d["origin"] or " | ".join((lab or {}).get(s, s) for s in n.get("per_seed", {})),
                    "depth": min((v.get("depth", 0) for v in n.get("per_seed", {}).values()), default=""),
                    "why": f"NGHI VÍ CHI TRẢ / DỊCH VỤ: cấp tiền cho {len(d['ws'])} ví mới · {d['sol']:,.1f} SOL (soi tay, chưa gắn nhãn)",
                    "vol_in": n.get("vol_in", ""), "vol_out": n.get("vol_out", "")})
    return out
