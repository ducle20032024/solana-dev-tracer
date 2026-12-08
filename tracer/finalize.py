"""Bước cuối mỗi lần chạy (và --merge-only): tính lại cờ theo luật cho MỌI ví dev đã có kết quả,
vẽ lại bản đồ mới nhất của từng ví dev với cờ hiện tại, gộp tong_hop.html, ghi flags_current.csv, watch.txt."""
from __future__ import annotations

import json

from .fileutil import atomic_write_text
from pathlib import Path

from .flags import apply_flags, global_rule_hits, load_manual, resolve, update_watch, write_current
from .merge import load_seed_results, write_merge
from .output import write_html


def finalize(out_dir: Path, template: Path, rules: dict, flags_csv: Path, watch_path: Path | None,
             alerts: list | None = None, alert_rows: list | None = None, new_run: str | None = None,
             bots: dict | None = None) -> dict:
    """alerts: cảnh báo gần đây (viền + mục "Cảnh báo mới"); alert_rows: ví mới cần thêm vào bản đồ.
    v20.3: bots ({ví: 'sender'|'buyer'} – bot bắn tỉa đã nhận diện ở bước cảnh báo): cờ CAM theo luật -> VÀNG
    (không kéo vào danh sách theo dõi); luật ví chung đếm theo NHÓM ví dev."""
    results = load_seed_results(out_dir)
    g_hits = global_rule_hits(results, rules)
    n_group_merged = 0
    if (rules.get("shared") or {}).get("enabled", True) and (rules.get("shared") or {}).get("count_groups", True):
        r0 = dict(rules, shared=dict(rules.get("shared") or {}, count_groups=False))
        n_group_merged = max(0, sum(1 for h in global_rule_hits(results, r0) if h["rule"] == "shared")
                             - sum(1 for h in g_hits if h["rule"] == "shared"))
    hits = [h for d in results for h in d.get("rule_hits", [])] + g_hits
    # ví sàn / dịch vụ / hub (ở BẤT KỲ bản đồ nào, hoặc có trong labels/services.json): bỏ cờ chia tiền
    # còn sót trong data.json cũ (luật ví chung đã loại trừ trong global_rule_hits)
    from .config import DATA_DIR
    from .labels import LabelBook
    lb = LabelBook.load(DATA_DIR)
    excl = {n["id"] for d in results for n in d["nodes"]
            if n["type"] in ("cex", "stop") or n.get("stop_reason") in ("hub", "service", "service_suspect")}
    excl |= set(lb.services) | set(lb.cex)
    hits = [h for h in hits if not (h["rule"] == "split" and h["address"] in excl)]
    manual = load_manual(flags_csv)
    flags = resolve(hits, manual, rules)
    n_bot = 0
    for a in (bots or {}):
        f = flags.get(a)
        if f and f["source"] == "luật" and f["level"] == "orange":
            f["level"] = "yellow"
            f["reason"] = (f["reason"] + " · " if f["reason"] else "") + "nghi bot bắn tỉa (cụm chia tiền mua hàng loạt token) – hạ cam -> vàng"
            n_bot += 1
    labels = {}
    for d in results:
        for n in d["nodes"]:
            if n.get("label") and n["id"] not in labels:
                labels[n["id"]] = n["label"]
        info = d["meta"]["seed_info"]
        if all("vis" in n for n in d["nodes"]):  # data.json đầy đủ -> vẽ lại bản đồ mới nhất với cờ hiện tại
            if alert_rows:
                from .alerts import inject_alert_nodes
                inject_alert_nodes(d, alert_rows, d.get("colors") or {})
            apply_flags(d, flags)
            if alerts is not None:
                from .alerts import apply_alert_borders
                apply_alert_borders(d, alerts)
                d["alerts"] = [a for a in alerts if a["wallet"] in {n["id"] for n in d["nodes"]}]
                d["alerts_new_run"] = new_run
            d2 = {k: v for k, v in d.items() if k != "_dir"}
            write_html(d2, out_dir / d["_dir"] / info["html"], template)
            atomic_write_text(out_dir / d["_dir"] / "data.json", json.dumps(d2, ensure_ascii=False))  # v20: ghi an toàn
    r = write_merge(out_dir, template, flags, alerts, shared_rule=rules.get("shared"), new_run=new_run,
                    hub_include_behind=bool((rules.get("services") or {}).get("hub_review_include_behind", False)),
                    hub_max_hop=int((rules.get("services") or {}).get("hub_review_max_hop", 0) or 0))
    r["flags_csv"] = write_current(out_dir / "flags_current.csv", flags, labels)
    r["flags"] = flags
    r["n_bot_demoted"] = n_bot
    r["n_group_merged"] = n_group_merged
    r["n_manual"] = sum(1 for f in flags.values() if f["source"] == "ghim tay")
    if watch_path:
        r["n_watch_auto"] = update_watch(watch_path, flags)
    return r
