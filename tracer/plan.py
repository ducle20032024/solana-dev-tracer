"""v20: chia thời gian bản đồ theo mức hoạt động gần đây của từng ví dev.

Ví dev đã quét XONG (hàng đợi trống) chỉ cần phần nhỏ (min_share) để cập nhật giao dịch mới; ví dev còn dở được chia
phần còn lại theo số cảnh báo gần đây (activity_days ngày, đọc từ output/alerts.csv). Một ví dev không lấy quá
max_share tổng thời gian (trừ khi chỉ còn mình nó chưa xong). Thời gian dư vẫn được chia lại như cũ (lượt 2)."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=7))
DEFAULTS = {"priority_by_activity": True, "activity_days": 3, "min_share": 0.1, "max_share": 0.6, "prefetch": 0}


def _abbr(a: str) -> str:
    return f"{a[:4]}…{a[-4:]}"


def dev_activity(alerts_csv: Path, seeds: dict, days: float = 3, now: float | None = None,
                 groups: dict | None = None) -> dict[str, int]:
    """{ví dev: số cảnh báo trong `days` ngày gần nhất} – khớp cột vi_dev_goc theo nhãn hoặc địa chỉ rút gọn.
    v20.3: `groups` (tracer/groups.py) -> trả về {mã nhóm: số cảnh báo}, mỗi dòng cảnh báo đếm 1 lần / nhóm
    (cảnh báo ghi 'Dev Token EXAMPLE_C | Dev Token EXAMPLE_B' không còn tính 2 lần khi 2 ví dev cùng nhóm)."""
    gof = (groups or {}).get("of") or {}
    if groups is not None:
        out = {gof.get(s, s): 0 for s in seeds}
    else:
        out = {s: 0 for s in seeds}
    p = Path(alerts_csv)
    if not p.exists():
        return out
    now = now if now is not None else datetime.now(TZ).timestamp()
    cut = now - float(days or 0) * 86400
    keys = [(s, ((v or {}).get("label") or "").strip(), _abbr(s)) for s, v in seeds.items()]
    try:
        rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
    except Exception:  # noqa: BLE001
        return out
    for r in rows:
        try:
            ts = datetime.strptime((r.get("thoi_gian_utc7") or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
        except ValueError:
            continue
        if days and ts < cut:
            continue
        parts = [p_.strip() for p_ in (r.get("vi_dev_goc") or "").split("|") if p_.strip()]
        hit = set()
        for s, lab, ab in keys:
            # v20.1: khớp ĐÚNG từng ví dev trong cột (cách nhau ' | '): địa chỉ đầy đủ, '(abcd…wxyz)' hoặc nhãn trùng khớp –
            # không khớp chuỗi con (nhãn ngắn như 'Cat' không còn đếm nhầm cảnh báo của 'EXAMPLE_C')
            if any(s in p_ or f"({ab})" in p_ or (lab and (p_ == lab or p_.startswith(lab + " ("))) for p_ in parts):
                hit.add(gof.get(s, s) if groups is not None else s)
        for k in hit:
            out[k] += 1
    return out


def group_time_plan(targets: list[str], activity_by_group: dict[str, int], done: dict[str, bool], cfg: dict | None,
                    groups: dict | None) -> dict[str, float]:
    """v20.3: chia thời gian theo NHÓM ví dev (min/max_share áp cho nhóm), rồi chia đều phần của nhóm cho các ví dev
    còn dở trong nhóm (nhóm đã xong hết -> chia đều). Không có nhóm >= 2 ví -> y như time_plan."""
    gof = (groups or {}).get("of") or {}
    gids, mem = [], {}
    for s in targets:
        g = gof.get(s, s)
        if g not in mem:
            gids.append(g)
            mem[g] = []
        mem[g].append(s)
    gdone = {g: all(done.get(s) for s in ms) for g, ms in mem.items()}
    gplan = time_plan(gids, activity_by_group, gdone, cfg)
    out = {}
    for g, ms in mem.items():
        todo = [s for s in ms if not done.get(s)] or ms
        for s in ms:
            out[s] = gplan.get(g, 0) / len(todo) if s in todo else 0.0
        if any(s not in todo for s in ms):  # ví dev đã xong trong nhóm còn dở: phần nhỏ để cập nhật giao dịch mới
            mn = min(float(dict(DEFAULTS, **(cfg or {})).get("min_share") or 0) / 2, gplan.get(g, 0) / (2 * len(ms)))
            for s in ms:
                if s not in todo:
                    out[s] = mn
            take = mn * sum(1 for s in ms if s not in todo)
            for s in todo:
                out[s] -= take / len(todo)
    return out


def time_plan(targets: list[str], activity: dict[str, int], done: dict[str, bool], cfg: dict | None = None) -> dict[str, float]:
    """{ví dev: tỉ lệ thời gian (tổng = 1)}."""
    c = dict(DEFAULTS, **(cfg or {}))
    mn, mx = float(c.get("min_share") or 0), float(c.get("max_share") or 1)
    if not targets:
        return {}
    todo = [s for s in targets if not done.get(s)]
    if not todo:
        return {s: 1.0 / len(targets) for s in targets}
    n_done = sum(1 for s in targets if done.get(s))
    # v20.1: phần cố định của các ví dev đã xong tối đa 50% tổng (10+ ví xong không làm ví còn dở bị chia 0)
    per_done = min(mn, 0.5 / n_done) if n_done else mn
    fixed = {s: per_done for s in targets if done.get(s)}
    rest = max(0.0, 1.0 - sum(fixed.values()))
    w = {s: 1.0 + min(int(activity.get(s, 0) or 0), 200) / 20.0 for s in todo}
    share: dict[str, float] = {}
    free = dict(w)
    for _ in range(len(todo)):
        tot = sum(free.values()) or 1.0
        left = rest - sum(share.values())
        cand = {s: left * v / tot for s, v in free.items()}
        over = [s for s, v in cand.items() if v > mx]
        if not over or len(over) == len(free):
            share.update(cand)
            break
        for s in over:
            share[s] = mx
            free.pop(s)
    return {**fixed, **share}


def plan_text(plan: dict[str, float], seeds: dict, activity: dict[str, int], done: dict[str, bool], pool_s: float,
              groups: dict | None = None) -> str:
    """v20.3: ví dev cùng nhóm in chung 1 mục: 'Nhóm Dev Token EXAMPLE_B + Dev Token EXAMPLE_C 60% (~25 phút; vd. ~1000 cảnh báo
    gần đây – đếm 1 lần cho cả nhóm): EXAMPLE_B 30%, EXAMPLE_C 30%'."""
    gof = (groups or {}).get("of") or {}
    mem: dict[str, list] = {}
    for s in plan:
        mem.setdefault(gof.get(s, s), []).append(s)
    parts = []
    lab_ = lambda s: (seeds.get(s) or {}).get("label") or _abbr(s)  # noqa: E731
    for g, ms in sorted(mem.items(), key=lambda kv: -sum(plan[s] for s in kv[1])):
        v = sum(plan[s] for s in ms)
        act = activity.get(g, activity.get(ms[0], 0))
        st = ("đã quét xong, chỉ cập nhật" if all(done.get(s) for s in ms) else f"{act} cảnh báo gần đây")
        if len(ms) == 1:
            parts.append(f"{lab_(ms[0])} {v * 100:.0f}% (~{v * pool_s / 60:.0f} phút; {st})")
        else:
            parts.append(f"Nhóm {' + '.join(lab_(s) for s in ms)} {v * 100:.0f}% (~{v * pool_s / 60:.0f} phút; {st}"
                         " – đếm 1 lần cho cả nhóm): " + ", ".join(f"{lab_(s)} {plan[s] * 100:.0f}%" for s in ms))
    return "; ".join(parts)
