"""Cờ cảnh báo theo LUẬT (tính lại mỗi lần chạy) + ghim tay trong flags.csv.

- Luật & ngưỡng: flag_rules.json (người dùng sửa được).
- flags.csv: chỉ ghim tay / ghi đè, LUÔN thắng luật. level: red | orange | yellow | ignore (tắt cờ).
- Ví không còn khớp luật nào -> tự hạ / bỏ cờ. Nhiều luật khớp -> mức cao nhất thắng.
- Kết quả: output/flags_current.csv (address, level, source, rules, reason).
"""
from __future__ import annotations

import csv
import json

from .fileutil import atomic_write_text
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .labels import is_valid_address


def is_real_cex_node(n) -> bool:
    """v20.1: ví sàn THẬT (nhãn sàn) – nhận Node của engine hoặc dict của data.json. 'NẠP SÀN (nghi)' không tính."""
    g = (lambda k: n.get(k)) if isinstance(n, dict) else (lambda k: getattr(n, k, None))
    return n is not None and g("type") == "cex" and g("role") != "cex_deposit" and g("stop_reason") != "cex_deposit"

TZ = timezone(timedelta(hours=7))

LEVELS = {"red": "Đỏ", "orange": "Cam", "yellow": "Vàng"}
LEVEL_COLORS = {"red": "#ff2d2d", "orange": "#ff922b", "yellow": "#ffd43b"}
LEVEL_RANK = {"red": 3, "orange": 2, "yellow": 1}

RULE_NAMES = {
    "dev_out_gt_in": "Ví dev ra > {ratio:g}× vào",
    "reactivated": "Hoạt động lại sau > {idle_days} ngày im",
    "recent_big_from_dev": "Nhận ≥ {min_sol:g} SOL từ ví dev trong {days} ngày qua",
    "split": "Chia tiền (≥ {min_wallets} ví / {window_min:g} phút)",
    "cex_deposit": "Nạp vào sàn trong ≤ {max_hops} tầng",
    "shared": "Ví chung (≥ {min_devs} ví dev)",
    "hub": "HUB cần soi tay",
    "not_fully_scanned": "Bản đồ chưa quét hết",
}

DEFAULT_RULES = {
    "dev_out_gt_in": {"enabled": True, "level": "red", "ratio": 5.0},
    # đỏ CHỈ khi đi kèm 1 luật đỏ khác; đứng một mình -> level_alone (cam)
    "reactivated": {"enabled": True, "level": "red", "idle_days": 90, "level_alone": "orange"},
    "recent_big_from_dev": {"enabled": True, "level": "red", "min_sol": 10.0, "days": 7},
    "split": {"enabled": True, "level": "orange", "min_wallets": 5, "window_min": 10, "min_sol": 0.05},
    "cex_deposit": {"enabled": True, "level": "orange", "max_hops": 5},
    # bỏ qua kết nối yếu: mọi ví dev chỉ chạm tới ví này ở tầng > weak_beyond_hop QUA ví trung chuyển
    # (PHÂN PHỐI / NẠP SÀN nghi / hub / dịch vụ / ví có >= via_min_links đối tác)
    "shared": {"enabled": True, "level": "orange", "min_devs": 2, "ignore_weak": True, "weak_beyond_hop": 5,
               "via_min_links": 10, "count_max_hop": 10,
               "count_groups": True},  # v20.3: ví dev cùng NHÓM (groups) chỉ tính 1
    "hub": {"enabled": True, "level": "yellow"},
    "not_fully_scanned": {"enabled": True, "level": "yellow"},
    "alerts": {},  # ngưỡng cảnh báo – mặc định trong tracer/alerts.py (DEFAULT_ALERTS)
}


RULES_VERSION = 2
NOTICES: list[str] = []


DEFAULT_RULES.setdefault("holders", {})
# v19: giới hạn tầng cho mọi ví + chuỗi chuyển thẳng
DEFAULT_RULES.setdefault("depth", {"max_hops": 12, "chain_ratio": 0.9, "chain_min_sol": 0.1, "chain_min_len": 3,
                                   "chain_max_len": 500, "chain_end_reset_hop": True,
                                   "allow_unlimited": False})
# v15: MỘT ngưỡng "dịch vụ / bot" dùng chung cho bản đồ (lựa chọn 1), cảnh báo (2) và quét holder (3)
DEFAULT_RULES.setdefault("rpc", {"retry_primary_min": 5, "max_backup_min": 10, "stop_when_no_credit": 1, "quota_waits": 2,  # v19.1b
                                 # v20: bị 429 -> giảm ~25% tốc độ (tối thiểu min_rps), 30 giây ổn định -> tăng lại 10%
                                 "adaptive_429": True, "slowdown_factor": 0.75, "min_rps": 4, "ramp_up_after_s": 15,
                                 "ramp_up_step": 0.1, "tx_batch_size": 5, "tx_batch_min": 5,  # v20.7: lô 5
                                 # v20.2: chỉ giảm tốc khi >= 8 lần 429 trong 10 giây; hồi +1 req/s mỗi 15 giây không 429
                                 "slow_after_429s": 3, "slow_window_s": 10, "ramp_up_step_rps": 1,  # v20.7: 3 lần
                                 # v20.1: trần tốc độ (gói Helius FREE = 10 req/s); lô bị hạ vì 429 -> 120 s ổn định thì trả lại
                                 "max_rps": 8, "batch_restore_after_s": 120,  # v20.7: trần 8 (Free)
                                 # v20.7: tỉ lệ 429 > 10% trong 60 giây (>= 20 request) -> cũng giảm tốc
                                 "slow_429_ratio": 0.1, "slow_ratio_window_s": 60, "slow_ratio_min_reqs": 20,
                                 # v20.8: MỘT bộ giới hạn cả tiến trình cho Parsed Events + Enhanced (Free: 2 req/s, trần cứng 2);
                                 # lô getTransaction gửi ở cuối khung thời gian của lô (đỡ dồn 429)
                                 "parsed_events_rps": 1.5, "batch_pace_end": 1})
# v20.1: credit ước tính cho mỗi method (KIỂM TRA bảng điều khiển Helius: có tài liệu ghi 10 cho getSignatures/getTransaction)
DEFAULT_RULES.setdefault("credit_weights", {"default": 1, "getSignaturesForAddress": 1, "getTransaction": 1,
                                            "getProgramAccounts": 10, "getTokenAccounts": 10, "getAsset": 10,
                                            "getTokenLargestAccounts": 1, "enhanced": 100})
DEFAULT_RULES.setdefault("services", {"min_tx_per_day": 2000, "max_sol_volume": 10000, "behind_service": "hide",
                                      "hub_review_include_behind": False, "hub_review_max_hop": 0})  # v20
# v20: quỹ credit (ước tính) – hết quỹ thì dừng có kiểm soát, lưu kết quả, ghi run_log. 0 = không giới hạn.
# v20.2: Helius Enhanced = 100 credit/lần -> bản đồ tốn nhiều credit nhất; cảnh báo và holder tốn ít hơn
# -> quỹ mặc định ~2 lần mức đó để lượt bình thường KHÔNG bị dừng sớm
DEFAULT_RULES.setdefault("budget", {"run_total_credit": 70000, "map_credit": 50000,
                                    # v20.1: mỗi ví dev có quỹ mềm = map_credit × phần chia; ghi dồn file quỹ mỗi N credit
                                    "per_dev_credit": True, "sync_every_credit": 300})
# v20: chia thời gian bản đồ theo mức hoạt động của dev + tải trước song song
DEFAULT_RULES.setdefault("map", {"priority_by_activity": True, "activity_days": 3, "min_share": 0.1, "max_share": 0.6,
                                 "prefetch": 0, "prev_keep_runs": 5,
                                 # v20.3: tải trước TẮT mặc định (v20.2: tải trước nhiều ví nhưng không dùng được); Enhanced chỉ lọc
                                 # chữ ký CHƯA có gợi ý trong bộ nhớ, và chỉ khi lời >= enhanced_break_even lần chi phí
                                 "enhanced_break_even": 1.0,
                                 # v20.4: lọc trước bằng Helius Parsed Events (10 credit / 100 chữ ký) thay Enhanced (100);
                                 # tải thẳng tối đa direct_max_txs giao dịch / khúc (nhiều hơn -> lọc trước, ít request hơn)
                                 "prefilter_api": "parsed_events", "direct_max_txs": 500,
                                 # v20.5 (M3'): coi lệnh mua/bán pump.fun (Parsed Events) là swap -> không tải chi tiết
                                 "pump_as_swap": False,
                                 # v20.6 (L-2): sau N lượt liên tiếp lọc trước lỗi tạm -> cảnh báo + tải thẳng có trần
                                 "prefilter_fail_runs": 3,
                                 # v20.8: mỗi ví dev giữ html_keep bản đồ HTML mới nhất (+ bản khôi phục mới nhất); cũ hơn
                                 # chuyển vào output/_archive/ (html_archive false -> xoá). 0 = không dọn
                                 "html_keep": 3, "html_archive": True,
                                 # v20.8 (F1): khi --resume đưa lại tối đa N ví dở dang (hết giờ / chạm trần) vào hàng đợi
                                 "reopen_frontier_max": 2000})  # prev_keep_runs: ví cũ không thấy lại sau N lần chạy -> bỏ (0 = giữ mãi)
# v20: kho giao dịch dùng chung giữa các bước (data/run_cache.db)
# v20.3: nhóm ví dev (tracer/groups.py) – nối nhau <= max_link_hops bước VÀ chung > min_shared_frac số ví
DEFAULT_RULES.setdefault("groups", {"enabled": True, "max_link_hops": 1, "min_shared_frac": 0.3,
                                    "require_all_pairs": False})  # v20.4 (L3): mặc định bắc cầu
DEFAULT_RULES.setdefault("run_cache", {"enabled": True, "keep_hours": 72, "ttl_hours": 12})  # v11: quét holder (mặc định trong tracer/holders.py)


def load_rules(path: Path | None) -> dict:
    rules = {k: dict(v) for k, v in DEFAULT_RULES.items()}
    if path and path.exists():
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        for k, v in raw.items():
            if k in rules and isinstance(v, dict):
                rules[k].update(v)
        # file cũ (chưa có "_phien_ban") còn ngưỡng mặc định cũ 30 ngày -> dùng mặc định mới 90 (KHÔNG sửa file của bạn)
        if int(raw.get("_phien_ban", 1)) < RULES_VERSION:
            re_ = raw.get("reactivated") or {}
            if re_.get("idle_days", 30) == 30:
                rules["reactivated"]["idle_days"] = DEFAULT_RULES["reactivated"]["idle_days"]
                NOTICES.append("flag_rules.json bản cũ: luật 'hoạt động lại' dùng mặc định mới 90 ngày "
                               "(muốn giữ 30: thêm \"_phien_ban\": 2 vào file)")
            al = raw.get("alerts") or {}
            if (al.get("levels") or {}).get("reactivated") == "red":
                rules["alerts"] = json.loads(json.dumps(rules.get("alerts") or {}))
                rules["alerts"].setdefault("levels", {})["reactivated"] = "orange"
    return rules


# v20.8: chuyển đổi flag_rules.json bản cũ (chưa có "_phien_ban") MỘT LẦN – mặc định mới là 90 ngày
MIGRATE_IDLE_DAYS = 90


def migrate_rules_file(path: Path, log=print, now: str | None = None) -> dict:
    """Chuyển flag_rules.json cũ lên _phien_ban 2 (một lần, có sao lưu flag_rules.json.bak_v1_<giờ>).
    v20.8.1 (review M1): CHỈ ghi đúng các khoá sau, KHÔNG chép mục/khoá mặc định nào khác vào file (mặc định vẫn áp khi
    đọc file; chép vào sẽ làm thay đổi mặc định ở bản sau không còn tác dụng):
      - reactivated.idle_days = 90 (người dùng đã chọn; file cũ ghi 30);
      - reactivated.level_alone = mặc định ("orange") nếu file chưa có (cố định hành vi cờ như đang chạy);
      - map.prev_keep_runs = 0 nếu file chưa có (không bao giờ bỏ ví cũ);
      - "_phien_ban": 2.
    Mọi giá trị người dùng đã ghi giữ nguyên (vd. reactivated.level / alerts.levels.reactivated "red" – KHÔNG đổi cam).
    In diff + danh sách khoá mới đang dùng MẶC ĐỊNH (không ghi). Chạy lần 2 không đổi gì. Trả về {'changed','diff','backup','defaults'}."""
    res = {"changed": False, "diff": [], "backup": None, "defaults": []}
    if not path or not path.exists():
        return res
    try:
        text = path.read_text(encoding="utf-8-sig")
        raw = json.loads(text)
    except (OSError, ValueError) as e:
        log(f"[!] flag_rules.json không đọc được ({type(e).__name__}) – không chuyển đổi")
        return res
    if not isinstance(raw, dict) or int(raw.get("_phien_ban", 1) or 1) >= RULES_VERSION:
        return res
    defaults = []  # khoá chưa có trong file -> đang dùng mặc định (CHỈ báo, không ghi)
    for sec, dv in DEFAULT_RULES.items():
        if not isinstance(dv, dict):
            continue
        cur = raw.get(sec)
        if cur is None:
            defaults.append(sec)
        elif isinstance(cur, dict):
            defaults += [f"{sec}.{k}" for k in dv if k not in cur]
    diff = []
    re_ = raw.get("reactivated")
    if not isinstance(re_, dict):
        re_ = raw["reactivated"] = {}
    old_idle = re_.get("idle_days")
    if old_idle != MIGRATE_IDLE_DAYS:
        re_["idle_days"] = MIGRATE_IDLE_DAYS
        diff.append(f"~ reactivated.idle_days: {old_idle} -> {MIGRATE_IDLE_DAYS} (người dùng đã chọn 90 ngày)")
    if "level_alone" not in re_:
        re_["level_alone"] = DEFAULT_RULES["reactivated"]["level_alone"]
        diff.append(f"+ reactivated.level_alone = \"{re_['level_alone']}\" (giữ đúng hành vi cờ đang chạy)")
    m_ = raw.get("map")
    if not isinstance(m_, dict) or "prev_keep_runs" not in m_:
        if not isinstance(m_, dict):
            m_ = raw["map"] = {}
        m_["prev_keep_runs"] = 0
        diff.append("+ map.prev_keep_runs = 0 (giữ mãi ví cũ)")
    raw["_phien_ban"] = RULES_VERSION
    diff.append(f"+ _phien_ban = {RULES_VERSION}")
    defaults = [d for d in defaults if d not in ("reactivated.level_alone", "map.prev_keep_runs", "map")]
    stamp = now or __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = path.with_name(f"{path.name}.bak_v1_{stamp}")
    try:
        bak.write_bytes(path.read_bytes())  # v20.8.1: sao lưu nguyên byte (giữ BOM / CRLF của Windows)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        log(f"[!] Không ghi được flag_rules.json khi chuyển đổi: {e} – dùng file cũ như trước")
        return res
    res.update(changed=True, diff=diff, backup=bak, defaults=defaults)
    NOTICES[:] = [n for n in NOTICES if "bản cũ" not in n]  # đã chuyển đổi -> bỏ lưu ý 'file bản cũ' của lần đọc trước
    log(f"🔧 Đã chuyển flag_rules.json lên phiên bản {RULES_VERSION} (sao lưu: {bak.name}). Thay đổi trong file:")
    for x in diff:
        log("    " + x)
    lv = ((raw.get("alerts") or {}).get("levels") or {}).get("reactivated")
    if lv:
        log(f"    (giữ nguyên alerts.levels.reactivated = \"{lv}\" như trong file)")
    if defaults:
        log(f"    {len(defaults)} khoá/mục chưa có trong file đang dùng MẶC ĐỊNH của chương trình (không ghi vào file): "
            + ", ".join(defaults[:12]) + (f" (+{len(defaults) - 12})" if len(defaults) > 12 else ""))
    return res


def stray_rules_warning(out_dir: Path, active: Path) -> str:
    """v20.8: output/flag_rules.json tồn tại nhưng KHÔNG phải file đang dùng -> câu cảnh báo ('' nếu không)."""
    p = Path(out_dir) / "flag_rules.json"
    try:
        if p.exists() and p.resolve() != Path(active).resolve():
            return (f"Có {p} nhưng file luật ĐANG DÙNG là {active} – sửa luật ở file đang dùng (file trong output "
                    "không có tác dụng, có thể xoá).")
    except OSError:
        pass
    return ""


def rule_name(rules: dict, rule: str) -> str:
    try:
        return RULE_NAMES[rule].format(**rules.get(rule, {}))
    except Exception:
        return rule


# ---------------------------------------------------------------- ghim tay
def load_manual(path: Path) -> dict[str, dict]:
    """flags.csv – dòng bắt đầu bằng # là ghi chú. Mỗi ví lấy dòng CUỐI (ghi đè)."""
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    lines = [ln for ln in path.read_text(encoding="utf-8-sig").splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    for r in csv.DictReader(lines):
        a = (r.get("address") or "").strip()
        lv = (r.get("level") or "").strip().lower()
        if is_valid_address(a) and lv in (*LEVELS, "ignore"):
            out[a] = {"level": lv, "reason": (r.get("reason") or "").strip(), "date": (r.get("date") or "").strip()}
    return out


load_flags = load_manual  # tương thích cũ


# ---------------------------------------------------------------- luật
def _d(t):
    return datetime.fromtimestamp(t).strftime("%d/%m/%Y") if t else "?"


def _hit(addr, rules, rule, reason):
    h = {"address": addr, "level": rules[rule]["level"], "rule": rule, "reason": reason}
    if rules[rule].get("level_alone"):
        h["level_alone"] = rules[rule]["level_alone"]
    return h


def seed_rule_hits(g, seed: str, transfers_fn, sig_times_fn, rules: dict, now: float | None = None) -> list[dict]:
    """Các luật tính từ bản đồ 1 ví dev + bộ nhớ (lưu vào data.json để gộp lại sau)."""
    now = now or time.time()
    hits: list[dict] = []
    on = lambda r: rules.get(r, {}).get("enabled", True)  # noqa: E731
    trs = [t for t in transfers_fn(seed) if t.asset == "SOL"]
    if on("dev_out_gt_in"):
        tin = sum(t.amount for t in trs if t.dst == seed and t.src != seed)
        tout = sum(t.amount for t in trs if t.src == seed and t.dst != seed)
        ratio = rules["dev_out_gt_in"]["ratio"]
        if tout >= 1 and tout > ratio * max(tin, 1e-9):
            hits.append(_hit(seed, rules, "dev_out_gt_in", f"Ví dev ra {tout:,.1f} SOL / vào {tin:,.1f} SOL"))
    if on("recent_big_from_dev"):
        p = rules["recent_big_from_dev"]
        since = now - p["days"] * 86400
        per: dict[str, float] = {}
        for t in trs:
            if t.src == seed and t.dst != seed and (t.block_time or 0) >= since:
                per[t.dst] = per.get(t.dst, 0) + t.amount
        for a, v in per.items():
            if v >= p["min_sol"]:
                hits.append(_hit(a, rules, "recent_big_from_dev", f"Nhận {v:,.1f} SOL từ ví dev trong {p['days']} ngày qua"))
    if on("reactivated") and sig_times_fn:
        idle = rules["reactivated"]["idle_days"] * 86400
        for addr, n in g.nodes.items():
            if n.type in ("cex", "stop") or n.stop_reason == "hub" or seed not in n.seeds:
                continue
            ts = sig_times_fn(addr)
            best = None
            for x, y in zip(ts, ts[1:]):
                if y - x > idle and (best is None or y > best[1]):
                    best = (x, y)
            if best:
                hits.append(_hit(addr, rules, "reactivated",
                                 f"Hoạt động lại {_d(best[1])} sau {(best[1] - best[0]) / 86400:.0f} ngày im"))
    if on("split"):
        p = rules["split"]
        for addr, n in g.nodes.items():
            if n.type in ("cex", "stop") or n.stop_reason in ("hub", "service", "service_suspect"):
                continue  # ví sàn / dịch vụ / hub không tính luật chia tiền
            for c in n.splits or []:
                if seed in n.seeds and c["n"] >= p["min_wallets"]:
                    hits.append(_hit(addr, rules, "split", f"Chia {c['sol']:,.2f} SOL sang {c['n']} ví ({_d(c['start'])})"))
                    break
    if on("cex_deposit"):
        mh = rules["cex_deposit"]["max_hops"]
        for e in g.edges.values():
            src, dst = g.nodes[e.src], g.nodes[e.dst]
            # v20.1: chỉ ví sàn THẬT (ví 'NẠP SÀN (nghi)' là ví thường) – giống output.is_real_cex
            if (seed in e.seeds and is_real_cex_node(dst) and not is_real_cex_node(src)
                    and src.depth_by_seed.get(seed, 99) <= mh):
                hits.append(_hit(e.src, rules, "cex_deposit",
                                 f"Nạp {e.sol_eq(g.p.sol_price):,.2f} SOL vào {dst.exchange or dst.label} "
                                 f"(tầng {src.depth_by_seed.get(seed)}, {_d(e.last_time)})"))
    if on("hub"):
        for addr, n in g.nodes.items():
            if n.stop_reason == "hub" and seed in n.seeds:
                hits.append(_hit(addr, rules, "hub", f"HUB: {n.note}"))
    return hits


def global_rule_hits(results: list[dict], rules: dict) -> list[dict]:
    """Luật cần nhìn mọi ví dev: ví chung, bản đồ chưa quét hết."""
    hits = []
    if rules["shared"].get("enabled", True):
        cnt: dict[str, set] = {}
        types = {}
        excluded = set()  # ví sàn / dịch vụ (đã biết hoặc nghi) / hub: KHÔNG tính là ví chung
        for d in results:
            s = d["meta"]["seed_info"]["address"]
            for n in d["nodes"]:
                cnt.setdefault(n["id"], set()).add(s)
                types[n["id"]] = n["type"] if types.get(n["id"]) != "seed" else "seed"
                if n["type"] in ("cex", "stop") or n.get("stop_reason") in ("hub", "service", "service_suspect"):
                    excluded.add(n["id"])
        sh = rules["shared"]
        weak = _weak_links(results, sh) if sh.get("ignore_weak", True) else {}
        # v20.3: đếm số NHÓM ví dev (2 ví dev cùng mạng lưới – nối nhau ≤ 1 bước và chung > 30% ví – chỉ tính 1)
        from .groups import dev_groups
        gof = dev_groups(results, rules.get("groups"))["of"] if sh.get("count_groups", True) else {}
        for a, ss in cnt.items():
            if types[a] != "seed" and (a in excluded or types[a] != "wallet"):
                continue
            if types[a] != "seed" and weak.get(a):
                ss = effective_seeds(ss, weak[a])
            gs = {gof.get(s, s) for s in ss}
            if len(gs) >= rules["shared"]["min_devs"]:
                hits.append(_hit(a, rules, "shared", f"Xuất hiện dưới {len(ss)} ví dev"
                                 + (f" ({len(gs)} nhóm)" if len(gs) != len(ss) else "")))
    if rules["not_fully_scanned"].get("enabled", True):
        for d in results:
            i = d["meta"]["seed_info"]
            if not i.get("fully_scanned", True):
                hits.append(_hit(i["address"], rules, "not_fully_scanned", f"Chưa quét hết: {i.get('why_incomplete', '')}"))
    return hits


PASS_ROLES = ("distributor", "cex_deposit")


def _weak_links(results: list[dict], sh: dict) -> dict[str, set]:
    """{ví: {ví dev có kết nối YẾU}}: tầng > weak_beyond_hop VÀ đường đi qua ví trung chuyển."""
    hop = int(sh.get("weak_beyond_hop", 5))
    links = int(sh.get("via_min_links", 10))
    out: dict[str, set] = {}
    for d in results:
        s = d["meta"]["seed_info"]["address"]
        deg: dict[str, set] = {}
        for e in d.get("edges") or []:
            deg.setdefault(e["from"], set()).add(e["to"])
            deg.setdefault(e["to"], set()).add(e["from"])
        by = {n["id"]: n for n in d["nodes"]}

        def passthrough(x):
            n = by.get(x) or {}
            return (n.get("role") in PASS_ROLES or n.get("type") == "cex"
                    or n.get("stop_reason") in ("hub", "service", "service_suspect", "cex_deposit")
                    or len(deg.get(x, ())) >= links)
        for n in d["nodes"]:
            dep = (n.get("depth_by_seed") or {}).get(s, n.get("depth", 0))
            if dep > int(sh.get("count_max_hop") or 10**6):
                out.setdefault(n["id"], set()).add("__deep__" + s)  # quá sâu: không tính kết nối này
                continue
            if dep <= hop:
                continue
            path = next((p for p in n.get("paths") or [] if p and p[0] == s), None)
            if path and any(passthrough(x) for x in path[1:-1]):
                out.setdefault(n["id"], set()).add(s)
    return out


def effective_seeds(ss: set, weak: set) -> set:
    """Ví dev còn được tính: bỏ kết nối quá sâu (> count_max_hop); nếu MỌI kết nối còn lại đều yếu -> không còn ví dev nào."""
    ss = {s for s in ss if "__deep__" + s not in weak}
    if ss and ss <= weak:
        return set()
    return ss


def resolve(hits: list[dict], manual: dict[str, dict], rules: dict, today: str | None = None) -> dict[str, dict]:
    """Gộp luật + ghim tay -> cờ hiện tại {addr: {level, source, rules, rule_names, reason, date}}."""
    today = today or date.today().isoformat()
    by: dict[str, dict] = {}
    strong_other: dict[str, set] = {}
    for h in hits:  # mức "đứng một mình" lấy theo luật HIỆN TẠI (kể cả hit cũ lưu trong data.json)
        la = (rules.get(h.get("rule"), {}) or {}).get("level_alone")
        if la and h.get("level") == (rules.get(h["rule"]) or {}).get("level", h.get("level")):
            h["level_alone"] = la
        else:
            h.pop("level_alone", None) if not la else None
    for h in hits:
        if not h.get("level_alone"):
            strong_other.setdefault(h["address"], set()).add(h["level"])
    for h in hits:
        lv = h["level"]
        if h.get("level_alone") and lv not in strong_other.get(h["address"], set()):
            lv = h["level_alone"]  # luật "đi kèm" (hoạt động lại): đứng một mình -> hạ mức
        cur = by.setdefault(h["address"], {"level": lv, "rules": [], "reasons": []})
        if LEVEL_RANK[lv] > LEVEL_RANK[cur["level"]]:
            cur["level"] = lv
        if h["rule"] not in cur["rules"]:
            cur["rules"].append(h["rule"])
        if h["reason"] not in cur["reasons"]:
            cur["reasons"].append(h["reason"])
    out = {}
    for a, c in by.items():
        out[a] = {"level": c["level"], "source": "luật", "rules": c["rules"],
                  "rule_names": [rule_name(rules, r) for r in c["rules"]],
                  "reason": " · ".join(c["reasons"]), "date": today}
    for a, m in manual.items():
        if m["level"] == "ignore":
            out.pop(a, None)
            continue
        prev = out.get(a)
        out[a] = {"level": m["level"], "source": "ghim tay", "rules": prev["rules"] if prev else [],
                  "rule_names": prev["rule_names"] if prev else [], "reason": m["reason"] or "(ghim tay)",
                  "date": m["date"] or today}
    return out


def watch_reason_of_flag(x: dict) -> str:
    """v19: lý do theo dõi (cột ly_do_theo_doi) – ví cờ đỏ/cam được bước cảnh báo theo dõi."""
    lv = x.get("level")
    why = "ghim tay" if x.get("source") == "ghim tay" else ("luật: " + ", ".join(x.get("rule_names") or []))
    if lv in ("red", "orange"):
        return f"Cờ {'đỏ' if lv == 'red' else 'cam'} ({why}) – theo dõi cảnh báo 30 ngày"
    return f"Chỉ cờ vàng ({why}) – không theo dõi cảnh báo"


def write_current(path: Path, flags: dict[str, dict], labels: dict[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    order = sorted(flags.items(), key=lambda kv: (-LEVEL_RANK[kv[1]["level"]], kv[0]))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["address", "label", "level", "source", "rules", "reason", "date", "solscan", "ly_do_theo_doi"])
        for a, x in order:
            w.writerow([a, (labels or {}).get(a, ""), x["level"], x["source"], " | ".join(x["rule_names"]),
                        x["reason"], x["date"], f"https://solscan.io/account/{a}", watch_reason_of_flag(x)])
    return path


# ---------------------------------------------------------------- watch.txt
AUTO_BEGIN = "# ===== TỰ ĐỘNG: ví cờ ĐỎ hiện tại (tool ghi lại mỗi lần chạy – đừng sửa trong khối này) ====="
AUTO_END = "# ===== HẾT KHỐI TỰ ĐỘNG ====="


HOLDER_BEGIN = "# ===== TỰ ĐỘNG: ví đáng chú ý từ quét holder (lựa chọn 3) – mỗi dòng tự hết hạn, đừng sửa trong khối này ====="
HOLDER_END = "# ===== HẾT KHỐI QUÉT HOLDER ====="
_EXP = re.compile(r"hết hạn (\d{4}-\d{2}-\d{2})")


def _expired(line: str, now: float | None = None) -> bool:
    m = _EXP.search(line)
    if not m:
        return False
    today = datetime.fromtimestamp(now or time.time(), TZ).strftime("%Y-%m-%d")
    return m.group(1) < today


def watch_entries(path: Path, now: float | None = None) -> dict[str, str]:
    """{ví: ghi chú} từ watch.txt; bỏ dòng có 'hết hạn YYYY-MM-DD' đã qua."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            a, _, note = line.partition("#")
            a = a.strip()
            if is_valid_address(a) and not _expired(line, now):
                out.setdefault(a, note.strip())
    return out


def load_watch(path: Path, flags: dict | None = None, now: float | None = None) -> set[str]:
    """Ví theo dõi = dòng tay trong watch.txt + các khối tự động (bỏ dòng hết hạn) + ví cờ đỏ hiện có."""
    out = {a for a, f in (flags or {}).items() if f["level"] == "red"}
    out |= set(watch_entries(path, now))
    return out


def update_holder_watch(path: Path, entries: dict[str, str], days: float = 7, now: float | None = None) -> int:
    """Ghi khối 'quét holder' trong watch.txt: thêm/gia hạn ví mới (hết hạn sau `days` ngày), bỏ dòng đã hết hạn,
    giữ nguyên mọi dòng khác (dòng tay, khối cờ đỏ). Trả về số ví đang trong khối."""
    now = now or time.time()
    before, old, after, state = [], {}, [], 0
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() == HOLDER_BEGIN:
                state = 1
                continue
            if line.strip() == HOLDER_END and state == 1:
                state = 2
                continue
            if state == 1:
                a = line.split("#", 1)[0].strip()
                if is_valid_address(a) and not _expired(line, now):
                    old[a] = line
            else:
                (before if state == 0 else after).append(line)
    exp = datetime.fromtimestamp(now + float(days) * 86400, TZ).strftime("%Y-%m-%d")
    for a, note in entries.items():
        if is_valid_address(a):
            old[a] = f"{a}  # {note[:90]} · hết hạn {exp}"
    while before and not before[-1].strip():
        before.pop()
    body = before + ["", HOLDER_BEGIN] + [old[a] for a in sorted(old)] + [HOLDER_END] + after
    if not after:
        body.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, "\n".join(body), newline=None)  # v20: ghi an toàn (watch.txt) · v20.1: CRLF trên Windows như cũ
    return len(old)


def update_watch(path: Path, flags: dict[str, dict]) -> int:
    """Ghi lại khối tự động (cờ đỏ hiện tại); giữ nguyên mọi dòng người dùng tự thêm."""
    manual_lines = []
    if path.exists():
        inside = False
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() == AUTO_BEGIN:
                inside = True
                continue
            if line.strip() == AUTO_END:
                inside = False
                continue
            if not inside:
                manual_lines.append(line)
    while manual_lines and not manual_lines[-1].strip():
        manual_lines.pop()
    reds = sorted(a for a, f in flags.items() if f["level"] == "red")
    body = manual_lines + ["", AUTO_BEGIN] + [f"{a}  # {flags[a]['reason'][:80]}" for a in reds] + [AUTO_END, ""]
    atomic_write_text(path, "\n".join(body), newline=None)  # v20: ghi an toàn (watch.txt) · v20.1: CRLF trên Windows như cũ
    return len(reds)


# ---------------------------------------------------------------- áp cờ vào bản đồ
def apply_flags(payload: dict, flags: dict[str, dict]) -> dict:
    """Tô viền/tooltip theo cờ hiện tại (khôi phục viền gốc nếu ví không còn cờ)."""
    ids = set()
    for n in payload["nodes"]:
        base = n.get("base_vis")
        if base is None:
            base = n["base_vis"] = {"border": n["vis"]["color"]["border"], "bw": n["vis"].get("borderWidth", 1.5),
                                    "title": n["vis"].get("title", "")}
        fl = flags.get(n["id"])
        n["flag"] = fl
        n["vis"]["color"]["border"] = LEVEL_COLORS[fl["level"]] if fl else base["border"]
        n["vis"]["borderWidth"] = 6 if fl else base["bw"]
        title = base["title"]
        if fl:
            src = "ghim tay" if fl["source"] == "ghim tay" else "luật: " + ", ".join(fl["rule_names"])
            title += f"\n🚩 Cờ {LEVELS[fl['level']]} ({src}): {fl['reason']}"
        n["vis"]["title"] = title
        ids.add(n["id"])
    payload["flags"] = {a: f for a, f in flags.items() if a in ids}
    return payload
