"""v11/v12 – Quét holder token: ví nào đang giữ token, nối với bản đồ ví dev (dev / hop / đường đi), gom cụm theo ví cấp tiền,
và các ví đó đang GOM hay XẢ token trong N giờ qua. Chỉ là dữ liệu – không phải lời khuyên mua/bán.
Mọi lệnh RPC đều chỉ đọc (getProgramAccounts / getTokenAccounts / getTokenLargestAccounts / getTokenSupply / getTransaction ...)."""
from __future__ import annotations

import base64
import csv
import html as _html
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .fileutil import atomic_write_text

from .txutil import (account_keys, counterparts, router_trade, signers, sol_delta, token_delta)

TZ = timezone(timedelta(hours=7))
SYSTEM = "11111111111111111111111111111111"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
BURN = {"1nc1nerator11111111111111111111111111111111", SYSTEM, "11111111111111111111111111111112"}
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

DEFAULT_HOLDERS = {
    "max_holders": 300,          # số holder lớn nhất được xét
    "hours": 72,                 # cửa sổ thời gian tính gom / xả (chia theo ngày)
    "budget_min": 10,            # tổng thời gian tối đa của bước quét
    "max_sigs_per_wallet": 300,  # đọc chữ ký theo trang tới khi phủ hết cửa sổ, tối đa N / tài khoản token
    "flow_top_unlinked": 100,    # ngoài ví liên kết / cụm: tính gom/xả cho N holder lớn nhất
    "funder_check_top": 100,     # tra ví cấp tiền (1 bước) cho N holder lớn nhất chưa liên kết
    "funder_max_pages": 5,       # v20: lật tối đa N trang × 1000 chữ ký để tìm ví cấp tiền ĐẦU TIÊN (chưa tới -> 'chưa chắc')
    "funder_recheck_days": 7,    # v20.1: kết quả 'chưa chắc' trong bộ nhớ quá N ngày thì tra lại (0 = không tra lại)
    "cluster_unsure_funder": False,  # v20.1: ví cấp tiền 'chưa chắc' KHÔNG dùng để gom cụm 'cùng ví cấp tiền'
    "funder2_top": 20,           # tra thêm bước 2 (ví cấp tiền của ví cấp tiền) cho N holder lớn nhất
    "service_min_tx_per_day": 2000,  # (mặc định lấy từ flag_rules.json services.min_tx_per_day – dùng chung 3 lựa chọn)
    "fresh_days": 7,             # ví được cấp tiền lần đầu trong N ngày qua = 'ví mới tạo'
    "wallet_min_change_pct": 10, # ví: thay đổi ròng >= X% số dư -> gom / xả
    "wallet_min_supply_pct": 0.01,  # ... hoặc >= X% tổng cung
    "group_min_supply_pct": 0.05,   # nhóm: thay đổi ròng >= X% tổng cung -> nhóm đang gom / xả
    "keep_scans": 30,  # v15: giữ 30 lần quét gần nhất mỗi token trong cache.db
    "add_to_watch": True,  # v15: ví đáng chú ý -> khối tự động trong watch.txt (lựa chọn 2 theo dõi)
    "watch_days": 7,  # ... tự hết hạn sau N ngày
    "strong_max_hop": 2,         # liên kết mạnh: <= 2 bước tới ví dev; vừa: 3-4; yếu: >= 5
    "medium_max_hop": 4,
}

from .known import WSOL_MINT as WSOL  # noqa: E402
SCHEMA = """CREATE TABLE IF NOT EXISTS holder_funder (addr TEXT PRIMARY KEY, funder TEXT, ts INTEGER, checked INTEGER);
CREATE TABLE IF NOT EXISTS funder_kind (addr TEXT PRIMARY KEY, kind TEXT, note TEXT, checked INTEGER);
CREATE TABLE IF NOT EXISTS holder_scan (mint TEXT, ts INTEGER, supply REAL, n_owners INTEGER, PRIMARY KEY (mint, ts));
CREATE TABLE IF NOT EXISTS holder_snap (mint TEXT, ts INTEGER, owner TEXT, amount REAL, rank INTEGER, PRIMARY KEY (mint, ts, owner));"""


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    pad = len(b) - len(b.lstrip(b"\0"))
    return "1" * pad + out


def short(a: str) -> str:
    return f"{a[:4]}…{a[-4:]}" if a and len(a) > 10 else (a or "")


# ------------------------------------------------------------------ lấy danh sách holder
def token_meta(rpc, mint: str) -> dict:
    meta = {"mint": mint, "symbol": "", "name": "", "decimals": 0, "supply": 0.0, "program": TOKEN_PROGRAM}
    try:
        r = rpc.call("getTokenSupply", [mint]) or {}
        v = r.get("value") or {}
        meta["decimals"] = int(v.get("decimals") or 0)
        meta["supply"] = float(v.get("uiAmountString") or v.get("uiAmount") or 0)
    except Exception as e:  # noqa: BLE001
        meta["error"] = f"getTokenSupply: {type(e).__name__}"
    try:
        acc = (rpc.call("getAccountInfo", [mint, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}).get("value")
        if acc and acc.get("owner"):
            meta["program"] = acc["owner"]
    except Exception:  # noqa: BLE001
        pass
    try:
        a = rpc.call("getAsset", {"id": mint}) or {}
        md = (a.get("content") or {}).get("metadata") or {}
        meta["symbol"], meta["name"] = (md.get("symbol") or "").strip(), (md.get("name") or "").strip()
        meta["creators"] = [c.get("address") for c in a.get("creators") or [] if c.get("address")]
        meta["authorities"] = [c.get("address") for c in a.get("authorities") or [] if c.get("address")]
    except Exception:  # noqa: BLE001 – RPC không phải Helius: không có tên token
        pass
    return meta


def fetch_holders(rpc, mint: str, decimals: int, program: str = TOKEN_PROGRAM, log=print) -> tuple[list[dict], str]:
    """[{token_account, owner, amount}] lớn -> nhỏ (gộp theo owner sau). Thử: getProgramAccounts (đủ, chỉ lấy owner+amount)
    -> Helius DAS getTokenAccounts -> getTokenLargestAccounts (chỉ top 20)."""
    accs: list[dict] = []
    src = ""
    filters = [{"memcmp": {"offset": 0, "bytes": mint}}]
    if program == TOKEN_PROGRAM:
        filters.insert(0, {"dataSize": 165})
    try:
        res = rpc.call("getProgramAccounts", [program, {"encoding": "base64", "dataSlice": {"offset": 32, "length": 40},
                                                         "filters": filters}]) or []
        if isinstance(res, dict):
            res = res.get("value") or []
        for it in res:
            raw = base64.b64decode((it.get("account") or {}).get("data", ["", ""])[0] or "")
            if len(raw) < 40:
                continue
            amt = int.from_bytes(raw[32:40], "little") / (10 ** decimals)
            if amt > 0:
                accs.append({"token_account": it["pubkey"], "owner": b58encode(raw[:32]), "amount": amt})
        src = "getProgramAccounts"
    except Exception as e:  # noqa: BLE001
        log(f"  getProgramAccounts không dùng được ({type(e).__name__}) – thử Helius DAS")
    if not src:
        try:
            page = 1
            while page <= 20:
                r = rpc.call("getTokenAccounts", {"mint": mint, "page": page, "limit": 1000}) or {}
                items = r.get("token_accounts") or []
                for it in items:
                    amt = float(it.get("amount") or 0) / (10 ** decimals)
                    if amt > 0:
                        accs.append({"token_account": it.get("address"), "owner": it.get("owner"), "amount": amt})
                if len(items) < 1000:
                    break
                page += 1
            src = "Helius getTokenAccounts" + (" (cắt ở 20 trang)" if page > 20 else "")
        except Exception as e:  # noqa: BLE001
            log(f"  Helius DAS không dùng được ({type(e).__name__}) – chỉ lấy top 20")
    try:  # top 20 luôn đúng (bổ sung khi nguồn trên bị cắt)
        big = (rpc.call("getTokenLargestAccounts", [mint]) or {}).get("value") or []
        have = {a["token_account"] for a in accs}
        need = [b["address"] for b in big if b["address"] not in have and float(b.get("uiAmount") or 0) > 0]
        if need:
            info = rpc.call("getMultipleAccounts", [need, {"encoding": "jsonParsed"}]) or {}
            for addr, v in zip(need, info.get("value") or []):
                p = (((v or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
                if p.get("owner"):
                    accs.append({"token_account": addr, "owner": p["owner"],
                                 "amount": float((p.get("tokenAmount") or {}).get("uiAmount") or 0)})
            src = src or "getTokenLargestAccounts (top 20)"
    except Exception:  # noqa: BLE001
        pass
    accs.sort(key=lambda a: -a["amount"])
    return accs, src


def group_by_owner(accs: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for a in accs:
        h = by.setdefault(a["owner"], {"owner": a["owner"], "amount": 0.0, "token_accounts": []})
        h["amount"] += a["amount"]
        h["token_accounts"].append(a["token_account"])
    out = sorted(by.values(), key=lambda h: -h["amount"])
    return out


# ------------------------------------------------------------------ loại trừ + liên kết
def classify_exclusions(rpc, holders: list[dict], labels=None) -> None:
    """LP/pool/chương trình (chủ sở hữu không phải ví thường), CEX, đốt -> exclude."""
    owners = [h["owner"] for h in holders]
    infos: list = []
    try:
        for i in range(0, len(owners), 100):
            r = rpc.call("getMultipleAccounts", [owners[i:i + 100], {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}]) or {}
            infos.extend(r.get("value") or [None] * len(owners[i:i + 100]))
    except Exception:  # noqa: BLE001
        infos = [None] * len(owners)
    for h, inf in zip(holders, infos + [None] * (len(owners) - len(infos))):
        h["exclude"] = ""
        lab = labels.get(h["owner"]) if labels is not None else None
        if h["owner"] in BURN:
            h["exclude"] = "đốt (burn)"
        elif lab is not None and lab.type == "cex":
            h["exclude"] = f"sàn CEX ({lab.exchange or lab.label})"
        elif lab is not None and lab.type in ("stop", "service"):
            h["exclude"] = f"dịch vụ ({lab.label})"
        elif inf and inf.get("owner") and inf["owner"] != SYSTEM:
            h["exclude"] = "LP / pool / chương trình (ví không phải ví thường)"
        elif inf is None:
            h["note"] = "ví chưa có SOL / có thể là PDA"
        if lab is not None and lab.label:
            h["label"] = lab.label


def strength(hop, cfg) -> str:
    if hop is None:
        return ""
    if hop <= cfg.get("strong_max_hop", 2):
        return "mạnh"
    if hop <= cfg.get("medium_max_hop", 4):
        return "vừa"
    return "yếu"


def _node_links(addr, net, seed_labels, extra_hops=0, tail=()) -> list[dict]:
    """Mọi ví dev mà `addr` thuộc bản đồ, mỗi dev với ĐƯỜNG ĐI và số bước RIÊNG của bản đồ đó."""
    if addr in seed_labels:
        return [{"dev": addr, "hop": extra_hops, "path": [addr, *tail]}]
    n = (net.get("nodes") or {}).get(addr)
    if not n or n.get("excluded"):
        return []
    out = []
    pbs = n.get("paths_by_seed") or {}
    dbs = n.get("depth_by_seed") or {}
    for d in n.get("seeds") or []:
        p = pbs.get(d)
        if p:
            out.append({"dev": d, "hop": len(p) - 1 + extra_hops, "path": list(p) + list(tail)})
        elif d in dbs:
            out.append({"dev": d, "hop": int(dbs[d]) + extra_hops, "path": [d, "…", addr, *tail]})
        elif not pbs and n.get("path") and n["path"][0] == d:  # bản đồ cũ (chưa có paths_by_seed)
            out.append({"dev": d, "hop": len(n["path"]) - 1 + extra_hops, "path": list(n["path"]) + list(tail)})
    return sorted(out, key=lambda x: x["hop"])


def _set_links(h, links, kind, cfg):
    if not links:
        return
    best = {}
    for l in links:
        if l["dev"] not in best or l["hop"] < best[l["dev"]]["hop"]:
            best[l["dev"]] = l
    ls = sorted(best.values(), key=lambda x: x["hop"])
    for l in ls:
        l["strength"] = strength(l["hop"], cfg)
    h.update(link=kind, links=ls, devs=[l["dev"] for l in ls], hop=ls[0]["hop"], path=ls[0]["path"],
             strength=ls[0]["strength"])


def link_to_maps(holders: list[dict], net: dict, seed_labels: dict, cfg: dict | None = None) -> None:
    cfg = cfg or DEFAULT_HOLDERS
    for h in holders:
        h.setdefault("link", "")
        if h.get("exclude"):
            continue
        ls = _node_links(h["owner"], net, seed_labels)
        if ls:
            _set_links(h, ls, "dev" if h["owner"] in seed_labels else "hop", cfg)


FUNDER_META = """CREATE TABLE IF NOT EXISTS holder_funder_meta (addr TEXT PRIMARY KEY, sure INTEGER, pages INTEGER);"""
FUNDER_UNSURE = "chưa chắc là ví cấp tiền ĐẦU TIÊN (ví có nhiều giao dịch, chưa lật tới giao dịch đầu tiên)"


def first_funder(rpc, addr: str, conn=None, now=None, max_pages: int = 5, recheck_days: float = 7) -> tuple[str | None, int]:
    return first_funder_ex(rpc, addr, conn, now, max_pages, recheck_days)[:2]


def first_funder_ex(rpc, addr: str, conn=None, now=None, max_pages: int = 5,
                    recheck_days: float = 7) -> tuple[str | None, int, bool]:
    """(ví cấp SOL sớm nhất, thời điểm, chắc chắn?). v20: lật trang chữ ký tới giao dịch ĐẦU TIÊN của ví (tối đa
    max_pages × 1000), xếp CŨ -> MỚI rồi xét 5 giao dịch cũ nhất. Chưa tới đầu lịch sử -> 'chưa chắc'. Nhớ trong cache.db."""
    if conn is not None:
        conn.executescript(SCHEMA)
        conn.executescript(FUNDER_META)
        row = conn.execute("SELECT funder, ts, checked FROM holder_funder WHERE addr=?", (addr,)).fetchone()
        if row:
            m = conn.execute("SELECT sure FROM holder_funder_meta WHERE addr=?", (addr,)).fetchone()
            sure_ = bool(m and m[0])  # kết quả cũ (v19) không rõ -> chưa chắc
            stale = (not sure_ and recheck_days and
                     (now or time.time()) - int(row[2] or 0) > float(recheck_days) * 86400)
            if not stale:  # v20.1: 'chưa chắc' quá recheck_days ngày -> tra lại (ví có thể đã được bản đồ tải đủ)
                return (row[0] or None), int(row[1] or 0), sure_
        # v15: ví đã có trong cache bản đồ (bảng transfers) -> lấy lần nhận SOL sớm nhất, không tốn request
        try:
            row = conn.execute("SELECT src, block_time FROM transfers WHERE dst=? AND asset='SOL' AND amount>0 "
                               "AND src<>? ORDER BY block_time ASC LIMIT 1", (addr, addr)).fetchone()
        except Exception:  # noqa: BLE001 – db chưa có bảng transfers
            row = None
        if row and row[0]:
            try:  # chắc chắn chỉ khi bộ nhớ bản đồ đã liệt kê tới giao dịch đầu tiên của ví ...
                sy = conn.execute("SELECT reached_end FROM addr_sync WHERE address=?", (addr,)).fetchone()
                # v20.1: ... VÀ đã tải chi tiết giao dịch thành công cũ nhất (giao dịch nhận SOL đầu tiên nằm trong số đã tải)
                first = conn.execute("SELECT sig FROM addr_sigs WHERE address=? AND err=0 ORDER BY slot ASC LIMIT 1",
                                     (addr,)).fetchone()
                have_first = bool(first and conn.execute("SELECT 1 FROM txs WHERE sig=?", (first[0],)).fetchone())
            except Exception:  # noqa: BLE001
                sy, have_first = None, False
            sure = bool(sy and sy[0]) and have_first
            conn.execute("INSERT OR REPLACE INTO holder_funder VALUES (?,?,?,?)", (addr, row[0], int(row[1] or 0), int(now or time.time())))
            conn.execute("INSERT OR REPLACE INTO holder_funder_meta VALUES (?,?,?)", (addr, 1 if sure else 0, 0))
            conn.commit()
            return row[0], int(row[1] or 0), sure
    funder, fts, sure, pages = None, 0, False, 0
    try:
        sigs: list = []
        before = None
        for pages in range(1, max(1, int(max_pages)) + 1):
            page = rpc.get_signatures(addr, before=before, limit=1000) if before else rpc.get_signatures(addr, limit=1000)
            page = page or []
            sigs += page
            if len(page) < 1000:
                sure = True  # đã tới giao dịch đầu tiên
                break
            before = page[-1]["signature"]
        oldest = sorted((x for x in sigs if not x.get("err")),
                        key=lambda x: (x.get("blockTime") or 0, x.get("slot") or 0))[:5]  # CŨ -> MỚI
        for x in oldest:
            tx = (rpc.get_transactions([x["signature"]]) or [None])[0]
            f = _sol_sender(tx, addr)
            if f:
                funder, fts = f, int(x.get("blockTime") or 0)
                break
    except KeyboardInterrupt:
        raise
    except Exception:  # noqa: BLE001
        return None, 0, False
    if conn is not None:
        conn.execute("INSERT OR REPLACE INTO holder_funder VALUES (?,?,?,?)", (addr, funder or "", fts, int(now or time.time())))
        conn.execute("INSERT OR REPLACE INTO holder_funder_meta VALUES (?,?,?)", (addr, 1 if sure else 0, pages))
        conn.commit()
    return funder, fts, sure


def funder_kind(rpc, f: str, labels=None, conn=None, cfg=None) -> tuple[str, str]:
    """('service', lý do) nếu ví cấp tiền là sàn/dịch vụ/bot phát tiền hàng loạt; ('wallet', '') nếu không. 1 request, nhớ cache."""
    cfg = cfg or DEFAULT_HOLDERS
    lab = labels.get(f) if labels is not None else None
    if lab is not None and lab.type in ("cex", "stop", "service"):
        return "service", f"{'sàn' if lab.type == 'cex' else 'dịch vụ'} {lab.label}"
    if conn is not None:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT kind, note FROM funder_kind WHERE addr=?", (f,)).fetchone()
        if row:
            return row[0], row[1]
    kind, note = "wallet", ""
    try:
        sigs = rpc.get_signatures(f, limit=1000) or []
        ts = [s.get("blockTime") or 0 for s in sigs if s.get("blockTime")]
        if len(sigs) >= 1000 and ts:
            span_h = max((max(ts) - min(ts)) / 3600, 1 / 60)
            per_day = len(sigs) / span_h * 24
            if per_day >= cfg.get("service_min_tx_per_day", 500):
                kind = "service"
                note = ("ví phát tiền hàng loạt (bot / dịch vụ tạo ví): 1000 giao dịch trong "
                        + (f"{span_h * 60:.0f} phút" if span_h < 2 else f"{span_h:.1f} giờ"))
    except Exception:  # noqa: BLE001
        return "wallet", ""
    if conn is not None:
        conn.execute("INSERT OR REPLACE INTO funder_kind VALUES (?,?,?,?)", (f, kind, note, int(time.time())))
        conn.commit()
    return kind, note




def _sol_sender(tx, addr) -> str | None:
    if not tx or not tx.get("meta"):
        return None
    ks, m = account_keys(tx), tx["meta"]
    if addr not in ks:
        return None
    i = ks.index(addr)
    pre, post = m.get("preBalances") or [], m.get("postBalances") or []
    if i >= len(pre) or post[i] - pre[i] <= 0:
        return None
    best, d = None, 0
    for j, k in enumerate(ks):
        if j != i and j < len(pre) and post[j] - pre[j] < d:
            best, d = k, post[j] - pre[j]
    return best


def funder_link(rpc, holders, net, seed_labels, cfg, deadline, conn=None, labels=None, now=None, log=print) -> dict:
    """Holder lớn: tra ví cấp tiền 1 bước (+ bước 2 cho top N). Ví cấp tiền là dịch vụ/bot -> không nối, không gom cụm."""
    now = now or time.time()
    st = {"links": 0, "links2": 0, "service": {}, "checked": 0}
    cand = [h for h in holders if not h.get("exclude") and not h.get("link")][:int(cfg["funder_check_top"])]
    for h in cand:
        if time.time() > deadline:
            log(f"  hết giờ tra ví cấp tiền ({st['checked']}/{len(cand)})")
            break
        try:
            f, fts, sure = first_funder_ex(rpc, h["owner"], conn, now, int(cfg.get("funder_max_pages", 5) or 1),
                                           float(cfg.get("funder_recheck_days", 7) or 0))
        except KeyboardInterrupt:  # v15: Ctrl+C -> giữ phần đã tra, bỏ các bước tốn request còn lại
            st["interrupted"] = True
            log(f"  ⏹ Ctrl+C: dừng tra ví cấp tiền ở {st['checked']}/{len(cand)}")
            break
        st["checked"] += 1
        h["funder"], h["funded_ts"] = f or "", fts
        if f and not sure:
            h["funder_uncertain"] = True
            st["uncertain"] = st.get("uncertain", 0) + 1
        if fts and sure and now - fts <= float(cfg.get("fresh_days", 7)) * 86400:
            h["fresh"] = True
    # ví cấp tiền dùng chung (>= 2 holder) hoặc nằm trong bản đồ -> kiểm tra có phải dịch vụ/bot
    cnt: dict[str, int] = {}
    for h in holders:
        if h.get("funder"):
            cnt[h["funder"]] = cnt.get(h["funder"], 0) + 1
    nodes = net.get("nodes") or {}
    for f, c in sorted(cnt.items(), key=lambda kv: -kv[1]):
        if (c >= 2 or f in nodes or f in seed_labels) and time.time() <= deadline and not st.get("interrupted"):
            kind, note = funder_kind(rpc, f, labels, conn, cfg)
            if kind == "service":
                st["service"][f] = {"note": note, "n": c}
    for h in holders:
        f = h.get("funder")
        if not f or h.get("link"):
            continue
        if f in st["service"]:
            h["funder_excluded"], h["funder_label"] = True, st["service"][f]["note"]
            continue
        ls = _node_links(f, net, seed_labels, extra_hops=1, tail=(h["owner"],))
        if ls:
            _set_links(h, ls, "funder", cfg)
            st["links"] += 1
    # bước 2 (ví cấp tiền của ví cấp tiền) – chỉ top N, có giới hạn thời gian
    cand2 = [h for h in holders if not h.get("exclude") and not h.get("link") and h.get("funder")
             and not h.get("funder_excluded")][:0 if st.get("interrupted") else int(cfg.get("funder2_top", 20))]
    for h in cand2:
        if time.time() > deadline:
            break
        ff, _ = first_funder(rpc, h["funder"], conn, now, int(cfg.get("funder_max_pages", 5) or 1),
                             float(cfg.get("funder_recheck_days", 7) or 0))
        h["funder2"] = ff or ""
        if ff and ff not in st["service"]:
            ls = _node_links(ff, net, seed_labels, extra_hops=2, tail=(h["funder"], h["owner"]))
            if ls:
                _set_links(h, ls, "funder2", cfg)
                st["links2"] += 1
    return st


def funder_clusters(holders: list[dict], include_unsure: bool = False) -> list[dict]:
    """Cụm holder cùng ví cấp tiền (bỏ ví cấp tiền là sàn / dịch vụ / bot phát tiền hàng loạt).
    v20.1: ví cấp tiền 'chưa chắc là đầu tiên' không dùng để gom cụm (holders.cluster_unsure_funder = true để bật lại)."""
    by: dict[str, list] = {}
    for h in holders:
        if (h.get("funder") and not h.get("exclude") and not h.get("funder_excluded")
                and (include_unsure or not h.get("funder_uncertain"))):
            by.setdefault(h["funder"], []).append(h)
    out = []
    for f, hs in by.items():
        if len(hs) >= 2:
            cid = f"Nhóm ví {short(f)}"
            for h in hs:
                h["cluster"] = cid
            out.append({"id": cid, "funder": f, "members": hs})
    return sorted(out, key=lambda c: -sum(h["amount"] for h in c["members"]))


# ------------------------------------------------------------------ gom / xả
def n_days(hours) -> int:
    return max(1, int(-(-float(hours) // 24)))


def wallet_flow(rpc, h: dict, mint: str, since: float, max_sigs: int = 300, now: float | None = None, days: int = 3,
                pool_price: float = 0.0, pools: set | frozenset = frozenset()) -> dict:
    """Biến động token của ví trong cửa sổ, chia theo NGÀY (ngày 1 = cũ nhất). Đọc chữ ký của các TÀI KHOẢN TOKEN theo trang
    tới khi phủ hết cửa sổ (tối đa max_sigs). SOL tính cả WSOL (swap trên AMM trả bằng WSOL)."""
    now = now or time.time()
    f = {"buy": 0.0, "sell": 0.0, "in": 0.0, "out": 0.0, "sol_spent": 0.0, "sol_recv": 0.0, "n_tx": 0, "partial": False,
         "days": [0.0] * days, "days_x": [0.0] * days, "first_ts": 0, "first_known": True, "n_sigs": 0,
         "senders": {}, "receivers": {}, "odd_price": 0, "sol_unclear": 0.0, "buy_priced": 0.0,
         "router_buy": 0.0, "router_sell": 0.0, "sol_est_spent": 0.0, "sol_est_recv": 0.0, "n_router": 0}
    seen = set()
    oldest_all = None
    for ta in h.get("token_accounts") or []:
        got, before, done = [], None, False
        while not done:
            page = rpc.get_signatures(ta, before=before, limit=min(100, max_sigs)) or []
            got += page
            if len(page) < min(100, max_sigs):
                done = True  # đã tới giao dịch đầu tiên của tài khoản token
            elif (page[-1].get("blockTime") or 0) < since:
                done, f["first_known"] = True, False
            elif len(got) >= max_sigs:
                done, f["first_known"], f["partial"] = True, False, True
            else:
                before = page[-1]["signature"]
        f["n_sigs"] += len(got)
        if got:
            o = got[-1].get("blockTime") or 0
            oldest_all = o if oldest_all is None else min(oldest_all, o)
        sigs = [s for s in got if (s.get("blockTime") or 0) >= since and not s.get("err") and s["signature"] not in seen]
        seen |= {s["signature"] for s in sigs}
        bt = {s["signature"]: s.get("blockTime") or 0 for s in sigs}
        for i in range(0, len(sigs), 50):
            chunk = [s["signature"] for s in sigs[i:i + 50]]
            for sg, tx in zip(chunk, rpc.get_transactions(chunk) or []):
                if not tx or not tx.get("meta"):
                    continue
                d = token_delta(tx, mint, h["owner"])
                if not d:
                    continue
                s = sol_delta(tx, h["owner"])
                f["n_tx"] += 1
                k = days - 1 - min(days - 1, max(0, int((now - bt[sg]) // 86400)))
                trade = (d > 0 and s < -0.0005) or (d < 0 and s > 0.0005)
                via = ""
                pool_sol = 0.0
                if not trade:  # token đi thẳng từ/tới pool mà SOL của ví không đổi = mua/bán qua bot/router (bot trả SOL)
                    rd, pool_sol, _pl = router_trade(tx, mint, h["owner"], pools, pool_price)
                    if rd:
                        trade, via = True, "router"
                for sg_ in signers(tx):
                    if sg_ != h["owner"]:
                        f.setdefault("cosigners", {})[sg_] = f.get("cosigners", {}).get(sg_, 0) + 1
                (f["days"] if trade else f["days_x"])[k] += d
                odd = False
                if trade and pool_price:  # kiểm tra giá: SOL/1 triệu token của lệnh so với giá pool lúc quét
                    px = abs(s) / abs(d) * 1e6
                    odd = not (pool_price / 5 <= px <= pool_price * 5)
                    f["odd_price"] += odd
                if via:
                    f["n_router"] += 1
                    est = pool_sol or (abs(d) * pool_price / 1e6 if pool_price else 0.0)  # SOL pool nhận/trả, hoặc theo giá pool
                    if d > 0:
                        f["buy"] += d
                        f["router_buy"] += d
                        f["sol_est_spent"] += est
                    else:
                        f["sell"] += -d
                        f["router_sell"] += -d
                        f["sol_est_recv"] += est
                elif d > 0 and s < -0.0005:
                    f["buy"] += d
                    if odd:
                        f["sol_unclear"] += -s
                    else:
                        f["sol_spent"] += -s
                        f["buy_priced"] += d
                elif d < 0 and s > 0.0005:
                    f["sell"] += -d
                    if odd:
                        f["sol_unclear"] += s
                    else:
                        f["sol_recv"] += s
                elif d > 0:
                    f["in"] += d
                    for o_, v_ in counterparts(tx, mint, h["owner"], -1).items():
                        f["senders"][o_] = f["senders"].get(o_, 0) + v_
                else:
                    f["out"] += -d
                    for o_, v_ in counterparts(tx, mint, h["owner"], 1).items():
                        f["receivers"][o_] = f["receivers"].get(o_, 0) + v_
    f["first_ts"] = oldest_all or 0
    f["net"] = f["buy"] + f["in"] - f["sell"] - f["out"]
    f["trade_net"] = f["buy"] - f["sell"]   # mua thật - bán thật (swap)
    f["xfer_net"] = f["in"] - f["out"]      # nhận chuyển - chuyển đi (dồn ví)
    f["avg_entry"] = (f["sol_spent"] / f["buy_priced"] * 1e6) if f["buy_priced"] > 0 else 0.0  # SOL / 1 triệu token
    return f








def pool_price(rpc, holders) -> tuple[float, str]:
    """Giá pool (SOL / 1 triệu token) = WSOL trong ví pool lớn nhất / token pool đang giữ. 1 request."""
    pools = [h for h in holders if (h.get("exclude") or "").startswith("LP")]
    if not pools:
        return 0.0, ""
    p = max(pools, key=lambda h: h["amount"])
    try:
        v = (rpc.call("getTokenAccountsByOwner", [p["owner"], {"mint": WSOL}, {"encoding": "jsonParsed"}]) or {}).get("value") or []
        w = sum(float(((((a.get("account") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}).get("tokenAmount", {}).get("uiAmount") or 0) for a in v)
    except Exception:  # noqa: BLE001
        return 0.0, ""
    return (w / p["amount"] * 1e6 if p["amount"] and w else 0.0), p["owner"]








def wallet_verdict(h: dict, supply: float, cfg: dict) -> str:
    f = h.get("flow")
    if not f:
        return ""
    start = max(h["amount"] - f["net"], 0.0)
    base = max(start, h["amount"], 1e-12)
    h["change_pct"] = f["net"] / base * 100

    def big(x):
        return x != 0 and ((abs(x) / base * 100 >= cfg["wallet_min_change_pct"])
                           or bool(supply and abs(x) / supply * 100 >= cfg["wallet_min_supply_pct"]))
    tn, xn = f.get("trade_net", f["net"]), f.get("xfer_net", 0.0)
    if big(tn):
        return "gom" if tn > 0 else "xả"   # dựa trên MUA / BÁN thật
    if big(xn):
        return "nhận chuyển" if xn > 0 else "chuyển đi"   # dồn ví, không phải mua/bán
    return "giữ"


def day_trend(days: list[float], min_abs: float = 0.0) -> str:
    """'gom dần' khi tăng ròng >= 2 ngày (và nhiều hơn số ngày giảm); 'xả dần' ngược lại."""
    if len(days) < 2:
        return ""
    pos = sum(1 for d in days if d > min_abs)
    neg = sum(1 for d in days if d < -min_abs)
    if pos >= 2 and pos > neg:
        return "gom dần"
    if neg >= 2 and neg > pos:
        return "xả dần"
    return ""


def reconcile_trend(trend: str, net: float) -> str:
    """v20.9.2: 'gom dần' / 'xả dần' (đếm số ngày) bị bỏ khi NGƯỢC dấu với mua/bán ròng cả kỳ
    (kể cả vùng chết dưới ngưỡng gom/xả) – tránh '🟢 gom dần' trong khi ròng đang bán, và ngược lại."""
    if (trend == "gom dần" and net < 0) or (trend == "xả dần" and net > 0):
        return ""
    return trend


def group_summary(members: list[dict], supply: float, cfg: dict, days: int = 3) -> dict:
    held = sum(h["amount"] for h in members)
    fl = [h.get("flow") or {} for h in members]
    net = sum(f.get("trade_net", f.get("net", 0)) for f in fl)   # kết luận gom/xả chỉ dựa trên MUA/BÁN thật
    xnet = sum(f.get("xfer_net", 0) for f in fl)                  # nhận chuyển / chuyển đi (dồn ví) – báo riêng
    pct = held / supply * 100 if supply else 0
    npct = net / supply * 100 if supply else 0
    cnt = {k: sum(1 for h in members if h.get("verdict") == k) for k in ("gom", "xả", "giữ", "nhận chuyển", "chuyển đi")}
    dsum, dx = [0.0] * days, [0.0] * days
    for f in fl:
        for i, v in enumerate((f.get("days") or [])[:days]):
            dsum[i] += v
        for i, v in enumerate((f.get("days_x") or [])[:days]):
            dx[i] += v
    dpct = [v / supply * 100 if supply else 0 for v in dsum]
    thr = cfg["group_min_supply_pct"]
    if npct >= thr:
        v = "nhóm đang gom"
    elif npct <= -thr:
        v = "nhóm đang xả"
    else:
        v = "đứng yên"
    tr = day_trend(dpct, thr / max(days, 1) / 4)
    tr = reconcile_trend(tr, npct)   # v20.9.2: xu hướng theo ngày không được NGƯỢC dấu với mua/bán ròng cả kỳ
    return {"n": len(members), "held": held, "pct": pct, "net": net, "net_pct": npct, "verdict": v, **cnt,
            "xfer": xnet, "xfer_pct": xnet / supply * 100 if supply else 0, "days_x": dx,
            "measured": sum(1 for h in members if h.get("flow")), "days": dsum, "days_pct": dpct, "trend": tr,
            "gom_dan": sum(1 for h in members if h.get("trend") == "gom dần"),
            "xa_dan": sum(1 for h in members if h.get("trend") == "xả dần"),
            "owners": [h["owner"] for h in members]}


# ------------------------------------------------------------------ lưu & so sánh các lần quét
def _ensure_top_cols(conn) -> None:
    """v19: thêm cột lưu cố định top 100 + % nguồn cung của từng lần quét (bảng cũ vẫn dùng được)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(holder_scan)")}
    if "top_pct" not in cols:
        conn.execute("ALTER TABLE holder_scan ADD COLUMN top_pct REAL")
    if "top_owners" not in cols:
        conn.execute("ALTER TABLE holder_scan ADD COLUMN top_owners TEXT")


def save_snapshot(conn, mint, ts, supply, n_owners, holders, keep: int = 30, top: tuple | None = None) -> None:
    if conn is None:
        return
    conn.executescript(SCHEMA)
    _ensure_top_cols(conn)
    top_pct, top_owners = (top or (None, None))
    conn.execute("INSERT OR REPLACE INTO holder_scan (mint, ts, supply, n_owners, top_pct, top_owners) VALUES (?,?,?,?,?,?)",
                 (mint, int(ts), supply, n_owners, top_pct, json.dumps(list(top_owners)) if top_owners is not None else None))
    conn.executemany("INSERT OR REPLACE INTO holder_snap VALUES (?,?,?,?,?)",
                     [(mint, int(ts), h["owner"], h["amount"], h["rank"]) for h in holders])
    # v15: chỉ giữ N lần quét gần nhất mỗi token (cache.db không phình mãi)
    if keep and keep > 0:
        old = [r[0] for r in conn.execute("SELECT ts FROM holder_scan WHERE mint=? ORDER BY ts DESC LIMIT -1 OFFSET ?", (mint, int(keep)))]
        for t in old:
            conn.execute("DELETE FROM holder_snap WHERE mint=? AND ts=?", (mint, t))
            conn.execute("DELETE FROM holder_scan WHERE mint=? AND ts=?", (mint, t))
    conn.commit()


def load_history(conn, mint, before_ts) -> list[dict]:
    """Các lần quét TRƯỚC của token này: [{ts, supply, bal: {owner: amount}}] cũ -> mới."""
    if conn is None:
        return []
    conn.executescript(SCHEMA)
    _ensure_top_cols(conn)
    out = []
    for ts, sup, tp, to in conn.execute("SELECT ts, supply, top_pct, top_owners FROM holder_scan WHERE mint=? AND ts<? ORDER BY ts",
                                        (mint, int(before_ts))).fetchall():
        bal = dict(conn.execute("SELECT owner, amount FROM holder_snap WHERE mint=? AND ts=?", (mint, ts)).fetchall())
        try:
            towners = json.loads(to) if to else None
        except ValueError:
            towners = None
        out.append({"ts": ts, "supply": sup, "bal": bal, "top_pct": tp, "top_owners": towners})
    return out


def compare_history(res: dict, hist: list[dict]) -> None:
    holders, sup = res["holders"], res["supply"] or 1
    res["history"] = [{"ts": x["ts"], "supply": x["supply"]} for x in hist]
    if not hist:
        res["new_since_last"] = None
        return
    last, first = hist[-1], hist[0]
    top_n = len([h for h in holders if not h.get("extra")])
    for h in holders:
        if h["owner"] in last["bal"]:
            h["chg_last"] = h["amount"] - last["bal"][h["owner"]]
        elif not h.get("extra"):
            h["new_in_top"] = True
        if h["owner"] in first["bal"]:
            h["chg_first"] = h["amount"] - first["bal"][h["owner"]]
    res["new_since_last"] = sum(1 for h in holders if h.get("new_in_top"))
    res["top_n"] = top_n

    def series(owners):
        return [sum(x["bal"].get(o, 0) for o in owners) / (x["supply"] or sup) * 100 for x in hist]
    gap_days = max(0.0, (res.get("now", last["ts"]) - last["ts"]) / 86400)   # v20.9.2: tuổi lần quét gần nhất trước đó
    res["last_scan_gap_days"] = gap_days
    for g in list(res["dev"].values()) + [c["summary"] for c in res["clusters"]]:
        g["series"] = series(g["owners"]) + [g["pct"]]
        g["series_gap_days"] = gap_days
    # v19: top 100 dùng số % ĐÃ LƯU CỐ ĐỊNH ở từng lần quét (không tính lại bằng top 100 hôm nay);
    # lần quét cũ chưa lưu (trước v19) -> tính gần đúng bằng danh sách top đã lưu của chính lần đó
    def top_at(x):
        if x.get("top_pct") is not None:
            return x["top_pct"]
        exc = {h["owner"] for h in holders if h.get("exclude")}
        bal = sorted((v for o, v in x["bal"].items() if o not in exc), reverse=True)[:100]
        return sum(bal) / (x["supply"] or sup) * 100
    res["top"]["series"] = [top_at(x) for x in hist] + [res["top"]["pct"]]
    res["top"]["series_gap_days"] = gap_days


# ------------------------------------------------------------------ chạy
def scan(rpc, mint: str, net: dict, seed_labels: dict, labels=None, conn=None, rules: dict | None = None,
         hours: float | None = None, now: float | None = None, log=print) -> dict:
    cfg = dict(DEFAULT_HOLDERS, **((rules or {}).get("holders") or {}))
    if "service_min_tx_per_day" not in ((rules or {}).get("holders") or {}):
        cfg["service_min_tx_per_day"] = float(((rules or {}).get("services") or {}).get("min_tx_per_day", 2000))
    if hours:
        cfg["hours"] = hours
    days = n_days(cfg["hours"])
    now = now or time.time()
    t0 = time.time()
    deadline = t0 + float(cfg["budget_min"]) * 60
    meta = token_meta(rpc, mint)
    log(f"Token {meta['symbol'] or short(mint)} · tổng cung {meta['supply']:,.0f} · decimals {meta['decimals']}")
    accs, src = fetch_holders(rpc, mint, meta["decimals"], meta["program"], log=log)
    every = group_by_owner(accs)
    n_total_owners = len(every)
    supply = meta["supply"] or sum(a["amount"] for a in accs)
    for i, h in enumerate(every, 1):
        h["rank"], h["pct"] = i, (h["amount"] / supply * 100 if supply else 0)
    cap = int(cfg["max_holders"])
    holders = every[:cap]
    # ví dev / ví trong bản đồ / người tạo token đang giữ token nhưng NGOÀI top -> vẫn đưa vào (không tốn request)
    nodes = net.get("nodes") or {}
    special = set(seed_labels) | set(meta.get("creators") or [])
    extra = [h for h in every[cap:] if h["owner"] in special or (h["owner"] in nodes and not nodes[h["owner"]].get("excluded"))]
    for h in extra:
        h["extra"] = True
    holders = holders + extra
    for h in holders:
        if h["owner"] in (meta.get("creators") or []):
            h["creator"] = True
    log(f"  {n_total_owners} ví đang giữ (nguồn: {src or 'không lấy được'}) · xét {cap} ví lớn nhất"
        + (f" + {len(extra)} ví dev/bản đồ ngoài top" if extra else ""))
    classify_exclusions(rpc, holders, labels)
    link_to_maps(holders, net, seed_labels, cfg)
    pprice, ppool = pool_price(rpc, holders)
    pools = frozenset(h["owner"] for h in holders if (h.get("exclude") or "").startswith("LP"))
    meta["pool_price"], meta["pool"] = pprice, ppool
    fdl = t0 + (deadline - t0) * 0.3
    interrupted = False
    try:
        fst = funder_link(rpc, holders, net, seed_labels, cfg, fdl, conn, labels, now, log=log)
    except KeyboardInterrupt:  # v15: Ctrl+C -> vẫn ghi kết quả đã có, đánh dấu chưa đủ
        interrupted = True
        log("  ⏹ Ctrl+C: dừng tìm ví cấp tiền, ghi phần đã có")
        fst = {"links": 0, "links2": 0, "service": {}, "checked": 0}
    interrupted = interrupted or bool(fst.get("interrupted"))
    clusters = funder_clusters(holders, bool(cfg.get("cluster_unsure_funder", False)))
    since = now - float(cfg["hours"]) * 3600
    order = [h for h in holders if not h.get("exclude") and (h.get("link") or h.get("cluster") or h.get("creator"))]
    oset = {h["owner"] for h in order}
    order += [h for h in holders if not h.get("exclude") and h["owner"] not in oset and not h.get("extra")][:int(cfg["flow_top_unlinked"])]
    done = 0
    for h in ([] if interrupted else order):
        if time.time() > deadline:
            log(f"  hết giờ ({cfg['budget_min']} phút): đã tính gom/xả {done}/{len(order)} ví")
            break
        try:
            h["flow"] = wallet_flow(rpc, h, mint, since, int(cfg["max_sigs_per_wallet"]), now, days, pprice, pools)
        except KeyboardInterrupt:
            interrupted = True
            log(f"  ⏹ Ctrl+C: dừng ở {done}/{len(order)} ví, ghi phần đã có (chưa đủ)")
            break
        except Exception as e:  # noqa: BLE001
            h["flow_error"] = type(e).__name__
            continue
        h["verdict"] = wallet_verdict(h, supply, cfg)
        h["trend"] = day_trend(h["flow"]["days"], supply * cfg["wallet_min_supply_pct"] / 100 / 4 if supply else 0)
        h["trend"] = reconcile_trend(h["trend"], h["flow"].get("trade_net", h["flow"]["net"]))  # v20.9.2
        done += 1
    # ví gửi token lớn nhất cho ví 'nhận chuyển' – có liên kết không?
    hmap = {h["owner"]: h for h in holders}
    for h in holders:
        snd = (h.get("flow") or {}).get("senders") or {}
        if snd:
            o, v = max(snd.items(), key=lambda kv: kv[1])
            srch = hmap.get(o) or {}
            tag = ("ví dev" if o in seed_labels else "trong bản đồ ví dev" if o in nodes and not nodes[o].get("excluded")
                   else srch.get("exclude") or (f"holder #{srch['rank']}" if srch else "ví ngoài top"))
            h["top_sender"] = {"owner": o, "amount": v, "tag": tag}
    # ví CÙNG KÝ giao dịch với holder khác (thường là cùng 1 chủ / cùng bot) – bỏ ví trả phí của router/bot
    for h in holders:
        cs = (h.get("flow") or {}).get("cosigners") or {}
        mates = [hmap[o] for o in cs if o in hmap and o != h["owner"]]
        if mates:
            h["cosign_holders"] = [f"#{m['rank']} {short(m['owner'])}" for m in mates]
    # theo dev: tách liên kết mạnh/vừa (tính kết luận) và yếu (chỉ tham khảo)
    by_dev, by_dev_weak, by_hop = {}, {}, {}
    for h in holders:
        for l in h.get("links") or []:
            (by_dev_weak if l["strength"] == "yếu" else by_dev).setdefault(l["dev"], []).append(h)
            by_hop.setdefault((l["dev"], l["hop"]), []).append(h)
    res = {
        "meta": meta, "cfg": cfg, "source": src, "n_owners": n_total_owners, "holders": holders, "supply": supply,
        "since": since, "now": now, "days": days, "elapsed_s": 0, "flows_done": done, "flows_planned": len(order),
        "funder_links": fst["links"], "funder_links2": fst["links2"], "services": fst["service"],
        "funders_checked": fst["checked"],
        "dev": {d: group_summary(m, supply, cfg, days) for d, m in by_dev.items()},
        "dev_weak": {d: group_summary(m, supply, cfg, days) for d, m in by_dev_weak.items()},
        "hop": {k: group_summary(m, supply, cfg, days) for k, m in sorted(by_hop.items(), key=lambda kv: (kv[0][0], kv[0][1]))},
        "clusters": [dict(c, summary=group_summary(c["members"], supply, cfg, days)) for c in clusters],
        "top": group_summary([h for h in holders if not h.get("exclude") and not h.get("extra")][:100], supply, cfg, days),
        "seed_labels": seed_labels,
    }
    # ví mới vào (theo ngày nhận token lần đầu) & ví mới tạo (nghi chia ví gom)
    newd = [0] * days
    for h in holders:
        ft = (h.get("flow") or {}).get("first_ts") or 0
        if (h.get("flow") or {}).get("first_known") and ft >= since:
            newd[days - 1 - min(days - 1, max(0, int((now - ft) // 86400)))] += 1
            h["new_holder"] = True
    res["new_by_day"] = newd
    res["fresh_new"] = [h for h in holders if h.get("fresh") and h.get("new_holder") and not h.get("exclude")]
    hist = load_history(conn, mint, now)
    compare_history(res, hist)
    save_snapshot(conn, mint, now, supply, n_total_owners, holders, int(cfg.get("keep_scans", 30)),
                  top=(res["top"]["pct"], res["top"]["owners"]))
    res["elapsed_s"] = time.time() - t0
    res["interrupted"] = interrupted
    return res


# ------------------------------------------------------------------ lời giải thích dễ hiểu
LINK_TXT = {"dev": "ví dev", "hop": "trong bản đồ ví dev", "funder": "nối qua ví cấp tiền", "funder2": "nối qua ví cấp tiền (2 bước)", "": ""}
EMO = {"gom": "🟢", "xả": "🔴", "giữ": "⚪", "": "⚪", "nhận chuyển": "🔵", "chuyển đi": "🟠"}


def _devname(d, seed_labels):
    return (seed_labels.get(d) or {}).get("label") or short(d)


def _fmt_pct(x, signed=False):
    """% dễ đọc: 0 -> '0%', rất nhỏ -> '<0,01%', còn lại 2 chữ số (dấu phẩy thập phân)."""
    sg = ("+" if x > 0 else "-" if x < 0 else "") if signed else ("-" if x < 0 else "")
    a = abs(x)
    if a == 0:
        return "0%"
    if a < 0.01:
        return f"{sg}<0,01%"
    return sg + f"{a:.2f}".replace(".", ",") + "%"


def tiny(s: dict) -> bool:
    """Nhóm không nắm token đáng kể và không biến động (gộp thành 1 dòng)."""
    return s["pct"] < 0.01 and abs(s["net_pct"]) < 0.005 and abs(s.get("xfer_pct", 0)) < 0.005


def _when(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d/%m/%Y") if ts else ""


def group_emoji(s) -> str:
    if s["verdict"] == "nhóm đang gom" or s.get("trend") == "gom dần":
        return "🟢"
    if s["verdict"] == "nhóm đang xả" or s.get("trend") == "xả dần":
        return "🔴"
    return "⚪"


def group_sentence(name: str, s: dict, days: int, tag: str = "", gap_note: bool = False) -> str:
    """1 câu dễ hiểu cho 1 nhóm ví."""
    up = sum(1 for v in s.get("days_pct") or [] if v > 0)
    down = sum(1 for v in s.get("days_pct") or [] if v < 0)
    if s.get("trend") == "gom dần":
        how = f"đang gom dần: {up}/{days} ngày qua đều mua vào nhiều hơn bán ra"
    elif s.get("trend") == "xả dần":
        how = f"đang xả dần: {down}/{days} ngày qua đều bán ra nhiều hơn mua vào"
    elif s["verdict"] == "nhóm đang gom":
        how = f"đang gom (mua ròng {_fmt_pct(s['net_pct'])} nguồn cung trong {days} ngày)"
    elif s["verdict"] == "nhóm đang xả":
        how = f"đang xả (bán ròng {_fmt_pct(-s['net_pct'])} nguồn cung trong {days} ngày)"
    else:
        how = "gần như đứng yên (không mua thêm, không bán đáng kể)"
    if tiny(s):
        return f"⚪ {name} ({s['n']} ví{', ' + tag if tag else ''}): không nắm token đáng kể ({_fmt_pct(s['pct'])} nguồn cung), không mua/bán."
    if abs(s.get("xfer_pct", 0)) >= 0.005:
        how += (f"; ngoài ra {'nhận chuyển' if s['xfer'] > 0 else 'chuyển đi'} {_fmt_pct(abs(s['xfer_pct']))} nguồn cung giữa các ví (dồn ví, không phải mua/bán)")
    ser = s.get("series") or []
    gap = s.get("series_gap_days") or 0
    gap_txt = f" (lần quét trước cách {gap:.0f} ngày – các % qua các lần quét là so sánh dài hạn, khác xu hướng {days} ngày)" if (gap_note and gap >= 7) else ""
    n_scan = f"5 lần gần nhất trong tổng {len(ser)} lần quét" if len(ser) > 5 else f"qua {len(ser)} lần quét"   # chỉ in ser[-5:]
    hist = f"; {n_scan}{gap_txt}: {' → '.join(_fmt_pct(x) for x in ser[-5:])}" if len(ser) > 1 else ""
    return f"{group_emoji(s)} {name} ({s['n']} ví{', ' + tag if tag else ''}) {how}, đang giữ {_fmt_pct(s['pct'])} nguồn cung{hist}."


def wallet_sentence(h: dict, res: dict) -> str:
    f, days = h.get("flow"), res["days"]
    who = f"Ví hạng #{h['rank']} giữ {_fmt_pct(h['pct'])} nguồn cung"
    if h.get("exclude"):
        return f"{who} – không tính vì là {h['exclude']}."
    rel = ""
    if h.get("link"):
        rel = f", {LINK_TXT[h['link']]} của {_devname(h['devs'][0], res['seed_labels'])} (cách {h['hop']} bước – liên kết {h['strength']})"
    elif h.get("cluster"):
        rel = f", cùng ví cấp tiền với các ví khác trong {h['cluster']}"
    if not f:
        act = "chưa đo mua/bán"
    else:
        d = " / ".join(f"{v:+,.0f}" for v in f["days"])
        v = h.get("verdict", "")
        act = {"gom": "đã MUA thật", "xả": "đã BÁN thật", "giữ": "giữ gần như nguyên",
               "nhận chuyển": "mua/bán ròng không đáng kể, có NHẬN CHUYỂN token từ ví khác (dồn ví)",
               "chuyển đi": "mua/bán ròng không đáng kể, có CHUYỂN token sang ví khác (dồn ví)"}.get(v, "")
        if f.get("buy") or f.get("sell"):
            act += f" (mua {f['buy']:,.0f} / bán {f['sell']:,.0f} token trong {days} ngày; theo ngày: {d}"
            sol_spent_s, sol_recv_s = f"{f.get('sol_spent', 0):,.2f}", f"{f.get('sol_recv', 0):,.2f}"
            if (f.get("sol_spent") or f.get("sol_recv")) and not (sol_spent_s == "0.00" and sol_recv_s == "0.00"):
                act += f"; chi {sol_spent_s} SOL / thu {sol_recv_s} SOL"
            if f.get("n_router"):
                act += (f"; {f['n_router']} lệnh mua/bán qua bot/router (token đi thẳng từ/tới pool, ví không trả SOL"
                        + (f", ước tính ≈ {f['sol_est_spent'] + f['sol_est_recv']:,.1f} SOL theo giá pool" if f.get("sol_est_spent") or f.get("sol_est_recv") else "") + ")")
            act += ")"
        if f.get("in") or f.get("out"):
            act += f"; nhận chuyển {f['in']:,.0f} / chuyển đi {f['out']:,.0f} token"
        if h.get("cosign_holders"):
            act += f"; cùng ký giao dịch với holder {', '.join(h['cosign_holders'])} (có thể cùng chủ)"
        ts_ = h.get("top_sender")
        if ts_ and f.get("in"):
            act += f" – nhận nhiều nhất từ {short(ts_['owner'])} ({ts_['tag']})"
        if h.get("trend"):
            act += f" – {h['trend']}"
    first = f"; nhận token lần đầu {_when(f['first_ts'])}" if f and f.get("first_known") and f.get("first_ts") else ""
    fresh = "; ví mới được cấp tiền gần đây" if h.get("fresh") else ""
    return f"{who}{rel}: {act}{first}{fresh}."


def conclusions(res: dict) -> list[str]:
    L, days, sl = [], res["days"], res["seed_labels"]
    if res.get("interrupted"):
        L.append("⚠️ CHƯA ĐỦ: đã dừng bằng Ctrl+C – kết quả chỉ gồm phần đã tra xong, chạy lại để có đủ.")
    for d, s in sorted(res["dev"].items(), key=lambda kv: -kv[1]["pct"]):
        L.append(group_sentence(f"Nhóm ví của {_devname(d, sl)}", s, days, "liên kết mạnh/vừa"))
    for c in res["clusters"][:3]:
        L.append(group_sentence(c["id"], c["summary"], days, "cùng ví cấp tiền"))
    if not res["dev"]:
        weak = ", ".join(_devname(d, sl) for d in res.get("dev_weak") or {})
        L.append("⚪ Không có ví nào liên kết mạnh/vừa với ví dev đang theo dõi"
                 + (f" (chỉ có liên kết yếu, nhiều bước: {weak} – chỉ tham khảo)." if weak else "."))
    L.append(group_sentence(f"Top {res['top']['n']} holder lớn nhất", res["top"], days, gap_note=True))   # v20.9.2: ghi chú tuổi lần quét trước 1 lần
    _svc = sorted(((f, x) for f, x in res.get("services", {}).items() if x.get("n", 0) >= 2), key=lambda kv: (-kv[1]["n"], kv[0]))
    for f, x in _svc[:2]:   # v20.9.2: bỏ ví chỉ cấp tiền cho 1 holder (không phải nhóm)
        L.append(f"⚠️ Ví {short(f)} cấp tiền cho {x['n']} holder nhưng là {x['note']} – KHÔNG coi là một nhóm.")
    if res.get("fresh_new"):
        L.append(f"🟡 {len(res['fresh_new'])} ví mới tạo vừa nhận token trong {days} ngày (có thể là chia nhỏ ví để gom), "
                 f"giữ tổng {_fmt_pct(sum(h['pct'] for h in res['fresh_new']))} nguồn cung.")
    return L[:6]


# ------------------------------------------------------------------ xuất
def _cols(days):
    return (["hang", "vi", "nhan", "so_du", "pct_tong_cung", "loai_tru", "lien_ket", "do_manh", "vi_dev", "hop", "duong_di",
             "vi_cap_tien", "ghi_chu_vi_cap_tien", "vi_moi_tao", "cum", "mua", "ban", "chuyen_vao", "chuyen_ra", "thay_doi_rong",
             "thay_doi_pct_so_du", "mua_ban_rong", "chuyen_rong"]
            + [f"mua_ban_ngay_{i + 1}" for i in range(days)] + [f"chuyen_ngay_{i + 1}" for i in range(days)]
            + ["xu_huong", "sol_chi", "sol_thu", "sol_khong_ro", "gia_mua_tb_sol_moi_trieu", "gia_bat_thuong",
               "nguoi_gui_lon_nhat", "nguoi_gui_la", "cung_ky_voi_holder", "mua_qua_router", "ban_qua_router", "sol_uoc_tinh_chi", "sol_uoc_tinh_thu", "so_gd", "nhan_lan_dau", "thay_doi_tu_lan_truoc",
               "trang_thai", "giai_thich", "ghi_chu", "solscan", "gmgn"])


def watch_picks(res: dict) -> dict[str, str]:
    """v15: ví đáng theo dõi tiếp (lựa chọn 2): nối ví dev mạnh/vừa VÀ đang gom, thành viên cụm cùng ví cấp tiền đang gom,
    ví cùng ký giao dịch với holder khác. -> {ví: ghi chú ngắn}."""
    sym = res["meta"].get("symbol") or res["meta"]["mint"][:4]
    out: dict[str, str] = {}
    gom_clusters = {c["id"] for c in res.get("clusters") or [] if (c.get("summary") or {}).get("verdict") == "gom"}
    for h in res["holders"]:
        if h.get("exclude"):
            continue
        accum = h.get("verdict") == "gom" or h.get("trend") == "gom dần"
        why = ""
        if h.get("link") and h.get("strength") in ("mạnh", "vừa") and accum:
            why = f"nối ví dev ({h['strength']}) đang gom"
        elif h.get("cluster") in gom_clusters:
            why = f"{h['cluster']} đang gom"
        elif h.get("cosign_holders"):
            why = "cùng ký với holder khác"
        if why:
            out[h["owner"]] = f"holder {sym} #{h['rank']} {why}"
    return out


WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_tag(symbol: str | None, mint: str) -> str:
    """Tên thư mục từ ký hiệu token; tránh tên cấm của Windows (CON, NUL, COM1…) -> thêm 4 ký tự đầu mint."""
    tag = "".join(c for c in (symbol or "") if c.isascii() and c.isalnum())[:20] or mint[:4]
    if tag.upper() in WIN_RESERVED:
        tag = f"{tag}_{mint[:4]}"
    return tag


def write_outputs(res: dict, out_root: Path) -> dict:
    meta, days = res["meta"], res["days"]
    tag = safe_tag(meta["symbol"], meta["mint"])
    root = out_root / "holders"
    d = root / tag
    d.mkdir(parents=True, exist_ok=True)
    ts = datetime.fromtimestamp(res["now"], TZ).strftime("%Y%m%d_%H%M%S")
    sl = res["seed_labels"]
    p_csv = d / f"{ts}.csv"
    with p_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(_cols(days))
        for h in res["holders"]:
            f = h.get("flow") or {}
            r4 = (lambda x: round(x, 4)) if f else (lambda x: "")
            links = h.get("links") or []
            first = (_when(f["first_ts"]) if f.get("first_known") else (f"trước {_when(f['first_ts'])}" if f.get("first_ts") else "")) if f else ""
            notes = [h.get("note", ""), "ngoài top – ví dev/bản đồ/người tạo" if h.get("extra") else "",
                     "người tạo token" if h.get("creator") else "",
                     f"chỉ đọc {res['cfg']['max_sigs_per_wallet']} giao dịch gần nhất" if f.get("partial") else "",
                     "mới vào top so với lần quét trước" if h.get("new_in_top") else "", h.get("flow_error", "")]
            w.writerow([h["rank"], h["owner"], h.get("label", ""), round(h["amount"], 4), round(h["pct"], 4), h.get("exclude", ""),
                        LINK_TXT.get(h.get("link", ""), ""), h.get("strength", ""),
                        "; ".join(f"{_devname(l['dev'], sl)} ({l['hop']} bước, {l['strength']})" for l in links),
                        h.get("hop", "") if h.get("link") else "", " > ".join(short(x) for x in h.get("path") or []),
                        h.get("funder", ""), " · ".join(x for x in (h.get("funder_label", ""),
                                                                     FUNDER_UNSURE if h.get("funder_uncertain") else "") if x),
                        "có" if h.get("fresh") else "", h.get("cluster", ""),
                        r4(f.get("buy", 0)), r4(f.get("sell", 0)), r4(f.get("in", 0)), r4(f.get("out", 0)), r4(f.get("net", 0)),
                        round(h["change_pct"], 2) if f and "change_pct" in h else ""]
                       + [r4(f.get("trade_net", 0)), r4(f.get("xfer_net", 0))]
                       + [round(v, 4) if f else "" for v in (f.get("days") or [0.0] * days)]
                       + [round(v, 4) if f else "" for v in (f.get("days_x") or [0.0] * days)]
                       + [h.get("trend", ""), r4(f.get("sol_spent", 0)), r4(f.get("sol_recv", 0)), r4(f.get("sol_unclear", 0)),
                          round(f["avg_entry"], 6) if f.get("avg_entry") else "", f.get("odd_price") or "",
                          (h.get("top_sender") or {}).get("owner", ""), (h.get("top_sender") or {}).get("tag", ""),
                          "; ".join(h.get("cosign_holders") or []), r4(f.get("router_buy", 0)), r4(f.get("router_sell", 0)), r4(f.get("sol_est_spent", 0)), r4(f.get("sol_est_recv", 0)),
                          f.get("n_tx", ""), first,
                          round(h["chg_last"], 4) if "chg_last" in h else ("mới" if h.get("new_in_top") else ""),
                          h.get("verdict", ""), wallet_sentence(h, res), "; ".join(x for x in notes if x),
                          f"https://solscan.io/account/{h['owner']}", f"https://gmgn.ai/sol/address/{h['owner']}"])
    p_txt = d / f"{ts}_tom_tat.txt"
    atomic_write_text(p_txt, summary_text(res), newline=None)  # v20.1: ghi an toàn
    # thư viện vẽ bản đồ: 1 file dùng chung cho mọi lần quét (HTML nhẹ ~50 KB thay vì 700 KB)
    from .config import VENDOR_DIR
    lib = root / "vis-network.min.js"
    src = VENDOR_DIR / "vis-network.min.js"
    for dst in (lib, d / "vis-network.min.js"):  # v15: thêm 1 bản cạnh HTML -> mở được dù chỉ copy riêng thư mục token
        if src.exists() and (not dst.exists() or dst.stat().st_size != src.stat().st_size):
            dst.write_bytes(src.read_bytes())
    p_html = d / f"{ts}.html"
    atomic_write_text(p_html, render_html(res))  # v20.1: ghi an toàn
    return {"csv": p_csv, "txt": p_txt, "html": p_html, "dir": d}


def _g(s: dict, days: int) -> str:
    if tiny(s):
        return f"{s['n']} ví · không nắm token đáng kể ({_fmt_pct(s['pct'])} cung), không mua/bán"
    dd = " / ".join(_fmt_pct(v, True) for v in s.get("days_pct") or [])
    out = (f"{s['n']} ví · giữ {_fmt_pct(s['pct'])} cung · MUA/BÁN ròng {_fmt_pct(s['net_pct'], True)} cung (theo ngày cũ→mới: {dd})"
           f" · {s['gom']} ví mua / {s['xả']} ví bán / {s['giữ']} ví giữ")
    if abs(s.get("xfer_pct", 0)) >= 0.005 or s.get("nhận chuyển") or s.get("chuyển đi"):
        out += (f" · DỒN VÍ (chuyển qua lại, không phải mua/bán) {_fmt_pct(s.get('xfer_pct', 0), True)} cung"
                f" ({s.get('nhận chuyển', 0)} ví nhận / {s.get('chuyển đi', 0)} ví chuyển đi)")
    if s.get("gom_dan") or s.get("xa_dan"):
        out += f" · gom dần {s['gom_dan']} / xả dần {s['xa_dan']}"
    return out + f" -> {s['verdict'].upper()}{(' · ' + s['trend'].upper()) if s.get('trend') else ''}"


def summary_text(res: dict) -> str:
    m, sl, days = res["meta"], res["seed_labels"], res["days"]
    L = [f"QUÉT HOLDER TOKEN {m['symbol'] or ''} {m['mint']}",
         f"Thời điểm {datetime.fromtimestamp(res['now'], TZ):%d/%m/%Y %H:%M} (giờ VN) · xét {res['cfg']['hours']:g} giờ qua ({days} ngày)",
         "", "KẾT LUẬN NHANH:"]
    L += ["  " + x for x in conclusions(res)]
    L += ["  (Chỉ là dữ liệu on-chain để tham khảo – KHÔNG phải lời khuyên mua/bán.)", "",
          "CÁCH ĐỌC: 🟢 gom = MUA thật nhiều hơn bán · 🔴 xả = BÁN thật nhiều hơn mua · ⚪ đứng yên · 🔵/🟠 dồn ví = nhận/chuyển"
          " token giữa các ví khi mua/bán ròng không đáng kể (không tính vào gom/xả). 'Gom dần' = mua ròng ở ít nhất 2 ngày."
          " Liên kết mạnh = cách ví dev ≤ 2 bước, vừa = 3–4 bước, yếu = ≥ 5 bước (dễ trùng hợp, chỉ tham khảo).", "",
          f"Tổng cung {res['supply']:,.0f} · {res['n_owners']} ví đang giữ · xét {len(res['holders'])} ví · nguồn {res['source']}"
          + (f" · giá pool ≈ {m['pool_price']:,.2f} SOL / 1 triệu token" if m.get("pool_price") else "")]
    exc = [h for h in res["holders"] if h.get("exclude")]
    if exc:
        L.append(f"Không tính (pool/sàn/đốt): {len(exc)} ví, giữ {_fmt_pct(sum(h['pct'] for h in exc))} cung")
        for h in exc[:6]:
            L.append(f"  #{h['rank']} {short(h['owner'])} {_fmt_pct(h['pct'])} · {h['exclude']}")
        if len(exc) > 6:   # v20.9.2: trước đây chỉ in 6 dòng dù đếm 8 ví
            L.append(f"  … và {len(exc) - 6} ví khác ({_fmt_pct(sum(h['pct'] for h in exc[6:]))} cung)")
    L += ["", "THEO VÍ DEV:"]
    _own: dict = {}
    for _grp in (res["dev"], res.get("dev_weak") or {}):
        for _d, _s in _grp.items():
            for _o in _s.get("owners") or []:
                _own.setdefault(_o, set()).add(_d)
    _shared = [o for o, ds in _own.items() if len(ds) > 1]
    if _shared:   # v20.9.2
        L.append(f"  ℹ️ {len(_shared)} ví nằm trong nhiều nhóm dev cùng lúc – % của các nhóm dev bên dưới KHÔNG cộng được với nhau.")
    if not res["dev"] and not res.get("dev_weak"):
        L.append("  Không holder nào nối với bản đồ ví dev đang theo dõi.")
    for title, grp in (("liên kết mạnh/vừa", res["dev"]), ("liên kết YẾU – chỉ tham khảo", res.get("dev_weak") or {})):
        for d, s in grp.items():
            if tiny(s):
                L.append(f"  Nhóm ví dev {_devname(d, sl)} ({title}): {s['n']} ví, không nắm token đáng kể ({_fmt_pct(s['pct'])} cung)")
                continue
            L.append(f"  {_devname(d, sl)} ({title}): {_g(s, days)}")
            for (dd, hop), hs in res["hop"].items():
                if dd == d and not tiny(hs) and ((title.startswith("liên kết mạnh") and hop <= res["cfg"]["medium_max_hop"])
                                                 or (not title.startswith("liên kết mạnh") and hop > res["cfg"]["medium_max_hop"])):
                    L.append(f"     cách {hop} bước: {_g(hs, days)}")
    for h in res["holders"]:
        if h.get("link") == "dev" or h.get("creator"):
            L.append(f"  {'Ví dev' if h.get('link') == 'dev' else 'Người tạo token'} {short(h['owner'])} đang giữ {_fmt_pct(h['pct'])} (hạng #{h['rank']})")
    L += ["", "NHÓM CÙNG VÍ CẤP TIỀN:"]
    if not res["clusters"]:
        L.append("  Không thấy nhóm (≥ 2 holder cùng ví cấp tiền) trong số ví đã tra.")
    for c in res["clusters"][:15]:
        L.append(f"  {c['id']}: {_g(c['summary'], days)}")
    _sv = sorted(res.get("services", {}).items(), key=lambda kv: (-kv[1].get("n", 0), kv[0]))
    for f, x in [kv for kv in _sv if kv[1].get("n", 0) >= 2]:
        L.append(f"  ⚠️ {short(f)} cấp tiền cho {x['n']} holder nhưng là {x['note']} -> không gom nhóm")
    _one = [kv for kv in _sv if kv[1].get("n", 0) < 2]
    if _one:   # v20.9.2: gộp các ví chỉ cấp tiền cho 1 holder vào 1 dòng
        L.append(f"  (+{len(_one)} sàn/dịch vụ/bot khác chỉ cấp tiền cho 1 holder – không phải nhóm, bỏ qua)")
    L += ["", f"TOP {res['top']['n']} HOLDER: {_g(res['top'], days)}",
          "Ví mới nhận token lần đầu theo ngày (cũ→mới): " + " / ".join(str(x) for x in res.get("new_by_day") or [])]
    if res.get("new_since_last") is not None:
        L.append(f"So với lần quét trước ({_when(res['history'][-1]['ts'])}): {res['new_since_last']} ví mới vào top {res.get('top_n')}")
    tag = {"gom": "MUA", "xả": "BÁN", "nhận chuyển": "NHẬN CHUYỂN", "chuyển đi": "CHUYỂN ĐI"}
    movers = sorted([h for h in res["holders"] if h.get("flow") and h.get("verdict") in tag],
                    key=lambda h: -abs(h["flow"]["net"]))[:10]
    if movers:
        L.append("Biến động lớn nhất:")
        for h in movers:
            L.append(f"  {EMO[h['verdict']]} [{tag[h['verdict']]}] {wallet_sentence(h, res)}")
    L += ["", f"Đã đo mua/bán {res['flows_done']}/{res['flows_planned']} ví · tra ví cấp tiền {res.get('funders_checked', 0)} ví"
          f" ({res['funder_links']} nối 1 bước, {res.get('funder_links2', 0)} nối 2 bước) · {res['elapsed_s'] / 60:.1f} phút"]
    return "\n".join(L) + "\n"


def svg_bars(vals: list[float], w=220, h=70) -> str:
    """Biểu đồ cột theo ngày: xanh = gom, đỏ = xả (đơn vị % nguồn cung)."""
    n = max(len(vals), 1)
    mx = max([abs(v) for v in vals] + [1e-9])
    bw = w / n * 0.6
    mid = h / 2
    out = [f'<svg width="{w}" height="{h + 14}" viewBox="0 0 {w} {h + 14}"><line x1="0" y1="{mid}" x2="{w}" y2="{mid}" stroke="#30363d"/>']
    for i, v in enumerate(vals):
        bh = abs(v) / mx * (mid - 4)
        x = (i + 0.2) * w / n
        y = mid - bh if v >= 0 else mid
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(bh, 1):.1f}" fill="{"#3fb950" if v >= 0 else "#f85149"}">'
                   f'<title>Ngày {i + 1}: {v:+.3f}% cung</title></rect>')
        out.append(f'<text x="{x + bw / 2:.1f}" y="{h + 12}" fill="#8b949e" font-size="10" text-anchor="middle">N{i + 1}</text>')
    return "".join(out) + "</svg>"


def svg_line(vals: list[float], w=220, h=60) -> str:
    if len(vals) < 2:
        return '<div class="muted">Biểu đồ qua các lần quét: cần ≥ 2 lần quét token này</div>'
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1
    pts = [(i * (w - 10) / (len(vals) - 1) + 5, h - 5 - (v - lo) / rng * (h - 10)) for i, v in enumerate(vals)]
    col = "#3fb950" if vals[-1] >= vals[0] else "#f85149"
    return (f'<svg width="{w}" height="{h}"><polyline fill="none" stroke="{col}" stroke-width="2" points="'
            + " ".join(f"{x:.1f},{y:.1f}" for x, y in pts) + '"/>'
            + "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{col}"><title>{_fmt_pct(v)}</title></circle>' for (x, y), v in zip(pts, vals))
            + "</svg>")


HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Holder __TITLE__</title>
<style>
:root{--bg:#0e1117;--panel:#161b22;--line:#30363d;--text:#e6edf3}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font-family:Segoe UI,Roboto,Arial,sans-serif;font-size:14px}
#head{padding:10px 14px;border-bottom:1px solid var(--line)} #head h2{margin:0 0 6px 0;font-size:18px}
.concl{margin:2px 0;font-size:15px} .muted{color:#8b949e;font-size:12px}
#cards{display:flex;gap:10px;overflow-x:auto;padding:10px 14px;border-bottom:1px solid var(--line)}
.card{min-width:250px;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px;cursor:pointer}
.card.g{border-color:#2ea043}.card.r{border-color:#f85149} .big{font-size:22px;font-weight:600}
#main{position:relative;height:calc(100vh - 330px);min-height:420px}
#side{position:absolute;left:0;top:0;bottom:0;width:300px;background:var(--panel);border-right:1px solid var(--line);overflow-y:auto;padding:10px}
#net{position:absolute;left:301px;right:0;top:0;bottom:0}
#legend{position:absolute;right:10px;top:10px;background:#161b22e6;border:1px solid var(--line);border-radius:6px;padding:8px;font-size:12px;z-index:3}
a{color:#58a6ff} .dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:4px}
</style></head><body>
<div id="head"><h2>Holder __TITLE__ <span class="muted">__WHEN__</span></h2>__CONCL__
<div class="muted">Chỉ là dữ liệu on-chain để tham khảo – không phải lời khuyên mua/bán.</div></div>
<div id="cards">__CARDS__</div>
<div id="main"><div id="side"><div id="filters"></div><hr><div id="info" class="muted">Bấm vào một ví trên bản đồ để xem giải thích.</div></div>
<div id="net"></div>
<div id="legend"><b>Chú thích</b><br><span class="dot" style="background:#3fb950"></span>gom (mua thêm)<br>
<span class="dot" style="background:#f85149"></span>xả (bán bớt)<br><span class="dot" style="background:#8b949e"></span>giữ nguyên<br>
<span class="dot" style="background:#4dabf7"></span>nhận chuyển (dồn ví)<br><span class="dot" style="background:#f0883e"></span>chuyển đi (dồn ví)<br>
<span class="dot" style="background:#484f58"></span>chưa đo<br>viền vàng = gom/xả DẦN (nhiều ngày)<br>◆ ví dev · ■ ví cấp tiền chung<br>
bóng to = giữ nhiều % nguồn cung<br>nét liền = liên kết mạnh/vừa · nét đứt = yếu</div></div>
<script src="vis-network.min.js"></script>
<script>if (typeof vis === 'undefined') document.write('<script src="../vis-network.min.js"><\\/script>');</script>
<script>
const DATA = __DATA__;
if (typeof vis === 'undefined') {
  document.getElementById('net').innerHTML = '<p style="padding:20px">Thiếu file vis-network.min.js (cạnh file HTML này) – chạy lại lựa chọn 3. Bảng thẻ nhóm / ví bên dưới vẫn xem được.</p>';
  throw new Error('vis-network missing');
}
const nodes = new vis.DataSet(DATA.nodes), edges = new vis.DataSet(DATA.edges);
const net = new vis.Network(document.getElementById('net'), {nodes, edges},
  {physics:{stabilization:{iterations:250}, barnesHut:{gravitationalConstant:-5000, springLength:110}},
   nodes:{font:{color:'#e6edf3', size:12}}, edges:{arrows:'to', color:'#3d4a5c'}, interaction:{hover:true}});
const box = document.getElementById('filters');
box.innerHTML = '<b>Hiện nhóm</b><br>' + DATA.groups.map(g =>
  `<label><input type="checkbox" checked data-g="${g.id}"> ${g.name}</label><br>`).join('') +
  '<label><input type="checkbox" checked data-g="__other"> holder khác</label>';
box.onchange = () => {
  const on = new Set([...box.querySelectorAll('input:checked')].map(i => i.dataset.g));
  nodes.update(DATA.nodes.map(n => ({id: n.id, hidden: n.groups.length ? !n.groups.some(g => on.has(g)) : !on.has('__other')})));
};
function show(id){ const n = DATA.nodes.find(x => x.id === id); if (!n) return;
  document.getElementById('info').innerHTML = n.html; net.selectNodes([id]); net.focus(id, {scale: 1.1, animation: true}); }
net.on('click', p => { if (p.nodes.length) show(p.nodes[0]); });
document.querySelectorAll('.card').forEach(c => c.onclick = () => { const g = c.dataset.g;
  const ids = DATA.nodes.filter(n => n.groups.includes(g)).map(n => n.id); net.selectNodes(ids); if (ids.length) net.fit({nodes: ids, animation: true}); });
</script></body></html>"""

COLOR = {"gom": "#3fb950", "xả": "#f85149", "giữ": "#8b949e", "": "#484f58", "nhận chuyển": "#4dabf7", "chuyển đi": "#f0883e"}


def _card(gid, name, s, days):
    cls = {"🟢": "g", "🔴": "r"}.get(group_emoji(s), "")
    arrow = "▲" if s["net_pct"] > 0 else ("▼" if s["net_pct"] < 0 else "■")
    return (f'<div class="card {cls}" data-g="{_html.escape(gid)}"><div>{group_emoji(s)} <b>{_html.escape(name)}</b> · {s["n"]} ví</div>'
            f'<div class="big">{_fmt_pct(s["pct"])} <span style="font-size:14px">{arrow} mua/bán {_fmt_pct(s["net_pct"], True)}</span></div>'
            + (f'<div class="muted">dồn ví (nhận/chuyển): {_fmt_pct(s.get("xfer_pct", 0), True)}</div>' if abs(s.get("xfer_pct", 0)) >= 0.005 else "")
            + ('<div class="muted">không nắm token đáng kể</div>' if tiny(s) else "")
            + f'<div>{_html.escape(s["verdict"])}{(" · <b>" + s["trend"] + "</b>") if s.get("trend") else ""}</div>'
            f'<div class="muted">Mua/bán ròng mỗi ngày (% cung, cũ → mới)</div>{svg_bars(s.get("days_pct") or [], 230, 60)}'
            f'<div class="muted">% nguồn cung qua các lần quét</div>{svg_line(s.get("series") or [s["pct"]], 230, 50)}</div>')


def render_html(res: dict) -> str:
    sl, days = res["seed_labels"], res["days"]
    nodes, edges, groups, cards = {}, {}, [], []

    def add(nid, **kw):
        if nid not in nodes:
            nodes[nid] = {"id": nid, "groups": [], **kw}
        return nodes[nid]

    for d, s in list(res["dev"].items()) + [(d, s) for d, s in (res.get("dev_weak") or {}).items() if d not in res["dev"]]:
        weak = d not in res["dev"]
        nm = _devname(d, sl) + (" (liên kết yếu)" if weak else "")
        groups.append({"id": d, "name": nm if nm.lower().startswith("dev") else "Dev " + nm})
        cards.append(_card(d, nm if nm.lower().startswith("dev") else "Ví dev " + nm, s, days))
        add(d, label=_devname(d, sl), shape="diamond", color="#4dabf7", size=26, groups=[d],
            html=f"<b>Ví dev {_html.escape(_devname(d, sl))}</b><br><a target=_blank href='https://solscan.io/account/{d}'>Solscan</a>")
    for c in res["clusters"]:
        groups.append({"id": c["id"], "name": c["id"]})
        cards.append(_card(c["id"], c["id"], c["summary"], days))
        add("F:" + c["funder"], label="cấp tiền " + short(c["funder"]), shape="box", color="#6e40c9", groups=[c["id"]],
            html=f"<b>Ví cấp tiền chung</b> cho {len(c['members'])} holder<br>{c['funder']}<br>"
                 f"<a target=_blank href='https://solscan.io/account/{c['funder']}'>Solscan</a>")
    cards.append(_card("__top", f"Top {res['top']['n']} holder", res["top"], days))
    for h in res["holders"]:
        if h.get("exclude") or not (h.get("link") or h.get("cluster") or h.get("flow") or h.get("creator")):
            continue
        f = h.get("flow") or {}
        g = list(h.get("devs") or []) + ([h["cluster"]] if h.get("cluster") else [])
        if not h.get("extra") and h["rank"] <= res["top"]["n"]:
            g = g or []
        tip = (f"<p style='font-size:15px'>{_html.escape(wallet_sentence(h, res))}</p>"
               + (f"<div class='muted'>Đường đi: {' → '.join(short(x) for x in h.get('path') or [])}</div>" if h.get("path") else "")
               + (svg_bars([v / (res['supply'] or 1) * 100 for v in f.get('days') or []], 260, 60) if f else "")
               + f"<br><a target=_blank href='https://solscan.io/account/{h['owner']}'>Solscan</a> · "
               f"<a target=_blank href='https://gmgn.ai/sol/address/{h['owner']}'>GMGN</a><div class='muted'>{h['owner']}</div>")
        n = add(h["owner"], label=f"#{h['rank']} {_fmt_pct(h['pct'])}", shape="dot", html=tip)
        border = "#e3b341" if h.get("trend") else "#0e1117"
        n.update(color={"background": COLOR.get(h.get("verdict", ""), "#484f58"), "border": border},
                 borderWidth=3 if h.get("trend") else 1, size=8 + min(55, (h["pct"] ** 0.5) * 14), groups=g)
        path = h.get("path") or []
        weak = h.get("strength") == "yếu"
        for a, b in zip(path, path[1:]):
            if a == "…" or b == "…":
                continue
            if a not in nodes:
                add(a, label="", shape="dot", size=4, color="#30363d", groups=list(h.get("devs") or []),
                    html=f"Ví trung gian trên đường đi từ ví dev<br>{a}<br><a target=_blank href='https://solscan.io/account/{a}'>Solscan</a>")
            edges[(a, b)] = {"from": a, "to": b, "dashes": weak}
        if h.get("cluster"):
            edges[("F:" + h["funder"], h["owner"])] = {"from": "F:" + h["funder"], "to": h["owner"]}
    data = {"nodes": list(nodes.values()), "edges": list(edges.values()), "groups": groups}
    title = _html.escape(res["meta"]["symbol"] or short(res["meta"]["mint"]))
    concl = "".join(f'<div class="concl">{_html.escape(x)}</div>' for x in conclusions(res))
    when = f"{datetime.fromtimestamp(res['now'], TZ):%d/%m/%Y %H:%M} · {days} ngày qua · {res['meta']['mint']}"
    return (HTML.replace("__TITLE__", title).replace("__WHEN__", _html.escape(when)).replace("__CONCL__", concl)
            .replace("__CARDS__", "".join(cards))
            .replace("__DATA__", json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")))


def console_summary(res: dict, paths: dict) -> str:
    return summary_text(res) + f"\n-> {paths['html']}\n-> {paths['csv']}\n-> {paths['txt']}\n"
