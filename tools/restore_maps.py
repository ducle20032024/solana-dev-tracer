"""v20.6.2/v20.7: khôi phục ví bị xoá khỏi bản đồ (lỗi co bản đồ v20.3, ví dụ EXAMPLE_C giảm ~65%).

Gộp data.json của từng ví dev trong thư mục SAO LƯU vào bản đồ HIỆN TẠI, KHÔNG mất ví mới:
  - hợp theo địa chỉ ví; ví có ở cả hai -> giữ dữ liệu HIỆN TẠI (mới nhất);
  - ví chỉ có trong bản sao lưu -> thêm lại, đánh dấu "VÍ CŨ" (from_prev), tuổi đặt lại = 1 (không bị bỏ ở lượt sau);
  - cạnh hợp theo (từ, tới); cờ luật của ví thêm lại được giữ; tính lại khối lượng / tầng / ví sàn.
Ghép ví dev theo ĐỊA CHỈ ví dev (meta.seed_info.address), không theo tên thư mục.

Mặc định CHỈ XEM (dry-run): in số ví trước/sau, không ghi gì. Thêm --apply để ghi:
  data.json cũ được sao thành data.json.truoc_khoi_phuc_<thời gian>, rồi ghi data.json mới + 1 file HTML mới.

v20.7: --source <đường dẫn> (lặp lại được): chỉ rõ TỪNG file data.json (hoặc data_pruned.json, hoặc thư mục output
sao lưu). Nhiều nguồn cho cùng một ví dev -> hợp tất cả; ví có ở nhiều nguồn -> bản HIỆN TẠI thắng, sau đó nguồn MỚI
NHẤT (meta.generated) thắng; trường còn thiếu ở bản thắng được điền từ bản cũ hơn. --dry-run = chỉ xem (mặc định).

Ví dụ v20.7 (Windows, trong D:\\dev-tracer, dừng công cụ trước khi chạy):
  .venv\\Scripts\\python tools\\restore_maps.py --current output --dry-run ^
     --source D:\\restore\\example_c_Fake\\data.json --source D:\\restore\\example_b_Fake\\data.json ^
     --source D:\\restore\\example_a_Fake\\data.json
  (xem kết quả, rồi chạy lại y hệt với --apply thay cho --dry-run)

Ví dụ v20.6.2 (Windows, dừng công cụ trước khi chạy):
  .venv\\Scripts\\python tools\\restore_maps.py --backup D:\\dev-tracer.bak_v20_2\\output --current output
  .venv\\Scripts\\python tools\\restore_maps.py --backup D:\\dev-tracer.bak_v20_2\\output --current output --apply
Có thể chạy nhiều lần / với nhiều bản sao lưu (bak_v20_2 rồi bak_v20_3): kết quả là hợp của tất cả.
Chỉ đọc/ghi file trong 2 thư mục trên; không gọi mạng, không đọc .env.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tracer.output import merge_prev_map, write_html  # noqa: E402


# v20.7.1 (B1): trường KHÔNG BAO GIỜ điền từ bản sao lưu vào ví hiện tại (trạng thái 'ví cũ', hiển thị, cờ, cảnh báo,
# thu gọn chuỗi – bản hiện tại đã tính lại; điền vào sẽ đánh dấu sai ví vừa thấy lại là 'VÍ CŨ' với tuổi cũ)
NO_FILL = {"from_prev", "prev_age", "restored", "pruned_at", "vis", "base_vis", "flag", "passthru", "hop_raw"}


def _no_fill(k: str) -> bool:
    return k in NO_FILL or k.startswith("alert")


def _from_html(text: str) -> dict:
    """v20.7.1: bản đồ nhúng trong file HTML cũ (output/dev-token-*/YYYYMMDD_HHMM.html: `const DATA = {...};`)."""
    i = text.find("const DATA = ")
    if i < 0:
        raise ValueError("không thấy bản đồ nhúng")
    return json.JSONDecoder().raw_decode(text, i + len("const DATA = "))[0]


def _load(p: Path) -> dict | None:
    try:
        t = p.read_text(encoding="utf-8")
        d = _from_html(t) if p.suffix.lower() in (".html", ".htm") else json.loads(t)
    except (OSError, ValueError) as e:
        print(f"  [!] bỏ qua {p}: không đọc được ({type(e).__name__})")
        return None
    return d if isinstance(d, dict) and isinstance(d.get("nodes"), list) else None


def _seed(d: dict) -> str:
    return str(((d.get("meta") or {}).get("seed_info") or {}).get("address") or "")


def find_maps(folder: Path) -> dict[str, Path]:
    """{địa chỉ ví dev: đường dẫn data.json} – tìm data.json ở thư mục con (output/dev-token-*/data.json)."""
    out: dict[str, Path] = {}
    for p in sorted(folder.glob("*/data.json")) + sorted(folder.glob("*/*/data.json")):
        d = _load(p)
        if d and _seed(d):
            out.setdefault(_seed(d), p)
    return out


def _seed_of_file(p: Path, d: dict) -> str:
    """data_pruned.json không có meta -> lấy ví dev từ data.json cùng thư mục."""
    s = _seed(d)
    if not s and p.name != "data.json" and (p.parent / "data.json").exists():
        sib = _load(p.parent / "data.json")
        s = _seed(sib) if sib else ""
    return s


def collect_sources(paths: list[str]) -> dict[str, list[tuple[Path, dict]]]:
    """{ví dev: [(file, dữ liệu), …]} sắp xếp nguồn MỚI NHẤT trước (meta.generated; không có -> giờ sửa file)."""
    out: dict[str, list] = {}
    for raw in paths:
        p = Path(raw)
        files = [p] if p.is_file() else (list(find_maps(p).values()) if p.is_dir() else [])
        if p.is_dir() and p.name == "_archive":  # v20.8: bản đồ HTML cũ đã chuyển vào output/_archive/<ví dev>/
            files += sorted(p.rglob("*.html"))
        if not files:
            print(f"  [!] không thấy nguồn {p}")
        for f in files:
            d = _load(f)
            s = _seed_of_file(f, d) if d else ""
            if not s:
                print(f"  [!] bỏ qua {f}: không rõ ví dev")
                continue
            d.setdefault("edges", [])
            d.setdefault("meta", {}).setdefault("seed_info", {})["address"] = s
            out.setdefault(s, []).append((f, d))
    for s, lst in out.items():
        lst.sort(key=lambda fd: (str((fd[1].get("meta") or {}).get("generated") or ""), fd[0].stat().st_mtime), reverse=True)
    return out


def restore_one(cur: dict, bak: dict) -> dict:
    """Gộp bak vào cur TẠI CHỖ. Trả về thống kê."""
    before = len(cur["nodes"])
    have = {n["id"] for n in cur["nodes"]}
    # v20.7: ví có ở cả hai -> giữ bản hiện tại, điền các trường còn thiếu từ bản sao lưu
    bidx = {n["id"]: n for n in bak["nodes"] if n.get("id") in have}
    for n in cur["nodes"]:
        b = bidx.get(n["id"])
        if b:
            for k_, v_ in b.items():
                if k_ not in n and not _no_fill(k_):
                    n[k_] = v_
    back_ids = {n["id"] for n in bak["nodes"]} - have
    run_id = (cur.get("meta") or {}).get("run_id")
    # dùng chính logic gộp của công cụ: hiện tại thắng, không bỏ ví nào (allow_expire=False, max_age=0)
    merge_prev_map(cur, json.loads(json.dumps(bak)), max_age=0, run_id=None, allow_expire=False)
    for n in cur["nodes"]:
        if n["id"] in back_ids:
            n["prev_age"] = 1  # đặt lại tuổi: ví khôi phục không bị bỏ ngay ở lượt sau
            n["restored"] = True
    if run_id:
        cur["meta"]["run_id"] = run_id  # giữ run_id của bản hiện tại (merge không đổi nếu run_id=None)
    m = cur.setdefault("meta", {})
    m["restored_from_backup"] = m.get("restored_from_backup", 0) + len(back_ids)
    return {"before": before, "backup": len(bak["nodes"]), "after": len(cur["nodes"]), "added": len(back_ids)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Khôi phục ví bị xoá khỏi bản đồ từ thư mục sao lưu (mặc định chỉ xem).")
    ap.add_argument("--backup", help="thư mục output của bản sao lưu (chứa dev-token-*/data.json)")
    ap.add_argument("--source", action="append", default=[],
                    help="v20.7: file data.json / data_pruned.json (hoặc thư mục) cần gộp vào; lặp lại được")
    ap.add_argument("--dry-run", action="store_true", help="chỉ xem, không ghi (mặc định khi không có --apply)")
    ap.add_argument("--current", default=str(ROOT / "output"), help="thư mục output hiện tại (mặc định: output)")
    ap.add_argument("--apply", action="store_true", help="GHI kết quả (không có = chỉ xem, dry-run)")
    a = ap.parse_args(argv)
    try:
        # v20.7.1: luôn in UTF-8 (cửa sổ Windows vẫn hiển thị đúng; khi chuyển hướng/ghi log không còn ra cp1252)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if a.apply and a.dry_run:
        print("[!] chọn một: --apply hoặc --dry-run")
        return 2
    srcs = list(a.source) + ([a.backup] if a.backup else [])
    cdir = Path(a.current)
    if not srcs:
        print("[!] cần --source (hoặc --backup)")
        return 2
    if not cdir.is_dir():
        print("[!] không thấy thư mục --current")
        return 2
    if a.backup and (not Path(a.backup).is_dir() or Path(a.backup).resolve() == cdir.resolve()):
        print("[!] --backup không phải thư mục, hoặc trùng --current")
        return 2
    cm = find_maps(cdir)
    cur_files = {p.resolve() for p in cm.values()}
    sm = collect_sources(srcs)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    print(("GHI" if a.apply else "CHỈ XEM / dry-run (thêm --apply để ghi)") + f": {len(srcs)} nguồn -> {cdir}")
    total = 0
    for seed, cp in sorted(cm.items(), key=lambda kv: str(kv[1])):
        lst = [(f, d) for f, d in sm.get(seed, []) if f.resolve() not in cur_files]
        if not lst:
            print(f"  {cp.parent.name}: không có nguồn nào – giữ nguyên")
            continue
        cur = _load(cp)
        if not cur:
            continue
        before, added = len(cur["nodes"]), 0
        for f, bak in lst:  # nguồn mới nhất trước -> bản mới nhất thắng khi trùng
            st = restore_one(cur, bak)
            added += st["added"]
            print(f"  {cp.parent.name}: + {f} ({st['backup']} ví) -> +{st['added']} ví")
        st = {"added": added}
        total += added
        print(f"  {cp.parent.name}: hiện tại {before} ví -> sau gộp {len(cur['nodes'])} ví (+{added} ví khôi phục)")
        if a.apply and st["added"]:
            shutil.copy2(cp, cp.with_name(f"data.json.truoc_khoi_phuc_{stamp}"))
            tmp = cp.with_name("data.json.tmp")
            tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
            tmp.replace(cp)
            html = cp.with_name(f"{stamp}_khoi_phuc.html")
            write_html(cur, html, ROOT / "tracer" / "template.html")
            print(f"    đã ghi {cp} (+ bản cũ {cp.name}.truoc_khoi_phuc_{stamp}) và {html.name}")
    for seed, lst in sm.items():
        if seed not in cm:
            print(f"  {lst[0][0]}: ví dev {seed[:6]}… không có bản đồ hiện tại – bỏ qua")
    print(f"Tổng: +{total} ví" + ("" if a.apply else " (chưa ghi)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
