"""v20: trang 'Hồ sơ dev' (output/ho_so_dev.html) – thói quen của từng ví dev, rút ra từ dữ liệu ĐÃ CÓ
(output/alerts.csv, output/alerts_theo_token.csv, bản đồ <ví dev>/data.json). Không gọi RPC.

Chỉ là thống kê on-chain để tham khảo – KHÔNG phải lời khuyên mua/bán."""
from __future__ import annotations

import csv
import html
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=7))
PAGE = "ho_so_dev.html"
BUY_SIGNALS = ("early_buy", "split_then_buy")
ABBR_RE = re.compile(r"\b(\w{4}…\w{4})\b")
MIN_REPEAT = 3


def _abbr(a: str) -> str:
    return f"{a[:4]}…{a[-4:]}" if a and len(a) > 12 else (a or "")


def _devs_of(origin: str) -> list[str]:
    return [re.sub(r"\s*\(.*?\)\s*$", "", x).strip() for x in (origin or "").split("|") if x.strip()]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _q(vals: list[float]) -> dict:
    v = sorted(vals)
    if not v:
        return {"n": 0}
    if len(v) == 1:
        return {"n": 1, "min": v[0], "p25": v[0], "med": v[0], "p75": v[0], "max": v[0]}
    q = statistics.quantiles(v, n=4, method="inclusive")
    return {"n": len(v), "min": v[0], "p25": q[0], "med": q[1], "p75": q[2], "max": v[-1]}


def load_alerts(out_dir: Path) -> list[dict]:
    from .alerts import csv_to_rows
    rows = csv_to_rows(Path(out_dir) / "alerts.csv")
    seen, out = set(), []
    for r in rows:
        k = (r.get("sig"), r.get("signal"), r.get("wallet"), r.get("mint"))
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def load_maps(out_dir: Path) -> dict[str, dict]:
    """{nhãn ví dev: {"address", "splits": [...]}} từ <thư mục ví dev>/data.json."""
    out: dict[str, dict] = {}
    for p in sorted(Path(out_dir).glob("*/data.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        si = (d.get("meta") or {}).get("seed_info") or {}
        lab = si.get("label") or p.parent.name
        splits = []
        for n in d.get("nodes") or []:
            for s in n.get("splits") or []:
                splits.append(dict(s, src=n.get("id") or ""))
        out[lab] = {"address": si.get("address", ""), "splits": splits}
    return out


def load_token_summary(out_dir: Path) -> list[dict]:
    p = Path(out_dir) / "alerts_theo_token.csv"
    if not p.exists():
        return []
    try:
        return list(csv.DictReader(p.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
    except Exception:  # noqa: BLE001
        return []


def _minutes_after(note: str):
    m = re.search(r"mua sau ([\d.,]+) phút", note or "")
    return _f(m.group(1).replace(",", ".")) if m else None


def build_profiles(alerts: list[dict], maps: dict[str, dict], tokens: list[dict], now: float | None = None) -> dict[str, dict]:
    now = now if now is not None else datetime.now(TZ).timestamp()
    by_dev: dict[str, list[dict]] = defaultdict(list)
    for r in alerts:
        for dv in _devs_of(r.get("origin", "")) or ["(không rõ ví dev)"]:
            by_dev[dv].append(r)
    for lab in maps:
        by_dev.setdefault(lab, [])
    prof: dict[str, dict] = {}
    for dev, rows in by_dev.items():
        p: dict = {"dev": dev, "address": (maps.get(dev) or {}).get("address", ""), "n_alerts": len(rows)}
        # 1) token tạo mới theo ngày / theo giờ (giờ VN)
        launch: dict[str, float] = {}
        for r in rows:
            if r.get("signal") == "token_create" and r.get("mint") and r.get("ts"):
                launch[r["mint"]] = min(launch.get(r["mint"], r["ts"]), r["ts"])
        days = Counter(datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d") for t in launch.values())
        hours = Counter(datetime.fromtimestamp(t, TZ).hour for t in launch.values())
        p["launch_days"] = sorted(days.items())
        p["launch_hours"] = [hours.get(h, 0) for h in range(24)]
        p["n_launch"] = len(launch)
        span = (max(launch.values()) - min(launch.values())) / 86400 if len(launch) > 1 else 0
        p["launch_per_day"] = round(len(launch) / max(1.0, span), 1) if launch else 0
        p["launch_last7"] = sum(1 for t in launch.values() if t >= now - 7 * 86400)
        # 2) chia tiền ra N ví (bản đồ)
        sp = (maps.get(dev) or {}).get("splits") or []
        p["split_n"] = sorted(Counter(int(s.get("n") or len(s.get("dsts") or [])) for s in sp).items())
        p["split_sol"] = _q([float(s.get("sol") or 0) for s in sp if s.get("sol")])
        p["split_each"] = _q([float(s["sol"]) / max(1, int(s.get("n") or 1)) for s in sp if s.get("sol")])
        p["split_secs"] = _q([float(s["end"]) - float(s["start"]) for s in sp if s.get("end") and s.get("start")])
        p["n_splits"] = len(sp)
        # 3) cỡ lệnh mua
        buys = [r for r in rows if r.get("signal") in BUY_SIGNALS and _f(r.get("sol")) is not None]
        eb = [r for r in buys if r["signal"] == "early_buy"]
        p["buy_sol"] = _q([_f(r["sol"]) for r in eb])
        p["group_sol"] = _q([_f(r["sol"]) for r in buys if r["signal"] == "split_then_buy"])
        # 4) thời điểm mua so với lúc tạo token
        mins = [m for m in (_minutes_after(r.get("note", "")) for r in eb) if m is not None]
        p["buy_minutes"] = _q(mins)
        p["buy_within_1m"] = round(100.0 * sum(1 for m in mins if m <= 1) / len(mins)) if mins else None
        # 5) chia tiền -> mua: bao lâu
        recv: dict[str, list[float]] = defaultdict(list)
        for s in sp:
            for w in s.get("dsts") or []:
                if s.get("end"):
                    recv[w].append(float(s["end"]))
        delays = []
        for r in eb:
            ts_ = r.get("ts")
            cand = [ts_ - t for t in recv.get(r.get("wallet"), []) if ts_ and 0 <= ts_ - t <= 86400]
            if cand:
                delays.append(min(cand) / 60.0)
        p["split_to_buy_min"] = _q(delays)
        p["split_to_buy_10m"] = round(100.0 * sum(1 for d in delays if d <= 10) / len(delays)) if delays else None
        # 6) số tiền mua lặp lại đúng y (làm tròn 4 số lẻ)
        amt: dict[float, dict] = {}
        for r in eb:
            a = round(_f(r["sol"]), 4)
            if a <= 0.01:
                continue
            e = amt.setdefault(a, {"n": 0, "wallets": set(), "mints": set()})
            e["n"] += 1
            e["wallets"].add(r.get("wallet"))
            e["mints"].add(r.get("mint"))
        p["repeat_buys"] = sorted(([a, e["n"], len(e["wallets"]), len(e["mints"])] for a, e in amt.items() if e["n"] >= MIN_REPEAT),
                                  key=lambda x: (-x[1], -x[0]))[:15]
        tot = Counter()
        tok_n = Counter()
        for t in tokens:
            if dev not in (t.get("vi_dev") or "") and dev not in (t.get("tom_tat") or ""):
                continue
            v = _f(t.get("tong_sol_mua"))
            if v and v > 0.01:
                tot[round(v, 4)] += 1
                tok_n[(round(v, 4), t.get("so_vi") or "")] += 1
        p["repeat_token_totals"] = [[a, n, ", ".join(sorted({k[1] for k in tok_n if k[0] == a and k[1]}))]
                                    for a, n in tot.most_common() if n >= MIN_REPEAT][:10]
        # 7) nhóm ví mua chung lặp lại (cùng 1 bộ ví ở nhiều token)
        grp = Counter()
        for r in rows:
            if r.get("signal") == "split_then_buy":
                b = frozenset(ABBR_RE.findall((r.get("note") or "").split("cùng mua:")[-1]))
                if len(b) >= 2:
                    grp[b] += 1
        p["repeat_groups"] = [[sorted(g), n] for g, n in grp.most_common(8) if n >= 2]
        sig = Counter(r.get("signal") for r in rows)
        p["signals"] = dict(sig)
        prof[dev] = p
    return prof


# ------------------------------------------------------------------ HTML
CSS = """body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#0f1420;color:#e6e9ef}
header{padding:14px 22px;background:#161d2e;border-bottom:1px solid #2a3350}a{color:#7cc4ff}
main{padding:16px 22px;max-width:1200px}h1{font-size:20px;margin:0}h2{margin:26px 0 8px;font-size:18px;color:#ffd479}
h3{font-size:15px;margin:16px 0 6px;color:#b9c3d8}.card{background:#161d2e;border:1px solid #2a3350;border-radius:8px;padding:12px 14px;margin:10px 0}
table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #2a3350;padding:4px 8px;text-align:left}
.bar{display:inline-block;height:10px;background:#4f9dff;border-radius:2px;vertical-align:middle}.muted{color:#8a94a8;font-size:12px}
.kpi{display:inline-block;margin:4px 14px 4px 0}.kpi b{font-size:18px;color:#fff}.warn{color:#ffb4a8}
nav a{margin-right:10px}code{background:#22293d;padding:1px 4px;border-radius:3px}"""


def _e(x) -> str:
    return html.escape(str(x))


def _num(x, d=4) -> str:
    if x is None:
        return "-"
    s = f"{x:,.{d}f}".rstrip("0").rstrip(".")
    return s or "0"


def _qtxt(q: dict, unit: str = "SOL", d: int = 4) -> str:
    if not q.get("n"):
        return "<span class=muted>chưa có dữ liệu</span>"
    return (f"thường {_num(q['med'], d)} {unit} (một nửa nằm trong {_num(q['p25'], d)}–{_num(q['p75'], d)}) · "
            f"nhỏ nhất {_num(q['min'], d)} · lớn nhất {_num(q['max'], d)} · {q['n']} lần")


def _bars(items, label_fn=str, width=260) -> str:
    if not items:
        return "<span class=muted>chưa có dữ liệu</span>"
    mx = max(v for _, v in items) or 1
    return "<table>" + "".join(f"<tr><td>{_e(label_fn(k))}</td><td><span class=bar style='width:{max(2, int(width * v / mx))}px'></span> {v}</td></tr>"
                               for k, v in items) + "</table>"


def render(prof: dict[str, dict], generated: str) -> str:
    order = sorted(prof.values(), key=lambda p: (-p["n_launch"], -p["n_alerts"]))
    nav = " ".join(f"<a href='#d{i}'>{_e(p['dev'])}</a>" for i, p in enumerate(order))
    parts = [f"<!doctype html><html lang=vi><head><meta charset=utf-8><title>Hồ sơ dev</title><style>{CSS}</style></head><body>",
             f"<header><h1>📇 Hồ sơ dev – thói quen của từng ví dev</h1><div class=muted>Tạo lúc {generated} (giờ VN) · "
             "từ alerts.csv, alerts_theo_token.csv và bản đồ đã lưu · <a href='index.html'>← Trang chủ</a></div>"
             f"<nav style='margin-top:6px'>{nav}</nav></header><main>",
             "<p class=warn>Chỉ là thống kê dữ liệu on-chain để tham khảo – KHÔNG phải lời khuyên mua/bán.</p>"]
    for i, p in enumerate(order):
        sig = p.get("signals") or {}
        parts.append(f"<h2 id='d{i}'>{_e(p['dev'])}" + (f" <span class=muted>{_e(p['address'])}</span>" if p.get("address") else "") + "</h2>")
        parts.append("<div class=card>"
                     f"<span class=kpi>Token đã tạo: <b>{p['n_launch']}</b></span>"
                     f"<span class=kpi>Trung bình/ngày: <b>{_num(p['launch_per_day'], 1)}</b></span>"
                     f"<span class=kpi>7 ngày qua: <b>{p['launch_last7']}</b></span>"
                     f"<span class=kpi>Cụm chia tiền (bản đồ): <b>{p['n_splits']}</b></span>"
                     f"<span class=kpi>Cảnh báo: <b>{p['n_alerts']}</b></span>"
                     f"<div class=muted>mua sớm {sig.get('early_buy', 0)} · chia tiền rồi cùng mua {sig.get('split_then_buy', 0)} · "
                     f"ví mới {sig.get('new_wallet', 0)} · gom tiền {sig.get('consolidation', 0)}</div></div>")
        parts.append("<div class=card><h3>Số token tạo mỗi ngày</h3>" + _bars(p["launch_days"][-21:])
                     + "<h3>Giờ hay tạo token (giờ VN)</h3>"
                     + _bars([(h, v) for h, v in enumerate(p["launch_hours"]) if v], lambda h: f"{h:02d}h") + "</div>")
        parts.append("<div class=card><h3>Kiểu chia tiền ra nhiều ví</h3>"
                     + _bars(p["split_n"], lambda n: f"chia ra {n} ví")
                     + f"<p>Tổng mỗi cụm: {_qtxt(p['split_sol'])}<br>Mỗi ví nhận: {_qtxt(p['split_each'])}<br>"
                     f"Thời gian chia xong 1 cụm: {_qtxt(p['split_secs'], 'giây', 0)}</p></div>")
        within = (f" · {p['buy_within_1m']}% mua trong 1 phút đầu" if p.get("buy_within_1m") is not None else "")
        s2b = (f" · {p['split_to_buy_10m']}% mua trong 10 phút sau khi nhận" if p.get("split_to_buy_10m") is not None else "")
        parts.append("<div class=card><h3>Cỡ lệnh mua & thời điểm</h3>"
                     f"<p>Mỗi lệnh mua sớm: {_qtxt(p['buy_sol'])}<br>Cả nhóm (chia tiền rồi cùng mua): {_qtxt(p['group_sol'])}<br>"
                     f"Mua sau khi tạo token: {_qtxt(p['buy_minutes'], 'phút', 1)}{within}<br>"
                     f"Từ lúc nhận tiền chia đến lúc mua: {_qtxt(p['split_to_buy_min'], 'phút', 1)}{s2b}</p></div>")
        rb = p["repeat_buys"]
        rt = p["repeat_token_totals"]
        parts.append("<div class=card><h3>Số tiền mua lặp lại đúng y (dấu hiệu bot / kịch bản cố định)</h3>"
                     + ("<table><tr><th>Số SOL mỗi lệnh</th><th>Số lần</th><th>Số ví</th><th>Số token</th></tr>"
                        + "".join(f"<tr><td><code>{_num(a)}</code></td><td>×{n}</td><td>{w}</td><td>{m}</td></tr>" for a, n, w, m in rb)
                        + "</table>" if rb else f"<span class=muted>không có số tiền nào lặp ≥ {MIN_REPEAT} lần</span>")
                     + "<h3>Tổng SOL mua theo token lặp lại (alerts_theo_token.csv)</h3>"
                     + ("<table><tr><th>Tổng SOL / token</th><th>Số token</th><th>Số ví mua</th></tr>"
                        + "".join(f"<tr><td><code>{_num(a)}</code></td><td>×{n}</td><td>{_e(w)}</td></tr>" for a, n, w in rt)
                        + "</table>" if rt else f"<span class=muted>không có tổng nào lặp ≥ {MIN_REPEAT} lần</span>") + "</div>")
        if p["repeat_groups"]:
            parts.append("<div class=card><h3>Nhóm ví mua chung lặp lại</h3><table><tr><th>Các ví</th><th>Số lần cùng mua</th></tr>"
                         + "".join(f"<tr><td>{_e(', '.join(g))}</td><td>×{n}</td></tr>" for g, n in p["repeat_groups"])
                         + "</table></div>")
    if not order:
        parts.append("<p>Chưa có dữ liệu – chạy lựa chọn 1 (bản đồ) và 2 (cảnh báo) trước.</p>")
    parts.append("<p class=muted>Cách đọc: 'thường' = giá trị giữa (trung vị); 'một nửa nằm trong' = khoảng 25%–75%. "
                 "Số tiền làm tròn 4 số lẻ. Chỉ tính các ví đã có trong bản đồ / cảnh báo – không phải toàn bộ hoạt động của dev.</p>")
    parts.append("</main></body></html>")
    return "\n".join(parts)


def write_profile(out_dir: Path, now: float | None = None) -> Path:
    out_dir = Path(out_dir)
    prof = build_profiles(load_alerts(out_dir), load_maps(out_dir), load_token_summary(out_dir), now=now)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / PAGE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(render(prof, datetime.now(TZ).strftime("%d/%m/%Y %H:%M")), encoding="utf-8")
    from .alerts import safe_replace
    return safe_replace(tmp, p)
