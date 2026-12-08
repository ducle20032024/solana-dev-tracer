"""v16: trang chủ output/index.html – gom bản đồ từng dev, bản đồ tổng hợp, quét holder vào 1 trang (mở bằng double-click, file://).

file:// không liệt kê được thư mục -> danh sách (manifest) được nhúng thẳng vào index.html mỗi lần tạo lại."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .fileutil import atomic_write_text
from .output import seed_dir_name

STAMP = re.compile(r"^(\d{8})_(\d{4,6})\.html$")


def _url(*parts: str) -> str:
    """Đường dẫn tương đối dạng URL (dấu /, mã hoá ký tự đặc biệt) – chạy được cả Windows file://."""
    return "/".join(quote(str(p).replace("\\", "/"), safe="/") for p in parts)


def _when(name: str) -> str:
    m = STAMP.match(name)
    if not m:
        return name
    d, t = m.group(1), m.group(2)
    return f"{d[6:8]}/{d[4:6]}/{d[:4]} {t[:2]}:{t[2:4]}" + (f":{t[4:6]}" if len(t) == 6 else "")


def _runs(folder: Path) -> list[dict]:
    files = sorted((p for p in folder.glob("*.html") if STAMP.match(p.name)), key=lambda p: p.name, reverse=True)
    return [{"file": p.name, "when": _when(p.name)} for p in files]


def build_manifest(out_dir: Path, wallets_path: Path | None = None) -> dict:
    out_dir = Path(out_dir)
    devs: dict[str, dict] = {}
    seeds = {}
    if wallets_path and Path(wallets_path).exists():
        try:
            seeds = json.loads(Path(wallets_path).read_text(encoding="utf-8-sig")) or {}
        except (ValueError, OSError):
            seeds = {}
    for addr, v in seeds.items():
        label = (v or {}).get("label") or addr[:4]
        dname = seed_dir_name(label, addr)
        devs[dname] = {"dir": dname, "label": label, "address": addr, "in_list": True}
    for d in sorted(p for p in out_dir.iterdir() if p.is_dir()) if out_dir.exists() else []:
        if d.name in ("holders", "screens", HUB_DIR) or not ((d / "data.json").exists() or _runs(d)):
            continue
        e = devs.setdefault(d.name, {"dir": d.name, "label": d.name, "address": "", "in_list": False})
        try:
            si = json.loads((d / "data.json").read_text(encoding="utf-8"))["meta"]["seed_info"]
            e["label"] = e.get("label") if e.get("in_list") else (si.get("label") or d.name)
            e["address"] = e["address"] or si.get("address", "")
            e["n_wallets"] = si.get("n_wallets")
        except Exception:  # noqa: BLE001
            pass
    for e in devs.values():
        folder = out_dir / e["dir"]
        e["runs"] = _runs(folder) if folder.exists() else []
        e["base"] = _url(e["dir"]) + "/"
    tokens = []
    hroot = out_dir / "holders"
    for d in sorted(p for p in hroot.iterdir() if p.is_dir()) if hroot.exists() else []:
        runs = _runs(d)
        if not runs:
            continue
        sym, mint = d.name, ""
        txts = sorted(d.glob("*_tom_tat.txt"))
        if txts:
            first = txts[-1].read_text(encoding="utf-8", errors="replace").splitlines()[:1]
            parts = first[0].split() if first else []
            if len(parts) >= 4 and parts[0] == "QUÉT":
                mint = parts[-1]
                sym = " ".join(parts[3:-1]) or d.name
        tokens.append({"dir": d.name, "symbol": sym, "mint": mint, "base": _url("holders", d.name) + "/", "runs": runs})
    return {"generated": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "devs": sorted(devs.values(), key=lambda e: (not e["runs"], e["label"].lower())),
            "tong_hop": "tong_hop.html" if (out_dir / "tong_hop.html").exists() else "",
            "alerts": "alerts.csv" if (out_dir / "alerts.csv").exists() else "",
            "tokens": tokens}


# ============================================================== v17: dữ liệu phụ (output/_hub/*.js)
HUB_DIR = "_hub"
HIST_SHOW = 10          # danh sách lịch sử: 10 lần mới nhất, còn lại dưới "xem thêm"
ALERT_DAYS = 30         # bảng cảnh báo: 30 ngày gần nhất ...
ALERT_MAX = 5000        # ... tối đa 5000 dòng
DIFF_CAP = 300          # mỗi danh sách trong bảng so sánh tối đa 300 dòng (ghi rõ tổng)
TZ7 = __import__("datetime").timezone(__import__("datetime").timedelta(hours=7))


def _js(path: Path, var: str, obj) -> None:
    """Ghi 1 file JS nhỏ: HUB.<var> = {...}; (nạp bằng <script src>, chạy được với file://)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    atomic_write_text(path, f"window.HUB=window.HUB||{{}};HUB.{var}={txt};\n")  # v20.1: ghi an toàn


def _short(a: str) -> str:
    return f"{a[:4]}…{a[-4:]}" if a and len(a) > 12 else (a or "")


def _read_csv(p: Path) -> list[dict]:
    import csv
    if not p.exists():
        return []
    try:
        return list(csv.DictReader(p.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
    except Exception:  # noqa: BLE001
        return []


def _ts(s: str) -> float:
    try:
        return datetime.strptime((s or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ7).timestamp()
    except ValueError:
        return 0.0


def _status(s: str) -> str:
    s = (s or "").lower()
    if not s or s.startswith("ok"):
        return "ok"
    if "đang chạy" in s:
        return "đang chạy"
    if "dừng" in s:
        return "dừng"
    if s.startswith("bỏ qua"):
        return "bỏ qua"
    return "lỗi"


def _credits(s: str):
    m = re.search(r"≈\s*(\d+)\s*credit", s or "")
    if m:
        return int(m.group(1))
    m = re.match(r"\s*(\d+)", s or "")
    return int(m.group(1)) if m else None


def _num(s) -> float:
    try:
        return float(str(s).replace("<", "").replace(",", ".").replace("%", "").strip() or 0)
    except ValueError:
        return 0.0


# ---------- 1. tổng quan
def _holder_top(txt: str) -> dict:
    """Đọc dòng 'TOP N HOLDER: ...' của _tom_tat.txt -> {held, net, verdict, kind}."""
    line = next((ln for ln in txt.splitlines() if ln.startswith("TOP ") and "HOLDER" in ln), "")
    held = re.search(r"giữ ([<\d.,]+)% cung", line)
    net = re.search(r"ròng ([+\-−]?[<\d.,]+)% cung", line)
    v = line.split("->", 1)[1].strip() if "->" in line else ""
    up = v.upper()
    kind = "gom" if "GOM" in up else "xả" if "XẢ" in up else "đứng yên"
    return {"held": _num(held.group(1)) if held else None,
            "net": _num(net.group(1).replace("−", "-")) if net else None, "verdict": v or "không có dữ liệu", "kind": kind}


def build_overview(out_dir: Path, manifest: dict, now: float | None = None) -> dict:
    now = now or time.time()
    rl = _read_csv(out_dir / "run_log.csv")
    names = {"1": "Lựa chọn 1 · bản đồ + cảnh báo", "2": "Lựa chọn 2 · cảnh báo", "3": "Lựa chọn 3 · quét holder"}
    runs = []
    for k, nm in names.items():
        r = next((x for x in reversed(rl) if (x.get("lua_chon") or "").strip() == k), None)
        if r is None:
            runs.append({"opt": k, "name": nm, "none": True})
            continue
        dur = r.get("thoi_luong_phut") or ""
        runs.append({"opt": k, "name": nm, "time": r.get("thoi_gian_utc7", ""), "status": _status(r.get("trang_thai", "")),
                     "status_raw": r.get("trang_thai", "") or "ok", "dur": _num(dur) if dur else None,
                     "credits": _credits(r.get("so_request", "")), "req": r.get("so_request", ""),
                     "note": (r.get("ghi_chu") or "")[:160], "new_alerts": r.get("so_canh_bao_moi", "")})
    al = _read_csv(out_dir / "alerts.csv")
    recent = [r for r in al if now - _ts(r.get("thoi_gian_utc7", "")) <= 86400]
    by_level, by_dev = {}, {}
    for r in recent:
        by_level[r.get("muc") or "?"] = by_level.get(r.get("muc") or "?", 0) + 1
        d = re.sub(r"\s*\(.*\)$", "", r.get("vi_dev_goc") or "?")
        by_dev.setdefault(d, {}).setdefault(r.get("muc") or "?", 0)
        by_dev[d][r.get("muc") or "?"] += 1
    last = max((r.get("thoi_gian_utc7", "") for r in al), default="")
    toks = []
    for t in manifest["tokens"]:
        d = out_dir / "holders" / t["dir"]
        cur, prev = None, None
        for k, r in enumerate(t["runs"][:2]):
            p = d / r["file"].replace(".html", "_tom_tat.txt")
            info = _holder_top(p.read_text(encoding="utf-8", errors="replace")) if p.exists() else None
            if k == 0:
                cur = info
            else:
                prev = info
        if cur is None:
            continue
        toks.append({"symbol": t["symbol"], "mint": t["mint"], "dir": t["dir"], "when": t["runs"][0]["when"],
                     "file": t["runs"][0]["file"], "n_scans": len(t["runs"]), **cur,
                     "prev_held": prev["held"] if prev else None, "prev_verdict": prev["verdict"] if prev else None,
                     "prev_when": t["runs"][1]["when"] if prev else None})
    try:
        from .alerts import serial_launchers
        thr, win = _serial_cfg()
        serial = serial_launchers(al, thr, win)
    except Exception:  # noqa: BLE001
        serial, thr, win = [], 5, 24
    return {"serial": serial, "serial_min": thr, "serial_win": win, "runs": runs, "alerts24": {"n": len(recent), "by_level": by_level, "by_dev": by_dev, "last": last,
                                       "total": len(al)}, "tokens": toks}


def _dust_cfg() -> float:
    try:
        from .alerts import alert_rules
        from .config import ROOT
        from .flags import load_rules
        return float(alert_rules(load_rules(ROOT / "flag_rules.json")).get("dust_sol", 0.05) or 0)
    except Exception:  # noqa: BLE001
        return 0.05


def _serial_cfg() -> tuple[int, float]:
    try:
        from .alerts import alert_rules
        from .config import ROOT
        from .flags import load_rules
        ar = alert_rules(load_rules(ROOT / "flag_rules.json"))
        return int(ar.get("serial_launch_min_tokens", 5)), float(ar.get("serial_launch_window_h", 24))
    except Exception:  # noqa: BLE001
        return 5, 24.0


# ---------- 2. bảng cảnh báo
def build_alerts(out_dir: Path, now: float | None = None) -> dict:
    now = now or time.time()
    al = _read_csv(out_dir / "alerts.csv")
    from .alerts import is_dust_row
    dust = _dust_cfg()
    rows = []
    for r in al:
        t = _ts(r.get("thoi_gian_utc7", ""))
        if t and now - t > ALERT_DAYS * 86400:
            continue
        sol = r.get("sol", "")
        rows.append([r.get("thoi_gian_utc7", ""), r.get("muc", ""), r.get("tin_hieu", ""), r.get("vi", ""), r.get("token_mint", ""),
                     _num(sol) if sol else None, re.sub(r"\s*\(.*\)$", "", r.get("vi_dev_goc", "")),
                     1 if (r.get("manh") or "").strip() else 0, (r.get("ghi_chu") or "")[:200], r.get("chu_ky", ""),
                     1 if is_dust_row(r.get("muc", ""), r.get("vi_dev_goc", ""), sol, dust) else 0])
    rows.sort(key=lambda x: x[0], reverse=True)
    total = len(rows)
    from .alerts import token_groups
    recent_raw = [r for r in al if not _ts(r.get("thoi_gian_utc7", "")) or now - _ts(r.get("thoi_gian_utc7", "")) <= ALERT_DAYS * 86400]
    groups = token_groups(recent_raw, dust)
    watch = [[r.get("vi", ""), r.get("nhan", ""), r.get("ly_do_theo_doi", ""), r.get("cach_kiem_tra", "")]
             for r in _read_csv(out_dir / "watch_list.csv")]
    return {"groups": groups[:2000], "n_unlinked": sum(1 for r in rows if not r[6]), "watch": watch[:5000],
            "n_dust": sum(1 for r in rows if r[10]), "dust_sol": dust, "n_dust_groups": sum(1 for g in groups if g.get("nhieu_nho")),
            "cols": ["time", "level", "signal", "wallet", "mint", "sol", "dev", "strong", "note", "sig", "dust"],
            "rows": rows[:ALERT_MAX], "total": total, "all": len(al), "capped": total > ALERT_MAX, "days": ALERT_DAYS}


# ---------- 3. so sánh 2 lần chạy (tính sẵn trong Python)
def _payload_from_html(p: Path):
    s = p.read_text(encoding="utf-8", errors="replace")
    k = s.find("const DATA = ")
    if k < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(s[k + len("const DATA = "):])[0]
    except ValueError:
        return None


def _dev_snap(payload: dict) -> dict:
    out = {}
    for n in payload.get("nodes") or []:
        f = n.get("flag") or {}
        out[n["id"]] = [n.get("depth", 0), f.get("level", "") if isinstance(f, dict) else "", n.get("label") or "", n.get("type") or ""]
    return out


def _cached_snap(out_dir: Path, kind: str, folder: str, file: str, build) -> dict | None:
    """Ảnh chụp gọn của 1 lần chạy, nhớ trong output/_hub/snap (đọc file HTML/CSV lớn chỉ 1 lần)."""
    src = out_dir / ("holders/" + folder if kind == "tok" else folder) / file
    cp = out_dir / HUB_DIR / "snap" / kind / folder / (Path(file).stem + ".json")
    try:
        st = src.stat()
        if cp.exists():
            c = json.loads(cp.read_text(encoding="utf-8"))
            if c.get("size") == st.st_size and c.get("mtime") == int(st.st_mtime):
                return c["snap"]
        snap = build(src)
        if snap is None:
            return None
        cp.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(cp, json.dumps({"size": st.st_size, "mtime": int(st.st_mtime), "snap": snap}, ensure_ascii=False))
        return snap
    except Exception:  # noqa: BLE001
        return None


def _snap_dev_file(p: Path):
    pl = _payload_from_html(p)
    return _dev_snap(pl) if pl else None


def _snap_tok_file(p: Path):
    rows = _read_csv(p.with_suffix(".csv"))
    if not rows:
        return None
    return {r["vi"]: [int(_num(r.get("hang"))), round(_num(r.get("pct_tong_cung")), 4), r.get("trang_thai", ""), r.get("nhan", ""),
                      1 if r.get("loai_tru") else 0] for r in rows if r.get("vi")}


def _cap(lst):
    return {"n": len(lst), "rows": lst[:DIFF_CAP]}


def diff_dev(a: dict, b: dict) -> dict:
    new = [[k, v[2], v[0], v[1]] for k, v in b.items() if k not in a]
    gone = [[k, v[2], v[0], v[1]] for k, v in a.items() if k not in b]
    flg = [[k, b[k][2] or a[k][2], a[k][1], b[k][1]] for k in b if k in a and a[k][1] != b[k][1]]
    rank = {"red": 0, "orange": 1, "yellow": 2, "": 3}
    new.sort(key=lambda r: (rank.get(r[3], 3), r[2]))
    gone.sort(key=lambda r: (rank.get(r[3], 3), r[2]))
    flg.sort(key=lambda r: (min(rank.get(r[2], 3), rank.get(r[3], 3))))
    return {"na": len(a), "nb": len(b), "new": _cap(new), "gone": _cap(gone), "flags": _cap(flg)}


def diff_tok(a: dict, b: dict) -> dict:
    keep = lambda d: {k: v for k, v in d.items() if not v[4]}  # noqa: E731 – bỏ pool/sàn/đốt
    a, b = keep(a), keep(b)
    new = sorted([[k, v[3], v[0], v[1]] for k, v in b.items() if k not in a], key=lambda r: -r[3])
    out = sorted([[k, v[3], v[0], v[1]] for k, v in a.items() if k not in b], key=lambda r: -r[3])
    both = [(k, a[k], b[k]) for k in b if k in a]
    ch = sorted([[k, vb[3], va[0], vb[0], va[1], vb[1], round(vb[1] - va[1], 4)] for k, va, vb in both if abs(vb[1] - va[1]) >= 1e-4],
                key=lambda r: -abs(r[6]))
    up = [r for r in ch if r[6] > 0]
    down = [r for r in ch if r[6] < 0]
    vch = [[k, vb[3], vb[0], va[2], vb[2]] for k, va, vb in both if va[2] != vb[2] and (va[2] or vb[2])]
    return {"na": len(a), "nb": len(b), "held_a": round(sum(v[1] for v in a.values()), 4), "held_b": round(sum(v[1] for v in b.values()), 4),
            "up": _cap(up), "down": _cap(down), "new": _cap(new), "out": _cap(out), "verdict": _cap(vch)}


def _pairs(runs: list[dict]) -> list[tuple[int, int]]:
    """Cặp (mới, cũ) tính sẵn: mọi cặp trong 10 lần mới nhất + mỗi lần với lần liền trước (cho phần 'xem thêm')."""
    n = len(runs)
    ps = {(i, j) for i in range(min(n, HIST_SHOW)) for j in range(i + 1, min(n, HIST_SHOW))}
    ps |= {(i, i + 1) for i in range(n - 1)}
    return sorted(ps)


def build_diffs(out_dir: Path, manifest: dict) -> dict:
    """Ghi output/_hub/diff_<i>.js cho từng dev / token (nạp khi cần). Trả về {khoá: tên file}."""
    files = {}
    for kind, items in (("dev", manifest["devs"]), ("tok", manifest["tokens"])):
        for idx, it in enumerate(items):
            runs = it["runs"]
            if len(runs) < 2:
                continue
            snaps = [_cached_snap(out_dir, kind, it["dir"], r["file"], _snap_dev_file if kind == "dev" else _snap_tok_file) for r in runs]
            key = f"{kind}{idx}"
            pdir = out_dir / HUB_DIR / "diff" / key
            pairs = []
            for i, j in _pairs(runs):
                if snaps[i] is None or snaps[j] is None:
                    continue
                a, b = Path(runs[j]["file"]).stem, Path(runs[i]["file"]).stem
                # mỗi cặp 1 file nhỏ -> chỉ nạp đúng cặp đang xem
                _js(pdir / f"{a}_{b}.js", f"d_{key}_{a}_{b}", (diff_dev if kind == "dev" else diff_tok)(snaps[j], snaps[i]))
                pairs.append(f"{a}_{b}")
            if pdir.exists():
                for old in pdir.glob("*.js"):
                    if old.stem not in pairs:
                        old.unlink()
            fn = f"diff_{key}.js"
            _js(out_dir / HUB_DIR / fn, f"diff_{key}", {"pairs": pairs, "missing": [r["file"] for r, s in zip(runs, snaps) if s is None]})
            files[key] = fn
    return files


# ---------- 4. ô tìm ví (chia mảnh theo ký tự đầu – mỗi lần chỉ nạp 1 mảnh nhỏ)
def shard_of(addr: str) -> str:
    """Tên mảnh theo mã ký tự đầu (hex) – 'A' và 'a' ra 2 file khác nhau, an toàn trên Windows (không phân biệt hoa thường)."""
    return f"{ord(addr[0]):02x}" if addr else "00"


def build_search(out_dir: Path, manifest: dict) -> dict:
    idx: dict[str, dict] = {}

    def e(a):
        return idx.setdefault(a, {})
    for di, d in enumerate(manifest["devs"]):
        p = out_dir / d["dir"] / "data.json"
        if not p.exists():
            continue
        try:
            pl = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for n in pl.get("nodes") or []:
            f = n.get("flag") or {}
            paths = n.get("paths") or []
            path = min(paths, key=len) if paths else []
            x = e(n["id"])
            if n.get("label"):
                x["l"] = n["label"]
            if n.get("exchange"):
                x["x"] = n["exchange"]
            x.setdefault("m", []).append([di, n.get("depth", 0), " › ".join(_short(q) for q in path[:12]) + (" …" if len(path) > 12 else ""),
                                         n.get("type") or "", (f.get("level") or "") if isinstance(f, dict) else "",
                                         ((f.get("reason") or "")[:140]) if isinstance(f, dict) else "", n.get("chain_label") or ""])
    for r in _read_csv(out_dir / "alerts.csv"):
        a = r.get("vi") or ""
        if a:
            x = e(a)
            if len(x.setdefault("a", [])) < 30:
                x["a"].append([r.get("thoi_gian_utc7", ""), r.get("muc", ""), r.get("tin_hieu", ""), r.get("token_mint", ""), r.get("sol", "")])
    for r in _read_csv(out_dir / "watch_list.csv"):  # v19: lý do theo dõi
        if r.get("vi"):
            e(r["vi"])["t"] = [r.get("ly_do_theo_doi", ""), r.get("cach_kiem_tra", "")]
    for ti, t in enumerate(manifest["tokens"]):
        csvp = out_dir / "holders" / t["dir"] / t["runs"][0]["file"].replace(".html", ".csv")
        for r in _read_csv(csvp):
            if r.get("vi"):
                x = e(r["vi"])
                x.setdefault("h", []).append([ti, int(_num(r.get("hang"))), round(_num(r.get("pct_tong_cung")), 4), r.get("trang_thai", ""),
                                             r.get("lien_ket", "")])
                if r.get("nhan") and "l" not in x:
                    x["l"] = r["nhan"]
    shards: dict[str, dict] = {}
    for a, x in idx.items():
        shards.setdefault(shard_of(a), {})[a] = x
    sd = out_dir / HUB_DIR / "search"
    if sd.exists():
        for old in sd.glob("s_*.js"):
            if old.stem[2:] not in shards:
                old.unlink()
    for k, v in shards.items():
        _js(sd / f"s_{k}.js", f"s_{k}", v)
    return {"n": len(idx), "shards": sorted(shards)}


def write_index(out_dir: Path, wallets_path: Path | None = None, now: float | None = None) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    m = build_manifest(out_dir, wallets_path)
    hub = out_dir / HUB_DIR
    extra = {}
    for name, fn in (("overview", lambda: build_overview(out_dir, m, now)), ("alerts", lambda: build_alerts(out_dir, now)),
                     ("diffs", lambda: build_diffs(out_dir, m)), ("search", lambda: build_search(out_dir, m))):
        try:  # 1 phần lỗi không làm hỏng cả trang
            val = fn()
            if name in ("overview", "alerts"):
                _js(hub / f"{name}.js", name, val)
            extra[name] = val if name in ("diffs", "search") else True
        except Exception as ex:  # noqa: BLE001
            extra[name] = {"error": f"{type(ex).__name__}: {ex}"[:200]}
    m["hub"] = {"diffs": extra.get("diffs") if isinstance(extra.get("diffs"), dict) else {},
                "search": extra.get("search") if isinstance(extra.get("search"), dict) else {},
                "errors": {k: v["error"] for k, v in extra.items() if isinstance(v, dict) and "error" in v},
                "v": int(time.time()), "hist": HIST_SHOW}
    from .compare import write_compare
    from .profile import write_profile
    for name, fn in (("ho_so_dev", lambda: write_profile(out_dir)), ("so_sanh", lambda: write_compare(out_dir, None))):
        try:  # v20: 2 trang mới, tạo lại cùng trang chủ (không gọi RPC)
            fn()
        except Exception as ex:  # noqa: BLE001
            m["hub"]["errors"][name] = f"{type(ex).__name__}: {ex}"[:200]
    p = out_dir / "index.html"
    atomic_write_text(p, PAGE.replace("__DATA__", json.dumps(m, ensure_ascii=False).replace("</", "<\\/")))  # v20.1: ghi an toàn
    return p


PAGE = r"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Dev-tracer – Trang chủ</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#0e1117;--side:#161b22;--card:#161b22;--line:#30363d;--text:#e6edf3;--mut:#8b949e;--acc:#2f81f7;--red:#f85149;--org:#f0883e;--yel:#d29922;--grn:#3fb950}
*{box-sizing:border-box}html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:14px "Segoe UI",Roboto,Arial,sans-serif}
a{color:#58a6ff;text-decoration:none}a:hover{text-decoration:underline}
#app{display:flex;height:100%}
aside{width:300px;min-width:300px;background:var(--side);border-right:1px solid var(--line);overflow:auto;padding:14px 12px}
aside h1{font-size:17px;margin:0 0 2px}.mut{color:var(--mut);font-size:12px}
#q{width:100%;margin:10px 0 2px;background:#0d1117;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:8px}
.nav{display:block;width:100%;text-align:left;background:none;border:0;color:var(--text);padding:8px 10px;border-radius:6px;cursor:pointer;font-size:14px;margin-top:4px}
.nav:hover,.nav.on{background:#22304a}
.sec{margin-top:8px;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.sec>button{width:100%;text-align:left;background:#1c2330;color:var(--text);border:0;padding:9px 12px;font-size:14px;font-weight:600;cursor:pointer}
.sec>button:hover,.sec.on>button{background:#22304a}.sec>button .ar{float:right;color:var(--mut)}
.body{padding:8px 12px;display:none}.sec.open .body{display:block}
label.dev{display:flex;gap:8px;align-items:flex-start;padding:5px 2px;cursor:pointer;border-radius:5px}label.dev:hover{background:#1c2330}
label.dev.off{opacity:.45;cursor:default}label.dev small{display:block;color:var(--mut)}
select,input[type=date],input[type=text]{background:#0d1117;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:6px}
aside select{width:100%;margin:4px 0 8px}
main{flex:1;display:flex;flex-direction:column;min-width:0}
#bar{display:flex;gap:6px;align-items:center;padding:8px 10px;border-bottom:1px solid var(--line);flex-wrap:wrap;min-height:46px}
.tab{background:#1c2330;border:1px solid var(--line);color:var(--text);border-radius:6px;padding:6px 10px;cursor:pointer}
.tab.on{background:var(--acc);border-color:var(--acc)}#bar .sp{flex:1}
#view{flex:1;position:relative;overflow:auto}#view iframe{position:absolute;inset:0;width:100%;height:100%;border:0;background:#fff}
.pad{padding:16px 20px}.empty{padding:40px;color:var(--mut);line-height:1.7}.empty b{color:var(--text)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card h3{margin:0 0 6px;font-size:14px}.big{font-size:22px;font-weight:700}
h2{font-size:16px;margin:18px 0 10px}
.pill{display:inline-block;border-radius:10px;padding:1px 8px;font-size:12px;margin:1px 2px 1px 0;background:#30363d}
.ok{background:#1f6f3a}.dừng{background:#9a6700}.lỗi{background:#a40e26}.bỏ{background:#484f58}.đang{background:#1f4e8c}
.Đỏ,.red{background:#a40e26}.Cam,.orange{background:#9b4a12}.Vàng,.yellow{background:#7d5e00}
.gom{color:var(--grn)}.xả{color:var(--red)}.yên{color:var(--mut)}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top}
th{position:sticky;top:0;background:#1c2330;cursor:pointer;user-select:none;white-space:nowrap}th.s1:after{content:" ▲"}th.s2:after{content:" ▼"}
td.n{text-align:right;white-space:nowrap}code{font-size:12px;color:#c9d1d9}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}
.cmp{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
details{margin:8px 0}summary{cursor:pointer;font-weight:600}
</style></head><body><div id="app">
<aside><h1>🧭 Dev-tracer</h1><div class="mut" id="gen"></div>
<input id="q" placeholder="🔍 Dán địa chỉ ví để tìm…" autocomplete="off">
<button class="nav" id="n0" onclick="go('s0')">📊 Tổng quan</button>
<div class="sec" id="s1"><button onclick="toggle('s1');go('s1')">🗺️ Bản đồ ví từng dev <span class="ar">▾</span></button><div class="body" id="devlist"></div></div>
<button class="nav" id="n2" onclick="go('s2')">🌐 Bản đồ tổng hợp</button>
<div class="sec" id="s3"><button onclick="toggle('s3');go('s3')">🔎 Quét holder <span class="ar">▾</span></button><div class="body">
<div class="mut">Token đã quét</div><select id="tok" onchange="fillTimes();go('s3')"></select>
<div class="mut">Lần quét</div><select id="tim" onchange="moreSel(this,fillTimes)||go('s3')"></select></div></div>
<button class="nav" id="n4" onclick="go('s4')">🔔 Cảnh báo</button>
<button class="nav" id="n5" onclick="go('s5')">⚖️ So sánh 2 lần chạy</button>
<button class="nav" id="n6" onclick="location.href='ho_so_dev.html'">📇 Hồ sơ dev</button>
<button class="nav" id="n7" onclick="location.href='so_sanh_nhieu_dong.html'">🔀 So sánh nhiều đồng</button>
<p class="mut" style="margin-top:16px">Trang tự cập nhật sau lựa chọn 1, 2, 3 và mục "Mở trang chủ" (4) trong run.bat. Chỉ là dữ liệu on-chain để tham khảo.</p>
</aside>
<main><div id="bar"></div><div id="view"></div></main></div>
<script>
const M = __DATA__;
window.HUB = window.HUB || {};
const $ = id => document.getElementById(id);
const S = {mode:'', ticked:[], active:'', run:{}, more:{}};
const HIST = (M.hub && M.hub.hist) || 10, VER = (M.hub && M.hub.v) || 0;
$('gen').textContent = 'Cập nhật ' + M.generated;
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function sh(a){a=String(a||'');return a.length>12?a.slice(0,4)+'…'+a.slice(-4):a;}
function fmt(x,d){return x==null||x===''?'':Number(x).toLocaleString('vi-VN',{maximumFractionDigits:d==null?2:d});}
function SOLSCAN(a,kind){return 'https://solscan.io/'+(kind||'account')+'/'+a;}
function wl(a){return a?'<a href="#" onclick="findWallet(\''+esc(a)+'\');return false" title="'+esc(a)+'"><code>'+esc(sh(a))+'</code></a> <a target="_blank" href="'+SOLSCAN(a)+'">↗</a>':'';}
function tl(m){return m?'<code title="'+esc(m)+'">'+esc(sh(m))+'</code> <a target="_blank" href="'+SOLSCAN(m,'token')+'">Solscan</a> · <a target="_blank" href="https://gmgn.ai/sol/token/'+esc(m)+'">GMGN</a>':'';}
// nạp file JS phụ khi cần (file:// không dùng được fetch, nhưng <script src> thì được)
const LOADED = {};
function load(src, cb){ if(LOADED[src]==='ok'){cb(true);return;} if(Array.isArray(LOADED[src])){LOADED[src].push(cb);return;}
  LOADED[src]=[cb]; const s=document.createElement('script'); s.src='_hub/'+src+'?v='+VER;
  s.onload=()=>{const l=LOADED[src];LOADED[src]='ok';l.forEach(f=>f(true));};
  s.onerror=()=>{const l=LOADED[src];delete LOADED[src];l.forEach(f=>f(false));}; document.head.appendChild(s);}
function loading(){$('view').innerHTML='<div class="empty">Đang nạp dữ liệu…</div>';}
function missing(what){$('view').innerHTML='<div class="empty">Chưa có dữ liệu <b>'+esc(what)+'</b> – chạy mục 4 "Mở trang chủ" trong run.bat để tạo lại.</div>';}
function toggle(id){const e=$(id);e.classList.toggle('open');}
function frame(src){$('view').innerHTML = src ? '<iframe src="'+esc(src)+'"></iframe>' : '';}
function empty(html){$('view').innerHTML='<div class="empty">'+html+'</div>';}
function setNav(id){for(const k of ['n0','s1','n2','s3','n4','n5'])$(k).classList.toggle('on',k.slice(1)===id.slice(1));}
function go(id){S.mode=id;setNav(id);({s0:showOverview,s1:showDevs,s2:showMerged,s3:showHolder,s4:showAlerts,s5:showCompare,sq:showSearch}[id])();}
// danh sách lịch sử: 10 mới nhất + "xem thêm"
function runOpts(runs,key,sel){const all=S.more[key];const list=all?runs:runs.slice(0,HIST);
  let h=list.map(r=>'<option value="'+esc(r.file)+'"'+(r.file===sel?' selected':'')+'>'+esc(r.when)+'</option>').join('');
  if(!all&&runs.length>HIST)h+='<option value="__more">▾ xem thêm '+(runs.length-HIST)+' lần cũ hơn…</option>';
  if(sel&&!list.some(r=>r.file===sel)&&runs.some(r=>r.file===sel))S.more[key]=true;return h;}
function moreSel(el,refill){if(el.value!=='__more')return false;S.more[el.dataset.key]=true;refill();return true;}
// ---- 0. tổng quan
function showOverview(){$('bar').innerHTML='<b>📊 Tổng quan</b>';
  if(!HUB.overview){loading();load('overview.js',ok=>ok?showOverview():missing('tổng quan'));return;}
  const O=HUB.overview;let h='<div class="pad">';
  if((O.serial||[]).length){h+='<div class="card" style="border-color:var(--red);margin-bottom:14px"><h3>🚨 Dev tạo token hàng loạt (hơn '+O.serial_min+' token trong '+fmt(O.serial_win,0)+' giờ)</h3>'
    +O.serial.map(x=>'<div style="margin:6px 0"><b>'+esc(x.dev)+'</b>: <span class="pill red">'+x.n_tokens+' token</span> <span class="mut">'+esc(x.from)+' → '+esc(x.to)+' · lần tạo gần nhất '+esc(x.last)+'</span><br>'
      +x.wallets.slice(0,5).map(w=>wl(w)).join(' ')+'<details><summary class="mut">Danh sách token</summary>'+x.mints.map(m=>'<div>'+tl(m)+'</div>').join('')+'</details></div>').join('')+'</div>';}
  h+='<h2 style="margin-top:0">Lần chạy gần nhất</h2><div class="grid">';
  for(const r of O.runs){h+='<div class="card"><h3>'+esc(r.name)+'</h3>';
    if(r.none){h+='<div class="mut">Chưa chạy lần nào.</div></div>';continue;}
    const cls=r.status.split(' ')[0];
    h+='<div><span class="pill '+esc(cls)+'">'+esc(r.status==='ok'?'✔ ok':r.status)+'</span> <span class="mut">'+esc(r.time)+'</span></div>'
      +'<div class="mut" style="margin-top:6px">'+(r.dur!=null?'⏱ '+fmt(r.dur,1)+' phút · ':'')+(r.credits!=null?'≈ '+fmt(r.credits,0)+' credit':'')
      +(r.new_alerts?' · '+esc(r.new_alerts)+' cảnh báo mới':'')+'</div>'
      +(r.status!=='ok'?'<div class="mut">'+esc(r.status_raw)+'</div>':'')+'<div class="mut" style="margin-top:4px">'+esc(r.note)+'</div></div>';}
  const A=O.alerts24;h+='</div><h2>Cảnh báo mới 24 giờ qua: '+A.n+'</h2>';
  if(!A.n)h+='<div class="mut">Không có cảnh báo mới trong 24 giờ.'+(A.last?' Cảnh báo gần nhất: '+esc(A.last)+'.':'')+' <a href="#" onclick="go(\'s4\');return false">Xem bảng cảnh báo →</a></div>';
  else{h+='<div>'+Object.entries(A.by_level).map(([k,v])=>'<span class="pill '+esc(k)+'">'+esc(k)+': '+v+'</span>').join('')+'</div><table style="margin-top:8px;max-width:700px"><tr><th>Ví dev</th><th>Đỏ</th><th>Cam</th><th>Vàng</th></tr>'
    +Object.entries(A.by_dev).map(([d,c])=>'<tr><td>'+esc(d)+'</td><td class="n">'+(c['Đỏ']||'')+'</td><td class="n">'+(c['Cam']||'')+'</td><td class="n">'+(c['Vàng']||'')+'</td></tr>').join('')+'</table>';}
  h+='<h2>Quét holder – kết luận mới nhất mỗi token</h2>';
  if(!O.tokens.length)h+='<div class="mut">Chưa quét token nào (lựa chọn 3).</div>';
  else{h+='<div class="grid">'+O.tokens.map((t,i)=>{const k=t.kind==='gom'?'gom':t.kind==='xả'?'xả':'yên';const ic=k==='gom'?'🟢':k==='xả'?'🔴':'⚪';
    let ch='';if(t.prev_held!=null&&t.held!=null){const d=t.held-t.prev_held;ch='so với lần trước ('+esc(t.prev_when)+'): '+(d>=0?'+':'')+fmt(d,2)+' điểm %'+(t.prev_verdict!==t.verdict?' · trước: '+esc(t.prev_verdict):' · không đổi kết luận');}
    else ch='chưa có lần quét trước để so';
    return '<div class="card"><h3>'+ic+' '+esc(t.symbol)+' <span class="mut">'+esc(sh(t.mint))+'</span></h3><div class="big '+k+'">'+esc(t.kind.toUpperCase())+'</div>'
      +'<div>Top holder giữ <b>'+(t.held!=null?fmt(t.held,2)+'%':'?')+'</b> nguồn cung'+(t.net!=null?' · mua/bán ròng '+(t.net>=0?'+':'')+fmt(t.net,2)+'%':'')+'</div>'
      +'<div class="mut">'+esc(t.verdict)+'</div><div class="mut">'+ch+'</div><div class="mut">Quét lúc '+esc(t.when)+' · '+t.n_scans+' lần quét · <a href="#" onclick="openToken('+M.tokens.findIndex(x=>x.dir===t.dir)+');return false">mở →</a></div></div>';}).join('')+'</div>';}
  if(M.hub&&M.hub.errors&&Object.keys(M.hub.errors).length)h+='<p class="mut">⚠️ Một số phần chưa tạo được: '+esc(JSON.stringify(M.hub.errors))+'</p>';
  $('view').innerHTML=h+'</div>';}
function openToken(i){$('tok').value=i;fillTimes();$('s3').classList.add('open');go('s3');}
// ---- 1. bản đồ từng dev
function renderDevs(){
  if(!M.devs.length){$('devlist').innerHTML='<div class="mut">Chưa có ví dev – thêm vào dev_wallets.json rồi chạy lựa chọn 1.</div>';return;}
  $('devlist').innerHTML = M.devs.map((d,i)=>'<label class="dev'+(d.runs.length?'':' off')+'"><input type="checkbox" data-i="'+i+'"'
    +(d.runs.length?'':' disabled')+(S.ticked.includes(i)?' checked':'')+'><span>'+esc(d.label)+'<small>'
    +(d.address?esc(sh(d.address))+' · ':'')
    +(d.runs.length?d.runs.length+' lần chạy · mới nhất '+esc(d.runs[0].when):'chưa có bản đồ – chạy lựa chọn 1')+'</small></span></label>').join('');
  $('devlist').querySelectorAll('input').forEach(c=>c.onchange=()=>{const i=+c.dataset.i;
    S.ticked=c.checked?[...S.ticked,i]:S.ticked.filter(x=>x!==i); if(c.checked)S.active=i;
    else if(S.active===i)S.active=S.ticked[S.ticked.length-1]; go('s1');});
}
function showDevs(){
  if(!S.ticked.length){$('bar').innerHTML='<b>Bản đồ ví từng dev</b>';empty('Tích chọn <b>một hoặc nhiều ví dev</b> ở cột trái để xem bản đồ.<br>Chọn nhiều ví -> mỗi ví 1 tab. Mỗi tab có danh sách các lần chạy (10 lần mới nhất, còn lại trong "xem thêm").');return;}
  if(!S.ticked.includes(S.active))S.active=S.ticked[0];
  const d=M.devs[S.active], run=S.run[S.active]||d.runs[0].file, key='dev'+S.active;
  $('bar').innerHTML = S.ticked.map(i=>'<button class="tab'+(i===S.active?' on':'')+'" data-i="'+i+'">'+esc(M.devs[i].label)+'</button>').join('')
    +'<span class="sp"></span><span class="mut">Lần chạy</span><select id="runsel" data-key="'+key+'" style="width:auto;margin:0">'+runOpts(d.runs,key,run)+'</select>';
  $('bar').querySelectorAll('.tab').forEach(b=>b.onclick=()=>{S.active=+b.dataset.i;showDevs();});
  $('runsel').onchange=e=>{if(moreSel(e.target,showDevs))return;S.run[S.active]=e.target.value;showDevs();};
  frame(d.base+encodeURIComponent(run));
}
// ---- 2. tổng hợp
function showMerged(){$('bar').innerHTML='<b>Bản đồ tổng hợp</b>';
  if(M.tong_hop)frame(M.tong_hop);else empty('Chưa có <b>tong_hop.html</b> – chạy lựa chọn 1.');}
// ---- 3. holder
function fillTokens(){$('tok').innerHTML=M.tokens.map((t,i)=>'<option value="'+i+'">'+esc(t.symbol)+(t.mint?' · '+esc(sh(t.mint)):'')+'</option>').join('')||'<option>(chưa quét token nào)</option>';fillTimes();}
function fillTimes(){const i=+$('tok').value,t=M.tokens[i];const cur=$('tim').value;$('tim').dataset.key='tok'+i;$('tim').innerHTML=t?runOpts(t.runs,'tok'+i,cur&&cur!=='__more'?cur:''):'';}
function showHolder(){const t=M.tokens[+$('tok').value];
  $('bar').innerHTML='<b>Quét holder</b>'+(t?' · '+esc(t.symbol)+' · '+esc($('tim').selectedOptions[0]?.textContent||''):'');
  if(!t){empty('Chưa quét token nào – chạy lựa chọn 3 (nhập CA token).');return;}
  frame(t.base+encodeURIComponent($('tim').value));}
// ---- 4. cảnh báo
const AF={nodust:true,nodev:true,dev:'',sig:'',lvl:'',strong:false,from:'',to:'',q:'',sort:0,dir:-1,page:200};
function showAlerts(){$('bar').innerHTML='<b>🔔 Cảnh báo</b>';
  if(!HUB.alerts){loading();load('alerts.js',ok=>ok?showAlerts():missing('cảnh báo'));return;}
  const A=HUB.alerts,R=A.rows,uniq=c=>[...new Set(R.map(r=>r[c]).filter(Boolean))].sort();
  const opt=(v,l,cur)=>'<option value="'+esc(v)+'"'+(v===cur?' selected':'')+'>'+esc(l)+'</option>';
  const G=A.groups||[],GL=G.filter(g=>g.co_dev==='có'),GU=G.filter(g=>g.co_dev!=='có'&&(!AF.nodust||!g.nhieu_nho));
  const grow=g=>'<tr><td><span class="pill '+esc(g.muc_cao_nhat)+'">'+esc(g.muc_cao_nhat)+'</span>'+(g.manh?' 💪':'')+'</td><td>'+esc(g.tom_tat)+'</td><td style="white-space:nowrap">'+tl(g.token_mint)+'</td><td class="mut">'+esc(g.bat_dau)+'</td></tr>';
  const gtab=L=>L.length?'<table><tr><th>Mức</th><th>Tóm tắt</th><th>Token</th><th>Bắt đầu</th></tr>'+L.slice(0,200).join('')+'</table>':'<div class="mut">Không có.</div>';
  let h='<div class="pad"><details open><summary>🧩 Gộp theo token – có nối ví dev ('+GL.length+')</summary>'+gtab(GL.map(grow))+'</details>'
   +'<details><summary>Gộp theo token – không nối ví dev nào ('+GU.length+')</summary>'+gtab(GU.map(grow))+'</details>'
   +'<details><summary>👁️ Ví đang theo dõi và lý do ('+(A.watch||[]).length+')</summary>'+((A.watch||[]).length?'<table><tr><th>Ví</th><th>Nhãn</th><th>Lý do theo dõi</th><th>Cách kiểm tra</th></tr>'
     +A.watch.slice(0,1000).map(w=>'<tr><td>'+wl(w[0])+'</td><td>'+esc(w[1])+'</td><td>'+esc(w[2])+'</td><td class="mut">'+esc(w[3])+'</td></tr>').join('')+'</table>':'<div class="mut">Chưa có – chạy lựa chọn 2.</div>')+'</details>'
   +'<h2>Từng cảnh báo</h2><div class="filters">'
   +'<label><input type="checkbox" id="fnodust"'+(AF.nodust?' checked':'')+'> ẩn nhiễu nhỏ: vàng, 1 ví, không nối dev, dưới '+(A.dust_sol??0.05)+' SOL ('+(A.n_dust||0)+')</label>'
   +'<label><input type="checkbox" id="fnodev"'+(AF.nodev?' checked':'')+'> ẩn cảnh báo không nối ví dev ('+(A.n_unlinked||0)+')</label>'
   +'<select id="fdev"><option value="">Mọi ví dev</option>'+uniq(6).map(v=>opt(v,v,AF.dev)).join('')+'</select>'
   +'<select id="fsig"><option value="">Mọi loại tín hiệu</option>'+uniq(2).map(v=>opt(v,v,AF.sig)).join('')+'</select>'
   +'<select id="flvl"><option value="">Mọi mức</option>'+uniq(1).map(v=>opt(v,v,AF.lvl)).join('')+'</select>'
   +'<label><input type="checkbox" id="fstr"'+(AF.strong?' checked':'')+'> chỉ tín hiệu mạnh</label>'
   +'<span class="mut">từ</span><input type="date" id="ffrom" value="'+AF.from+'"><span class="mut">đến</span><input type="date" id="fto" value="'+AF.to+'">'
   +'<input type="text" id="fq" placeholder="tìm ví / token / ghi chú" value="'+esc(AF.q)+'" style="min-width:220px"></div><div id="atab"></div></div>';
  $('view').innerHTML=h;
  for(const [id,k,ev] of [['fdev','dev','change'],['fsig','sig','change'],['flvl','lvl','change'],['ffrom','from','change'],['fto','to','change'],['fq','q','input']])
    $(id).addEventListener(ev,e=>{AF[k]=e.target.value;AF.page=200;drawAlerts();});
  $('fstr').onchange=e=>{AF.strong=e.target.checked;drawAlerts();};$('fnodev').onchange=e=>{AF.nodev=e.target.checked;drawAlerts();};$('fnodust').onchange=e=>{AF.nodust=e.target.checked;showAlerts();};drawAlerts();}
function drawAlerts(){const A=HUB.alerts,q=AF.q.trim().toLowerCase();
  let R=A.rows.filter(r=>(!AF.nodust||!r[10])&&(!AF.nodev||r[6])&&(!AF.dev||r[6]===AF.dev)&&(!AF.sig||r[2]===AF.sig)&&(!AF.lvl||r[1]===AF.lvl)&&(!AF.strong||r[7])
    &&(!AF.from||r[0].slice(0,10)>=AF.from)&&(!AF.to||r[0].slice(0,10)<=AF.to)
    &&(!q||(r[3]+' '+r[4]+' '+r[8]+' '+r[2]+' '+r[6]).toLowerCase().includes(q)));
  const c=AF.sort,d=AF.dir;R=R.slice().sort((a,b)=>{const x=a[c],y=b[c];return (x==null?-1e18:x)<(y==null?-1e18:y)?-d:(x==null?-1e18:x)>(y==null?-1e18:y)?d:0;});
  const cols=[[0,'Thời gian'],[1,'Mức'],[2,'Tín hiệu'],[6,'Ví dev gốc'],[3,'Ví'],[4,'Token'],[5,'SOL'],[7,'Mạnh'],[8,'Ghi chú']];
  let h='<div class="mut" style="margin-bottom:6px">'+R.length+' / '+A.rows.length+' cảnh báo ('+A.days+' ngày gần nhất'+(A.capped?', chỉ giữ '+A.rows.length+' dòng mới nhất trong '+A.total:'')+'; toàn bộ trong alerts.csv: '+A.all+')</div>'
    +'<table><tr>'+cols.map(([i,l])=>'<th data-c="'+i+'" class="'+(i===c?(d>0?'s1':'s2'):'')+'">'+l+'</th>').join('')+'</tr>';
  for(const r of R.slice(0,AF.page))h+='<tr><td style="white-space:nowrap">'+(r[9]?'<a target="_blank" href="'+SOLSCAN(r[9],'tx')+'">'+esc(r[0])+'</a>':esc(r[0]))+'</td><td><span class="pill '+esc(r[1])+'">'+esc(r[1])+'</span></td><td>'+esc(r[2])+'</td><td>'+esc(r[6])+'</td><td style="white-space:nowrap">'+wl(r[3])+' <a target="_blank" href="https://gmgn.ai/sol/address/'+esc(r[3])+'">GMGN</a></td><td style="white-space:nowrap">'+tl(r[4])+'</td><td class="n">'+fmt(r[5],3)+'</td><td>'+(r[7]?'💪':'')+'</td><td class="mut">'+esc(r[8])+'</td></tr>';
  h+='</table>'+(R.length>AF.page?'<p><button class="tab" id="amore">Hiện thêm ('+(R.length-AF.page)+' dòng)</button></p>':'');
  $('atab').innerHTML=h;$('atab').querySelectorAll('th').forEach(t=>t.onclick=()=>{const i=+t.dataset.c;AF.dir=AF.sort===i?-AF.dir:(i===0||i===5?-1:1);AF.sort=i;drawAlerts();});
  if($('amore'))$('amore').onclick=()=>{AF.page+=500;drawAlerts();};}
// ---- 5. so sánh
const CP={kind:'dev',i:0,a:'',b:''};
function showCompare(){const items=CP.kind==='dev'?M.devs:M.tokens;const idx=items.map((x,i)=>i).filter(i=>items[i].runs.length>=2);
  if(!idx.includes(CP.i))CP.i=idx[0]??0;const it=items[CP.i];
  let h='<b>⚖️ So sánh 2 lần chạy</b><span class="sp"></span><button class="tab'+(CP.kind==='dev'?' on':'')+'" onclick="CP.kind=\'dev\';CP.a=CP.b=\'\';showCompare()">Bản đồ ví dev</button><button class="tab'+(CP.kind==='tok'?' on':'')+'" onclick="CP.kind=\'tok\';CP.a=CP.b=\'\';showCompare()">Quét holder</button>';
  $('bar').innerHTML=h;
  if(!idx.length){empty('Cần ít nhất 2 lần chạy của cùng '+(CP.kind==='dev'?'ví dev':'token')+' để so sánh.');return;}
  const runs=it.runs;if(!CP.b||!runs.some(r=>r.file===CP.b))CP.b=runs[0].file;if(!CP.a||!runs.some(r=>r.file===CP.a)||CP.a===CP.b)CP.a=runs[runs.findIndex(r=>r.file===CP.b)+1]?.file||runs[1].file;
  const ka='c'+CP.kind+CP.i;
  let c='<div class="pad"><div class="cmp"><select id="cit">'+idx.map(i=>'<option value="'+i+'"'+(i===CP.i?' selected':'')+'>'+esc(items[i].label||items[i].symbol)+' ('+items[i].runs.length+' lần)</option>').join('')+'</select>'
    +'<span class="mut">Lần cũ</span><select id="ca" data-key="'+ka+'">'+runOpts(runs,ka,CP.a)+'</select><span class="mut">→ lần mới</span><select id="cb" data-key="'+ka+'">'+runOpts(runs,ka,CP.b)+'</select></div><div id="cres"></div></div>';
  $('view').innerHTML=c;
  $('cit').onchange=e=>{CP.i=+e.target.value;CP.a=CP.b='';showCompare();};
  $('ca').onchange=e=>{if(moreSel(e.target,showCompare))return;CP.a=e.target.value;showCompare();};
  $('cb').onchange=e=>{if(moreSel(e.target,showCompare))return;CP.b=e.target.value;showCompare();};
  const key=CP.kind+CP.i,fn=(M.hub.diffs||{})[key];if(!fn){$('cres').innerHTML='<div class="mut">Chưa có dữ liệu so sánh – chạy mục 4.</div>';return;}
  $('cres').innerHTML='<div class="mut">Đang nạp…</div>';
  load(fn,ok=>{if(!ok){$('cres').innerHTML='<div class="mut">Thiếu file '+esc(fn)+' – chạy mục 4.</div>';return;}
    let [x,y]=[CP.a,CP.b];if(runs.findIndex(r=>r.file===x)<runs.findIndex(r=>r.file===y))[x,y]=[y,x];
    const D=HUB['diff_'+key],pk=x.replace('.html','')+'_'+y.replace('.html','');
    if(D.pairs.includes(pk)){load('diff/'+key+'/'+pk+'.js',ok2=>{const P=HUB['d_'+key+'_'+pk];
      $('cres').innerHTML=!ok2||!P?'<div class="mut">Thiếu file so sánh – chạy mục 4.</div>':(CP.kind==='dev'?devDiff(P):tokDiff(P));});return;}
    {$('cres').innerHTML='<div class="mut">Cặp này chưa tính sẵn (chỉ tính sẵn mọi cặp trong '+HIST+' lần mới nhất và các lần liền kề). Chọn 2 lần gần nhau hơn.'+(D.missing.length?' Không đọc được: '+esc(D.missing.join(', ')):'')+'</div>';return;}
    });}
function list(title,L,head,row,open){return '<details'+(open?' open':'')+'><summary>'+title+' ('+L.n+(L.n>L.rows.length?', hiện '+L.rows.length:'')+')</summary>'+(L.n?'<table><tr>'+head.map(x=>'<th>'+x+'</th>').join('')+'</tr>'+L.rows.map(row).join('')+'</table>':'<div class="mut">Không có.</div>')+'</details>';}
const LV={red:'Đỏ',orange:'Cam',yellow:'Vàng','':'—'};
function lvl(l){return l?'<span class="pill '+l+'">'+LV[l]+'</span>':'—';}
function devDiff(P){return '<div class="grid" style="margin-bottom:10px"><div class="card"><h3>Số ví trên bản đồ</h3><div class="big">'+P.na+' → '+P.nb+'</div></div><div class="card"><h3>Ví mới / biến mất</h3><div class="big"><span class="gom">+'+P.new.n+'</span> / <span class="xả">−'+P.gone.n+'</span></div></div><div class="card"><h3>Đổi cờ</h3><div class="big">'+P.flags.n+'</div></div></div>'
  +list('🆕 Ví mới xuất hiện',P.new,['Ví','Nhãn','Tầng','Cờ'],r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td class="n">'+r[2]+'</td><td>'+lvl(r[3])+'</td></tr>',true)
  +list('👋 Ví biến mất',P.gone,['Ví','Nhãn','Tầng','Cờ'],r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td class="n">'+r[2]+'</td><td>'+lvl(r[3])+'</td></tr>')
  +list('🚩 Thay đổi cờ',P.flags,['Ví','Nhãn','Trước','Sau'],r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td>'+lvl(r[2])+'</td><td>'+lvl(r[3])+'</td></tr>',true);}
function tokDiff(P){const pc=x=>fmt(x,3)+'%',dd=x=>'<span class="'+(x>0?'gom':'xả')+'">'+(x>0?'+':'')+fmt(x,3)+'</span>';
  const ch=r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td class="n">#'+r[2]+' → #'+r[3]+'</td><td class="n">'+pc(r[4])+' → '+pc(r[5])+'</td><td class="n">'+dd(r[6])+'</td></tr>';
  const nw=r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td class="n">#'+r[2]+'</td><td class="n">'+pc(r[3])+'</td></tr>';
  return '<div class="grid" style="margin-bottom:10px"><div class="card"><h3>Số ví trong danh sách</h3><div class="big">'+P.na+' → '+P.nb+'</div></div><div class="card"><h3>Các ví này giữ</h3><div class="big">'+pc(P.held_a)+' → '+pc(P.held_b)+'</div></div><div class="card"><h3>Tăng / giảm / mới / rời</h3><div class="big"><span class="gom">'+P.up.n+'</span> / <span class="xả">'+P.down.n+'</span> / '+P.new.n+' / '+P.out.n+'</div></div></div>'
  +list('📈 Tăng nắm giữ',P.up,['Ví','Nhãn','Hạng','% cung','Δ điểm %'],ch,true)+list('📉 Giảm nắm giữ',P.down,['Ví','Nhãn','Hạng','% cung','Δ điểm %'],ch,true)
  +list('🆕 Mới vào danh sách',P.new,['Ví','Nhãn','Hạng','% cung'],nw)+list('👋 Rời danh sách',P.out,['Ví','Nhãn','Hạng cũ','% cung cũ'],nw)
  +list('🔁 Đổi kết luận',P.verdict,['Ví','Nhãn','Hạng','Trước','Sau'],r=>'<tr><td>'+wl(r[0])+'</td><td>'+esc(r[1])+'</td><td class="n">#'+r[2]+'</td><td>'+esc(r[3]||'—')+'</td><td>'+esc(r[4]||'—')+'</td></tr>');}
// ---- tìm ví
let QA='';
function findWallet(a){$('q').value=a;QA=a.trim();go('sq');}
$('q').addEventListener('keydown',e=>{if(e.key==='Enter'){QA=$('q').value.trim();go('sq');}});
$('q').addEventListener('input',e=>{const v=e.target.value.trim();if(/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(v)){QA=v;go('sq');}});
function showSearch(){const a=QA;$('bar').innerHTML='<b>🔍 Tìm ví</b> <code>'+esc(a)+'</code>';
  if(!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(a)){empty('Dán đủ địa chỉ ví Solana (32–44 ký tự) vào ô tìm.');return;}
  const k=a.charCodeAt(0).toString(16).padStart(2,'0'),sh_=(M.hub.search||{}).shards||[];
  if(!sh_.includes(k)){render(null);return;}
  loading();load('search/s_'+k+'.js',ok=>render(ok?(HUB['s_'+k]||{})[a]:null));
  function render(x){let h='<div class="pad"><p>'+wl(a)+' · <a target="_blank" href="https://gmgn.ai/sol/address/'+esc(a)+'">GMGN</a></p>';
    if(!x){$('view').innerHTML=h+'<div class="empty">Không thấy ví này trong bản đồ, cảnh báo hay lần quét holder nào (theo dữ liệu đã tạo lúc '+esc(M.generated)+').</div></div>';return;}
    if(x.l||x.x)h+='<p>Nhãn: <b>'+esc(x.l||'')+'</b>'+(x.x?' · sàn '+esc(x.x):'')+'</p>';
    if(x.t)h+='<p>👁️ Đang theo dõi: <b>'+esc(x.t[0])+'</b> <span class="mut">('+esc(x.t[1])+')</span></p>';
    h+='<h2>Bản đồ ví dev ('+(x.m||[]).length+')</h2>'+((x.m||[]).length?'<table><tr><th>Ví dev</th><th>Tầng</th><th>Đường đi</th><th>Loại</th><th>Cờ</th></tr>'+x.m.map(r=>'<tr><td>'+esc(M.devs[r[0]]?.label||'?')+'</td><td class="n">'+r[1]+'</td><td><code>'+esc(r[2])+'</code></td><td>'+esc(r[3])+(r[6]?' · ⛓ nằm trong '+esc(r[6]):'')+'</td><td>'+lvl(r[4])+' <span class="mut">'+esc(r[5])+'</span></td></tr>').join('')+'</table>':'<div class="mut">Không có trong bản đồ nào.</div>');
    h+='<h2>Cảnh báo ('+(x.a||[]).length+')</h2>'+((x.a||[]).length?'<table><tr><th>Thời gian</th><th>Mức</th><th>Tín hiệu</th><th>Token</th><th>SOL</th></tr>'+x.a.map(r=>'<tr><td>'+esc(r[0])+'</td><td><span class="pill '+esc(r[1])+'">'+esc(r[1])+'</span></td><td>'+esc(r[2])+'</td><td>'+tl(r[3])+'</td><td class="n">'+esc(r[4])+'</td></tr>').join('')+'</table>':'<div class="mut">Không có.</div>');
    h+='<h2>Đang giữ trong lần quét holder mới nhất ('+(x.h||[]).length+')</h2>'+((x.h||[]).length?'<table><tr><th>Token</th><th>Hạng</th><th>% cung</th><th>Kết luận</th><th>Liên kết</th></tr>'+x.h.map(r=>'<tr><td><a href="#" onclick="openToken('+r[0]+');return false">'+esc(M.tokens[r[0]]?.symbol||'?')+'</a></td><td class="n">#'+r[1]+'</td><td class="n">'+fmt(r[2],3)+'%</td><td>'+esc(r[3])+'</td><td>'+esc(r[4])+'</td></tr>').join('')+'</table>':'<div class="mut">Không có.</div>');
    $('view').innerHTML=h+'</div>';}}
renderDevs();fillTokens();$('s1').classList.add('open');$('s3').classList.add('open');go('s0');
</script></body></html>
"""
