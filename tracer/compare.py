"""v20: trang 'So sánh nhiều đồng' (output/so_sanh_nhieu_dong.html).

Lấy file quét holder MỚI NHẤT của mỗi token (output/holders/<KÝ HIỆU>/<thời điểm>.csv) -> tìm ví cùng nắm
nhiều token, ví cấp tiền chung, và liên kết của các ví đó tới ví dev. Không gọi RPC.
Chỉ là dữ liệu on-chain để tham khảo – KHÔNG phải lời khuyên mua/bán."""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=7))
PAGE = "so_sanh_nhieu_dong.html"
CHOICE = "so_sanh_chon.json"  # CA đã chọn lần trước (lựa chọn 6)
STAMP_RE = re.compile(r"^\d{8}_\d{6}$")
KEEP = ("hang", "pct_tong_cung", "lien_ket", "do_manh", "vi_dev", "hop", "vi_cap_tien", "trang_thai", "nhan", "cum")


def _mint_of(txt: Path) -> str:
    try:
        first = txt.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except Exception:  # noqa: BLE001
        return ""
    toks = [t for t in first.split() if len(t) >= 32]
    return toks[-1] if toks else ""


def latest_scans(out_dir: Path) -> list[dict]:
    """[{sym, mint, stamp, csv}] – 1 dòng / token (lần quét mới nhất)."""
    root = Path(out_dir) / "holders"
    out = []
    if not root.exists():
        return out
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        scans = sorted(p for p in d.glob("*.csv") if STAMP_RE.match(p.stem))
        if not scans:
            continue
        last = scans[-1]
        mint = _mint_of(last.with_name(last.stem + "_tom_tat.txt"))
        out.append({"sym": d.name, "mint": mint, "stamp": last.stem, "csv": last})
    return out


def _rows(p: Path) -> list[dict]:
    try:
        return list(csv.DictReader(p.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
    except Exception:  # noqa: BLE001
        return []


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def build_compare(scans: list[dict]) -> dict:
    tokens, holders, funders = [], defaultdict(dict), defaultdict(lambda: defaultdict(set))
    for i, s in enumerate(scans):
        rows = _rows(s["csv"])
        n = 0
        for r in rows:
            w = (r.get("vi") or "").strip()
            if not w or (r.get("loai_tru") or "").strip():
                continue  # pool / sàn / chương trình -> không tính (ví nào cũng 'chung')
            n += 1
            holders[w][i] = {k: r.get(k, "") for k in KEEP}
            f = (r.get("vi_cap_tien") or "").strip()
            if f:
                funders[f][i].add(w)
        tokens.append({"i": i, "sym": s["sym"], "mint": s["mint"], "stamp": s["stamp"], "n": n})
    wallets = []
    for w, per in holders.items():
        if len(per) < 2 and w not in funders:
            continue
        lab = next((v["nhan"] for v in per.values() if v.get("nhan")), "")
        devs = sorted({v["vi_dev"] for v in per.values() if v.get("vi_dev")})
        wallets.append({"w": w, "label": lab, "t": {str(k): {kk: v[kk] for kk in KEEP if v.get(kk) not in ("", None) and kk != "nhan"}
                                                           for k, v in per.items()}, "devs": devs})
    shared_f = []
    for f, per in funders.items():
        if len(per) >= 2:
            shared_f.append({"f": f, "t": {str(k): sorted(v) for k, v in per.items()}})
    wallets.sort(key=lambda x: (-len(x["t"]), -sum(_f(v.get("pct_tong_cung")) for v in x["t"].values())))
    shared_f.sort(key=lambda x: (-len(x["t"]), -sum(len(v) for v in x["t"].values())))
    return {"tokens": tokens, "wallets": wallets, "funders": shared_f}


JS = r"""
const D=JSON.parse(document.getElementById('data').textContent);
const SEL=new Set(D.selected.length?D.selected:D.tokens.map(t=>String(t.i)));
const ab=a=>a&&a.length>12?a.slice(0,4)+'…'+a.slice(-4):(a||'');
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function boxes(){document.getElementById('toks').innerHTML=D.tokens.map(t=>`<label class=tk><input type=checkbox data-i="${t.i}" ${SEL.has(String(t.i))?'checked':''}> <b>${esc(t.sym)}</b> <span class=muted>${esc(ab(t.mint))} · quét ${esc(t.stamp.slice(6,8)+'/'+t.stamp.slice(4,6)+' '+t.stamp.slice(9,11)+':'+t.stamp.slice(11,13))} · ${t.n} ví</span></label>`).join('');
 document.querySelectorAll('#toks input').forEach(c=>c.onchange=()=>{c.checked?SEL.add(c.dataset.i):SEL.delete(c.dataset.i);draw();});}
function draw(){const sel=[...SEL].sort((a,b)=>a-b),need=Math.min(2,sel.length),only=document.getElementById('linked').checked;
 const ws=D.wallets.filter(w=>sel.filter(i=>w.t[i]).length>=need&&(!only||Object.values(w.t).some(v=>v.lien_ket)));
 const hdr='<tr><th>Ví</th><th>Số đồng</th>'+sel.map(i=>`<th>${esc(D.tokens[i].sym)}</th>`).join('')+'<th>Liên kết ví dev</th></tr>';
 const rows=ws.slice(0,500).map(w=>{const n=sel.filter(i=>w.t[i]).length;return `<tr><td><a href="https://solscan.io/account/${w.w}" target=_blank>${esc(ab(w.w))}</a> ${esc(w.label)}</td><td>${n}/${sel.length}</td>`+
  sel.map(i=>{const v=w.t[i];return v?`<td>#${esc(v.hang)} · ${esc(v.pct_tong_cung)}%<br><span class=muted>${esc(v.trang_thai||'')}</span></td>`:'<td class=muted>-</td>'}).join('')+
  `<td>${[...new Set(sel.map(i=>w.t[i]).filter(v=>v&&v.lien_ket).map(v=>`${v.vi_dev||'?'} · ${v.lien_ket} · ${v.hop?v.hop+' bước':''} ${v.do_manh?'('+v.do_manh+')':''}`))].map(esc).join('<br>')||'<span class=muted>chưa thấy</span>'}</td></tr>`}).join('');
 document.getElementById('tbl').innerHTML=sel.length<2?'<p>Chọn ít nhất 2 đồng để so sánh.</p>':(ws.length?`<table>${hdr}${rows}</table>`+(ws.length>500?`<p class=muted>… và ${ws.length-500} ví nữa</p>`:''):'<p>Không có ví nào cùng nắm các đồng đã chọn.</p>');
 const dev={};ws.forEach(w=>sel.forEach(i=>{const v=w.t[i];if(v&&v.vi_dev){(dev[v.vi_dev]=dev[v.vi_dev]||new Set()).add(w.w)}}));
 document.getElementById('devs').innerHTML=Object.keys(dev).length?'<table><tr><th>Ví dev</th><th>Số ví chung nối tới</th></tr>'+Object.entries(dev).sort((a,b)=>b[1].size-a[1].size).map(([d,s])=>`<tr><td>${esc(d)}</td><td>${s.size}</td></tr>`).join('')+'</table>':'<span class=muted>Chưa thấy ví chung nào nối tới ví dev.</span>';
 const fs=D.funders.filter(f=>sel.filter(i=>f.t[i]).length>=need);
 document.getElementById('fund').innerHTML=fs.length?'<table><tr><th>Ví cấp tiền</th><th>Số đồng</th><th>Cấp cho holder của</th></tr>'+fs.slice(0,200).map(f=>`<tr><td><a href="https://solscan.io/account/${f.f}" target=_blank>${esc(ab(f.f))}</a></td><td>${sel.filter(i=>f.t[i]).length}</td><td>${sel.filter(i=>f.t[i]).map(i=>esc(D.tokens[i].sym)+': '+f.t[i].map(ab).join(', ')).join('<br>')}</td></tr>`).join('')+'</table>':'<span class=muted>Không có ví cấp tiền chung.</span>';
 document.getElementById('cnt').textContent=`${ws.length} ví chung · ${fs.length} ví cấp tiền chung`;}
document.getElementById('linked').onchange=draw;boxes();draw();
"""

CSS = """body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#0f1420;color:#e6e9ef}header{padding:14px 22px;background:#161d2e;border-bottom:1px solid #2a3350}
main{padding:14px 22px}a{color:#7cc4ff}h1{font-size:20px;margin:0}h2{font-size:17px;color:#ffd479;margin:22px 0 8px}.muted{color:#8a94a8;font-size:12px}
table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #2a3350;padding:4px 8px;text-align:left;vertical-align:top}
.tk{display:inline-block;background:#161d2e;border:1px solid #2a3350;border-radius:6px;padding:5px 9px;margin:3px}.warn{color:#ffb4a8}"""


def render(data: dict, generated: str) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (f"<!doctype html><html lang=vi><head><meta charset=utf-8><title>So sánh nhiều đồng</title><style>{CSS}</style></head><body>"
            f"<header><h1>🔀 So sánh nhiều đồng – ví chung giữa các token</h1><div class=muted>Tạo lúc {generated} (giờ VN) · "
            "dùng lần quét holder mới nhất của mỗi token (lựa chọn 3) · <a href='index.html'>← Trang chủ</a></div></header><main>"
            "<p class=warn>Chỉ là dữ liệu on-chain để tham khảo – KHÔNG phải lời khuyên mua/bán.</p>"
            "<h2>1. Chọn các đồng muốn so sánh</h2><div id=toks></div>"
            "<p><label><input type=checkbox id=linked> chỉ hiện ví có liên kết tới ví dev</label> · <b id=cnt></b></p>"
            "<h2>2. Ví cùng nắm nhiều đồng</h2><div id=tbl></div>"
            "<h2>3. Ví dev mà các ví chung nối tới</h2><div id=devs></div>"
            "<h2>4. Ví cấp tiền chung (cấp SOL cho holder của nhiều đồng)</h2><div id=fund></div>"
            "<p class=muted>Không tính ví pool / sàn / chương trình (cột loai_tru). '#5 · 1.2%' = hạng 5, nắm 1,2% tổng cung. "
            "Liên kết lấy từ file quét holder (cột lien_ket, vi_dev, hop, do_manh).</p>"
            f"<script id=data type='application/json'>{payload}</script><script>{JS}</script></main></body></html>")


def _match(tokens: list[dict], cas: list[str]) -> list[str]:
    sel = []
    for ca in cas:
        ca = ca.strip()
        if not ca:
            continue
        for t in tokens:
            if ca in (t["mint"], t["sym"]) or (len(ca) >= 4 and t["mint"].startswith(ca)) or ca.lower() == t["sym"].lower():
                sel.append(str(t["i"]))
    return sorted(set(sel), key=int)


def write_compare(out_dir: Path, cas: list[str] | None = None, remember: bool = True) -> tuple[Path, dict]:
    """cas = danh sách CA / ký hiệu được chọn sẵn (None -> dùng lựa chọn lần trước; rỗng -> chọn tất cả)."""
    out_dir = Path(out_dir)
    data = build_compare(latest_scans(out_dir))
    chf = out_dir / CHOICE
    if cas is None:
        try:
            cas = json.loads(chf.read_text(encoding="utf-8")).get("cas") or []
        except Exception:  # noqa: BLE001
            cas = []
    elif remember:
        out_dir.mkdir(parents=True, exist_ok=True)
        chf.write_text(json.dumps({"cas": cas}, ensure_ascii=False), encoding="utf-8")
    data["selected"] = _match(data["tokens"], cas)
    data["missing"] = [c for c in cas if c.strip() and not _match(data["tokens"], [c])]
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / PAGE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(render(data, datetime.now(TZ).strftime("%d/%m/%Y %H:%M")), encoding="utf-8")
    from .alerts import safe_replace
    return safe_replace(tmp, p), data
