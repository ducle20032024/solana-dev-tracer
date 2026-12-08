"""v20.9.1 (P1-5): ước tính credit Helius CỘNG DỒN theo tháng (giờ máy) – chỉ để THÔNG TIN.

- File trạng thái: data/credit_month.json (KHÔNG phải flag_rules.json; không có key). Mỗi tiến trình bước chạy
  (bản đồ / holder / cảnh báo / chạy lẻ) ghi credit ước tính của nó 1 lần theo run_id (ghi lại cùng run_id = thay, không
  cộng 2 lần). Sang tháng mới -> bắt đầu lại từ 0 (giữ tổng tháng trước để xem).
- In: "Credit tháng 2026-10 (ước tính, cần đối chiếu dashboard Helius): ≈X / 1,000,000 (Y%) …"; ≥ 80% -> thêm dòng [!].
- KHÔNG BAO GIỜ dừng lượt chạy, không đổi quỹ credit. Hạn mức / ngưỡng là mặc định trong mã (gói Free 1M)."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

MONTH_LIMIT = 1_000_000   # gói Helius Free
WARN_RATIO = 0.80


def default_path() -> Path:
    from tracer.config import DATA_DIR
    return DATA_DIR / "credit_month.json"


def _load(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def record(credit: float, run_id: str, label: str = "", now: datetime | None = None,
           path: Path | None = None) -> dict | None:
    """Ghi credit ước tính của 1 tiến trình vào tháng hiện tại. Lỗi -> None (không ảnh hưởng lượt chạy).
    Đang chạy pytest mà không chỉ định path -> không ghi file thật."""
    if path is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    p = path or default_path()
    now = now or datetime.now()
    mon = now.strftime("%Y-%m")
    try:
        d = _load(p)
        if d.get("month") != mon:
            prev = {"month": d.get("month"), "total": round(sum((d.get("runs") or {}).values()))} if d.get("month") else None
            d = {"month": mon, "since": now.strftime("%Y-%m-%d %H:%M"), "runs": {}, "labels": {}}
            if prev:
                d["prev"] = prev
        if credit and credit > 0 and run_id:
            d.setdefault("runs", {})[str(run_id)] = round(float(credit), 1)
            if label:
                d.setdefault("labels", {})[str(run_id)] = label
        from tracer.fileutil import atomic_write_text
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(p, json.dumps(d, ensure_ascii=False, indent=1))
        return d
    except Exception:  # noqa: BLE001
        return None


def summary(d: dict | None = None, path: Path | None = None) -> dict:
    d = d if d is not None else _load(path or default_path())
    runs = d.get("runs") or {}
    tot = float(sum(runs.values()))
    return {"month": d.get("month") or "", "since": d.get("since") or "", "total": tot, "n": len(runs),
            "limit": MONTH_LIMIT, "ratio": tot / MONTH_LIMIT if MONTH_LIMIT else 0.0, "prev": d.get("prev")}


def month_line(d: dict | None = None, path: Path | None = None) -> str:
    s = summary(d, path)
    if not s["month"]:
        return ""
    since = s["since"]
    start = f"{s['month']}-01"
    note = "" if since[:10] <= start else f" · chỉ tính từ {since[8:10]}/{since[5:7]} (lúc bắt đầu ghi)"
    line = (f"  Credit tháng {s['month']} (ước tính, cần đối chiếu dashboard Helius): ≈{s['total']:,.0f} / "
            f"{s['limit']:,.0f} ({s['ratio']:.0%}) · {s['n']} bước chạy{note}")
    if s["ratio"] >= WARN_RATIO:
        line += (f"\n  [!] Credit tháng ước tính ≥ {WARN_RATIO:.0%} hạn mức – cân nhắc giảm số lượt chạy "
                 "(chỉ cảnh báo, KHÔNG tự dừng)")
    return line
