"""Cảnh báo "dev ra coin mới" (--alerts): chỉ ĐỌC blockchain, chỉ tải giao dịch MỚI kể từ lần kiểm tra trước.

Tín hiệu (ngưỡng trong flag_rules.json -> "alerts"):
  ĐỎ  token_create   : ví theo dõi tạo token mới (pump.fun Create/CreateV2 hoặc InitializeMint do ví ký)
  ĐỎ  pool_create    : tạo pool / thêm thanh khoản (Raydium, Meteora, PumpSwap, pump.fun migrate)
  ĐỎ  early_buy      : mua token trong <= 10 phút sau khi token được tạo; >= 2 ví mạng lưới mua cùng token = MẠNH
  CAM new_wallet     : ví mới/trống nhận >= 1 SOL từ ví mạng lưới -> tự thêm vào bản đồ (nối với ví gửi)
  CAM consolidation  : >= 3 ví mạng lưới gửi cho cùng 1 ví trong 60 phút
  ĐỎ  reactivated    : ví theo dõi hoạt động lại sau > N ngày im (dùng ngưỡng luật "reactivated")
  ĐỎ  split_then_buy : >= 2 ví nhận từ cùng 1 cụm chia tiền cùng mua 1 token -> MẠNH
Không bao giờ báo trùng: khoá = chữ ký + tín hiệu (+ ví/token).
"""
from __future__ import annotations

import csv
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .known import IGNORE_ADDRESSES, STABLE_MINTS, SWAP_PROGRAMS, WSOL_MINT
from .txutil import keys_with_signer, router_trade, token_bal
from .parser import parse_transaction

TZ = timezone(timedelta(hours=7))
PUMPFUN = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
# program tạo pool / thanh khoản (program ID thật)
POOL_PROGRAMS = {
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM v4",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "LanMV9sAd7wArD4vJFi2qDdfnVhFxYSUg6eADduJ3uj": "Raydium LaunchLab",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
    "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB": "Meteora DAMM",
    "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG": "Meteora DAMM v2",
    "dbcij3LWUppWqq96dh6gJWwBifmcGfLSB5D4DuSMaqN": "Meteora DBC",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "PumpSwap",
    PUMPFUN: "pump.fun",
}
POOL_IX_RE = re.compile(r"^(initialize2|initialize|initializepool\w*|initializelbpair\w*|initialize\w*lbpair|"
                        r"initializecustomizable\w*|initializepermissionless\w*|createpool\w*|create_pool|"
                        r"addliquidity\w*|add\w*liquidity|deposit|increaseliquidity\w*|openposition\w*|"
                        r"migrat\w*)$")
CREATE_IX = {"create", "createv2"}
# CHỈ các lệnh thật sự RA MẮT pool (tạo pool mới). Thêm thanh khoản / mở vị thế CLMM-DLMM = "thông tin", không cảnh báo.
LAUNCH_IX = {
    "pump.fun": re.compile(r"^migrate(v\d+)?$"),
    "Raydium AMM v4": re.compile(r"^initialize2$"),
    "Raydium CPMM": re.compile(r"^initialize(withpermission)?$"),
    "Meteora DAMM": re.compile(r"^initialize\w*pool\w*$"),
    "Meteora DAMM v2": re.compile(r"^initialize\w*pool\w*$"),
    "Meteora DLMM": re.compile(r"^initialize\w*lbpair\w*$"),
    "PumpSwap": re.compile(r"^create_?pool$"),
}


def is_launch(dex: str, ix: str) -> bool:
    r = LAUNCH_IX.get((dex or "").strip())
    return bool(r and r.match((ix or "").strip().lower()))


LEVEL_VI = {"red": "Đỏ", "orange": "Cam", "yellow": "Vàng"}
LEVEL_FROM_VI = {v: k for k, v in LEVEL_VI.items()}
SIGNAL_VI = {"token_create": "Tạo token mới", "pool_create": "Tạo pool / thêm thanh khoản",
             "early_buy": "Mua sớm (≤ {early_buy_min:g} phút sau khi tạo token)",
             "new_wallet": "Ví mới nhận ≥ {new_wallet_min_sol:g} SOL", "consolidation": "Gom tiền (≥ {consolidation_min_wallets} ví / {consolidation_window_min:g} phút)",
             "reactivated": "Hoạt động lại sau > {idle_days} ngày im", "split_then_buy": "Chia tiền rồi cùng mua 1 token"}
DEFAULT_ALERTS = {"enabled": True, "early_buy_min": 10, "strong_min_wallets": 2, "new_wallet_min_sol": 1.0,
                  "consolidation_min_wallets": 3, "consolidation_window_min": 60, "consolidation_min_sol": 0.1,
                  "split_then_buy_min_wallets": 2, "first_check_hours": 24, "first_check_max_sigs": 50,
                  "max_new_sigs_per_wallet": 300, "mint_age_max_pages": 10, "include_split_recipients": True,
                  "alerted_border_days": 7, "watch_recent_days": 30, "alert_time_budget_min": 30, "watch_drop_snipers": True, "sniper_silent_days": 7, "priority_recent_alert_days": 3,
                  "watch_unlinked_alert_wallets": False, "serial_launch_min_tokens": 5, "serial_launch_window_h": 24, "early_buy_unlinked_level": "yellow",
                  "max_tx_per_wallet_run": 300, "rotation_time_share_max": 0.3,
                  # v20.3: cụm chia tiền mà ví nhận mua >= split_bot_min_tokens token khác nhau / sniper_window_days ngày,
                  # và < split_bot_network_max phần token do mạng lưới tạo -> bot bắn tỉa: hạ xuống thông tin, gộp 1 dòng
                  "split_bot_min_tokens": 8, "split_bot_network_max": 0.5,
                  # v20.4 (siết luật): còn phải >= split_bot_early_frac lệnh là MUA SỚM và >= split_bot_same_sol_pct % lệnh
                  # lặp CÙNG số SOL; token chưa rõ người tạo không tính; nhãn bot hết hạn sau split_bot_ttl_days ngày
                  # (lượt sau xét lại); không bao giờ xếp bot: ví dev, ví ghim tay (flags.csv), watch.txt, split_bot_exempt
                  # (vd. ví đầu nậu CTO / ví niềm tin). split_bot_watch: 'rotate' = ví gửi bot vẫn theo dõi xoay vòng.
                  "split_bot_early_frac": 0.5, "split_bot_same_sol_pct": 30, "split_bot_ttl_days": 14,
                  "split_bot_exempt": [], "split_bot_watch": "rotate",
                  # v20.5: chỉ xét lệnh mua trong N ngày gần nhất (0 = theo split_bot_ttl_days); last_seen = lệnh mua mới nhất
                  "split_bot_eval_days": 0,
                  # v20.7: MÁY TẠO COIN nội bộ (vd. FakeBot -> FakeCr): ví gửi cụm chia tiền mà >= coin_factory_min_tokens token
                  # (và >= coin_factory_min_share phần token đã rõ người tạo) do 1 ví nó cấp tiền tạo -> gộp các dòng cảnh báo
                  # của nó thành 1 dòng 'máy tạo coin' / lượt + gợi ý ví tạo token làm ví dev (KHÔNG tự thêm). 0 = tắt.
                  "coin_factory_min_tokens": 5, "coin_factory_min_share": 0.6,
                  # v20.8: ví XOAY VÒNG tải tối đa rotation_max_tx_per_wallet giao dịch / lượt (cũ trước, con trỏ đi tiếp –
                  # không mất giao dịch); ví dev / ví ưu tiên vẫn max_tx_per_wallet_run (300). 0 = như ví khác
                  "rotation_max_tx_per_wallet": 100,
                  # v20.8: ví xoay vòng KHÔNG nối ví dev chỉ được tối đa unlinked_time_share_max phần thời gian còn lại
                  # (chạy SAU ví có nối ví dev). 0 = không tách
                  "unlinked_time_share_max": 0.2,
                  # v20.8: lùi lịch ví ngủ (chỉ ví xoay vòng): >= dormant_after_empty lần kiểm tra liên tiếp không có giao
                  # dịch mới -> bỏ qua 1, 2, 4… lượt (tối đa dormant_max_skip). Không áp cho ví dev, cờ đỏ, ghim tay,
                  # watch.txt, ví vừa có cảnh báo. 0 = tắt
                  "dormant_after_empty": 3, "dormant_max_skip": 4,
                  # v20.8 (review 10): ví 'nhận từ cụm chia tiền' / 'cờ cam' ở tầng > low_tier_hop, không có cảnh báo gần
                  # đây -> xoay vòng TẦN SUẤT THẤP (1 / low_tier_every lượt), KHÔNG bỏ khỏi danh sách theo dõi. 0 = tắt
                  "low_tier_hop": 5, "low_tier_every": 3,
                  # v20.8 (review 9): màn hình gộp 1 dòng / ví khi ví CÓ nối ví dev có >= botlike_collapse_min dòng mua sớm
                  # trong lượt (vẫn ĐỎ, tag 'giống bot, có nối dev'; alerts.csv giữ từng dòng). Giao dịch cũ hơn
                  # old_tx_hours giờ in nhóm riêng. 0 = tắt gộp
                  "botlike_collapse_min": 10, "old_tx_hours": 72,
                  "keep_red_behind_service": True, "keep_red_behind_service_days": 3, "credit_budget": 12000, "parallel_wallets": 3, "max_sig_pages_per_wallet": 5, "dust_sol": 0.05, "show_dust": False,
                  "sniper_min_tokens": 5, "sniper_window_days": 7, "sniper_level": "yellow", "levels": {"token_create": "red", "pool_create": "red", "early_buy": "red",
                  "new_wallet": "orange", "consolidation": "orange", "reactivated": "orange", "split_then_buy": "red"}}

SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_cursor (address TEXT PRIMARY KEY, last_sig TEXT, last_time INTEGER, checked_at REAL);
CREATE TABLE IF NOT EXISTS alert_backoff (address TEXT PRIMARY KEY, n_empty INTEGER, skip_left INTEGER);
CREATE TABLE IF NOT EXISTS ever_bot (address TEXT PRIMARY KEY, first_seen REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, created REAL, run_id TEXT, row TEXT);
CREATE TABLE IF NOT EXISTS alert_buys (wallet TEXT, mint TEXT, sig TEXT, time INTEGER, sol REAL, early INTEGER,
    PRIMARY KEY (wallet, mint, sig));
CREATE TABLE IF NOT EXISTS alert_out (sig TEXT, src TEXT, dst TEXT, sol REAL, time INTEGER, PRIMARY KEY (sig, src, dst));
CREATE TABLE IF NOT EXISTS mint_info (mint TEXT PRIMARY KEY, created INTEGER, creator TEXT, exact INTEGER);
CREATE TABLE IF NOT EXISTS alert_meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS watch_flag_seen (address TEXT PRIMARY KEY, level TEXT, last_seen REAL);
CREATE TABLE IF NOT EXISTS mint_meta (mint TEXT PRIMARY KEY, decimals INTEGER, exists_ INTEGER, checked REAL);
CREATE TABLE IF NOT EXISTS alert_nodes (address TEXT, seed TEXT, sender TEXT, sol REAL, sig TEXT, time INTEGER,
    PRIMARY KEY (address, seed));
CREATE TABLE IF NOT EXISTS bot_wallets (address TEXT PRIMARY KEY, kind TEXT, sender TEXT, n_tokens INTEGER, last_seen REAL);
CREATE TABLE IF NOT EXISTS bot_summarized (key TEXT PRIMARY KEY, sender TEXT, mint TEXT, at REAL);
"""


def alert_key(r: dict) -> tuple:
    """v20.3: khoá trùng của 1 cảnh báo = (giao dịch, ví, loại, token)."""
    return (r.get("sig") or "", r.get("wallet") or "", r.get("signal") or "", r.get("mint") or "")


def dedup_alerts(rows: list[dict]) -> list[dict]:
    """v20.3: bỏ cảnh báo trùng y hệt (cùng giao dịch, ví, loại, token) – giữ dòng đầu, gộp ví mua của 'chia tiền rồi
    cùng mua' và giữ mức MẠNH nếu một trong các bản là MẠNH. Dòng không có chữ ký (tổng hợp) giữ nguyên."""
    out, seen = [], {}
    for r in rows:
        if not r.get("sig"):
            out.append(r)
            continue
        k = alert_key(r)
        if k in seen:
            m = seen[k]
            if r.get("buyers"):
                m["buyers"] = sorted(set(m.get("buyers") or []) | set(r["buyers"]))
            m["strong"] = bool(m.get("strong") or r.get("strong"))
            if len(r.get("origin") or "") > len(m.get("origin") or ""):
                m["origin"] = r["origin"]
            # v20.4 (L5): 2 nhóm ví dev khác nhau cùng giao dịch/ví/token -> giữ cả 2 nhóm (không mất thông tin)
            gs = {x for x in ([m.get("group")] + list(m.get("groups") or []) + [r.get("group")] + list(r.get("groups") or []))
                  if x}
            if len(gs) > 1:
                m["groups"] = sorted(gs)
                extra = [g for g in sorted(gs) if g not in (m.get("note") or "")]
                if extra:
                    m["note"] = (m.get("note") or "") + " · nhóm ví dev: " + ", ".join(f"{g[:4]}…{g[-4:]}" for g in sorted(gs))
            continue
        seen[k] = r
        out.append(r)
    return out


def bot_wallets(conn, ar: dict | None = None, now: float | None = None, exempt=None) -> dict[str, str]:
    """v20.3: {ví: 'sender' | 'buyer'} – ví gửi của cụm chia tiền bị nhận diện là bot bắn tỉa + các ví mua của cụm.
    v20.4: chỉ nhãn còn hạn (last_seen trong split_bot_ttl_days ngày; 0 = không hết hạn), bỏ ví miễn trừ."""
    if conn is None:
        return {}
    conn.executescript(SCHEMA)
    a_ = ar or DEFAULT_ALERTS
    ttl = float(a_.get("split_bot_ttl_days", DEFAULT_ALERTS["split_bot_ttl_days"]) or 0)
    cut = ((now or time.time()) - ttl * 86400) if ttl else -1
    ex = set(exempt or ()) | set(a_.get("split_bot_exempt") or ())
    return {a: k for a, k, ls in conn.execute("SELECT address, kind, last_seen FROM bot_wallets")
            if (ls or 0) >= cut and a not in ex}


def alert_rules(rules: dict) -> dict:
    a = json.loads(json.dumps(DEFAULT_ALERTS))
    user = (rules or {}).get("alerts") or {}
    for k, v in user.items():
        if k == "levels" and isinstance(v, dict):
            a["levels"].update(v)
        elif not k.startswith("_"):
            a[k] = v
    a["idle_days"] = ((rules or {}).get("reactivated") or {}).get("idle_days", 30)
    # v20.9 (N1): hoạt động lại ở LẦN KIỂM TRA ĐẦU – xét khoảng trống trong trang chữ ký đã tải, giao dịch sau khoảng
    # trống nằm trong N ngày qua. Mặc định trong mã (KHÔNG ghi vào flag_rules.json); ghi đè: alerts.reactivated_lookback_days
    a.setdefault("reactivated_lookback_days", 7)
    return a


def signal_name(sig: str, ar: dict) -> str:
    try:
        return SIGNAL_VI[sig].format(**ar)
    except Exception:
        return sig


# ------------------------------------------------------------------ phân tích 1 giao dịch
_keys = keys_with_signer  # v15: dùng chung tracer/txutil.py


def log_instructions(logs: list[str]) -> list[tuple[str, str, int]]:
    """[(program_id, tên lệnh viết thường, độ sâu)] theo ngăn xếp invoke trong logMessages."""
    stack, out = [], []
    for ln in logs or []:
        m = re.match(r"^Program (\w+) invoke \[(\d+)\]", ln)
        if m:
            stack.append(m.group(1))
            continue
        if re.match(r"^Program \w+ (success|failed)", ln):
            if stack:
                stack.pop()
            continue
        if not stack:
            continue
        m = re.match(r"^Program log: Instruction: (\w+)", ln)
        if m:
            out.append((stack[-1], m.group(1).lower(), len(stack)))
            continue
        m = re.match(r"^Program log: (initialize2)\b", ln)  # Raydium AMM v4 (không phải Anchor)
        if m:
            out.append((stack[-1], "initialize2", len(stack)))
    return out


def analyze_tx(tx: dict, wallet: str) -> dict:
    """Trả về {'creates': [mint], 'pools': [(dex, lệnh, mint)], 'buys': [(mint, sol)], 'out': [(dst, sol)],
    'signer': bool, 'time': int}."""
    meta = tx.get("meta") or {}
    res = {"creates": [], "pools": [], "lp_info": [], "buys": [], "out": [], "in": [], "time": tx.get("blockTime"),
           "signer": False, "err": meta.get("err") is not None}
    if res["err"]:
        return res
    keys = _keys(tx)
    res["signer"] = any(a == wallet and s for a, s in keys)
    ixs = log_instructions(meta.get("logMessages") or [])
    bals = (meta.get("preTokenBalances") or []) + (meta.get("postTokenBalances") or [])
    mints = [b.get("mint") for b in bals if b.get("mint") and b.get("mint") not in (WSOL_MINT, *STABLE_MINTS)]
    main_mint = max(set(mints), key=mints.count) if mints else ""
    created = set()
    if res["signer"]:
        # token mới: lệnh spl-token initializeMint (jsonParsed) hoặc pump.fun Create
        for grp in [tx.get("transaction", {}).get("message", {}).get("instructions") or []] + \
                [g.get("instructions") or [] for g in meta.get("innerInstructions") or []]:
            for ins in grp:
                p = ins.get("parsed")
                if isinstance(p, dict) and ins.get("programId") in TOKEN_PROGRAMS and \
                        p.get("type") in ("initializeMint", "initializeMint2"):
                    info = p.get("info") or {}
                    if info.get("decimals") is None or int(info["decimals"]) > 0:  # decimals 0 = NFT (vị thế CLMM, ...) -> không phải token
                        created.add(info.get("mint"))
                    else:
                        res.setdefault("nft_mints", []).append(info.get("mint"))
        pump_create = any(pid == PUMPFUN and name in CREATE_IX for pid, name, _ in ixs)
        if pump_create and not created and main_mint:
            created.add(main_mint)
        created.discard(None)
        res["creates"] = sorted(created)
        seen = set()
        for pid, name, _ in ixs:
            if pid in POOL_PROGRAMS and (POOL_IX_RE.match(name) or (pid == PUMPFUN and name.startswith("migrat"))):
                if pid == PUMPFUN and name in CREATE_IX:
                    continue
                k = (POOL_PROGRAMS[pid], name)
                if k not in seen:
                    seen.add(k)
                    (res["pools"] if is_launch(POOL_PROGRAMS[pid], name) else res["lp_info"]).append(
                        (POOL_PROGRAMS[pid], name, main_mint))
        if (res["pools"] or res["lp_info"]) and not pump_create:
            # InitializeMint trong lệnh tạo pool = mint LP, không phải token mới
            res["creates"] = []
            created = set()
    # mua: số dư token (không phải SOL/stable) của ví tăng, SOL của ví giảm, có gọi DEX/launchpad
    progs = {pid for pid, _, _ in ixs}
    if progs & set(SWAP_PROGRAMS):
        idx = next((i for i, (a, _) in enumerate(keys) if a == wallet), None)
        sol_spent = 0.0
        if idx is not None and idx < len(meta.get("preBalances") or []):
            sol_spent = (meta["preBalances"][idx] - meta["postBalances"][idx]) / 1e9
        def amt(lst, mint):
            return token_bal(lst, mint, wallet)
        wsol_spent = amt(meta.get("preTokenBalances"), WSOL_MINT) - amt(meta.get("postTokenBalances"), WSOL_MINT)
        spent = sol_spent + max(0.0, wsol_spent)
        for mint in sorted({b.get("mint") for b in meta.get("postTokenBalances") or [] if b.get("owner") == wallet}):
            if not mint or mint in (WSOL_MINT, *STABLE_MINTS) or mint in created:
                continue
            if amt(meta.get("postTokenBalances"), mint) > amt(meta.get("preTokenBalances"), mint) and spent > 0.001:
                res["buys"].append((mint, round(spent, 4)))
    # v15: mua qua bot/router (bot/relayer trả SOL, ví không mất SOL) – token đi thẳng từ pool tới ví
    got = {m for m, _ in res["buys"]}
    for mint in sorted({b.get("mint") for b in meta.get("postTokenBalances") or [] if b.get("owner") == wallet}):
        if not mint or mint in got or mint in (WSOL_MINT, *STABLE_MINTS) or mint in created:
            continue
        rd, pool_sol, _ = router_trade(tx, mint, wallet)
        if rd > 0:
            res["buys"].append((mint, round(pool_sol, 4)))
            res.setdefault("router_buys", []).append(mint)
    p = parse_transaction(tx, None)
    if p and not p.is_swap:
        for t in p.transfers:
            if t.asset == "SOL" and t.src == wallet and t.dst != wallet:
                res["out"].append((t.dst, t.amount))
            elif t.asset == "SOL" and t.dst == wallet and t.src != wallet:
                res["in"].append((t.src, t.amount))
    return res


# ------------------------------------------------------------------ mạng lưới & danh sách theo dõi
def network_from_results(results: list[dict]) -> dict:
    """Ví trong mọi bản đồ: {addr: {seeds, path, type, stop_reason, label}} + cụm chia tiền."""
    net, splits = {}, []
    for d in results:
        seed = d["meta"]["seed_info"]["address"]
        for n in d["nodes"]:
            e = net.setdefault(n["id"], {"seeds": [], "path": [], "type": n["type"], "stop_reason": n.get("stop_reason", ""),
                                         "label": n.get("label", "")})
            if seed not in e["seeds"]:
                e["seeds"].append(seed)
            if not e["path"] and n.get("paths"):
                e["path"] = n["paths"][0]
            dd = (n.get("depth_by_seed") or {}).get(seed)
            if dd is not None:
                e.setdefault("depth_by_seed", {})[seed] = dd
            ps = [p for p in (n.get("paths") or []) if p and p[0] == seed]
            if ps:  # đường đi RIÊNG của từng bản đồ (v12: không gán đường của dev A cho dev B)
                pb = e.setdefault("paths_by_seed", {})
                if seed not in pb or len(ps[0]) < len(pb[seed]):
                    pb[seed] = list(ps[0])
            if n["type"] in ("cex", "stop") or n.get("stop_reason") in ("hub", "service", "service_suspect"):
                e["excluded"] = True
            if n.get("behind_service"):  # v19.1b: chỉ nối tới ví dev qua ví dịch vụ -> không theo dõi
                e["behind"] = e.get("behind", True) and True
            else:
                e["behind"] = False
            for i, c in enumerate(n.get("splits") or []):
                splits.append({"id": f"{n['id']}:{c.get('start')}", "sender": n["id"], "dsts": c.get("dsts") or [],
                               "seed": seed})
    return {"nodes": net, "splits": splits}


def recent_watch_extra(conn, days: float = 30, now=None, linked_only: bool = False) -> dict[str, str]:
    """Ví có cảnh báo hoặc cờ đỏ/cam trong `days` ngày qua + mọi ví mua trong nhóm 'chia tiền rồi cùng mua'."""
    if conn is None or not days:
        return {}
    conn.executescript(SCHEMA)
    cut = (now or time.time()) - days * 86400
    out: dict[str, str] = {}
    for (row,) in conn.execute("SELECT row FROM alerts WHERE created >= ?", (cut,)):
        try:
            r = json.loads(row)
        except Exception:
            continue
        if linked_only and not r.get("origin"):
            continue  # v19: cảnh báo không nối ví dev nào -> không kéo ví đó vào theo dõi (tránh vòng nhiễu tự sinh)
        if r.get("wallet"):
            out.setdefault(r["wallet"], f"có cảnh báo ≤ {days:g} ngày")
        for b in r.get("buyers") or []:
            out.setdefault(b, "ví mua trong nhóm chia-tiền-rồi-mua")
    for a, lv in conn.execute("SELECT address, level FROM watch_flag_seen WHERE last_seen >= ?", (cut,)):
        out.setdefault(a, f"cờ {lv} ≤ {days:g} ngày")
    return out


def _silent(conn, a: str, days: float, now=None) -> bool:
    """Ví không có giao dịch mới nào trong `days` ngày (theo bộ nhớ cảnh báo). Chưa có dữ liệu -> coi là im."""
    r = conn.execute("SELECT last_time FROM alert_cursor WHERE address=?", (a,)).fetchone()
    lt = r[0] if r else None
    return not lt or (now or time.time()) - lt >= days * 86400


def priority_wallets(conn, days: float, now=None) -> set:
    """v19: ví vừa có cảnh báo trong `days` ngày -> kiểm tra MỌI lần chạy."""
    if conn is None or not days:
        return set()
    conn.executescript(SCHEMA)
    cut = (now or time.time()) - days * 86400
    out = set()
    for (row,) in conn.execute("SELECT row FROM alerts WHERE created >= ?", (cut,)):
        try:
            r = json.loads(row)
        except Exception:
            continue
        if r.get("wallet") and r.get("origin"):
            out.add(r["wallet"])
    return out


def known_snipers(conn) -> set:
    """Ví đã bị đánh dấu nghi bot bắn tỉa trong bộ nhớ cảnh báo."""
    conn.executescript(SCHEMA)
    return {w for (w,) in conn.execute(
        "SELECT DISTINCT json_extract(row,'$.wallet') FROM alerts WHERE key LIKE '%|early_buy|%' "
        "AND json_extract(row,'$.note') LIKE '%bắn tỉa%'") if w}


def build_watch(seeds: list[str], flags_current: Path, watch_txt: Path, manual: dict, net: dict, labels,
                include_split_recipients: bool = True, conn=None, recent_days: float = 30, now=None,
                drop_snipers: bool = True, sniper_silent_days: float = 7, watch_unlinked: bool = True,
                keep_red_days: float = 0, bot_ar: dict | None = None) -> dict[str, str]:
    """{địa chỉ: lý do theo dõi}. Loại ví sàn / dịch vụ / hub."""
    from .labels import is_valid_address
    w: dict[str, str] = {}
    for s in seeds:
        w[s] = "ví dev"
    if conn is not None:
        conn.executescript(SCHEMA)
    if flags_current.exists():
        for r in csv.DictReader(flags_current.read_text(encoding="utf-8-sig").splitlines()):
            if r.get("level") in ("red", "orange") and is_valid_address(r.get("address", "")):
                w.setdefault(r["address"], f"cờ {r['level']}")
                if conn is not None:  # nhớ cờ để vẫn theo dõi 30 ngày dù cờ sau đó mất
                    conn.execute("INSERT OR REPLACE INTO watch_flag_seen VALUES (?,?,?)",
                                 (r["address"], r["level"], now or time.time()))
        if conn is not None:
            conn.commit()
    for a, why in recent_watch_extra(conn, recent_days, now, linked_only=not watch_unlinked).items():
        if is_valid_address(a):
            w.setdefault(a, why)
    from .flags import watch_entries
    for a, note in watch_entries(watch_txt, now).items():  # v15: bỏ dòng 'hết hạn' đã qua
        w.setdefault(a, "watch.txt (quét holder)" if "holder" in note else "watch.txt")
    for a, m in (manual or {}).items():
        if m.get("level") != "ignore":
            w.setdefault(a, "ghim tay")
        else:
            w.pop(a, None)
    if include_split_recipients:
        for c in net["splits"]:
            for a in c["dsts"]:
                w.setdefault(a, "nhận từ cụm chia tiền")
    if conn is not None and drop_snipers:  # bot bắn tỉa đã biết: không theo dõi (trừ ví dev / watch.txt / ghim tay)
        keep_ = set(seeds) | {a for a, m in (manual or {}).items() if m.get("level") != "ignore"}
        keep_ |= set(watch_entries(watch_txt, now))
        for a in known_snipers(conn) - keep_:
            # v19: chỉ bỏ ví bắn tỉa đã IM >= sniper_silent_days ngày (0 = bỏ mọi ví bắn tỉa như trước)
            if sniper_silent_days and not _silent(conn, a, sniper_silent_days, now):
                continue
            w.pop(a, None)
    bot_keep: set = set()
    if conn is not None:
        # v20.3: bot bắn tỉa (cụm chia tiền mua hàng loạt token) không tính lý do 'cờ cam'.
        # v20.4: nhãn bot có hạn (split_bot_ttl_days) nên KHÔNG bỏ hẳn: ví gửi bot vẫn theo dõi XOAY VÒNG (để lượt sau xét
        # lại), ví mua của cụm bot tạm bỏ tới khi nhãn hết hạn. bot_watch='drop' -> bỏ cả ví gửi (như v20.3).
        keep_ = set(seeds) | {a for a, m in (manual or {}).items() if m.get("level") != "ignore"}
        keep_ |= set(watch_entries(watch_txt, now))
        bw = bot_wallets(conn, bot_ar, now, exempt=keep_)
        for a, kind in bw.items():
            if kind == "sender" and (bot_ar or DEFAULT_ALERTS).get("split_bot_watch", "rotate") == "rotate":
                # v20.5 (L-e): chỉ thêm ví gửi còn trong bản đồ (hoặc đã có lý do khác); giữ lý do cũ (vd. 'cờ red') + nối thêm
                if a in w:
                    # 'cờ cam' của bot bị thổi phồng bởi chính luật chia tiền (v20.3) -> thay; lý do khác (vd. 'cờ red') giữ
                    if w[a] == "cờ orange":
                        w[a] = BOT_WATCH_REASON
                    elif BOT_WATCH_REASON not in w[a]:
                        w[a] = f"{w[a]} + {BOT_WATCH_REASON}"
                    bot_keep.add(a)
                elif a in net["nodes"]:
                    w[a] = BOT_WATCH_REASON
                    bot_keep.add(a)
            else:
                w.pop(a, None)
        bots_ = set(bw) - bot_keep
    else:
        bots_ = set()
    keep_red = red_alert_wallets(conn, keep_red_days, now) if (conn is not None and keep_red_days) else set()
    for a in keep_red:  # ví (hoặc ví mua cùng) của cảnh báo ĐỎ gần đây nằm trong bản đồ -> ứng viên theo dõi
        if (net["nodes"].get(a) or {}).get("behind"):
            w.setdefault(a, RED_BEHIND_REASON.format(days=keep_red_days))
    out = {}
    for a, why in w.items():
        n = net["nodes"].get(a) or {}
        hard = n.get("excluded") or (labels and labels.is_stop(a)) or a in IGNORE_ADDRESSES
        if a in seeds:
            out[a] = why
        elif hard or a in bots_:
            continue
        elif n.get("behind"):
            # v20: ví sau ví dịch vụ nhưng vừa có cảnh báo ĐỎ trong keep_red_days ngày -> vẫn theo dõi
            if a in keep_red:
                out[a] = RED_BEHIND_REASON.format(days=keep_red_days)
        else:
            out[a] = why
    return out


RED_BEHIND_REASON = "cảnh báo đỏ ≤ {days:g} ngày (sau ví dịch vụ – vẫn theo dõi)"
BOT_WATCH_REASON = "nghi bot bắn tỉa (chỉ xoay vòng, tự xét lại)"


def red_alert_wallets(conn, days: float, now=None) -> set:
    """v20: ví có cảnh báo mức ĐỎ trong `days` ngày qua (theo bộ nhớ cảnh báo)."""
    if conn is None or not days:
        return set()
    conn.executescript(SCHEMA)
    cut = (now or time.time()) - float(days) * 86400
    out = set()
    for (row,) in conn.execute("SELECT row FROM alerts WHERE created >= ?", (cut,)):
        try:
            r = json.loads(row)
        except Exception:  # noqa: BLE001
            continue
        if r.get("level") == "red" and r.get("wallet") and (r.get("ts") or cut) >= cut:
            out.add(r["wallet"])
            for b in r.get("buyers") or []:
                out.add(b)
    return out


# ------------------------------------------------------------------ bộ kiểm tra
class AlertChecker:
    def __init__(self, conn, rpc, ar: dict, net: dict, labels=None, seeds: dict | None = None, log=print, now=None):
        self.c = conn
        self.c.executescript(SCHEMA)
        self.rpc = rpc
        self.ar = ar
        self.net = net
        self.labels = labels
        self.seeds = seeds or {}
        self.log = log
        self.now = now or time.time()
        self.run_id = datetime.fromtimestamp(self.now, TZ).strftime("%Y%m%d_%H%M%S")
        self.new: list[dict] = []
        self.info: list[dict] = []  # thêm thanh khoản / mở vị thế CLMM-DLMM: chỉ ghi thông tin (lp_info.csv)
        self.updated = 0
        self.errors: list[str] = []
        self.checked = 0
        self.new_txs = 0

    # -- tiện ích
    def _path(self, a):
        n = self.net["nodes"].get(a) or {}
        return n.get("path") or [a]

    def _origin(self, a):
        n = self.net["nodes"].get(a) or {}
        ss = n.get("seeds") or ([a] if a in self.seeds else [])
        return [self.seeds.get(s, {}).get("label", s[:6]) + f" ({s[:4]}…{s[-4:]})" for s in ss]

    def _via_split(self, a) -> str:
        """v20.9.1 (P1-2, L-b): ví KHÔNG có trên bản đồ nhưng được theo dõi vì nhận từ cụm chia tiền của 1 ví trên bản đồ
        -> '(nối qua cụm chia tiền của Fake…Spl1·Dev Token EXAMPLE_A)'. Chỉ để HIỂN THỊ (không đổi cột origin / mức)."""
        m = getattr(self, "_split_src", None)
        if m is None:
            m = self._split_src = {}
            for c in (self.net or {}).get("splits") or []:
                snd = c.get("sender") or ""
                for d in c.get("dsts") or ():
                    m.setdefault(d, snd)
        snd = m.get(a)
        if not snd:
            return ""
        devs = self._origin(snd)
        dv = (" | ".join(re.sub(r"\s*\(.*?\)\s*$", "", x).strip() for x in devs)) if devs else "dev"
        return f"(nối qua cụm chia tiền của {snd[:4]}…{snd[-4:]}·{dv})"

    def _via_kw(self, wallet) -> dict:
        p = self._path(wallet)
        if self._origin(p[0] if p else wallet) or self._origin(wallet):
            return {}
        v = self._via_split(wallet)
        return {"via_split": v} if v else {}

    def _row(self, signal, wallet, t, sig="", mint="", sol=None, strong=False, note="", path=None, level=None):
        lvl = level or self.ar["levels"].get(signal, "red")
        p = path or self._path(wallet)
        return {"time": datetime.fromtimestamp(t or self.now, TZ).strftime("%Y-%m-%d %H:%M:%S"), "ts": t or self.now,
                "level": lvl, "signal": signal, "signal_name": signal_name(signal, self.ar), "wallet": wallet,
                "mint": mint, "sol": round(sol, 4) if sol is not None else "",
                "origin": " | ".join(self._origin(p[0] if p else wallet) or self._origin(wallet)),
                "path": " → ".join(p), "sig": sig, "strong": bool(strong), "note": note,
                "solscan": f"https://solscan.io/tx/{sig}" if sig else f"https://solscan.io/account/{wallet}",
                **self._via_kw(wallet)}

    def is_sniper(self, a: str, t=None) -> bool:
        """Ví KHÔNG có đường tới ví dev nào mà mua sớm >= N token khác nhau trong 7 ngày -> nghi bot bắn tỉa."""
        if self._origin(a):
            return False
        t = t or self.now
        win = float(self.ar["sniper_window_days"]) * 86400
        ts = sorted(r[0] for r in self.c.execute(
            "SELECT MIN(time) FROM alert_buys WHERE wallet=? AND early=1 GROUP BY mint", (a,)))
        n = int(self.ar["sniper_min_tokens"])
        return any(ts[i + n - 1] - ts[i] <= win for i in range(len(ts) - n + 1))

    def _emit(self, key, signal, wallet, t, sig="", mint="", sol=None, strong=False, note="", path=None, level=None,
              name=None):
        if self.c.execute("SELECT 1 FROM alerts WHERE key=?", (key,)).fetchone():
            return None
        lvl = level or self.ar["levels"].get(signal, "red")
        p = path or self._path(wallet)
        row = {"time": datetime.fromtimestamp(t or self.now, TZ).strftime("%Y-%m-%d %H:%M:%S"), "ts": t or self.now,
               "level": lvl, "signal": signal, "signal_name": name or signal_name(signal, self.ar), "wallet": wallet,
               "mint": mint, "sol": round(sol, 4) if sol is not None else "", "origin": " | ".join(self._origin(p[0] if p else wallet) or self._origin(wallet)),
               "path": " → ".join(p), "sig": sig, "strong": bool(strong), "note": note,
               "solscan": f"https://solscan.io/tx/{sig}" if sig else f"https://solscan.io/account/{wallet}",
               **self._via_kw(wallet)}
        self.c.execute("INSERT INTO alerts VALUES (?,?,?,?)", (key, self.now, self.run_id, json.dumps(row, ensure_ascii=False)))
        self.new.append(row)
        return row

    def mint_created(self, mint: str, buy_time: int, window_s: int):
        """Thời điểm tạo token. Lật trang chữ ký của mint từ mới -> cũ; dừng khi tới đầu (chính xác) hoặc
        khi đã cũ hơn buy_time - window (chắc chắn KHÔNG phải mua sớm)."""
        r = self.c.execute("SELECT created, exact FROM mint_info WHERE mint=?", (mint,)).fetchone()
        if r and (r[1] or (r[0] and r[0] < buy_time - window_s)):
            return r[0], bool(r[1])
        if self._over():  # v19.1: hết giờ -> không tra tuổi token (tốn tới 10 trang), lần sau tra
            return (r[0] if r else None), False
        before, oldest = None, None
        for _ in range(int(self.ar["mint_age_max_pages"])):
            page = self.rpc.get_signatures(mint, before=before)
            if not page:
                break
            oldest = page[-1].get("blockTime") or oldest
            before = page[-1]["signature"]
            if len(page) < 1000:
                self.c.execute("INSERT OR REPLACE INTO mint_info VALUES (?,?,?,1)", (mint, oldest, ""))
                return oldest, True
            if oldest and oldest < buy_time - window_s:
                break
        self.c.execute("INSERT OR REPLACE INTO mint_info VALUES (?,?,?,0)", (mint, oldest, ""))
        return oldest, False

    def _cursor(self, a):
        """(last_sig, last_time) con trỏ cảnh báo của ví – ĐỌC bộ nhớ, chỉ gọi ở luồng chính."""
        return self.c.execute("SELECT last_sig, last_time FROM alert_cursor WHERE address=?", (a,)).fetchone()

    def _new_sigs(self, a, cur="__doc_bo_nho__", is_seed=None):
        """Chữ ký MỚI kể từ con trỏ (mới -> cũ). v19.1: lật trang tới con trỏ (tối đa max_sig_pages_per_wallet trang),
        con trỏ chỉ được dời tới giao dịch đã xử lý xong (check_wallet) -> phần còn lại lần sau đi tiếp.
        v20: chỉ gọi RPC (không đụng bộ nhớ) khi `cur` được truyền sẵn -> chạy được ở luồng phụ (tải trước song song)."""
        if isinstance(cur, str) and cur == "__doc_bo_nho__":
            cur = self._cursor(a)
        seed_ = (a in self.seeds) if is_seed is None else is_seed
        if cur and cur[0]:
            out, before = [], None
            for _ in range(max(1, int(self.ar.get("max_sig_pages_per_wallet", 5) or 1))):
                if self._over(seed_):
                    break
                page = self.rpc.get_signatures(a, before=before, until=cur[0])
                if not page:
                    break
                out += page
                before = page[-1]["signature"]
                if len(page) < 1000:
                    break
            return out, cur[1]
        page = self.rpc.get_signatures(a, limit=int(self.ar["first_check_max_sigs"])) or []
        since = self.now - float(self.ar["first_check_hours"]) * 3600
        # lần đầu: chỉ xét giao dịch trong N giờ qua (con trỏ đặt sau khi xử lý)
        win = [p for p in page if (p.get("blockTime") or 0) >= since]
        # v20.9 (N1): mốc cũ = giao dịch mới nhất CŨ HƠN cửa sổ trong chính trang đã tải (không tốn thêm request)
        prev = (page[len(win)].get("blockTime") or None) if win and len(win) < len(page) else None
        return win or page[:1], prev, self._reactivation_gaps(page)

    def _reactivation_gaps(self, page) -> list[tuple[str, int, float]]:
        """v20.9 (N1): [(chữ ký, giờ, số ngày im)] – khoảng trống > idle_days giữa 2 chữ ký liền nhau trong trang
        (mới -> cũ), giao dịch SAU khoảng trống nằm trong reactivated_lookback_days. Chỉ đọc trang đã có, không gọi RPC."""
        idle = float(self.ar.get("idle_days", 30) or 0) * 86400
        lb = self.now - float(self.ar.get("reactivated_lookback_days", 7) or 0) * 86400
        out = []
        for newer, older in zip(page, page[1:]):
            tn, to = newer.get("blockTime"), older.get("blockTime")
            if tn and to and tn >= lb and tn - to > idle and not newer.get("err"):
                out.append((newer["signature"], int(tn), (tn - to) / 86400))
        return out

    def recheck_reactivated(self, wallets, max_n: int = 50, limit: int = 1000) -> dict:
        """v20.9.1 (P2, --recheck-reactivated – mặc định TẮT): kiểm lại MỘT lần các ví có cờ 'Hoạt động lại' gần đây mà
        con trỏ cảnh báo đã đặt SAU ngày hoạt động lại (cursor_after – từ trước v20.9 không phát được). Mỗi ví đúng 1
        getSignaturesForAddress, tối đa max_n ví, KHÔNG đổi con trỏ; tìm khoảng im như lần kiểm tra đầu và phát tối đa 1
        cảnh báo / ví với CÙNG khoá {chữ ký}|reactivated|{ví} (đã có -> không phát lại).
        wallets = [(ví, ngày, loại)] của reactivation_report (chỉ lấy loại cursor_after)."""
        res = {"checked": 0, "emitted": 0, "requests": 0, "errors": 0, "skipped": 0}
        todo = [w[0] for w in (wallets or ()) if len(w) > 2 and w[2] == "cursor_after" and w[0]]
        todo = list(dict.fromkeys(todo))
        res["skipped"] = max(0, len(todo) - max(0, int(max_n)))
        for a in todo[: max(0, int(max_n))]:
            try:
                res["requests"] += 1
                page = self.rpc.get_signatures(a, limit=int(limit)) or []
            except Exception:  # noqa: BLE001 – lỗi 1 ví không dừng phần còn lại
                res["errors"] += 1
                continue
            res["checked"] += 1
            gaps = self._reactivation_gaps(page)
            if not gaps:
                continue
            sig_, t_, d_ = max(gaps, key=lambda g: g[1])
            if self._emit(f"{sig_}|reactivated|{a}", "reactivated", a, t_, sig_,
                          note=f"im {d_:.0f} ngày (kiểm lại --recheck-reactivated)") is not None:
                res["emitted"] += 1
                self.react_wallets = getattr(self, "react_wallets", []) + [a]
        return res

    def _over(self, is_seed=None) -> bool:
        """v19.1: đã hết giờ bước cảnh báo? (ví dev không bị cắt giữa chừng). v20: is_seed truyền thẳng (an toàn đa luồng)."""
        dl = getattr(self, "deadline", None)
        if self.rpc_stop():  # v19.1c: dừng do RPC áp cho CẢ ví dev
            return True
        from .rpc import stop_requested
        if stop_requested():  # v20.1: luồng phụ được yêu cầu dừng (Ctrl+C) – kiểm tra giữa các trang / lô
            return True
        seed_ = getattr(self, "_cur_is_seed", False) if is_seed is None else is_seed
        return bool(dl) and time.time() > dl and not seed_

    def fetch_wallet(self, a, cur, is_seed: bool) -> dict:
        """v20: phần TẢI của check_wallet – chỉ gọi RPC (getSignatures + getTransaction), không đọc/ghi bộ nhớ.
        Chạy được ở luồng phụ để tải trước ví kế tiếp trong khi luồng chính phân tích ví hiện tại.
        v20.3: đo credit của riêng ví này (đếm theo luồng) -> credit thực dùng theo ví dev trong run_log."""
        from .rpc import credit_meter
        with credit_meter() as m:
            f = self._fetch_wallet(a, cur, is_seed)
        if threading.current_thread() is not threading.main_thread():
            f["credit"] = m.credits  # luồng phụ: luồng chính cộng phần này khi dùng kết quả
        return f

    def _dev_keys(self, a) -> list[str]:
        """Nhóm ví dev mà ví `a` thuộc về (theo bản đồ) – để chia credit cảnh báo theo nhóm."""
        n = self.net["nodes"].get(a) or {}
        ss = n.get("seeds") or ([a] if a in self.seeds else [])
        gof = getattr(self, "group_of", None) or {}
        return sorted({gof.get(s, s) for s in ss}) or ["(không nối ví dev)"]

    def _add_dev_credit(self, a, cr: float) -> None:
        if not cr:
            return
        ks = self._dev_keys(a)
        d = self.__dict__.setdefault("credit_by_dev", {})
        for k in ks:
            d[k] = d.get(k, 0.0) + cr / len(ks)

    def _fetch_wallet(self, a, cur, is_seed: bool) -> dict:
        r_ = self._new_sigs(a, cur, is_seed)
        page, prev_time = r_[0], r_[1]
        react = list(r_[2]) if len(r_) > 2 else []  # v20.9 (N1): chỉ có ở lần kiểm tra đầu
        first_check = not (cur and cur[0])
        old_first = list(reversed(page))  # cũ -> mới
        cap = int(self.ar.get("max_tx_per_wallet_run", 0) or 0)
        rcap = int(self.ar.get("rotation_max_tx_per_wallet", 0) or 0)
        if rcap and a in (getattr(self, "rot_set", None) or ()) and not is_seed:
            cap = min(cap, rcap) if cap else rcap  # v20.8: ví xoay vòng – ít hơn mỗi lượt, con trỏ đi tiếp
        todo = old_first[:cap] if cap else old_first
        fetched, done_upto, failed = [], -1, 0
        for i in range(0, len(todo), 10):
            if self._over(is_seed):
                break
            chunk = todo[i:i + 10]
            ok_sigs = [p["signature"] for p in chunk if not p.get("err")]
            txs = self.rpc.get_transactions(ok_sigs) if ok_sigs else []
            got = dict(zip(ok_sigs, txs))
            # v20: giao dịch tải lỗi (None sau khi hết lượt thử) KHÔNG được coi là đã xem: con trỏ chỉ dời tới giao dịch
            # cuối của đoạn LIÊN TỤC tải được; phần sau để lần chạy sau thử lại (không mất token_create / early_buy).
            for k, p in enumerate(chunk):
                if p.get("err"):
                    done_upto = i + k
                    continue
                tx = got.get(p["signature"])
                if tx is None:
                    failed = sum(1 for x in chunk[k:] if not x.get("err") and got.get(x["signature"]) is None)
                    break
                fetched.append((p["signature"], tx))
                done_upto = i + k
            if failed:
                break
        return {"page": page, "prev_time": prev_time, "todo": todo, "old_first": old_first, "fetched": fetched,
                "done_upto": done_upto, "failed": failed, "react": react, "first_check": first_check}

    def _apply_fetch(self, a, f: dict):
        """Luồng chính: dời con trỏ tới giao dịch cuối đã tải xong, ghi nhận ví còn dở."""
        page, todo, done_upto, old_first = f["page"], f["todo"], f["done_upto"], f["old_first"]
        if done_upto >= 0:
            self._set_cursor(a, [todo[done_upto]])
        elif page and (f["prev_time"] is None or f.get("first_check")) and not todo:
            self._set_cursor(a, page)
        self._pending_react = list(f.get("react") or [])  # v20.9 (N1): phát ở check_wallet (luồng chính)
        if f.get("failed"):
            self.load_failed = getattr(self, "load_failed", 0) + 1
            self.errors.append(f"{a[:6]}…: {f['failed']} giao dịch tải lỗi – giữ con trỏ, lần sau tải lại")
        self.partial = getattr(self, "partial", 0) + (1 if done_upto < len(old_first) - 1 else 0)
        if done_upto < len(old_first) - 1:
            self.partial_wallets = getattr(self, "partial_wallets", []) + [a]
        return f["fetched"], f["prev_time"]

    def _set_cursor(self, a, page):
        if page:
            self.c.execute("INSERT OR REPLACE INTO alert_cursor VALUES (?,?,?,?)",
                           (a, page[0]["signature"], page[0].get("blockTime"), self.now))
        else:
            self.c.execute("INSERT OR IGNORE INTO alert_cursor VALUES (?,?,?,?)", (a, None, None, self.now))

    def check_wallet(self, a: str, fetched: list[tuple[str, dict]] | None = None, prev_time=None, page=None,
                     prefetched: dict | None = None):
        """fetched (cho test): [(sig, tx)] đã có sẵn; nếu None thì gọi RPC.
        v19.1: xử lý tối đa max_tx_per_wallet_run giao dịch (CŨ trước), dừng khi hết giờ; con trỏ dời tới giao dịch
        cuối đã xử lý -> lần sau tiếp tục phần còn lại (không mất giao dịch)."""
        self._cur_is_seed = a in self.seeds
        direct = fetched is not None and prefetched is None  # test truyền fetched trực tiếp (không qua _apply_fetch)
        if prefetched is not None:  # v20: đã tải trước ở luồng phụ
            fetched, prev_time = self._apply_fetch(a, prefetched)
        elif fetched is None:
            fetched, prev_time = self._apply_fetch(a, self.fetch_wallet(a, self._cursor(a), a in self.seeds))
        self.checked += 1
        first = True
        react_done = False
        pend, self._pending_react = (getattr(self, "_pending_react", None) or []), []
        if direct:
            pend = []  # không dùng khoảng trống của ví trước
        if pend:  # v20.9 (N1): lần kiểm tra đầu – 1 cảnh báo / ví (khoảng trống MỚI nhất trong N ngày qua)
            sig_, t_, d_ = max(pend, key=lambda x: x[1])
            if self._emit(f"{sig_}|reactivated|{a}", "reactivated", a, t_, sig_,
                          note=f"im {d_:.0f} ngày (lần kiểm tra đầu)") is not None:
                self.react_first = getattr(self, "react_first", 0) + 1
                self.react_wallets = getattr(self, "react_wallets", []) + [a]  # v20.9.1 (P1-2)
            react_done = True
        for sig, tx in fetched:
            if not tx:
                continue
            self.new_txs += 1
            r = analyze_tx(tx, a)
            t = r["time"] or self.now
            if first and not react_done and prev_time and t - prev_time > self.ar["idle_days"] * 86400:
                self._emit(f"{sig}|reactivated|{a}", "reactivated", a, t, sig,
                           note=f"im {(t - prev_time) / 86400:.0f} ngày")
            first = False
            for m in r["creates"]:
                self.c.execute("INSERT OR REPLACE INTO mint_info VALUES (?,?,?,1)", (m, t, a))
                self._emit(f"{sig}|token_create|{m}", "token_create", a, t, sig, m)
            for dex, ix, m in r["pools"][:1]:  # 1 cảnh báo / giao dịch (migrate pump.fun gọi cả PumpSwap create_pool)
                self._emit(f"{sig}|pool_create", "pool_create", a, t, sig, m, note=f"{dex}: {ix}")
            for dex, ix, m in r["lp_info"]:
                self.info.append(self._row("pool_create", a, t, sig, m, note=f"{dex}: {ix}") | {"level": "info"})
            sn_known = bool(r["buys"]) and self.is_sniper(a, t)
            for m, sol in r["buys"]:
                if sn_known and not self.c.execute("SELECT 1 FROM mint_info WHERE mint=?", (m,)).fetchone():
                    self.c.execute("INSERT OR REPLACE INTO alert_buys VALUES (?,?,?,?,?,?)", (a, m, sig, t, sol, 0))
                    self.skipped_age = getattr(self, "skipped_age", 0) + 1
                    continue  # bot bắn tỉa đã biết: không tra tuổi token (tốn tới 10 trang chữ ký / token)
                created, exact = self.mint_created(m, t, int(self.ar["early_buy_min"] * 60))
                early = bool(created and 0 <= t - created <= self.ar["early_buy_min"] * 60)
                self.c.execute("INSERT OR REPLACE INTO alert_buys VALUES (?,?,?,?,?,?)", (a, m, sig, t, sol, 1 if early else 0))
                if early:
                    sn = self.is_sniper(a, t)
                    ul = self.ar.get("early_buy_unlinked_level", "yellow")
                    cr = self.c.execute("SELECT creator FROM mint_info WHERE mint=?", (m,)).fetchone()
                    out_net = (not sn and ul and ul != "red" and not self._origin(a)
                               and not (cr and cr[0] and (cr[0] in self.seeds or cr[0] in self.net["nodes"])))
                    self._emit(f"{sig}|early_buy|{m}", "early_buy", a, t, sig, m, sol,
                               note=f"mua sau {(t - created) / 60:.1f} phút kể từ khi tạo token"
                                    + (" · mua qua bot/router" if m in (r.get("router_buys") or []) else "")
                                    + (" · nghi bot bắn tỉa (không nối ví dev)" if sn else "")
                                    + (" · ví mua & người tạo token ngoài mạng lưới" if out_net else ""),
                               level=self.ar["sniper_level"] if sn else (ul if out_net else None))
            for dst, sol in r["out"]:
                self.c.execute("INSERT OR IGNORE INTO alert_out VALUES (?,?,?,?,?)", (sig, a, dst, sol, t))
                if sol >= self.ar["new_wallet_min_sol"] and self._is_new_wallet(dst, sig):
                    row = self._emit(f"{sig}|new_wallet|{dst}", "new_wallet", dst, t, sig, sol=sol,
                                     path=self._path(a) + [dst], note=f"ví mới, nhận từ {a[:4]}…{a[-4:]}")
                    if row:
                        for s in (self.net["nodes"].get(a) or {}).get("seeds") or ([a] if a in self.seeds else []):
                            self.c.execute("INSERT OR IGNORE INTO alert_nodes VALUES (?,?,?,?,?,?)", (dst, s, a, sol, sig, t))
        self.c.commit()

    def _is_new_wallet(self, dst, sig) -> bool:
        if dst in self.net["nodes"] or dst in self.seeds or dst in IGNORE_ADDRESSES or (self.labels and self.labels.get(dst)):
            return False
        if self.rpc is None:
            return True
        try:
            prev = self.rpc.get_signatures(dst, before=sig, limit=1)
        except Exception:
            return False
        return not prev  # trước lệnh này ví chưa từng có giao dịch

    # -- tín hiệu nhiều ví
    def group_signals(self):
        win = self.ar["consolidation_window_min"] * 60
        rows = self.c.execute("SELECT dst, src, sol, time, sig FROM alert_out WHERE sol >= ? ORDER BY dst, time",
                              (self.ar["consolidation_min_sol"],)).fetchall()
        by: dict[str, list] = {}
        for dst, src, sol, t, sig in rows:
            if src in self.net["nodes"] or src in self.seeds:
                by.setdefault(dst, []).append((t, src, sol, sig))
        for dst, ev in by.items():
            n = self.net["nodes"].get(dst) or {}
            if n.get("excluded") or (self.labels and self.labels.is_stop(dst)) or dst in IGNORE_ADDRESSES:
                continue
            j = 0
            for i in range(len(ev)):
                while ev[i][0] - ev[j][0] > win:
                    j += 1
                w = ev[j:i + 1]
                srcs = {e[1] for e in w}
                if len(srcs) >= self.ar["consolidation_min_wallets"]:
                    self._emit(f"{w[0][3]}|consolidation|{dst}", "consolidation", dst, w[-1][0], w[-1][3],
                               sol=sum(e[2] for e in w), path=[dst],
                               note=f"{len(srcs)} ví gửi: " + ", ".join(f"{s[:4]}…{s[-4:]}" for s in sorted(srcs)))
                    break
        # v20.3: chia tiền rồi cùng mua – gom theo NHÓM ví dev (2 ví dev cùng nhóm không sinh 2 cảnh báo y hệt)
        gof = getattr(self, "group_of", None) or {}
        per: dict[tuple, dict] = {}
        for c in self.net["splits"]:
            dsts = set(c["dsts"])
            if len(dsts) < 2:
                continue
            gk = gof.get(c["seed"], c["seed"])
            q = "SELECT mint, wallet, sig, time, sol, early FROM alert_buys WHERE wallet IN (%s)" % ",".join("?" * len(dsts))
            for mint, w, sig, t, sol, early in self.c.execute(q, list(dsts)):
                g = per.setdefault((gk, mint), {"senders": set(), "ws": {}, "seeds": set(), "early": {}, "src": {}})
                g["senders"].add(c["sender"])
                g.setdefault("src", {}).setdefault(w, set()).add(c["sender"])  # v20.8 (L-1): ví gửi theo TỪNG ví mua
                g["seeds"].add(c["seed"])
                if w not in g["ws"] or t < g["ws"][w][1]:
                    g["ws"][w] = (sig, t, sol)
                    g["early"][w] = bool(early)
        bots, bot_buyers = self._split_bots(per)
        # v20.6 (M-R1): cụm/lệnh mua cũ hơn cửa sổ xét bot (split_bot_eval_days, 0 = split_bot_ttl_days) không phát cảnh báo
        # nữa, và cụm đã từng được TÓM TẮT là bot (bảng bot_summarized) không bao giờ phát lại khi nhãn bot hết hạn.
        t_min = self._eval_tmin()
        summ: set = set()
        summ_snd: dict[str, set] = {}  # v20.6.1 (M-R2): khoá cụm (nhóm, mint) -> các VÍ GỬI đã tóm tắt là bot
        for k, snd_ in self.c.execute("SELECT key, sender FROM bot_summarized"):
            summ.add(k)
            if k.startswith("split_then_buy|"):
                base = k if k.count("|") == 2 else k.rsplit("|", 1)[0]  # khoá v20.6 cũ không có ví gửi
                summ_snd.setdefault(base, set()).add(snd_)
        # ví từng bị gắn nhãn bot (kể cả đã hết hạn) -> cửa sổ thời gian CHỈ áp cho cụm / lệnh mua liên quan bot
        # (v20.6.1 L-b: ví mạng lưới thật mua sớm nhưng được phát hiện muộn vẫn tính MẠNH)
        # v20.8 (L-2): + bảng ever_bot riêng (KHÔNG xoá khi nhãn bot hết hạn / bị xét lại)
        ever_bot = {a for (a,) in self.c.execute("SELECT address FROM bot_wallets")}
        ever_bot |= {a for (a,) in self.c.execute("SELECT address FROM ever_bot")}
        # nhiều ví mạng lưới mua sớm cùng 1 token -> MẠNH (KHÔNG tính ví nghi bot bắn tỉa)
        buyers: dict[str, set] = {}
        for mint, w, tl in self.c.execute("SELECT mint, wallet, MAX(time) FROM alert_buys WHERE early=1 GROUP BY mint, wallet"):
            if t_min is not None and (tl or 0) < t_min and w in ever_bot:
                continue
            if f"botbuy|{mint}|{w}" in summ:
                continue  # ví này mua token này trong 1 cụm đã tóm tắt là bot
            buyers.setdefault(mint, set()).add(w)
        snipers = {w for ws in buyers.values() for w in ws if self.is_sniper(w)} | bot_buyers
        self._demote_snipers(snipers)
        for mint, ws_all in buyers.items():
            ws = sorted(ws_all - snipers)
            if len(ws) >= self.ar["strong_min_wallets"]:
                for row in self.new:
                    if row["signal"] == "early_buy" and row["mint"] == mint and row["wallet"] in ws:
                        row["strong"] = True
                # v20.9 (N2): giờ = lệnh mua sớm SỚM NHẤT của các ví này cho token (không phải giờ chạy), tên riêng
                t_first = summary_first_buy(self.c, mint, ws) or self.now
                row_ = self._emit(f"strong|early_buy|{mint}", "early_buy", ws[0], t_first, "", mint, strong=True,
                                  note=f"{len(ws)} ví mạng lưới mua sớm: " + ", ".join(f"{w[:4]}…{w[-4:]}" for w in ws),
                                  name=summary_name(len(ws)))
                if row_ is not None:
                    row_["summary"] = True
                for w in ws:
                    self.c.execute("UPDATE alerts SET row=json_set(row,'$.strong',json('true')) WHERE key LIKE ? "
                                   "AND json_extract(row,'$.wallet')=?", (f"%|early_buy|{mint}", w))
        # chia tiền rồi cùng mua: 1 cảnh báo / token / NHÓM ví dev, gộp mọi cụm chia tiền của nhóm đó
        bot_sum: dict[str, dict] = {}
        members: dict[str, list] = {}
        for s_ in self.seeds:
            members.setdefault(gof.get(s_, s_), []).append(s_)
        for (gk, mint), g in per.items():
            ms = sorted(members.get(gk) or [gk])
            canon = ms[0]
            cand_keys = [f"split_then_buy|{canon}|{mint}"] + [f"split_then_buy|{x}|{mint}" for x in ms] + [f"split_then_buy|{gk}|{mint}"]
            if g["senders"] and g["senders"] <= bots:  # v20.3: cụm của bot bắn tỉa -> 1 dòng tóm tắt / lượt (thông tin)
                # v20.6 (M-R1): nhớ cụm này đã tóm tắt là bot -> hết hạn nhãn cũng không phát lại thành cảnh báo ĐỎ
                snd0 = sorted(g["senders"])[0]
                for snd_ in sorted(g["senders"]):  # v20.6.1 (M-R2): khoá theo cả VÍ GỬI
                    self.c.execute("INSERT OR IGNORE INTO bot_summarized VALUES (?,?,?,?)",
                                   (f"{cand_keys[0]}|{snd_}", snd_, mint, self.now))
                for w_ in g["ws"]:
                    self.c.execute("INSERT OR IGNORE INTO bot_summarized VALUES (?,?,?,?)",
                                   (f"botbuy|{mint}|{w_}", snd0, mint, self.now))
                for snd in g["senders"]:
                    b = bot_sum.setdefault(snd, {"mints": set(), "buyers": set(), "sol": 0.0, "n": 0})
                    b["mints"].add(mint)
                    b["buyers"] |= set(g["ws"])
                    b["sol"] += sum(v[2] or 0 for v in g["ws"].values())
                    b["n"] += 1
                continue
            done_snd = set().union(*(summ_snd.get(k_, set()) for k_ in cand_keys))
            if g["senders"] and g["senders"] <= (done_snd | bots):
                continue  # v20.6 (M-R1): MỌI ví gửi của cụm đã từng được tóm tắt là bot (hoặc đang là bot)
            # v20.6.1 (M-R2): có ví gửi THẬT mới -> vẫn cảnh báo, nhưng bỏ các ví mua đã thuộc cụm bot của token này
            ws = {w: v for w, v in g["ws"].items() if w not in snipers and not self.is_sniper(w)
                  and f"botbuy|{mint}|{w}" not in summ}  # bỏ bot bắn tỉa
            # v20.8 (L-1): bỏ ví mua CHỈ nhận tiền từ ví gửi bot / đã tóm tắt là bot (cụm lẫn ví gửi thật + ví gửi bot)
            bad_snd = bots | done_snd
            if bad_snd and g.get("src"):
                ws = {w: v for w, v in ws.items() if not (g["src"].get(w) and g["src"][w] <= bad_snd)}
            bot_rel = bool(done_snd & g["senders"]) or bool(g["senders"] & ever_bot)
            if bot_rel and t_min is not None and ws and max((v[1] or 0) for v in ws.values()) < t_min:
                continue  # v20.6 (M-R1): cụm LIÊN QUAN BOT có lệnh mua cuối cũ hơn cửa sổ -> không phát lại
            if len(ws) < self.ar["split_then_buy_min_wallets"]:
                continue
            last = max(ws.values(), key=lambda x: x[1])
            snd_ok = sorted(g["senders"] - bots) or sorted(g["senders"])
            sender = next((x for x in sorted(g["seeds"]) if x in g["senders"]), snd_ok[0])
            note = (f"{len(ws)} ví nhận từ cụm chia tiền ({len(g['senders'])} cụm) của ví dev {gk[:4]}…{gk[-4:]} cùng mua: "
                    + ", ".join(f"{w[:4]}…{w[-4:]}" for w in sorted(ws)))
            # v20.4 (L4): khoá KHÔNG phụ thuộc thứ tự dev_wallets.json: ví dev nhỏ nhất (a→z) của nhóm; nếu đã có khoá cũ
            # theo 1 ví dev thành viên (trước khi gộp nhóm / đổi thứ tự) thì dùng lại khoá đó -> không báo lại.
            key = cand_keys[0]
            for k_ in cand_keys:
                if self.c.execute("SELECT 1 FROM alerts WHERE key=?", (k_,)).fetchone():
                    key = k_
                    break
            row = self._row("split_then_buy", sender, last[1], last[0], mint, sum(v[2] for v in ws.values()), True, note)
            row["buyers"] = sorted(ws)
            row["group"] = canon  # v20.4 (L5): nhóm ví dev của cảnh báo (giữ lại khi bỏ trùng)
            old = self.c.execute("SELECT row FROM alerts WHERE key=?", (key,)).fetchone()
            if old is None:
                self.c.execute("INSERT INTO alerts VALUES (?,?,?,?)", (key, self.now, self.run_id, json.dumps(row, ensure_ascii=False)))
                self.new.append(row)
            elif set(json.loads(old[0]).get("buyers") or []) != set(ws):  # thêm ví mua -> cập nhật TẠI CHỖ
                self.c.execute("UPDATE alerts SET row=? WHERE key=?", (json.dumps(row, ensure_ascii=False), key))
                self.updated += 1
                self.new_updates = getattr(self, "new_updates", []) + [row]
        self._coin_factories(per, bots)
        self.bot_summary = []
        for snd, b in sorted(bot_sum.items(), key=lambda kv: -len(kv[1]["mints"])):
            info_ = self.bots_info.get(snd, {})
            note = (f"nghi bot bắn tỉa: cụm chia tiền của {snd[:4]}…{snd[-4:]} mua {info_.get('n_tokens', len(b['mints']))} token "
                    f"khác nhau trong {float(self.ar.get('sniper_window_days', 7)):g} ngày"
                    + (f" (lặp cùng số SOL {info_['same_sol']:g} ở {info_['same_pct']:.0f}% lệnh)" if info_.get("same_pct", 0) >= 30 else "")
                    + f" – {b['n']} cảnh báo 'chia tiền rồi cùng mua' lượt này gộp thành 1 dòng thông tin")
            self.bot_summary.append({"sender": snd, "n_alerts": b["n"], "n_tokens": info_.get("n_tokens", len(b["mints"])),
                                     "buyers": len(b["buyers"]), "note": note})
            self.info.append(self._row("split_then_buy", snd, self.now, "", "", b["sol"], False, note) | {"level": "info"})
        self.c.commit()
        self.new = dedup_alerts(self.new)

    def _coin_factories(self, per: dict, bots: set) -> None:
        """v20.7: MÁY TẠO COIN nội bộ (Fake…Bot1: chia tiền cho ~8 ví; 1 ví nhận – FakeCr – tạo token, các ví kia mua sớm).
        KHÔNG nới luật bot (đây đúng là tín hiệu cần bắt, vẫn ĐỎ). Chỉ để giảm nhiễu: các dòng cảnh báo mới lượt này của các
        token do máy tạo (chia tiền rồi cùng mua, mua sớm MẠNH, tạo token của ví tạo) được gắn row['factory'] = ví gửi ->
        trace.py in 1 dòng 'máy tạo coin' / ví gửi / lượt (dữ liệu từng dòng vẫn ghi alerts.csv); ví tạo token chưa phải
        ví dev -> self.suggested_devs (chỉ GỢI Ý, không tự thêm vào dev_wallets.json)."""
        from collections import Counter
        self.factories, self.suggested_devs = [], []
        nmin = int(self.ar.get("coin_factory_min_tokens", 5) or 0)
        share = float(self.ar.get("coin_factory_min_share", 0.6) or 0)
        if not nmin:
            return
        by: dict[str, dict] = {}
        for (gk, mint), g in per.items():
            for snd in g["senders"]:
                d = by.setdefault(snd, {"mints": set(), "buyers": set()})
                d["mints"].add(mint)
                d["buyers"] |= {w for w in g["ws"] if (g.get("early") or {}).get(w)}
        seeds = set(self.seeds or ())
        cands = []
        for snd, d in sorted(by.items()):
            if snd in bots or snd in seeds:  # v20.8 (B1'): ví gửi là ví dev (mọi nhóm, gồm ví phụ) -> không phải máy tạo coin
                continue
            funded = {snd} | {x for c in self.net["splits"] if c.get("sender") == snd for x in c.get("dsts") or ()}
            funded |= {r[0] for r in self.c.execute("SELECT DISTINCT dst FROM alert_out WHERE src=?", (snd,))}
            cr_of = {}
            for m in d["mints"]:
                r = self.c.execute("SELECT creator FROM mint_info WHERE mint=?", (m,)).fetchone()
                if r and r[0]:
                    cr_of[m] = r[0]
            cnt = Counter(c for c in cr_of.values() if c in funded)
            if not cnt:
                continue
            creator, n_c = cnt.most_common(1)[0]
            if creator in seeds:  # v20.8 (B1'): ví tạo là ví dev (kể cả ví dev tự cấp tiền cho chính nó) -> bỏ hẳn
                continue
            if n_c < nmin or n_c / max(1, len(cr_of)) < share:
                continue
            cands.append((snd, d, creator, n_c, {m for m, c in cr_of.items() if c == creator}))
        # v20.8: gộp theo ví tạo – có dòng ví gửi ≠ ví tạo (FakeBot -> FakeCr) thì bỏ dòng tự cấp tiền (FakeCr -> FakeCr)
        has_ext = {c for snd, _, c, _, _ in cands if snd != c}
        cands = [x for x in cands if not (x[0] == x[2] and x[2] in has_ext)]
        # v20.8: token do ví dev tạo KHÔNG BAO GIỜ bị gộp vào dòng máy tạo coin
        dev_mints = set()
        if seeds:
            ms = {r.get("mint") for r in self.new if r.get("mint")}
            for m in ms:
                r = self.c.execute("SELECT creator FROM mint_info WHERE mint=?", (m,)).fetchone()
                if r and r[0] in seeds:
                    dev_mints.add(m)
        for snd, d, creator, n_c, fm in cands:
            tagged, new_mints = 0, []
            for row in self.new:
                if row.get("factory") or row.get("mint") in dev_mints:
                    continue  # v20.8: mỗi dòng chỉ gắn 1 máy tạo coin; token của ví dev để riêng
                if ((row["signal"] in ("split_then_buy", "early_buy") and row.get("mint") in fm)
                        or (row["signal"] == "token_create" and row.get("wallet") == creator
                        and creator not in seeds)):  # v20.7.1: 'Tạo token mới' của ví dev đang theo dõi để riêng
                    row["factory"] = snd
                    tagged += 1
                    if row["signal"] == "token_create" and row.get("mint") and row["mint"] not in new_mints:
                        new_mints.append(row["mint"])
            head = (f"ví tự tạo token và cấp tiền cho ví mua: {creator[:4]}…{creator[-4:]} tạo {n_c} token"
                    if snd == creator else
                    f"máy tạo coin: {snd[:4]}…{snd[-4:]} cấp tiền -> {creator[:4]}…{creator[-4:]} tạo {n_c} token")
            note = (head + f", {len(d['buyers'])} ví mua sớm"
                    + (f"; {tagged} cảnh báo mới lượt này gộp thành 1 dòng" if tagged else "")
                    + (f"; token mới: {', '.join(new_mints[:10])}" + (f" (+{len(new_mints) - 10})" if len(new_mints) > 10 else "")
                       if new_mints else ""))
            self.factories.append({"sender": snd, "creator": creator, "n_created": n_c, "n_tokens": len(d["mints"]),
                                   "buyers": len(d["buyers"]), "n_alerts": tagged, "new_mints": new_mints, "note": note,
                                   "self_funded": snd == creator})
            if creator not in seeds and creator != snd:
                self.suggested_devs.append({"address": creator, "sender": snd, "n_created": n_c,
                                            "reason": f"ví tạo token của máy tạo coin {snd[:4]}…{snd[-4:]} ({n_c} token)"})

    def _eval_tmin(self):
        """Mốc thời gian sớm nhất còn xét (bot + cảnh báo nhóm): now - split_bot_eval_days (0 = split_bot_ttl_days); None = mọi lúc."""
        ev_days = float(self.ar.get("split_bot_eval_days") or self.ar.get("split_bot_ttl_days") or 0)
        return (float(self.now) - ev_days * 86400) if ev_days else None

    def _split_bots(self, per: dict) -> tuple[set, set]:
        """Ví gửi của cụm chia tiền bị coi là BOT BẮN TỈA (vd. Fake…Bot1) khi ĐỦ cả:
        (1) các ví nhận mua >= split_bot_min_tokens token khác nhau (CHỈ tính token đã rõ người tạo) trong sniper_window_days;
        (2) phần token do mạng lưới (ví dev / ví trong bản đồ) tạo < split_bot_network_max (trên token đã rõ người tạo);
        (3) v20.4: >= split_bot_early_frac lệnh mua là MUA SỚM (early=1);
        (4) v20.4: >= split_bot_same_sol_pct % lệnh lặp CÙNG một số SOL (dấu hiệu máy, vd. 1.25 SOL).
        Không bao giờ xếp bot: ví dev, ví miễn trừ (self.bot_exempt: ghim tay flags.csv, watch.txt, split_bot_exempt).
        Nhãn có hạn split_bot_ttl_days; ví gửi xét lại MỖI lượt: không còn đủ điều kiện -> xoá nhãn (cả ví mua của nó).
        Trả về (ví gửi bot, ví mua chỉ nhận từ cụm bot)."""
        from collections import Counter
        self.bots_info = {}
        nmin = int(self.ar.get("split_bot_min_tokens", 8) or 0)
        if not nmin:
            return set(), set()
        win = float(self.ar.get("sniper_window_days", 7) or 7) * 86400
        netmax = float(self.ar.get("split_bot_network_max", 0.5) or 0)
        efrac = float(self.ar.get("split_bot_early_frac", 0.5) or 0)
        spct = float(self.ar.get("split_bot_same_sol_pct", 30) or 0)
        exempt = set(getattr(self, "bot_exempt", None) or ()) | set(self.ar.get("split_bot_exempt") or ())
        # v20.5 (M1'): chỉ xét lệnh mua trong split_bot_eval_days ngày GẦN NHẤT tính tới bây giờ (mặc định = split_bot_ttl_days;
        # 0 = toàn bộ lịch sử như v20.4). v20.4 xét toàn bộ lịch sử + ghi last_seen=now mỗi lượt -> nhãn tự gia hạn mãi.
        t_min = self._eval_tmin()
        by: dict[str, dict] = {}
        last_buy: dict[str, float] = {}
        for (gk, mint), g in per.items():
            for snd in g["senders"]:
                for w, (sig, t, sol) in g["ws"].items():
                    if t_min is not None and (t or 0) < t_min:
                        continue  # ví gửi không còn lệnh mua nào trong cửa sổ -> không xét lại, nhãn tự hết hạn theo TTL
                    d = by.setdefault(snd, {"mints": {}, "sols": [], "early": 0, "n": 0})
                    last_buy[snd] = max(last_buy.get(snd, 0), float(t or 0))
                    last_buy[w] = max(last_buy.get(w, 0), float(t or 0))
                    d["mints"][mint] = min(d["mints"].get(mint, t or 0), t or 0)
                    d["sols"].append(round(float(sol or 0), 4))
                    d["n"] += 1
                    d["early"] += 1 if (g.get("early") or {}).get(w) else 0
        bots = set()
        self.bot_rejected = {}
        for snd, d in by.items():
            if snd in self.seeds or snd in exempt:
                continue
            known, net_n = {}, 0
            for m, t in d["mints"].items():
                cr = self.c.execute("SELECT creator FROM mint_info WHERE mint=?", (m,)).fetchone()
                if not (cr and cr[0]):
                    continue  # v20.4: chưa rõ người tạo -> không tính (trước: coi là 'ngoài mạng lưới' -> dễ xếp bot)
                known[m] = t
                if cr[0] in self.seeds or cr[0] in self.net["nodes"]:
                    net_n += 1
            ts = sorted(known.values())
            best, j = 0, 0
            for i in range(len(ts)):
                while ts[i] - ts[j] > win:
                    j += 1
                best = max(best, i - j + 1)
            sol_c = Counter(x for x in d["sols"] if x)
            same_sol, same_n = (sol_c.most_common(1)[0] if sol_c else (0, 0))
            same_pct = 100.0 * same_n / max(1, len(d["sols"]))
            early_frac = d["early"] / max(1, d["n"])
            why = ("ít token" if best < nmin else
                   "token do mạng lưới tạo" if net_n / max(1, len(known)) >= netmax else
                   "ít mua sớm" if early_frac < efrac else
                   "không lặp cùng số SOL" if same_pct < spct else "")
            if why:
                self.bot_rejected[snd] = why
                continue
            bots.add(snd)
            self.bots_info[snd] = {"n_tokens": best, "same_sol": same_sol, "same_pct": same_pct, "early_frac": early_frac}
        buyers_bot: dict = {}
        buyers_ok: set = set()
        for (gk, mint), g in per.items():
            if g["senders"] and g["senders"] <= bots:
                for w, (sig, t, sol) in g["ws"].items():
                    if t_min is not None and (t or 0) < t_min:
                        continue
                    buyers_bot.setdefault(w, sorted(g["senders"])[0])
            else:
                buyers_ok.update(g["ws"])
        bot_buyers = {w for w in buyers_bot if w not in buyers_ok and w not in self.seeds and w not in exempt}
        # xét lại: ví gửi đã từng bị gắn nhãn nhưng lượt này KHÔNG còn đủ điều kiện -> xoá nhãn (+ ví mua gắn theo nó)
        for snd in self.bot_rejected:
            self.c.execute("DELETE FROM bot_wallets WHERE address=? OR (kind='buyer' AND sender=?)", (snd, snd))
        for a_ in exempt:
            self.c.execute("DELETE FROM bot_wallets WHERE address=?", (a_,))
        # v20.5 (M1'): last_seen = thời điểm lệnh mua MỚI NHẤT (không phải 'bây giờ') -> không có lệnh mua mới thì nhãn
        # hết hạn sau split_bot_ttl_days ngày; không bao giờ lùi last_seen đã lưu.
        def _ls(a_, t_):
            old = self.c.execute("SELECT last_seen FROM bot_wallets WHERE address=?", (a_,)).fetchone()
            v = min(float(self.now), float(t_ or 0)) or float(self.now)
            return max(v, float(old[0] or 0)) if old else v
        for snd in bots:
            self.c.execute("INSERT OR REPLACE INTO bot_wallets VALUES (?,?,?,?,?)",
                           (snd, "sender", snd, self.bots_info[snd]["n_tokens"], _ls(snd, last_buy.get(snd))))
        for a_ in set(bots) | set(bot_buyers):  # v20.8 (L-2): nhớ mãi 'từng là bot'
            self.c.execute("INSERT INTO ever_bot VALUES (?,?,?) ON CONFLICT(address) DO UPDATE SET last_seen=excluded.last_seen",
                           (a_, float(self.now), float(self.now)))
        for w in bot_buyers:
            self.c.execute("INSERT OR REPLACE INTO bot_wallets VALUES (?,?,?,?,?)",
                           (w, "buyer", buyers_bot[w], 0, _ls(w, last_buy.get(w))))
        return bots, bot_buyers

    def _demote_snipers(self, snipers: set):
        """Đánh giá lại: mọi cảnh báo mua sớm của ví nghi bot -> mức vàng, không MẠNH."""
        for w in snipers:
            self.c.execute("UPDATE alerts SET row=json_set(row,'$.level',?,'$.strong',json('false')) WHERE key LIKE '%|early_buy|%' "
                           "AND json_extract(row,'$.wallet')=?", (self.ar["sniper_level"], w))
            for row in self.new:
                if row["signal"] == "early_buy" and row["wallet"] == w:
                    row["level"], row["strong"] = self.ar["sniper_level"], False

    def _rotate(self, lst: list[str], key: str) -> tuple[list[str], int]:
        r = self.c.execute("SELECT v FROM alert_meta WHERE k=?", (key,)).fetchone()
        if not (r and lst):
            return lst, 0
        import bisect
        i = bisect.bisect_left(lst, r[0]) % len(lst)
        return lst[i:] + lst[:i], i

    def _order(self, watch: dict[str, str]) -> list[str]:
        """v19.1b: 3 nhóm. Ví dev: kiểm tra MỌI lần. Ví vừa có cảnh báo (ưu tiên): xoay vòng riêng (con trỏ next_priority).
        Ví còn lại: xoay vòng (con trỏ next_wallet). Qua nhiều lần chạy phủ hết mọi ví."""
        pri = priority_wallets(self.c, float(self.ar.get("priority_recent_alert_days") or 0))
        self.priority = {a for a in watch if a in self.seeds or (a in pri and BOT_WATCH_REASON not in (watch.get(a) or ""))}
        self.devs = [a for a in watch if a in self.seeds]
        self.pri_list, self.pri_start = self._rotate(sorted(a for a in watch if a in self.priority and a not in self.seeds),
                                                     "next_priority")
        rest = sorted(a for a in watch if a not in self.priority)
        self.rotation = rest
        self.rot_set = set(rest)
        rest_f = self._rotation_filter(rest, watch)
        if float(self.ar.get("unlinked_time_share_max", 0) or 0) > 0:
            lk = [a for a in rest_f if self._linked(a)]
            ul = [a for a in rest_f if not self._linked(a)]
            if not lk or not ul:  # chỉ một loại -> không tách (một con trỏ next_wallet như cũ)
                lk, ul = rest_f, []
        else:
            lk, ul = rest_f, []
        self.rot_list, self.rot_start = self._rotate(lk, "next_wallet")
        self.rotu_list, self.rotu_start = self._rotate(ul, "next_wallet_u")
        return self.devs + self.pri_list + self.rot_list + self.rotu_list

    def _linked(self, a) -> bool:
        """v20.8: ví nằm trong bản đồ của ít nhất 1 ví dev."""
        n = (self.net or {}).get("nodes", {}).get(a) or {}
        if n.get("seeds"):
            return True
        # v20.8.1 (L6): ví nhận từ cụm chia tiền của ví dev (có thể chưa nằm trong bản đồ) cũng là 'có nối ví dev'
        rs = getattr(self, "_split_dsts", None)
        if rs is None:
            rs = self._split_dsts = {d for c in (self.net or {}).get("splits") or [] for d in (c.get("dsts") or ())}
        return a in rs

    BACKOFF_EXEMPT = ("ví dev", "cờ red", "watch.txt", "ghim tay")

    def _rotation_filter(self, rest: list, watch: dict) -> list:
        """v20.8: bỏ qua lượt này (KHÔNG xoá khỏi danh sách theo dõi, con trỏ không dời qua ví bị bỏ):
        (a) ví ngủ đang trong thời gian lùi lịch (alert_backoff.skip_left > 0);
        (b) ví tầng thấp ('nhận từ cụm chia tiền' / 'cờ orange', tầng > low_tier_hop) ngoài lượt của nó (1/low_tier_every).
        Ví dev, cờ đỏ, ghim tay, watch.txt không bao giờ bị bỏ."""
        import zlib
        self.skipped_dormant, self.skipped_low = [], []
        dz = int(self.ar.get("dormant_after_empty", 0) or 0)
        lhop, lev = int(self.ar.get("low_tier_hop", 0) or 0), int(self.ar.get("low_tier_every", 0) or 0)
        r = self.c.execute("SELECT v FROM alert_meta WHERE k='rot_run_no'").fetchone()
        run_no = int((r[0] if r else 0) or 0) + 1
        self._meta("rot_run_no", str(run_no))
        out = []
        for a in rest:
            why = watch.get(a) or ""
            if any(x in why for x in self.BACKOFF_EXEMPT):
                out.append(a)
                continue
            if dz:
                b = self.c.execute("SELECT skip_left FROM alert_backoff WHERE address=?", (a,)).fetchone()
                if b and int(b[0] or 0) > 0:
                    self.c.execute("UPDATE alert_backoff SET skip_left=skip_left-1 WHERE address=?", (a,))
                    self.skipped_dormant.append(a)
                    continue
            if lhop and lev > 1 and (why.startswith("nhận từ cụm chia tiền") or why.startswith("cờ orange")):
                n = (self.net or {}).get("nodes", {}).get(a) or {}
                hop = n.get("hop", n.get("depth"))
                try:
                    hop = int(hop) if hop is not None else 0
                except (TypeError, ValueError):
                    hop = 0
                if hop > lhop and (zlib.crc32(a.encode()) + run_no) % lev:
                    self.skipped_low.append(a)
                    continue
            out.append(a)
        return out

    def _note_backoff(self, a: str, n_new: int) -> None:
        """v20.8: cập nhật lùi lịch ví ngủ sau khi kiểm tra 1 ví xoay vòng."""
        dz = int(self.ar.get("dormant_after_empty", 0) or 0)
        if not dz or a not in (getattr(self, "rot_set", None) or ()):
            return
        if n_new > 0:
            self.c.execute("DELETE FROM alert_backoff WHERE address=?", (a,))
            return
        r = self.c.execute("SELECT n_empty FROM alert_backoff WHERE address=?", (a,)).fetchone()
        ne = int((r[0] if r else 0) or 0) + 1
        skip = min(int(self.ar.get("dormant_max_skip", 4) or 0), 2 ** (ne - dz)) if ne >= dz else 0
        self.c.execute("INSERT OR REPLACE INTO alert_backoff VALUES (?,?,?)", (a, ne, skip))

    def _meta(self, k, v):
        if v:
            self.c.execute("INSERT OR REPLACE INTO alert_meta VALUES (?, ?)", (k, v))
        else:
            self.c.execute("DELETE FROM alert_meta WHERE k=?", (k,))

    def rpc_stop(self) -> bool:
        """v19.1b: đang dùng RPC công khai dự phòng quá lâu -> dừng bước (lưu kết quả) thay vì bò chậm."""
        from .rpc import STOP, budget_reached
        f = getattr(self.rpc, "backup_too_long", None)
        if STOP["reason"] or budget_reached() or (f and f()):
            self.stop_kind = STOP["reason"] or "backup"
            self.rpc_stopped = True
            return True
        return False

    def run(self, watch: dict[str, str], budget_s: float | None = None):
        """Giới hạn thời gian (alert_time_budget_min). Thứ tự: ví dev -> ví vừa có cảnh báo -> xoay vòng.
        v20.3: xoay vòng CHỈ chạy khi đã kiểm tra xong ví vừa có cảnh báo, hoặc trong phần thời gian dành riêng tối đa
        rotation_time_share_max (mặc định 30%) ở CUỐI bước. (v20.2 cắt ví ưu tiên ở mốc 40% tính từ đầu bước – kể cả thời
        gian của ví dev – nên chỉ kiểm tra được khoảng một nửa số ví vừa có cảnh báo mà xoay vòng lại được nhiều ví hơn.)
        Hết giờ: lưu chỗ dừng từng nhóm."""
        if budget_s is None:
            budget_s = float(self.ar.get("alert_time_budget_min") or 0) * 60
        self._order(watch)
        n = len(self.devs) + len(self.pri_list) + len(self.rot_list) + len(self.rotu_list)
        t0 = time.time()
        self.deadline = (t0 + budget_s) if budget_s else None
        rot_share = min(1.0, max(0.0, float(self.ar.get("rotation_time_share_max", 0.3) or 0)))
        # v20.4: hạn của ví vừa có cảnh báo tính SAU khi xong phần ví dev: t_dev_end + (hạn - t_dev_end) × (1 - rot_share).
        # (v20.3 tính từ đầu bước -> ví dev chạy lâu (EXAMPLE_B) ăn mất phần của ví ưu tiên mà xoay vòng vẫn chạy.)
        # Xong ví ưu tiên sớm -> xoay vòng dùng hết phần còn lại.
        pri_deadline = None
        self.rot_share = rot_share
        self.stopped_at, self.remaining, self.interrupted, self.rpc_stopped = None, 0, False, False
        self.partial, self.partial_wallets = 0, []
        done = {"dev": 0, "pri": 0, "rot": 0, "rotu": 0}
        stop = {"pri": None, "rot": None, "rotu": None}
        i_all = [0]
        # v20: tải trước song song (getSignatures + getTransaction của vài ví kế tiếp) trong khi luồng chính phân tích;
        # mọi request vẫn đi qua bộ giới hạn tốc độ chung của RPC. parallel_wallets = 1 -> tuần tự như cũ.
        par = int(self.ar.get("parallel_wallets", 1) or 1)
        use_par = par > 1 and self.rpc is not None and "check_wallet" not in self.__dict__
        ex = None
        if use_par:
            from concurrent.futures import ThreadPoolExecutor
            ex = ThreadPoolExecutor(max_workers=par, thread_name_prefix="canh_bao")
        import threading as _th
        from .rpc import run_with_stop
        stop_ev = _th.Event()  # v20.1: Ctrl+C / xong bước -> luồng phụ dừng giữa các trang / lô, không tiêu thêm credit
        futs: dict = {}
        fut_addr: dict = {}  # v20.4: future -> ví (cộng credit của mục tải trước không dùng tới)
        self.parallel = par if use_par else 1
        self.prefetch_unused_credit = 0.0

        def prefetch(key, lst, j, dl):
            if ex is None:
                return
            for k in range(j, min(len(lst), j + par)):
                if (key, k) in futs:
                    continue
                if self.interrupted or self.rpc_stop() or (k > j and dl and time.time() > dl
                                                           and lst[k] not in self.seeds):
                    break
                a_ = lst[k]
                futs[(key, k)] = ex.submit(run_with_stop, stop_ev, self.fetch_wallet, a_, self._cursor(a_), a_ in self.seeds)
                fut_addr[futs[(key, k)]] = a_

        def check(a, key=None, lst=None, j=None, dl=None) -> bool:
            i_all[0] += 1
            from .rpc import credit_meter
            meter = credit_meter()
            try:
                pf = None
                if ex is not None and lst is not None:
                    prefetch(key, lst, j, dl)
                    fut = futs.pop((key, j), None)
                    pf = fut.result() if fut is not None else None
                n0 = self.new_txs
                with meter:
                    if pf is not None:
                        self.check_wallet(a, prefetched=pf)
                    else:
                        self.check_wallet(a)
                self._add_dev_credit(a, meter.credits + float((pf or {}).get("credit") or 0))
                if not (pf or {}).get("failed"):
                    self._note_backoff(a, self.new_txs - n0)
            except KeyboardInterrupt as e:  # Ctrl+C / dừng do RPC: lưu chỗ dừng, vẫn gộp tín hiệu & ghi CSV phần đã kiểm tra
                from .rpc import CreditBudgetStop, NoCreditStop, RunStop
                if isinstance(e, RunStop):
                    self.rpc_stopped = True
                    self.stop_kind = ("credit_budget" if isinstance(e, CreditBudgetStop) else
                                      "no_credit" if isinstance(e, NoCreditStop) else "backup")
                else:
                    self.log("\n    Đã dừng bước cảnh báo theo yêu cầu – lưu chỗ dừng, lần sau kiểm tra tiếp.")
                self.interrupted = True
                stop_ev.set()
                return False
            except Exception as e:  # lỗi RPC 1 ví không làm hỏng cả lượt
                self.errors.append(f"{a[:6]}…: {e}")
            if i_all[0] % 25 == 0:
                self.log(f"    … cảnh báo: đã kiểm tra {i_all[0]}/{n} ví · {self.new_txs} giao dịch mới")
            cb = getattr(self, "on_progress", None)
            if cb:
                try:  # v19.1: ghi CSV định kỳ (tắt cửa sổ giữa chừng vẫn còn kết quả)
                    cb(i_all[0], n)
                except Exception as e:  # noqa: BLE001
                    self.errors.append(f"lưu tiến độ: {e}")
            return True

        cur = {"key": "dev", "a": None}
        try:
            for j, a in enumerate(self.devs):  # ví dev: luôn kiểm tra (trừ khi phải dừng vì RPC)
                cur.update(key="dev", a=a)
                if self.interrupted or self.rpc_stop() or not check(a, "dev", self.devs, j, None):
                    break
                done["dev"] += 1
            t_dev_end = time.time()
            if self.deadline and rot_share:
                pri_deadline = t_dev_end + max(0.0, self.deadline - t_dev_end) * (1.0 - rot_share)
            self.pri_deadline, self.t_dev_end = pri_deadline, t_dev_end
            ushare = min(1.0, max(0.0, float(self.ar.get("unlinked_time_share_max", 0) or 0)))
            for key, lst, meta in (("pri", self.pri_list, "next_priority"), ("rot", self.rot_list, "next_wallet"),
                                   ("rotu", self.rotu_list, "next_wallet_u")):
                dl = pri_deadline if key == "pri" else self.deadline
                if key == "rot" and self.deadline and self.rotu_list and ushare:
                    # v20.8: ví không nối ví dev được tối đa ushare phần thời gian còn lại -> ví có nối chạy trước
                    t_r = time.time()
                    dl = t_r + max(0.0, self.deadline - t_r) * (1.0 - ushare)
                if self.interrupted:
                    stop[key] = lst[0] if lst else None
                    continue
                dl_ = min(x for x in (dl, self.deadline) if x) if (dl or self.deadline) else None
                for j, a in enumerate(lst):
                    cur.update(key=key, a=a)
                    if (dl and time.time() > dl) or (self.deadline and time.time() > self.deadline) or self.rpc_stop():
                        stop[key] = a
                        break
                    if not check(a, key, lst, j, dl_):
                        stop[key] = a
                        break
                    done[key] += 1
                    if done[key] % 10 == 0 and j + 1 < len(lst):  # lưu tiến độ thường xuyên
                        self._meta(meta, lst[j + 1])
                        self.c.commit()
                if self.interrupted and key == "pri":
                    stop["rot"] = self.rot_list[0] if self.rot_list else None
                    stop["rotu"] = self.rotu_list[0] if self.rotu_list else None
                    break
                if self.interrupted and key == "rot":
                    stop["rotu"] = self.rotu_list[0] if self.rotu_list else None
                    break
        except KeyboardInterrupt as e:
            # v20.4 (L6): Ctrl+C / dừng RPC rơi NGOÀI check() (giữa 2 ví) -> vẫn lưu đúng chỗ dừng như trong check()
            from .rpc import CreditBudgetStop, NoCreditStop, RunStop
            if isinstance(e, RunStop):
                self.rpc_stopped = True
                self.stop_kind = ("credit_budget" if isinstance(e, CreditBudgetStop) else
                                  "no_credit" if isinstance(e, NoCreditStop) else "backup")
            self.interrupted = True
            k_ = cur["key"]
            first_u = self.rotu_list[0] if self.rotu_list else None
            if k_ == "dev":
                stop["pri"] = self.pri_list[0] if self.pri_list else None
                stop["rot"] = self.rot_list[0] if self.rot_list else None
                stop["rotu"] = first_u
            elif k_ == "pri":
                stop["pri"] = cur["a"]
                stop["rot"] = self.rot_list[0] if self.rot_list else None
                stop["rotu"] = first_u
            elif k_ == "rot":
                stop["rot"] = cur["a"]
                stop["rotu"] = first_u
            else:
                stop["rotu"] = cur["a"]
        finally:
            stop_ev.set()
            if ex is not None:
                for f_ in futs.values():
                    f_.cancel()
                # ví đã tải trước nhưng chưa phân tích: con trỏ KHÔNG dời -> lần sau làm lại (giao dịch đã nằm trong kho dùng chung)
                ex.shutdown(wait=not self.interrupted, cancel_futures=True)
                # v20.4 (L7): mục tải trước đã chạy xong mà không dùng tới vẫn tốn credit -> cộng vào ví dev của ví đó
                for f_, a_ in fut_addr.items():
                    if f_ in futs.values() and f_.done() and not f_.cancelled():
                        try:
                            cr_ = float((f_.result() or {}).get("credit") or 0)
                        except BaseException:  # noqa: BLE001
                            continue
                        self.prefetch_unused_credit += cr_
                        self._add_dev_credit(a_, cr_)
        self._meta("next_priority", stop["pri"])
        self._meta("next_wallet", stop["rot"])
        self._meta("next_wallet_u", stop["rotu"])
        self.checked_groups = done
        npri, nrot, nrotu = len(self.pri_list), len(self.rot_list), len(self.rotu_list)
        self.remaining = (npri - done["pri"]) + (nrot - done["rot"]) + (nrotu - done["rotu"])
        self.stopped_at = stop["rot"] or stop["rotu"] or stop["pri"]
        self.coverage = {"priority": len(self.priority), "priority_total": npri, "priority_checked": done["pri"],
                         "devs": len(self.devs), "rotation_total": nrot + nrotu, "rotation_checked": done["rot"] + done["rotu"],
                         # v20.8: tách ví xoay vòng có / không nối ví dev + ví bỏ qua lượt này (ngủ / tầng thấp)
                         "rot_linked": nrot, "rot_linked_checked": done["rot"], "rot_unlinked": nrotu,
                         "rot_unlinked_checked": done["rotu"], "rotu_cursor": stop["rotu"] or "",
                         "skipped_dormant": len(getattr(self, "skipped_dormant", []) or []),
                         "skipped_low_tier": len(getattr(self, "skipped_low", []) or []),
                         "rotation_from": self.rot_start, "full_cycle": not self.stopped_at,
                         "rpc_stopped": self.rpc_stopped, "pri_cursor": stop["pri"] or "", "rot_cursor": stop["rot"] or "",
                         # v20.4: con trỏ lưu theo ĐỊA CHỈ -> báo vị trí của chính ví đó trong danh sách xoay vòng (a→z)
                         "rot_cursor_pos": (self.rotation.index(stop["rot"]) + 1) if stop["rot"] in self.rotation else None}
        self.log("    " + coverage_text(self.coverage))
        if self.partial:
            self.log(f"    {self.partial} ví còn giao dịch chưa xử lý (giới hạn {self.ar.get('max_tx_per_wallet_run')} giao dịch/ví/lần "
                     "hoặc hết giờ) – lần sau xử lý tiếp")
        if self.rpc_stopped and getattr(self, "stop_kind", "") == "no_credit":
            self.log("    [!] Dừng bước cảnh báo: HẾT CREDIT HELIUS. Đã lưu kết quả – nạp/đổi key rồi chạy lại.")
        elif self.rpc_stopped:
            self.log("    [!] Dừng bước cảnh báo sớm: đang dùng RPC công khai dự phòng quá lâu (rất chậm). Đã lưu kết quả – "
                     "kiểm tra key/credit Helius rồi chạy lại.")
        elif self.stopped_at and not self.interrupted:
            self.log(f"    hết {budget_s / 60:g} phút cho bước cảnh báo – còn {self.remaining} ví, lần sau kiểm tra tiếp từ chỗ dừng")
        self.c.commit()
        self.group_signals()
        return self.new


def coverage_text(cov: dict) -> str:
    """v19.1b: câu độ phủ đúng sự thật (không nói 'đã kiểm tra đủ' ví ưu tiên khi chưa xong)."""
    pt, pc = cov.get("priority_total", 0), cov.get("priority_checked", 0)
    rt, rc = cov.get("rotation_total", 0), cov.get("rotation_checked", 0)
    s = f"Độ phủ: {cov.get('devs', 0)} ví dev kiểm tra đủ · ví vừa có cảnh báo {pc}/{pt}"
    s += " (đủ)" if pc >= pt else " (chưa đủ – lần sau kiểm tra tiếp)"
    s += f" · xoay vòng {rc}/{rt} ví còn lại"
    if rc < rt:
        s += " (lần sau kiểm tra tiếp phần còn lại"
        s += (f" từ vị trí {cov['rot_cursor_pos']}/{rt})" if cov.get("rot_cursor_pos") else ")")
    if cov.get("rot_unlinked"):  # v20.8
        s += (f" [có nối ví dev {cov.get('rot_linked_checked', 0)}/{cov.get('rot_linked', 0)} · không nối "
              f"{cov.get('rot_unlinked_checked', 0)}/{cov.get('rot_unlinked', 0)}]")
    if cov.get("skipped_dormant") or cov.get("skipped_low_tier"):
        s += (f" · bỏ qua lượt này: {cov.get('skipped_dormant', 0)} ví ngủ (lùi lịch), {cov.get('skipped_low_tier', 0)} ví "
              "tầng xa (tần suất thấp) – vẫn trong danh sách theo dõi")
    return s


# ------------------------------------------------------------------ v19: danh sách theo dõi + lý do
WATCH_REASON_VI = {"ví dev": "Ví dev gốc (dev_wallets.json)", "cờ red": "Cờ đỏ trong bản đồ dev", "cờ orange": "Cờ cam trong bản đồ dev",
                   "watch.txt": "Bạn thêm vào watch.txt", "watch.txt (quét holder)": "Holder nối với dev (quét holder, tự hết hạn 7 ngày)",
                   "ghim tay": "Bạn ghim tay trong flags.csv", "nhận từ cụm chia tiền": "Nhận tiền từ 1 cụm chia tiền của dev",
                   "ví mua trong nhóm chia-tiền-rồi-mua": "Đã mua trong nhóm 'chia tiền rồi cùng mua'",
                   "nghi bot bắn tỉa (chỉ xoay vòng, tự xét lại)": "Nghi bot bắn tỉa (cụm chia tiền mua hàng loạt token) – "
                                                                    "không tính cờ cam, chỉ xoay vòng, nhãn tự hết hạn"}


def watch_reason_vi(why: str) -> str:
    if " + " in why and why not in WATCH_REASON_VI:  # v20.5: nhiều lý do (vd. 'cờ red + nghi bot bắn tỉa …')
        return " + ".join(watch_reason_vi(x) for x in why.split(" + "))
    if why in WATCH_REASON_VI:
        return WATCH_REASON_VI[why]
    if why.startswith("cảnh báo đỏ ≤"):
        return "Cảnh báo ĐỎ gần đây (" + why.replace("cảnh báo đỏ ", "") + ")"
    if why.startswith("có cảnh báo"):
        return "Có cảnh báo gần đây (" + why.replace("có cảnh báo ", "") + ")"
    if why.startswith("cờ "):
        return why.replace("cờ red", "Từng có cờ đỏ").replace("cờ orange", "Từng có cờ cam")
    return why


WATCH_COLS = ["vi", "nhan", "ly_do_theo_doi", "cach_kiem_tra", "solscan"]


def write_watch_csv(path: Path, watch: dict[str, str], priority: set, labels_of: dict | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(watch.items(), key=lambda kv: (kv[0] not in priority, kv[1], kv[0]))
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(WATCH_COLS)
        for a, why in rows:
            w.writerow([a, (labels_of or {}).get(a, ""), watch_reason_vi(why),
                        "mọi lần chạy" if a in priority else "xoay vòng", f"https://solscan.io/account/{a}"])
    return safe_replace(tmp, path)


COVERAGE_COLS = ["thoi_gian", "ma_lan_chay", "vi_uu_tien", "xoay_vong_da_kiem_tra", "xoay_vong_tong", "het_vong",
                 "vi_da_kiem_tra", "vi_con_do_giao_dich", "trang_thai", "uu_tien_da_kiem_tra", "uu_tien_tong", "rpc",
                 # v20: chỗ dừng RIÊNG từng nhóm (lần sau đi tiếp từ đây; trống = nhóm đã kiểm tra hết, lần sau từ đầu)
                 "con_tro_uu_tien", "con_tro_xoay_vong", "xoay_vong_tu_vi_tri", "credit_uoc_tinh", "thu_lai_chi_tiet",
                 # v20.4: vị trí (a→z) của ví ở con_tro_xoay_vong = chỗ lượt sau bắt đầu
                 "xoay_vong_dung_o_vi_tri"]


def _rot_from_txt(cov: dict) -> str:
    """'40/100' = lượt này bắt đầu xoay vòng từ ví thứ 40 trong 100 ví (thứ tự a→z), 1 = từ đầu danh sách."""
    if cov.get("rotation_from") is None or not cov.get("rotation_total"):
        return ""
    return f"{int(cov['rotation_from']) + 1}/{cov['rotation_total']}"


def _rot_pos_txt(cov: dict) -> str:
    """v20.4: '55/100' = lượt sau bắt đầu xoay vòng từ ví thứ 55 (chính ví ở con_tro_xoay_vong); trống = đã hết vòng."""
    if not cov.get("rot_cursor_pos") or not cov.get("rotation_total"):
        return ""
    return f"{int(cov['rot_cursor_pos'])}/{cov['rotation_total']}"


def write_coverage_log(path: Path, cov: dict, run_id: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    hdr = COVERAGE_COLS
    old = []
    if path.exists():
        raw = list(csv.reader(path.read_text(encoding="utf-8-sig", errors="replace").splitlines()))
        if raw:  # v20: file cũ ít cột hơn -> đọc theo tên cột, cột mới để trống
            h0 = raw[0]
            old = [[dict(zip(h0, r)).get(c, "") for c in hdr] for r in raw[1:] if r]
    row = [datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"), run_id, cov.get("priority", 0), cov.get("rotation_checked", 0),
           cov.get("rotation_total", 0), "có" if cov.get("full_cycle") else "chưa", cov.get("checked", ""),
           cov.get("partial", ""), cov.get("status", "xong"), cov.get("priority_checked", ""), cov.get("priority_total", ""),
           cov.get("rpc", ""), cov.get("pri_cursor", ""), cov.get("rot_cursor", ""), _rot_from_txt(cov),
           cov.get("credit", ""), cov.get("retries", ""), _rot_pos_txt(cov)]
    # 1 dòng / lượt chạy (ghi đè dòng cùng mã lượt khi lưu tiến độ giữa chừng)
    old = [r for r in old if r and not (run_id and len(r) > 1 and r[1] == run_id)]
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(hdr)
        w.writerows(old + [row])
    return safe_replace(tmp, path)


# ------------------------------------------------------------------ xuất
CSV_COLS = ["thoi_gian_utc7", "muc", "tin_hieu", "vi", "token_mint", "sol", "vi_dev_goc", "duong_di", "solscan", "manh",
            "ghi_chu", "chu_ky"]


SIGNAL_PREFIX = [("Tạo token", "token_create"), ("Tạo pool", "pool_create"), ("Mua sớm", "early_buy"),
                 ("Ví mới", "new_wallet"), ("Gom tiền", "consolidation"), ("Hoạt động lại", "reactivated"),
                 ("Chia tiền", "split_then_buy")]
ABBR_RE = re.compile(r"\b(\w{4}…\w{4})\b")
# v20.9 (N2): dòng tóm tắt MẠNH (nhiều ví mạng lưới cùng mua sớm 1 token) – tên hiển thị riêng, không có chữ ký
SUMMARY_NAME_RE = re.compile(r"^\d+ ví mạng lưới cùng mua sớm")
SUMMARY_NOTE_RE = re.compile(r"^\s*(\d+) ví mạng lưới mua sớm")  # ghi_chu của dòng tóm tắt (cả dòng cũ)


def summary_name(n: int) -> str:
    return f"{n} ví mạng lưới cùng mua sớm 1 token"


def is_summary_row(r: dict) -> bool:
    """Dòng tóm tắt MẠNH: early_buy không có chữ ký (cả dòng cũ tên 'Mua sớm…' trước v20.9)."""
    return (r.get("signal") == "early_buy" and not _row_sigs(r)) or bool(SUMMARY_NAME_RE.match(r.get("signal_name") or ""))


def summary_first_buy(conn, mint: str, wallets) -> float | None:
    """v20.9 (N2): giờ lệnh mua sớm SỚM NHẤT (alert_buys, early=1) của các ví cho token; None nếu không tra được."""
    ws = list(wallets or [])
    if not ws or conn is None:
        return None
    q = ",".join("?" * len(ws))
    try:
        r = conn.execute(f"SELECT MIN(time) FROM alert_buys WHERE mint=? AND early=1 AND wallet IN ({q})",
                         [mint, *ws]).fetchone()
    except Exception:  # noqa: BLE001
        return None
    return float(r[0]) if r and r[0] else None


def summary_times(conn, rows: list[dict]) -> dict:
    """v20.9 (N2): {mint: giờ mua sớm sớm nhất} cho dòng tóm tắt cũ trong alerts.csv (ví ghi ở ghi_chu dạng viết tắt
    -> tra theo MỌI ví mua sớm token đó). Không tra được -> không có trong dict (giữ nguyên giờ cũ)."""
    out = {}
    if conn is None:
        return out
    for r in rows:
        m = r.get("mint")
        if not m or m in out or not is_summary_row(r):
            continue
        try:
            x = conn.execute("SELECT MIN(time) FROM alert_buys WHERE mint=? AND early=1", (m,)).fetchone()
        except Exception:  # noqa: BLE001
            x = None
        if x and x[0]:
            out[m] = float(x[0])
    return out


def _ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
    except Exception:
        return 0


def csv_to_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for r in csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()):
        name = r.get("tin_hieu") or ""
        sig_ = "early_buy" if SUMMARY_NAME_RE.match(name) else next((k for p_, k in SIGNAL_PREFIX if name.startswith(p_)), name)
        sol = r.get("sol") or ""
        try:
            sol = float(sol) if sol != "" else ""
        except ValueError:
            pass
        out.append({"time": r.get("thoi_gian_utc7") or "", "ts": _ts(r.get("thoi_gian_utc7") or ""),
                    "level": LEVEL_FROM_VI.get(r.get("muc") or "", r.get("muc") or ""), "signal": sig_,
                    "signal_name": name, "wallet": r.get("vi") or "", "mint": r.get("token_mint") or "", "sol": sol,
                    "origin": r.get("vi_dev_goc") or "", "path": r.get("duong_di") or "", "solscan": r.get("solscan") or "",
                    "strong": bool((r.get("manh") or "").strip()), "note": r.get("ghi_chu") or "", "sig": r.get("chu_ky") or ""})
        _decode_parts(out[-1])
    return out


def _decode_parts(r: dict) -> dict:
    """chu_ky dạng 'sig:sol:ts+sig:sol:ts' = dòng mua sớm đã gộp -> r['sig'] = lệnh đầu, r['parts'] = {sig: (sol, ts)}."""
    s = r.get("sig") or ""
    if ":" not in s:
        return r
    parts = {}
    for x in s.split("+"):
        sg, _, rest = x.partition(":")
        so, _, t = rest.partition(":")
        try:
            parts[sg] = (float(so or 0), float(t or 0))
        except ValueError:
            parts[sg] = (0.0, 0.0)
    r["parts"] = parts
    r["sig"] = min(parts, key=lambda k: parts[k][1]) if parts else ""
    return r


def _encode_sig(r: dict) -> str:
    p = r.get("parts")
    if not p or len(p) < 2:
        return r.get("sig") or ""
    return "+".join(f"{k}:{v[0]:.6g}:{int(v[1])}" for k, v in sorted(p.items(), key=lambda kv: kv[1][1]))


def _aggregate_buys(rows: list[dict], ar: dict) -> list[dict]:
    """(4) ví NỐI ví dev: gộp mọi lệnh mua sớm cùng ví + token thành 1 dòng (số lệnh, tổng SOL).
    (5) ví khác: gộp các lệnh cùng ví + token cách nhau <= collapse_s giây (mặc định 60) thành 1 dòng (cộng SOL).
    Mỗi dòng gộp giữ danh sách {chữ ký: (SOL, thời điểm)} -> gộp lại nhiều lần / thêm dòng thô từ bộ nhớ không bị cộng trùng."""
    if not ar.get("aggregate_buys", True):
        return rows
    win = float(ar.get("buy_collapse_s", 60))
    split_ab = set()
    for r in rows:
        if r.get("signal") == "split_then_buy":
            split_ab |= _buyers(r)
    groups: dict[tuple, list] = {}
    out = []
    for r in rows:
        if r.get("signal") == "early_buy" and r.get("sig"):
            groups.setdefault((r["wallet"], r.get("mint")), []).append(r)
            out.append(("G", (r["wallet"], r.get("mint"))))
        else:
            out.append(("R", r))
    done, res = set(), []
    for kind, x in out:
        if kind == "R":
            res.append(x)
            continue
        if x in done:
            continue
        done.add(x)
        rs = groups[x]
        if len(rs) == 1 and not rs[0].get("parts"):
            res.append(rs[0])
            continue
        parts: dict[str, tuple] = {}
        for r in rs:
            for k, v in (r.get("parts") or {r["sig"]: (float(r.get("sol") or 0), float(r.get("ts") or 0))}).items():
                parts.setdefault(k, v)
        w = rs[0]["wallet"]
        linked = any((r.get("origin") or "").strip() for r in rs) or f"{w[:4]}…{w[-4:]}" in split_ab
        items = sorted(parts.items(), key=lambda kv: kv[1][1])
        clusters = [items] if linked else []
        if not linked:
            for it in items:
                if clusters and it[1][1] - clusters[-1][-1][1][1] <= win:
                    clusters[-1].append(it)
                else:
                    clusters.append([it])
        by_sig = {}
        for r in rs:
            for k in (r.get("parts") or {r["sig"]: 0}):
                by_sig.setdefault(k, r)
        for cl in clusters:
            first = by_sig[cl[0][0]]
            base = dict(first)
            base["parts"] = dict(cl)
            base["sig"] = cl[0][0]
            base["ts"] = cl[0][1][1] or first.get("ts")
            if cl[0][1][1]:
                base["time"] = datetime.fromtimestamp(cl[0][1][1], TZ).strftime("%Y-%m-%d %H:%M:%S")
            base["solscan"] = f"https://solscan.io/tx/{cl[0][0]}"
            base["strong"] = any(by_sig[k].get("strong") for k, _ in cl)
            if any(by_sig[k].get("level") == "red" for k, _ in cl):
                base["level"] = "red"
            n = len(cl)
            note = re.sub(r"^\d+ lệnh mua( trong [\d.]+ giây)? · tổng [\d.]+ SOL · ", "", first.get("note") or "")
            if n > 1:
                tot = sum(v[0] for _, v in cl)
                base["sol"] = round(tot, 4)
                span = cl[-1][1][1] - cl[0][1][1]
                base["note"] = (f"{n} lệnh mua" + ("" if linked else f" trong {span:.0f} giây") + f" · tổng {tot:.4f} SOL · " + note)
            else:
                base["sol"] = cl[0][1][0]
                base["note"] = note
                base.pop("parts", None)
            if not linked or n == 1:
                pass
            res.append(base)
    return res


def _buyers(r) -> set:
    if r.get("buyers"):
        return {f"{w[:4]}…{w[-4:]}" for w in r["buyers"]}
    return set(ABBR_RE.findall((r.get("note") or "").split("cùng mua:")[-1]))


def _origin_devs(r) -> set:
    return {re.sub(r"\s*\(.*?\)\s*$", "", x).strip() for x in (r.get("origin") or "").split("|") if x.strip()}


def reevaluate(rows: list[dict], ar: dict, fungible=None, creator_ok=None, bots=None) -> tuple[list[dict], list[dict]]:
    """Chạy chuẩn hoá tới điểm cố định -> chạy lại trên kết quả không đổi gì (alerts.csv ổn định giữa các lần chạy)."""
    import copy
    def sig_(rs):
        return [(r.get("sig"), r.get("signal"), r.get("wallet"), r.get("mint"), r.get("level"), bool(r.get("strong")),
                 str(r.get("sol")), r.get("note"), tuple(sorted(r.get("parts") or {}))) for r in rs]
    info_all: list[dict] = []
    seen_info = set()
    cur = rows
    for _ in range(4):
        out, info = _reevaluate_once(copy.deepcopy(cur), ar, fungible, creator_ok, bots)
        for r in info:
            k = (r.get("sig"), r.get("wallet"), r.get("mint"))
            if k not in seen_info:
                seen_info.add(k)
                info_all.append(r)
        if cur is not rows and sig_(out) == sig_(cur):
            break
        cur = out
    return out, info_all


def _reevaluate_once(rows: list[dict], ar: dict, fungible=None, creator_ok=None, bots=None) -> tuple[list[dict], list[dict]]:
    """Chuẩn hoá danh sách cảnh báo (dùng cho alerts.csv cũ + mới, và bảng cảnh báo trong bản đồ):
    - bỏ dòng trùng (chữ ký + tín hiệu + ví + token); 1 cảnh báo pool / giao dịch
    - pool: chỉ giữ lệnh RA MẮT pool thật; thêm thanh khoản / mở vị thế CLMM-DLMM -> 'thông tin' (trả về riêng)
    - token mới: bỏ mint không phải token (decimals 0 / NFT / đã đóng) nếu fungible(mint) trả False
    - ví nghi bot bắn tỉa (không nối ví dev, mua sớm >= N token / 7 ngày) -> vàng, không MẠNH; tính lại MẠNH
    - chia tiền rồi cùng mua: gộp thành 1 dòng / token / ví dev (hợp nhất ví mua)
    - v20.3: `bots` ({ví: 'sender'|'buyer'}, bảng bot_wallets): 'chia tiền rồi cùng mua' của ví gửi là bot bắn tỉa
      -> thông tin (lp_info.csv); mua sớm của ví mua thuộc cụm bot -> như bot bắn tỉa (vàng, không MẠNH)
    Trả về (giữ lại, thông tin)."""
    keep, info, seen, pool_sigs = [], [], set(), set()
    bots = bots or {}
    bot_send = {a for a, k in bots.items() if k == "sender"}
    for r in rows:
        k = (r.get("sig"), r.get("signal"), r.get("wallet"), r.get("mint"))
        if k in seen and r.get("signal") != "split_then_buy":  # chia-tiền-rồi-mua: gộp ví mua ở bước sau
            continue
        seen.add(k)
        r = dict(r)
        r.setdefault("signal", "")
        r.setdefault("ts", _ts(r.get("time") or ""))
        if r["signal"] == "pool_create":
            dex, _, ix = (r.get("note") or "").partition(":")
            if not is_launch(dex, ix):
                info.append(dict(r, level="info"))
                continue
            if r.get("sig") and r["sig"] in pool_sigs:
                continue
            pool_sigs.add(r.get("sig"))
        if r["signal"] == "split_then_buy" and r.get("wallet") in bot_send:
            info.append(dict(r, level="info", strong=False,
                             note=(r.get("note") or "") + " · ví gửi nghi bot bắn tỉa (hạ xuống thông tin)"))
            continue
        if r["signal"] == "token_create" and fungible is not None and r.get("mint") and fungible(r["mint"]) is False:
            info.append(dict(r, level="info", note=(r.get("note") or "") + " không phải token (NFT/decimals 0)"))
            continue
        keep.append(dict(r))
    keep = _aggregate_buys(keep, ar)
    # bot bắn tỉa
    win = float(ar.get("sniper_window_days", 7)) * 86400
    n = int(ar.get("sniper_min_tokens", 5))
    first: dict[str, dict] = {}
    for r in keep:
        if r["signal"] == "early_buy" and r.get("sig") and not (r.get("origin") or "").strip():
            d = first.setdefault(r["wallet"], {})
            d[r["mint"]] = min(d.get(r["mint"], r["ts"] or 0), r["ts"] or 0)
    snipers = {a for a, k in bots.items() if k == "buyer"}
    for w, d in first.items():
        ts = sorted(d.values())
        if any(ts[i + n - 1] - ts[i] <= win for i in range(len(ts) - n + 1)):
            snipers.add(w)
    # mua sớm "ngoài mạng lưới": ví mua không nối ví dev VÀ người tạo token không phải ví mạng lưới/theo dõi -> vàng
    ul = ar.get("early_buy_unlinked_level", "yellow")
    net_mints = {r.get("mint") for r in keep if r["signal"] == "token_create"}
    unlinked = set()
    split_ab = set()  # ví nhận từ cụm chia tiền của ví dev = CÓ nối ví dev (dù không nằm trong bản đồ)
    sn_ab = {f"{w[:4]}…{w[-4:]}" for w in snipers}
    grp: dict[tuple, set] = {}
    for r in keep:
        if r["signal"] == "split_then_buy":
            grp.setdefault((r["wallet"], r.get("mint")), set()).update(_buyers(r))
    for g in grp.values():  # chỉ nhóm còn >= N ví sau khi bỏ bot mới là "nối ví dev"
        if len(g - sn_ab) >= int(ar.get("split_then_buy_min_wallets", 2)):
            split_ab |= g - sn_ab
    if ul and ul != "red":
        for r in keep:
            if r["signal"] == "early_buy" and r.get("sig") and not (r.get("origin") or "").strip():
                if f"{r['wallet'][:4]}…{r['wallet'][-4:]}" in split_ab:
                    continue
                if r.get("mint") in net_mints or (creator_ok is not None and creator_ok(r.get("mint"))):
                    continue
                unlinked.add(id(r))
                r["level"], r["strong"] = ul, False
                if "ngoài mạng lưới" not in (r.get("note") or "") and "bắn tỉa" not in (r.get("note") or ""):
                    r["note"] = (r.get("note") or "") + " · ví mua & người tạo token ngoài mạng lưới"
    buyers: dict[str, set] = {}
    for r in keep:
        if r["signal"] == "early_buy" and r.get("sig"):
            if r["wallet"] in snipers:
                r["level"], r["strong"] = ar.get("sniper_level", "yellow"), False
                if "bắn tỉa" not in (r.get("note") or ""):
                    r["note"] = (r.get("note") or "") + " · nghi bot bắn tỉa (không nối ví dev)"
            elif id(r) not in unlinked:
                buyers.setdefault(r["mint"], set()).add(r["wallet"])
    sm = int(ar.get("strong_min_wallets", 2))
    out = []
    for r in keep:
        if r["signal"] == "early_buy":
            ok = len(buyers.get(r["mint"], ())) >= sm
            if not r.get("sig"):  # dòng tổng hợp "N ví mua sớm"
                if not ok:
                    continue
            elif r["wallet"] not in snipers and id(r) not in unlinked:
                r["strong"] = ok
                if r.get("level") != (ar.get("levels") or {}).get("early_buy", "red"):  # hết lý do hạ mức -> trả lại
                    r["level"] = (ar.get("levels") or {}).get("early_buy", "red")
                    r["note"] = re.sub(r" · (nghi bot bắn tỉa \(không nối ví dev\)|ví mua & người tạo token ngoài mạng lưới)", "",
                                       r.get("note") or "")
        out.append(r)
    # gộp chia tiền rồi cùng mua: khoá = (ví gửi + token) HOẶC (token + ví dev gốc giao nhau) – không dựa vào chuỗi tên ví dev
    # ví mua bị loại: bot bắn tỉa / ví mua sớm chỉ có dòng vàng (không nối ví dev) – cần >= N ví còn lại
    eb_lv: dict[str, set] = {}
    for r in out:
        if r["signal"] == "early_buy" and r.get("sig"):
            eb_lv.setdefault(r["wallet"], set()).add(r.get("level"))
    bad = {w for w, lv in eb_lv.items() if lv and "red" not in lv} | snipers
    bad_ab = {f"{w[:4]}…{w[-4:]}" for w in bad}
    smin = int(ar.get("split_then_buy_min_wallets", 2))
    merged: list[dict] = []
    res = []
    for r in out:
        if r["signal"] != "split_then_buy":
            res.append(r)
            continue
        devs = _origin_devs(r)
        m = next((x for x in merged if x["mint"] == r["mint"]
                  and (x["wallet"] == r["wallet"] or (devs and devs & x["_d"]))), None)
        if m is None:
            m = dict(r, _b=_buyers(r), _d=devs, _full=set(r.get("buyers") or []))
            merged.append(m)
            res.append(m)
            continue
        m["_b"] |= _buyers(r)
        m["_d"] |= devs
        m["_full"] |= set(r.get("buyers") or [])
        m["sol"] = max(m.get("sol") or 0, r.get("sol") or 0)
        if len(r.get("origin") or "") > len(m.get("origin") or ""):
            m["origin"] = r["origin"]
        if (r["ts"] or 0) > (m["ts"] or 0):
            m.update(time=r["time"], ts=r["ts"], sig=r["sig"], solscan=r["solscan"])
    drop = set()
    for m in merged:
        b = {x for x in m["_b"] if x not in bad_ab}
        if len(b) < smin:
            drop.add(id(m))
            continue
        if m["_full"]:
            m["buyers"] = sorted(w for w in m["_full"] if w not in bad)
        m["strong"] = True
        if b != _buyers({"note": m.get("note")}):  # đổi nhóm (gộp / bỏ bot) -> viết lại; giữ nguyên nếu không đổi
            m["note"] = f"{len(b)} ví nhận từ cụm chia tiền của ví dev cùng mua: " + ", ".join(sorted(b))
    res = [r for r in res if id(r) not in drop]
    for r in res:
        r.pop("_d", None)
        r.pop("_full", None)
    for r in res:
        r.pop("_b", None)
    return res, info


LOCKED_WRITES: list[str] = []  # v19.1: file đang bị khoá (mở trong Excel) -> đã ghi sang *_moi.csv


def safe_replace(tmp: Path, path: Path) -> Path:
    """Thay file đích bằng file tạm. File đang mở trong Excel (Windows khoá) -> ghi sang <tên>_moi.csv và báo to."""
    try:
        tmp.replace(path)
        return path
    except PermissionError:
        alt = path.with_name(path.stem + "_moi" + path.suffix)
        try:
            tmp.replace(alt)
        except PermissionError:
            alt = path.with_name(path.stem + "_moi_" + datetime.now(TZ).strftime("%H%M%S") + path.suffix)
            tmp.replace(alt)
        LOCKED_WRITES.append(f"{path.name} -> {alt.name}")
        print(f"[!] {path.name} đang mở (Excel?) nên KHÔNG ghi đè được -> đã ghi sang {alt.name}. Đóng file rồi chạy lại để cập nhật.")
        return alt


def is_dust_row(level: str, origin: str, sol, dust: float = 0.05) -> bool:
    """v19.1: cảnh báo nhiễu nhỏ = mức vàng, không nối ví dev, dưới `dust` SOL (1 ví/1 dòng)."""
    if not dust:
        return False
    lv = LEVEL_FROM_VI.get(level, level)
    try:
        v = float(sol) if str(sol).strip() != "" else 0.0
    except (TypeError, ValueError):
        v = 0.0
    return lv == "yellow" and not (origin or "").strip() and v < dust


DUST_MARK = "nhiễu nhỏ (ẩn mặc định)"


def _write_rows(path: Path, rows: list[dict], dust: float = 0.0) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLS)
        for r in rows:
            note = r["note"] or ""
            if dust and r.get("level") != "info" and is_dust_row(r["level"], r["origin"], r["sol"], dust) and DUST_MARK not in note:
                note = (note + " · " if note else "") + DUST_MARK
            w.writerow([r["time"], LEVEL_VI.get(r["level"], r["level"]), r["signal_name"], r["wallet"], r["mint"], r["sol"],
                        r["origin"], r["path"], r["solscan"], "mạnh" if r["strong"] else "", note, _encode_sig(r)])
    safe_replace(tmp, path)


def sync_csv(path: Path, new_rows: list[dict], ar: dict | None = None, fungible=None, info_rows=None,
             creator_ok=None, bots=None, conn=None, baseline: dict | None = None) -> dict:
    """alerts.csv = (dòng cũ + mới) đã chuẩn hoá -> GHI LẠI (tự dọn trùng lần đầu chạy bản mới).
    Dòng 'thông tin' (thêm thanh khoản CLMM/DLMM, mint NFT) chuyển sang lp_info.csv.
    v20.9.1 (B2): baseline = alert_baseline(path) chụp MỘT lần lúc bắt đầu bước cảnh báo -> mọi số đếm (added, grown,
    new_tx, re_seen, strong_up, before) so với mốc này, không so với lần ghi tạm trước; retimed_summary cộng dồn."""
    ar = ar or DEFAULT_ALERTS
    path.parent.mkdir(parents=True, exist_ok=True)
    old = csv_to_rows(path)
    retimed = 0
    work = old
    if conn is not None:  # v20.9 (N2): dòng tóm tắt cũ dùng giờ chạy -> giờ mua sớm sớm nhất (tra được mới sửa)
        st_ = summary_times(conn, old)
        work = [dict(r) for r in old]
        for r in work:
            t_ = st_.get(r.get("mint")) if is_summary_row(r) else None
            if t_ and abs(float(r.get("ts") or 0) - t_) > 1:
                r["ts"] = t_
                r["time"] = datetime.fromtimestamp(t_, TZ).strftime("%Y-%m-%d %H:%M:%S")
                retimed += 1
    # v20.9.1 (P1-4, L-a): dòng tóm tắt cũ (tên 'Mua sớm…' trước v20.9) -> tên riêng 'N ví mạng lưới cùng mua sớm 1 token'
    relabeled = 0
    if work is old:
        work = [dict(x) for x in old]
    for r in work:
        if is_summary_row(r) and not SUMMARY_NAME_RE.match(r.get("signal_name") or ""):
            m_ = SUMMARY_NOTE_RE.match(r.get("note") or "")
            if m_:
                r["signal_name"] = summary_name(int(m_.group(1)))
                relabeled += 1
    rows, info = reevaluate(work + dedup_alerts(list(new_rows)), ar, fungible, creator_ok, bots)
    _write_rows(path, rows, float(ar.get("dust_sol", 0.05) or 0))
    ip = path.with_name("lp_info.csv")
    inf_old = csv_to_rows(ip)
    allinf, seen = [], set()
    for r in inf_old + info + list(info_rows or []):
        k = (r.get("sig"), r.get("wallet"), r.get("mint"), r.get("note"))
        if k not in seen:
            seen.add(k)
            allinf.append(dict(r, level="info", strong=False))
    if allinf:
        _write_rows(ip, allinf)
    if baseline is not None:  # v20.9.1 (B2)
        baseline["retimed"] = int(baseline.get("retimed", 0) or 0) + retimed
        baseline["relabeled"] = int(baseline.get("relabeled", 0) or 0) + relabeled
        acc = alert_accounting(baseline.get("rows") or [], rows, new_rows)
        return {"before": int(baseline.get("n", len(baseline.get("rows") or []))), "after": len(rows),
                "new": len(new_rows), "moved_info": len(info), "retimed_summary": baseline["retimed"],
                "relabeled_summary": baseline["relabeled"], "baseline": True, **acc}
    acc = alert_accounting(work, rows, new_rows)
    return {"before": len(old), "after": len(rows), "new": len(new_rows), "moved_info": len(info),
            "retimed_summary": retimed, "relabeled_summary": relabeled, **acc}


def alert_baseline(path: Path) -> dict:
    """v20.9.1 (B2): mốc đếm của CẢ bước cảnh báo – chụp alerts.csv một lần khi bắt đầu bước (số dòng, dòng đã chuẩn
    hoá = khoá chữ ký + khoá tóm tắt). Truyền vào mọi lần sync_csv của bước (ghi tạm 5 phút/lần + lần cuối)."""
    rows = csv_to_rows(path)
    return {"rows": rows, "n": len(rows), "retimed": 0}


def _row_sigs(r: dict) -> set:
    return set((r.get("parts") or {}).keys()) or ({r["sig"]} if r.get("sig") else set())


def alert_accounting(old_rows: list[dict], final_rows: list[dict], new_rows: list[dict]) -> dict:
    """v20.8 (review 3): tách con số 'cảnh báo mới' (v20.7.1 in '188 cảnh báo MỚI' nhưng alerts.csv chỉ thêm 4 dòng):
      added   = dòng THẬT SỰ mới trong alerts.csv (không chung giao dịch nào với dòng cũ cùng ví/loại/token);
      grown   = dòng cũ được thêm giao dịch (gộp mua sớm…) hoặc đổi mức / ghi chú tại chỗ;
      new_tx  = giao dịch phát hiện lần đầu trong lượt (chưa có trong alerts.csv trước đó);
      merged_tx = phần new_tx rơi vào dòng cũ (không tạo dòng mới);
      re_seen = cảnh báo phát ra lại nhưng ĐÃ có trong alerts.csv (đọc lại từ bộ nhớ / quét lại);
      strong_up = v20.9 (N2): dòng tóm tắt MẠNH mới (nhiều ví mạng lưới cùng mua sớm 1 token, không chữ ký) – đếm
                  RIÊNG, không cộng vào added / new_tx (mọi lệnh mua đã có dòng giao dịch riêng)."""
    def gk(r):
        return (r.get("wallet") or "", r.get("signal") or "", r.get("mint") or "")
    old_sigs: dict = {}
    old_by_sig: dict = {}
    old_nosig = set()
    for r in old_rows:
        ss = _row_sigs(r)
        old_sigs.setdefault(gk(r), set()).update(ss)
        for s_ in ss:
            old_by_sig[(gk(r), s_)] = r
        if not ss:
            old_nosig.add(gk(r) + (r.get("time") or "",))
    added = grown = strong_up = 0
    old_summ_m = {r.get("mint") or "" for r in old_rows if is_summary_row(r)}
    for r in final_rows:
        ss = _row_sigs(r)
        if is_summary_row(r):  # v20.9 (N2): 1 dòng tóm tắt / token
            if (r.get("mint") or "") not in old_summ_m:
                strong_up += 1
            continue
        if not ss:
            if gk(r) + (r.get("time") or "",) not in old_nosig:
                added += 1
            continue
        have = old_sigs.get(gk(r), set())
        if not (ss & have):
            added += 1
            continue
        o = next((old_by_sig[(gk(r), s_)] for s_ in ss if (gk(r), s_) in old_by_sig), None)
        if (ss - have) or (o is not None and (o.get("level") != r.get("level") or (o.get("note") or "") != (r.get("note") or ""))):
            grown += 1
    new_tx, re_seen, seen = 0, 0, set()
    for r in new_rows:
        if is_summary_row(r):
            continue
        for s_ in (_row_sigs(r) or {""}):
            k = (gk(r), s_)
            if k in seen:
                continue
            seen.add(k)
            if s_ and s_ in old_sigs.get(gk(r), set()):
                re_seen += 1
            else:
                new_tx += 1
    # v20.9.1 (B2): dòng cũ (lúc bắt đầu) không còn là dòng riêng (gộp vào dòng khác / loại khi chuẩn hoá / chuyển
    # lp_info) -> MỚI thật + nâng MẠNH − gone_old = dòng sau − dòng trước (khớp CHÍNH XÁC)
    gone_old = len(old_rows) - (len(final_rows) - added - strong_up)
    return {"added": added, "grown": grown, "new_tx": new_tx, "merged_tx": max(0, new_tx - added), "re_seen": re_seen,
            "strong_up": strong_up, "gone_old": gone_old}


def sync_message(res: dict, n_new: int, n_updated: int = 0) -> str:
    """Dòng báo cáo alerts.csv: chỉ đếm cảnh báo MỚI thật (không tính cảnh báo cũ đọc lại từ bộ nhớ)."""
    d = res["after"] - res["before"]
    msg = (f"    alerts.csv: {res['before']} dòng trước -> {res['after']} dòng sau ({d:+d}) · "
           f"{n_new} cảnh báo mới")
    if n_updated:
        msg += f" · {n_updated} cập nhật tại chỗ"
    gone = res["before"] + n_new - res["after"]
    if gone > 0:
        msg += f" · {gone} dòng trùng/gộp/loại khi chuẩn hoá"
    if res.get("moved_info"):
        msg += f" · {res['moved_info']} dòng chuyển sang lp_info.csv (thanh khoản/NFT/không phải pool thật)"
    if "added" in res:  # v20.8: số thật
        msg += (f"\n    -> {res['added']} dòng MỚI thật · {res.get('grown', 0)} dòng cũ được cập nhật/thêm giao dịch"
                f" · {res.get('new_tx', 0)} giao dịch mới ({res.get('merged_tx', 0)} gộp vào dòng có sẵn)"
                f" · {res.get('re_seen', 0)} cảnh báo cũ phát lại (đã có, không tính là mới)")
        if res.get("strong_up") or res.get("retimed_summary"):  # v20.9 (N2)
            msg += (f"\n    -> {res.get('strong_up', 0)} dòng nâng MẠNH (nhiều ví mạng lưới cùng mua sớm 1 token – tóm tắt,"
                    " không tính là MỚI)")
            if res.get("retimed_summary"):
                msg += f" · sửa giờ {res['retimed_summary']} dòng tóm tắt cũ theo lệnh mua sớm sớm nhất"
        if res.get("relabeled_summary"):  # v20.9.1 (P1-4)
            msg += f"\n    -> đổi tên {res['relabeled_summary']} dòng tóm tắt cũ 'Mua sớm…' thành 'N ví mạng lưới cùng mua sớm 1 token'"
        if "gone_old" in res:  # v20.9.1 (B2): đối chiếu số dòng – khớp chính xác
            g_ = int(res["gone_old"])
            msg += (f"\n    -> đối chiếu: {res['added']} MỚI thật + {res.get('strong_up', 0)} nâng MẠNH "
                    f"{'−' if g_ >= 0 else '+'} {abs(g_)} dòng cũ {'gộp/loại' if g_ >= 0 else 'tách ra'} = {d:+d} dòng "
                    f"(sau − {'lúc bắt đầu bước' if res.get('baseline') else 'trước'})")
    return msg


def append_csv(path: Path, rows: list[dict]) -> Path:  # tương thích cũ
    sync_csv(path, rows)
    return path


def recent_alerts(conn, days: float = 7, now=None, ar=None, fungible=None, creator_ok=None, bots=None) -> list[dict]:
    conn.executescript(SCHEMA)
    since = (now or time.time()) - days * 86400
    out = [json.loads(r[0]) | {"run_id": r[1]} for r in conn.execute(
        "SELECT row, run_id FROM alerts WHERE created >= ? ORDER BY created DESC", (since,))]
    return reevaluate(out, ar or DEFAULT_ALERTS, fungible, creator_ok, bot_wallets(conn, ar) if bots is None else bots)[0]


def last_run_id(conn):
    conn.executescript(SCHEMA)
    r = conn.execute("SELECT run_id FROM alerts ORDER BY created DESC LIMIT 1").fetchone()
    return r[0] if r else None


def alert_nodes(conn) -> list[tuple]:
    conn.executescript(SCHEMA)
    return conn.execute("SELECT address, seed, sender, sol, sig, time FROM alert_nodes").fetchall()


def inject_alert_nodes(payload: dict, rows: list[tuple], colors: dict) -> int:
    """Thêm ví mới (tín hiệu new_wallet) vào bản đồ của ví dev, nối với ví gửi."""
    seed = payload["meta"]["seed_info"].get("address")
    ids = {n["id"] for n in payload["nodes"]}
    added = 0
    for addr, s, sender, sol, sig, t in rows:
        if s != seed or addr in ids or sender not in ids:
            continue
        snd = next(n for n in payload["nodes"] if n["id"] == sender)
        depth = (snd.get("depth_by_seed") or {}).get(seed, snd.get("depth", 0)) + 1
        path = (snd.get("paths") or [[seed, sender]])[0] + [addr]
        title = f"🔔 VÍ MỚI (cảnh báo)\n{addr}\nNhận {sol:,.2f} SOL từ {sender[:4]}…{sender[-4:]}"
        col = colors.get("alert", "#e64980")
        payload["nodes"].append({
            "id": addr, "label": "🔔 Ví mới", "type": "wallet", "exchange": "", "source": "alert", "depth": depth,
            "seeds": [seed], "shared": False, "truncated": False, "stop_reason": "", "stop_text": "Ví mới thêm từ cảnh báo",
            "note": "tự thêm từ cảnh báo ví mới", "vol_in": sol, "vol_out": 0, "paths": [path],
            "depth_by_seed": {seed: depth}, "role_by_seed": {seed: "recipient"}, "splits": [], "flag": None, "alert_node": True,
            "vis": {"id": addr, "label": "🔔 Ví mới", "size": 16, "borderWidth": 4,
                    "color": {"background": col, "border": "#ffffff", "highlight": {"background": col, "border": "#fff"},
                              "hover": {"background": col, "border": "#fff"}}, "title": title}})
        eid = f"al{len(payload['edges'])}"
        payload["edges"].append({"id": eid, "from": sender, "to": addr, "sol": sol, "usd": 0, "sol_eq": sol, "count": 1,
                                 "first_time": t, "last_time": t, "seeds": [seed],
                                 "txs": [{"sig": sig, "sol_eq": sol, "asset": "SOL", "amount": sol, "time": t}],
                                 "vis": {"id": eid, "from": sender, "to": addr, "label": f"{sol:,.2f} SOL", "width": 2,
                                         "dashes": True, "color": {"color": col}, "title": f"Cảnh báo ví mới · {sol:,.2f} SOL"}})
        ids.add(addr)
        added += 1
    return added


BADGE_RE = re.compile(r"\s*🔔\d+$")
STRONG_COLOR = "#b00020"  # đỏ thẫm cho ví có cảnh báo MẠNH


def apply_alert_borders(payload: dict, alerts: list[dict]) -> None:
    """Gắn cảnh báo lên bong bóng: huy hiệu 🔔<số> cạnh nhãn, viền hồng nét đứt; cảnh báo MẠNH -> đỏ thẫm +
    cờ nhấp nháy (template.html tự tạo hiệu ứng). n["alerts"] = danh sách để bảng bên hiện khi bấm vào ví."""
    by: dict[str, list] = {}
    for r in alerts:
        by.setdefault(r["wallet"], []).append(r)
    for n in payload["nodes"]:
        rs = sorted(by.get(n["id"]) or [], key=lambda x: -(x.get("ts") or 0))
        v = n.get("vis")
        if not v:
            continue
        v.pop("shapeProperties", None)  # tiêu đề/viền gốc đã được apply_flags tính lại trước đó
        v["label"] = BADGE_RE.sub("", v.get("label") or "")
        base_bg = n.setdefault("alert_base_bg", v["color"].get("background"))
        v["color"]["background"] = base_bg  # khôi phục màu gốc (cảnh báo có thể đã hết hạn)
        n["alert_count"] = len(rs)
        n["alert_strong"] = any(x.get("strong") for x in rs)
        if rs:
            v["label"] = (v["label"] + f" 🔔{len(rs)}").strip()
            v["color"]["border"] = STRONG_COLOR if n["alert_strong"] else "#e64980"
            if n["alert_strong"]:
                v["color"]["background"] = STRONG_COLOR
            v["borderWidth"] = max(v.get("borderWidth", 1.5), 6)
            v["shapeProperties"] = {"borderDashes": False if n["alert_strong"] else [6, 3]}
            v["title"] += f"\n🔔 {len(rs)} cảnh báo" + (" (có MẠNH)" if n["alert_strong"] else "") + ": " + "; ".join(
                f"{x['signal_name']}{' (MẠNH)' if x['strong'] else ''} {x['time']}" for x in rs[:4]) + " – bấm để xem"
        n["alerts"] = rs


RUN_LOG_COLS = ["thoi_gian_utc7", "lua_chon", "so_vi", "so_canh_bao_moi", "so_loi", "thoi_luong_phut",
                "canh_bao_phut", "theo_vi_dev", "ghi_chu",
                "trang_thai", "vi_da_kiem_tra", "dung_tai", "so_request", "ma_lan_chay",
                # v20: chỗ dừng từng nhóm của bước cảnh báo + credit ước tính + thử lại theo mã lỗi / loại request
                "con_tro_uu_tien", "con_tro_xoay_vong", "xoay_vong_tu_vi_tri", "credit_uoc_tinh", "thu_lai_chi_tiet",
                "quy_credit",
                # v20.3: credit Helius Enhanced (lọc trước ví dev) riêng + credit thực dùng theo ví dev / nhóm ví dev
                "credit_enhanced", "credit_parsed_events", "credit_theo_dev",
                # v20.6 (L-2): ví dev bị hoãn lọc trước nhiều lượt liên tiếp
                "canh_bao_loc_truoc",
                # v20.8: so_canh_bao_moi = dòng MỚI thật; phát hiện trong lượt + chi tiết đếm tách riêng
                "phat_hien_trong_luot", "canh_bao_chi_tiet",
                # v20.9 (P1-4): tốc độ ĐO được theo loại request (TB, đỉnh 1s/10s, 429) + dòng kiểm PE
                "toc_do_do", "pe_do"]


def _read_run_log(path: Path) -> list[list[str]]:
    """Đọc run_log.csv (mọi phiên bản cũ) -> các dòng theo RUN_LOG_COLS hiện tại (cột mới để trống)."""
    if not path.exists():
        return []
    rows = list(csv.reader(path.read_text(encoding="utf-8-sig").splitlines()))
    if not rows:
        return []
    hdr = rows[0]
    return [[dict(zip(hdr, r)).get(c, "") for c in RUN_LOG_COLS] for r in rows[1:] if r]


def write_run_log_row(path: Path, row: dict) -> Path:
    """Ghi / CẬP NHẬT 1 dòng theo ma_lan_chay (ghi 'đang chạy' lúc bắt đầu, cập nhật sau mỗi ví dev / bước cảnh báo,
    chốt trạng thái cuối ở finally). Bị tắt cửa sổ giữa chừng thì vẫn còn dòng 'đang chạy' với tiến độ cuối cùng."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = _read_run_log(path)
    vals = [str(row.get(c, "")) if row.get(c) is not None else "" for c in RUN_LOG_COLS]
    rid = row.get("ma_lan_chay")
    ix = RUN_LOG_COLS.index("ma_lan_chay")
    i = next((k for k, r in enumerate(rows) if rid and r[ix] == rid), None)
    if i is None:
        rows.append(vals)
    else:
        rows[i] = vals
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(RUN_LOG_COLS)
        w.writerows(rows)
    safe_replace(tmp, path)
    return path


def append_run_log(path: Path, choice: str, n_wallets: int, n_alerts: int, n_errors: int, note: str = "",
                   duration_s=None, per_seed: str = "", alerts_s=None, status: str = "ok", checked: str = "",
                   stopped_at: str = "", requests_n=None, run_id: str = "", extra: dict | None = None) -> Path:
    """run_log.csv: 1 dòng / lượt chạy. File cũ (6 / 9 cột) được nâng cấp tại chỗ: dòng cũ để trống các cột mới."""
    return write_run_log_row(path, {
        "thoi_gian_utc7": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"), "lua_chon": choice, "so_vi": n_wallets,
        "so_canh_bao_moi": n_alerts, "so_loi": n_errors,
        "thoi_luong_phut": f"{duration_s / 60:.1f}" if duration_s is not None else "",
        "canh_bao_phut": f"{alerts_s / 60:.1f}" if alerts_s is not None else "", "theo_vi_dev": per_seed,
        "ghi_chu": note, "trang_thai": status, "vi_da_kiem_tra": checked, "dung_tai": stopped_at,
        "so_request": "" if requests_n is None else requests_n, "ma_lan_chay": run_id,
        **{k: v for k, v in (extra or {}).items() if k in RUN_LOG_COLS}})

def fungible_checker(conn, rpc, mints) -> "callable":
    """Mint có phải token thật (decimals > 0, còn tồn tại)? Nhớ trong bảng mint_meta. Mint đuôi 'pump' = token pump.fun.
    rpc=None (offline) -> không kết luận (giữ nguyên)."""
    conn.executescript(SCHEMA)
    need = sorted({m for m in mints if m and not m.endswith("pump")} -
                  {r[0] for r in conn.execute("SELECT mint FROM mint_meta")})
    if rpc is not None:
        for i in range(0, len(need), 100):
            chunk = need[i:i + 100]
            try:
                res = rpc.call("getMultipleAccounts", [chunk, {"encoding": "jsonParsed"}])
            except Exception:
                break
            for m, v in zip(chunk, (res or {}).get("value") or []):
                info = (((v or {}).get("data") or {}).get("parsed") or {}).get("info") or {} if isinstance((v or {}).get("data"), dict) else {}
                conn.execute("INSERT OR REPLACE INTO mint_meta VALUES (?,?,?,?)",
                             (m, info.get("decimals"), 1 if v else 0, time.time()))
        conn.commit()
    meta = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT mint, decimals, exists_ FROM mint_meta")}

    def f(m):
        if m.endswith("pump"):
            return True
        if m not in meta:
            return None
        dec, ex = meta[m]
        return bool(ex) and (dec or 0) > 0
    return f


def creator_checker(conn, net: dict | None, seeds=None, extra=None):
    """mint -> True nếu người tạo token (mint_info.creator) là ví dev / ví trong bản đồ / ví theo dõi; None nếu chưa biết."""
    known = set(seeds or []) | set(extra or [])
    for a, n in ((net or {}).get("nodes") or {}).items():
        if not n.get("excluded"):
            known.add(a)
    if conn is not None:
        conn.executescript(SCHEMA)
        known |= {a for (a,) in conn.execute("SELECT address FROM watch_flag_seen")}

    def ok(mint):
        if not mint or conn is None:
            return None
        r = conn.execute("SELECT creator FROM mint_info WHERE mint=?", (mint,)).fetchone()
        if not r or not r[0]:
            return None
        return r[0] in known
    return ok


# ------------------------------------------------------------------ v19: gộp cảnh báo theo token + dev tạo token hàng loạt
def _dev_name(s: str) -> str:
    return re.sub(r"\s*\(.*?\)", "", (s or "").split(" | ")[0]).strip()


def _csv_ts(s: str) -> float:
    try:
        return datetime.strptime((s or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return 0.0


def _f(x) -> float:
    try:
        return float(str(x).replace(",", ".") or 0)
    except ValueError:
        return 0.0


def _span_txt(sec: float) -> str:
    m = sec / 60
    if m < 60:
        return f"{m:.1f}".replace(".", ",") + " phút"
    return f"{m / 60:.1f}".replace(".", ",") + " giờ"


def token_groups(rows: list[dict], dust: float = 0.05) -> list[dict]:
    """Gộp các dòng alerts.csv cùng token: dev, số ví, thời gian, tổng SOL mua -> 1 câu dễ đọc."""
    g: dict[str, dict] = {}
    for r in rows:
        m = (r.get("token_mint") or "").strip()
        if not m:
            continue
        x = g.setdefault(m, {"mint": m, "devs": set(), "wallets": set(), "ts": [], "sol": 0.0, "levels": set(),
                             "signals": set(), "strong": False, "n": 0})
        x["n"] += 1
        d = _dev_name(r.get("vi_dev_goc", ""))
        if d:
            x["devs"].add(d)
        if r.get("vi"):
            x["wallets"].add(r["vi"])
        t = _csv_ts(r.get("thoi_gian_utc7", ""))
        if t:
            x["ts"].append(t)
        sig = r.get("tin_hieu", "")
        x["signals"].add(sig)
        if sig.startswith("Mua sớm") or sig.startswith("Chia tiền"):
            x["sol"] += _f(r.get("sol"))
        x["levels"].add(r.get("muc", ""))
        x["sol_any"] = x.get("sol_any", 0.0) + _f(r.get("sol"))
        x["strong"] = x["strong"] or bool((r.get("manh") or "").strip())
    out = []
    rank = {"Đỏ": 0, "Cam": 1, "Vàng": 2}
    for x in g.values():
        span = (max(x["ts"]) - min(x["ts"])) if x["ts"] else 0
        devs = sorted(x["devs"])
        nw = len(x["wallets"])
        who = (" + ".join(devs) + f" cùng {nw} ví") if devs else f"{nw} ví (không nối ví dev nào)"
        sol_txt = f"{x['sol']:.2f}".replace(".", ",")
        txt = f"{who} mua token {x['mint'][:4]}…{x['mint'][-4:]} trong {_span_txt(span)}, tổng {sol_txt} SOL" \
            if x["sol"] else f"{who} có tín hiệu với token {x['mint'][:4]}…{x['mint'][-4:]} trong {_span_txt(span)}"
        lv = min(x["levels"], key=lambda k: rank.get(k, 9)) if x["levels"] else ""
        out.append({"token_mint": x["mint"], "muc_cao_nhat": lv, "co_dev": "có" if devs else "không",
                    "vi_dev": " | ".join(devs), "so_vi": nw, "so_canh_bao": x["n"], "tong_sol_mua": round(x["sol"], 4),
                    "bat_dau": datetime.fromtimestamp(min(x["ts"]), TZ).strftime("%Y-%m-%d %H:%M:%S") if x["ts"] else "",
                    "khoang_phut": round(span / 60, 2), "manh": "có" if x["strong"] else "",
                    "tin_hieu": " | ".join(sorted(s for s in x["signals"] if s)), "tom_tat": txt,
                    "nhieu_nho": "có" if (dust and lv == "Vàng" and not devs and nw <= 1 and x.get("sol_any", 0.0) < dust) else ""})
    out.sort(key=lambda r: (r["co_dev"] != "có", rank.get(r["muc_cao_nhat"], 9), -r["tong_sol_mua"], r["bat_dau"]))
    return out


TOKEN_COLS = ["token_mint", "muc_cao_nhat", "co_dev", "vi_dev", "so_vi", "so_canh_bao", "tong_sol_mua", "bat_dau",
              "khoang_phut", "manh", "tin_hieu", "tom_tat"]  # v19.1: nhóm nhiễu nhỏ không ghi vào file


def write_token_summary(alerts_csv: Path, out: Path | None = None, dust: float = 0.05, show_dust: bool = False) -> Path:
    """output/alerts_theo_token.csv (giữ nguyên alerts.csv). v19.1: bỏ nhóm 'nhiễu nhỏ' (vàng, 1 ví, không nối dev,
    dưới dust SOL) trừ khi show_dust; dòng cuối ghi số nhóm đã ẩn."""
    out = out or alerts_csv.with_name("alerts_theo_token.csv")
    rows = csv_to_raw(alerts_csv)
    groups = token_groups(rows, dust)
    hidden = 0
    tmp = out.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, TOKEN_COLS, extrasaction="ignore")
        w.writeheader()
        for r in groups:
            if r.get("nhieu_nho") and not show_dust:
                hidden += 1
                continue
            w.writerow(r)
        if hidden:
            w.writerow({"token_mint": "", "tom_tat": f"(đã ẩn {hidden} token nhiễu nhỏ: vàng, 1 ví, không nối dev, dưới {dust:g} SOL – "
                                                     "xem trong alerts.csv hoặc đặt alerts.show_dust = true)"})
    return safe_replace(tmp, out)


def csv_to_raw(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return list(csv.DictReader(path.read_text(encoding="utf-8-sig", errors="replace").splitlines()))


def serial_launchers(rows: list[dict], min_tokens: int = 5, window_h: float = 24) -> list[dict]:
    """Dev (hoặc ví) tạo NHIỀU HƠN min_tokens token trong window_h giờ -> thẻ 'dev tạo token hàng loạt'."""
    by: dict[str, list] = {}
    for r in rows:
        if not (r.get("tin_hieu") or "").startswith("Tạo token"):
            continue
        t = _csv_ts(r.get("thoi_gian_utc7", ""))
        m = (r.get("token_mint") or "").strip()
        if not t or not m:
            continue
        key = _dev_name(r.get("vi_dev_goc", "")) or (r.get("vi") or "?")
        by.setdefault(key, []).append((t, m, r.get("vi", "")))
    out = []
    win = window_h * 3600
    for dev, ev in by.items():
        ev.sort()
        best, bi, j = 0, (0, 0), 0
        for i in range(len(ev)):
            while ev[i][0] - ev[j][0] > win:
                j += 1
            k = len({m for _, m, _ in ev[j:i + 1]})
            if k > best:
                best, bi = k, (j, i)
        if best > min_tokens:
            seg = ev[bi[0]:bi[1] + 1]
            out.append({"dev": dev, "n_tokens": best, "from": datetime.fromtimestamp(seg[0][0], TZ).strftime("%Y-%m-%d %H:%M"),
                        "to": datetime.fromtimestamp(seg[-1][0], TZ).strftime("%Y-%m-%d %H:%M"),
                        "mints": list(dict.fromkeys(m for _, m, _ in seg))[:50], "wallets": sorted({w for _, _, w in seg if w}),
                        "last": datetime.fromtimestamp(ev[-1][0], TZ).strftime("%Y-%m-%d %H:%M")})
    out.sort(key=lambda x: (-x["n_tokens"], x["dev"]))
    return out


# ---------------------------------------------------------------- v20.8: in cảnh báo gọn hơn trên màn hình
def _lv_vi(r: dict) -> str:
    return {"red": "ĐỎ", "orange": "CAM"}.get(r.get("level"), "VÀNG") + (" · MẠNH" if r.get("strong") else "")


def alert_screen_lines(rows: list[dict], now: float | None = None, botlike_min: int = 10, old_hours: float = 72,
                       factories=None) -> list[str]:
    """v20.8 (review 9): dòng in màn hình cho cảnh báo của lượt (alerts.csv vẫn giữ TỪNG dòng):
      - ví CÓ nối ví dev mà có >= botlike_min dòng 'mua sớm' trong lượt -> gộp 1 dòng / ví, vẫn ĐỎ, tag
        'giống bot, có nối dev' (KHÔNG hạ mức, KHÔNG đưa vào luật bot – luật bot chỉ cho ví không nối dev);
      - giao dịch cũ hơn old_hours giờ -> nhóm riêng 'phát hiện mới · giao dịch cũ (>72h)';
      - dòng không nối ví dev ghi rõ '(không nối ví dev)'.
    v20.9: số lệnh / khoảng thời gian dòng 'giống bot' CHỈ lấy từ dòng có chữ ký (N2 – dòng tóm tắt không có giờ mua
    thật); ví đã in ở dòng 🏭 (factories) ghi thêm '(cũng là máy tạo coin 🏭 ở trên)' (P3-1)."""
    now = float(now or time.time())
    fac = set(factories or ())
    fac_tag = " (cũng là máy tạo coin 🏭 ở trên)"
    by_w: dict = {}
    for r in rows:
        if r.get("signal") == "early_buy" and (r.get("origin") or "").strip():
            by_w.setdefault(r.get("wallet"), []).append(r)
    botlike = {w for w, rs in by_w.items() if botlike_min and sum(1 for x in rs if x.get("sig")) >= botlike_min}
    order = sorted(rows, key=lambda x: (x.get("level") != "red", not x.get("strong"), x.get("ts") or 0))
    fresh, old, done = [], [], set()

    def one(r):
        return (f"  [{_lv_vi(r)}] {r.get('time')} · {r.get('signal_name')} · {r.get('wallet')}"
                + (f" · token {r['mint']}" if r.get("mint") else "")
                + (f" · {r['sol']} SOL" if r.get("sol") not in ("", None) else "")
                + (f" · {r['origin']}" if (r.get("origin") or "").strip()
                   else f" · {r['via_split']}" if r.get("via_split") else " · (không nối ví dev)")  # v20.9.1 (L-b)
                + (fac_tag if r.get("wallet") in fac else "")
                + (f"\n      {r['solscan']}" if r.get("solscan") else ""))
    for r in order:
        w = r.get("wallet")
        if w in botlike and r.get("signal") == "early_buy":
            if w in done:
                continue
            done.add(w)
            rs = [x for x in by_w[w] if x.get("sig")] or by_w[w]
            ts = sorted(float(x.get("ts") or 0) for x in rs if x.get("ts") and x.get("sig"))
            span = ""
            if ts:
                f_ = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m %H:%M")  # noqa: E731
                span = f" ({f_(ts[0])} -> {f_(ts[-1])})"
            sol = sum(float(x.get("sol") or 0) for x in rs if str(x.get("sol") or "").strip() not in ("",))
            lv = "ĐỎ" + (" · MẠNH" if any(x.get("strong") for x in rs) else "") if any(x.get("level") == "red" for x in rs) \
                else _lv_vi(rs[0])
            line = (f"  [{lv} · giống bot, có nối dev] {w} · {len(rs)} lệnh mua sớm trên "
                    f"{len({x.get('mint') for x in rs if x.get('mint')})} token{span} · tổng {sol:.4g} SOL · "
                    f"{(rs[0].get('origin') or '').strip()}" + (fac_tag if w in fac else "")
                    + " -> chi tiết từng lệnh: alerts.csv")
            (old if ts and now - ts[-1] > old_hours * 3600 else fresh).append(line)
            continue
        t_ = float(r.get("ts") or 0)
        (old if t_ and now - t_ > old_hours * 3600 else fresh).append(one(r))
    out = list(fresh)
    if old:
        out.append(f"  — phát hiện mới · giao dịch cũ (>{old_hours:g}h): {len(old)} dòng —")
        out += old
    return out


def reactivation_report(flags_current: Path, conn, days: float = 7, now: float | None = None) -> dict:
    """v20.9 (N1): báo cáo CHỈ ĐỌC – ví có cờ 'Hoạt động lại' (flags_current.csv) với ngày hoạt động lại trong `days`
    ngày qua mà CHƯA có cảnh báo reactivated. Phân loại lý do theo con trỏ cảnh báo (alert_cursor):
    - no_cursor: chưa kiểm tra lần nào (lần đầu sẽ xét khoảng trống trong trang chữ ký – v20.9);
    - cursor_after: con trỏ đã đặt SAU ngày hoạt động lại (từ trước v20.9) -> không còn mốc cũ để phát;
    - cursor_before: con trỏ trước ngày hoạt động lại -> lần kiểm tra tới sẽ phát theo đường con trỏ."""
    now = now or time.time()
    res = {"flagged": 0, "alerted": 0, "missing": 0, "no_cursor": 0, "cursor_after": 0, "cursor_before": 0, "wallets": []}
    if not flags_current or not Path(flags_current).exists():
        return res
    rx = re.compile(r"Hoạt động lại (\d{2})/(\d{2})/(\d{4})")
    alerted = set()
    try:
        for (k,) in conn.execute("SELECT key FROM alerts WHERE key LIKE '%|reactivated|%'"):
            alerted.add(k.rsplit("|", 1)[-1])
    except Exception:  # noqa: BLE001
        pass
    since = now - days * 86400
    for r in csv.DictReader(Path(flags_current).read_text(encoding="utf-8-sig").splitlines()):
        m = rx.search(r.get("reason") or "")
        if not m:
            continue
        try:
            t = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=TZ).timestamp()
        except ValueError:
            continue
        if t < since - 86400:  # ngày (không có giờ) -> nới 1 ngày
            continue
        a = r.get("address") or ""
        res["flagged"] += 1
        res.setdefault("flagged_addrs", []).append(a)
        if a in alerted:
            res["alerted"] += 1
            continue
        res["missing"] += 1
        cur = conn.execute("SELECT last_time, checked_at FROM alert_cursor WHERE address=?", (a,)).fetchone()
        if not cur:
            k = "no_cursor"
        elif (cur[0] or 0) >= t:  # giao dịch ở con trỏ đã ở/sau ngày hoạt động lại
            k = "cursor_after"
        else:
            k = "cursor_before"
        res[k] += 1
        res["wallets"].append((a, m.group(0)[len("Hoạt động lại "):], k))
    return res


def reactivation_report_line(rep: dict, days: float = 7, emitted=None) -> str:
    """v20.9.1 (P1-2): câu chữ không mâu thuẫn – ví chưa kiểm tra 'sẽ xét ở lần đầu'; cảnh báo phát lượt này ghi rõ
    bao nhiêu ví KHÔNG có cờ (không nằm trong số ví có cờ đếm ở đầu dòng). emitted = ví được phát lượt này."""
    em = list(dict.fromkeys(emitted or ()))
    fl = set(rep.get("flagged_addrs") or ())
    tail = ""
    if em:
        nf = sum(1 for a in em if a not in fl)
        tail = (f" · lượt này phát {len(em)} cảnh báo 'Hoạt động lại' ở lần kiểm tra đầu"
                + (f" (trong đó {nf} ví không có cờ)" if nf else ""))
    if not rep.get("flagged"):
        return f"    Hoạt động lại (N1): không có ví nào gắn cờ 'Hoạt động lại' trong {days:g} ngày qua" + tail
    s = (f"    Hoạt động lại (N1): {rep['flagged']} ví có cờ trong {days:g} ngày qua · {rep['alerted']} đã có cảnh báo"
         f" · {rep['missing']} chưa")
    if rep["missing"]:
        s += (f" ({rep['no_cursor']} chưa kiểm tra (sẽ xét ở lần đầu) · {rep['cursor_after']} con trỏ đặt sau ngày"
              f" hoạt động lại – từ trước v20.9, không phát lại được · {rep['cursor_before']} con trỏ trước ngày hoạt động"
              f" lại – sẽ phát ở lần kiểm tra tới)")
    return s + tail
