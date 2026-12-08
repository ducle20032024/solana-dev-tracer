#!/usr/bin/env python3
"""dev-tracer – truy vết dòng tiền nhiều tầng cho ví dev Solana, dừng ở ví sàn.

Ví dụ:
  python trace.py                         # mỗi ví dev chạy riêng -> output/<ví>/..., rồi gộp tong_hop.html
  python trace.py --merge-only            # chỉ gộp lại output/tong_hop.html + vi_chung.csv
  python trace.py --wallet <địa_chỉ>      # chỉ truy vết 1 ví
  python trace.py --max-depth 4 --direction in --open
  python trace.py --refresh               # bỏ qua bộ nhớ, quét lại từ đầu
  python trace.py --offline               # không gọi RPC, vẽ lại từ dữ liệu đã nhớ
  python trace.py --resume                # đi tiếp hàng đợi còn dở của lần trước (không quét lại từ đầu)

Chỉ ĐỌC dữ liệu blockchain. Không ký, không gửi giao dịch, không dùng private key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import threading
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from tracer.cache import Cache
from tracer.db import open_db
from tracer.fileutil import atomic_write_text
from tracer.config import DATA_DIR, OUTPUT_DIR, ROOT, load_rpc_chain
from tracer.engine import STOP_REASONS, GraphBuilder, Params
from tracer.fetcher import Fetcher
from tracer.finalize import finalize
from tracer.flags import load_rules, load_watch, seed_rule_hits
from tracer.labels import LabelBook, is_valid_address, load_seeds
from tracer.output import (build_payload, merge_prev_map, hub_rows, seed_dir_name, write_hub_review, write_html,
                           write_reports)
from tracer.rpc import SolanaRpc


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Truy vết dòng tiền ví dev Solana (dừng ở ví sàn CEX).")
    ap.add_argument("--wallets", default=str(ROOT / "dev_wallets.json"), help="File danh sách ví dev")
    ap.add_argument("--wallet", action="append", help="Chỉ truy vết ví này (có thể lặp lại)")
    ap.add_argument("--per-seed", dest="per_seed", action="store_true", default=True,
                    help="Mỗi ví dev chạy riêng, bản đồ riêng (mặc định)")
    ap.add_argument("--combined", dest="per_seed", action="store_false",
                    help="Kiểu cũ: một bản đồ chung output/bubblemap.html cho mọi ví dev")
    ap.add_argument("--holders", metavar="MINT", nargs="*", default=[],
                    help="Quét holder token (CA): nối holder với bản đồ ví dev, cụm cùng ví cấp tiền, ai đang gom / xả."
                         " Với --all có thể nhập nhiều CA (cách nhau bằng dấu cách hoặc dấu phẩy)")
    ap.add_argument("--all", action="store_true",
                    help="v18: chạy lần lượt lựa chọn 1 -> 2 -> 3 (mỗi CA trong --holders) -> tạo lại + mở trang chủ."
                         " Bước lỗi / Ctrl+C trong 1 bước -> vẫn chạy bước sau")
    ap.add_argument("--hours", type=float, default=None, help="Cửa sổ gom/xả cho --holders (mặc định 72 giờ = 3 ngày)")
    ap.add_argument("--grok-explain", dest="grok_explain", action="store_true", default=False,
                    help="TUỲ CHỌN (mặc định TẮT): gửi bản tóm tắt gọn dữ liệu on-chain CÔNG KHAI sang xAI (api.x.ai) "
                         "để Grok giải thích bản đồ bằng lời thường. Cần XAI_API_KEY; không gửi nhãn/file/khóa")
    ap.add_argument("--grok-lang", dest="grok_lang", choices=("en", "vi"), default="vi",
                    help="Ngôn ngữ giải thích của --grok-explain: vi (mặc định) hoặc en")
    ap.add_argument("--merge-only", action="store_true",
                    help="Không truy vết, chỉ gộp các output/<ví>/data.json -> tong_hop.html + vi_chung.csv")
    ap.add_argument("--max-depth", default="all",
                    help="Số tầng tối đa. 'all' hoặc 0 = không giới hạn (mặc định)")
    ap.add_argument("--max-nodes", type=int, default=1500, help="Giới hạn mềm: số ví tối đa MỖI ví dev (mặc định 1500)")
    ap.add_argument("--total-budget", type=float, default=0,
                    help="Tổng số phút cho cả lượt (bản đồ + cảnh báo). Đặt thì quỹ bản đồ = tổng − thời gian dành cho cảnh báo − 3 phút")
    ap.add_argument("--time-budget", type=float, default=60, help="Giới hạn mềm: số phút MỖI ví dev, như nhau cho mọi ví dev (mặc định 60, 0 = không giới hạn)")
    ap.add_argument("--resume", action="store_true",
                    help="Tiếp tục từ hàng đợi còn dở đã lưu của từng ví dev (ví đã mở rộng dựng lại từ bộ nhớ, không gọi RPC)")
    ap.add_argument("--recheck-reactivated", action="store_true",
                    help="(v20.9.1, mặc định TẮT) bước cảnh báo: kiểm lại 1 lần ≤50 ví có cờ 'Hoạt động lại' 7 ngày qua mà con "
                         "trỏ đã đặt sau ngày hoạt động lại (mỗi ví 1 getSignatures, không đổi con trỏ)")
    ap.add_argument("--alerts", action="store_true",
                    help="Kiểm tra cảnh báo dev ra coin mới (chỉ tải giao dịch mới kể từ lần trước) -> output/alerts.csv")
    ap.add_argument("--menu-choice", default="", help="(run.bat ghi vào output/run_log.csv) 1 = chạy tất cả, 2 = chỉ cảnh báo")
    ap.add_argument("--service-tx-per-day", type=float, default=None,
                    help="Ví > X giao dịch/ngày -> 'DỊCH VỤ (nghi)', dừng nhánh (mặc định flag_rules.json services.min_tx_per_day = 2000, 0 = tắt)")
    ap.add_argument("--hub-tx-per-day", type=float, default=200,
                    help="Hub = > X giao dịch/ngày VÀ > --hub-counterparties đối tác (mặc định 200)")
    ap.add_argument("--hub-counterparties", type=int, default=40, help="(mặc định 40)")
    ap.add_argument("--split-min-wallets", type=int, default=None, help="Chia tiền: gửi cho >= N ví (mặc định lấy từ flag_rules.json: 5)")
    ap.add_argument("--split-window-min", type=float, default=None, help="... trong vòng X phút (mặc định 10)")
    ap.add_argument("--split-min-sol", type=float, default=None, help="... mỗi lệnh >= Y SOL (mặc định 0.05)")
    ap.add_argument("--child-min-sol", type=float, default=1.0,
                    help="Nhánh < X SOL: hiện trên bản đồ nhưng không đi tiếp (trừ ví nhận từ cụm chia tiền) (mặc định 1)")
    ap.add_argument("--child-min-sol-near", type=float, default=0.1,
                    help="Ngưỡng nhánh nhỏ cho tầng 1..--near-hops (gần ví dev), mặc định 0.1 SOL")
    ap.add_argument("--near-hops", type=int, default=2)
    ap.add_argument("--max-queue-depth", type=int, default=None, help="Không mở rộng ví sâu hơn N tầng (0 = không giới hạn; mặc định lấy từ flag_rules.json -> depth.max_hops = 12)")
    ap.add_argument("--alert-budget", type=float, default=None, help="Số phút tối đa cho bước cảnh báo (mặc định flag_rules.json -> alerts.alert_time_budget_min = 30)")
    ap.add_argument("--fresh-map", action="store_true", help="Cho phép bản đồ mới nhỏ hơn thay hẳn bản cũ (không gộp)")
    ap.add_argument("--queue-cap", type=int, default=1000,
                    help="Tối đa X ví chờ mỗi ví dev (hàng đợi ưu tiên theo SOL; thừa -> bỏ nhánh ít SOL nhất) (mặc định 1000, 0 = không giới hạn)")
    ap.add_argument("--distributor-links", type=int, default=40, help="PHÂN PHỐI: >= X đối tác + dòng tiền lệch (mặc định 40)")
    ap.add_argument("--distributor-children", type=int, default=10, help="PHÂN PHỐI: chỉ đi tiếp X nhánh nhiều SOL nhất (mặc định 10)")
    ap.add_argument("--direction", choices=["in", "out", "both"], default="both",
                    help="in = ai nạp tiền cho ví; out = tiền đi đâu; both = cả hai (mặc định)")
    ap.add_argument("--min-sol", type=float, default=0.1, help="Bỏ qua đối tác có tổng < X SOL (mặc định 0.1)")
    ap.add_argument("--top", type=int, default=10, help="Tối đa N đối tác lớn nhất mỗi chiều/ví (mặc định 10)")
    ap.add_argument("--max-sigs", type=int, default=1000, help="Ví trung gian: số chữ ký tối đa (mặc định 1000)")
    ap.add_argument("--max-txs", type=int, default=150, help="Ví trung gian: số giao dịch tải chi tiết (mặc định 150)")
    ap.add_argument("--seed-max-sigs-scan", "--seed-max-sigs", dest="seed_max_sigs", type=int, default=10000,
                    help="Ví dev: mỗi lần chạy xét thêm tối đa X chữ ký (quét dần phần cũ hơn qua nhiều lần chạy; mặc định 10000, tối đa 30000)")
    ap.add_argument("--seed-detail-min-sol", type=float, default=0.5,
                    help="Ví dev: chỉ tải chi tiết giao dịch có lệnh chuyển >= X SOL (trừ cụm chia tiền) (mặc định 0.5)")
    ap.add_argument("--seed-max-txs", type=int, default=3000, help="Ví dev: trần số giao dịch tải chi tiết mỗi lần (mặc định 3000)")
    ap.add_argument("--resync-hours", type=float, default=12, help="Ví trung gian: cập nhật lại sau X giờ (mặc định 12)")
    ap.add_argument("--resync-hours-seed", type=float, default=2, help="Ví dev: cập nhật lại sau X giờ (mặc định 2)")
    ap.add_argument("--compare", metavar="CA", nargs="?", const="", default=None,
                    help="v20: tạo trang So sánh nhiều đồng (ví chung giữa các token đã quét holder) + Hồ sơ dev; "
                         "CA cách nhau dấu cách/dấu phẩy, bỏ trống = tất cả (không gọi RPC)")
    ap.add_argument("--index", action="store_true",
                    help="Chỉ tạo lại trang chủ output/index.html (không gọi RPC); thêm --open để mở")
    ap.add_argument("--watch-list", default=str(ROOT / "watch.txt"), help="File ví theo dõi sát (mặc định watch.txt)")
    ap.add_argument("--resync-hours-watch", type=float, default=1, help="Ví theo dõi: cập nhật lại sau X giờ (mặc định 1)")
    ap.add_argument("--flags", default=str(ROOT / "flags.csv"), help="Cờ ghim tay / ghi đè (mặc định flags.csv)")
    ap.add_argument("--flag-rules", default=str(ROOT / "flag_rules.json"), help="Ngưỡng các luật gắn cờ (mặc định flag_rules.json)")
    ap.add_argument("--no-stables", action="store_true", help="Chỉ tính SOL/WSOL, bỏ USDC/USDT")
    ap.add_argument("--sol-price", type=float, default=150.0, help="Giá SOL (USD) để quy đổi USDC/USDT")
    ap.add_argument("--refresh", action="store_true", help="Quét lại từ đầu, bỏ qua bộ nhớ chữ ký")
    ap.add_argument("--offline", action="store_true", help="Không gọi RPC, chỉ dùng dữ liệu đã nhớ")
    ap.add_argument("--rps", type=float, help="Giới hạn số request/giây")
    ap.add_argument("--workers", type=int, help="Số luồng tải song song")
    ap.add_argument("--open", action="store_true", help="Mở bản đồ HTML sau khi chạy xong")
    ap.add_argument("--out", default=str(OUTPUT_DIR), help="Thư mục kết quả")
    ap.add_argument("--log-file", default=None,
                    help="v20.3: ghi bản sao UTF-8 mọi dòng in ra màn hình vào file này (lựa chọn 5 / run.bat tự đặt "
                         "logs\\run_<giờ>.log). Không cần PowerShell Tee nữa")
    ap.add_argument("--no-log-file", action="store_true", help="Không tự ghi file log")
    ap.add_argument("--no-keep-awake", action="store_true", help="v20.3: không giữ máy thức trong lúc chạy")
    ap.add_argument("--pack-results", metavar="ZIP", nargs="?", const="", default=None,
                    help="v20.8: nén kết quả AN TOÀN để gửi (chỉ file cho phép; tự loại .env, *.db, mã nguồn; "
                         "từ chối nếu output có .env). Mặc định: ket_qua_<giờ>.zip cạnh thư mục output (không gọi RPC)")
    a = ap.parse_args(argv)
    a.holders_list = split_cas(a.holders)
    a.holders = a.holders_list[0] if a.holders_list else ""
    if len(a.holders_list) > 1 and not a.all:
        print(f"Lưu ý: nhiều CA chỉ chạy lần lượt với --all; lần này chỉ quét {a.holders}")
    return a


DEFAULT_MAX_HOPS = 12
_UNLIMITED = ("", "0", "none", "null", "unlimited", "all", "-1", "khong gioi han", "không giới hạn")


def effective_max_hops(cli_val, dep: dict) -> tuple[int, str]:
    """v19.1: giới hạn tầng LUÔN áp dụng. Giá trị 'không giới hạn' (0 / null / "unlimited" / -1 ...) trong flag_rules.json cũ
    hoặc --max-queue-depth 0 -> dùng 12, TRỪ KHI flag_rules.json có depth.allow_unlimited = true. Trả về (số tầng, ghi chú)."""
    dep = dep or {}
    allow = dep.get("allow_unlimited") is True or str(dep.get("allow_unlimited", "")).strip().lower() in ("true", "1", "yes", "có")
    raw = cli_val if cli_val is not None else dep.get("max_hops", DEFAULT_MAX_HOPS)
    src = "--max-queue-depth" if cli_val is not None else "flag_rules.json -> depth.max_hops"
    try:
        v = int(float(str(raw).strip())) if str(raw).strip().lower() not in _UNLIMITED else 0
    except (TypeError, ValueError):
        return DEFAULT_MAX_HOPS, f"{src} = {raw!r} không hợp lệ -> dùng {DEFAULT_MAX_HOPS} tầng"
    if v <= 0:
        if allow:
            return 0, "đang tắt giới hạn tầng (depth.allow_unlimited = true) – tốn thời gian và credit hơn nhiều"
        return DEFAULT_MAX_HOPS, (f"{src} = {raw!r} (không giới hạn) -> vẫn dùng {DEFAULT_MAX_HOPS} tầng. "
                                  "Muốn tắt hẳn: thêm \"allow_unlimited\": true vào mục depth")
    return v, ""


def service_max_sol(rules: dict) -> float:
    try:
        return float(((rules or {}).get("services") or {}).get("max_sol_volume", 10000) or 0)
    except (TypeError, ValueError):
        return 10000.0


def split_cas(vals) -> list[str]:
    """'CA1, CA2 CA3' / ['CA1,CA2', 'CA3'] -> ['CA1', 'CA2', 'CA3'] (bỏ trùng, giữ thứ tự, bỏ dấu ngoặc kép)."""
    if isinstance(vals, str):
        vals = [vals]
    out = []
    for v in vals or []:
        for x in re.split(r"[\s,;]+", str(v).replace('"', "").replace("'", "")):
            if x and x not in out:
                out.append(x)
    return out


# ---------------------------------------------------------------- v18: chạy tất cả (lựa chọn 5)
PASS_THROUGH = ("--out", "--wallets", "--watch-list", "--flags", "--flag-rules", "--rps", "--workers")


def _run_step(cmd: list[str]) -> int:
    """Chạy 1 bước trong tiến trình con. Ctrl+C chỉ dừng bước đó (tiến trình con tự ghi run_log 'bị dừng'), rồi chạy bước sau."""
    import signal
    import subprocess
    old = signal.getsignal(signal.SIGINT)
    # hàm rỗng (không phải SIG_IGN): tiến trình con vẫn nhận Ctrl+C bình thường, tiến trình cha thì không dừng
    signal.signal(signal.SIGINT, lambda *x: None)
    try:
        return subprocess.call(cmd)
    finally:
        signal.signal(signal.SIGINT, old)


STOP_STATUS = {3: "dừng: HẾT CREDIT HELIUS (max usage reached) – đã lưu phần đã xong",
               4: "dừng sớm: dùng RPC dự phòng quá lâu (đã lưu phần đã xong)",
               5: "dừng: hết quỹ credit đặt cho lượt này (đã lưu phần đã xong)"}
STOP_RC = {"no_credit": 3, "backup": 4, "credit_budget": 5}

# ---------------------------------------------------------------- v20: quỹ credit
BUDGET_ENV = "DEV_TRACER_BUDGET_FILE"  # lựa chọn 5: file data/run_budget.json dùng chung giữa các bước (tiến trình con)


def _budget_file():
    f = os.environ.get(BUDGET_ENV)
    return Path(f) if f else None


def _read_budget_file() -> dict:
    f = _budget_file()
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f and f.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def _run_total(rules: dict) -> tuple[float, float]:
    """(quỹ cả lượt, đã dùng ở các bước trước). Không có file chung -> quỹ tính riêng cho tiến trình này."""
    d = _read_budget_file()
    if d:
        return float(d.get("limit") or 0), float(d.get("used") or 0)
    return float((rules.get("budget") or {}).get("run_total_credit") or 0), 0.0


def _proc_credit() -> float:
    from tracer.rpc import credit_total
    return float(credit_total() - RUN.get("cr0", 0))


def _unsynced_credit() -> float:
    """v20.1: credit của tiến trình này CHƯA được cộng vào file quỹ chung (phần đã ghi dồn định kỳ thì không tính lại)."""
    return _proc_credit() - float(RUN.get("budget_synced", 0.0))


def total_left(rules: dict):
    lim, used = _run_total(rules)
    if not lim:
        return None
    return lim - used - (_unsynced_credit() if _budget_file() else _proc_credit())


def set_phase_budget(rules: dict, phase_limit, label: str) -> float:
    """Quỹ cho 1 bước = min(quỹ riêng của bước, phần còn lại của quỹ cả lượt). 0 = không giới hạn.
    Hết quỹ cả lượt -> đặt cờ dừng ngay (bước này không gọi RPC nữa)."""
    from tracer.rpc import BUDGET, STOP, set_credit_budget
    try:
        ph = max(0.0, float(phase_limit or 0))
    except (TypeError, ValueError):
        ph = 0.0
    left = total_left(rules)
    cands = [x for x in (ph,) if x > 0]
    if left is not None:
        cands.append(max(0.0, left))
    if not cands:
        set_credit_budget(0)
        return 0.0
    lim = min(cands)
    lab = label if (ph and lim == ph) else f"cả lượt chạy ({label})"
    set_credit_budget(max(lim, 1.0), lab)
    if lim <= 0:
        BUDGET["limit"] = 1e-9
        STOP["reason"] = "credit_budget"
        print(f"[!] Đã hết quỹ credit cả lượt chạy – bỏ qua {label}.")
    RUN.setdefault("budgets", []).append(f"{label}: {lim:,.0f}")
    return lim


def _note_budget_hit():
    from tracer.rpc import STOP, budget_text
    if STOP["reason"] == "credit_budget":
        RUN["budget_hit"] = True
        t = budget_text()
        if t and t not in RUN.setdefault("budget_notes", []):
            RUN["budget_notes"].append(t)


_BUDGET_LOCK = threading.Lock()


def _sync_used_to_file(final: bool = False) -> None:
    """v20.1: cộng phần credit MỚI dùng (từ lần ghi trước) vào file quỹ chung – gọi định kỳ (mỗi budget.sync_every_credit
    credit, ghi an toàn) và lần cuối khi tiến trình kết thúc. Bị tắt ngang cửa sổ cũng chỉ hụt tối đa 1 đợt."""
    f = _budget_file()
    if not f or RUN.get("budget_saved"):
        return
    with _BUDGET_LOCK:
        try:
            unsynced = _unsynced_credit()
            if unsynced <= 0 and not final:
                return
            d = _read_budget_file() or {"limit": 0, "used": 0}
            d["used"] = round(float(d.get("used") or 0) + max(0.0, unsynced), 1)
            if final:
                from tracer.rpc import enhanced_credit_total, pe_credit_total
                d.setdefault("steps", []).append({"step": getattr(RUN.get("a"), "menu_choice", "") or "",
                                                  "credit": round(_proc_credit(), 1),
                                                  # v20.8: tách đúng Parsed Events / Enhanced thật (trước gộp chung là 'enh')
                                                  "enh": round(enhanced_credit_total() - RUN.get("enh0", 0), 1),
                                                  "pe": round(pe_credit_total() - RUN.get("pe0", 0), 1),
                                                  "dev_credit": RUN.get("dev_credit") or {}})
            atomic_write_text(f, json.dumps(d, ensure_ascii=False))
            RUN["budget_synced"] = float(RUN.get("budget_synced", 0.0)) + max(0.0, unsynced)
            if final:
                RUN["budget_saved"] = True
        except Exception as e:  # noqa: BLE001
            print(f"(không ghi được file quỹ credit: {type(e).__name__})")


def _add_used_to_file():
    """Tiến trình con (lựa chọn 5) cộng credit đã dùng vào file quỹ chung khi kết thúc."""
    _sync_used_to_file(final=True)


def _install_budget_sync(rules: dict) -> None:
    """v20.1: bật ghi dồn quỹ credit định kỳ (chỉ khi đang chạy trong lựa chọn 5 – có file quỹ chung)."""
    from tracer.rpc import set_credit_hook
    if not _budget_file():
        set_credit_hook(None)
        return
    every = float((rules.get("budget") or {}).get("sync_every_credit", 300) or 0)
    set_credit_hook(_sync_used_to_file if every > 0 else None, every)


def _new_budget_file() -> Path:
    """v20.1: file quỹ RIÊNG cho mỗi lượt chạy (pid + giờ) – 2 cửa sổ chạy cùng lúc không ghi đè / xoá file của nhau.
    File cũ bỏ lại (bị tắt ngang) quá 2 ngày thì dọn."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for old in DATA_DIR.glob("run_budget_*.json"):
        try:
            if time.time() - old.stat().st_mtime > 2 * 86400:
                old.unlink()
        except OSError:
            pass
    return DATA_DIR / f"run_budget_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}.json"


def _attach_store(rpc_, rules):
    """v20: kho giao dịch dùng chung giữa các bước (data/run_cache.db) – giao dịch đã tải không tải lại."""
    try:
        from tracer.runcache import attach_store
        return attach_store(rpc_, rules, DATA_DIR / "run_cache.db")
    except Exception:  # noqa: BLE001
        return None


def _step_status(rc: int) -> str:
    return {0: "ok", 130: "bị dừng (Ctrl+C)", 2: "bỏ qua (CA không hợp lệ / offline)", **STOP_STATUS}.get(
        rc, "lỗi" if rc in (1, None) else f"lỗi (mã {rc})")


def _token_summary(out_dir, ar=None):
    """v19: output/alerts_theo_token.csv – gộp cảnh báo theo token (alerts.csv giữ nguyên)."""
    try:
        from tracer.alerts import write_token_summary
        ar = ar or {}
        if (Path(out_dir) / "alerts.csv").exists():
            write_token_summary(Path(out_dir) / "alerts.csv", dust=float(ar.get("dust_sol", 0.05) or 0),
                                show_dust=bool(ar.get("show_dust", False)))
    except Exception as ex:  # noqa: BLE001
        print(f"[!] Không ghi được alerts_theo_token.csv: {ex}")


ALERT_FILES = ("alerts.csv", "alerts_theo_token.csv", "alert_coverage.csv", "watch_list.csv", "run_log.csv")


def check_written(out_dir: Path, since: float) -> list[str]:
    """v19.1: sau bước cảnh báo, kiểm tra các file kết quả THẬT SỰ được cập nhật (đúng thư mục output)."""
    warn = []
    for f in ALERT_FILES:
        p = Path(out_dir) / f
        alt = p.with_name(p.stem + "_moi" + p.suffix)
        if alt.exists() and alt.stat().st_mtime >= since - 1:
            warn.append(f"{f} đang mở (Excel?) -> kết quả mới nằm trong {alt.name}. Đóng file rồi chạy lại.")
        elif not p.exists() or p.stat().st_mtime < since - 1:
            warn.append(f"{f} KHÔNG được cập nhật trong lượt này ({p}) – kiểm tra file có đang mở / đúng thư mục output không")
    return warn


def run_all(a, runner=None) -> int:
    runner = runner or _run_step
    py, me = sys.executable, str(Path(__file__).resolve())
    common = []
    for opt in PASS_THROUGH:
        v = getattr(a, opt[2:].replace("-", "_"))
        if v not in (None, ""):
            common += [opt, str(v)]
    if a.offline:
        common.append("--offline")
    if getattr(a, "grok_explain", False):
        common += ["--grok-explain", "--grok-lang", getattr(a, "grok_lang", "vi")]
    hours = ["--hours", f"{a.hours:g}"] if a.hours else []
    # v19: thứ tự 1 (bản đồ) -> 3 (holder, cập nhật watch.txt) -> 2 (cảnh báo dùng watch.txt mới) -> trang chủ
    steps = [("1 · bản đồ", ["--resume", "--total-budget", f"{a.total_budget or 45:g}", "--menu-choice", "1"])]
    steps += [(f"3 · holder {ca[:4]}…{ca[-4:]}" if len(ca) > 12 else f"3 · holder {ca}", ["--holders", ca, *hours, "--menu-choice", "3"])
              for ca in a.holders_list]
    steps += [("2 · cảnh báo", ["--merge-only", "--alerts", "--menu-choice", "2"]
               + (["--recheck-reactivated"] if getattr(a, "recheck_reactivated", False) else []))]
    print(f"\n▶ Chạy tất cả: {len(steps)} bước" + ("" if a.holders_list else " (không nhập CA -> bỏ qua lựa chọn 3)"))
    res, t_all = [], time.time()
    # v20: quỹ credit cả lượt (flag_rules.json -> budget.run_total_credit) dùng chung cho mọi bước qua 1 file
    try:
        total_lim = float((load_rules(Path(a.flag_rules)).get("budget") or {}).get("run_total_credit") or 0)
    except Exception:  # noqa: BLE001
        total_lim = 0.0
    _pre_run_checks(a, Path(a.out))  # v20.8: trước khi load_rules của các bước con
    try:
        total_lim = float((load_rules(Path(a.flag_rules)).get("budget") or {}).get("run_total_credit") or 0)
    except Exception:  # noqa: BLE001
        pass
    _print_notices()  # v20.3: 1 lần cho cả lượt – các bước con không in lại
    old_notice = os.environ.get(NOTICE_ENV)
    os.environ[NOTICE_ENV] = "1"
    bfile = _new_budget_file()
    old_env = os.environ.get(BUDGET_ENV)
    if total_lim:
        atomic_write_text(bfile, json.dumps({"limit": total_lim, "used": 0, "steps": []}))
        os.environ[BUDGET_ENV] = str(bfile)
        print(f"   Quỹ credit cả lượt: {total_lim:,.0f} (ước tính; hết quỹ -> dừng có kiểm soát, lưu phần đã xong)")
    try:
        return _run_all_steps(a, runner, steps, py, me, common, res, t_all, total_lim, bfile)
    finally:
        if total_lim:
            try:  # file quỹ chỉ dùng trong lượt chạy
                bfile.unlink()
            except OSError:
                pass
            if old_env is None:
                os.environ.pop(BUDGET_ENV, None)
            else:
                os.environ[BUDGET_ENV] = old_env
        if old_notice is None:
            os.environ.pop(NOTICE_ENV, None)


def _budget_steps(bfile) -> list:
    try:
        return list(json.loads(Path(bfile).read_text(encoding="utf-8")).get("steps") or [])
    except Exception:  # noqa: BLE001
        return []


def merge_dev_credit(steps: list, with_pe: bool = False):
    """v20.3: gộp credit theo ví dev của các bước (bản đồ + holder + cảnh báo) -> (dict, tổng Enhanced THẬT).
    v20.8: with_pe=True -> (dict, Enhanced thật, Parsed Events). Bước cũ (trước v20.8, không có 'pe') đã gộp PE vào 'enh'."""
    out: dict = {}
    enh = pe = 0.0
    for st in steps or []:
        if "pe" in st:
            enh += float(st.get("enh") or 0)
            pe += float(st.get("pe") or 0)
        else:
            pe += float(st.get("enh") or 0)
        for k, v in (st.get("dev_credit") or {}).items():
            o = out.setdefault(k, {"map": 0.0, "enh": 0.0, "alerts": 0.0})
            for f in ("map", "enh", "alerts"):
                o[f] += float(v.get(f) or 0)
    return (out, enh, pe) if with_pe else (out, enh)


def prefilter_credit_label(enh: float, pe: float) -> str:
    """v20.8: 'Parsed Events ≈1,630' / 'Enhanced ≈200' / 'Parsed Events ≈1,630 + Enhanced ≈200' – '' nếu cả hai = 0."""
    bits = []
    if pe:
        bits.append(f"Parsed Events ≈{pe:,.0f}")
    if enh:
        bits.append(f"Enhanced ≈{enh:,.0f}")
    return " + ".join(bits)


def _budget_used_file(bfile) -> float:
    try:
        return float(json.loads(Path(bfile).read_text(encoding="utf-8")).get("used") or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _run_all_steps(a, runner, steps, py, me, common, res, t_all, total_lim, bfile) -> int:
    os.environ["DEV_TRACER_IN_ALL"] = "1"  # v20.9.1 (P1-5): bước con không in dòng credit tháng (in 1 lần ở tóm tắt)
    for i, (name, args) in enumerate(steps, 1):
        print(f"\n========== Bước {i}/{len(steps)}: lựa chọn {name} ==========")
        t0 = time.time()
        try:
            rc = runner([py, me, *args, *common])
        except Exception as e:  # noqa: BLE001 – không chạy được tiến trình con -> ghi lỗi, sang bước sau
            print(f"[!] Không chạy được bước {name}: {type(e).__name__}: {e}")
            rc = -1
        res.append((name, _step_status(rc), time.time() - t0))
        if rc == 3:  # hết credit Helius -> các bước sau cũng không chạy được: dừng cả lượt
            for name2, _ in steps[i:]:
                res.append((name2, "bỏ qua: hết credit Helius", 0.0))
            print("\n[!] HẾT CREDIT HELIUS – bỏ qua các bước còn lại. Nạp/đổi key Helius trong .env rồi chạy lại.")
            break
        if total_lim and _budget_used_file(bfile) >= total_lim and i < len(steps):
            for name2, _ in steps[i:]:
                res.append((name2, "bỏ qua: hết quỹ credit lượt chạy", 0.0))
            print(f"\n[!] Đã dùng hết quỹ credit cả lượt (≈{_budget_used_file(bfile):,.0f}/{total_lim:,.0f}) – bỏ qua các bước còn lại. "
                  "Tăng budget.run_total_credit trong flag_rules.json nếu muốn chạy nhiều hơn.")
            break
        if name.startswith("2"):
            for w_ in check_written(Path(a.out), t0):
                print("[!] " + w_)
        print(f"-> Bước {i} ({name}): {res[-1][1]} · {res[-1][2] / 60:.1f} phút")
    out_dir = Path(a.out)
    if a.holders_list:  # v20: trang So sánh nhiều đồng chọn sẵn các CA vừa quét
        try:
            from tracer.compare import write_compare
            write_compare(out_dir, a.holders_list)
        except Exception as e:  # noqa: BLE001
            print(f"[!] Không tạo được trang So sánh nhiều đồng: {type(e).__name__}: {e}")
    p = refresh_index(a, open_it=a.open)
    total = time.time() - t_all
    bad = [r for r in res if r[1] != "ok"]
    print("\n================ TÓM TẮT CHẠY TẤT CẢ ================")
    for name, st, dt in res:
        print(f"  {'✔' if st == 'ok' else '✖'} Lựa chọn {name}: {st} · {dt / 60:.1f} phút")
    print(f"  Trang chủ: {'đã tạo lại' if p else 'LỖI'} · tổng {total / 60:.1f} phút")
    if total_lim:
        print(f"  Credit ước tính cả lượt: ≈{_budget_used_file(bfile):,.0f}/{total_lim:,.0f}")
    try:  # v20.9.1 (P1-5)
        from tracer.credit_month import month_line
        _ml = month_line()
        if _ml:
            print(_ml)
    except Exception:  # noqa: BLE001
        pass
    print(f"  Kết quả nằm trong: {out_dir.resolve()}")
    print("  Gửi kết quả: chạy  run.bat --pack-results  (tự nén an toàn: không .env, không *.db, không mã nguồn) – "
          "ĐỪNG nén cả thư mục bằng tay")
    try:  # v20.8: dọn HTML cũ (chuyển vào output/_archive) + nhắc lại cảnh báo .env ở cuối lượt
        from tracer.safety import archive_old_html, env_guard
        _m = (load_rules(Path(a.flag_rules)).get("map") or {})
        archive_old_html(out_dir, int(_m.get("html_keep", 3) or 0), bool(_m.get("html_archive", True)))
        env_guard(out_dir)
    except Exception as e:  # noqa: BLE001
        print(f"[!] Không dọn được HTML cũ: {type(e).__name__}: {e}")
    _mdc = merge_dev_credit(_budget_steps(bfile), with_pe=True) if total_lim else ({}, 0.0, 0.0)
    if _mdc[0]:
        _pl = prefilter_credit_label(_mdc[1], _mdc[2])
        print("  Credit theo ví dev: " + dev_credit_text(_mdc[0]) + (f" · lọc trước cả lượt: {_pl}" if _pl else ""))
    try:
        from tracer.alerts import append_run_log
        append_run_log(out_dir / "run_log.csv", "5", 0, 0, len(bad),
                       "chạy tất cả: " + " | ".join(f"{n}: {st} ({dt / 60:.1f} phút)" for n, st, dt in res),
                       duration_s=total, status="ok" if not bad else f"xong, {len(bad)}/{len(res)} bước không ok",
                       run_id=datetime.now().strftime("%Y%m%d_%H%M%S_all") + str(os.getpid()),
                       extra={"credit_uoc_tinh": f"{_budget_used_file(bfile):.0f}" if total_lim else "",
                              "quy_credit": f"cả lượt: {_budget_used_file(bfile):,.0f}/{total_lim:,.0f}" if total_lim else "",
                              "credit_enhanced": f"{_mdc[1]:.0f}" if _mdc[1] else "",
                              "credit_parsed_events": f"{_mdc[2]:.0f}" if _mdc[2] else "",
                              "credit_theo_dev": dev_credit_text(_mdc[0])})
        if p:  # cập nhật lại phần Tổng quan cho có dòng tóm tắt
            refresh_index(a)
    except Exception as e:  # noqa: BLE001
        print(f"[!] Không ghi được run_log tóm tắt: {e}")
    return 0 if not bad else 1


def _dev_credit_cap(rules: dict, remaining: list, shares: dict, s: str) -> float:
    """v20.1: quỹ credit MỀM cho ví dev `s` = phần quỹ bản đồ còn lại × (phần chia của s / tổng phần chia các ví dev còn chờ).
    Ví dev trước dùng không hết thì phần dư tự chuyển sang ví dev sau. Trả 0 nếu không đặt quỹ."""
    from tracer.rpc import budget_left, set_dev_budget
    left = budget_left()
    if not (rules.get("budget") or {}).get("per_dev_credit", True) or left is None or len(remaining) <= 1:
        set_dev_budget(0)
        return 0.0
    if shares:
        tot = sum(shares.get(x, 0) for x in remaining) or 1.0
        frac = shares.get(s, 0) / tot
    else:
        frac = 1.0 / len(remaining)
    cap = max(50.0, max(0.0, left) * frac)
    set_dev_budget(cap, s)
    return cap


def _atomic_write(path: Path, text: str) -> None:
    """v20: ghi file tạm rồi đổi tên -> tắt cửa sổ / hết credit giữa lúc ghi không làm hỏng file cũ."""
    from tracer.fileutil import atomic_write_text
    atomic_write_text(path, text)


def _dev_plan(targets, seeds, cache, out_dir, mcfg, pool, reopen_on: bool = False) -> dict:
    """v20: tỉ lệ thời gian bản đồ cho từng ví dev (ví dev đã quét xong -> phần nhỏ; còn dở -> theo cảnh báo gần đây).
    v20.9 (N3): reopen_on (--resume, mở lại frontier bật) -> dev 'đã xong' nhưng data.json còn frontier đóng băng
    (time_budget / node_cap / queue_cap) > 0 ví được coi là CHƯA xong (sẽ có hàng đợi mở lại)."""
    try:
        from tracer.plan import dev_activity, group_time_plan, plan_text
        from tracer.groups import groups_text, load_groups
        grp = RUN.get("groups") or load_groups(out_dir, RUN.get("rules"), list(seeds))
        RUN["groups"] = grp
        gt = groups_text(grp, seeds)
        if gt:
            print("Nhóm ví dev (nối nhau ≤ 1 bước và chung > 30% ví – cảnh báo/thời gian/ví chung tính 1 lần cho nhóm): " + gt)
        act = dev_activity(out_dir / "alerts.csv", {s: seeds.get(s) or {} for s in targets},
                           float(mcfg.get("activity_days", 3) or 0), groups=grp)
        done = {}
        for s in targets:
            st = cache.get_bfs_state(s)
            if st:
                done[s] = bool(st.get("complete")) or not st.get("queue")
            else:  # không còn trạng thái dở: đã quét xong nếu bản đồ lần trước ghi 'complete'
                p = out_dir / seed_dir_name(seeds[s]["label"], s) / "data.json"
                try:
                    inf = json.loads(p.read_text(encoding="utf-8"))["meta"]["seed_info"] if p.exists() else {}
                except Exception:  # noqa: BLE001
                    inf = {}
                done[s] = bool(inf.get("complete")) and not inf.get("queued")
            if done[s] and reopen_on:  # v20.9 (N3)
                n_fr = frozen_count(out_dir / seed_dir_name(seeds[s]["label"], s) / "data.json", s, st)
                if n_fr:
                    done[s] = False
                    RUN.setdefault("plan_reopen", {})[s] = n_fr
        plan = group_time_plan(targets, act, done, mcfg, grp)
        txt = plan_text(plan, seeds, act, done, pool, grp)
        _pr = {k_: v_ for k_, v_ in (RUN.get("plan_reopen") or {}).items() if k_ in targets}
        if _pr:  # v20.9 (N3)
            txt += " · frontier mở lại -> tính là CHƯA xong: " + ", ".join(
                f"{(seeds.get(k_) or {}).get('label') or k_[:4] + '…'} {v_} ví" for k_, v_ in _pr.items())
        print("Chia thời gian bản đồ theo mức hoạt động: " + txt)
        RUN["plan"] = txt
        return plan
    except Exception as e:  # noqa: BLE001
        print(f"(không lập được kế hoạch chia thời gian: {type(e).__name__} – chia đều như cũ)")
        return {}


def _sol_totals(cache, seed):
    tin = tout = 0.0
    for t in cache.transfers_for(seed):
        if t.asset != "SOL":
            continue
        if t.dst == seed and t.src != seed:
            tin += t.amount
        elif t.src == seed and t.dst != seed:
            tout += t.amount
    return round(tin, 4), round(tout, 4)


def _print_seed_summary(payload, info):
    ds = payload["meta"]["depth_stats"]
    st = "ĐÃ QUÉT HẾT" if info["fully_scanned"] else f"CHƯA QUÉT HẾT ({info['why_incomplete']})"
    print(f"    {payload['meta']['n_nodes']} ví · {payload['meta']['n_edges']} cạnh · tầng sâu nhất {ds['max_depth_reached']} · "
          f"chia tiền {info['n_splits']} cụm · {st} · {info['elapsed_s']:.0f}s")
    print("    Số ví theo tầng: " + ", ".join(f"{k}: {v}" for k, v in ds["nodes_per_depth"].items()))
    print("    Lý do dừng: " + (", ".join(f"{STOP_REASONS.get(k, k)}: {v}" for k, v in ds["stop_reasons"].items()) or "-"))
    hits = payload["cex_hits"].get(info["address"], [])
    from tracer.output import cex_hit_text
    print("    Ví sàn (theo từng lệnh chuyển, gần ví dev trước): "
          + ("; ".join(cex_hit_text(h) for h in hits[:6]) + (f"; … +{len(hits) - 6}" if len(hits) > 6 else "") or "chưa gặp"))


RUN: dict = {}  # trạng thái lượt chạy hiện tại (cho run_log 'đang chạy' / chốt ở finally)


def _requests():
    from tracer.rpc import credit_total, request_totals
    n, enh = request_totals()
    n0, e0 = RUN.get("req0", (0, 0))
    n, enh = n - n0, enh - e0
    cr = credit_total() - RUN.get("cr0", 0)
    from tracer.rpc import rpc_summary
    return (f"{n}" + (f" (enhanced {enh})" if enh else "") + (f" · ≈{cr:.0f} credit" if cr and cr != n else "")
            + (f" · {rpc_summary()}" if n else ""))


def _coverage(st) -> tuple[str, str]:
    """(vi_da_kiem_tra, dung_tai) từ trạng thái bước cảnh báo + bản đồ."""
    chk = st.get("checked_total")
    checked = f"{chk[0]}/{chk[1]}" if chk else ""
    stop = []
    if st.get("stopped_at"):
        stop.append(f"cảnh báo: ví {st['stopped_at']}")
    if RUN.get("seed_now"):
        stop.append(f"bản đồ: {RUN['seed_now']}")
    return checked, " · ".join(stop)


def coverage_line(checked, total, stopped_at=None, remaining=0, interrupted=False, skipped_age=0, rpc_stop="") -> str:
    pct = 100.0 * checked / total if total else 100.0
    s = f"    Độ phủ cảnh báo: đã kiểm tra {checked}/{total} ví ({pct:.0f}%)"
    if stopped_at and rpc_stop:
        from tracer.rpc import stop_reason_vi
        why = stop_reason_vi(rpc_stop) if rpc_stop in ("no_credit", "credit_budget") else "dùng RPC dự phòng quá lâu"
        s += (f" · dừng sớm vì {why} tại ví {stopped_at} – còn {remaining} ví, lần sau kiểm tra tiếp từ đó")
    elif stopped_at:
        s += (f" · {'bị dừng' if interrupted else 'hết giờ'} tại ví {stopped_at} – còn {remaining} ví, "
              "lần sau kiểm tra tiếp từ đó (ví dev kiểm tra trước, rồi ví vừa có cảnh báo, rồi xoay vòng)")
    elif checked >= total:
        s += " · đủ hết danh sách theo dõi"
    if skipped_age:
        s += f" · bỏ tra tuổi {skipped_age} token của bot bắn tỉa"
    return s + f" · tổng request lượt này: {_requests()}"


def _log_row(status, note=None, final=False):
    """Ghi/cập nhật dòng run_log của lượt này (an toàn: không bao giờ làm hỏng lượt chạy)."""
    if not RUN.get("a"):
        return
    try:
        from tracer.alerts import append_run_log
        a, st = RUN["a"], RUN.get("alert_state") or {}
        checked, stopped = _coverage(st)
        append_run_log(RUN["out_dir"] / "run_log.csv", a.menu_choice or "tham số dòng lệnh",
                       st.get("n_watch") or RUN.get("n_map", 0),
                       # v20.8: số dòng MỚI thật trong alerts.csv (trước: số phát hiện trong lượt, gồm cả cảnh báo phát lại)
                       (st["acc"]["added"] if (st.get("acc") or {}).get("added") is not None else len(st.get("new") or [])),
                       len(st.get("errors") or []) + RUN.get("extra_errors", 0),
                       note if note is not None else RUN.get("note", ""),
                       duration_s=time.time() - RUN["t0"], per_seed=RUN.get("per_seed", ""),
                       alerts_s=st.get("elapsed_s"), status=status, checked=checked, stopped_at=stopped,
                       requests_n=_requests(), run_id=RUN["run_id"], extra=_log_extra(st))
        if final:
            RUN["logged"] = True
    except Exception as e:  # noqa: BLE001
        print(f"(không ghi được run_log.csv: {type(e).__name__})")


FROZEN_REASONS = ("time_budget", "node_cap", "queue_cap")  # v20.8.1 (L2): ví bị cắt khỏi hàng đợi đầy cũng mở lại


def frozen_frontier(data_json: Path, seed: str, resume: dict | None, cap: int = 2000) -> tuple[list, int]:
    """v20.8 (F1): ví trong bản đồ đã lưu dừng vì hết giờ / chạm trần (stop_reason time_budget / node_cap), chưa mở rộng
    và không nằm trong trạng thái resume -> [(ví, tầng, SOL vào+ra)] xếp nhiều SOL trước (tối đa cap) + số ví còn lại.
    cap <= 0 -> tắt."""
    if cap <= 0 or not data_json.exists():
        return [], 0
    try:
        d = json.loads(data_json.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return [], 0
    # v20.9.1 (B1): bỏ qua ví đã mở rộng + ví SẼ được nạp lại từ hàng đợi resume (engine giờ nạp lại hàng đợi này)
    from tracer.engine import resume_queue_items
    skip = set((resume or {}).get("expanded") or ()) | {q[0] for q in resume_queue_items(resume, seed)}
    out = []
    for n in d.get("nodes") or []:
        a_ = n.get("id")
        if (not a_ or a_ == seed or a_ in skip or n.get("stop_reason") not in FROZEN_REASONS
                or n.get("type") in ("cex", "stop", "seed") or n.get("expanded")):
            continue
        dep = (n.get("depth_by_seed") or {}).get(seed, n.get("depth") or 1)
        out.append((a_, max(1, int(dep or 1)), float(n.get("vol_in") or 0) + float(n.get("vol_out") or 0)))
    out.sort(key=lambda x: (-x[2], x[1], x[0]))
    return out[:cap], max(0, len(out) - cap)


def frozen_count(data_json: Path, seed: str, resume: dict | None = None) -> int:
    """v20.9 (N3): số ví frontier đóng băng (sẽ được mở lại với --resume) – chỉ đọc data.json."""
    got, left = frozen_frontier(data_json, seed, resume, cap=10 ** 9)
    return len(got) + left


def _prune_protect(out_dir: Path) -> set:
    """v20.7 (e): ví không bao giờ bị bỏ khỏi bản đồ: watch_list.csv, ví trong alerts.csv, cờ đỏ/cam flags_current.csv."""
    import csv as _csv
    out: set = set()
    for name, col, cond in (("watch_list.csv", "vi", None), ("alerts.csv", "vi", None),
                            ("flags_current.csv", "address", ("level", ("red", "orange")))):
        f = out_dir / name
        if not f.exists():
            continue
        try:
            for r in _csv.DictReader(f.read_text(encoding="utf-8-sig").splitlines()):
                if cond and r.get(cond[0]) not in cond[1]:
                    continue
                if r.get(col):
                    out.add(r[col].strip())
        except Exception:  # noqa: BLE001
            continue
    return out


def _write_suggested_devs(path: Path, sugg: list, wallets_file: Path) -> None:
    """v20.7: ví dev ỨNG VIÊN (vd. ví tạo token của máy tạo coin) – chỉ ghi + in gợi ý, KHÔNG tự thêm vào dev_wallets."""
    import csv as _csv
    import io as _io
    try:
        cur = set(load_seeds(wallets_file))
    except Exception:  # noqa: BLE001
        cur = set()
    rows = [x for x in sugg if x["address"] not in cur]
    if not rows:
        return
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["vi", "ly_do", "vi_gui", "so_token_tao", "solscan"])
    for x in rows:
        w.writerow([x["address"], x["reason"], x["sender"], x["n_created"], f"https://solscan.io/account/{x['address']}"])
        print(f"  💡 Gợi ý ví dev: {x['address']} – {x['reason']}. KHÔNG tự thêm: muốn theo dõi như ví dev thì "
              f"thêm vào {wallets_file.name}")
    _atomic_write(path, "\ufeff" + buf.getvalue())


def _save_pruned(path: Path, pruned: list, edges: list | None = None, run_id: str | None = None) -> None:
    """v20.7 (f): ví bị bỏ khỏi bản đồ được GHI LẠI (hợp theo địa chỉ) – khôi phục bằng tools/restore_maps.py."""
    try:
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:  # noqa: BLE001
        old = {}
    nodes = {n["id"]: n for n in (old.get("nodes") or []) if isinstance(n, dict) and n.get("id")}
    for n in pruned:
        nodes[n["id"]] = n
    # v20.7.1: giữ cả cạnh (hợp theo (từ, tới)) -> ví khôi phục từ file này vẫn nối với bản đồ
    eds = {(e.get("from"), e.get("to")): e for e in (old.get("edges") or []) if isinstance(e, dict)}
    for e in edges or []:
        eds[(e.get("from"), e.get("to"))] = e
    # v20.8: LUÔN ghi (kể cả 0 ví bị bỏ) + run_id + số ví bỏ lượt này -> kiểm tra được 'không bỏ ví nào'
    _atomic_write(path, json.dumps({"note": "ví đã bị bỏ khỏi bản đồ (prev_keep_runs) – khôi phục: tools/restore_maps.py",
                                    "run_id": run_id or RUN.get("run_id") or "", "pruned_this_run": len(pruned),
                                    "nodes": list(nodes.values()), "edges": list(eds.values())}, ensure_ascii=False))
    if pruned:
        print(f"    {len(pruned)} ví cũ bỏ khỏi bản đồ đã được ghi vào {path.name} (không mất)")


def _log_extra(st) -> dict:
    """v20: cột mới của run_log – con trỏ từng nhóm, credit ước tính, thử lại theo mã lỗi, quỹ credit."""
    from tracer.alerts import _rot_from_txt
    from tracer.rpc import budget_text, retry_summary
    cov = st.get("coverage") or {}
    cr = _proc_credit()
    from tracer.rpc import enhanced_credit_total, pe_credit_total
    enh = enhanced_credit_total() - RUN.get("enh0", 0)
    pe = pe_credit_total() - RUN.get("pe0", 0)
    return {"con_tro_uu_tien": cov.get("pri_cursor", ""), "con_tro_xoay_vong": cov.get("rot_cursor", ""),
            "xoay_vong_tu_vi_tri": _rot_from_txt(cov) if cov else "", "credit_uoc_tinh": f"{cr:.0f}" if cr else "",
            "thu_lai_chi_tiet": retry_summary(),
            "quy_credit": " · ".join(RUN.get("budget_notes") or []) or budget_text(),
            "credit_enhanced": f"{enh:.0f}" if enh else "", "credit_parsed_events": f"{pe:.0f}" if pe else "",
            "credit_theo_dev": dev_credit_text(RUN.get("dev_credit")),
            "canh_bao_loc_truoc": " | ".join(f"{k}: {v}" for k, v in (RUN.get("prefilter_warn") or {}).items()),
            # v20.8 (review 3): chi tiết đếm cảnh báo
            "phat_hien_trong_luot": str(len(st.get("new") or [])) if st.get("ran") else "",
            "toc_do_do": _rate_txt(), "pe_do": _pe_txt(),
            "canh_bao_chi_tiet": (lambda c: f"mới {c.get('added', 0)} · cập nhật {c.get('grown', 0)} · giao dịch mới "
                                  f"{c.get('new_tx', 0)} (gộp {c.get('merged_tx', 0)}) · phát lại {c.get('re_seen', 0)}"
                                  + (f" · nâng MẠNH {c.get('strong_up', 0)}" if c.get('strong_up') else "")
                                  if c else "")(st.get("acc") or {})}


def _rate_txt() -> str:
    try:
        from tracer.rpc import rate_summary, rpc_total_line
        t_ = rpc_total_line()  # v20.9.1 (P1-1): dòng gộp theo mục ghi kèm vào run_log
        return rate_summary() + (" || " + t_ if t_ else "")
    except Exception:  # noqa: BLE001
        return ""


def _pe_txt() -> str:
    try:
        from tracer.rpc import pe_rate_line
        return pe_rate_line()
    except Exception:  # noqa: BLE001
        return ""


def dev_credit_text(dc: dict | None) -> str:
    """v20.3: 'Dev Token EXAMPLE_B: bản đồ 12,345 (Enhanced 10,300) · cảnh báo 0 | ...' – credit THỰC dùng (ước tính theo
    trọng số credit_weights) chia theo ví dev / nhóm ví dev, tách bản đồ / Enhanced / cảnh báo."""
    parts = []
    for k, v in sorted((dc or {}).items(), key=lambda kv: -(kv[1].get("map", 0) + kv[1].get("alerts", 0))):
        bits = []
        if v.get("map"):
            # v20.8: 'enh' theo ví dev = credit LỌC TRƯỚC (Parsed Events + Enhanced) – trước ghi nhầm 'Enhanced'
            bits.append(f"bản đồ {v['map']:,.0f}" + (f" (lọc trước {v['enh']:,.0f})" if v.get("enh") else ""))
        if v.get("alerts"):
            bits.append(f"cảnh báo {v['alerts']:,.0f}")
        if bits:
            parts.append(f"{k}: " + " · ".join(bits))
    return " | ".join(parts)


def _run_log(a, out_dir, st, n_map=0, note="", extra_errors=0, t0=None, per_seed=""):
    RUN.update(alert_state=st, n_map=n_map, extra_errors=extra_errors, per_seed=per_seed, seed_now="",
               note=(f"bản đồ {n_map} ví · " if n_map else "") + (f"theo dõi {st['n_watch']} ví · " if st.get("ran") else "") + note)
    RUN["pending_status"] = "ok"


def refresh_index(a, open_it: bool = False):
    """v16: tạo lại output/index.html (manifest nhúng sẵn – mở bằng double-click). Lỗi ở đây không làm hỏng lượt chạy."""
    try:
        from tracer.hub import write_index
        p = write_index(Path(a.out), Path(a.wallets))
        print(f"🏠 Trang chủ: {p}")
        if open_it:
            webbrowser.open(p.resolve().as_uri())
        return p
    except Exception as e:  # noqa: BLE001
        print(f"[!] Không tạo được trang chủ index.html: {type(e).__name__}: {e}")
        return None


def run_compare(a) -> int:
    """Lựa chọn 6: trang So sánh nhiều đồng + Hồ sơ dev (chỉ đọc file kết quả đã có, không gọi RPC)."""
    from tracer.compare import PAGE, write_compare
    from tracer.profile import PAGE as PROFILE_PAGE
    out_dir = Path(a.out)
    cas = split_cas(a.compare)
    p, data = write_compare(out_dir, cas)
    toks = data["tokens"]
    sel = data["selected"] or [str(t["i"]) for t in toks]
    print(f"🔀 So sánh nhiều đồng: {len(toks)} token đã quét holder · chọn {len(sel)}: "
          + ", ".join(toks[int(i)]["sym"] for i in sel))
    if data.get("missing"):
        print("[!] Chưa có lần quét holder cho: " + ", ".join(data["missing"]) + " – chạy lựa chọn 3 với CA này trước.")
    if len(toks) < 2:
        print("[!] Cần quét holder ít nhất 2 token (lựa chọn 3) thì mới so sánh được.")
    chosen = [w for w in data["wallets"] if sum(1 for i in sel if i in w["t"]) >= 2]
    print(f"    {len(chosen)} ví cùng nắm ≥ 2 đồng đã chọn · {sum(1 for w in chosen if w['devs'])} ví trong đó nối tới ví dev")
    refresh_index(a)
    print(f"    Trang: {p}\n    Hồ sơ dev: {out_dir / PROFILE_PAGE}")
    if a.open:
        webbrowser.open((out_dir / PAGE).resolve().as_uri())
    return 0


def run_holders(a, out_dir: Path, rules: dict) -> int:
    """Lựa chọn 3: quét holder token (chỉ đọc RPC)."""
    from tracer.alerts import network_from_results
    from tracer.holders import console_summary, scan, write_outputs
    from tracer.merge import load_seed_results
    mint = (a.holders or "").strip()
    if not is_valid_address(mint):
        print(f"Địa chỉ token (CA) không hợp lệ: {mint!r}")
        RUN["note"] = f"CA nhập vào: {mint[:60]!r}"
        RUN["skip_status"] = "bỏ qua: CA không hợp lệ"
        return 2
    net = network_from_results(load_seed_results(out_dir))
    seeds = load_seeds(Path(a.wallets))
    labels = LabelBook.load(DATA_DIR)
    if a.offline:
        print("Quét holder cần RPC (không chạy được ở chế độ offline)")
        RUN["note"] = "quét holder cần RPC"
        RUN["skip_status"] = "bỏ qua: cần RPC (offline)"
        return 2
    rpc_ = SolanaRpc(load_rpc_chain(rps=a.rps, workers=a.workers))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _attach_store(rpc_, rules)
    set_phase_budget(rules, (rules.get("holders") or {}).get("credit_budget", 3000), "quét holder")
    conn = open_db(DATA_DIR / "cache.db")
    print(f"\n🔎 Quét holder token {mint} (bản đồ: {len(net['nodes'])} ví của {len(seeds)} ví dev)")
    try:
        res = scan(rpc_, mint, net, seeds, labels, conn, rules, hours=a.hours)
    finally:
        conn.close()
    from tracer.rpc import STOP
    if STOP["reason"]:  # v19.1c: dừng vì hết credit / RPC dự phòng -> không báo ok
        res["interrupted"] = True
        from tracer.rpc import stop_reason_vi
        print("[!] Quét holder dừng sớm: " + stop_reason_vi() + " – kết quả chưa đủ, chạy lại sau.")
        _note_budget_hit()
    paths = write_outputs(res, out_dir)
    print(console_summary(res, paths))
    if res.get("interrupted"):
        RUN["interrupted"] = True
    hcfg = res.get("cfg") or {}
    if hcfg.get("add_to_watch", True):
        from tracer.flags import update_holder_watch
        from tracer.holders import watch_picks
        picks = watch_picks(res)
        if picks:
            n_w = update_holder_watch(Path(a.watch_list), picks, float(hcfg.get("watch_days", 7)))
            print(f"👀 Thêm/gia hạn {len(picks)} ví vào watch.txt (khối quét holder, tự hết hạn sau {hcfg.get('watch_days', 7):g} ngày;"
                  f" khối đang có {n_w} ví) -> lựa chọn 2 sẽ theo dõi")
    linked = sum(1 for h in res["holders"] if h.get("link"))
    RUN.update(n_map=len(res["holders"]), seed_now="",
               note=(f"holder {res['meta']['symbol'] or mint[:4]} {mint} · {linked} ví nối ví dev · {len(res['clusters'])} cụm · "
                     + "; ".join(f"{(seeds.get(d) or {}).get('label') or d[:4]}: {s['verdict']}" for d, s in res["dev"].items())))
    RUN["alert_state"] = {"checked_total": (res["flows_done"], res["flows_planned"])}
    RUN["pending_status"] = "ok"
    if a.open:
        webbrowser.open(paths["html"].resolve().as_uri())
    return 0


USER_FILES = ["dev_wallets.json", "flags.csv", "watch.txt", "flag_rules.json", "data/custom_labels.json"]


def ensure_user_files(root: Path = ROOT) -> list[str]:
    """File của NGƯỜI DÙNG không nằm trong gói cập nhật (chỉ có *.example). Thiếu -> tạo từ *.example (không bao giờ ghi đè)."""
    made = []
    for rel in USER_FILES:
        p = root / rel
        ex = p.with_name(p.stem + ".example" + p.suffix)
        if not p.exists() and ex.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(ex.read_bytes())
            made.append(rel)
    return made


def _priority_wallets(out_dir: Path) -> set:
    """Ví có cờ đỏ/cam (flags_current.csv) hoặc cảnh báo (alerts.csv) -> ưu tiên trong hàng đợi."""
    import csv as _csv
    out = set()
    for fn, col, ok in (("flags_current.csv", "address", lambda r: r.get("level") in ("red", "orange")),
                        ("alerts.csv", "vi", lambda r: True)):
        p = out_dir / fn
        if p.exists():
            for r in _csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()):
                if ok(r) and r.get(col):
                    out.add(r[col])
    return out


def history_status(pct, reached_end: bool, n_sigs: int = 0):
    """(% hiển thị, đã đủ lịch sử?, lý do). 100% CHỈ khi đã liệt kê tới giao dịch đầu tiên của ví dev;
    chưa tới thì % (tính trên số chữ ký đã biết) bị chặn dưới 100 và ghi rõ 'chưa tới giao dịch đầu tiên'."""
    if reached_end:
        full = pct is None or pct >= 100
        return (100.0 if pct is None else pct), full, ("" if full else
                f"lịch sử ví dev mới quét {pct}% – chạy lại để quét tiếp phần cũ hơn")
    shown = None if pct is None else min(pct, 99.9)
    txt = ("lịch sử ví dev: " + (f"đã quét {shown}% số giao dịch đã liệt kê ({n_sigs:,}), " if shown is not None else "")
           + "chưa tới giao dịch đầu tiên – chạy lại để quét tiếp phần cũ hơn")
    return shown, False, txt


def safe_console() -> None:
    """v15: console Windows cũ (cp1252/cp1258) không in được emoji/tiếng Việt -> UTF-8, ký tự lỗi thay bằng '?' thay vì
    UnicodeEncodeError làm dừng chương trình."""
    import io
    for name in ("stdout", "stderr"):
        st = getattr(sys, name, None)
        if st is None:
            continue
        try:
            st.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            try:
                if getattr(st, "buffer", None) is not None:
                    setattr(sys, name, io.TextIOWrapper(st.buffer, encoding=getattr(st, "encoding", None) or "utf-8",
                                                        errors="replace", line_buffering=True))
            except Exception:  # noqa: BLE001
                pass


NOTICE_ENV = "DEV_TRACER_NOTICES_SHOWN"  # v20.3: lựa chọn 5 in 'Lưu ý' của flag_rules.json 1 lần cho cả lượt


def _print_notices() -> None:
    from tracer.flags import NOTICES
    if os.environ.get(NOTICE_ENV):
        return
    for n_ in dict.fromkeys(NOTICES):
        print("Lưu ý: " + n_)


def _pre_run_checks(a, out_dir: Path) -> None:
    """v20.8: chuyển đổi flag_rules.json cũ (1 lần) + cảnh báo .env trong output + flag_rules.json lạc trong output.
    Trong lựa chọn 5 chỉ tiến trình cha làm (bước con có NOTICE_ENV)."""
    if os.environ.get(NOTICE_ENV):
        return
    from tracer.flags import migrate_rules_file, stray_rules_warning
    try:
        if not os.environ.get("DEV_TRACER_NO_MIGRATE"):  # v20.8.1: pytest không bao giờ chuyển đổi file luật thật
            migrate_rules_file(Path(a.flag_rules))
    except Exception as e:  # noqa: BLE001 – không bao giờ làm hỏng lượt chạy
        print(f"[!] Không chuyển đổi được flag_rules.json: {type(e).__name__}")
    w_ = stray_rules_warning(out_dir, Path(a.flag_rules))
    if w_:
        print("Lưu ý: " + w_)
    try:
        from tracer.safety import env_guard
        env_guard(out_dir)
    except Exception as e:  # noqa: BLE001
        print(f"[!] Không kiểm tra được .env trong output: {type(e).__name__}")


def run_pack(a) -> int:
    from tracer.safety import pack_results
    out_dir = Path(a.out)
    dest = Path(a.pack_results) if a.pack_results else out_dir.resolve().parent / f"ket_qua_{datetime.now():%Y%m%d_%H%M}.zip"
    r = pack_results(out_dir, dest, logs_dir=ROOT / "logs")
    return 0 if r["ok"] else 2


def _grok_explain(a, payload, out_path) -> None:
    """--grok-explain (mặc định tắt): lỗi gì cũng chỉ bỏ qua, không ảnh hưởng bản đồ đã lưu."""
    if not getattr(a, "grok_explain", False):
        return
    try:
        from tracer import grok_explain as ge
        ge.explain_to_file(payload, out_path, getattr(a, "grok_lang", "vi"), ROOT / ".env")
    except Exception as e:  # noqa: BLE001
        print(f"    [Grok] bỏ qua giải thích: {type(e).__name__}")


def _main(argv=None) -> int:
    safe_console()
    a = parse_args(argv)
    t0 = time.time()  # (RUN đã được main() xoá – v15 bỏ lần xoá thứ 2)
    from tracer.rpc import request_totals
    RUN["req0"] = request_totals()
    from tracer.rpc import credit_total, enhanced_credit_total
    RUN["cr0"] = credit_total()
    RUN["enh0"] = enhanced_credit_total()
    from tracer.rpc import pe_credit_total as _pct
    RUN["pe0"] = _pct()
    RUN.update(a=a, t0=t0, out_dir=Path(a.out), run_id=datetime.now().strftime("%Y%m%d_%H%M%S_") + str(os.getpid()),
               alert_state={}, logged=False)
    if a.menu_choice or a.alerts or a.merge_only or a.holders:
        _log_row("đang chạy (chưa kết thúc – nếu còn dòng này: cửa sổ bị đóng / máy tắt giữa chừng)")
    for rel in ensure_user_files():
        print(f"Tạo {rel} từ bản mẫu *.example (lần đầu chạy)")
    out_dir = Path(a.out)
    if a.pack_results is not None:  # v20.8: nén kết quả an toàn, không gọi RPC
        return run_pack(a)
    template = ROOT / "tracer" / "template.html"
    _pre_run_checks(a, out_dir)
    rules = load_rules(Path(a.flag_rules))
    RUN["rules"] = rules
    _print_notices()
    if a.service_tx_per_day is None:
        a.service_tx_per_day = float((rules.get("services") or {}).get("min_tx_per_day", 2000))
    dep_ = rules.get("depth") or {}
    a.max_queue_depth, cap_note = effective_max_hops(a.max_queue_depth, dep_)
    if cap_note:
        print("Lưu ý: " + cap_note)
    a.service_max_sol = service_max_sol(rules)
    from tracer.rpc import set_rpc_policy, set_credit_weights
    set_rpc_policy(rules.get("rpc") or {})
    set_credit_weights(rules.get("credit_weights") or {})  # v20.1
    _install_budget_sync(rules)
    if getattr(a, "alert_budget", None) is not None:
        rules["alerts"] = dict(rules.get("alerts") or {}, alert_time_budget_min=a.alert_budget)
    sp = rules["split"]
    a.split_min_wallets = a.split_min_wallets or int(sp["min_wallets"])
    a.split_window_min = a.split_window_min or float(sp["window_min"])
    a.split_min_sol = a.split_min_sol if a.split_min_sol is not None else float(sp["min_sol"])

    alert_state = {"new": [], "errors": [], "n_watch": 0, "ran": False}
    if a.index:
        return 0 if refresh_index(a, open_it=a.open) else 1
    if a.compare is not None:
        return run_compare(a)
    if a.holders:
        return run_holders(a, out_dir, rules)

    def run_alerts():
        """Bước cảnh báo: dùng bản đồ mới nhất (data.json) + cờ hiện tại để lập danh sách theo dõi."""
        from tracer.alerts import AlertChecker, alert_rules, build_watch, csv_to_rows, creator_checker, fungible_checker, network_from_results, sync_csv
        from tracer.flags import load_manual
        from tracer.merge import load_seed_results
        ar = alert_rules(rules)
        if not ar.get("enabled", True):
            print("Cảnh báo đang tắt (flag_rules.json -> alerts.enabled)")
            return
        results = load_seed_results(out_dir)
        net = network_from_results(results)
        seeds_all = load_seeds(Path(a.wallets))
        labels_ = LabelBook.load(DATA_DIR)
        _wc = open_db(DATA_DIR / "cache.db")
        watch = build_watch(list(seeds_all), out_dir / "flags_current.csv", Path(a.watch_list), load_manual(Path(a.flags)),
                            net, labels_, ar.get("include_split_recipients", True), conn=_wc,
                            recent_days=ar.get("watch_recent_days", 30), drop_snipers=ar.get("watch_drop_snipers", True),
                            sniper_silent_days=float(ar.get("sniper_silent_days", 7) or 0),
                            watch_unlinked=bool(ar.get("watch_unlinked_alert_wallets", False)),
                            keep_red_days=(float(ar.get("keep_red_behind_service_days", 3) or 0)
                                           if ar.get("keep_red_behind_service", True) else 0), bot_ar=ar)
        _wc.close()
        alert_state["n_watch"] = len(watch)
        if a.offline:
            print("Chế độ offline: bỏ qua kiểm tra giao dịch mới (cần RPC) – chỉ đánh giá lại & dọn alerts.csv từ bộ nhớ")
            from tracer.alerts import recent_alerts
            conn = open_db(DATA_DIR / "cache.db")
            cok = creator_checker(conn, net, list(seeds_all), watch)
            pending = list(reversed(recent_alerts(conn, ar.get("alerted_border_days", 7), ar=ar, creator_ok=cok)))
            res = sync_csv(out_dir / "alerts.csv", pending, ar, fungible_checker(conn, None, []), creator_ok=cok)
            _token_summary(out_dir, ar)
            conn.close()
            from tracer.alerts import sync_message
            print(sync_message(res, 0))
            alert_state["checked_total"] = (0, len(watch))
            RUN["alert_state"] = alert_state
            print(coverage_line(0, len(watch)) + " (offline: không kiểm tra ví nào)")
            return
        rpc_ = SolanaRpc(load_rpc_chain(rps=a.rps, workers=a.workers))
        _attach_store(rpc_, rules)
        set_phase_budget(rules, ar.get("credit_budget", 12000), "bước cảnh báo")
        conn = open_db(DATA_DIR / "cache.db")
        print(f"\n🔔 Kiểm tra cảnh báo: {len(watch)} ví theo dõi (ví dev, cờ đỏ/cam, watch.txt, ghim tay, ví nhận từ cụm chia tiền)")
        t_al = time.time()
        chk = AlertChecker(conn, rpc_, ar, net, labels_, seeds_all)
        from tracer.groups import dev_groups, group_label, groups_text
        grp = dev_groups(results, rules.get("groups"), list(seeds_all))  # v20.3: nhóm ví dev
        chk.group_of = grp["of"]
        RUN["groups"] = grp
        from tracer.flags import watch_entries as _we
        # v20.4: không bao giờ xếp bot bắn tỉa: ví ghim tay (flags.csv), watch.txt, alerts.split_bot_exempt
        chk.bot_exempt = (set(load_manual(Path(a.flags))) | set(_we(Path(a.watch_list)))
                          | set(ar.get("split_bot_exempt") or ()))
        if groups_text(grp, seeds_all):
            print("    Nhóm ví dev (cảnh báo 'chia tiền rồi cùng mua' tính 1 lần / nhóm): " + groups_text(grp, seeds_all))
        bud = float(ar.get("alert_time_budget_min") or 0) * 60
        if a.total_budget:
            left = a.total_budget * 60 - (time.time() - t0) - 60
            bud = max(120.0, min(bud, left) if bud else left)
        from tracer.alerts import recent_alerts, write_coverage_log, write_watch_csv, alert_baseline
        _al_base = alert_baseline(out_dir / "alerts.csv")  # v20.9.1 (B2): mốc đếm MỘT lần cho cả bước cảnh báo
        seed_labels = {k: v.get("label", "") for k, v in seeds_all.items()}

        def _save_watch(pri):
            try:  # v19: danh sách theo dõi + lý do
                write_watch_csv(out_dir / "watch_list.csv", watch, pri, seed_labels)
            except Exception as ex:  # noqa: BLE001
                print(f"[!] Không ghi được watch_list.csv: {ex}")

        def _save_all(status_txt):
            """v19.1: LUÔN ghi kết quả bước cảnh báo (kể cả Ctrl+C / lỗi / hết giờ): alerts.csv,
            alerts_theo_token.csv, alert_coverage.csv, watch_list.csv. Trả về kết quả sync_csv."""
            _save_watch(getattr(chk, "priority", set()))
            from tracer.rpc import retry_summary, rpc_summary, stop_reason_vi
            kind = getattr(chk, "stop_kind", "") or "backup"
            cov = dict(getattr(chk, "coverage", {}) or {}, checked=chk.checked, partial=getattr(chk, "partial", 0),
                       status=(("dừng sớm: " + stop_reason_vi(kind)) if getattr(chk, "rpc_stopped", False) else status_txt),
                       rpc=rpc_summary(), credit=f"{_proc_credit():.0f}", retries=retry_summary())
            try:
                write_coverage_log(out_dir / "alert_coverage.csv", cov, chk.run_id)
            except Exception as ex:  # noqa: BLE001
                print(f"[!] Không ghi được alert_coverage.csv: {ex}")
            res_ = None
            try:
                mints = {r["mint"] for r in csv_to_rows(out_dir / "alerts.csv") + chk.new if r["signal"] == "token_create"}
                fung = fungible_checker(conn, rpc_ if status_txt == "xong" else None, mints)
                upd = getattr(chk, "new_updates", [])
                cok = creator_checker(conn, net, list(seeds_all), watch)
                from tracer.alerts import bot_wallets
                bots_ = bot_wallets(conn, ar, exempt=getattr(chk, "bot_exempt", None))
                # + cảnh báo đã lưu trong bộ nhớ nhưng chưa kịp ghi CSV (lần trước bị ngắt) – trùng sẽ tự bỏ
                pending = list(reversed(recent_alerts(conn, ar.get("alerted_border_days", 7), ar=ar, creator_ok=cok,
                                                      bots=bots_)))
                res_ = sync_csv(out_dir / "alerts.csv", pending + list(chk.new) + upd, ar, fung, chk.info, creator_ok=cok,
                                bots=bots_, conn=conn, baseline=_al_base)
            except Exception as ex:  # noqa: BLE001
                print(f"[!] Không ghi được alerts.csv: {type(ex).__name__}: {ex}")
            _token_summary(out_dir, ar)
            return res_

        _save_watch(set(seeds_all))  # ghi ngay danh sách theo dõi (tắt cửa sổ giữa chừng vẫn có file mới)
        last_flush = [time.time()]

        def _progress(i, n):
            if time.time() - last_flush[0] >= float(ar.get("flush_every_min", 5) or 5) * 60:
                last_flush[0] = time.time()
                chk.coverage = {"priority": len(getattr(chk, "priority", ())), "rotation_total": len(getattr(chk, "rot_list", [])) + len(getattr(chk, "rotu_list", [])),
                                "rotation_checked": max(0, i - len(getattr(chk, "priority", ()))), "full_cycle": False,
                                "rotation_from": getattr(chk, "rot_start", None)}
                _save_all("đang chạy (%d/%d ví)" % (i, n))
                alert_state.update(checked_total=(chk.checked, len(watch)), elapsed_s=time.time() - t_al)
                RUN["alert_state"] = alert_state
                _log_row("đang chạy (cảnh báo %d/%d ví)" % (i, n))
        chk.on_progress = _progress
        res, new, done = None, [], "lỗi"
        try:
            new = chk.run(watch, budget_s=bud)
            done = "bị dừng" if getattr(chk, "interrupted", False) else "xong"
            if getattr(a, "recheck_reactivated", False) and done == "xong":  # v20.9.1 (P2) – mặc định TẮT
                try:
                    from tracer.alerts import reactivation_report as _rr
                    _lb_ = float(ar.get("reactivated_lookback_days", 7) or 7)
                    _rep_ = _rr(out_dir / "flags_current.csv", conn, _lb_)
                    _n0 = len(chk.new)
                    _rr_res = chk.recheck_reactivated(_rep_.get("wallets") or [], max_n=50)
                    if new is not chk.new:  # chk.run trả về bản sao -> thêm phần mới (dedup_alerts bỏ trùng)
                        new = list(new or []) + list(chk.new[_n0:])
                    print(f"    Kiểm lại 'Hoạt động lại' (--recheck-reactivated): {_rr_res['checked']} ví · "
                          f"{_rr_res['requests']} request getSignatures · phát {_rr_res['emitted']} cảnh báo"
                          + (f" · bỏ {_rr_res['skipped']} ví (trần 50)" if _rr_res["skipped"] else "")
                          + (f" · {_rr_res['errors']} lỗi" if _rr_res["errors"] else ""))
                except Exception as ex:  # noqa: BLE001
                    print(f"[!] Không kiểm lại được 'Hoạt động lại': {type(ex).__name__}: {ex}")
        except KeyboardInterrupt:
            done = "bị dừng"
            RUN["interrupted"] = True
            raise
        finally:
            from tracer.alerts import dedup_alerts
            new = dedup_alerts(new or list(chk.new))  # v20.3: bỏ cảnh báo trùng y hệt (giao dịch, ví, loại, token)
            _dcb = getattr(chk, "credit_by_dev", {}) or {}
            for k_, v_ in _dcb.items():  # v20.3: credit cảnh báo thực dùng theo NHÓM ví dev
                lab_ = group_label(grp, k_, seeds_all) if k_ in seeds_all else k_
                RUN.setdefault("dev_credit", {}).setdefault(lab_, {"map": 0.0, "enh": 0.0, "alerts": 0.0})["alerts"] += v_
            res = _save_all(done)
            if res:
                alert_state["acc"] = {k_: res.get(k_) for k_ in ("added", "grown", "new_tx", "merged_tx", "re_seen",
                                                                   "strong_up", "retimed_summary", "gone_old")}
            alert_state.update(new=new, errors=chk.errors, ran=True, run_id=chk.run_id, elapsed_s=time.time() - t_al,
                               checked_total=(chk.checked, len(watch)), stopped_at=getattr(chk, "stopped_at", None) or "",
                               remaining=getattr(chk, "remaining", 0), coverage=dict(getattr(chk, "coverage", {}) or {}))
            RUN["alert_state"] = alert_state
            _note_budget_hit()
            if getattr(chk, "rpc_stopped", False) and getattr(chk, "stop_kind", "") != "credit_budget":
                RUN["rpc_stopped"] = True
        conn.close()
        alert_state.update(new=new, errors=chk.errors, ran=True, run_id=chk.run_id, rpc_calls=rpc_.calls,
                           elapsed_s=time.time() - t_al)
        alert_state.update(checked_total=(chk.checked, len(watch)), stopped_at=getattr(chk, "stopped_at", None) or "",
                           remaining=getattr(chk, "remaining", 0))
        RUN["alert_state"] = alert_state
        if getattr(chk, "interrupted", False):
            RUN["interrupted"] = True
        from tracer.alerts import sync_message
        if res:
            print(sync_message(res, len(new), getattr(chk, "updated", 0)))
        if chk.updated:
            print(f"    cập nhật tại chỗ {chk.updated} cảnh báo 'chia tiền rồi cùng mua' (thêm ví mua)")
        for b_ in getattr(chk, "bot_summary", []) or []:  # v20.3: bot bắn tỉa – 1 dòng / lượt thay cho hàng chục dòng ĐỎ
            print(f"  🤖 [THÔNG TIN] {b_['sender']} · {b_['note']} · {b_['buyers']} ví mua -> lp_info.csv")
        for f_ in getattr(chk, "factories", []) or []:  # v20.7: máy tạo coin nội bộ – 1 dòng / lượt (vẫn ĐỎ)
            print(f"  🏭 [ĐỎ · MÁY TẠO COIN] {f_['sender']} · {f_['note']}")
        sugg = getattr(chk, "suggested_devs", []) or []
        if sugg:
            _write_suggested_devs(out_dir / "goi_y_vi_dev.csv", sugg, Path(a.wallets))
        shown = [r for r in new if not r.get("factory")]
        if len(shown) < len(new):
            print(f"    ({len(new) - len(shown)} cảnh báo của máy tạo coin đã gộp vào dòng 🏭 ở trên; chi tiết: alerts.csv)")
        if shown:
            # v20.8 (review 3): 'MỚI' chỉ dùng cho số dòng mới thật trong alerts.csv; còn lại là phát hiện trong lượt
            _acc = res or {}
            _hdr = (f"🔔 {_acc['added']} dòng cảnh báo MỚI thật trong alerts.csv · {len(new)} phát hiện trong lượt "
                    f"({_acc.get('merged_tx', 0)} giao dịch gộp vào dòng cũ, {_acc.get('re_seen', 0)} đã có từ trước)"
                    if "added" in _acc else f"🔔 {len(new)} phát hiện trong lượt")
            print(_hdr + (f" · {len(shown)} dòng dưới, phần còn lại gộp ở 🏭" if len(shown) < len(new) else "") + ":")
            from tracer.alerts import alert_screen_lines
            for ln_ in alert_screen_lines(shown, botlike_min=int(ar.get("botlike_collapse_min", 10) or 0),
                                          old_hours=float(ar.get("old_tx_hours", 72) or 72),
                                          factories={f_.get("sender") for f_ in (getattr(chk, "factories", []) or [])}):
                print(ln_)
        elif not new:
            print("Không có cảnh báo mới")
        print(f"    đã kiểm tra {chk.checked} ví · {chk.new_txs} giao dịch mới · {rpc_.calls} request"
              + (f" · {len(chk.errors)} lỗi" if chk.errors else "") + f" -> {out_dir / 'alerts.csv'}")
        print(coverage_line(chk.checked, len(watch), getattr(chk, "stopped_at", None), getattr(chk, "remaining", 0),
                            getattr(chk, "interrupted", False) and not getattr(chk, "rpc_stopped", False),
                            getattr(chk, "skipped_age", 0),
                            (getattr(chk, "stop_kind", "") or "backup") if getattr(chk, "rpc_stopped", False) else ""))
        try:  # v20.9 (N1): báo cáo chỉ đọc – ví có cờ 'Hoạt động lại' gần đây mà chưa có cảnh báo
            from tracer.alerts import reactivation_report, reactivation_report_line
            _lb = float(ar.get("reactivated_lookback_days", 7) or 7)
            _rc = open_db(DATA_DIR / "cache.db")
            try:
                _rep = reactivation_report(out_dir / "flags_current.csv", _rc, _lb)
            finally:
                _rc.close()
            print(reactivation_report_line(_rep, _lb, getattr(chk, "react_wallets", None) or ()))  # v20.9.1 (P1-2)
            alert_state["react_report"] = {k_: v_ for k_, v_ in _rep.items() if k_ not in ("wallets", "flagged_addrs")}
        except Exception as ex:  # noqa: BLE001
            print(f"[!] Không lập được báo cáo 'Hoạt động lại': {type(ex).__name__}: {ex}")

    def do_finalize():
        from tracer.alerts import alert_nodes, alert_rules, fungible_checker, last_run_id, network_from_results, recent_alerts
        conn = open_db(DATA_DIR / "cache.db")
        ar = alert_rules(rules)
        from tracer.alerts import creator_checker
        from tracer.merge import load_seed_results
        cok = creator_checker(conn, network_from_results(load_seed_results(out_dir)), list(load_seeds(Path(a.wallets))))
        alerts = recent_alerts(conn, ar.get("alerted_border_days", 7), ar=ar, fungible=fungible_checker(conn, None, []),
                               creator_ok=cok)
        rows = alert_nodes(conn)
        from tracer.alerts import bot_wallets
        from tracer.flags import load_manual as _lm
        bots_ = bot_wallets(conn, ar, exempt=set(_lm(Path(a.flags))))
        new_run = alert_state.get("run_id") or last_run_id(conn)
        conn.close()
        r = finalize(out_dir, template, rules, Path(a.flags), Path(a.watch_list), alerts, rows, new_run, bots=bots_)
        lv = {k: sum(1 for f in r["flags"].values() if f["level"] == k) for k in ("red", "orange", "yellow")}
        print(f"\nCờ hiện tại: đỏ {lv['red']} · cam {lv['orange']} · vàng {lv['yellow']} "
              f"(ghim tay {r['n_manual']}) -> {r['flags_csv']} · watch.txt tự động: {r.get('n_watch_auto', 0)} ví đỏ"
              + (f" · {r['n_bot_demoted']} ví bot bắn tỉa hạ cam -> vàng" if r.get("n_bot_demoted") else "")
              + (f" · luật ví chung đếm theo nhóm ví dev (bớt {r['n_group_merged']} cờ)" if r.get("n_group_merged") else ""))
        print(f"Bản đồ tổng hợp ({r['n_seeds']} ví dev, {r['n_shared']} ví chung): {r['html']}")
        print(f"Ví chung: {r['csv']} · Hub cần soi tay: {r['hub_csv']}")
        return r

    if a.merge_only:
        if a.alerts:
            run_alerts()
        r = do_finalize()
        _run_log(a, out_dir, alert_state, n_map=0, note="chỉ cảnh báo + tổng hợp" if a.alerts else "chỉ tổng hợp", t0=t0)
        if a.open:
            webbrowser.open(r["html"].resolve().as_uri())
        return 0
    if a.seed_max_sigs > 30000:
        print(f"--seed-max-sigs-scan tối đa 30000 (bạn đặt {a.seed_max_sigs}) -> dùng 30000")
        a.seed_max_sigs = 30000
    md = str(a.max_depth).strip().lower()
    if md in ("all", "0", "none", "unlimited", "-1", ""):
        a.max_depth = 0
    else:
        try:
            a.max_depth = max(0, int(md))
        except ValueError:
            print(f"--max-depth không hợp lệ: {a.max_depth} (dùng số hoặc 'all')")
            return 2
    seeds = load_seeds(Path(a.wallets))
    only = None
    if a.wallet:
        only = []
        for w in a.wallet:
            w = w.strip()
            if not is_valid_address(w):
                print(f"Địa chỉ không hợp lệ: {w}")
                return 2
            if w not in seeds:
                seeds[w] = {"label": f"Ví {w[:4]}…{w[-4:]}", "depth": 0}
            only.append(w)
    if not seeds:
        print("dev_wallets.json chưa có ví nào.")
        return 2

    labels = LabelBook.load(DATA_DIR)
    cache = Cache(DATA_DIR / "cache.db")
    watch = load_watch(Path(a.watch_list))
    params = Params(max_depth=a.max_depth, direction=a.direction, min_sol=a.min_sol, top_n=a.top,
                    include_stables=not a.no_stables, sol_price=a.sol_price, max_nodes=a.max_nodes,
                    time_budget=a.time_budget * 60, hub_tx_per_day=a.hub_tx_per_day,
                    hub_counterparties=a.hub_counterparties, service_tx_per_day=a.service_tx_per_day, split_min_wallets=a.split_min_wallets,
                    split_window_min=a.split_window_min, split_min_sol=a.split_min_sol,
                    child_min_sol=a.child_min_sol, child_min_sol_near=a.child_min_sol_near, near_hops=a.near_hops, max_queue_depth=a.max_queue_depth, service_max_sol=getattr(a, "service_max_sol", 10000.0),
                    behind_service=str(((rules.get("services") or {}).get("behind_service", "hide")) or "hide").lower(), queue_cap=a.queue_cap, distributor_links=a.distributor_links,
                    distributor_children=a.distributor_children,
                    chain_ratio=float(dep_.get("chain_ratio", 0.9)), chain_min_sol=float(dep_.get("chain_min_sol", 0.1)),
                    chain_min_len=int(dep_.get("chain_min_len", 3)), chain_max_len=int(dep_.get("chain_max_len", 500)),
                    chain_end_reset_hop=bool(dep_.get("chain_end_reset_hop", True)))
    prio_set = _priority_wallets(out_dir)
    fetcher = None
    chain = None
    if a.offline:
        print("Chế độ offline: dùng dữ liệu đã nhớ trong data/cache.db")
        ensure_fn, accounts_fn = None, cache.get_accounts
        activity_fn = lambda addr: cache.activity(addr, a.max_sigs)  # noqa: E731
    else:
        chain = load_rpc_chain(rps=a.rps, workers=a.workers)
        cfg = chain[0]
        print(f"Nguồn dữ liệu: {cfg.display} (~{cfg.rps:g} req/s)"
              + (f" · dự phòng: {', '.join(c.display for c in chain[1:])}" if len(chain) > 1 else ""))
        if cfg.kind == "public":
            print("  Gợi ý: RPC công khai chậm và không lọc trước được ví dev bận rộn. Thêm HELIUS_API_KEY vào .env.")
        rpc = SolanaRpc(chain)
        fetcher = Fetcher(rpc, cache, max_sigs=a.max_sigs, max_txs=a.max_txs,
                          resync_hours=a.resync_hours, refresh=a.refresh, seed_max_sigs=a.seed_max_sigs,
                          seed_detail_min_sol=a.seed_detail_min_sol, seed_max_txs=a.seed_max_txs,
                          resync_hours_seed=a.resync_hours_seed, resync_hours_watch=a.resync_hours_watch,
                          watch=watch, split_params=(a.split_min_wallets, int(a.split_window_min * 60), a.split_min_sol),
                          sol_price=a.sol_price, include_stables=not a.no_stables)
        ensure_fn, accounts_fn, activity_fn = fetcher.ensure, fetcher.accounts, fetcher.activity
        _attach_store(rpc, rules)
        mcfg = rules.get("map") or {}
        fetcher.prefetch_n = max(0, int(mcfg.get("prefetch", 0) or 0))  # v20.3: tắt mặc định
        fetcher.enhanced_break_even = float(mcfg.get("enhanced_break_even", 1.0) or 0)
        fetcher.prefilter_api_cfg = str(mcfg.get("prefilter_api", "parsed_events") or "parsed_events")  # v20.4
        fetcher.direct_max_txs = int(mcfg.get("direct_max_txs", 500) or 0)  # v20.4 (L2)
        fetcher.pump_as_swap = bool(mcfg.get("pump_as_swap", False))  # v20.5 (M3')
        fetcher.prefilter_fail_runs = int(mcfg.get("prefilter_fail_runs", 3) or 0)  # v20.6 (L-2)
        set_phase_budget(rules, (rules.get("budget") or {}).get("map_credit", 50000), "bản đồ")

    targets = only or list(seeds)
    depth_txt = "không giới hạn" if not a.max_depth else a.max_depth
    print(f"Ví dev: {len(targets)} · {'mỗi ví chạy riêng' if a.per_seed else 'bản đồ chung'} · tầng {depth_txt} · "
          f"tối đa {a.max_nodes} ví & {a.time_budget:g} phút mỗi ví dev · chiều {a.direction} · min {a.min_sol} SOL · "
          f"top {a.top} · ví sàn {len(labels.cex)} · dịch vụ {len(labels.services)} · theo dõi {len(watch)}")
    run_params = {"max_depth": a.max_depth or "không giới hạn", "max_nodes_per_dev": a.max_nodes,
                  "time_budget_min_per_dev": a.time_budget, "hub": f"> {a.hub_counterparties} đối tác VÀ > {a.hub_tx_per_day:g} tx/ngày",
                  "service": f"> {a.service_tx_per_day:g} tx/ngày = DỊCH VỤ (nghi)", "resume": a.resume,
                  "queue": f"ưu tiên SOL → cờ/cảnh báo → tầng thấp · nhánh < {a.child_min_sol_near:g} SOL (tầng ≤ {a.near_hops}) / < {a.child_min_sol:g} SOL (sâu hơn) không đi tiếp · tối đa {a.queue_cap} ví chờ",
                  "distributor": f">= {a.distributor_links} đối tác + lệch -> đi tiếp {a.distributor_children} nhánh",
                  "split": f">= {a.split_min_wallets} ví / {a.split_window_min:g} phút / mỗi lệnh >= {a.split_min_sol} SOL",
                  "direction": a.direction, "min_sol": a.min_sol, "top": a.top, "max_sigs": a.max_sigs,
                  "max_txs": a.max_txs, "seed_max_sigs_scan": a.seed_max_sigs,
                  "seed_detail_min_sol": a.seed_detail_min_sol, "stables": not a.no_stables, "offline": a.offline}
    sig_times = cache.sig_times

    def new_graph():
        from tracer.rpc import backup_too_long
        g_ = GraphBuilder(params, labels, seeds, transfers_fn=cache.transfers_for,
                          ensure_fn=ensure_fn, accounts_fn=accounts_fn, activity_fn=activity_fn, accounts_cached_fn=cache.get_accounts,
                          priority_fn=prio_set.__contains__)
        from tracer.rpc import stop_kind

        def _stop():  # v19.1b: dùng RPC công khai quá lâu -> dừng, lưu bản đồ đang có · v20: hết quỹ credit
            if not backup_too_long():
                from tracer.rpc import dev_budget_reached
                return "dev_credit" if dev_budget_reached() else False  # v20.1: hết phần credit của ví dev này
            return "credit_budget" if stop_kind() == "credit_budget" else True
        g_.stop_fn = _stop
        if fetcher is not None and fetcher.prefetch_n:
            g_.prefetch_fn, g_.prefetch_k = fetcher.prefetch, fetcher.prefetch_n
            g_.prefetch_prune_fn = fetcher.prune_prefetch
        return g_

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    summary = []
    interrupted = False
    if a.per_seed:
        # CHIA THỜI GIAN ĐỘNG: tổng quỹ = --time-budget × số ví dev; ví xong sớm nhường phần dư cho ví còn dở
        pool = a.time_budget * 60 * len(targets) if a.time_budget else 0
        if a.total_budget:  # dành sẵn thời gian cho bước cảnh báo trong tổng ~1 giờ
            from tracer.alerts import alert_rules as _ar
            reserve = float(_ar(rules).get("alert_time_budget_min") or 0) if a.alerts else 0
            pool = max(5.0, a.total_budget - reserve - 3) * 60
            if a.alerts:
                print(f"Tổng {a.total_budget:g} phút: bản đồ {pool / 60:.0f} phút (chia động giữa các ví dev) · cảnh báo ≤ {reserve:g} phút")
            elif os.environ.get(BUDGET_ENV) or os.environ.get(NOTICE_ENV):
                # v20.3: lựa chọn 5 – cảnh báo là bước RIÊNG chạy sau (v20.2 in nhầm 'cảnh báo ≤ 0 phút')
                _alt = float(_ar(rules).get("alert_time_budget_min") or 0)
                print(f"Bản đồ {pool / 60:.0f} phút (chia động giữa các ví dev) · cảnh báo chạy ở bước riêng sau"
                      + (f" (≤ {_alt:g} phút)" if _alt else ""))
            else:
                print(f"Tổng {a.total_budget:g} phút: bản đồ {pool / 60:.0f} phút (chia động giữa các ví dev) · lượt này không kiểm tra cảnh báo")
        pool_t0 = time.time()
        jobs = list(targets)
        shares = {}
        mcfg = rules.get("map") or {}
        if pool and len(targets) > 1 and mcfg.get("priority_by_activity", True):
            _ro = bool(a.resume) and int(mcfg.get("reopen_frontier_max", 2000) or 0) > 0  # v20.9 (N3)
            shares = _dev_plan(targets, seeds, cache, out_dir, mcfg, pool, reopen_on=_ro)
            if shares:
                jobs.sort(key=lambda x: -shares.get(x, 0))
        pass_no = 1
        by_seed = {}
        spent = {}
        while jobs and not interrupted:
            for k, s in enumerate(jobs):
                i = targets.index(s) + 1
                force_resume = pass_no > 1
                if pool:
                    left = pool - (time.time() - pool_t0)
                    if shares and pass_no == 1:  # v20: chia theo mức hoạt động của ví dev
                        rest_w = sum(shares.get(x, 0) for x in jobs[k:]) or 1.0
                        params.time_budget = max(30.0, left * shares.get(s, 0) / rest_w)
                    else:
                        params.time_budget = max(30.0, left / (len(jobs) - k))
                    if pass_no > 1:
                        print(f"\n[lượt {pass_no}] dùng thời gian dư: {params.time_budget / 60:.1f} phút cho ví còn dở")
                if interrupted:
                    break
                from tracer.rpc import backup_too_long
                if backup_too_long():
                    from tracer.rpc import stop_kind, stop_reason_vi
                    if stop_kind() == "credit_budget":
                        _note_budget_hit()
                        print(f"\n[!] {stop_reason_vi('credit_budget').capitalize()} – dừng quét bản đồ, giữ kết quả đã có. "
                              "Lần sau chạy tiếp từ hàng đợi đã lưu.")
                    else:
                        print("\n[!] Đang dùng RPC công khai dự phòng quá lâu (rất chậm) – dừng quét bản đồ, giữ kết quả đã có. "
                              "Kiểm tra key / credit Helius rồi chạy lại.")
                        RUN["rpc_stopped"] = True
                    jobs = []
                    break
                label = seeds[s]["label"]
                print(f"\n[{i}/{len(targets)}] {label} ({s})")
                dev_cap = _dev_credit_cap(rules, jobs[k:], shares if pass_no == 1 else {}, s)
                if dev_cap:
                    print(f"    Quỹ credit cho ví dev này: ≈{dev_cap:,.0f} (dùng không hết thì chuyển cho ví dev sau)")
                RUN["seed_now"] = label
                ts = time.time()
                g = new_graph()
                err0 = len(fetcher.errors) if fetcher else 0
                resume = None
                if a.resume or force_resume:
                    resume = cache.get_bfs_state(s)
                    if resume and resume.get("complete"):
                        resume = None  # lần trước đã quét hết -> chạy bình thường
                    if resume:
                        from tracer.engine import resume_queue_items as _rqi
                        print(f"    --resume: dựng lại {len(resume.get('expanded') or [])} ví đã mở rộng từ bộ nhớ, "
                              f"đi tiếp {len(resume.get('queue') or [])} ví còn chờ"
                              f" (nạp lại {len(_rqi(resume, s))} ví vào hàng đợi)")  # v20.9.1 (B1)
                reopen, reopen_left = [], 0
                if a.resume or force_resume:  # v20.8 (F1): mở lại frontier đóng băng của bản đồ đã lưu
                    _cap = int((rules.get("map") or {}).get("reopen_frontier_max", 2000) or 0)
                    if a.queue_cap and _cap:  # v20.8.1 (L2): không vượt chỗ trống của hàng đợi (queue_cap − hàng đợi resume)
                        _cap = max(0, min(_cap, int(a.queue_cap) - len((resume or {}).get("queue") or [])))
                    reopen, reopen_left = frozen_frontier(out_dir / seed_dir_name(label, s) / "data.json", s, resume,
                                                          _cap) if _cap else ([], 0)
                    if reopen or reopen_left:
                        print(f"    frontier cũ chờ: {len(reopen) + reopen_left} ví dở dang (hết giờ / chạm trần) -> đưa lại "
                              f"{len(reopen)} ví vào hàng đợi" + (f", còn {reopen_left} ví để lượt sau" if reopen_left else ""))
                from tracer.rpc import credit_total as _ct, prefilter_credit_total as _ect  # v20.8: PE + Enhanced
                c0_, e0_ = _ct(), _ect()
                try:
                    g.trace_seed(s, resume=resume, **({"reopen": reopen} if reopen else {}))
                except KeyboardInterrupt:
                    from tracer.rpc import STOP, stop_reason_vi
                    if STOP["reason"]:
                        print(f"\nDừng: {stop_reason_vi()} – vẫn xuất kết quả với dữ liệu đang có.")
                        _note_budget_hit()
                    else:
                        print("\nĐã dừng theo yêu cầu – vẫn xuất kết quả với dữ liệu đang có.")
                        RUN["interrupted"] = True
                    interrupted = True
                    g.seed_status.setdefault(s, {}).update(
                        complete=False, limit="credit_budget" if STOP["reason"] == "credit_budget" else "interrupted")
                _dc = RUN.setdefault("dev_credit", {}).setdefault(label, {"map": 0.0, "enh": 0.0, "alerts": 0.0})
                _dc["map"] += _ct() - c0_  # v20.3: credit thực dùng của ví dev này (gồm cả Enhanced)
                _dc["enh"] += _ect() - e0_
                if fetcher is not None:
                    fetcher.prune_prefetch(())  # v20.1: xong ví dev này -> bỏ mục tải trước còn sót của nó
                st = g.seed_status.get(s, {})
                if reopen_left and st.get("complete", True) and not st.get("seed_failed"):
                    st.update(complete=False, limit=st.get("limit") or "frontier_cap", queued=st.get("queued", 0) + reopen_left)
                    if st.get("state"):
                        st["state"]["complete"] = False
                if st.get("seed_failed"):
                    print(f"    [!] Không tải được ví dev (lỗi RPC: {(fetcher.errors[-1] if fetcher and fetcher.errors else '?')[:120]})"
                          " – GIỮ NGUYÊN bản đồ & hàng đợi lần trước, chạy lại sau.")
                    spent[s] = spent.get(s, 0) + time.time() - ts
                    by_seed.setdefault(s, ({"label": label, "n_wallets": 0, "queued": 0, "elapsed_s": time.time() - ts,
                                            "complete": False, "failed": True}, None))
                    continue
                if st.get("state") and (not interrupted or st.get("limit") == "credit_budget"):
                    if st["state"].get("complete"):
                        cache.clear_bfs_state(s)  # đã quét hết hàng đợi -> xoá trạng thái dở
                    else:
                        cache.save_bfs_state(s, st["state"])
                sync = cache.get_sync(s) or {}
                tin, tout = _sol_totals(cache, s)
                pf = (fetcher.prefilter.get(s) if fetcher else None) or {}
                if pf.get("warn"):  # v20.6 (L-2): lọc trước lỗi nhiều lượt liên tiếp -> cảnh báo rõ (tóm tắt + run_log)
                    print(f"  {pf['warn']}  [{label}]")
                    RUN.setdefault("prefilter_warn", {})[label] = pf["warn"]
                scan = cache.get_seed_scan(s) or {}
                n_ok = len(cache.address_sigs(s))
                if "history_pct" in pf:
                    hist_pct = pf["history_pct"]
                elif scan.get("cursor_slot") is not None and n_ok:
                    hist_pct = round(100.0 * sum(1 for _, sl in cache.address_sigs(s) if (sl or 0) >= scan["cursor_slot"]) / n_ok, 1)
                else:
                    hist_pct = 100.0 if (sync.get("reached_end") and n_ok <= a.seed_max_sigs) else None
                hist_pct, hist_full, hist_txt = history_status(hist_pct, bool(sync.get("reached_end")), n_ok)
                why = []
                if not st.get("complete", True):
                    why.append({"node_cap": f"chạm {a.max_nodes} ví", "time_budget": f"hết {params.time_budget / 60:.1f} phút",
                                "interrupted": "bị dừng giữa chừng", "credit_budget": "hết quỹ credit lượt này",
                                "dev_credit": "hết phần credit của ví dev này (lần sau / lượt sau chạy tiếp)",
                                "frontier_cap": "còn ví dở dang của bản đồ cũ vượt trần map.reopen_frontier_max",
                                "rpc_backup": "dừng: RPC dự phòng quá lâu / hết credit"}.get(st.get("limit"), st.get("limit") or "?")
                               + f", còn {st.get('queued', 0)} ví trong hàng đợi")
                dropped_txt = (f"bỏ {st['dropped']} nhánh ít SOL (hàng đợi đầy)" if st.get("dropped") else "")
                if not hist_full:
                    why.append(hist_txt)
                dir_name = seed_dir_name(label, s)
                html_name = f"{stamp}.html"
                info = {"address": s, "label": label, "html": html_name, "dir": dir_name, "sol_in": tin, "sol_out": tout,
                        "n_wallets": len(g.nodes), "complete": st.get("complete", True), "queued": st.get("queued", 0),
                        "limit": st.get("limit", ""), "history_complete": hist_full,
                        "n_sigs": sync.get("total_sigs") or 0, "fully_scanned": not why,
                        "why_incomplete": "; ".join(why), "elapsed_s": round(time.time() - ts, 1),
                        "n_splits": sum(len(n.splits) for n in g.nodes.values()),
                        "prefilter": pf, "history_pct": hist_pct, "resumed": st.get("resumed", 0),
                        "listing_complete": bool(sync.get("reached_end")), "dropped": st.get("dropped", 0),
                        "dropped_txt": dropped_txt}
                errs = fetcher.errors[err0:] if fetcher else []
                payload = build_payload(g, run_params, errs, {}, "seed", info)
                from tracer.output import compute_cex_hits
                payload["meta"]["cex_max_hops"] = int((rules.get("cex_deposit") or {}).get("max_hops", 5) or 0)
                payload["cex_hits"] = compute_cex_hits(payload, payload["meta"]["cex_max_hops"])
                payload["rule_hits"] = seed_rule_hits(g, s, cache.transfers_for, sig_times, rules)
                sd = out_dir / dir_name
                if not a.fresh_map:
                    try:
                        prev = json.loads((sd / "data.json").read_text(encoding="utf-8")) if (sd / "data.json").exists() else None
                    except Exception:
                        prev = None
                    # v20.6.2: chỉ bỏ ví cũ ở lượt CHÍNH đã quét hết hàng đợi (không bỏ ở lượt 2 'thời gian dư', lượt dở,
                    # lượt chạy tiếp hàng đợi); tuổi ví cũ đếm theo lần chạy (run_id)
                    full_pass = pass_no == 1 and bool(st.get("complete", True)) and not st.get("resumed")
                    full_pass = full_pass and not st.get("reopened")  # v20.8 (F1): lượt mở lại frontier cũng là lượt dở
                    # v20.7: (a) tuổi ví cũ tăng 1 lần / lần chạy (lượt 1; lượt 2+ max_age=0, không tăng); (b) chỉ khi ví nối
                    # với nó đã được mở rộng lại trong lần chạy này; (e) không bao giờ bỏ ví cờ đỏ/cam, cụm chia tiền,
                    # watch_list, có cảnh báo; (f) ví bị bỏ -> data_pruned.json
                    exp_run = RUN.setdefault("expanded_run", {}).setdefault(s, set())
                    exp_run.update(st.get("expanded_this_pass") or ())
                    # v20.8 (F1): ví frontier mở lại nhưng CHƯA kịp mở rộng -> bỏ khỏi bản mới để bản cũ (cờ, đường đi,
                    # hiển thị) được giữ nguyên qua merge_prev_map như trước
                    _ru = {x[0] for x in reopen} - set(st.get("expanded_this_pass") or ())
                    if _ru and prev:
                        # v20.8.1 (L3): GIỮ cạnh mới tới các ví này – merge_prev_map đưa lại chính ví đó từ bản cũ
                        payload["nodes"] = [n_ for n_ in payload["nodes"] if n_["id"] not in _ru]
                    pruned: list = []
                    pruned_e: list = []
                    keep_runs = int((rules.get("map") or {}).get("prev_keep_runs", 5) or 0)
                    k = merge_prev_map(payload, prev, keep_runs if pass_no == 1 else 0,
                                       run_id=RUN.get("run_id"), allow_expire=full_pass, age_run=pass_no == 1,
                                       reexpanded=exp_run, protect=_prune_protect(out_dir), pruned_out=pruned,
                                       pruned_edges_out=pruned_e)
                    _save_pruned(sd / "data_pruned.json", pruned, pruned_e)  # v20.8: luôn ghi (danh sách rỗng + run_id)
                    pm = payload["meta"].get("prev_merge") or {}
                    if payload["meta"].get("dangling_edges_dropped"):  # v20.9 (T2)
                        print(f"    [i] bỏ {payload['meta']['dangling_edges_dropped']} cạnh trỏ tới ví không có trên bản đồ"
                              " (sau khi gộp bản đồ cũ)")
                    if k or pm.get("expired"):
                        info["n_wallets"] = len(payload["nodes"])
                        print(f"    Gộp bản đồ đã lưu -> giữ lại {k} ví từ bản đồ lần trước ({pm.get('pct', 0):g}% bản đồ là ví cũ)"
                              + ("" if full_pass else ", lượt ngắn/dở: không bỏ ví cũ nào")
                              + (f", bỏ {pm['expired']} ví cũ đã {pm.get('max_age')} lần chạy không thấy lại" if pm.get("expired") else ""))
                write_html(payload, sd / html_name, template)
                _atomic_write(sd / "data.json", json.dumps(payload, ensure_ascii=False))
                write_reports(payload, g, sd, prefix="bao_cao")
                write_hub_review(sd / "hub_review.csv", hub_rows(payload),
                                 include_behind=bool((rules.get("services") or {}).get("hub_review_include_behind", False)),
                                 max_hop=int((rules.get("services") or {}).get("hub_review_max_hop", 0) or 0))
                _print_seed_summary(payload, info)
                print(f"    Bản đồ: {sd / html_name}")
                _grok_explain(a, payload, sd / (Path(html_name).stem + f".grok-{a.grok_lang}.md"))
                spent[s] = spent.get(s, 0) + time.time() - ts
                by_seed[s] = (info, payload)
                # đã lưu bản đồ + data.json của ví dev này -> cập nhật tiến độ trong run_log ngay
                done_ = [f"{v[0]['label']}: {v[0]['n_wallets']} ví, chờ {v[0]['queued']}" for v in by_seed.values()]
                RUN.update(seed_now="", n_map=sum(v[0]["n_wallets"] for v in by_seed.values()),
                           note="đang chạy · xong: " + "; ".join(done_),
                           per_seed="; ".join(f"{v[0]['label']}: {spent.get(k, 0) / 60:.1f} phút" for k, v in by_seed.items()))
                _log_row("đang chạy (đã lưu %d/%d ví dev)" % (len(by_seed), len(targets)))

            if interrupted:
                break
            from tracer.rpc import budget_left as _bl
            c_left = _bl()
            more_credit = c_left is not None and c_left >= 200  # v20.1: còn credit dư -> chia cho ví dev hết phần credit
            if not pool and not more_credit:
                break
            left = pool - (time.time() - pool_t0) if pool else 0
            ok_limits = (("time_budget",) if pool and left >= 120 else ()) + (("dev_credit",) if more_credit else ())
            jobs = [s for s in jobs if s in by_seed and not by_seed[s][0].get("complete", True)
                    and not by_seed[s][0].get("failed") and by_seed[s][0].get("queued", 0)
                    and by_seed[s][0].get("limit") in ok_limits]
            if not jobs or pass_no >= 5:
                break
            pass_no += 1
        from tracer.rpc import set_dev_budget
        set_dev_budget(0)
        for s in targets:
            if s in by_seed:
                inf, pl = by_seed[s]
                inf["elapsed_s"] = round(spent.get(s, inf["elapsed_s"]), 1)
                summary.append((inf, pl))
    else:
        g = new_graph()
        try:
            g.run(only)
        except KeyboardInterrupt:
            print("\nĐã dừng theo yêu cầu – vẫn xuất kết quả với dữ liệu đang có.")
        payload = build_payload(g, run_params, fetcher.errors if fetcher else [], {}, "combined")
        html = out_dir / "bubblemap.html"
        write_html(payload, html, template)
        write_reports(payload, g, out_dir)
        print(f"Bản đồ chung: {html}")
        _grok_explain(a, payload, out_dir / f"bubblemap.grok-{a.grok_lang}.md")

    if fetcher is not None:
        fetcher.close_prefetch()
        if getattr(fetcher, "prefetched", 0):
            print(f"Tải trước song song: {fetcher.prefetched} ví (dùng được {getattr(fetcher, 'prefetch_used', 0)}"
                  + (f", bỏ {fetcher.prefetch_dropped} ví không còn trong hàng đợi" if getattr(fetcher, "prefetch_dropped", 0) else "")
                  + ")")
    _note_budget_hit()
    if a.per_seed:
        if a.alerts:
            run_alerts()
        do_finalize()
        notes = "; ".join(f"{i['label']}: {i['n_wallets']} ví, chờ {i['queued']}" for i, _ in summary)
        per_seed = "; ".join(f"{i['label']}: {i['elapsed_s'] / 60:.1f} phút" + (" (LỖI RPC)" if i.get("failed") else " (xong)" if i["complete"] else "")
                             for i, _ in summary)
        _run_log(a, out_dir, alert_state, n_map=sum(i["n_wallets"] for i, _ in summary), note=notes,
                 extra_errors=len(fetcher.errors) if fetcher else 0, t0=t0, per_seed=per_seed)
    if fetcher:
        print(f"RPC: {fetcher.rpc.calls} request, {fetcher.rpc.retries} lần thử lại · "
              f"chữ ký mới {fetcher.new_sigs} · giao dịch mới {fetcher.new_txs}")
        from tracer.rpc import rpc_summary
        if chain and (fetcher.rpc.cfg is not chain[0] or getattr(fetcher.rpc, "n_switches", 0)):
            print(f"[!] CẢNH BÁO: lượt này có dùng RPC dự phòng (chậm hơn nhiều). {rpc_summary()}")
        if fetcher.errors:
            print(f"[!] {len(fetcher.errors)} lỗi RPC (chạy lại để bổ sung).")
    print(f"Bộ nhớ: {cache.stats()}")
    print(f"Thời gian: {time.time() - t0:.1f}s")
    cache.close()
    if a.open:
        target = (out_dir / "tong_hop.html") if a.per_seed else (out_dir / "bubblemap.html")
        webbrowser.open(target.resolve().as_uri())
    return 0




def _log_target(args: list[str]):
    """v20.3: file log UTF-8 của lượt này: --log-file X > biến môi trường của lượt cha (lựa chọn 5) > tự đặt
    logs/run_<giờ>.log cho --all / --menu-choice (tắt: --no-log-file hoặc DEV_TRACER_NO_AUTO_LOG=1)."""
    from tracer.logtee import LOG_ENV
    if "--no-log-file" in args:
        return None
    for i, x in enumerate(args):
        if x == "--log-file" and i + 1 < len(args):
            return Path(args[i + 1])
        if x.startswith("--log-file="):
            return Path(x.split("=", 1)[1])
    if os.environ.get(LOG_ENV):
        return Path(os.environ[LOG_ENV])
    if os.environ.get("DEV_TRACER_NO_AUTO_LOG"):
        return None
    if "--all" in args or any(x == "--menu-choice" or x.startswith("--menu-choice=") for x in args):
        from tracer.logtee import prune_logs
        prune_logs(ROOT / "logs", 30)
        return ROOT / "logs" / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    return None


def main(argv=None) -> int:
    """v20.3: ghi log UTF-8 riêng + giữ máy không ngủ trong lúc chạy (trả lại khi xong / lỗi / Ctrl+C)."""
    args = list(argv if argv is not None else sys.argv[1:])
    safe_console()
    from tracer import __version__
    from tracer.logtee import install, uninstall
    target = _log_target(args)
    mine = False
    if target is not None:
        from tracer.logtee import _INSTALLED
        if not _INSTALLED.get("path"):
            mine = install(target, header=f"dev-tracer v{__version__} · " + " ".join(args)) is not None
            if mine and not os.environ.get(NOTICE_ENV):
                print(f"📝 Log UTF-8 của lượt này: {target}")
    try:
        if "--no-keep-awake" in args or "--index" in args or "--compare" in args:
            return _main_logged(argv)
        from tracer.keepawake import keep_awake
        with keep_awake(log=None if os.environ.get(NOTICE_ENV) else print):
            return _main_logged(argv)
    finally:
        if mine:
            uninstall()


def _main_logged(argv=None) -> int:
    """Luôn chốt 1 dòng run_log (ok / bị dừng / lỗi) – kể cả Ctrl+C hoặc lỗi bất ngờ."""
    if "--all" in (argv if argv is not None else sys.argv[1:]):
        from tracer import __version__
        print(f"dev-tracer v{__version__}")
        return run_all(parse_args(argv))
    status, msg, rc = "ok", None, 1
    RUN.clear()
    from tracer.rpc import STOP
    STOP["reason"] = ""
    try:
        rc = _main(argv)
        if STOP["reason"] and rc in (0, None):
            rc = STOP_RC.get(STOP["reason"], 4)
        elif RUN.get("budget_hit") and rc in (0, None):
            rc = 5
        if rc not in (0, None):
            status = RUN.get("skip_status") or STOP_STATUS.get(rc) or f"lỗi (mã {rc})"
        return rc
    except KeyboardInterrupt:
        if STOP["reason"]:
            rc_ = STOP_RC.get(STOP["reason"], 4)
            status = STOP_STATUS[rc_]
            print("\n" + status)
            return rc_
        status = "bị dừng (Ctrl+C)"
        print("\nĐã dừng theo yêu cầu.")
        return 130
    except Exception as e:  # noqa: BLE001
        import traceback
        status = f"lỗi: {type(e).__name__}"
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        traceback.print_exc()
        raise
    finally:
        _add_used_to_file()
        if RUN.get("a") and not RUN.get("logged") and (RUN["a"].menu_choice or RUN["a"].alerts or RUN["a"].merge_only
                                                         or RUN["a"].holders
                                                         or RUN.get("pending_status")):
            if RUN.get("rpc_stopped") and status == "ok":
                status = "dừng sớm: dùng RPC dự phòng quá lâu (đã lưu phần đã xong)"
            if RUN.get("interrupted") and status == "ok":
                status = "bị dừng giữa chừng (đã lưu phần đã xong)"
            note = RUN.get("note", "")
            if msg:
                note = (note + " · " if note else "") + msg
            _log_row(status, note=note, final=True)
            try:  # v20.9.1 (P1-5): credit cộng dồn theo tháng (chỉ thông tin, không dừng, không đụng flag_rules)
                from tracer.credit_month import month_line, record as _cm_record
                _cm = _cm_record(_proc_credit(), RUN.get("run_id") or "", str(RUN["a"].menu_choice or ""))
                if _cm is not None and not os.environ.get("DEV_TRACER_IN_ALL"):
                    _ml = month_line(_cm)
                    if _ml:
                        print(_ml)
            except Exception:  # noqa: BLE001
                pass
            _rt, _pt = _rate_txt(), _pe_txt()  # v20.9 (P1-4): tốc độ ĐO được (đã ghi run_log: toc_do_do / pe_do)
            if _pt:
                print("  " + _pt)
            if _rt:
                _rt1, _, _rt2 = _rt.partition(" || ")
                if _rt1:
                    print("  Tốc độ đo theo loại request: " + _rt1)
                if _rt2:
                    print("  " + _rt2)  # v20.9.1 (P1-1)
        # v17: trang chủ tạo lại SAU khi chốt run_log -> phần "Tổng quan" thấy đúng trạng thái lượt vừa chạy (lựa chọn 1/2/3)
        a_ = RUN.get("a")
        if a_ is not None and not getattr(a_, "index", False) and (a_.menu_choice or a_.alerts or a_.merge_only or a_.holders):
            refresh_index(a_)


if __name__ == "__main__":
    sys.exit(main())
