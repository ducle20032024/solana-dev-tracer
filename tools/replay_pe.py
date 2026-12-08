"""v20.9 (P2 bước A): PHÁT LẠI Helius Parsed Events (PE) trên giao dịch ĐÃ CÓ trong bộ nhớ laptop để đo độ khớp tín hiệu
cảnh báo so với đường getTransaction hiện tại. CHỈ ĐO – không bật PE cho bước cảnh báo (mặc định vẫn TẮT, xem bước B).

- Đọc data/cache.db ở chế độ CHỈ ĐỌC (sqlite mode=ro): KHÔNG ghi bộ nhớ, KHÔNG đụng alerts.csv / bảng cảnh báo.
- Lấy tối đa --n chữ ký đã có kết quả phân tích từ getTransaction (alerts / alert_buys / alert_out).
- Gọi PE theo lô ≤ 100 chữ ký, qua bộ giới hạn PE ≤ 1.5 req/s (không nâng được), trần credit --credit-cap (mặc định
  2000, 10 credit / lần gọi) – hết trần thì dừng, giữ phần đã đo.
- So tín hiệu: token_create (mint tạo), early_buy (ví mua token), new_wallet / consolidation / split (chân chuyển SOL
  src -> dst) với dữ liệu getTransaction đã lưu. Xuất CSV khác biệt + tóm tắt độ khớp từng loại.
- Bước B (v20.10+): chỉ bật PE cho cảnh báo khi MỌI loại tín hiệu ĐỎ khớp ≥ 99%.

Không in key. Ví dụ (Windows, trong D:\\dev-tracer, lúc trace.py KHÔNG chạy):
  .venv\\Scripts\\python tools\\replay_pe.py --dry-run            (chỉ đếm chữ ký sẽ dùng, 0 request)
  .venv\\Scripts\\python tools\\replay_pe.py --n 300 --credit-cap 2000
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PE_CREDIT = 10
MAX_RPS = 1.5  # trần cứng của công cụ (không nâng)
RED_SIGNALS = ("token_create", "early_buy")  # loại có dòng theo giao dịch; split_then_buy (đỏ) đo qua chân chuyển SOL
SOL_KINDS = ("new_wallet", "consolidation", "split")
PUMPFUN = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
WSOL = "So11111111111111111111111111111111111111112"
COLS = ["chu_ky", "tin_hieu", "vi", "token_mint", "dich", "getTransaction", "parsed_events", "khop", "ly_do"]


def open_ro(db: Path) -> sqlite3.Connection:
    """Mở bộ nhớ CHỈ ĐỌC (ghi sẽ lỗi ngay ở tầng sqlite)."""
    return sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)


def _has(conn, table: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def reference(conn, n: int) -> dict:
    """{chữ ký: {'time', 'creates': {mint}, 'buys': {(ví, mint)}, 'outs': {(src, dst): sol}, 'signals': {loại}}}
    từ dữ liệu getTransaction đã lưu. Ưu tiên chữ ký có tín hiệu ĐỎ, mới trước."""
    ref: dict = {}

    def g(sig, t=None):
        r = ref.setdefault(sig, {"time": None, "creates": set(), "buys": set(), "outs": {}, "signals": set()})
        if t and not r["time"]:
            r["time"] = int(t)
        return r
    if _has(conn, "alerts"):
        for key, row in conn.execute("SELECT key, row FROM alerts"):
            parts = (key or "").split("|")
            if len(parts) < 2 or not parts[0] or parts[0] in ("strong", "botbuy", "split_then_buy"):
                continue
            try:
                d = json.loads(row)
            except ValueError:
                continue
            sig, kind = parts[0], parts[1]
            r = g(sig, d.get("ts"))
            r["signals"].add(kind)
            if kind == "token_create" and len(parts) > 2:
                r["creates"].add(parts[2])
    if _has(conn, "alert_buys"):
        for w, m, sig, t in conn.execute("SELECT wallet, mint, sig, time FROM alert_buys WHERE sig IS NOT NULL AND sig<>''"):
            g(sig, t)["buys"].add((w, m))
    if _has(conn, "alert_out"):
        for sig, src, dst, sol, t in conn.execute("SELECT sig, src, dst, sol, time FROM alert_out"):
            g(sig, t)["outs"][(src, dst)] = float(sol or 0)
    # thứ tự: có tín hiệu đỏ -> có cảnh báo -> có mua -> có chân SOL; mới trước
    def rank(kv):
        s, r = kv
        red = bool(r["signals"] & set(RED_SIGNALS)) or bool(r["creates"])
        return (not red, not r["signals"], not r["buys"], not r["outs"], -(r["time"] or 0), s)
    return dict(sorted(ref.items(), key=rank)[:max(0, int(n))])


def pe_facts(item: dict) -> dict | None:
    """1 kết quả PE -> {'time', 'creates', 'buys_by': {ví: {mint}}, 'outs': {(src, dst): sol}}; None nếu PE không giải mã."""
    if not isinstance(item, dict) or item.get("parserStatus") != "OK" or not isinstance(item.get("parsed"), dict):
        return None
    ps = item["parsed"]
    out = {"time": ps.get("blockTime"), "creates": set(), "buys_by": {}, "outs": {}}
    if str(ps.get("transactionStatus") or "").upper() == "ERROR" or ps.get("error"):
        out["failed"] = True
        return out
    spent: dict = {}
    for t in ps.get("nativeTransfers") or []:
        a, b, amt = t.get("fromUserAccount"), t.get("toUserAccount"), (t.get("amount") or 0) / 1e9
        if a and b and amt > 0:
            out["outs"][(a, b)] = out["outs"].get((a, b), 0.0) + amt
            spent[a] = spent.get(a, 0.0) + amt
    recv: dict = {}
    for t in ps.get("tokenTransfers") or []:
        m, a, b = t.get("mint"), t.get("fromUserAccount"), t.get("toUserAccount")
        if m == WSOL:
            if a:
                spent[a] = spent.get(a, 0.0) + 1e-9
            continue
        if b and m:
            recv.setdefault(b, set()).add(m)
        if not a and m:  # mint-to (không có ví gửi) – thường là lúc tạo token
            out.setdefault("_minted", set()).add(m)
    for w, ms in recv.items():
        if spent.get(w):
            out["buys_by"][w] = set(ms)
    sm = ps.get("summary") or {}
    pdat = sm.get("parsedData") or {}
    typ = (str(sm.get("type") or "") + " " + str(pdat.get("type") or "")).lower()
    names = [(ins.get("programId"), str(ins.get("instructionName") or "").lower())
             for ins in ps.get("instructions") or [] if isinstance(ins, dict)]
    is_create = ("create" in typ and "pool" not in typ) or "token_mint" in typ or any(
        (pid == PUMPFUN and nm.startswith("create")) or nm in ("initializemint", "initializemint2") for pid, nm in names)
    if is_create:
        if pdat.get("mint"):
            out["creates"].add(pdat["mint"])
        out["creates"] |= out.get("_minted", set())
        if not out["creates"]:
            ms = [m for ms_ in recv.values() for m in ms_]
            if ms:
                out["creates"].add(max(set(ms), key=ms.count))
    out.pop("_minted", None)
    return out


def compare(ref: dict, pe: dict, sol_tol: float = 0.01) -> list[dict]:
    """Dòng so sánh cho từng (chữ ký, tín hiệu). khop = 1/0."""
    rows = []
    for sig, r in ref.items():
        f = pe.get(sig)
        miss = "PE không trả kết quả / không giải mã" if f is None else ("PE báo giao dịch lỗi" if f.get("failed") else "")
        for m in sorted(r["creates"]):
            ok = bool(f) and not miss and m in f["creates"]
            rows.append({"chu_ky": sig, "tin_hieu": "token_create", "vi": "", "token_mint": m, "dich": "",
                         "getTransaction": "tạo", "parsed_events": "tạo" if ok else ",".join(sorted((f or {}).get("creates") or [])) or "-",
                         "khop": int(ok), "ly_do": miss or ("" if ok else "PE không thấy mint được tạo")})
        for w, m in sorted(r["buys"]):
            got = ((f or {}).get("buys_by") or {}).get(w, set())
            ok = bool(f) and not miss and m in got
            rows.append({"chu_ky": sig, "tin_hieu": "early_buy", "vi": w, "token_mint": m, "dich": "",
                         "getTransaction": "mua", "parsed_events": "mua" if ok else (",".join(sorted(got)) or "-"),
                         "khop": int(ok), "ly_do": miss or ("" if ok else "PE không thấy ví nhận token + trả SOL")})
        kinds = [k for k in r["signals"] if k in ("new_wallet", "consolidation")] or ["split"]
        for (src, dst), sol in sorted(r["outs"].items()):
            got = ((f or {}).get("outs") or {}).get((src, dst))
            ok = bool(f) and not miss and got is not None and abs(got - sol) <= max(1e-6, sol_tol * max(sol, got))
            for k in kinds:
                rows.append({"chu_ky": sig, "tin_hieu": k, "vi": src, "token_mint": "", "dich": dst,
                             "getTransaction": f"{sol:.6g}", "parsed_events": "-" if got is None else f"{got:.6g}",
                             "khop": int(ok), "ly_do": miss or ("" if ok else ("PE thiếu chân SOL" if got is None
                                                                               else "lệch số SOL > 1%"))})
        if f and not miss and r["time"] and f.get("time") and int(f["time"]) != int(r["time"]):
            rows.append({"chu_ky": sig, "tin_hieu": "block_time", "vi": "", "token_mint": "", "dich": "",
                         "getTransaction": r["time"], "parsed_events": f["time"], "khop": 0, "ly_do": "lệch blockTime"})
    return rows


def summarize(rows: list[dict]) -> dict:
    out: dict = {}
    for r in rows:
        x = out.setdefault(r["tin_hieu"], {"n": 0, "ok": 0})
        x["n"] += 1
        x["ok"] += int(r["khop"])
    for x in out.values():
        x["pct"] = 100.0 * x["ok"] / x["n"] if x["n"] else 0.0
    return out


def gate(summary: dict, need_pct: float = 99.0) -> tuple[bool, str]:
    """Điều kiện bật bước B: mọi loại ĐỎ (token_create, early_buy, split) có dữ liệu và khớp ≥ need_pct%."""
    reds = [k for k in ("token_create", "early_buy", "split") if k in summary]
    if not reds:
        return False, "chưa có tín hiệu đỏ nào để đo"
    bad = [f"{k} {summary[k]['pct']:.1f}%" for k in reds if summary[k]["pct"] < need_pct]
    return (not bad), ("đạt" if not bad else "chưa đạt: " + ", ".join(bad))


def replay(conn, rpc, n: int = 300, credit_cap: float = 2000, log=print, rps: float = MAX_RPS, limiter=None) -> dict:
    """Chạy phát lại. `rpc` cần parsed_events_transactions(sigs) (SolanaRpc thật hoặc giả trong test).
    KHÔNG ghi gì vào conn. Trả về {'ref', 'pe', 'rows', 'summary', 'calls', 'credits', 'stopped'}."""
    from tracer.rpc import RateLimiter, RunStop
    ref = reference(conn, n)
    sigs = list(ref)
    lim = limiter or RateLimiter(min(MAX_RPS, float(rps or MAX_RPS)))
    if hasattr(rpc, "_pe_limiter"):
        rpc._pe_limiter = lim  # bộ giới hạn của công cụ (≤ 1.5/s) – thay bộ chung của tiến trình
    pe, calls, credits, stopped = {}, 0, 0.0, ""
    c0 = float(getattr(rpc, "pe_credits", 0) or 0)
    for i in range(0, len(sigs), 100):
        if credits + PE_CREDIT > float(credit_cap):
            stopped = f"chạm trần credit {credit_cap:g}"
            break
        chunk = sigs[i:i + 100]
        if not hasattr(rpc, "_pe_limiter"):
            lim.wait()
        try:
            res = rpc.parsed_events_transactions(chunk)
        except RunStop:  # quỹ credit cứng của client (set_credit_budget) – dừng, giữ phần đã đo
            stopped = f"chạm trần credit {credit_cap:g}"
            break
        calls += 1
        # credit thật theo client (lần thử lại do 5xx cũng tính); client giả không đếm -> 10 / lần gọi
        credits = (float(getattr(rpc, "pe_credits", 0) or 0) - c0) if hasattr(rpc, "pe_credits") else credits + PE_CREDIT
        if res is None:
            stopped = "PE không dùng được / lỗi"
            break
        same = len(res) == len(chunk)
        for k, it in enumerate(res):
            sig = (it or {}).get("signature") or (chunk[k] if same else None)
            if sig in ref:
                pe[sig] = pe_facts(it)
        log(f"  … PE {min(i + 100, len(sigs))}/{len(sigs)} chữ ký · {calls} request · ≈{credits:.0f} credit")
    done = {s: ref[s] for s in sigs if s in pe}
    rows = compare(done, pe)
    return {"ref": ref, "pe": pe, "rows": rows, "summary": summarize(rows), "calls": calls, "credits": credits,
            "stopped": stopped}


def write_csv(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            if not r["khop"]:
                w.writerow(r)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phát lại Parsed Events trên giao dịch đã có trong bộ nhớ (chỉ đo, chỉ đọc)")
    ap.add_argument("--db", default=str(ROOT / "data" / "cache.db"))
    ap.add_argument("--n", type=int, default=300, help="số chữ ký tối đa (mặc định 300)")
    ap.add_argument("--credit-cap", type=float, default=2000, help="trần credit PE (mặc định 2000; 10 credit / lần gọi)")
    ap.add_argument("--rps", type=float, default=MAX_RPS, help=f"tốc độ PE (tối đa {MAX_RPS}, không nâng được)")
    ap.add_argument("--out", default="", help="CSV khác biệt (mặc định output/pe_replay_<giờ>.csv)")
    ap.add_argument("--dry-run", action="store_true", help="chỉ đếm chữ ký sẽ dùng, không gọi mạng")
    a = ap.parse_args(argv)
    db = Path(a.db)
    if not db.exists():
        print(f"[!] Không thấy bộ nhớ {db}")
        return 2
    conn = open_ro(db)
    try:
        if a.dry_run:
            ref = reference(conn, a.n)
            kinds = summarize([{"tin_hieu": k, "khop": 0} for r in ref.values()
                               for k in (["token_create"] * len(r["creates"]) + ["early_buy"] * len(r["buys"])
                                         + ["sol"] * len(r["outs"]))])
            calls = math.ceil(len(ref) / 100)
            print(f"Chỉ xem: {len(ref)} chữ ký · {calls} lần gọi PE ≈{calls * PE_CREDIT} credit (trần {a.credit_cap:g}) · "
                  + ", ".join(f"{k} {v['n']}" for k, v in kinds.items()))
            return 0
        from tracer.config import load_rpc_chain
        from tracer.rpc import SolanaRpc, set_credit_budget
        rpc = SolanaRpc(load_rpc_chain())
        set_credit_budget(a.credit_cap, "phát lại PE")  # chặn cứng trong client (kể cả lần thử lại)
        if not getattr(rpc, "parsed_events_available", lambda: False)():
            print("[!] Không có key Helius / Parsed Events không dùng được – dừng (0 credit)")
            return 2
        t0 = time.time()
        r = replay(conn, rpc, a.n, a.credit_cap, rps=a.rps)
        out = Path(a.out) if a.out else ROOT / "output" / f"pe_replay_{datetime.now():%Y%m%d_%H%M}.csv"
        write_csv(out, r["rows"])
        dt = max(1e-9, time.time() - t0)
        print(f"PE: {r['calls']} request · {dt / 60:.1f} phút · TB {r['calls'] / dt:.2f}/s · ≈{r['credits']:.0f} credit"
              + (f" · dừng: {r['stopped']}" if r["stopped"] else ""))
        for k, v in sorted(r["summary"].items()):
            print(f"  {k}: khớp {v['ok']}/{v['n']} ({v['pct']:.1f}%)")
        ok, why = gate(r["summary"])
        print(f"Điều kiện bật PE cho bước cảnh báo (mọi tín hiệu ĐỎ ≥ 99%): {why}. PE cho cảnh báo vẫn TẮT (bước B).")
        print(f"Khác biệt: {out}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
