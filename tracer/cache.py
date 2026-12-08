"""Bộ nhớ lâu dài (SQLite, data/cache.db): chữ ký, giao dịch đã phân tích, chủ tài khoản.

Nhờ cache này, lần chạy sau chỉ tải giao dịch MỚI kể từ lần trước.
Không lưu bất kỳ cấu hình RPC / API key nào.
"""
from __future__ import annotations

import sqlite3

from .db import open_db
import threading
import time
from pathlib import Path

from .parser import ParsedTx, Transfer

SCHEMA = """
CREATE TABLE IF NOT EXISTS txs (
    sig TEXT PRIMARY KEY, slot INTEGER, block_time INTEGER,
    err INTEGER, is_swap INTEGER, swap_program TEXT, fetched_at REAL
);
CREATE TABLE IF NOT EXISTS transfers (
    sig TEXT, ix TEXT, src TEXT, dst TEXT, amount REAL, asset TEXT, block_time INTEGER,
    PRIMARY KEY (sig, ix)
);
CREATE INDEX IF NOT EXISTS idx_tr_src ON transfers(src);
CREATE INDEX IF NOT EXISTS idx_tr_dst ON transfers(dst);
CREATE TABLE IF NOT EXISTS addr_sigs (
    address TEXT, sig TEXT, slot INTEGER, block_time INTEGER, err INTEGER,
    PRIMARY KEY (address, sig)
);
CREATE INDEX IF NOT EXISTS idx_as_addr ON addr_sigs(address, slot);
CREATE TABLE IF NOT EXISTS addr_sync (
    address TEXT PRIMARY KEY, newest_sig TEXT, newest_slot INTEGER, oldest_sig TEXT,
    reached_end INTEGER, total_sigs INTEGER, last_sync REAL
);
CREATE TABLE IF NOT EXISTS accounts (
    address TEXT PRIMARY KEY, exists_ INTEGER, owner TEXT, executable INTEGER,
    lamports INTEGER, checked_at REAL
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
-- "gợi ý" rẻ cho từng chữ ký (Helius Enhanced Transactions): các lệnh chuyển SOL/stable
-- dùng để lọc trước ví dev bận rộn: chỉ tải chi tiết giao dịch >= --seed-detail-min-sol
CREATE TABLE IF NOT EXISTS sig_hints (
    sig TEXT PRIMARY KEY, block_time INTEGER, is_swap INTEGER, legs TEXT
);
-- quét dần lịch sử ví dev qua nhiều lần chạy: con trỏ = slot của chữ ký CŨ NHẤT đã xét
CREATE TABLE IF NOT EXISTS seed_scan (
    address TEXT PRIMARY KEY, cursor_slot INTEGER, cursor_sig TEXT, at_start INTEGER,
    skipped_total INTEGER, fetched_total INTEGER, updated REAL
);
-- hàng đợi BFS còn dở của từng ví dev (cho --resume)
CREATE TABLE IF NOT EXISTS bfs_state (seed TEXT PRIMARY KEY, state TEXT, updated REAL);
"""


class Cache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = open_db(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        # v20.6 (L-1): cờ 'pump' THÔ (lệnh mua/bán pump.fun chưa gắn swap) lưu riêng; map.pump_as_swap áp dụng lúc đọc
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(sig_hints)")}
        if "pump" not in cols:
            try:
                self.conn.execute("ALTER TABLE sig_hints ADD COLUMN pump INTEGER DEFAULT 0")
                self.conn.commit()
            except sqlite3.OperationalError as e:  # v20.6.1: tiến trình khác vừa thêm cột (nâng cấp đồng thời)
                if "duplicate column" not in str(e).lower():
                    raise
        self.lock = threading.Lock()

    def close(self):
        self.conn.commit()
        self.conn.close()

    # -- chữ ký theo địa chỉ ---------------------------------------------------
    def get_sync(self, address: str) -> dict | None:
        cur = self.conn.execute(
            "SELECT newest_sig, newest_slot, oldest_sig, reached_end, total_sigs, last_sync "
            "FROM addr_sync WHERE address=?", (address,))
        r = cur.fetchone()
        if not r:
            return None
        return dict(zip(["newest_sig", "newest_slot", "oldest_sig", "reached_end",
                         "total_sigs", "last_sync"], r))

    def save_sigs(self, address: str, sigs: list[dict]) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO addr_sigs(address,sig,slot,block_time,err) VALUES (?,?,?,?,?)",
                [(address, s["signature"], s.get("slot"), s.get("blockTime"),
                  1 if s.get("err") else 0) for s in sigs])
            self.conn.commit()

    def set_sync(self, address: str, newest_sig: str | None, newest_slot: int | None,
                 oldest_sig: str | None, reached_end: bool) -> None:
        with self.lock:
            total = self.conn.execute("SELECT COUNT(*) FROM addr_sigs WHERE address=?",
                                      (address,)).fetchone()[0]
            self.conn.execute(
                "INSERT INTO addr_sync(address,newest_sig,newest_slot,oldest_sig,reached_end,total_sigs,last_sync)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(address) DO UPDATE SET newest_sig=excluded.newest_sig,"
                " newest_slot=excluded.newest_slot, oldest_sig=excluded.oldest_sig,"
                " reached_end=excluded.reached_end, total_sigs=excluded.total_sigs, last_sync=excluded.last_sync",
                (address, newest_sig, newest_slot, oldest_sig, 1 if reached_end else 0, total, time.time()))
            self.conn.commit()

    def reset_address(self, address: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM addr_sync WHERE address=?", (address,))
            self.conn.commit()

    def address_sigs(self, address: str, ok_only: bool = True) -> list[tuple[str, int]]:
        q = "SELECT sig, slot FROM addr_sigs WHERE address=?"
        if ok_only:
            q += " AND err=0"
        q += " ORDER BY slot ASC"
        return [(r[0], r[1]) for r in self.conn.execute(q, (address,))]

    # -- giao dịch -----------------------------------------------------------------
    def known_txs(self, sigs: list[str]) -> set[str]:
        out: set[str] = set()
        for i in range(0, len(sigs), 500):
            chunk = sigs[i:i + 500]
            q = "SELECT sig FROM txs WHERE sig IN (%s)" % ",".join("?" * len(chunk))
            out.update(r[0] for r in self.conn.execute(q, chunk))
        return out

    def save_tx(self, p: ParsedTx) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO txs(sig,slot,block_time,err,is_swap,swap_program,fetched_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (p.sig, p.slot, p.block_time, 1 if p.err else 0, 1 if p.is_swap else 0,
                 p.swap_program, time.time()))
            self.conn.executemany(
                "INSERT OR REPLACE INTO transfers(sig,ix,src,dst,amount,asset,block_time) VALUES (?,?,?,?,?,?,?)",
                [(t.sig, t.ix, t.src, t.dst, t.amount, t.asset, t.block_time) for t in p.transfers])

    def commit(self):
        with self.lock:
            self.conn.commit()

    def transfers_for(self, address: str, include_swaps: bool = False) -> list[Transfer]:
        q = ("SELECT t.sig,t.ix,t.src,t.dst,t.amount,t.asset,t.block_time FROM transfers t"
             " JOIN txs x ON x.sig=t.sig WHERE (t.src=? OR t.dst=?)")
        if not include_swaps:
            q += " AND x.is_swap=0"
        return [Transfer(*r) for r in self.conn.execute(q, (address, address))]

    # -- chủ tài khoản (để loại PDA/pool/token account) ---------------------------
    def get_accounts(self, addresses: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(addresses), 500):
            chunk = addresses[i:i + 500]
            q = ("SELECT address, exists_, owner, executable, lamports FROM accounts WHERE address IN (%s)"
                 % ",".join("?" * len(chunk)))
            for r in self.conn.execute(q, chunk):
                out[r[0]] = {"exists": bool(r[1]), "owner": r[2], "executable": bool(r[3]),
                             "lamports": r[4]}
        return out

    def save_accounts(self, rows: dict[str, dict]) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO accounts(address,exists_,owner,executable,lamports,checked_at)"
                " VALUES (?,?,?,?,?,?)",
                [(a, 1 if v["exists"] else 0, v.get("owner"), 1 if v.get("executable") else 0,
                  v.get("lamports"), time.time()) for a, v in rows.items()])
            self.conn.commit()

    def activity(self, address: str, max_sigs: int = 1000) -> dict:
        """Mật độ giao dịch từ dữ liệu đã nhớ (dùng chung cho chế độ online và --offline)."""
        sync = self.get_sync(address) or {}
        total, tmin, tmax = self.conn.execute(
            "SELECT COUNT(*), MIN(block_time), MAX(block_time) FROM addr_sigs WHERE address=?",
            (address,)).fetchone()
        span_days = max(((tmax or 0) - (tmin or 0)) / 86400, 1 / 24)
        return {"total": total, "capped": not sync.get("reached_end", 1) and total >= max_sigs,
                "tx_per_day": total / span_days if total else 0}

    # -- gợi ý lọc trước --------------------------------------------------------
    def known_hints(self, sigs: list[str]) -> dict[str, dict]:
        import json
        out: dict[str, dict] = {}
        for i in range(0, len(sigs), 500):
            chunk = sigs[i:i + 500]
            q = "SELECT sig, block_time, is_swap, legs, pump FROM sig_hints WHERE sig IN (%s)" % ",".join("?" * len(chunk))
            for r in self.conn.execute(q, chunk):
                out[r[0]] = {"time": r[1], "is_swap": bool(r[2]), "legs": json.loads(r[3] or "[]")}
                if r[4]:
                    out[r[0]]["pump"] = True
        return out

    def save_hints(self, rows: dict[str, dict]) -> None:
        import json
        with self.lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO sig_hints(sig,block_time,is_swap,legs,pump) VALUES (?,?,?,?,?)",
                [(sig, h.get("time"), 1 if h.get("is_swap") else 0, json.dumps(h.get("legs") or []),
                  1 if h.get("pump") else 0) for sig, h in rows.items()])
            self.conn.commit()

    def sig_times(self, address: str) -> list[int]:
        return [r[0] for r in self.conn.execute(
            "SELECT block_time FROM addr_sigs WHERE address=? AND block_time IS NOT NULL ORDER BY block_time",
            (address,))]

    # -- quét dần lịch sử ví dev ------------------------------------------------
    def get_seed_scan(self, address: str) -> dict | None:
        r = self.conn.execute("SELECT cursor_slot, cursor_sig, at_start, skipped_total, fetched_total, updated "
                              "FROM seed_scan WHERE address=?", (address,)).fetchone()
        return dict(zip(["cursor_slot", "cursor_sig", "at_start", "skipped_total", "fetched_total", "updated"], r)) if r else None

    def set_seed_scan(self, address: str, cursor_slot, cursor_sig, at_start: bool, skipped_total: int,
                      fetched_total: int) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO seed_scan VALUES (?,?,?,?,?,?,?)",
                              (address, cursor_slot, cursor_sig, 1 if at_start else 0, skipped_total,
                               fetched_total, time.time()))
            self.conn.commit()

    def reset_seed_scan(self, address: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM seed_scan WHERE address=?", (address,))
            self.conn.commit()

    # -- trạng thái BFS (--resume) ----------------------------------------------
    def get_bfs_state(self, seed: str) -> dict | None:
        import json
        r = self.conn.execute("SELECT state, updated FROM bfs_state WHERE seed=?", (seed,)).fetchone()
        if not r:
            return None
        d = json.loads(r[0])
        d["updated"] = r[1]
        return d

    def save_bfs_state(self, seed: str, state: dict) -> None:
        import json
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO bfs_state VALUES (?,?,?)",
                              (seed, json.dumps(state), time.time()))
            self.conn.commit()

    def clear_bfs_state(self, seed: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM bfs_state WHERE seed=?", (seed,))
            self.conn.commit()

    def stats(self) -> dict:
        c = self.conn
        return {
            "addresses": c.execute("SELECT COUNT(*) FROM addr_sync").fetchone()[0],
            "txs": c.execute("SELECT COUNT(*) FROM txs").fetchone()[0],
            "transfers": c.execute("SELECT COUNT(*) FROM transfers").fetchone()[0],
        }
